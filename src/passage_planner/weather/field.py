"""A time/space-indexed weather+current field, backed by Open-Meteo grid calls.

Purpose: the `Field.at(time, lat, lon)` interface weather-routing step 3
    (the gridded field provider) named, so a future isochrone solver (step
    4) has a source of wind/wave/current away from the drawn route, not
    just along it.
Version: v2 (2026-12-02) - fetch_dashboard_grids(): each location asked for once for
    all days, paced per minute, no cache of its own (RT-D-17). v1 (2026-09-22)
Scope: PRODUCTION - passage-planner subsystem, not yet called from the CLI or
    web backend (no solver exists to call it yet - step 4).
Architecture: passage-planner subsystem. `corridor_grid()` builds the query
    points from a `Route`; `fetch_field()` reuses `OpenMeteoClient.fetch()`
    (the same production code path step 1/2 already exercise) rather than a
    new HTTP client, and caches the result under `var/cache/` (JSON, one
    file per grid+time-window signature) so repeated solver runs during
    development don't re-hit the API.

**Why a corridor grid, not a bounding box** (live-verified 2026-09-22, see
wiki/Design-Decisions.md): a full `Route.bounding_box()` rectangle over a
580 NM diagonal route balloons to hundreds of points (most of them off the
corridor, some over land) and tripped Open-Meteo's real per-minute rate
limit (HTTP 429, "Minutely API request limit exceeded") within seconds.
`corridor_grid()` instead follows the route: along-track samples, each
offset cross-track by a small set of distances - the same "band around the
Navionics route" shape step 4's isochrone solver plan already calls for,
so the grid this module builds is sized for what the solver will actually
need, not the route's full extent.

**Why nearest-point, nearest-time, not interpolation**: this is the v1
interface the roadmap named, meant to unblock step 4's development against
real data. A solver wanting smoother interpolation between grid cells can
build that on top of `Field` later; this module does not guess at that
shape in advance.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import httpx

from ..errors import RoutingError
from ..geo import destination_point, great_circle_nm
from ..passage import TimedFix
from ..route import Route
from .model import ForecastPoint, SynopticGrid
from .openmeteo import OpenMeteoClient, OpenMeteoConfig

GridPoint = tuple[float, float]  # (lat, lon), rounded to 4dp so it's usable as a dict key


def corridor_grid(
    route: Route,
    *,
    along_step_nm: float = 30.0,
    cross_offsets_nm: tuple[float, ...] = (-15.0, 0.0, 15.0),
) -> list[GridPoint]:
    """(lat, lon) points in a band around ``route`` - along-track samples every
    ``along_step_nm``, each offset cross-track by every distance in
    ``cross_offsets_nm`` (0.0 = on the track; negative/positive = either side,
    perpendicular to that sample's leg bearing). Duplicate points (offsets
    that land on the same rounded cell, common near a sharp turn) are kept
    once.
    """
    if along_step_nm <= 0.0:
        raise ValueError("along_step_nm must be > 0")
    seen: set[GridPoint] = set()
    points: list[GridPoint] = []
    for d, lat, lon in route.sample_points(along_step_nm):
        leg = route.leg_at_distance(d)
        perp_deg = (leg.bearing_deg + 90.0) % 360.0
        for offset_nm in cross_offsets_nm:
            if offset_nm == 0.0:
                plat, plon = lat, lon
            else:
                plat, plon = destination_point(lat, lon, perp_deg, offset_nm)
            key = (round(plat, 4), round(plon, 4))
            if key not in seen:
                seen.add(key)
                points.append(key)
    return points


@dataclass(frozen=True, slots=True)
class Field:
    """Nearest-point, nearest-time lookup over a fetched grid."""

    by_point: dict[GridPoint, tuple[ForecastPoint, ...]]

    def at(self, time: datetime, lat: float, lon: float) -> ForecastPoint | None:
        """The forecast point whose grid cell is nearest ``(lat, lon)`` and
        whose ``valid_time`` is nearest ``time``. ``None`` only if the field
        has no points at all."""
        if not self.by_point:
            return None
        nearest_cell = min(
            self.by_point, key=lambda cell: great_circle_nm(lat, lon, cell[0], cell[1])
        )
        series = self.by_point[nearest_cell]
        return min(series, key=lambda p: abs((p.valid_time - time).total_seconds()))

    @property
    def n_points(self) -> int:
        return len(self.by_point)


def _cache_key(grid: list[GridPoint], times: list[datetime], model: str) -> str:
    payload = json.dumps(
        {"grid": grid, "times": [t.isoformat() for t in times], "model": model}, sort_keys=True
    )
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:16]


def _point_to_json(p: ForecastPoint) -> dict[str, object]:
    d = {
        "cumulative_nm": p.cumulative_nm, "leg_index": p.leg_index, "lat": p.lat, "lon": p.lon,
        "valid_time": p.valid_time.isoformat(), "source": p.source, "model": p.model,
        "provenance_tier": p.provenance_tier, "wind_speed_kn": p.wind_speed_kn,
        "wind_from_deg": p.wind_from_deg, "wind_gust_kn": p.wind_gust_kn,
        "pressure_hpa": p.pressure_hpa, "wave_hs_m": p.wave_hs_m,
        "wave_from_deg": p.wave_from_deg, "wave_period_s": p.wave_period_s,
        "swell_hs_m": p.swell_hs_m, "current_kn": p.current_kn,
        "current_to_deg": p.current_to_deg,
    }
    return d


def _point_from_json(d: dict[str, object]) -> ForecastPoint:
    raw = dict(d)
    raw["valid_time"] = datetime.fromisoformat(str(raw["valid_time"]))
    return ForecastPoint(**raw)  # type: ignore[arg-type]


def _field_from_points(points: list[ForecastPoint]) -> Field:
    by_point: dict[GridPoint, list[ForecastPoint]] = {}
    for p in points:
        key = (round(p.lat, 4), round(p.lon, 4))
        by_point.setdefault(key, []).append(p)
    for series in by_point.values():
        series.sort(key=lambda p: p.valid_time)
    return Field({k: tuple(v) for k, v in by_point.items()})


async def fetch_field(
    grid: list[GridPoint],
    times: list[datetime],
    route_name: str,
    *,
    config: OpenMeteoConfig | None = None,
    cache_dir: Path | None = Path("var/cache"),
    client: httpx.AsyncClient | None = None,
) -> Field:
    """Fetch wind/wave/current at every (grid point, time) pair, reusing
    :meth:`OpenMeteoClient.fetch` - the exact code path step 1/2 already
    exercise, so this needs no new HTTP handling of its own.

    Reads/writes a JSON cache under ``cache_dir`` (default ``var/cache/``,
    gitignored) keyed by the grid, times and model, so an unchanged solver
    query during development doesn't re-hit the API. Pass ``cache_dir=None``
    to always fetch live.
    """
    if not grid:
        raise RoutingError("fetch_field: grid is empty")
    if not times:
        raise RoutingError("fetch_field: times is empty")
    cfg = config or OpenMeteoConfig()

    cache_path: Path | None = None
    if cache_dir is not None:
        key = _cache_key(grid, times, cfg.model)
        cache_path = cache_dir / f"field_{key}.json"
        if cache_path.is_file():
            raw = json.loads(cache_path.read_text(encoding="utf-8"))
            return _field_from_points([_point_from_json(p) for p in raw["points"]])

    fixes = [
        TimedFix(cumulative_nm=float(i), lat=lat, lon=lon, eta=t, leg_index=0)
        for i, (lat, lon) in enumerate(grid)
        for t in times
    ]
    om = OpenMeteoClient(config=cfg)
    rf = await om.fetch(fixes, route_name, client=client)
    field = _field_from_points(list(rf.points))

    if cache_path is not None:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"points": [_point_to_json(p) for p in rf.points]}
        tmp = cache_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        os.replace(tmp, cache_path)

    return field


# ---------------------------------------------------------------------------
# Synoptic chart grid — wide-area pressure/wind for chart rendering
# ---------------------------------------------------------------------------


def _frange(start: float, stop: float, step: float) -> list[float]:
    """Inclusive float range at rounded values."""
    vals: list[float] = []
    n = round((stop - start) / step) + 1
    for i in range(n):
        vals.append(round(start + i * step, 4))
    return vals


def synoptic_grid_points(
    route: Route,
    *,
    margin_deg: float = 5.0,
    step_deg: float = 1.0,
) -> tuple[list[float], list[float], list[GridPoint]]:
    """Regular lat/lon grid centered on the route's bounding box, extended by
    ``margin_deg`` in each direction.

    Returns ``(lats, lons, flat_points)`` where *flat_points* is ordered
    ``[lat0_lon0, lat0_lon1, …, lat1_lon0, …]``.
    """
    all_lats = [w.lat for w in route.waypoints]
    all_lons = [w.lon for w in route.waypoints]
    center_lat = (min(all_lats) + max(all_lats)) / 2
    center_lon = (min(all_lons) + max(all_lons)) / 2

    lats = _frange(
        math.floor((center_lat - margin_deg) / step_deg) * step_deg,
        math.ceil((center_lat + margin_deg) / step_deg) * step_deg,
        step_deg,
    )
    lons = _frange(
        math.floor((center_lon - margin_deg) / step_deg) * step_deg,
        math.ceil((center_lon + margin_deg) / step_deg) * step_deg,
        step_deg,
    )
    points: list[GridPoint] = [
        (round(lat, 4), round(lon, 4)) for lat in lats for lon in lons
    ]
    return lats, lons, points


def _synoptic_grid_to_json(grid: SynopticGrid) -> dict[str, object]:
    return {
        "valid_time": grid.valid_time.isoformat(),
        "model": grid.model,
        "lats": list(grid.lats),
        "lons": list(grid.lons),
        "pressure_hpa": [list(row) for row in grid.pressure_hpa],
        "wind_speed_kn": [list(row) for row in grid.wind_speed_kn],
        "wind_from_deg": [list(row) for row in grid.wind_from_deg],
    }


def _synoptic_grid_from_json(raw: dict[str, object]) -> SynopticGrid:
    from typing import Any, cast
    d: dict[str, Any] = cast(dict[str, Any], raw)
    return SynopticGrid(
        valid_time=datetime.fromisoformat(str(d["valid_time"])),
        model=str(d["model"]),
        lats=tuple(float(v) for v in d["lats"]),
        lons=tuple(float(v) for v in d["lons"]),
        pressure_hpa=tuple(
            tuple(None if v is None else float(v) for v in row)
            for row in d["pressure_hpa"]
        ),
        wind_speed_kn=tuple(
            tuple(None if v is None else float(v) for v in row)
            for row in d["wind_speed_kn"]
        ),
        wind_from_deg=tuple(
            tuple(None if v is None else float(v) for v in row)
            for row in d["wind_from_deg"]
        ),
    )


async def fetch_synoptic_grids(
    route: Route,
    depart: datetime,
    passage_hours: float,
    *,
    config: OpenMeteoConfig | None = None,
    margin_deg: float = 5.0,
    step_deg: float = 1.0,
    max_charts: int = 3,
    cache_dir: Path | None = Path("var/cache"),
    client: httpx.AsyncClient | None = None,
) -> list[SynopticGrid]:
    """Fetch wide-area pressure/wind grids for synoptic chart rendering.

    One grid per forecast day (departure, +24 h, +48 h), capped at
    *passage_hours* and *max_charts*.
    """
    cfg = config or OpenMeteoConfig()
    lats, lons, points = synoptic_grid_points(
        route, margin_deg=margin_deg, step_deg=step_deg
    )
    n_lons = len(lons)
    if not points:
        return []

    chart_times: list[datetime] = []
    for day in range(max_charts):
        offset_h = day * 24.0
        if day > 0 and offset_h > passage_hours:
            break
        chart_times.append(depart + timedelta(hours=offset_h))

    grids: list[SynopticGrid] = []
    for ct in chart_times:
        cache_path: Path | None = None
        if cache_dir is not None:
            key = _cache_key(points, [ct], cfg.model)
            cache_path = cache_dir / f"synoptic_{key}.json"
            if cache_path.is_file():
                raw = json.loads(cache_path.read_text(encoding="utf-8"))
                grids.append(_synoptic_grid_from_json(raw))
                continue

        fixes = [
            TimedFix(cumulative_nm=float(i), lat=lat, lon=lon, eta=ct, leg_index=0)
            for i, (lat, lon) in enumerate(points)
        ]
        om = OpenMeteoClient(config=cfg)
        rf = await om.fetch_pressure_wind(fixes, route.name, client=client)

        pressure_grid: list[list[float | None]] = []
        wind_speed_grid: list[list[float | None]] = []
        wind_from_grid: list[list[float | None]] = []
        for lat_idx in range(len(lats)):
            p_row: list[float | None] = []
            ws_row: list[float | None] = []
            wd_row: list[float | None] = []
            for lon_idx in range(n_lons):
                pt = rf.points[lat_idx * n_lons + lon_idx]
                p_row.append(pt.pressure_hpa)
                ws_row.append(pt.wind_speed_kn)
                wd_row.append(pt.wind_from_deg)
            pressure_grid.append(p_row)
            wind_speed_grid.append(ws_row)
            wind_from_grid.append(wd_row)

        grid = SynopticGrid(
            valid_time=ct,
            model=cfg.model,
            lats=tuple(lats),
            lons=tuple(lons),
            pressure_hpa=tuple(tuple(r) for r in pressure_grid),
            wind_speed_kn=tuple(tuple(r) for r in wind_speed_grid),
            wind_from_deg=tuple(tuple(r) for r in wind_from_grid),
        )
        grids.append(grid)

        if cache_path is not None:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            payload = _synoptic_grid_to_json(grid)
            tmp = cache_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload), encoding="utf-8")
            os.replace(tmp, cache_path)

    return grids


def fetch_synoptic_grids_sync(
    route: Route,
    depart: datetime,
    passage_hours: float,
    **kwargs: object,
) -> list[SynopticGrid]:
    """Blocking wrapper around :func:`fetch_synoptic_grids` for CLI use."""
    import asyncio

    return asyncio.run(fetch_synoptic_grids(route, depart, passage_hours, **kwargs))  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Dashboard grid — fixed-extent hemisphere-scale grid for the wx dashboard
# ---------------------------------------------------------------------------


def dashboard_grid_points(
    lat_min: float = 0.0,
    lat_max: float = 55.0,
    lon_min: float = -103.0,
    lon_max: float = -40.0,
    step_deg: float = 1.0,
) -> tuple[list[float], list[float], list[GridPoint]]:
    """Regular lat/lon grid for the weather dashboard's fixed bounding box."""
    lats = _frange(lat_min, lat_max, step_deg)
    lons = _frange(lon_min, lon_max, step_deg)
    points: list[GridPoint] = [
        (round(lat, 4), round(lon, 4)) for lat in lats for lon in lons
    ]
    return lats, lons, points


