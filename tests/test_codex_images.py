"""Tests for codex_images.py: the day's count of Codex pictures the pipelines keep, starting again each day."""
import json
import subprocess
from datetime import date, datetime, timedelta
from types import SimpleNamespace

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


def test_each_login_keeps_its_own_count_beside_the_days_total(tmp_path):
    path = tmp_path / "codex_images.json"
    assert codex_images.record(path=path, account=".codex-images") == 1
    assert codex_images.record(3, path=path, account=".codex-images-2") == 3
    assert codex_images.record(path=path) == 5  # every login's
    now = datetime.now()
    assert codex_images.today(path, now, account=".codex-images-2")["count"] == 3
    assert codex_images.today(path, now, account=".codex-images-2", more=10)["count"] == 13
    assert codex_images.today(path, now, account=".codex-images-3")["count"] == 0


def test_the_thinkpads_count_is_read_over_ssh_today_s_only():
    now = datetime(2026, 12, 19, 18, 0)

    def kept(found):
        return lambda *args, **kwargs: SimpleNamespace(stdout=json.dumps(found))

    def unreachable(*args, **kwargs):
        raise subprocess.TimeoutExpired("ssh", 30)

    today = {"date": "2026-12-19", "count": 9, "accounts": {".codex-images-3": 9}}
    assert codex_images.remote_today(now=now, run=kept(today)) == {".codex-images-3": 9}
    assert codex_images.remote_today(now=now, run=kept({**today, "date": "2026-12-18"})) == {}
    assert codex_images.remote_today(now=now, run=unreachable) == {}
