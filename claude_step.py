"""One skill as one `claude -p` call, with its events streamed out as it runs.

A pass keeps all four of its skills in one Claude session by starting the
first with --session-id and resuming that id for the rest. Nothing resumes it
after the pass, so the next pass starts clean.

The stream also carries usage with every message, which is where the run's
"session context" reading comes from: see context_entries.
"""

import json
import os
import re
import signal
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

# Set inside a Claude Code session. A loop launched from one still has to
# start independent sessions, not ones that believe they are its children.
SESSION_ENV = (
    "CLAUDECODE",
    "CLAUDE_CODE_ENTRYPOINT",
    "CLAUDE_CODE_SESSION_ID",
    "CLAUDE_CODE_CHILD_SESSION",
    "CLAUDE_CODE_SESSION_ATTENDED",
    "CLAUDE_CODE_MESSAGING_SOCKET",
    "CLAUDE_CODE_MESSAGING_TOKEN",
    "CLAUDE_CODE_BRIDGE_SESSION_ID",
    "CLAUDE_CODE_EXECPATH",
    "CLAUDE_PID",
)
# The input field that says the most about a tool call, best first.
DETAIL_KEYS = ("command", "file_path", "notebook_path", "path", "pattern", "description",
               "skill", "url", "query", "prompt")
TOOL_DETAIL_CHARS = 200
# How much of a CLI's own log line or a failed tool's output the feed shows. What
# the model says, and the step's result, it shows whole.
TEXT_CHARS = 1200
# What an assistant message counts against the session's context window: the
# prompt it was given, cached or not, plus what it wrote.
CONTEXT_FIELDS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")
# A model id spells out a long context window: claude-opus-5[1m] holds a
# million. Anything that doesn't say holds the standard 200k.
LONG_CONTEXT = re.compile(r"\[(\d+)m]", re.I)
STANDARD_WINDOW = 200_000


@dataclass
class StepResult:
    ok: bool
    text: str
    # The session the step ran in, where the CLI named it rather than being
    # told it: codex does, claude doesn't. See codex_step.py.
    session: str | None = None


def claude_command(claude_bin: str | list[str], prompt: str, session_id: str, resume: bool,
                   fork_from: str | None = None) -> list[str]:
    # A fork starts `session_id` holding everything `fork_from` had said and
    # been told, and leaves that session itself untouched: two of them can be
    # forked off one session and carry on side by side.
    session = (["--resume", fork_from, "--fork-session", "--session-id", session_id] if fork_from
               else ["--resume" if resume else "--session-id", session_id])
    return [
        # An alias account's command can carry arguments of its own (see accounts.py).
        *([claude_bin] if isinstance(claude_bin, str) else claude_bin), "-p", prompt,
        "--output-format", "stream-json", "--verbose",
        # Unattended: the same auto mode as an interactive session, where
        # nothing ever stops to wait for a person.
        "--permission-mode", "auto",
        *session,
    ]


def run_step(
    claude_bin: str | list[str],
    folder: Path,
    prompt: str,
    session_id: str,
    resume: bool,
    report: Callable[[dict], None],
    track: Callable[[subprocess.Popen], None],
    extra_env: dict[str, str] | None = None,
    fork_from: str | None = None,
) -> StepResult:
    """Run `prompt` in `folder`, passing each summarized event to `report`.

    `track` gets the claude process as soon as it starts, so it can be killed.
    `extra_env` is what an alias account sets on top, such as the config dir
    it signs in with. `fork_from` opens `session_id` as a copy of a session
    that already exists, carrying everything it holds; only the login that
    session belongs to can fork it.
    """
    env = {**{key: value for key, value in os.environ.items() if key not in SESSION_ENV}, **(extra_env or {})}
    proc = subprocess.Popen(
        claude_command(claude_bin, prompt, session_id, resume, fork_from),
        cwd=folder,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        # Its own process group, so killing it also kills what it started.
        start_new_session=True,
    )
    track(proc)
    result = None
    try:
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except ValueError:
                report({"kind": "note", "text": clip(line, TEXT_CHARS)})
                continue
            if event.get("type") == "result":
                result = event
            for entry in context_entries(event) + limit_entries(event) + summarize(event):
                report(entry)
        code = proc.wait()
    finally:
        if proc.poll() is None:
            kill_group(proc)
            proc.wait()
    if result is None:
        return StepResult(False, f"claude exited with code {code} before finishing.")
    ok = result.get("subtype") == "success" and not result.get("is_error")
    return StepResult(ok, str(result.get("result") or result.get("subtype") or ""))


def kill_group(proc: subprocess.Popen) -> None:
    """Kill claude and everything it started, on the spot."""
    signal_group(proc, signal.SIGKILL)


