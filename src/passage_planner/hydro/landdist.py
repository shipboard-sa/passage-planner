"""Distance to the nearest land, and where a route leaves the sea, from the
OpenStreetMap water polygons.

Purpose: sample distance-to-land along a route (how long the track is more than
    12 NM from land, how far off it gets) and report every stretch of track that
    is not in OpenStreetMap sea water (land, or water OSM does not hold as sea).
Version: v1 (2026-12-02) - TODO-046b.
Scope: PRODUCTION - passage-planner hydro subsystem.
Architecture:
    Reads the sea polygons of ``water-polygons-split-4326`` (normally the regional
    GeoPackage built by ``coast.build_regional_gpkg``) with pyogrio.raw. The
    dataset is cut into 1-degree tiles that overlap slightly; each polygon ring
    segment lying on its tile's cut line is dropped (see :func:`coast_segments`)
    and what remains is coastline. A point inside no sea polygon is "on land"
    (distance 0). OSM sea polygons stop at the coastline: lakes, rivers and most
    canals are not in them. Distances use the same local equirectangular
    projection as ``coastal.py`` (the Natural Earth distance), so the two differ
    by data only. ODbL data: read from the chart store, never copied into the repo.
Invocation: imported by service.run_brief (briefing sections 4 and 5g) and
    tools/coast_compare.py; ``LandIndex.load(<charts_root>/osm_water, points)``.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from ..errors import HydroError
from ..passage import PassagePlan
from ..route import Route
from .coast import CRUISING_BOX, REGIONAL_GPKG_NAME, CoastChecker

try:
    import numpy as np
    import pyogrio.raw
    import shapely
    _HAS_LIBS = True
except ImportError:
    _HAS_LIBS = False

_NM_PER_DEG_LAT = 60.0

# Overlap of the split tiles: this far in latitude, and this divided by
# cos(latitude of the tile's middle) in longitude (measured on the 2026-11-11 data).
_TILE_OVERLAP_DEG = 0.0005
_SEAM_TOLERANCE_DEG = 2e-6

# Coastline segments per search block.
_BLOCK = 64

# Coastline is read this far around the route; a distance past the edge of what
# was read is reported as "at least".
SEARCH_NM = 180.0
# Starlink Personal Maritime's unlimited-data distance from land (comms.py).
LIMIT_NM = 12.0
SAMPLE_STEP_NM = 1.0

# Track off the sea polygons shorter than this (a jetty corner) is only counted.
_MIN_RUN_NM = 0.05
# Two off-sea pieces closer than this along the track are one run.
_RUN_GAP_NM = 0.05
# A run this near a route end belongs to the departure or arrival.
_END_NM = 0.1

Window = tuple[float, float, float, float]  # lon_min, lat_min, lon_max, lat_max
_WORLD: Window = (-180.0, -85.0, 180.0, 85.0)


def coast_segments(polygons: Any, tile_x: Any, tile_y: Any) -> tuple[Any, Any, Any]:
    """The coastline segments of split water polygons.

    ``tile_x`` / ``tile_y`` give each polygon's tile (its south-west corner in
    whole degrees, the dataset's ``x`` / ``y`` fields). Returns ``(a, b, ring)``:
    segment end points as (lon, lat) arrays, and the ring each came from.
    Segments along the tile's cut lines are not coast and are left out.
    """
    rings, owner = shapely.get_rings(polygons, return_index=True)
    coords, ring = shapely.get_coordinates(rings, return_index=True)
    same = ring[1:] == ring[:-1]
    a = coords[:-1][same]
    b = coords[1:][same]
    seg_ring = ring[:-1][same]
    poly = owner[seg_ring]

    x0 = np.asarray(tile_x, dtype=float)[poly]
    y0 = np.asarray(tile_y, dtype=float)[poly]
    over_x = _TILE_OVERLAP_DEG / np.cos(np.radians(y0 + 0.5))

    def on_cut(axis: int, low: Any, high: Any) -> Any:
        straight = np.abs(a[:, axis] - b[:, axis]) < _SEAM_TOLERANCE_DEG
        at_low = np.abs(a[:, axis] - low) < _SEAM_TOLERANCE_DEG
        at_high = np.abs(a[:, axis] - high) < _SEAM_TOLERANCE_DEG
        return straight & (at_low | at_high)

    seam = on_cut(0, x0 - over_x, x0 + 1.0 + over_x) | on_cut(
        1, y0 - _TILE_OVERLAP_DEG, y0 + 1.0 + _TILE_OVERLAP_DEG
    )
    return a[~seam], b[~seam], seg_ring[~seam]


class CoastSegments:
    """Coastline segments, grouped in blocks for fast nearest-distance queries."""

    def __init__(self, a: Any, b: Any, group: Any) -> None:
        """``a`` / ``b``: segment end points as (N, 2) arrays of (lon, lat).
        ``group``: line id per segment; a search block never spans two lines."""
        self._a = a
        self._b = b
        n = len(a)
        self.count = n
        if n == 0:
            return
        new_line = np.ones(n, dtype=bool)
        new_line[1:] = group[1:] != group[:-1]
        line_start = np.maximum.accumulate(np.where(new_line, np.arange(n), 0))
        starts = np.flatnonzero(new_line | ((np.arange(n) - line_start) % _BLOCK == 0))
        self._starts = starts
        self._sizes = np.diff(np.append(starts, n))
        self._min = np.minimum.reduceat(np.minimum(a, b), starts, axis=0)
        self._max = np.maximum.reduceat(np.maximum(a, b), starts, axis=0)
        self._first = a[starts]

    def nearest(self, lat: float, lon: float) -> tuple[float, float, float] | None:
        """``(distance_nm, lat, lon)`` of the nearest point on any segment."""
        if self.count == 0:
            return None
        kx = _NM_PER_DEG_LAT * math.cos(math.radians(lat))
        ky = _NM_PER_DEG_LAT

        # No segment in a block is nearer than its box; some segment is as near as
        # the nearest block start. Only boxes within that can hold the answer.
        dx = np.maximum(np.maximum(self._min[:, 0] - lon, lon - self._max[:, 0]), 0.0) * kx
        dy = np.maximum(np.maximum(self._min[:, 1] - lat, lat - self._max[:, 1]), 0.0) * ky
        fx = (self._first[:, 0] - lon) * kx
        fy = (self._first[:, 1] - lat) * ky
        within = np.flatnonzero(dx * dx + dy * dy <= np.min(fx * fx + fy * fy))

        sizes = self._sizes[within]
        offsets = np.repeat(self._starts[within] - (np.cumsum(sizes) - sizes), sizes)
        idx = offsets + np.arange(int(sizes.sum()))

        ax = (self._a[idx, 0] - lon) * kx
        ay = (self._a[idx, 1] - lat) * ky
        vx = (self._b[idx, 0] - lon) * kx - ax
        vy = (self._b[idx, 1] - lat) * ky - ay
        length2 = vx * vx + vy * vy
        t = np.clip(-(ax * vx + ay * vy) / np.where(length2 > 0.0, length2, 1.0), 0.0, 1.0)
        px = ax + t * vx
        py = ay + t * vy
        d2 = px * px + py * py
        i = int(np.argmin(d2))
        return math.sqrt(float(d2[i])), lat + float(py[i]) / ky, lon + float(px[i]) / kx


@dataclass(frozen=True, slots=True)
class LandFix:
    distance_nm: float          # to the nearest coastline; 0 when not in sea water
    at_least: bool              # no coast within the data read: distance_nm is a floor
    in_sea: bool                # inside an OSM sea polygon
    land_lat: float | None
    land_lon: float | None


class LandIndex:
    """The sea polygons and coastline of one window of the chart store."""

    def __init__(self, polygons: Any, tile_x: Any, tile_y: Any, window: Window) -> None:
        self.window = window
        shapely.prepare(polygons)
        self._polygons = polygons
        self._tree = shapely.STRtree(polygons)
        self.coast = CoastSegments(*coast_segments(polygons, tile_x, tile_y))

    @classmethod
    def load(
        cls,
        osm_water_dir: Path,
        points: Sequence[tuple[float, float]],
        *,
        search_nm: float = SEARCH_NM,
    ) -> LandIndex:
        """Read everything within ``search_nm`` of the box around ``points``
        ``(lat, lon)``, limited to what the data covers."""
        if not _HAS_LIBS:
            raise HydroError("land distance needs pyogrio, numpy and shapely")
        path = CoastChecker(osm_water_dir).data_path()
        if path is None:
            raise HydroError(f"OSM water data not found at {osm_water_dir}")
        cover = CRUISING_BOX if path.name == REGIONAL_GPKG_NAME else _WORLD
        inside = [
            (lat, lon) for lat, lon in points
            if cover[0] <= lon <= cover[2] and cover[1] <= lat <= cover[3]
        ]
        if not inside:
            raise HydroError("no point is inside the OSM water data coverage")
        lats = [p[0] for p in inside]
        lons = [p[1] for p in inside]
        dlat = search_nm / _NM_PER_DEG_LAT
        widest = min(max(abs(v) for v in lats) + dlat, 85.0)
        dlon = dlat / math.cos(math.radians(widest))
        window = (
            max(min(lons) - dlon, cover[0]), max(min(lats) - dlat, cover[1]),
            min(max(lons) + dlon, cover[2]), min(max(lats) + dlat, cover[3]),
        )
        try:
            meta, _, geom_bytes, values = pyogrio.raw.read(
                str(path), bbox=window, columns=["x", "y"], force_2d=True,
            )
            fields = list(meta["fields"])
            tile_x = values[fields.index("x")]
            tile_y = values[fields.index("y")]
        except Exception as exc:
            raise HydroError(f"{path}: OSM water read failed: {exc}") from exc
        return cls(shapely.from_wkb(geom_bytes), tile_x, tile_y, window)

    def covers(self, lat: float, lon: float) -> bool:
        lon_min, lat_min, lon_max, lat_max = self.window
        return lon_min <= lon <= lon_max and lat_min <= lat <= lat_max

    def in_sea(self, lat: float, lon: float) -> bool:
        return len(self._tree.query(shapely.Point(lon, lat), predicate="intersects")) > 0

    def _reach_nm(self, lat: float, lon: float) -> float:
        """Distance from the point to the edge of what was read."""
        lon_min, lat_min, lon_max, lat_max = self.window
        kx = _NM_PER_DEG_LAT * math.cos(math.radians(lat))
        return min(
            (lat - lat_min) * _NM_PER_DEG_LAT, (lat_max - lat) * _NM_PER_DEG_LAT,
            (lon - lon_min) * kx, (lon_max - lon) * kx,
        )

    def fix(self, lat: float, lon: float) -> LandFix | None:
        """Distance to land at a point; ``None`` outside the window read."""
        if not self.covers(lat, lon):
            return None
        if not self.in_sea(lat, lon):
            return LandFix(0.0, False, False, lat, lon)
        reach = self._reach_nm(lat, lon)
        hit = self.coast.nearest(lat, lon)
        if hit is None or hit[0] > reach:
            return LandFix(reach, True, True, None, None)
        return LandFix(hit[0], False, True, hit[1], hit[2])

    def off_sea_parts(
        self, lat1: float, lon1: float, lat2: float, lon2: float
    ) -> list[tuple[float, float]]:
        """The parts of a straight track piece not in any sea polygon, as
        ``(from, to)`` fractions of its length. Exact, not sampled."""
        line = shapely.LineString([(lon1, lat1), (lon2, lat2)])
        rest = line
        for i in self._tree.query(line, predicate="intersects"):
            rest = shapely.difference(rest, self._polygons[i])
            if rest.is_empty:
                return []
        parts: list[tuple[float, float]] = []
        for piece in shapely.get_parts(rest):
            ends = shapely.get_coordinates(piece)
            if len(ends) < 2:
                continue
            t0 = float(line.project(shapely.Point(ends[0]), normalized=True))
            t1 = float(line.project(shapely.Point(ends[-1]), normalized=True))
            parts.append((min(t0, t1), max(t0, t1)))
        return sorted(parts)


# ---------------------------------------------------------------------------
# along a route
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LandSample:
    cumulative_nm: float
    lat: float
    lon: float
    eta: datetime
    fix: LandFix | None

    def beyond(self, limit_nm: float) -> bool | None:
        """More than ``limit_nm`` from land; ``None`` when the data cannot say."""
        if self.fix is None:
            return None
        if self.fix.distance_nm > limit_nm:
            return True
        return None if self.fix.at_least else False


@dataclass(frozen=True, slots=True)
class OffshoreStretch:
    """A continuous stretch of track more than the limit from land."""

    start_nm: float
    end_nm: float
    start_eta: datetime
    end_eta: datetime


@dataclass(frozen=True, slots=True)
class LandRun:
    """A continuous stretch of track not in OSM sea water."""

    start_nm: float
    end_nm: float
    from_name: str              # waypoint the run's first waypoint leg starts at
    to_name: str                # waypoint its last waypoint leg ends at
    lat: float                  # middle of the run
    lon: float
    leg_indices: tuple[int, ...]
    at_departure: bool
    at_arrival: bool

    @property
    def length_nm(self) -> float:
        return self.end_nm - self.start_nm


@dataclass(frozen=True, slots=True)
class RouteLandReport:
    limit_nm: float
    samples: tuple[LandSample, ...]
    offshore: tuple[OffshoreStretch, ...]
    runs: tuple[LandRun, ...]
    short_runs: int             # off-sea pieces under the reporting length
    unchecked_nm: float         # track outside the data, not judged either way

    def eta_at(self, nm: float) -> datetime:
        """ETA at an along-route distance, interpolated between samples."""
        prev = self.samples[0]
        for s in self.samples:
            if s.cumulative_nm >= nm:
                return _between(prev, s, nm)[1]
            prev = s
        return prev.eta

    def offshore_between(self, start_nm: float, end_nm: float) -> list[OffshoreStretch]:
        """The offshore stretches, cut to one part of the route."""
        out: list[OffshoreStretch] = []
        for s in self.offshore:
            a, b = max(s.start_nm, start_nm), min(s.end_nm, end_nm)
            if b - a > 1e-6:
                out.append(OffshoreStretch(a, b, self.eta_at(a), self.eta_at(b)))
        return out

    def farthest_between(self, start_nm: float, end_nm: float) -> LandSample | None:
        """The sample farthest from land in one part of the route."""
        inside = [
            s for s in self.samples
            if s.fix is not None and start_nm - 1e-6 <= s.cumulative_nm <= end_nm + 1e-6
        ]
        if not inside:
            return None
        return max(inside, key=lambda s: s.fix.distance_nm if s.fix else 0.0)


def _between(a: LandSample, b: LandSample, nm: float) -> tuple[float, datetime]:
    span = b.cumulative_nm - a.cumulative_nm
    f = 0.0 if span <= 0.0 else min(max((nm - a.cumulative_nm) / span, 0.0), 1.0)
    if span <= 0.0:
        return b.cumulative_nm, b.eta
    return a.cumulative_nm + f * span, a.eta + (b.eta - a.eta) * f


def _crossing(a: LandSample, b: LandSample, limit_nm: float) -> tuple[float, datetime]:
    """Where, between two samples on either side of the limit, the track crosses it."""
    assert a.fix is not None and b.fix is not None
    change = b.fix.distance_nm - a.fix.distance_nm
    f = 0.5 if change == 0.0 else min(max((limit_nm - a.fix.distance_nm) / change, 0.0), 1.0)
    return _between(a, b, a.cumulative_nm + f * (b.cumulative_nm - a.cumulative_nm))


def offshore_stretches(
    samples: Sequence[LandSample], limit_nm: float
) -> list[OffshoreStretch]:
    out: list[OffshoreStretch] = []
    opened: tuple[float, datetime] | None = None
    prev: LandSample | None = None
    for s in samples:
        far = s.beyond(limit_nm)
        if far and opened is None:
            if prev is not None and prev.beyond(limit_nm) is False:
                opened = _crossing(prev, s, limit_nm)
            else:
                opened = (s.cumulative_nm, s.eta)
        elif not far and opened is not None:
            assert prev is not None
            known = far is False        # else the data stops saying: end at the last sure sample
            end = _crossing(prev, s, limit_nm) if known else (prev.cumulative_nm, prev.eta)
            out.append(OffshoreStretch(opened[0], end[0], opened[1], end[1]))
            opened = None
        prev = s
    if opened is not None and prev is not None:
        out.append(OffshoreStretch(opened[0], prev.cumulative_nm, opened[1], prev.eta))
    return out


def land_runs(index: LandIndex, route: Route) -> tuple[list[LandRun], int, float]:
    """``(runs, short pieces left out, NM not checked)`` for a whole route."""
    pieces: list[tuple[float, float, int]] = []
    unchecked = 0.0
    for leg in route.legs:
        a, b = leg.start, leg.end
        if not (index.covers(a.lat, a.lon) and index.covers(b.lat, b.lon)):
            unchecked += leg.distance_nm
            continue
        for t0, t1 in index.off_sea_parts(a.lat, a.lon, b.lat, b.lon):
            pieces.append((
                leg.cumulative_start_nm + t0 * leg.distance_nm,
                leg.cumulative_start_nm + t1 * leg.distance_nm,
                leg.index,
            ))

    merged: list[tuple[float, float, list[int]]] = []
    for start, end, leg_index in pieces:
        if merged and start - merged[-1][1] <= _RUN_GAP_NM:
            first, last, legs = merged[-1]
            if leg_index not in legs:
                legs.append(leg_index)
            merged[-1] = (first, max(last, end), legs)
        else:
            merged.append((start, end, [leg_index]))

    by_index = {leg.index: leg for leg in route.legs}
    runs: list[LandRun] = []
    short = 0
    for start, end, legs in merged:
        if end - start < _MIN_RUN_NM:
            short += 1
            continue
        lat, lon = route.position_at_distance((start + end) / 2.0)
        runs.append(LandRun(
            start_nm=start, end_nm=end,
            from_name=by_index[legs[0]].start.name, to_name=by_index[legs[-1]].end.name,
            lat=lat, lon=lon, leg_indices=tuple(legs),
            at_departure=start <= _END_NM,
            at_arrival=end >= route.total_nm - _END_NM,
        ))
    return runs, short, unchecked


def route_land_report(
    index: LandIndex,
    plan: PassagePlan,
    leg_speeds: dict[int, float] | None = None,
    *,
    step_nm: float = SAMPLE_STEP_NM,
    limit_nm: float = LIMIT_NM,
) -> RouteLandReport:
    samples = tuple(
        LandSample(f.cumulative_nm, f.lat, f.lon, f.eta, index.fix(f.lat, f.lon))
        for f in plan.sample_fixes(step_nm, leg_speeds)
    )
    runs, short, unchecked = land_runs(index, plan.route)
    return RouteLandReport(
        limit_nm=limit_nm,
        samples=samples,
        offshore=tuple(offshore_stretches(samples, limit_nm)),
        runs=tuple(runs),
        short_runs=short,
        unchecked_nm=unchecked,
    )
