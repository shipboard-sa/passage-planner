"""Tests for the weather dashboard backend module and endpoint.

Purpose: Assert the dashboard data builders and GET /api/wx-dashboard.
Version: v3 (2026-12-02) - endpoint tests go through DashboardRefresher (RT-D-17).
    v2 (2026-12-02) - the endpoint tests stub Open-Meteo, WPC and the
    coastline load (the old one fetched live).
Scope: PRODUCTION - part of the passage-planner test suite.
Architecture: passage_planner.wx_dashboard and backend/main.py.
Invocation: .venv/Scripts/python.exe -m pytest tests/test_wx_dashboard.py
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from passage_planner.weather.field import dashboard_grid_points
from passage_planner.weather.model import SynopticGrid
from passage_planner.wx_dashboard import (
    _contour_paths,
    _pressure_centers,
    day_data,
    fronts_data,
    parker_data,
)

# --- Grid point generation ---


def test_dashboard_grid_points_default():
    """Default dashboard grid covers 0-55°N, 103-40°W at 1° spacing."""
    lats, lons, points = dashboard_grid_points()
    assert lats[0] == 0.0
    assert lats[-1] == 55.0
    assert lons[0] == -103.0
    assert lons[-1] == -40.0
    assert len(lats) == 56  # 0 to 55 inclusive
    assert len(lons) == 64  # -103 to -40 inclusive
    assert len(points) == 56 * 64


def test_dashboard_grid_points_custom():
    lats, lons, points = dashboard_grid_points(
        lat_min=20.0, lat_max=30.0, lon_min=-90.0, lon_max=-80.0, step_deg=2.0,
    )
    assert lats == [20.0, 22.0, 24.0, 26.0, 28.0, 30.0]
    assert lons == [-90.0, -88.0, -86.0, -84.0, -82.0, -80.0]
    assert len(points) == 6 * 6


# --- Pressure centers ---


def _make_grid(
    nr: int = 5,
    nc: int = 5,
    pressure: list[list[float]] | None = None,
) -> SynopticGrid:
    """Helper: build a small SynopticGrid for testing."""
    lats = tuple(float(i) for i in range(nr))
    lons = tuple(float(i) for i in range(nc))
    if pressure is None:
        pressure = [[1013.0] * nc for _ in range(nr)]
    return SynopticGrid(
        valid_time=datetime(2026, 11, 12, 12, tzinfo=UTC),
        model="gfs_global",
        lats=lats,
        lons=lons,
        pressure_hpa=tuple(tuple(row) for row in pressure),
        wind_speed_kn=tuple(tuple(10.0 for _ in range(nc)) for _ in range(nr)),
        wind_from_deg=tuple(tuple(180.0 for _ in range(nc)) for _ in range(nr)),
    )


def test_pressure_centers_detects_high():
    """A local maximum 3 hPa above neighbours is detected as H."""
    p = [
        [1013, 1013, 1013, 1013, 1013],
        [1013, 1013, 1013, 1013, 1013],
        [1013, 1013, 1020, 1013, 1013],
        [1013, 1013, 1013, 1013, 1013],
        [1013, 1013, 1013, 1013, 1013],
    ]
    grid = _make_grid(pressure=p)
    centers = _pressure_centers(grid)
    assert len(centers) == 1
    assert centers[0]["type"] == "H"
    assert centers[0]["lat"] == 2.0
    assert centers[0]["lon"] == 2.0
    assert centers[0]["pressure"] == 1020


def test_pressure_centers_detects_low():
    p = [
        [1013, 1013, 1013, 1013, 1013],
        [1013, 1013, 1013, 1013, 1013],
        [1013, 1013, 1003, 1013, 1013],
        [1013, 1013, 1013, 1013, 1013],
        [1013, 1013, 1013, 1013, 1013],
    ]
    grid = _make_grid(pressure=p)
    centers = _pressure_centers(grid)
    assert len(centers) == 1
    assert centers[0]["type"] == "L"
    assert centers[0]["pressure"] == 1003


def test_pressure_centers_ignores_weak():
    """A 1 hPa difference is below the 2 hPa threshold — no center."""
    p = [
        [1013, 1013, 1013, 1013, 1013],
        [1013, 1013, 1013, 1013, 1013],
        [1013, 1013, 1014, 1013, 1013],
        [1013, 1013, 1013, 1013, 1013],
        [1013, 1013, 1013, 1013, 1013],
    ]
    grid = _make_grid(pressure=p)
    centers = _pressure_centers(grid)
    assert len(centers) == 0


# --- Contour paths ---


def test_contour_paths_gradient():
    """A pressure gradient should produce isobar contour paths."""
    nr, nc = 10, 10
    pressure = [[1000.0 + i * 2.0 for _ in range(nc)] for i in range(nr)]
    grid = _make_grid(nr=nr, nc=nc, pressure=pressure)
    isobars = _contour_paths(grid)
    assert len(isobars) > 0
    for iso in isobars:
        assert iso["level"] % 4 == 0  # 4 hPa interval
        assert len(iso["paths"]) > 0


def test_contour_paths_uniform():
    """Uniform pressure produces no contours (or just one at the level)."""
    grid = _make_grid(nr=5, nc=5)  # all 1013
    isobars = _contour_paths(grid)
    # May or may not produce a single contour at exactly 1012 — either way is fine
    for iso in isobars:
        assert iso["level"] % 4 == 0


# --- day_data assembly ---


def test_day_data_structure():
    grid = _make_grid()
    result = day_data(grid, 1)
    assert result["day"] == 1
    assert "isobars" in result
    assert "centers" in result
    assert "wind" in result
    assert "pressure" in result
    assert result["wind"]["lats"] == [0.0, 1.0, 2.0, 3.0, 4.0]


# --- fronts_data ---


def test_fronts_data_flattens():
    from passage_planner.weather.model import FrontalAnalysis, FrontalBoundary

    fb = FrontalBoundary(
        front_type="cold",
        vertices=((30.0, -80.0), (35.0, -75.0)),
    )
    fa = FrontalAnalysis(fronts=(fb,), source="test")
    result = fronts_data([fa])
    assert len(result) == 1
    assert result[0]["type"] == "cold"
    assert result[0]["coords"] == [[30.0, -80.0], [35.0, -75.0]]


# --- parker_data ---


def test_parker_data_missing(tmp_path):
    """Returns None when the file doesn't exist."""
    assert parker_data(tmp_path) is None


