"""Tests for codex_images.py: the day's count of Codex pictures the pipelines keep, starting again each day."""
from datetime import date, datetime, timedelta

import codex_images


def test_each_picture_adds_to_the_days_count(tmp_path):
    path = tmp_path / "codex_images.json"
    assert [codex_images.record(path=path) for _ in range(3)] == [1, 2, 3]
    assert codex_images.record(5, path=path) == 8


def test_a_new_day_starts_from_nothing(tmp_path):
    path = tmp_path / "codex_images.json"
    codex_images.record(40, path=path, day=date(2026, 11, 9))
    assert codex_images.record(path=path, day=date(2026, 11, 10)) == 1


def test_today_is_the_count_against_the_limit_until_midnight(tmp_path):
    path = tmp_path / "codex_images.json"
    now = datetime(2026, 11, 10, 1, 30)
    codex_images.record(400, path=path, day=now.date())
    assert codex_images.today(path, now) == {"count": 400, "limit": codex_images.LIMIT,
                                             "used": 100 * 400 / codex_images.LIMIT,
                                             "resets_at": datetime(2026, 11, 11).timestamp()}
    assert codex_images.today(path, now + timedelta(days=1))["count"] == 0  # yesterday's count doesn't carry over


def test_no_count_yet_or_one_it_cant_read_is_nothing(tmp_path):
    path = tmp_path / "codex_images.json"
    assert codex_images.today(path)["count"] == 0
    path.write_text("not json")
    assert codex_images.today(path)["count"] == 0
    assert codex_images.record(path=path) == 1
