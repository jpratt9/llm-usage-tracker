"""What Codex's limits are down to, and how full a Codex session's context is.

Primary source for general Codex usage (Session / Weekly windows): the live
`codex app-server` JSON-RPC method `account/rateLimits/read`, which fetches the
signed-in ChatGPT account's current rate-limit windows directly (working even
when Codex is driven exclusively via `codex exec` or from another machine).

Fallback source: rollout files under `$CODEX_HOME/sessions/<year>/<month>/<day>/`,
one JSON object a line, where interactive `token_count` events also record rate-
limit windows and every turn records its context window usage (`session_context`).
"""

import base64
import json
import os
import re
import selectors
import shutil
import subprocess
import time
from pathlib import Path

DEDICATED_HOME = Path.home() / ".codex-images"
DEFAULT_HOME = Path.home() / ".codex"
_EXTRA_CODEX_RE = re.compile(r"^\.codex-images-(\d+)$")


def default_codex_home() -> Path:
    """The paid Codex login on this Mac: ~/.codex-images when signed in there, else ~/.codex."""
    env = os.environ.get("CODEX_HOME", "").strip()
    if env:
        return Path(env).expanduser()
    if (DEDICATED_HOME / "auth.json").exists():
        return DEDICATED_HOME
    return DEFAULT_HOME


def extra_codex_homes(home_dir: Path | None = None) -> list[tuple[str, str, Path]]:
    """Additional paid Codex accounts (~/.codex-images-2, -3, ...) that contain auth.json."""
    root = home_dir or Path.home()
    found: list[tuple[int, Path]] = []
    try:
        entries = list(root.iterdir())
    except OSError:
        return []
    for entry in entries:
        match = _EXTRA_CODEX_RE.match(entry.name)
        if not match or not entry.is_dir():
            continue
        if not (entry / "auth.json").is_file():
            continue
        found.append((int(match.group(1)), entry))
    found.sort(key=lambda item: item[0])
    return [(f"codex-{n}", login_name(f"Codex {n}", path), path) for n, path in found]


def account_email(home: Path) -> str | None:
    """The ChatGPT account a Codex login is signed in as, off its auth.json's id_token; None when it can't be read."""
    try:
        token = json.loads((home / "auth.json").read_text(encoding="utf-8"))["tokens"]["id_token"]
        part = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))).get("email")
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return None


def login_name(name: str, home: Path) -> str:
    """How the menu names a Codex login: "Codex 2 · billpratt99@gmail.com", or just `name` without an email."""
    email = account_email(home)
    return f"{name} · {email}" if email else name


# Kept as a module constant for callers importing CODEX_HOME directly.
CODEX_HOME = default_codex_home()
# Where codex files a turn: sessions/<year>/<month>/<day>/rollout-<when>-<thread>.jsonl
ROLLOUTS = "sessions/*/*/*/rollout-*.jsonl"
# The thread a rollout is of, which its file name ends with.
THREAD_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$", re.I)
# How many of the newest rollouts to look back through for a usable reading.
LOOK_BACK = 20
MINUTES_A_DAY = 1440
APP_SERVER_TIMEOUT = 15.0
NO_TURNS = "no turns recorded yet"
NO_LIMITS = "no limits recorded yet"
UNREADABLE = "can't read the rollouts"


class CodexUsageError(Exception):
    """No usable reading. Carries the short line the page shows."""


def _find_codex_bin() -> str | None:
    found = shutil.which("codex")
    if found:
        return found
    local = Path.home() / ".local" / "bin" / "codex"
    return str(local) if local.exists() else None


def rollouts(home: Path = CODEX_HOME) -> list[Path]:
    """The newest rollout files, newest first."""
    try:
        found = sorted(home.glob(ROLLOUTS), key=lambda path: path.stat().st_mtime, reverse=True)
    except OSError as exc:
        raise CodexUsageError(UNREADABLE) from exc
    if not found:
        raise CodexUsageError(NO_TURNS)
    return found[:LOOK_BACK]


def rollout_thread(path: Path) -> str:
    """The thread a rollout is of: its file name ends with that id."""
    found = THREAD_ID.search(path.stem)
    return found.group(0) if found else ""


def read_rollout(path: Path) -> tuple[list[dict], str | None]:
    """Every token_count event in a rollout, oldest first, and its model."""
    events, model = [], None
    try:
        with path.open(encoding="utf-8", errors="replace") as lines:
            for line in lines:
                try:
                    payload = json.loads(line).get("payload") or {}
                except ValueError:
                    continue
                if payload.get("type") == "token_count":
                    events.append(payload)
                elif isinstance(payload.get("model"), str):
                    model = payload["model"]
    except OSError as exc:
        raise CodexUsageError(UNREADABLE) from exc
    return events, model


def newest(files: list[Path], usable, missing: str) -> tuple[dict, str | None]:
    """The newest token_count event `usable` accepts, and the model of its turn."""
    for path in files:
        events, model = read_rollout(path)
        for event in reversed(events):
            if usable(event):
                return event, model
    raise CodexUsageError(missing)


def span_label(minutes: int) -> str:
    return f"{minutes // 60}h" if minutes < MINUTES_A_DAY else f"{minutes // MINUTES_A_DAY}d"


