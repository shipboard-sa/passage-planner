"""Tests for passage_planner.synoptic (synoptic chart SVG rendering)
and the synoptic grid helpers in passage_planner.weather.field."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from passage_planner import parse_gpx
from passage_planner.route import Route
from passage_planner.synoptic import (
    _barb,
    _grid_lines,
    _isobars,
    _pressure_centers,
    _route_track,
    _viewport,
    _wind_barbs,
    render_chart,
)
from passage_planner.weather.field import (
    _frange,
    _synoptic_grid_from_json,
    _synoptic_grid_to_json,
    synoptic_grid_points,
)
from passage_planner.weather.model import SynopticGrid

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

FIXTURES = Path(__file__).resolve().parent / "fixtures"
T0 = datetime(2026, 3, 15, 12, 0, tzinfo=UTC)


def _route() -> Route:
    return parse_gpx(FIXTURES / "nola_to_gulfport.gpx")


def _grid_3x3() -> SynopticGrid:
    """3x3 grid with a known pressure pattern - center cell is a high."""
    return SynopticGrid(
        valid_time=T0,
        model="gfs_seamless",
        lats=(28.0, 29.0, 30.0),
        lons=(-91.0, -90.0, -89.0),
        pressure_hpa=(
            (1010.0, 1012.0, 1010.0),
            (1012.0, 1020.0, 1012.0),
            (1010.0, 1012.0, 1010.0),
        ),
        wind_speed_kn=(
            (10.0, 15.0, 10.0),
            (5.0, 0.0, 5.0),
            (10.0, 15.0, 10.0),
        ),
        wind_from_deg=(
            (180.0, 270.0, 0.0),
            (90.0, None, 270.0),
            (0.0, 90.0, 180.0),
        ),
    )


def _grid_uniform(p: float = 1013.0) -> SynopticGrid:
    """5x5 uniform-pressure grid - no H/L centers, straight isobars."""
    lats = tuple(float(i) for i in range(25, 30))
    lons = tuple(float(i) for i in range(-92, -87))
    n = len(lats)
    m = len(lons)
    return SynopticGrid(
        valid_time=T0,
        model="gfs_seamless",
        lats=lats,
        lons=lons,
        pressure_hpa=tuple(tuple(p for _ in range(m)) for _ in range(n)),
        wind_speed_kn=tuple(tuple(10.0 for _ in range(m)) for _ in range(n)),
        wind_from_deg=tuple(tuple(180.0 for _ in range(m)) for _ in range(n)),
    )


def _grid_with_gradient() -> SynopticGrid:
    """5x5 grid with a south-to-north pressure gradient crossing 1012-1024."""
    lats = tuple(float(i) for i in range(25, 30))
    lons = tuple(float(i) for i in range(-92, -87))
    n = len(lats)
    m = len(lons)
    return SynopticGrid(
        valid_time=T0,
        model="gfs_seamless",
        lats=lats,
        lons=lons,
        pressure_hpa=tuple(
            tuple(1012.0 + i * 3.0 for _ in range(m)) for i in range(n)
        ),
        wind_speed_kn=tuple(tuple(15.0 for _ in range(m)) for _ in range(n)),
        wind_from_deg=tuple(tuple(270.0 for _ in range(m)) for _ in range(n)),
    )


# ---------------------------------------------------------------------------
# _frange
# ---------------------------------------------------------------------------


def test_frange_simple():
    vals = _frange(0.0, 3.0, 1.0)
    assert vals == [0.0, 1.0, 2.0, 3.0]


def test_frange_fractional():
    vals = _frange(0.0, 1.0, 0.5)
    assert vals == [0.0, 0.5, 1.0]


def test_frange_negative():
    vals = _frange(-2.0, 0.0, 1.0)
    assert vals == [-2.0, -1.0, 0.0]


# ---------------------------------------------------------------------------
# synoptic_grid_points
# ---------------------------------------------------------------------------


def test_synoptic_grid_points_dimensions():
    route = _route()
    lats, lons, pts = synoptic_grid_points(route, margin_deg=5.0, step_deg=1.0)
    assert len(pts) == len(lats) * len(lons)
    assert all(isinstance(p, tuple) and len(p) == 2 for p in pts)


def test_synoptic_grid_points_centers_on_route():
    route = _route()
    lats, lons, _ = synoptic_grid_points(route, margin_deg=5.0, step_deg=1.0)
    center_lat = (29.0 + 30.0) / 2
    center_lon = (-90.0 + -88.0) / 2
    assert min(lats) <= center_lat - 4.0
    assert max(lats) >= center_lat + 4.0
    assert min(lons) <= center_lon - 4.0
    assert max(lons) >= center_lon + 4.0


def test_synoptic_grid_points_smaller_margin():
    route = _route()
    _, _, pts_big = synoptic_grid_points(route, margin_deg=5.0, step_deg=1.0)
    _, _, pts_small = synoptic_grid_points(route, margin_deg=2.0, step_deg=1.0)
    assert len(pts_small) < len(pts_big)


def test_synoptic_grid_points_finer_step():
    route = _route()
    _, _, pts_coarse = synoptic_grid_points(route, margin_deg=3.0, step_deg=2.0)
    _, _, pts_fine = synoptic_grid_points(route, margin_deg=3.0, step_deg=1.0)
    assert len(pts_fine) > len(pts_coarse)


# ---------------------------------------------------------------------------
# Cache round-trip
# ---------------------------------------------------------------------------


def test_synoptic_grid_cache_round_trip():
    grid = _grid_3x3()
    raw = _synoptic_grid_to_json(grid)
    restored = _synoptic_grid_from_json(raw)
    assert restored.valid_time == grid.valid_time
    assert restored.model == grid.model
    assert restored.lats == grid.lats
    assert restored.lons == grid.lons
    assert restored.pressure_hpa == grid.pressure_hpa
    assert restored.wind_speed_kn == grid.wind_speed_kn
    assert restored.wind_from_deg == grid.wind_from_deg


def test_synoptic_grid_cache_handles_none():
    grid = SynopticGrid(
        valid_time=T0, model="test",
        lats=(28.0, 29.0), lons=(-90.0, -89.0),
        pressure_hpa=((1013.0, None), (None, 1010.0)),
        wind_speed_kn=((None, 10.0), (5.0, None)),
        wind_from_deg=((None, 180.0), (90.0, None)),
    )
    raw = _synoptic_grid_to_json(grid)
    restored = _synoptic_grid_from_json(raw)
    assert restored.pressure_hpa == grid.pressure_hpa
    assert restored.wind_speed_kn == grid.wind_speed_kn
    assert restored.wind_from_deg == grid.wind_from_deg


# ---------------------------------------------------------------------------
# Viewport projection
# ---------------------------------------------------------------------------


def test_viewport_corners():
    grid = _grid_3x3()
    vp = _viewport(grid)
    assert vp.x(min(grid.lons)) == pytest.approx(vp.x0)
    assert vp.x(max(grid.lons)) == pytest.approx(vp.x0 + vp.pw)
    assert vp.y(max(grid.lats)) == pytest.approx(vp.y0)
    assert vp.y(min(grid.lats)) == pytest.approx(vp.y0 + vp.ph)


def test_viewport_midpoint():
    grid = _grid_3x3()
    vp = _viewport(grid)
    mid_lon = (min(grid.lons) + max(grid.lons)) / 2
    mid_lat = (min(grid.lats) + max(grid.lats)) / 2
    assert vp.x(mid_lon) == pytest.approx(vp.x0 + vp.pw / 2)
    assert vp.y(mid_lat) == pytest.approx(vp.y0 + vp.ph / 2)


# ---------------------------------------------------------------------------
# Grid lines
# ---------------------------------------------------------------------------


def test_grid_lines_has_lat_lon_labels():
    vp = _viewport(_grid_3x3())
    svg = _grid_lines(vp)
    assert "°N" in svg or "°S" in svg
    assert "°W" in svg or "°E" in svg
    assert "<line" in svg


# ---------------------------------------------------------------------------
# Isobars
# ---------------------------------------------------------------------------


def test_isobars_gradient_produces_contour_paths():
    grid = _grid_with_gradient()
    vp = _viewport(grid)
    svg = _isobars(grid, vp)
    assert '<path d="M' in svg
    assert 'class="iso"' in svg


def test_isobars_uniform_is_empty():
    grid = _grid_uniform(1012.0)
    vp = _viewport(grid)
    svg = _isobars(grid, vp)
    assert 'class="iso"' not in svg


def test_isobars_all_none_returns_comment():
    grid = SynopticGrid(
        valid_time=T0, model="test",
        lats=(28.0, 29.0, 30.0), lons=(-91.0, -90.0, -89.0),
        pressure_hpa=tuple(tuple(None for _ in range(3)) for _ in range(3)),
        wind_speed_kn=tuple(tuple(10.0 for _ in range(3)) for _ in range(3)),
        wind_from_deg=tuple(tuple(180.0 for _ in range(3)) for _ in range(3)),
    )
    vp = _viewport(grid)
    svg = _isobars(grid, vp)
    assert "no pressure data" in svg


def test_isobars_labels_at_4hpa_intervals():
    grid = _grid_with_gradient()
    vp = _viewport(grid)
    svg = _isobars(grid, vp)
    assert "1012" in svg or "1016" in svg or "1020" in svg


# ---------------------------------------------------------------------------
# Pressure centers
# ---------------------------------------------------------------------------


def test_pressure_centers_detects_high():
    grid = _grid_3x3()
    vp = _viewport(grid)
    svg = _pressure_centers(grid, vp)
    assert ">H<" in svg
    assert 'class="ch"' in svg
    assert "1020" in svg


def test_pressure_centers_no_center_on_uniform():
    grid = _grid_uniform()
    vp = _viewport(grid)
    svg = _pressure_centers(grid, vp)
    assert ">H<" not in svg
    assert ">L<" not in svg


def test_pressure_centers_detects_low():
    grid = SynopticGrid(
        valid_time=T0, model="test",
        lats=(28.0, 29.0, 30.0), lons=(-91.0, -90.0, -89.0),
        pressure_hpa=(
            (1020.0, 1018.0, 1020.0),
            (1018.0, 1008.0, 1018.0),
            (1020.0, 1018.0, 1020.0),
        ),
        wind_speed_kn=tuple(tuple(10.0 for _ in range(3)) for _ in range(3)),
        wind_from_deg=tuple(tuple(180.0 for _ in range(3)) for _ in range(3)),
    )
    vp = _viewport(grid)
    svg = _pressure_centers(grid, vp)
    assert ">L<" in svg
    assert 'class="clo"' in svg
    assert "1008" in svg


# ---------------------------------------------------------------------------
# Wind barbs
# ---------------------------------------------------------------------------


def test_barb_calm():
    svg = _barb(1.0, 0.0, 100.0, 100.0)
    assert "<circle" in svg
    assert 'class="bc"' in svg


def test_barb_5kn():
    svg = _barb(5.0, 180.0, 100.0, 100.0)
    assert "<line" in svg
    assert 'class="bs"' in svg


def test_barb_15kn_has_long_and_short():
    svg = _barb(15.0, 270.0, 100.0, 100.0)
    assert 'class="bs"' in svg
    assert 'class="bl"' in svg


def test_barb_50kn_has_pennant():
    svg = _barb(50.0, 0.0, 100.0, 100.0)
    assert "<polygon" in svg
    assert 'class="bp"' in svg


def test_barb_65kn_has_pennant_and_long():
    svg = _barb(65.0, 90.0, 100.0, 100.0)
    assert "<polygon" in svg
    assert 'class="bl"' in svg


def test_barb_staff_direction_north():
    svg = _barb(10.0, 0.0, 100.0, 100.0)
    assert 'x1="100.0" y1="100.0"' in svg


def test_wind_barbs_thinning():
    grid = _grid_3x3()
    vp = _viewport(grid)
    svg_all = _wind_barbs(grid, vp, thin=1)
    svg_thin = _wind_barbs(grid, vp, thin=2)
    assert svg_all.count("<line") >= svg_thin.count("<line")


# ---------------------------------------------------------------------------
# Route track
# ---------------------------------------------------------------------------


def test_route_track_contains_route():
    route = _route()
    vp = _viewport(_grid_3x3())
    svg = _route_track(route, vp)
    assert '<path d="M' in svg
    assert 'class="rt"' in svg
    assert '<circle' in svg
    assert 'class="rw"' in svg


def test_route_track_empty_route():
    route = Route(name="empty", waypoints=(), legs=())
    vp = _viewport(_grid_3x3())
    svg = _route_track(route, vp)
    assert svg == ""


# ---------------------------------------------------------------------------
# Full chart rendering
# ---------------------------------------------------------------------------


def test_render_chart_produces_valid_svg():
    grid = _grid_3x3()
    route = _route()
    svg = render_chart(grid, route, day_num=1)
    assert svg.startswith("<svg")
    assert svg.strip().endswith("</svg>")
    assert "viewBox" in svg
    assert "<style>" in svg


def test_render_chart_includes_day_number():
    grid = _grid_3x3()
    svg = render_chart(grid, _route(), day_num=2)
    assert "Day 2:" in svg


def test_render_chart_includes_model_name():
    grid = _grid_3x3()
    svg = render_chart(grid, _route())
    assert "gfs_seamless" in svg


def test_render_chart_includes_timestamp():
    grid = _grid_3x3()
    svg = render_chart(grid, _route())
    assert "15 Mar" in svg
    assert "1200Z" in svg


def test_render_chart_gradient_has_all_layers():
    grid = _grid_with_gradient()
    svg = render_chart(grid, _route())
    assert 'class="iso"' in svg
    assert 'class="bs"' in svg
    assert 'class="rt"' in svg


# ---------------------------------------------------------------------------
# Briefing integration — _synoptic_charts()
# ---------------------------------------------------------------------------


def test_briefing_synoptic_empty_grids():
    from passage_planner.briefing import _synoptic_charts
    from passage_planner.passage import PassagePlan

    route = _route()
    plan = PassagePlan(route=route, depart_utc=T0, planning_speed_kn=6.0)

    attrs = {"synoptic_grids": (), "frontal_analyses": (), "coastline_polys": None, "plan": plan}
    stub = type("Stub", (), attrs)()
    # the chart links need no fetched grids, so a failed fetch still leaves them
    text = "\n".join(_synoptic_charts(stub))  # type: ignore[arg-type]
    assert "A_sfc_full_ocean_color.png" in text and "Atl_Tropics.gif" in text


def test_briefing_synoptic_with_grids():
    from passage_planner.briefing import _synoptic_charts
    from passage_planner.passage import PassagePlan

    route = _route()
    grid = _grid_3x3()
    plan = PassagePlan(route=route, depart_utc=T0, planning_speed_kn=6.0)

    attrs = {
        "synoptic_grids": (grid,), "frontal_analyses": (),
        "coastline_polys": None, "plan": plan,
    }
    stub = type("Stub", (), attrs)()
    result = _synoptic_charts(stub)  # type: ignore[arg-type]
    assert any("3e. Synoptic charts" in line for line in result)
    text = "\n".join(result)
    assert "windy.com" in text and "A_sfc_full_ocean_color.png" in text
    # links only: nothing writes chart files, so the briefing must not say it does
    assert "<svg" not in text and "SVG" not in text
