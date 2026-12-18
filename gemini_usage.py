"""Gemini's usage windows, out of the Antigravity CLI's own `agy usage --json`.

Each Gemini account lives on its own machine with its own native Antigravity login
(no multi-account token-file swapping or SSH_CONNECTION spoofing on one host):
  - Slot 1: billpratt99@gmail.com  (Mac, ThinkPad)     — read locally via native `agy usage --json`
  - Slot 2: johnpratt439@gmail.com (Pratt Solutions)   — read over SSH from `pratt-solutions`
  - Slot 3: xxth3xb1llyxx@gmail.com (Appeal Pending)   — paused (not polled while appeal is pending)

agy reports how much of a window is *left*. The menu bar reads how much is gone, so
each bucket is inverted on the way out.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from datetime import datetime

AGY = "agy"
PRATT_SOLUTIONS_SSH_HOST = "pratt-solutions"
PRATT_SOLUTIONS_AGY_BIN = r"C:\Users\johnp\AppData\Local\agy\bin\agy.exe"
LAPTOP_SSH_HOST = "laptop-klgspq8b"
LAPTOP_AGY_BIN = r"C:\Users\billp\AppData\Local\agy\bin\agy.exe"

# The model family passes run on. agy names the group in full ("Gemini Models").
GEMINI_GROUP = "Gemini"
# agy's window names, mapped onto the two the menu bar already shows for Codex,
# so one strip reads the same way down every row.
WINDOWS = {"5h": ("five_hour", "Session", "5h"), "weekly": ("seven_day", "Weekly", "7d")}
TIMEOUT_SECONDS = 30
REASON_CHARS = 300


@dataclass(frozen=True)
class GeminiSlot:
    key: str
    slot: int
    email: str
    boxes: str
    ssh_host: str | None = None
    remote_agy_bin: str = PRATT_SOLUTIONS_AGY_BIN
    paused_reason: str | None = None

    @property
    def title(self) -> str:
        return f"Gemini {self.slot} · {self.email} ({self.boxes})"


PRIMARY_GEMINI_SLOT = GeminiSlot(
    key="gemini",
    slot=1,
    email="billpratt99@gmail.com",
    boxes="Mac, ThinkPad",
)

DEFAULT_GEMINI_SLOTS: tuple[GeminiSlot, ...] = (
    PRIMARY_GEMINI_SLOT,
    GeminiSlot(
        key="gemini-2",
        slot=2,
        email="johnpratt439@gmail.com",
        boxes="Pratt Solutions",
        ssh_host=PRATT_SOLUTIONS_SSH_HOST,
        remote_agy_bin=PRATT_SOLUTIONS_AGY_BIN,
    ),
    GeminiSlot(
        key="gemini-3",
        slot=3,
        email="xxth3xb1llyxx@gmail.com",
        boxes="Laptop-KLGSPQ8B · Appeal Pending",
        ssh_host=LAPTOP_SSH_HOST,
        remote_agy_bin=LAPTOP_AGY_BIN,
        paused_reason="Appeal pending — not polled",
    ),
)

SLOTS_BY_KEY: dict[str, GeminiSlot] = {slot.key: slot for slot in DEFAULT_GEMINI_SLOTS}


def extra_gemini_slots() -> list[GeminiSlot]:
    """Non-primary Gemini slots (each on its own box, or paused)."""
    return [slot for slot in DEFAULT_GEMINI_SLOTS if slot.key != PRIMARY_GEMINI_SLOT.key]


class GeminiUsageError(Exception):
    """agy wouldn't say what is left, and this says why."""


def tail(text: str | None, chars: int = REASON_CHARS) -> str:
    """The end of what agy printed, flattened onto one line."""
    return " ".join(str(text or "").split())[-chars:]


def _parse_json_envelope(stdout: str, stderr: str, returncode: int, *, context: str = "agy usage") -> dict:
    raw = (stdout or "").strip()
    if raw and not raw.startswith("{"):
        idx = raw.find("{")
        if idx != -1:
            raw = raw[idx:]
    try:
        return json.loads(raw)
    except ValueError as exc:
        detail = tail(stderr or stdout) or "nothing printed"
        if "please sign in" in detail.lower() or "not logged in" in detail.lower():
            raise GeminiUsageError(f"{context}: not signed in") from exc
        raise GeminiUsageError(f"{context} exited {returncode} without its limits: {detail}") from exc


def read_usage(agy_bin: str = AGY, run=subprocess.run) -> dict:
    """Read local native `agy usage --json` (uses Mac's native Keychain login, zero env spoofing)."""
    command = [agy_bin, "usage", "--json"]
    try:
        done = run(command, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=TIMEOUT_SECONDS)
    except (OSError, subprocess.SubprocessError) as exc:
        raise GeminiUsageError(f"agy wouldn't run: {exc}") from exc
    return _parse_json_envelope(done.stdout, done.stderr, done.returncode, context="agy usage")


