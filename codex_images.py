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

import json
import subprocess
import sys
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

COUNTS = Path.home() / "Library" / "Caches" / "llm-usage-tracker" / "codex_images.json"
# The day's pictures before the account's image generation stops. None is published: a Plus account was stopped after
# 328 in a day (openai/codex#49214), and the $100 Pro login the pictures are drawn on gets five times Plus's usage.
LIMIT = 1600
# The farm machine whose pipelines draw the pictures, and where its count is (Path.home() there is C:\Users\billp)
REMOTE = "johnsthinkpad"
REMOTE_COUNTS = r"$HOME\Library\Caches\llm-usage-tracker\codex_images.json"


@contextmanager
def _locked(path: Path):
    """`path` held while the block runs, let go when the file closes or a killed process exits: flock, or on
    Windows (JohnsThinkpad, which has no fcntl) msvcrt's lock on its first byte."""
    with open(path, "a+") as lock:
        if sys.platform == "win32":
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)  # tries for 10 s, then raises
        else:
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield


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
        path.write_text(json.dumps(kept), encoding="utf-8")
    return accounts[account] if account else kept["count"]


def today(path: Path = COUNTS, now: datetime | None = None, account: str | None = None, more: int = 0) -> dict:
    """The day's pictures so far (the login `account`'s when named), plus `more` counted elsewhere: their "count",
    the "limit" they're held to, the share of it "used" (a percent) and when the count starts again, "resets_at",
    the next local midnight as a Unix timestamp."""
    now = now or datetime.now()
    kept = _load(path)
    if kept.get("date") != now.date().isoformat():
        kept = {}
    count = (kept.get("accounts") or {}).get(account, 0) if account else kept.get("count", 0)
    count += more
    midnight = datetime.combine(now.date() + timedelta(days=1), datetime.min.time())
    return {"count": count, "limit": LIMIT, "used": 100 * count / LIMIT, "resets_at": midnight.timestamp()}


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
