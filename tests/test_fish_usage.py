"""Tests for Fish Audio wallet/package quota reading (all HTTP/envchain calls mocked)."""

import pytest

import fish_usage
from fish_usage import FishUsage, fetch_account


def test_fetch_account_parses_api_credit_and_monthly_package():
    def fake_get(url: str, key: str) -> dict:
        assert key == "secret-1"
        if url.endswith("/wallet/self/api-credit"):
            return {"available_credit": "66.043640", "cumulative_top_up": "100"}
        if url.endswith("/wallet/self/package"):
            return {"type": "plus", "total": 250000, "balance": 200000, "extra_balance": 10000,
                    "current_period_end": "2026-12-23T12:16:34Z"}
        raise AssertionError(url)

    data = fetch_account("Fish Audio", "secret-1", get_json=fake_get)
    assert data["ok"] is True
    assert data["available_credit"] == pytest.approx(66.04364)
    assert data["cumulative_top_up"] == pytest.approx(100.0)
    assert data["package_type"] == "plus"
    assert data["package_balance"] == 210000
    assert data["package_total"] == 250000
    assert data["resets_at"] is not None
    assert data["used"] == pytest.approx(33.95636, abs=0.01)


def test_fish_usage_caches_within_ttl_and_keeps_last_good_reading_on_error():
    now = [1000.0]
    calls = []

    def fake_fetch(name: str, key: str) -> dict:
        calls.append((name, key))
        if len(calls) == 1:
            return {"name": name, "ok": True, "error": None, "checked_at": now[0],
                    "available_credit": 50.0, "cumulative_top_up": 100.0, "package_type": "plus",
                    "package_balance": 250000, "package_total": 250000, "resets_at": None, "used": 50.0}
        raise RuntimeError("Fish Audio API said 503")

    reader = FishUsage(keys_fn=lambda: [("Fish Audio", "k1")], fetch_fn=fake_fetch, ttl=120, now_fn=lambda: now[0])
    first = reader.read()
    assert len(calls) == 1
    assert first[0]["available_credit"] == 50.0

    # Within TTL: served from cache
    now[0] += 30
    assert reader.read()[0]["available_credit"] == 50.0
    assert len(calls) == 1

    # Past TTL and API errors: preserves last good numbers + attaches error
    now[0] += 120
    stale = reader.read()
    assert len(calls) == 2
    assert stale[0]["available_credit"] == 50.0
    assert stale[0]["error"] == "Fish Audio API said 503"