def interrupt_group(proc: subprocess.Popen) -> None:
    """Interrupt claude the way Ctrl+C does: it ends its turn and exits within
    a second, and its session can be resumed with "continue"."""
    signal_group(proc, signal.SIGINT)


def signal_group(proc: subprocess.Popen, sig: signal.Signals) -> None:
    try:
        os.killpg(proc.pid, sig)
    except ProcessLookupError:
        pass


def context_entries(event: dict) -> list[dict]:
    """What an event says about how full the session's context window is.

    The CLI reports usage with every message. An assistant message's own usage
    is what the session is holding at that point, so it is read live; the
    result record's modelUsage is where the window's size is written down. The
    result's own usage adds every message of the turn up, which is a bill
    rather than an occupancy, so it isn't used here.

    A result only lands at the end of a step, so an assistant message also
    carries the window its model id implies. That is a guess the result then
    settles, and it is what makes the first step of a run show a share rather
    than a count of tokens that means nothing on its own.

    A sub-agent's messages fill its own window, not the session's, and are left
    out.
    """
    if event.get("parent_tool_use_id") is not None:
        return []
    message = event.get("message")
    if event.get("type") == "assistant" and isinstance(message, dict) and isinstance(message.get("usage"), dict):
        return [{"kind": "context", "model": message.get("model"), "used": context_used(message["usage"]),
                 "window_guess": model_window(message.get("model"))}]
    if event.get("type") == "result" and (window := context_window(event.get("modelUsage"))):
        return [{"kind": "context", "window": window}]
    return []


def limit_entries(event: dict) -> list[dict]:
    """What an event says about the usage windows of the login the step runs as.

    The CLI reads them off the rate-limit headers of every answer it gets and
    sends a rate_limit_event whenever they move, so they are as current as usage
    gets, and asking for them costs nothing — unlike the usage endpoint, which
    rate limits a login that runs are busy on (see usage.py).
    """
    info = event.get("rate_limit_info") if event.get("type") == "rate_limit_event" else None
    found = info.get("unifiedWindows") if isinstance(info, dict) else None
    return [{"kind": "limits", "windows": found}] if isinstance(found, dict) and found else []


def model_window(model) -> int | None:
    """How much context a model id says it holds, before a result record says."""
    if not isinstance(model, str) or not model.strip():
        return None
    found = LONG_CONTEXT.search(model)
    return int(found.group(1)) * 1_000_000 if found else STANDARD_WINDOW


def context_used(usage: dict) -> int:
    return sum(int(value) for field in CONTEXT_FIELDS
               if isinstance(value := usage.get(field), (int, float)))


def context_window(model_usage) -> int | None:
    """The session model's context window, from the result's per-model usage.
    A turn can bill more than one model; the session's own is the widest."""
    if not isinstance(model_usage, dict):
        return None
    found = [
        use["contextWindow"] for use in model_usage.values()
        if isinstance(use, dict) and isinstance(use.get("contextWindow"), int) and use["contextWindow"] > 0
    ]
    return max(found) if found else None


def summarize(event: dict) -> list[dict]:
    """The activity-feed entries for one stream-json event."""
    kind = event.get("type")
    sub = event.get("parent_tool_use_id") is not None
    # Some system events carry `message` as plain text rather than a message.
    message = event.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if kind == "assistant" and isinstance(content, list):
        entries = []
        for block in content:
            if block.get("type") == "text" and block.get("text", "").strip():
                entries.append({"kind": "text", "text": block["text"].strip(), "sub": sub})
            elif block.get("type") == "tool_use":
                entries.append({"kind": "tool", "text": tool_line(block), "sub": sub})
        return entries
    if kind == "user" and isinstance(content, list):
        return [
            {"kind": "error", "text": clip(result_text(block), TEXT_CHARS), "sub": sub}
            for block in content
            if block.get("type") == "tool_result" and block.get("is_error")
        ]
    if kind == "result":
        failed = event.get("subtype") != "success" or event.get("is_error")
        text = str(event.get("result") or event.get("subtype") or "")
        return [{"kind": "error" if failed else "result", "text": text.strip(), "sub": False}]
    return []


def tool_line(block: dict) -> str:
    fields = block.get("input") or {}
    detail = next(
        (fields[key] for key in DETAIL_KEYS if isinstance(fields.get(key), str) and fields[key].strip()),
        "",
    )
    name = block.get("name") or "Tool"
    return f"{name} · {clip(' '.join(detail.split()), TOOL_DETAIL_CHARS)}" if detail else name


def result_text(block: dict) -> str:
    content = block.get("content")
    if isinstance(content, list):
        return " ".join(part.get("text", "") for part in content if isinstance(part, dict))
    return str(content or "")


def clip(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"
