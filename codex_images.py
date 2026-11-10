"""Codex's pictures, counted by the pipelines that make them, since Codex reports no image limit of its own: image_gen
draws on the ChatGPT account's image allowance, which neither /status nor the rollout files show. Every picture a
Codex login generates or edits is added here (record) by whatever drew it, under a lock as many processes draw at
once, and the menu shows the day's count against LIMIT, starting again at local midnight.

    from codex_images import record   # once per picture Codex hands back
    today()                           # {"count", "limit", "used", "resets_at"}
"""

import fcntl
import json
from datetime import date, datetime, timedelta
from pathlib import Path

COUNTS = Path.home() / "Library" / "Caches" / "llm-usage-tracker" / "codex_images.json"
# The day's pictures before the account's image generation stops. None is published: a Plus account was stopped after
# 328 in a day (openai/codex#49214), and the $100 Pro login the pictures are drawn on gets five times Plus's usage.
LIMIT = 1600


def _load(path: Path) -> dict:
    """What `path` keeps, {"date", "count"}, or nothing where there's no count yet or it can't be read."""
    try:
        kept = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return kept if isinstance(kept, dict) else {}


def record(count: int = 1, path: Path = COUNTS, day: date | None = None) -> int:
    """`count` more pictures today (or on `day`), a new day's count starting from nothing. The day's count after."""
    day = (day or date.today()).isoformat()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_suffix(".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # let go when the file closes, or when a killed process exits
        kept = _load(path)
        drawn = (kept.get("count", 0) if kept.get("date") == day else 0) + count
        path.write_text(json.dumps({"date": day, "count": drawn}), encoding="utf-8")
    return drawn


def today(path: Path = COUNTS, now: datetime | None = None) -> dict:
    """The day's pictures so far: their "count", the "limit" they're held to, the share of it "used" (a percent) and
    when the count starts again, "resets_at", the next local midnight as a Unix timestamp."""
    now = now or datetime.now()
    kept = _load(path)
    count = kept.get("count", 0) if kept.get("date") == now.date().isoformat() else 0
    midnight = datetime.combine(now.date() + timedelta(days=1), datetime.min.time())
    return {"count": count, "limit": LIMIT, "used": 100 * count / LIMIT, "resets_at": midnight.timestamp()}
