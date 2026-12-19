"""Local monthly Google Flow AI credit usage for the menu bar (zero Google API calls).

Reads each machine's own local `ghostflow` SQLite catalog (`ghostflow data credit-usage --json`)
locally on Mac or over SSH on `johnsthinkpad` and `pratt-solutions`, summing credits spent in the
current monthly billing cycle per Google account.
"""

from __future__ import annotations

import json
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

LOCAL_GHOSTFLOW_BIN = "/Users/john/.local/bin/ghostflow"
THINKPAD_GHOSTFLOW_BIN = r"C:\Users\billp\.local\bin\ghostflow.exe"
PRATT_GHOSTFLOW_BIN = r"C:\Users\johnp\.local\bin\ghostflow.exe"
LAPTOP_GHOSTFLOW_BIN = r"C:\Users\billp\.local\bin\ghostflow.exe"
TIMEOUT_SECONDS = 25
TTL_SECONDS = 300.0
REASON_CHARS = 240

PLAN_MONTHLY_CREDITS: dict[str, int] = {
    "free": 0,
    "plus": 200,
    "pro": 1000,
    "ultra": 25000,
}

MODEL_LABELS: dict[str, str] = {
    "omni_1_2_flash": "Omni 1.2 Flash",
    "omni_flash": "Omni 1.1 Flash",
    "veo_3_1_lite": "Veo 3.1 Lite",
    "veo_3_1_lite_lower_priority": "Veo 3.1 Lite",
    "veo_3_1_fast": "Veo 3.1 Fast",
    "veo_3_1_quality": "Veo 3.1 Quality",
}


class FlowUsageError(Exception):
    """ghostflow couldn't report local monthly Flow credits."""


@dataclass(frozen=True)
class FlowSource:
    """One host + ghostflow profile belonging to a Google Flow account."""

    ssh_host: str | None  # None = local Mac
    ghostflow_bin: str
    profile: str


@dataclass(frozen=True)
class FlowSlot:
    key: str
    slot: int
    email: str
    boxes: str
    tier: str
    reset_day: int
    sources: tuple[FlowSource, ...]

    @property
    def title(self) -> str:
        return f"Flow {self.slot} · {self.email} ({self.boxes})"


DEFAULT_FLOW_SLOTS: tuple[FlowSlot, ...] = (
    FlowSlot(
        key="flow-1",
        slot=1,
        email="billpratt99@gmail.com",
        boxes="ThinkPad, Mac",
        tier="ultra",
        reset_day=1,
        sources=(
            FlowSource(ssh_host="johnsthinkpad", ghostflow_bin=THINKPAD_GHOSTFLOW_BIN, profile="billpratt99"),
            FlowSource(ssh_host=None, ghostflow_bin=LOCAL_GHOSTFLOW_BIN, profile="billpratt99"),
        ),
    ),
    FlowSlot(
        key="flow-2",
        slot=2,
        email="johnpratt439@gmail.com",
        boxes="Pratt Solutions",
        tier="ultra",
        reset_day=1,
        sources=(
            FlowSource(ssh_host="pratt-solutions", ghostflow_bin=PRATT_GHOSTFLOW_BIN, profile="pratt_solutions"),
        ),
    ),
    FlowSlot(
        key="flow-3",
        slot=3,
        email="xxth3xb1llyxx@gmail.com",
        boxes="Laptop-KLGSPQ8B",
        tier="ultra",
        reset_day=1,
        sources=(
            FlowSource(ssh_host="laptop-klgspq8b", ghostflow_bin=LAPTOP_GHOSTFLOW_BIN, profile="xxth3xb1llyxx"),
        ),
    ),
)


def _tail(text: str | None) -> str:
    return " ".join(str(text or "").split())[-REASON_CHARS:]


def _iso_to_ts(value: object) -> float | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _parse_json(stdout: str, stderr: str, returncode: int, *, context: str) -> dict:
    raw = (stdout or "").strip()
    if raw and not raw.startswith("{"):
        idx = raw.find("{")
        if idx != -1:
            raw = raw[idx:]
    try:
        return json.loads(raw)
    except ValueError as exc:
        detail = _tail(stderr or stdout) or "nothing printed"
        raise FlowUsageError(f"{context} exited {returncode}: {detail}") from exc


def read_source_usage(
    source: FlowSource,
    *,
    tier: str = "ultra",
    reset_day: int = 1,
    run=subprocess.run,
) -> dict:
    """Read local monthly Flow credits from one host's `ghostflow data credit-usage --json`."""
    gflow_args = [
        source.ghostflow_bin,
        "data",
        "credit-usage",
        "--profile",
        source.profile,
        "--tier",
        tier,
        "--reset-day",
        str(reset_day),
        "--json",
    ]
    if source.ssh_host is None:
        command = gflow_args
        ctx = "local ghostflow"
    else:
        command = [
            "ssh",
            "-o", "BatchMode=yes",
            "-o", "ConnectTimeout=8",
            source.ssh_host,
            *gflow_args,
        ]
        ctx = f"{source.ssh_host} ghostflow"
    try:
        done = run(command, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=TIMEOUT_SECONDS)
    except (OSError, subprocess.SubprocessError) as exc:
        raise FlowUsageError(f"{ctx} failed: {exc}") from exc
    return _parse_json(done.stdout, done.stderr, done.returncode, context=ctx)