def read_remote_usage(
    ssh_host: str,
    agy_bin: str = PRATT_SOLUTIONS_AGY_BIN,
    run=subprocess.run,
) -> dict:
    """Read native `agy usage --json` on a remote box over SSH (uses that box's own native login)."""
    command = [
        "ssh",
        "-o", "BatchMode=yes",
        "-o", "ConnectTimeout=8",
        ssh_host,
        agy_bin,
        "usage",
        "--json",
    ]
    try:
        done = run(command, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=TIMEOUT_SECONDS)
    except (OSError, subprocess.SubprocessError) as exc:
        raise GeminiUsageError(f"SSH to {ssh_host} failed: {exc}") from exc
    return _parse_json_envelope(done.stdout, done.stderr, done.returncode, context=f"{ssh_host} agy usage")


def buckets(envelope: dict) -> list[dict]:
    """The Gemini group's limit buckets, whatever else agy's account is capped on."""
    try:
        groups = envelope["command"]["data"]["groups"]
    except (KeyError, TypeError) as exc:
        raise GeminiUsageError("agy usage answered without its limit groups") from exc
    found = []
    for group in groups or []:
        if str((group or {}).get("name") or "").startswith(GEMINI_GROUP):
            found += [bucket for bucket in group.get("buckets") or [] if isinstance(bucket, dict)]
    return found


def used(remaining) -> float | None:
    """How much of a window is gone, from the share agy says is left."""
    try:
        return round((1 - min(max(float(remaining), 0.0), 1.0)) * 100, 1)
    except (TypeError, ValueError):
        return None


def resets_at(value) -> float | None:
    """When a window turns over, as a Unix timestamp the page can count down to."""
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def limit_windows(found: list[dict]) -> list[dict]:
    """agy's buckets as the windows the menu bar shows, in the menu bar's own order."""
    by_window = {str(bucket.get("window")): bucket for bucket in found}
    windows = []
    for name, (key, label, span) in WINDOWS.items():
        bucket = by_window.get(name)
        share = used((bucket or {}).get("remaining_fraction"))
        if share is None:
            continue
        windows.append({"key": key, "label": label, "span": span, "used": share,
                        "resets_at": resets_at(bucket.get("reset_time"))})
    return windows


def read_credits(agy_bin: str = AGY, run=subprocess.run) -> int | None:
    """Read live Google One AI Credits remaining via `agy -p /credits --output-format json` (0 tokens)."""
    command = [agy_bin, "-p", "/credits", "--output-format", "json", "--print-timeout", f"{TIMEOUT_SECONDS}s"]
    try:
        done = run(command, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=TIMEOUT_SECONDS)
    except (OSError, subprocess.SubprocessError):
        return None
    try:
        envelope = _parse_json_envelope(done.stdout, done.stderr, done.returncode, context="agy /credits")
        val = ((envelope.get("command") or {}).get("data") or {}).get("remaining_credits")
        return int(val) if isinstance(val, (int, float)) else None
    except (GeminiUsageError, ValueError, TypeError):
        return None


def read_remote_credits(
    ssh_host: str,
    agy_bin: str = PRATT_SOLUTIONS_AGY_BIN,
    run=subprocess.run,
) -> int | None:
    """Read live Google One AI Credits remaining on a remote box over SSH (0 tokens)."""
    command = [
        "ssh",
        "-o", "BatchMode=yes",
        "-o", "ConnectTimeout=8",
        ssh_host,
        agy_bin,
        "-p",
        "/credits",
        "--output-format",
        "json",
        "--print-timeout",
        f"{TIMEOUT_SECONDS}s",
    ]
    try:
        done = run(command, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=TIMEOUT_SECONDS)
    except (OSError, subprocess.SubprocessError):
        return None
    try:
        envelope = _parse_json_envelope(done.stdout, done.stderr, done.returncode, context=f"{ssh_host} agy /credits")
        val = ((envelope.get("command") or {}).get("data") or {}).get("remaining_credits")
        return int(val) if isinstance(val, (int, float)) else None
    except (GeminiUsageError, ValueError, TypeError):
        return None


def read_limits(agy_bin: str = AGY, run=subprocess.run) -> list[dict]:
    """Local primary Gemini's windows."""
    windows = limit_windows(buckets(read_usage(agy_bin, run)))
    if not windows:
        raise GeminiUsageError("agy usage listed no Gemini limits")
    return windows


def read_remote_limits(
    ssh_host: str,
    agy_bin: str = PRATT_SOLUTIONS_AGY_BIN,
    run=subprocess.run,
) -> list[dict]:
    """Remote box's Gemini windows via SSH."""
    windows = limit_windows(buckets(read_remote_usage(ssh_host, agy_bin, run)))
    if not windows:
        raise GeminiUsageError(f"{ssh_host} agy usage listed no Gemini limits")
    return windows