def resets_at(window: dict) -> float | None:
    """When the window turns over, as a Unix timestamp. Handles both rollout and app-server keys."""
    when = window.get("resets_at") if "resets_at" in window else window.get("resetsAt")
    if isinstance(when, (int, float)):
        return float(when)
    ahead = window.get("resets_in_seconds") if "resets_in_seconds" in window else window.get("resetsInSeconds")
    return time.time() + ahead if isinstance(ahead, (int, float)) else None


def limit_windows(limits: dict) -> list[dict]:
    """Codex's windows in the shape the page shows, shortest first. Handles both
    rollout snake_case (`used_percent`, `window_minutes`) and live `codex app-server`
    camelCase (`usedPercent`, `windowDurationMins`)."""
    found = []
    for key in ("primary", "secondary"):
        window = limits.get(key) or {}
        used = window.get("used_percent") if "used_percent" in window else window.get("usedPercent")
        minutes = window.get("window_minutes") if "window_minutes" in window else window.get("windowDurationMins")
        if not isinstance(used, (int, float)) or not isinstance(minutes, int) or minutes <= 0:
            continue
        found.append({
            "key": key,
            "label": "Session" if minutes < MINUTES_A_DAY else "Weekly",
            "span": span_label(minutes),
            "used": float(used),
            "resets_at": resets_at(window),
        })
    found.sort(key=lambda w: (w["label"] != "Session", w["span"]))
    return found


def has_limits(event: dict) -> bool:
    return bool(limit_windows(event.get("rate_limits") or {}))


def has_context(event: dict) -> bool:
    return bool((event.get("info") or {}).get("model_context_window"))


def parse_app_server_response(stdout: str) -> list[dict]:
    """Parse JSON-RPC lines from `codex app-server` for `id=2` (`account/rateLimits/read`)."""
    for line in stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if msg.get("id") != 2:
            continue
        if "error" in msg:
            detail = (msg["error"] or {}).get("message") or "codex rate-limit query failed"
            raise CodexUsageError(detail.splitlines()[0][:120])
        result = msg.get("result") or {}
        limits = result.get("rateLimits") or {}
        windows = limit_windows(limits)
        if not windows:
            by_id = result.get("rateLimitsByLimitId") or {}
            for candidate in by_id.values():
                windows = limit_windows(candidate or {})
                if windows:
                    break
        if not windows:
            raise CodexUsageError(NO_LIMITS)
        return windows
    raise CodexUsageError(NO_LIMITS)


def read_live_limits(home: Path, codex_bin: str | None = None, timeout: float = APP_SERVER_TIMEOUT) -> list[dict]:
    """Query Codex's live general rate limits via `codex app-server` (`account/rateLimits/read`).

    Keeps stdin open until the `id=2` response arrives (closing stdin early causes
    `codex app-server` to exit before the async HTTPS usage request returns).
    """
    binary = codex_bin or _find_codex_bin()
    if not binary:
        raise CodexUsageError("codex CLI not found")
    env = {**os.environ, "CODEX_HOME": str(home)}
    try:
        proc = subprocess.Popen(
            [binary, "app-server"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
        )
    except OSError as exc:
        raise CodexUsageError(f"couldn't start codex ({type(exc).__name__})") from exc

    collected: list[str] = []
    deadline = time.monotonic() + timeout
    try:
        assert proc.stdin is not None and proc.stdout is not None
        for msg in (
            {"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"clientInfo": {"name": "llm-usage-tracker", "version": "1.0"}}},
            {"jsonrpc": "2.0", "method": "initialized", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "account/rateLimits/read", "params": {}},
        ):
            proc.stdin.write(json.dumps(msg) + "\n")
        proc.stdin.flush()

        sel = selectors.DefaultSelector()
        sel.register(proc.stdout, selectors.EVENT_READ)
        try:
            while time.monotonic() < deadline:
                remaining = max(0.05, deadline - time.monotonic())
                if not sel.select(timeout=remaining):
                    break
                line = proc.stdout.readline()
                if not line:
                    break
                collected.append(line)
                try:
                    if json.loads(line).get("id") == 2:
                        break
                except ValueError:
                    continue
        finally:
            sel.close()
    except OSError as exc:
        raise CodexUsageError(f"couldn't query codex usage ({type(exc).__name__})") from exc
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=2)

    return parse_app_server_response("".join(collected))


def read_limits(home: Path | None = None) -> list[dict]:
    """Codex's general rate-limit windows: live via `codex app-server` when signed in,
    falling back to rollout files otherwise."""
    target = default_codex_home() if home is None else home
    live_error: CodexUsageError | None = None
    if (target / "auth.json").exists():
        try:
            return read_live_limits(target)
        except CodexUsageError as exc:
            live_error = exc
    try:
        event, _ = newest(rollouts(target), has_limits, NO_LIMITS)
        return limit_windows(event["rate_limits"])
    except CodexUsageError:
        if live_error is not None:
            raise live_error
        raise


def session_context(thread: str, home: Path | None = None) -> dict | None:
    """How full `thread`'s context window is, as its last turn left it, in the
    shape a context activity entry takes. None where the turn recorded nothing."""
    target = default_codex_home() if home is None else home
    try:
        files = [path for path in rollouts(target) if rollout_thread(path) == thread]
        if not files:
            return None
        event, model = newest(files, has_context, NO_TURNS)
    except CodexUsageError:
        return None
    info = event["info"]
    last = info.get("last_token_usage") or {}
    used = last.get("total_tokens")
    return {"model": model, "window": info["model_context_window"],
            "used": int(used) if isinstance(used, (int, float)) else 0}
