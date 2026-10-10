"""One skill as one `codex exec` call, with its events streamed out as it runs.

Where a pass goes when Claude Code's session window is spent (see usage.py).
It stands in for claude_step.run_step and answers with the same StepResult, so
the loop doesn't care which CLI ran a step.

Two things differ from Claude's side:

Codex names its own session. Claude is told a session id up front and resumes
it by that id; codex answers its first call with a thread id, and the rest of
the pass resumes that. The id comes back on the StepResult, and the runner
keeps it for the steps after.

Its login is its own too. CODEX_HOME points at ~/.codex-5 rather than the
~/.codex an interactive codex would use, so a run signs in as that account
whatever the terminal is signed in as.
"""

import json
import os
import subprocess
from pathlib import Path
from typing import Callable

from claude_step import SESSION_ENV, StepResult, TEXT_CHARS, TOOL_DETAIL_CHARS, clip, kill_group
from codex_usage import CODEX_HOME

# The same unattended footing as claude's --permission-mode auto: nothing stops
# to wait for a person, and a pass has to be able to edit the repo, install what
# it needs and push.
AUTONOMY = "--dangerously-bypass-approvals-and-sandbox"
# The tool call each kind of item stands for, and the field that says the most
# about it. An item kind not named here is reported under its own name.
TOOL_NAMES = {"command_execution": "Shell", "file_change": "Edit", "web_search": "WebSearch"}
DETAIL_KEYS = ("command", "query")
# Codex's own thinking, which the feed leaves out the way it leaves out Claude's.
QUIET_ITEMS = ("reasoning", "todo_list")


def codex_command(codex_bin: str, prompt: str, session_id: str | None, resume: bool) -> list[str]:
    command = [codex_bin, "exec", "--json", "--skip-git-repo-check", AUTONOMY]
    if resume and session_id:
        command += ["resume", session_id]
    return [*command, prompt]


def run_step(
    codex_bin: str,
    folder: Path,
    prompt: str,
    session_id: str | None,
    resume: bool,
    report: Callable[[dict], None],
    track: Callable[[subprocess.Popen], None],
    extra_env: dict[str, str] | None = None,
) -> StepResult:
    """Run `prompt` in `folder`, passing each summarized event to `report`.

    `track` gets the codex process as soon as it starts, so it can be killed.
    `extra_env` is what the dispatch sets on top; Codex takes none, but it is
    accepted so every CLI's step runner answers the same call (see engines.py).
    """
    env = {key: value for key, value in os.environ.items() if key not in SESSION_ENV}
    env["CODEX_HOME"] = str(CODEX_HOME)
    env.update(extra_env or {})
    proc = subprocess.Popen(
        codex_command(codex_bin, prompt, session_id, resume),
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
    thread, reply, failure, done = session_id, "", None, False
    try:
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except ValueError:
                # codex writes its own log lines to stderr, which come in here too.
                report({"kind": "note", "text": clip(line, TEXT_CHARS)})
                continue
            thread = event.get("thread_id") or thread
            reply = last_message(event) or reply
            failure = trouble(event) or failure
            done = done or event.get("type") == "turn.completed"
            for entry in summarize(event):
                report(entry)
        code = proc.wait()
    finally:
        if proc.poll() is None:
            kill_group(proc)
            proc.wait()
    ok = done and failure is None
    text = failure or reply or (f"codex exited with code {code} before finishing." if not done else "")
    report({"kind": "result" if ok else "error", "text": text.strip()})
    return StepResult(ok, text, session=thread)


def last_message(event: dict) -> str | None:
    """The text of a finished assistant message; its last one is the step's reply."""
    item = event.get("item") or {}
    if event.get("type") == "item.completed" and item.get("type") == "agent_message":
        return str(item.get("text") or "")
    return None


def trouble(event: dict) -> str | None:
    """Why the turn failed, from whichever way codex says so."""
    if event.get("type") == "turn.failed":
        return str((event.get("error") or {}).get("message") or "The codex turn failed.")
    if event.get("type") == "error":
        return str(event.get("message") or "codex hit an error.")
    return None


def summarize(event: dict) -> list[dict]:
    """The activity-feed entries for one codex exec event."""
    if event.get("type") != "item.completed":
        text = trouble(event)
        return [{"kind": "error", "text": clip(text, TEXT_CHARS)}] if text else []
    item = event.get("item") or {}
    kind = item.get("type")
    if kind in QUIET_ITEMS:
        return []
    if kind == "agent_message":
        text = str(item.get("text") or "").strip()
        return [{"kind": "text", "text": text}] if text else []
    if kind == "error":
        return [{"kind": "error", "text": clip(str(item.get("message") or ""), TEXT_CHARS)}]
    return [{"kind": "tool", "text": tool_line(item)}]


def tool_line(item: dict) -> str:
    kind = item.get("type") or "Tool"
    if kind == "mcp_tool_call":
        return " · ".join(part for part in (item.get("server"), item.get("tool")) if part) or "MCP"
    detail = next((item[key] for key in DETAIL_KEYS if isinstance(item.get(key), str) and item[key].strip()), "")
    detail = detail or " ".join(change.get("path", "") for change in item.get("changes") or [] if isinstance(change, dict))
    name = TOOL_NAMES.get(kind, kind)
    return f"{name} · {clip(' '.join(detail.split()), TOOL_DETAIL_CHARS)}" if detail.strip() else name
