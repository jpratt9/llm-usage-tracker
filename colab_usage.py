"""Google Colab Compute Unit balances for each farm Google account via `colab --auth adc usage`.

Reads each account's balance using its isolated `GOOGLE_APPLICATION_CREDENTIALS` file so
multiple Google AI Ultra/Pro accounts never overwrite each other's gcloud login.
"""

from __future__ import annotations

import os
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

COLAB_BIN = "/Users/john/.local/bin/colab"
TIMEOUT_SECONDS = 20
TTL_SECONDS = 300.0
REASON_CHARS = 240
DEFAULT_MONTHLY_QUOTA = 2500.0  # Google AI Ultra monthly Colab compute unit grant

BALANCE_RE = re.compile(r"Current balance:\s*([0-9][0-9,]*(?:\.[0-9]+)?)\s*compute units", re.I)
RATE_RE = re.compile(r"Usage rate:\s*([0-9][0-9,]*(?:\.[0-9]+)?)/hr", re.I)
ACTIVE_RE = re.compile(r"Active assignments:\s*(\d+)", re.I)


class ColabUsageError(Exception):
    """colab CLI couldn't report compute unit balance."""


@dataclass(frozen=True)
class ColabSlot:
    key: str
    slot: int
    email: str
    adc_path: Path | None = None  # None = default ADC (~/.config/gcloud/application_default_credentials.json)
    monthly_quota: float = DEFAULT_MONTHLY_QUOTA


DEFAULT_COLAB_SLOTS: tuple[ColabSlot, ...] = (
    ColabSlot(
        key="colab-1",
        slot=1,
        email="billpratt99@gmail.com",
        adc_path=None,
    ),
    ColabSlot(
        key="colab-2",
        slot=2,
        email="johnpratt439@gmail.com",
        adc_path=Path.home() / ".config" / "gcloud-johnpratt439" / "application_default_credentials.json",
    ),
    ColabSlot(
        key="colab-3",
        slot=3,
        email="xxth3xb1llyxx@gmail.com",
        adc_path=Path.home() / ".config" / "gcloud-xxth3xb1llyxx" / "application_default_credentials.json",
    ),
)


def _tail(text: str | None) -> str:
    return " ".join(str(text or "").split())[-REASON_CHARS:]


def parse_usage_output(stdout: str) -> dict:
    """Parse `colab --auth adc usage` stdout into {balance, rate_per_hr, active_runtimes}."""
    m_bal = BALANCE_RE.search(stdout or "")
    if not m_bal:
        raise ColabUsageError(f"Unrecognized colab usage output: {_tail(stdout) or 'empty'}")
    balance = float(m_bal.group(1).replace(",", ""))
    m_rate = RATE_RE.search(stdout)
    m_active = ACTIVE_RE.search(stdout)
    return {
        "balance": balance,
        "rate_per_hr": float(m_rate.group(1).replace(",", "")) if m_rate else 0.0,
        "active_runtimes": int(m_active.group(1)) if m_active else 0,
    }


def read_slot(
    slot: ColabSlot,
    *,
    colab_bin: str = COLAB_BIN,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> dict:
    """Read one Google account's Colab compute unit balance."""
    env = os.environ.copy()
    if slot.adc_path is not None:
        if not slot.adc_path.is_file():
            return {
                "key": slot.key,
                "email": slot.email,
                "balance": None,
                "rate_per_hr": 0.0,
                "active_runtimes": 0,
                "ok": False,
                "error": f"ADC file missing ({slot.adc_path.name})",
            }
        env["GOOGLE_APPLICATION_CREDENTIALS"] = str(slot.adc_path)
    else:
        env.pop("GOOGLE_APPLICATION_CREDENTIALS", None)

    try:
        done = run(
            [colab_bin, "--auth", "adc", "usage"],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            env=env,
            timeout=TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {
            "key": slot.key,
            "email": slot.email,
            "balance": None,
            "rate_per_hr": 0.0,
            "active_runtimes": 0,
            "ok": False,
            "error": _tail(str(exc)),
        }

    if done.returncode != 0:
        return {
            "key": slot.key,
            "email": slot.email,
            "balance": None,
            "rate_per_hr": 0.0,
            "active_runtimes": 0,
            "ok": False,
            "error": _tail(done.stderr or done.stdout) or f"colab exited {done.returncode}",
        }

    try:
        parsed = parse_usage_output(done.stdout or "")
    except ColabUsageError as exc:
        return {
            "key": slot.key,
            "email": slot.email,
            "balance": None,
            "rate_per_hr": 0.0,
            "active_runtimes": 0,
            "ok": False,
            "error": _tail(str(exc)),
        }

    quota = float(slot.monthly_quota or 0.0)
    remaining_pct = round((parsed["balance"] / quota) * 100.0, 1) if quota > 0 else None
    used_pct = (
        max(0.0, min(100.0, round((1.0 - parsed["balance"] / quota) * 100.0, 1)))
        if quota > 0
        else None
    )
    return {
        "key": slot.key,
        "email": slot.email,
        **parsed,
        "monthly_quota": quota,
        "remaining_pct": remaining_pct,
        "used_pct": used_pct,
        "ok": True,
        "error": None,
    }


class ColabUsage:
    """TTL-cached reader across all configured Google Colab accounts."""

    def __init__(
        self,
        slots: tuple[ColabSlot, ...] = DEFAULT_COLAB_SLOTS,
        *,
        colab_bin: str = COLAB_BIN,
        ttl: float = TTL_SECONDS,
        run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._slots = slots
        self._colab_bin = colab_bin
        self._ttl = ttl
        self._run = run
        self._clock = clock
        self._cached: list[dict] | None = None
        self._cached_at: float = 0.0

    def read(self) -> list[dict]:
        now = self._clock()
        if self._cached is not None and (now - self._cached_at) < self._ttl:
            return self._cached
        if not self._slots:
            return []
        with ThreadPoolExecutor(max_workers=min(4, len(self._slots))) as pool:
            results = list(
                pool.map(
                    lambda s: read_slot(s, colab_bin=self._colab_bin, run=self._run),
                    self._slots,
                )
            )
        self._cached = results
        self._cached_at = now
        return results
