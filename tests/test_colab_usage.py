"""Mocked unit tests for colab_usage and Colab rows in menubar.fill()."""
from __future__ import annotations

import subprocess
from pathlib import Path

from AppKit import NSMenu

import colab_usage
import menubar


SAMPLE_ACTIVE = """\
Current balance: 8264.94 compute units
Usage rate: 5.42/hr
Active assignments: 1
"""

SAMPLE_IDLE = """\
Current balance: 2500.00 compute units
Usage rate: 0.00/hr
Active assignments: 0
"""


def test_parse_usage_output_active_and_idle() -> None:
    a = colab_usage.parse_usage_output(SAMPLE_ACTIVE)
    assert a == {"balance": 8264.94, "rate_per_hr": 5.42, "active_runtimes": 1}

    i = colab_usage.parse_usage_output(SAMPLE_IDLE)
    assert i == {"balance": 2500.0, "rate_per_hr": 0.0, "active_runtimes": 0}


def test_read_slot_passes_isolated_adc_env_and_caches(tmp_path: Path) -> None:
    adc = tmp_path / "adc.json"
    adc.write_text("{}\n")
    seen_envs: list[str | None] = []
    calls = [0]

    def fake_run(cmd, **kwargs):
        calls[0] += 1
        seen_envs.append(kwargs["env"].get("GOOGLE_APPLICATION_CREDENTIALS"))
        return subprocess.CompletedProcess(cmd, 0, SAMPLE_ACTIVE if calls[0] == 1 else SAMPLE_IDLE, "")

    slots = (
        colab_usage.ColabSlot("colab-1", 1, "billpratt99@gmail.com", None),
        colab_usage.ColabSlot("colab-2", 2, "johnpratt439@gmail.com", adc),
    )
    now = [1000.0]
    reader = colab_usage.ColabUsage(slots=slots, ttl=300.0, run=fake_run, clock=lambda: now[0])
    first = reader.read()
    assert len(first) == 2
    assert first[0]["balance"] == 8264.94
    assert first[0]["monthly_quota"] == 2500.0
    assert first[0]["remaining_pct"] == 330.6
    assert first[0]["used_pct"] == 0.0
    assert first[1]["balance"] == 2500.0
    assert first[1]["remaining_pct"] == 100.0
    assert first[1]["used_pct"] == 0.0
    assert None in seen_envs and str(adc) in seen_envs

    # Second read within TTL returns cached result without calling subprocess again
    now[0] += 60.0
    second = reader.read()
    assert second == first
    assert calls[0] == 2


def test_menubar_renders_colab_rows_under_each_gemini_slot() -> None:
    report = {
        "claude": {"windows": [], "error": None},
        "codex": {"windows": [], "error": None},
        "gemini": {"email": "billpratt99@gmail.com", "windows": [], "error": None},
        "gemini_extra": [
            {"key": "gemini-2", "name": "Gemini 2 · johnpratt439@gmail.com (ThinkPad)", "email": "johnpratt439@gmail.com", "windows": [], "error": None},
            {"key": "gemini-3", "name": "Gemini 3 · xxth3xb1llyxx@gmail.com (Laptop)", "email": "xxth3xb1llyxx@gmail.com", "windows": [], "error": None},
        ],
    }
    colab = [
        {"key": "colab-1", "email": "billpratt99@gmail.com", "balance": 2100.0, "monthly_quota": 2500.0, "rate_per_hr": 2.73, "active_runtimes": 1, "ok": True, "error": None},
        {"key": "colab-2", "email": "johnpratt439@gmail.com", "balance": 1162.6, "monthly_quota": 2500.0, "rate_per_hr": 0.0, "active_runtimes": 0, "ok": True, "error": None},
        {"key": "colab-3", "email": "xxth3xb1llyxx@gmail.com", "balance": 250.0, "monthly_quota": 2500.0, "rate_per_hr": 0.0, "active_runtimes": 0, "ok": True, "error": None},
    ]
    menu = menubar.fill(NSMenu.alloc().init(), report, colab=colab)
    # Extract all label/value text from rendered NSView rows
    rendered = []
    for item in menu.itemArray():
        v = item.view()
        if v is not None:
            texts = [str(sub.stringValue()) for sub in v.subviews() if hasattr(sub, "stringValue")]
            rendered.append(" | ".join(texts))
    joined = "\n".join(rendered)
    assert "Colab | 84% left | 1 GPU · 2.7/hr" in joined
    assert "Colab | 47% left | idle" in joined
    assert "Colab | 10% left | idle" in joined

    # Warning/depleted color thresholds trigger via used_pct (90% used -> orange; 100% used -> red)
    _, _, _, used_low = menubar.colab_metric(colab[2])
    assert used_low == 90.0
    _, _, _, used_zero = menubar.colab_metric({"balance": 0.0, "monthly_quota": 2500.0})
    assert used_zero == 100.0