async def fetch_dashboard_grids(
    *,
    days: int = 5,
    lat_min: float = 0.0,
    lat_max: float = 55.0,
    lon_min: float = -103.0,
    lon_max: float = -40.0,
    step_deg: float = 2.0,
    config: OpenMeteoConfig | None = None,
    client: httpx.AsyncClient | None = None,
    locations_per_minute: int = 400,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> list[SynopticGrid]:
    """Fetch wide-area pressure/wind grids for the weather dashboard.

    Fixed bounding box, *days* forecast days at 12:00. Each location is asked for once,
    for the whole span, and the requests are paced: Open-Meteo's free tier allows 600
    calls a minute and appears to count each location (RT-F-24). The default grid (957
    locations) therefore takes about two minutes. No caching here - how often this runs
    is ``wx_refresh``'s business.
    """
    cfg = config or OpenMeteoConfig()
    lats, lons, points = dashboard_grid_points(
        lat_min, lat_max, lon_min, lon_max, step_deg,
    )
    n_lons = len(lons)
    if not points:
        return []

    now = datetime.now(tz=datetime.now().astimezone().tzinfo)
    base_12z = now.replace(hour=12, minute=0, second=0, microsecond=0)
    if now.hour < 12:
        base_12z -= timedelta(days=1)
    chart_times = [base_12z + timedelta(days=day) for day in range(days)]

    om = OpenMeteoClient(config=cfg)
    per_time: list[list[ForecastPoint]] = [[] for _ in chart_times]
    size = cfg.max_points_per_request
    this_minute = 0
    for start in range(0, len(points), size):
        chunk = points[start : start + size]
        if this_minute and this_minute + len(chunk) > locations_per_minute:
            await sleep(61.0)
            this_minute = 0
        got = await om.fetch_pressure_wind_series(chunk, chart_times, client=client)
        this_minute += len(chunk)
        for so_far, more in zip(per_time, got, strict=True):
            so_far.extend(more)

    def rows(values: list[float | None]) -> tuple[tuple[float | None, ...], ...]:
        return tuple(tuple(values[i : i + n_lons]) for i in range(0, len(values), n_lons))

    return [
        SynopticGrid(
            valid_time=when,
            model=cfg.model,
            lats=tuple(lats),
            lons=tuple(lons),
            pressure_hpa=rows([p.pressure_hpa for p in at]),
            wind_speed_kn=rows([p.wind_speed_kn for p in at]),
            wind_from_deg=rows([p.wind_from_deg for p in at]),
        )
        for when, at in zip(chart_times, per_time, strict=True)
    ]
