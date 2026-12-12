"""agy's pictures, counted by the pipelines that make them, as agy reports no image limit of its own: its image tool
draws on the Google AI login's quota, and /usage shows no count of pictures. Every picture agy generates or edits is
added here (record) by whatever drew it, under a lock as many processes draw at once, and the menu shows how many were
drawn in the last five hours against LIMIT, the window rolling: each picture drops off five hours after it was drawn.

    from agy_images import record   # once per picture agy hands back
    window()                        # {"count", "limit", "used", "frees_at"}
"""

import fcntl
import json
import time
from pathlib import Path

from codex_images import _load

COUNTS = Path.home() / "Library" / "Caches" / "llm-usage-tracker" / "agy_images.json"
# The pictures five hours hold before agy's image generation stops. None is published: a Google AI Pro login's picture
# costs about 3% of its 5-hour window (support.google.com/gemini/thread/471641866, October 2026), about 33 a window,
# and the Ultra 20x login agy runs on gets twenty times Pro's.
LIMIT = 666
WINDOW = 5 * 60 * 60  # seconds a picture counts against the limit


def _in_window(kept: dict, now: float) -> list[float]:
    """When each picture `kept` holds was drawn, oldest first, leaving out any drawn five hours or more before `now`."""
    return sorted(at for at in kept.get("drawn", []) if isinstance(at, (int, float)) and at > now - WINDOW)


def record(count: int = 1, path: Path = COUNTS, now: float | None = None) -> int:
    """`count` more pictures drawn now (or at `now`, a Unix timestamp), the ones that have left the window let go. How
    many pictures the window holds after."""
    now = time.time() if now is None else now
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_suffix(".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # let go when the file closes, or when a killed process exits
        drawn = _in_window(_load(path), now) + [now] * count
        path.write_text(json.dumps({"drawn": drawn}), encoding="utf-8")
    return len(drawn)


def window(path: Path = COUNTS, now: float | None = None) -> dict:
    """The pictures drawn in the last five hours: their "count", the "limit" they're held to, the share of it "used" (a
    percent) and "frees_at", when the oldest of them drops off as a Unix timestamp, None with none drawn."""
    now = time.time() if now is None else now
    drawn = _in_window(_load(path), now)
    return {"count": len(drawn), "limit": LIMIT, "used": 100 * len(drawn) / LIMIT,
            "frees_at": drawn[0] + WINDOW if drawn else None}
