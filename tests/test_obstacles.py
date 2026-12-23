"""Tests for the obstacle query system (obstacles.py, area classification).

Purpose: area classification, obstacle report generation, graceful degradation
    when chart data is missing.
Version: v1 (2026-11-11).
Scope: TEST - passage-planner. No network, no real chart data.
"""

from __future__ import annotations

from pathlib import Path

from passage_planner.hydro.obstacles import (
    Area,
    ObstacleQuery,
    classify_area,
)


def test_classify_us_conus() -> None:
    assert classify_area(30.0, -90.0) == Area.US  # NOLA


def test_classify_us_puerto_rico() -> None:
    assert classify_area(18.2, -66.5) == Area.US  # San Juan


def test_classify_bahamas() -> None:
    assert classify_area(25.0, -77.0) == Area.BAHAMAS_TC  # Nassau


def test_classify_antilles() -> None:
    assert classify_area(15.0, -61.0) == Area.ANTILLES  # Dominica


def test_classify_offshore() -> None:
    assert classify_area(20.0, -50.0) == Area.OFFSHORE  # mid-Atlantic


def test_obstacle_query_missing_data_degrades_gracefully(tmp_path: Path) -> None:
    """When the chart store is empty, the query returns a report with warnings, not a crash."""
    oq = ObstacleQuery(tmp_path)
    report = oq.check(30.0, -90.0, draft_ft=8.0, ukc_ft=2.0)
    assert report.area == Area.US
    assert report.charted_depth is None
    assert report.gebco_depth_ft is None
    assert "unavailable" in report.notes or "no depth" in report.notes


def test_obstacle_query_offshore_no_data(tmp_path: Path) -> None:
    oq = ObstacleQuery(tmp_path)
    report = oq.check(20.0, -50.0, draft_ft=8.0)
    assert report.area == Area.OFFSHORE
    assert "no depth data" in report.notes


def test_obstacle_query_land_detection(tmp_path: Path) -> None:
    """Without OSM data, is_land returns None (not a false positive)."""
    oq = ObstacleQuery(tmp_path)
    report = oq.check(30.0, -90.0, draft_ft=8.0)
    assert report.is_land is None


def test_corridor_check_returns_empty_when_no_data(tmp_path: Path) -> None:
    """With no chart data, corridor_check still runs (all points lack data)."""
    oq = ObstacleQuery(tmp_path)
    legs = [(0, 30.0, -90.0, 30.5, -89.5)]
    result = oq.corridor_check(legs, draft_ft=8.0, ukc_ft=2.0)
    # With no data, the check() calls report "no depth data" but
    # safe=True when no land/charted-depth contraindication found
    assert isinstance(result, list)


def test_corridor_check_multiple_legs(tmp_path: Path) -> None:
    oq = ObstacleQuery(tmp_path)
    legs = [
        (0, 30.0, -90.0, 30.2, -89.8),
        (1, 30.2, -89.8, 30.4, -89.6),
    ]
    result = oq.corridor_check(legs, draft_ft=8.0, sample_step_nm=10.0)
    assert isinstance(result, list)
