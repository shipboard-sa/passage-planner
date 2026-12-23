"""Tests for distance-to-land and off-sea track (TODO-046b).

Purpose: tile seams are not coast, distances and crossings are right, and the
    briefing prints them.
Version: v1 (2026-12-02)
Scope: TEST - passage-planner hydro subsystem and briefing section 5g.
Architecture: writes synthetic split water-polygon tiles (same overlap and x/y
    fields as the OSM dataset) to a GeoPackage in tmp_path. No chart store, no
    network. Skipped when pyogrio is not installed (CI without [charts] extras).
Invocation: pytest tests/test_landdist.py
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest

pyogrio_raw = pytest.importorskip("pyogrio.raw")

import numpy as np  # noqa: E402
from shapely import to_wkb  # noqa: E402
from shapely.geometry import box  # noqa: E402
from shapely.ops import unary_union  # noqa: E402

from passage_planner.errors import HydroError  # noqa: E402
from passage_planner.hydro.coast import REGIONAL_GPKG_NAME  # noqa: E402
from passage_planner.hydro.landdist import (  # noqa: E402
    LandIndex,
    route_land_report,
)
from passage_planner.passage import PassagePlan  # noqa: E402
from passage_planner.route import Route, parse_gpx  # noqa: E402

DEPART = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)

# lon/lat boxes: a mainland north of 26.8 N and a small island across a tile seam
MAINLAND = box(-91.0, 26.8, -86.0, 28.0)
ISLAND = box(-89.02, 25.40, -88.98, 25.45)


def write_tiles(
    directory: Path, xs: Sequence[int], ys: Sequence[int], land: Sequence[object]
) -> Path:
    """Sea tiles cut and overlapped the way water-polygons-split-4326 is."""
    ground = unary_union(list(land))
    shapes: list[bytes] = []
    tile_x: list[int] = []
    tile_y: list[int] = []
    for x in xs:
        for y in ys:
            over = 0.0005 / math.cos(math.radians(y + 0.5))
            sea = box(x - over, y - 0.0005, x + 1 + over, y + 1.0005).difference(ground)
            if sea.is_empty:
                continue
            for part in getattr(sea, "geoms", [sea]):
                shapes.append(to_wkb(part))
                tile_x.append(x)
                tile_y.append(y)
    pyogrio_raw.write(
        str(directory / REGIONAL_GPKG_NAME),
        np.array(shapes, dtype=object),
        [np.array(tile_x, dtype=np.int32), np.array(tile_y, dtype=np.int32)],
        ["x", "y"],
        crs="EPSG:4326",
        geometry_type="Polygon",
        driver="GPKG",
    )
    return directory


@pytest.fixture()
def sea(tmp_path: Path) -> Path:
    return write_tiles(tmp_path, range(-92, -86), range(23, 28), [MAINLAND, ISLAND])


def _route(tmp_path: Path, points: list[tuple[float, float]]) -> Route:
    body = "".join(
        f'<rtept lat="{lat}" lon="{lon}"><name>P{i}</name></rtept>'
        for i, (lat, lon) in enumerate(points)
    )
    gpx = tmp_path / "r.gpx"
    gpx.write_text(
        '<?xml version="1.0"?><gpx xmlns="http://www.topografix.com/GPX/1/1">'
        f"<rte><name>T</name>{body}</rte></gpx>",
        encoding="utf-8",
    )
    return parse_gpx(gpx)


def test_tile_seams_are_not_coast(sea: Path) -> None:
    index = LandIndex.load(sea, [(25.0, -89.5), (26.0, -88.5)])
    # right beside the seams at 25 N and 90 W: the nearest land is far away
    fix = index.fix(25.0006, -90.0006)
    assert fix is not None and fix.in_sea and not fix.at_least
    assert fix.distance_nm > 50.0


def test_distance_to_the_mainland_coast(sea: Path) -> None:
    index = LandIndex.load(sea, [(26.0, -90.5)])
    fix = index.fix(26.2, -90.5)
    assert fix is not None
    assert fix.distance_nm == pytest.approx((26.8 - 26.2) * 60.0, abs=0.01)
    assert fix.land_lat == pytest.approx(26.8, abs=1e-6)
    assert fix.land_lon == pytest.approx(-90.5, abs=1e-6)


def test_distance_to_an_island_cut_by_a_seam(sea: Path) -> None:
    index = LandIndex.load(sea, [(25.4, -89.0)])
    fix = index.fix(25.30, -89.0)
    assert fix is not None
    assert fix.distance_nm == pytest.approx(6.0, abs=0.01)


def test_point_on_land_is_distance_zero(sea: Path) -> None:
    index = LandIndex.load(sea, [(25.4, -89.0)])
    for lat, lon in ((27.2, -89.5), (25.42, -89.0)):
        fix = index.fix(lat, lon)
        assert fix is not None
        assert not fix.in_sea and fix.distance_nm == 0.0


def test_no_coast_inside_what_was_read_is_a_floor(tmp_path: Path) -> None:
    open_sea = write_tiles(tmp_path, range(-92, -86), range(23, 27), [box(0, 0, 1, 1)])
    index = LandIndex.load(open_sea, [(25.0, -89.0)], search_nm=30.0)
    fix = index.fix(25.0, -89.0)
    assert fix is not None
    assert fix.at_least and fix.distance_nm == pytest.approx(30.0, abs=0.5)
    assert index.fix(10.0, -60.0) is None  # outside what was read


def test_load_errors(tmp_path: Path, sea: Path) -> None:
    with pytest.raises(HydroError, match="not found"):
        LandIndex.load(tmp_path / "nowhere", [(25.0, -89.0)])
    with pytest.raises(HydroError, match="coverage"):
        LandIndex.load(sea, [(50.0, 0.0)])


def test_off_sea_parts_find_the_island_and_ignore_seams(sea: Path) -> None:
    index = LandIndex.load(sea, [(25.4, -89.0)])
    assert index.off_sea_parts(24.9, -90.5, 25.1, -89.5) == []  # crosses two seams
    parts = index.off_sea_parts(25.30, -89.0, 25.55, -89.0)
    assert len(parts) == 1
    t0, t1 = parts[0]
    assert t0 == pytest.approx(0.4, abs=1e-3) and t1 == pytest.approx(0.6, abs=1e-3)


def test_route_report(tmp_path: Path, sea: Path) -> None:
    # from inside the mainland, south past 12 NM, then north across the island
    route = _route(tmp_path, [(26.9, -90.5), (25.30, -90.5), (25.30, -89.0), (25.55, -89.0)])
    index = LandIndex.load(sea, [(w.lat, w.lon) for w in route.waypoints])
    report = route_land_report(index, PassagePlan(route, DEPART, 6.0))

    departure, crossing = report.runs
    assert departure.at_departure and not departure.at_arrival
    assert departure.length_nm == pytest.approx(6.0, abs=0.05)
    assert not crossing.at_departure and not crossing.at_arrival
    assert crossing.length_nm == pytest.approx(3.0, abs=0.05)
    assert (crossing.from_name, crossing.to_name) == ("P2", "P3")

    first = report.offshore[0]
    # 6 NM inland, then 12 NM of sea before the limit
    assert first.start_nm == pytest.approx(18.0, abs=0.1)
    assert (first.start_eta - DEPART).total_seconds() / 3600 == pytest.approx(3.0, abs=0.05)
    far = report.farthest_between(0.0, route.total_nm)
    assert far is not None and far.fix is not None and far.fix.distance_nm > 80.0
    # the island ends the offshore time on the way in
    assert report.offshore[-1].end_nm < crossing.start_nm - 11.0
    assert report.unchecked_nm == 0.0


def test_route_leaving_the_data_is_counted_not_judged(tmp_path: Path, sea: Path) -> None:
    route = _route(tmp_path, [(25.0, -89.5), (25.0, -89.4), (45.0, -89.4)])
    index = LandIndex.load(sea, [(25.0, -89.5), (25.0, -89.4)])
    report = route_land_report(index, PassagePlan(route, DEPART, 6.0), step_nm=50.0)
    assert report.unchecked_nm == pytest.approx(route.legs[1].distance_nm)
    assert report.samples[-1].beyond(12.0) is None


def test_briefing_prints_distance_from_land(tmp_path: Path) -> None:
    from dataclasses import replace

    from test_briefing import _inputs, _section

    from passage_planner.briefing import build_briefing

    inputs = _inputs()
    # a mainland well north of the fixture route and an island on its second leg
    chart = write_tiles(
        tmp_path, range(-91, -86), range(27, 32),
        [box(-92.0, 30.9, -85.0, 33.0), box(-88.81, 30.20, -88.79, 30.27)],
    )
    index = LandIndex.load(chart, [(w.lat, w.lon) for w in inputs.plan.route.waypoints])
    report = route_land_report(index, inputs.plan, inputs.analysis.leg_speeds)
    md = build_briefing(replace(inputs, land=report))

    assert "### 5g. Distance from land (OpenStreetMap coastline)" in _section(md, 5)
    assert "**From land:** more than 12 NM off for" in _section(md, 4)
    assert "Track leaves OpenStreetMap sea water in 1 place" in _section(md, 1)
    assert "⚠️ Track leaves OSM sea water" in _section(md, 4)
    assert "| ⚠️ en route |" in md
    assert "© OpenStreetMap contributors" in md


def test_briefing_without_a_report_says_nothing() -> None:
    from test_briefing import _inputs

    from passage_planner.briefing import build_briefing

    md = build_briefing(_inputs())
    assert "5g." not in md and "**From land:**" not in md
