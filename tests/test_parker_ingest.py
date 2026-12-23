"""Tests for passage_planner.parker_ingest (drop folder) and its use by the
briefing and dashboard. Text here is synthetic, never subscriber text."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from passage_planner.parker_ingest import drop_dir, latest, list_drops, save_drop
from passage_planner.wx_dashboard import parker_data

NOW = datetime(2027, 1, 5, 12, 0, tzinfo=UTC)
TEXT = ("Wx Update, Test, Mon4, 8am\n\nTROPICS: none expected in the basin.\n\n"
        "SYNOPSIS:\nTrades moderate.\n\nWIND:\nA: NE@10-16g22k/3-5' today.\n\nSWELLS:\nA: 3-5'.\n")


def test_save_and_pick_newest_fresh(tmp_path: Path) -> None:
    save_drop(tmp_path, TEXT + "old", received=NOW - timedelta(hours=30))
    save_drop(tmp_path, TEXT + "new", received=NOW - timedelta(hours=5))
    fresh, newest = latest(tmp_path, NOW, 48)
    assert fresh is not None and fresh.text().strip().endswith("new")
    assert newest == fresh


def test_stale_is_not_used_but_reported(tmp_path: Path) -> None:
    save_drop(tmp_path, TEXT, received=NOW - timedelta(hours=60))
    fresh, newest = latest(tmp_path, NOW, 48)
    assert fresh is None and newest is not None


def test_empty_folder_and_missing_folder(tmp_path: Path) -> None:
    assert latest(tmp_path, NOW) == (None, None)
    drop_dir(tmp_path).mkdir(parents=True)
    assert latest(tmp_path, NOW) == (None, None)


def test_message_id_is_not_saved_twice(tmp_path: Path) -> None:
    a = save_drop(tmp_path, TEXT, received=NOW, source="gmail", msg_id="19abc")
    b = save_drop(tmp_path, TEXT, received=NOW, source="gmail", msg_id="19abc")
    assert a == b and len(list_drops(tmp_path)) == 1
    assert list_drops(tmp_path)[0].msg_id == "19abc"


def test_same_second_pastes_do_not_overwrite(tmp_path: Path) -> None:
    save_drop(tmp_path, TEXT, received=NOW)
    save_drop(tmp_path, TEXT + "x", received=NOW)
    assert len(list_drops(tmp_path)) == 2


def test_hand_dropped_file_uses_mtime(tmp_path: Path) -> None:
    d = drop_dir(tmp_path)
    d.mkdir(parents=True)
    (d / "whatever.txt").write_text(TEXT, encoding="utf-8")
    assert list_drops(tmp_path)[0].source == "file"


def test_empty_text_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        save_drop(tmp_path, "  \n ")


def test_dashboard_prefers_fresh_drop_and_flags_unparsed(tmp_path: Path) -> None:
    save_drop(tmp_path, TEXT, received=datetime.now(UTC) - timedelta(hours=2))
    d = parker_data(tmp_path)
    assert d is not None and d["parsed"] is True and d["notice"] is None
    save_drop(tmp_path, "Some new layout entirely, nothing we know how to read here at all.")
    d2 = parker_data(tmp_path)
    assert d2 is not None and d2["parsed"] is False and "format changed" in d2["notice"]
    assert "new layout" in d2["body_text"]
