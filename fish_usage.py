"""Fish Audio TTS quota and API credit readings for the menu bar.

Reads each FISH_API_KEY_N from envchain's `fish` namespace and queries Fish Audio's
wallet endpoints:
  - GET https://api.fish.audio/wallet/self/api-credit  (pay-as-you-go API balance in USD)
  - GET https://api.fish.audio/wallet/self/package     (monthly subscription quota & reset date)
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from datetime import datetime
from typing import Callable

API_BASE = "https://api.fish.audio"
NAMESPACE = "fish"
TTL_SECONDS = 120
TIMEOUT_SECONDS = 10
KEY_RE = re.compile(r"^FISH_API_KEY(?:_(\d+))?$")


def _parse_iso(stamp: str | None) -> float | None:
    if not stamp:
        return None
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _to_float(value) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _to_int(value) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def read_keys(namespace: str = NAMESPACE) -> list[tuple[str, str]]:
    """Return [(label, api_key), ...] for every FISH_API_KEY_N in envchain's `fish` namespace."""
    envchain = shutil.which("envchain") or "/opt/homebrew/bin/envchain"
    try:
        done = subprocess.run([envchain, namespace, "env"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return []
    if done.returncode != 0:
        return []
    found: list[tuple[int, str]] = []
    for line in done.stdout.splitlines():
        key, sep, val = line.partition("=")
        if not sep or not val.strip():
            continue
        match = KEY_RE.match(key.strip())
        if match:
            found.append((int(match.group(1) or 1), val.strip()))
    found.sort(key=lambda pair: pair[0])
    return [(("Fish Audio" if idx == 1 else f"Fish Audio {idx}"), token) for idx, token in found]


def _get_json(url: str, api_key: str, timeout: float = TIMEOUT_SECONDS) -> dict:
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"Fish Audio API said {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        raise RuntimeError(f"Fish Audio API unreachable: {exc}") from exc


def fetch_account(name: str, api_key: str, get_json: Callable[[str, str], dict] = _get_json) -> dict:
    """Read one Fish Audio account's API credit and monthly subscription package."""
    credit_data = get_json(f"{API_BASE}/wallet/self/api-credit", api_key)
    pkg_data = get_json(f"{API_BASE}/wallet/self/package", api_key)
    available = _to_float(credit_data.get("available_credit"))
    if available is None:
        available = _to_float(credit_data.get("credit"))
    top_up = _to_float(credit_data.get("cumulative_top_up"))
    pkg_total = _to_int(pkg_data.get("total"))
    pkg_balance = _to_int(pkg_data.get("balance"))
    pkg_extra = _to_int(pkg_data.get("extra_balance")) or 0
    pkg_left = (pkg_balance + pkg_extra) if pkg_balance is not None else None
    pkg_type = str(pkg_data.get("type") or "").strip().lower() or None
    resets_at = _parse_iso(pkg_data.get("current_period_end"))

    used: float | None = None
    if available is not None and top_up and top_up > 0:
        used = max(0.0, min(100.0, (1.0 - available / top_up) * 100.0))
    elif pkg_left is not None and pkg_total and pkg_total > 0:
        used = max(0.0, min(100.0, (1.0 - pkg_left / pkg_total) * 100.0))

    return {
        "name": name,
        "ok": True,
        "error": None,
        "checked_at": time.time(),
        "available_credit": available,
        "cumulative_top_up": top_up,
        "package_type": pkg_type,
        "package_balance": pkg_left,
        "package_total": pkg_total,
        "resets_at": resets_at,
        "used": used,
    }


class FishUsage:
    """Cached Fish Audio quota reader so 30s menu bar polls only query Fish Audio every TTL_SECONDS."""

    def __init__(
        self,
        keys_fn: Callable[[], list[tuple[str, str]]] = read_keys,
        fetch_fn: Callable[[str, str], dict] = fetch_account,
        ttl: float = TTL_SECONDS,
        now_fn: Callable[[], float] = time.time,
    ) -> None:
        self._keys_fn = keys_fn
        self._fetch_fn = fetch_fn
        self._ttl = ttl
        self._now_fn = now_fn
        self._cached: list[dict] = []
        self._checked_at: float | None = None

    def read(self) -> list[dict]:
        """Return per-account Fish Audio readings, serving cached entries within TTL."""
        now = self._now_fn()
        if self._checked_at is not None and now - self._checked_at < self._ttl:
            return list(self._cached)
        keys = self._keys_fn()
        prev_by_name = {entry["name"]: entry for entry in self._cached}
        results: list[dict] = []
        for name, token in keys:
            try:
                results.append(self._fetch_fn(name, token))
            except Exception as exc:
                prev = prev_by_name.get(name)
                if prev and prev.get("ok"):
                    results.append({**prev, "error": str(exc)})
                else:
                    results.append({
                        "name": name, "ok": False, "error": str(exc), "checked_at": now,
                        "available_credit": None, "cumulative_top_up": None, "package_type": None,
                        "package_balance": None, "package_total": None, "resets_at": None, "used": None,
                    })
        self._cached = results
        self._checked_at = now
        return list(results)
