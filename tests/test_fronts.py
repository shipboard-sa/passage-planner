"""Tests for frontal boundary parsing, rendering, and briefing integration.

Tests for passage_planner.weather.fronts (WPC parser/fetcher) and the frontal
overlay rendering in passage_planner.synoptic."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from passage_planner.synoptic import (
    _front_line,
    _frontal_boundaries,
    _interpolate_along,
    _polyline_svg_points,
    _render_cold_front,
    _render_occluded_front,
    _render_stationary_front,
    _render_trough,
    _render_warm_front,
    _semicircle_symbol,
    _triangle_symbol,
    _viewport,
    render_chart,
)
from passage_planner.weather.fronts import (
    _analysis_from_json,
    _analysis_to_json,
    panels_for_chart_times,
    parse_wpc_fronts_js,
)
from passage_planner.weather.model import FrontalAnalysis, FrontalBoundary, SynopticGrid

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

FIXTURES = Path(__file__).resolve().parent / "fixtures"
T0 = datetime(2026, 3, 15, 12, 0, tzinfo=UTC)

# Realistic WPC data sample (two cold fronts, one warm, one trough)
_SAMPLE_WPC_JS = """\
TROF.push([[[35.0,-95.0],[33.0,-93.0],[30.0,-91.0]]]);
COLD.push([[[45.0,-80.0],[40.0,-82.0],[35.0,-85.0],[30.0,-88.0]],[[50.0,-100.0],[45.0,-98.0],[40.0,-96.0]]]);
WARM.push([[[35.0,-85.0],[37.0,-82.0],[39.0,-78.0]]]);
STNRY.push([[[30.0,-75.0],[28.0,-70.0],[26.0,-65.0]]]);
OCFNT.push([]);
LOWS.push([[32.0,-90.0],[48.0,-105.0]]);
HIGHS.push([[38.0,-100.0]]);
"""

# Minimal WPC data (empty fronts)
_EMPTY_WPC_JS = """\
TROF.push([]);
COLD.push([]);
WARM.push([]);
STNRY.push([]);
OCFNT.push([]);
LOWS.push([]);
HIGHS.push([]);
"""


def _grid_3x3() -> SynopticGrid:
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


def _route():
    from passage_planner import parse_gpx
    return parse_gpx(FIXTURES / "nola_to_gulfport.gpx")


# ---------------------------------------------------------------------------
# WPC parser
# ---------------------------------------------------------------------------


class TestParseWpcFrontsJs:
    def test_sample_cold_fronts(self):
        analysis = parse_wpc_fronts_js(_SAMPLE_WPC_JS)
        cold = [f for f in analysis.fronts if f.front_type == "cold"]
        assert len(cold) == 2
        assert len(cold[0].vertices) == 4
        assert len(cold[1].vertices) == 3

    def test_sample_warm_front(self):
        analysis = parse_wpc_fronts_js(_SAMPLE_WPC_JS)
        warm = [f for f in analysis.fronts if f.front_type == "warm"]
        assert len(warm) == 1
        assert len(warm[0].vertices) == 3

    def test_sample_stationary_front(self):
        analysis = parse_wpc_fronts_js(_SAMPLE_WPC_JS)
        stnry = [f for f in analysis.fronts if f.front_type == "stationary"]
        assert len(stnry) == 1

    def test_sample_trough(self):
        analysis = parse_wpc_fronts_js(_SAMPLE_WPC_JS)
        trof = [f for f in analysis.fronts if f.front_type == "trough"]
        assert len(trof) == 1
        assert trof[0].vertices[0] == (35.0, -95.0)

    def test_sample_no_occluded(self):
        analysis = parse_wpc_fronts_js(_SAMPLE_WPC_JS)
        occl = [f for f in analysis.fronts if f.front_type == "occluded"]
        assert len(occl) == 0

    def test_lows_highs_not_included(self):
        analysis = parse_wpc_fronts_js(_SAMPLE_WPC_JS)
        types = {f.front_type for f in analysis.fronts}
        assert "lows" not in types
        assert "highs" not in types

    def test_source_attribution(self):
        analysis = parse_wpc_fronts_js(_SAMPLE_WPC_JS)
        assert "WPC" in analysis.source

    def test_empty_file_returns_no_fronts(self):
        analysis = parse_wpc_fronts_js(_EMPTY_WPC_JS)
        assert len(analysis.fronts) == 0

    def test_total_front_count(self):
        analysis = parse_wpc_fronts_js(_SAMPLE_WPC_JS)
        assert len(analysis.fronts) == 5  # 1 trough + 2 cold + 1 warm + 1 stationary

    def test_garbage_input(self):
        analysis = parse_wpc_fronts_js("not valid javascript at all")
        assert len(analysis.fronts) == 0

    def test_partial_valid_lines(self):
        text = 'COLD.push([[[30.0,-90.0],[28.0,-88.0]]]);\nBROKEN.push(invalid);'
        analysis = parse_wpc_fronts_js(text)
        assert len(analysis.fronts) == 1
        assert analysis.fronts[0].front_type == "cold"

    def test_single_point_polyline_skipped(self):
        text = 'COLD.push([[[30.0,-90.0]]]);'
        analysis = parse_wpc_fronts_js(text)
        assert len(analysis.fronts) == 0

    def test_occluded_front_parsed(self):
        text = 'OCFNT.push([[[40.0,-70.0],[38.0,-68.0],[36.0,-66.0]]]);'
        analysis = parse_wpc_fronts_js(text)
        assert len(analysis.fronts) == 1
        assert analysis.fronts[0].front_type == "occluded"


# ---------------------------------------------------------------------------
# Cache round-trip
# ---------------------------------------------------------------------------


class TestCacheRoundTrip:
    def test_round_trip(self):
        analysis = parse_wpc_fronts_js(_SAMPLE_WPC_JS)
        raw = _analysis_to_json(analysis)
        restored = _analysis_from_json(raw)
        assert len(restored.fronts) == len(analysis.fronts)
        for orig, rest in zip(analysis.fronts, restored.fronts, strict=True):
            assert orig.front_type == rest.front_type
            assert len(orig.vertices) == len(rest.vertices)

    def test_empty_round_trip(self):
        analysis = FrontalAnalysis(fronts=(), source="test")
        raw = _analysis_to_json(analysis)
        restored = _analysis_from_json(raw)
        assert len(restored.fronts) == 0


# ---------------------------------------------------------------------------
# Panel selection
# ---------------------------------------------------------------------------


class TestPanelsForChartTimes:
    def test_three_day_passage(self):
        panels = panels_for_chart_times(T0, passage_hours=72.0, max_charts=3)
        assert len(panels) == 3
        assert panels[0] == "91"  # 0h offset
        assert panels[1] == "93"  # 24h offset
        assert panels[2] == "95"  # 48h offset

    def test_short_passage_fewer_charts(self):
        panels = panels_for_chart_times(T0, passage_hours=12.0, max_charts=3)
        assert len(panels) == 1

    def test_max_charts_cap(self):
        panels = panels_for_chart_times(T0, passage_hours=200.0, max_charts=2)
        assert len(panels) == 2

    def test_single_day(self):
        panels = panels_for_chart_times(T0, passage_hours=24.0, max_charts=3)
        assert len(panels) == 2  # departure + 24h


# ---------------------------------------------------------------------------
# SVG rendering helpers
# ---------------------------------------------------------------------------


class TestInterpolateAlong:
    def test_simple_line(self):
        pts = [(0.0, 0.0), (100.0, 0.0)]
        result = _interpolate_along(pts, 20.0)
        assert len(result) > 0
        for x, _y, _nx, ny in result:
            assert 0.0 <= x <= 100.0
            assert abs(ny) > 0.5  # normal should be perpendicular

    def test_too_short_segment(self):
        pts = [(0.0, 0.0), (0.1, 0.1)]
        result = _interpolate_along(pts, 50.0)
        assert len(result) == 0

    def test_empty_polyline(self):
        result = _interpolate_along([], 10.0)
        assert result == []

    def test_single_point(self):
        result = _interpolate_along([(5.0, 5.0)], 10.0)
        assert result == []


class TestTriangleSymbol:
    def test_produces_polygon(self):
        svg = _triangle_symbol(100.0, 100.0, 0.0, -1.0, 6.0, "#2255bb")
        assert "<polygon" in svg
        assert "#2255bb" in svg

    def test_nonzero_coordinates(self):
        svg = _triangle_symbol(200.0, 150.0, 1.0, 0.0, 6.0, "#cc2200")
        assert "points=" in svg


class TestSemicircleSymbol:
    def test_produces_path(self):
        svg = _semicircle_symbol(100.0, 100.0, 0.0, -1.0, 5.0, "#cc2200")
        assert "<path" in svg
        assert "#cc2200" in svg
        assert "A" in svg  # arc command


class TestFrontLine:
    def test_simple_line(self):
        pts = [(10.0, 20.0), (30.0, 40.0)]
        svg = _front_line(pts, "#2255bb")
        assert "<path" in svg
        assert "#2255bb" in svg

    def test_dashed_line(self):
        pts = [(10.0, 20.0), (30.0, 40.0)]
        svg = _front_line(pts, "#996633", dash="6,4")
        assert "stroke-dasharray" in svg

    def test_too_few_points(self):
        svg = _front_line([(5.0, 5.0)], "#000")
        assert svg == ""


# ---------------------------------------------------------------------------
# Front type renderers
# ---------------------------------------------------------------------------


class TestColdFrontRenderer:
    def test_has_line_and_triangles(self):
        pts = [(0.0, 0.0), (50.0, 0.0), (100.0, 0.0)]
        svg = _render_cold_front(pts)
        assert "<path" in svg
        assert "<polygon" in svg
        assert "#2255bb" in svg


class TestWarmFrontRenderer:
    def test_has_line_and_semicircles(self):
        pts = [(0.0, 0.0), (50.0, 0.0), (100.0, 0.0)]
        svg = _render_warm_front(pts)
        assert "<path" in svg
        assert "A" in svg  # arc
        assert "#cc2200" in svg


class TestStationaryFrontRenderer:
    def test_has_both_symbol_types(self):
        pts = [(0.0, 0.0), (80.0, 0.0), (160.0, 0.0)]
        svg = _render_stationary_front(pts)
        assert "<polygon" in svg  # triangles
        assert "A" in svg  # semicircles


class TestOccludedFrontRenderer:
    def test_has_purple_symbols(self):
        pts = [(0.0, 0.0), (80.0, 0.0), (160.0, 0.0)]
        svg = _render_occluded_front(pts)
        assert "#7733aa" in svg


class TestTroughRenderer:
    def test_dashed_line(self):
        pts = [(0.0, 0.0), (100.0, 0.0)]
        svg = _render_trough(pts)
        assert "stroke-dasharray" in svg
        assert "#996633" in svg
        assert "<polygon" not in svg  # no symbols


# ---------------------------------------------------------------------------
# Frontal boundaries on a chart
# ---------------------------------------------------------------------------


class TestFrontalBoundaries:
    def test_renders_known_fronts(self):
        grid = _grid_3x3()
        vp = _viewport(grid)
        analysis = parse_wpc_fronts_js(_SAMPLE_WPC_JS)
        svg = _frontal_boundaries(analysis, vp)
        assert "<path" in svg
        assert "<polygon" in svg  # cold front triangles

    def test_empty_analysis_returns_empty(self):
        grid = _grid_3x3()
        vp = _viewport(grid)
        analysis = FrontalAnalysis(fronts=(), source="test")
        svg = _frontal_boundaries(analysis, vp)
        assert svg == ""

    def test_projection_uses_viewport(self):
        grid = _grid_3x3()
        vp = _viewport(grid)
        fb = FrontalBoundary(
            front_type="cold",
            vertices=((29.0, -90.0), (30.0, -89.0)),
        )
        pts = _polyline_svg_points(fb.vertices, vp)
        assert len(pts) == 2
        for x, y in pts:
            assert vp.x0 <= x <= vp.x0 + vp.pw
            assert vp.y0 <= y <= vp.y0 + vp.ph


# ---------------------------------------------------------------------------
# Full chart with fronts
# ---------------------------------------------------------------------------


class TestRenderChartWithFronts:
    def test_chart_with_fronts(self):
        grid = _grid_3x3()
        route = _route()
        analysis = parse_wpc_fronts_js(_SAMPLE_WPC_JS)
        svg = render_chart(grid, route, day_num=1, fronts=analysis)
        assert svg.startswith("<svg")
        assert svg.strip().endswith("</svg>")
        assert "clip-path" in svg
        assert "chart-clip-1" in svg

    def test_chart_without_fronts_unchanged(self):
        grid = _grid_3x3()
        route = _route()
        svg = render_chart(grid, route, day_num=1)
        assert svg.startswith("<svg")
        assert "clip-path" not in svg or "chart-clip" in svg

    def test_chart_with_none_fronts(self):
        grid = _grid_3x3()
        route = _route()
        svg = render_chart(grid, route, day_num=1, fronts=None)
        assert svg.startswith("<svg")
        assert svg.strip().endswith("</svg>")

    def test_chart_with_empty_fronts(self):
        grid = _grid_3x3()
        route = _route()
        empty = FrontalAnalysis(fronts=(), source="test")
        svg = render_chart(grid, route, day_num=1, fronts=empty)
        assert svg.startswith("<svg")


# ---------------------------------------------------------------------------
# Briefing integration
# ---------------------------------------------------------------------------


class TestBriefingSynopticWithFronts:
    def test_synoptic_with_fronts(self):
        from passage_planner.briefing import _synoptic_charts
        from passage_planner.passage import PassagePlan

        route = _route()
        grid = _grid_3x3()
        analysis = parse_wpc_fronts_js(_SAMPLE_WPC_JS)
        plan = PassagePlan(route=route, depart_utc=T0, planning_speed_kn=6.0)

        stub = type("Stub", (), {
            "synoptic_grids": (grid,),
            "frontal_analyses": (analysis,),
            "coastline_polys": None,
            "plan": plan,
        })()
        result = _synoptic_charts(stub)  # type: ignore[arg-type]
        assert any("3e. Synoptic charts" in line for line in result)
        assert any("windy.com" in line for line in result)
        assert not any("<svg" in line for line in result)

    def test_synoptic_with_fewer_fronts_than_grids(self):
        from passage_planner.briefing import _synoptic_charts
        from passage_planner.passage import PassagePlan

        route = _route()
        grid = _grid_3x3()
        plan = PassagePlan(route=route, depart_utc=T0, planning_speed_kn=6.0)

        stub = type("Stub", (), {
            "synoptic_grids": (grid, grid),
            "frontal_analyses": (),
            "coastline_polys": None,
            "plan": plan,
        })()
        result = _synoptic_charts(stub)  # type: ignore[arg-type]
        assert any("Atl_Tropics.gif" in line for line in result)