def test_parker_data_reads(tmp_path):
    """Reads a valid parker JSON file."""
    parker_dir = tmp_path / "parker"
    parker_dir.mkdir()
    data = {
        "subject": "Wx Update, Bahamas",
        "received_utc": "2026-11-12T16:00:00+00:00",
        "body_text": "Forecast text here",
    }
    (parker_dir / "latest.json").write_text(json.dumps(data), encoding="utf-8")
    result = parker_data(tmp_path)
    assert result is not None
    assert result["subject"] == "Wx Update, Bahamas"
    assert result["body_text"] == "Forecast text here"
    assert result["age_hours"] is not None


# --- FastAPI endpoint (requires httpx + test client) ---


@pytest.fixture
def backend_main(monkeypatch, tmp_path):
    """The routing backend module: a fresh refresher that runs in line, no coastline load."""
    pytest.importorskip("fastapi")
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "backend"))
    import main

    from passage_planner.hydro import coast
    from passage_planner.wx_refresh import DashboardRefresher

    refresher = DashboardRefresher(
        tmp_path / "wx.json", main._build_dashboard, spawn=lambda work: work()
    )
    monkeypatch.setattr(main, "_DASHBOARD", refresher)
    monkeypatch.setattr(coast, "coastline_for_bbox", lambda *a, **kw: [])
    return main


def test_wx_dashboard_endpoint_responds(backend_main, monkeypatch):
    from fastapi.testclient import TestClient

    from passage_planner.weather import field, fronts

    async def grids(**kw):
        return [_make_grid()]

    async def no_fronts(panel_ids, **kw):
        return []

    monkeypatch.setattr(field, "fetch_dashboard_grids", grids)
    monkeypatch.setattr(fronts, "fetch_wpc_fronts", no_fronts)

    resp = TestClient(backend_main.app).get("/api/wx-dashboard")

    assert resp.status_code == 200
    data = resp.json()
    assert len(data["days"]) == 1
    assert data["fronts"] == []
    assert "parker" in data
    assert data["coastline"] == []


def test_wx_dashboard_fetch_failure_is_502_and_not_retried(backend_main, monkeypatch):
    from fastapi.testclient import TestClient

    from passage_planner.weather import field

    calls = []

    async def failing(**kw):
        calls.append(1)
        raise RuntimeError("HTTP 429")

    monkeypatch.setattr(field, "fetch_dashboard_grids", failing)
    client = TestClient(backend_main.app)

    assert client.get("/api/wx-dashboard").status_code == 502
    assert client.get("/api/wx-dashboard").status_code == 502
    assert len(calls) == 1
