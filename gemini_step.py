"""One skill as one `agy --print` call, with its events streamed out as it runs.

Where a pass goes once every Claude login and Codex are spent (see usage.py).
It stands in for claude_step.run_step and answers with the same StepResult, so
the loop doesn't care which CLI ran a step.

Three things differ from Claude's side:

agy names its own conversation, the way codex names its thread. Its first event
carries a conversation id, and the rest of the pass resumes that one with
--conversation. The id comes back on the StepResult and the runner keeps it.

Its stream is NDJSON of {"event": ...} records rather than typed messages. A
turn is a numbered run of step_updates: an agent_response arrives as a run of
text deltas and is only whole once its step says DONE, so the words are gathered
per step and reported then, and a tool is reported when the step running it ends.

It has no repo until it is given one. agy starts with its own workspace rather
than the directory it was run in, so --add-dir puts the repo in it; without that
a pass hunts the whole disk for the files it was sent to edit.
"""

import json
import os
import subprocess
from pathlib import Path
from typing import Callable

from claude_step import SESSION_ENV, StepResult, TEXT_CHARS, TOOL_DETAIL_CHARS, clip, kill_group
from gemini_usage import AGY_ENV

AGY = "agy"
# The same unattended footing as claude's --permission-mode auto and codex's
# bypass: nothing stops to wait for a person, and a pass has to be able to edit
# the repo, install what it needs and push.
AUTONOMY = "--dangerously-skip-permissions"
# How long agy waits for a turn. A step can be a whole /execute, so this is far
# past its own five-minute default; the loop's pause and stop end a step early.
PRINT_TIMEOUT = "4h"
# What the model a pass runs on holds. agy's stream never names its model and
# never says how big the window is, so the family's own figure is written here.
GEMINI_MODEL = "gemini"
GEMINI_WINDOW = 1_000_000
# What an agy turn counts against the context window: the prompt it was given,
# cached or not, plus what it wrote. `total_tokens` leaves the cached read out.
CONTEXT_FIELDS = ("input_tokens", "cache_read_tokens", "output_tokens")
# The parameter that says the most about a tool call, in the order they are
# looked for. Anything else falls back to the first parameter that reads as one.
DETAIL_KEYS = ("CommandLine", "Command", "Query", "SearchQuery", "Pattern", "Url",
               "AbsolutePath", "TargetFile", "FilePath", "DirectoryPath")
# agy's own thinking, which the feed leaves out the way it leaves out Claude's.
QUIET_STEPS = ("user_input", "thinking")


def gemini_command(agy_bin: str, folder: Path, prompt: str, session_id: str | None, resume: bool) -> list[str]:
    command = [agy_bin, "-p", prompt, "--output-format", "stream-json", AUTONOMY,
               "--add-dir", str(folder), "--print-timeout", PRINT_TIMEOUT]
    if resume and session_id:
        command += ["--conversation", session_id]
    return command


def run_step(
    agy_bin: str,
    folder: Path,
    prompt: str,
    session_id: str | None,
    resume: bool,
    report: Callable[[dict], None],
    track: Callable[[subprocess.Popen], None],
    extra_env: dict[str, str] | None = None,
) -> StepResult:
    """Run `prompt` in `folder`, passing each summarized event to `report`.

    `track` gets the agy process as soon as it starts, so it can be killed.
    `extra_env` is what the dispatch sets on top; Gemini takes none, but it is
    accepted so every CLI's step runner answers the same call (see engines.py).
    agy runs as an SSH session (gemini_usage.AGY_ENV), so it never opens Google's
    sign-in page.
    """
    env = {key: value for key, value in os.environ.items() if key not in SESSION_ENV}
    env.update(AGY_ENV)
    env.update(extra_env or {})
    proc = subprocess.Popen(
        gemini_command(agy_bin, folder, prompt, session_id, resume),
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
    conversation, reply, failure, done = session_id, "", None, False
    said: dict[int, str] = {}
    try:
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except ValueError:
                # agy writes its own log lines to stderr, which come in here too.
                report({"kind": "note", "text": clip(line, TEXT_CHARS)})
                continue
            conversation = conversation_id(event) or conversation
            if (ended := result_of(event)) is not None:
                reply, failure, done = ended
            for entry in summarize(event, said):
                report(entry)
        code = proc.wait()
    finally:
        if proc.poll() is None:
            kill_group(proc)
            proc.wait()
    ok = done and failure is None
    text = failure or reply or (f"agy exited with code {code} before finishing." if not done else "")
    report({"kind": "result" if ok else "error", "text": text.strip()})
    return StepResult(ok, text, session=conversation)


def conversation_id(event: dict) -> str | None:
    """The conversation agy named, wherever in the event it put it."""
    for holder in (event, event.get("init"), event.get("step_update"), event.get("result")):
        found = (holder or {}).get("conversation_id") if isinstance(holder, dict) else None
        if found:
            return str(found)
    return None


def result_of(event: dict) -> tuple[str, str | None, bool] | None:
    """The turn's reply, why it failed and that it finished, off the result event."""
    if event.get("event") != "result":
        return None
    found = event.get("result") or {}
    reply = str(found.get("response") or "").strip()
    status = str(found.get("status") or "")
    # A turn agy cut short still hands back what it had; the status is what says
    # whether the step actually did what it was asked.
    failure = None if status == "SUCCESS" else f"agy ended the turn {status or 'with no status'}: {reply}"
    return reply, failure, True


def finished(step: dict) -> bool:
    return str(step.get("state") or "") == "DONE"


def summarize(event: dict, said: dict[int, str]) -> list[dict]:
    """The activity-feed entries for one agy event, gathering the text of a
    response across the deltas it arrives in."""
    if event.get("event") != "step_update":
        return []
    step = event.get("step_update") or {}
    kind = str(step.get("step_type") or "")
    if kind in QUIET_STEPS:
        return []
    if kind == "tool":
        return [{"kind": "tool", "text": tool_line(step)}] if finished(step) else []
    index = step.get("step_index")
    said[index] = said.get(index, "") + str(step.get("text_delta") or "")
    if not finished(step):
        return []
    entries = []
    if text := said.pop(index, "").strip():
        entries.append({"kind": "text", "text": text})
    if window := context_entry(step):
        entries.append(window)
    return entries


def context_entry(step: dict) -> dict | None:
    """What a finished response says about how full the conversation's context
    window is. agy never names its model or its window, so the family's figure
    stands in — without it the page could only show a count of tokens, which on
    its own says nothing about how close the conversation is to filling up."""
    usage = step.get("usage")
    if not isinstance(usage, dict):
        return None
    used = sum(value for key in CONTEXT_FIELDS if isinstance(value := usage.get(key), (int, float)))
    return {"kind": "context", "model": GEMINI_MODEL, "window": GEMINI_WINDOW, "used": int(used)}


def tool_line(step: dict) -> str:
    """One tool call, as the feed shows it: what it was and what it was on."""
    info = step.get("tool_info") or {}
    name = str(step.get("tool_name") or info.get("name") or "Tool")
    parameters = info.get("parameters") if isinstance(info.get("parameters"), dict) else {}
    detail = next((parameters[key] for key in DETAIL_KEYS
                   if isinstance(parameters.get(key), str) and parameters[key].strip()), "")
    detail = detail or next((value for value in parameters.values()
                             if isinstance(value, str) and value.strip()), "")
    return f"{name} · {clip(' '.join(detail.split()), TOOL_DETAIL_CHARS)}" if detail.strip() else name
