"""Tests for local monthly Google Flow AI credit usage in llm-usage-tracker."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from AppKit import NSMenu

import flow_usage
import menubar


def test_read_source_usage_runs_local_and_ssh_without_google_api_calls() -> None:
    seen: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        seen.append(cmd)
        return subprocess.CompletedProcess(
            cmd,
            0,
            json.dumps({
                "tier": "ultra",
                "monthly_limit": 25000,
                "resets_at": "2027-01-01T00:00:00+00:00",
                "profiles": [
                    {
                        "profile": "billpratt99",
                        "credits_used": 180,
                        "videos": 10,
                        "by_model": {"omni_1_2_flash": 180},
                    }
                ],
            }),
            "",
        )

    local_src = flow_usage.FlowSource(None, "/Users/john/.local/bin/ghostflow", "billpratt99")
    remote_src = flow_usage.FlowSource("johnsthinkpad", r"C:\Users\billp\.local\bin\ghostflow.exe", "billpratt99")

    p1 = flow_usage.read_source_usage(local_src, tier="ultra", reset_day=1, run=fake_run)
    p2 = flow_usage.read_source_usage(remote_src, tier="ultra", reset_day=1, run=fake_run)

    assert p1["profiles"][0]["credits_used"] == 180
    assert p2["profiles"][0]["credits_used"] == 180
    assert seen[0][:4] == ["/Users/john/.local/bin/ghostflow", "data", "credit-usage", "--profile"]
    assert seen[1][:6] == ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "johnsthinkpad"]


def test_flow_usage_aggregates_across_hosts_and_renders_in_menubar(tmp_path: Path) -> None:
    def fake_reader(src: flow_usage.FlowSource, *, tier: str, reset_day: int) -> dict:
        if src.ssh_host == "johnsthinkpad":
            return {
                "monthly_limit": 25000,
                "resets_at": "2027-01-01T00:00:00+00:00",
                "profiles": [{
                    "profile": src.profile,
                    "credits_used": 5000,
                    "videos": 200,
                    "by_model": {"omni_1_2_flash": 4000, "veo_3_1_lite": 1000},
                }],
            }
        if src.ssh_host is None:
            return {
                "monthly_limit": 25000,
                "resets_at": "2027-01-01T00:00:00+00:00",
                "profiles": [{
                    "profile": src.profile,
                    "credits_used": 250,
                    "videos": 10,
                    "by_model": {"omni_1_2_flash": 250},
                }],
            }
        return {
            "monthly_limit": 25000,
            "resets_at": "2027-01-01T00:00:00+00:00",
            "profiles": [{
                "profile": src.profile,
                "credits_used": 0,
                "videos": 0,
                "by_model": {},
            }],
        }

    fu = flow_usage.FlowUsage(read_source=fake_reader, config_path=tmp_path / "missing.json")
    accounts = fu.read()
    assert len(accounts) == 3

    f1, f2, f3 = accounts
    assert f1["name"] == "Flow 1 · billpratt99@gmail.com (ThinkPad, Mac)"
    assert f1["credits_used"] == 5250
    assert f1["videos"] == 210
    assert f1["used"] == pytest.approx(21.0)
    assert f1["by_model"] == {"Omni 1.2 Flash": 4250, "Veo 3.1 Lite": 1000}

    assert f2["name"] == "Flow 2 · johnpratt439@gmail.com (Pratt Solutions)"
    assert f2["credits_used"] == 0
    assert f2["used"] == pytest.approx(0.0)

    assert f3["name"] == "Flow 3 · xxth3xb1llyxx@gmail.com (Laptop-KLGSPQ8B)"
    assert f3["credits_used"] == 0
    assert f3["used"] == pytest.approx(0.0)

    menu = menubar.fill(NSMenu.alloc().init(), None, flow=accounts)
    assert menu.numberOfItems() >= 2

    from test_menubar import answer, rows
    report = answer()
    report["gemini"]["email"] = "billpratt99@gmail.com"
    report["gemini_extra"] = [
        {"key": "gemini-2", "name": "Gemini 2 · johnpratt439@gmail.com (Pratt Solutions)",
         "email": "johnpratt439@gmail.com", "ok": True, "error": None, "checked_at": 1.0,
         "windows": [], "back_at": None},
        {"key": "gemini-3", "name": "Gemini 3 · xxth3xb1llyxx@gmail.com (Laptop-KLGSPQ8B · Appeal Pending)",
         "email": "xxth3xb1llyxx@gmail.com", "ok": False, "error": "Appeal pending — not polled", "checked_at": None,
         "windows": [], "back_at": None},
    ]
    rendered = [title for title, _, _ in rows(menubar.fill(NSMenu.alloc().init(), report, flow=accounts))]
    assert not any(line.startswith("Flow 1") or line.startswith("Flow 2") or line.startswith("Flow 3") for line in rendered)
    assert any("Flow 5,250 / 25,000 credits used (21%) · 210 videos" in line for line in rendered)
    assert sum(1 for line in rendered if "Flow 0 / 25,000 credits used (0%)" in line) == 2