def _load_slot_overrides(config_path: Path | None) -> dict[str, dict]:
    if config_path is None or not config_path.is_file():
        return {}
    try:
        raw = json.loads(config_path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


class FlowUsage:
    """Cached local-catalog reader for Google Flow monthly AI credits across machines."""

    def __init__(
        self,
        *,
        slots: tuple[FlowSlot, ...] = DEFAULT_FLOW_SLOTS,
        read_source: Callable[..., dict] = read_source_usage,
        ttl_seconds: float = TTL_SECONDS,
        config_path: Path | None = Path(__file__).resolve().parent / "flow_config.json",
    ) -> None:
        self._slots = slots
        self._read_source = read_source
        self._ttl = ttl_seconds
        self._config_path = config_path
        self._cache: dict[str, dict] = {}

    def _effective_slot(self, slot: FlowSlot, overrides: dict[str, dict]) -> FlowSlot:
        ov = overrides.get(slot.key) or {}
        if not isinstance(ov, dict):
            return slot
        tier = str(ov.get("tier") or slot.tier).strip().lower()
        if tier not in PLAN_MONTHLY_CREDITS:
            tier = slot.tier
        raw_day = ov.get("reset_day")
        reset_day = int(raw_day) if isinstance(raw_day, int) and 1 <= raw_day <= 31 else slot.reset_day
        return FlowSlot(
            key=slot.key,
            slot=slot.slot,
            email=str(ov.get("email") or slot.email),
            boxes=str(ov.get("boxes") or slot.boxes),
            tier=tier,
            reset_day=reset_day,
            sources=slot.sources,
        )

    def _read_slot(self, slot: FlowSlot) -> dict:
        now = time.time()
        prev = self._cache.get(slot.key)
        if prev is not None and prev.get("tried_at") is not None and (now - prev["tried_at"]) < self._ttl:
            return prev

        total_credits = 0
        total_videos = 0
        by_model: dict[str, int] = {}
        monthly_limit = PLAN_MONTHLY_CREDITS.get(slot.tier, 25000)
        resets_at: float | None = None
        succeeded = 0
        errors: list[str] = []

        for src in slot.sources:
            try:
                payload = self._read_source(src, tier=slot.tier, reset_day=slot.reset_day)
                succeeded += 1
                if resets_at is None:
                    resets_at = _iso_to_ts(payload.get("resets_at"))
                if isinstance(payload.get("monthly_limit"), int):
                    monthly_limit = payload["monthly_limit"]
                for prof in payload.get("profiles") or []:
                    total_credits += int(prof.get("credits_used") or 0)
                    total_videos += int(prof.get("videos") or 0)
                    for m_key, m_val in (prof.get("by_model") or {}).items():
                        label = MODEL_LABELS.get(str(m_key), str(m_key))
                        by_model[label] = by_model.get(label, 0) + int(m_val or 0)
            except Exception as exc:  # noqa: BLE001
                errors.append(str(exc) or type(exc).__name__)

        if succeeded > 0:
            used_pct = round(min(100.0, (total_credits / monthly_limit) * 100.0), 1) if monthly_limit > 0 else 0.0
            entry = {
                "key": slot.key,
                "name": slot.title,
                "email": slot.email,
                "boxes": slot.boxes,
                "tier": slot.tier,
                "credits_used": total_credits,
                "monthly_limit": monthly_limit,
                "used": used_pct,
                "videos": total_videos,
                "by_model": dict(sorted(by_model.items(), key=lambda item: -item[1])),
                "resets_at": resets_at,
                "ok": True,
                "error": "; ".join(errors) if errors else None,
                "checked_at": now,
                "tried_at": now,
            }
        elif prev is not None and prev.get("ok"):
            entry = {**prev, "name": slot.title, "error": "; ".join(errors), "tried_at": now}
        else:
            entry = {
                "key": slot.key,
                "name": slot.title,
                "email": slot.email,
                "boxes": slot.boxes,
                "tier": slot.tier,
                "credits_used": None,
                "monthly_limit": monthly_limit,
                "used": None,
                "videos": 0,
                "by_model": {},
                "resets_at": resets_at,
                "ok": False,
                "error": "; ".join(errors) or "Could not read local Flow usage",
                "checked_at": None,
                "tried_at": now,
            }

        self._cache[slot.key] = entry
        return entry

    def read(self) -> list[dict]:
        overrides = _load_slot_overrides(self._config_path)
        effective = [self._effective_slot(slot, overrides) for slot in self._slots]
        if len(effective) <= 1:
            return [self._read_slot(slot) for slot in effective]
        with ThreadPoolExecutor(max_workers=len(effective)) as pool:
            return list(pool.map(self._read_slot, effective))
