import json
import subprocess

import pytest
from gemini_usage import (
    DEFAULT_GEMINI_SLOTS,
    GeminiUsageError,
    PRATT_SOLUTIONS_AGY_BIN,
    PRATT_SOLUTIONS_SSH_HOST,
    buckets,
    read_credits,
    read_limits,
    read_remote_credits,
    read_remote_limits,
    read_usage,
    resets_at,
    used,
)

# What `agy -p /usage --output-format json` answers, cut to the fields read.
ENVELOPE = {
    "status": "SUCCESS",
    "command": {"name": "usage", "data": {"groups": [
        {"name": "Gemini Models", "buckets": [
            {"id": "gemini-weekly", "window": "weekly", "remaining_fraction": 0.5899485349655151,
             "reset_time": "2026-09-23T02:23:39Z"},
            {"id": "gemini-5h", "window": "5h", "remaining_fraction": 0.9804500937461853,
             "reset_time": "2026-09-18T04:30:23Z"},
        ]},
        # agy fronts other makers' models on a cap of their own, which says
        # nothing about the one a pass will spend.
        {"name": "Claude and GPT models", "buckets": [
            {"id": "3p-weekly", "window": "weekly", "remaining_fraction": 1, "reset_time": "2026-09-24T23:48:12Z"},
        ]},
    ]}},
}


def answered(stdout: str, returncode: int = 0, stderr: str = ""):
    def run(command, **kwargs):
        run.command = command
        return subprocess.CompletedProcess(command, returncode, stdout, stderr)
    return run


def test_agy_runs_natively_without_ssh_connection_or_fake_home():
    """Mac primary Gemini runs native `agy usage --json` without SSH_CONNECTION or fake HOME spoofing."""
    seen = {}

    def run(command, **kwargs):
        seen["command"] = command
        seen.update(kwargs)
        return subprocess.CompletedProcess(command, 0, json.dumps(ENVELOPE), "")

    read_usage("agy", run)
    assert seen["command"] == ["agy", "usage", "--json"]
    assert "env" not in seen


def test_remote_gemini_reads_pratt_solutions_over_ssh_without_spoofing():
    seen = {}

    def run(command, **kwargs):
        seen["command"] = command
        return subprocess.CompletedProcess(command, 0, json.dumps(ENVELOPE), "")

    windows = read_remote_limits(PRATT_SOLUTIONS_SSH_HOST, PRATT_SOLUTIONS_AGY_BIN, run=run)
    assert seen["command"][:5] == ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8"]
    assert seen["command"][5:] == [PRATT_SOLUTIONS_SSH_HOST, PRATT_SOLUTIONS_AGY_BIN, "usage", "--json"]
    assert [w["used"] for w in windows] == [2.0, 41.0]
    assert [s.email for s in DEFAULT_GEMINI_SLOTS] == [
        "billpratt99@gmail.com",
        "johnpratt439@gmail.com",
        "xxth3xb1llyxx@gmail.com",
    ]
    assert [s.boxes for s in DEFAULT_GEMINI_SLOTS] == [
        "Mac",
        "ThinkPad",
        "Laptop",
    ]


def test_the_gemini_groups_windows_are_read_as_how_much_is_gone():
    run = answered(json.dumps(ENVELOPE))

    assert read_limits("agy", run) == [
        {"key": "five_hour", "label": "Session", "span": "5h", "used": 2.0,
         "resets_at": resets_at("2026-09-18T04:30:23Z")},
        {"key": "seven_day", "label": "Weekly", "span": "7d", "used": 41.0,
         "resets_at": resets_at("2026-09-23T02:23:39Z")},
    ]
    # `agy usage --json` runs no model turn, so nothing of the account's quota goes on reading it.
    assert run.command == ["agy", "usage", "--json"]


def test_only_the_gemini_group_counts():
    assert [bucket["id"] for bucket in buckets(ENVELOPE)] == ["gemini-weekly", "gemini-5h"]
    assert buckets({"command": {"data": {"groups": []}}}) == []


def test_how_much_is_gone_is_the_share_left_turned_over():
    assert used(1) == 0.0
    assert used(0) == 100.0
    assert used(0.5899485349655151) == 41.0
    # Nothing to read, and a share outside 0..1, say nothing rather than lying.
    assert used(None) is None and used("most of it") is None
    assert used(1.5) == 0.0 and used(-1) == 100.0


def test_a_reset_agy_did_not_give_leaves_the_window_without_one():
    assert resets_at("2026-09-18T04:30:23Z") == pytest.approx(1789705823.0)
    assert resets_at(None) is None and resets_at("soon") is None


def test_agy_that_will_not_answer_says_why():
    with pytest.raises(GeminiUsageError, match="without its limits"):
        read_limits("agy", answered("agy: oops\n", returncode=1))
    with pytest.raises(GeminiUsageError, match="not signed in"):
        read_limits("agy", answered("Error: Please sign in to view account usage.\n", returncode=1))
    with pytest.raises(GeminiUsageError, match="without its limit groups"):
        read_limits("agy", answered(json.dumps({"status": "SUCCESS"})))
    with pytest.raises(GeminiUsageError, match="no Gemini limits"):
        read_limits("agy", answered(json.dumps({"command": {"data": {"groups": [ENVELOPE["command"]["data"]["groups"][1]]}}})))

    def missing(command, **kwargs):
        raise FileNotFoundError("no agy on this machine")

    with pytest.raises(GeminiUsageError, match="wouldn't run"):
        read_limits("agy", missing)


def test_read_credits_and_remote_credits_parse_remaining_credits():
    payload = json.dumps({"status": "SUCCESS", "command": {"name": "credits", "data": {"remaining_credits": 500}}})
    seen = []

    def fake_run(cmd, **kwargs):
        seen.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, payload, "")

    assert read_credits("agy", fake_run) == 500
    assert seen[0][:4] == ["agy", "-p", "/credits", "--output-format"]
    assert read_remote_credits(PRATT_SOLUTIONS_SSH_HOST, PRATT_SOLUTIONS_AGY_BIN, fake_run) == 500
    assert seen[1][:6] == ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", PRATT_SOLUTIONS_SSH_HOST]
    assert read_credits("agy", answered("not signed in", returncode=1)) is None


def test_remote_usage_and_credits_read_windows_interactive_cache_when_configured():
    import time
    from gemini_usage import THINKPAD_AGY_BIN, THINKPAD_SSH_HOST, THINKPAD_USAGE_CACHE_PATH

    snapshot = json.dumps({"ts": time.time(), "usage": ENVELOPE, "credits": 42})
    seen = []

    def fake_run(cmd, **kwargs):
        seen.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, snapshot, "")

    windows = read_remote_limits(
        THINKPAD_SSH_HOST, THINKPAD_AGY_BIN, run=fake_run, cache_path=THINKPAD_USAGE_CACHE_PATH
    )
    assert [w["used"] for w in windows] == [2.0, 41.0]
    assert seen[0] == [
        "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
        THINKPAD_SSH_HOST, "cmd", "/c", "type", THINKPAD_USAGE_CACHE_PATH,
    ]
    assert read_remote_credits(
        THINKPAD_SSH_HOST, THINKPAD_AGY_BIN, fake_run, cache_path=THINKPAD_USAGE_CACHE_PATH
    ) == 42
