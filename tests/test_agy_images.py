"""Tests for agy_images.py: rolling 5-hour agy picture count with cross-platform locking (no top-level fcntl)."""
import ast
from pathlib import Path

import agy_images


def test_agy_images_has_no_posix_only_fcntl_import():
    source = Path(agy_images.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    imports = [
        node.names[0].name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
    ]
    assert "fcntl" not in imports


def test_record_and_rolling_window_drop_expired_entries(tmp_path):
    path = tmp_path / "agy_images.json"
    t0 = 1_700_000_000.0
    assert agy_images.record(3, path=path, now=t0) == 3
    assert agy_images.record(2, path=path, now=t0 + 60.0) == 5
    w = agy_images.window(path=path, now=t0 + 120.0)
    assert w["count"] == 5
    assert w["limit"] == agy_images.LIMIT
    assert w["frees_at"] == t0 + agy_images.WINDOW
    # After 5 hours + 1s, the first 3 expire and only the 2 from t0+60 remain
    w2 = agy_images.window(path=path, now=t0 + agy_images.WINDOW + 1.0)
    assert w2["count"] == 2
