"""Codex's pictures, counted by the pipelines that make them, since Codex reports no image limit of its own: image_gen
draws on the ChatGPT account's image allowance, which neither /status nor the rollout files show. Every picture a
Codex login generates or edits is added here (record) by whatever drew it, with the login that drew it (its folder,
.codex-images-2), under a lock as many processes draw at once. The menu shows each login's day's count against
LIMIT, starting again at local midnight: the ones counted on this Mac and on JohnsThinkpad, where the page pipelines
draw nearly all of them (remote_today, its own COUNTS read over SSH).

    from codex_images import record   # once per picture Codex hands back
    record(account=".codex-images-2")
    today(account=".codex-images-2")  # {"count", "limit", "used", "resets_at"}
"""

import ctypes
import json
import os
import random
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path

if sys.platform == "win32":
    import msvcrt

    class _WIN_OVERLAPPED(ctypes.Structure):
        _fields_ = [
            ("Internal", ctypes.c_void_p),
            ("InternalHigh", ctypes.c_void_p),
            ("Offset", ctypes.c_uint32),
            ("OffsetHigh", ctypes.c_uint32),
            ("hEvent", ctypes.c_void_p),
        ]

    _LOCKFILE_FAIL_IMMEDIATELY = 0x00000001
    _LOCKFILE_EXCLUSIVE_LOCK = 0x00000002
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.LockFileEx.argtypes = [
        ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
        ctypes.c_uint32, ctypes.c_uint32, ctypes.POINTER(_WIN_OVERLAPPED),
    ]
    _kernel32.LockFileEx.restype = ctypes.c_int
    _kernel32.UnlockFileEx.argtypes = [
        ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
        ctypes.c_uint32, ctypes.POINTER(_WIN_OVERLAPPED),
    ]
    _kernel32.UnlockFileEx.restype = ctypes.c_int
else:
    import fcntl

COUNTS = Path.home() / "Library" / "Caches" / "llm-usage-tracker" / "codex_images.json"
# The day's pictures before the account's image generation stops. None is published: a Plus account was stopped after
# 328 in a day (openai/codex#49214), the $100 Pro 5x (prolite) login gets five times Plus's usage (~1,600), and the
# $200 Pro 20x (pro) login gets four times Pro 5x's usage (~6,400).
LIMIT = 1600
PRO_20X_LIMIT = LIMIT * 4
PLAN_LIMITS: dict[str, int] = {
    "pro": PRO_20X_LIMIT,
    "prolite": LIMIT,
    "plus": 328,
}
# The farm machine whose pipelines draw the pictures, and where its count is (Path.home() there is C:\Users\billp)
REMOTE = "johnsthinkpad"
REMOTE_COUNTS = r"$HOME\Library\Caches\llm-usage-tracker\codex_images.json"


def limit_for(account: str | None = None, plan: str | None = None, home_dir: Path | None = None) -> int:
    """Daily image estimate for a Codex login based on its plan tier (6,400 for Pro 20x, 1,600 for Pro 5x)."""
    resolved_plan = plan.strip().lower() if isinstance(plan, str) and plan.strip() else None
    if resolved_plan is None and account:
        try:
            import codex_usage
            root = Path.home() if home_dir is None else home_dir
            resolved_plan = codex_usage.account_plan(root / account)
        except Exception:  # noqa: BLE001
            resolved_plan = None
    if resolved_plan and resolved_plan in PLAN_LIMITS:
        return PLAN_LIMITS[resolved_plan]
    return LIMIT


def _try_lock_fd(fd: int) -> bool:
    if sys.platform == "win32":
        handle = msvcrt.get_osfhandle(fd)
        ov = _WIN_OVERLAPPED()
        return bool(_kernel32.LockFileEx(
            ctypes.c_void_p(handle),
            _LOCKFILE_EXCLUSIVE_LOCK | _LOCKFILE_FAIL_IMMEDIATELY,
            0, 1, 0, ctypes.byref(ov),
        ))
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False


def _unlock_fd(fd: int) -> None:
    try:
        if sys.platform == "win32":
            handle = msvcrt.get_osfhandle(fd)
            ov = _WIN_OVERLAPPED()
            _kernel32.UnlockFileEx(ctypes.c_void_p(handle), 0, 1, 0, ctypes.byref(ov))
        else:
            fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass


@contextmanager
def _locked(path: Path, timeout_s: float = 15.0):
    """`path` held exclusively while the block runs, let go when the block exits or a killed process exits.
    Uses non-inheritable FDs and jittered LockFileEx retries on Windows instead of msvcrt.LK_LOCK (which raises
    `[Errno 36] Resource deadlock avoided` after 10s of contention)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        os.set_inheritable(fd, False)
    except OSError:
        pass
    acquired = False
    deadline = time.monotonic() + max(0.1, float(timeout_s))
    try:
        while True:
            if _try_lock_fd(fd):
                acquired = True
                break
            if time.monotonic() >= deadline:
                raise TimeoutError(f"timed out waiting for lock {path}")
            threading.Event().wait(random.uniform(0.015, 0.04))
        yield
    finally:
        if acquired:
            _unlock_fd(fd)
        try:
            os.close(fd)
        except OSError:
            pass


def _write_json_atomic(path: Path, payload: dict) -> None:
    """Atomically write `payload` to `path`, retrying transient Windows replace/Defender locks."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    raw = json.dumps(payload)
    try:
        tmp.write_text(raw, encoding="utf-8")
        last_err: OSError | None = None
        for attempt in range(1, 11):
            try:
                os.replace(tmp, path)
                return
            except PermissionError as exc:
                last_err = exc
                threading.Event().wait(0.02 * attempt)
        if last_err is not None:
            path.write_text(raw, encoding="utf-8")
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def _load(path: Path) -> dict:
    """What `path` keeps, {"date", "count", "accounts"}, or nothing where there's no count yet or it can't be read."""
    try:
        kept = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return kept if isinstance(kept, dict) else {}


def record(count: int = 1, path: Path = COUNTS, day: date | None = None, account: str | None = None) -> int:
    """`count` more pictures today (or on `day`), drawn by the login `account` if named, a new day's count starting
    from nothing. The day's count after: the login's when one is named, every login's otherwise."""
    day = (day or date.today()).isoformat()
    path.parent.mkdir(parents=True, exist_ok=True)
    with _locked(path.with_suffix(".lock")):
        kept = _load(path)
        if kept.get("date") != day:
            kept = {"date": day, "count": 0}
        kept["count"] = kept.get("count", 0) + count
        accounts = kept.setdefault("accounts", {})
        if account:
            accounts[account] = accounts.get(account, 0) + count
        _write_json_atomic(path, kept)
    return accounts[account] if account else kept["count"]


def today(path: Path = COUNTS, now: datetime | None = None, account: str | None = None,
          more: int = 0, limit: int | None = None, plan: str | None = None) -> dict:
    """The day's pictures so far (the login `account`'s when named), plus `more` counted elsewhere: their "count",
    the "limit" they're held to, the share of it "used" (a percent) and when the count starts again, "resets_at",
    the next local midnight as a Unix timestamp."""
    now = now or datetime.now()
    kept = _load(path)
    if kept.get("date") != now.date().isoformat():
        kept = {}
    count = (kept.get("accounts") or {}).get(account, 0) if account else kept.get("count", 0)
    count += more
    cap = limit if limit is not None else limit_for(account=account, plan=plan)
    midnight = datetime.combine(now.date() + timedelta(days=1), datetime.min.time())
    return {"count": count, "limit": cap, "used": 100 * count / cap, "resets_at": midnight.timestamp()}


def remote_today(host: str = REMOTE, now: datetime | None = None, run=subprocess.run) -> dict[str, int]:
    """`host`'s day's pictures by login, its own COUNTS read over SSH (its shell is PowerShell); {} when there are
    none yet today or it can't be read."""
    now = now or datetime.now()
    try:
        done = run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", host,
                    f"Get-Content -Raw {REMOTE_COUNTS}"], capture_output=True, text=True, timeout=30)
        kept = json.loads(done.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}
    if not isinstance(kept, dict) or kept.get("date") != now.date().isoformat():
        return {}
    return {name: int(n) for name, n in (kept.get("accounts") or {}).items()}
