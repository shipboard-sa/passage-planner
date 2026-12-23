"""Weather dashboard data provider — server-side computation for the
interactive 5-day weather dashboard.

Purpose: Compute isobar contours, H/L centers, and assemble dashboard JSON
    from synoptic grids, WPC fronts, Parker forecast, and coastline data.
Version: v1 (2026-11-12)
Scope: PRODUCTION - passage-planner subsystem.
Architecture: Takes SynopticGrid objects (from weather/field.py), runs
    contourpy for isobar paths in lat/lon coordinates, detects H/L pressure
    centers, and returns a structured dict for the frontend SVG renderer.
"""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

from .weather.model import FrontalAnalysis, SynopticGrid

try:
    from contourpy import LineType, contour_generator

    _HAS_CONTOURPY = True
except ImportError:
    _HAS_CONTOURPY = False

_ISOBAR_INTERVAL = 4  # hPa — matches synoptic.py
_HL_THRESHOLD = 2.0  # hPa above/below neighbour average


def _contour_paths(grid: SynopticGrid) -> list[dict[str, Any]]:
    """Compute isobar contour paths as lat/lon polylines.

    Returns ``[{"level": 1016, "paths": [[[lat, lon], ...], ...]}, ...]``.
    """
    if not _HAS_CONTOURPY:
        return []

    pressure: NDArray[np.float64] = np.array(
        [[v if v is not None else np.nan for v in row] for row in grid.pressure_hpa],
        dtype=np.float64,
    )
    if np.all(np.isnan(pressure)):
        return []

    lats = np.array(grid.lats, dtype=np.float64)
    lons = np.array(grid.lons, dtype=np.float64)
    lon2d, lat2d = np.meshgrid(lons, lats)

    p_min = float(np.nanmin(pressure))
    p_max = float(np.nanmax(pressure))
    lo = math.floor(p_min / _ISOBAR_INTERVAL) * _ISOBAR_INTERVAL
    hi = math.ceil(p_max / _ISOBAR_INTERVAL) * _ISOBAR_INTERVAL
    levels = list(range(lo, hi + 1, _ISOBAR_INTERVAL))

    gen = contour_generator(lon2d, lat2d, pressure, line_type=LineType.Separate)

    isobars: list[dict[str, Any]] = []
    for level in levels:
        segs = gen.lines(level)
        paths: list[list[list[float]]] = []
        for seg in segs:
            if seg is None or len(seg) < 2:
                continue
            coords = [
                [round(float(pt[1]), 2), round(float(pt[0]), 2)] for pt in seg if pt is not None
            ]
            if len(coords) >= 2:
                paths.append(coords)
        if paths:
            isobars.append({"level": level, "paths": paths})
    return isobars


def _pressure_centers(grid: SynopticGrid) -> list[dict[str, Any]]:
    """Detect H/L pressure centers — same algorithm as synoptic.py."""
    p = [
        [v if v is not None else float("nan") for v in row]
        for row in grid.pressure_hpa
    ]
    nr, nc = len(grid.lats), len(grid.lons)
    centers: list[dict[str, Any]] = []

    for i in range(1, nr - 1):
        for j in range(1, nc - 1):
            val = p[i][j]
            if math.isnan(val):
                continue
            nb = [
                p[i + di][j + dj]
                for di in (-1, 0, 1)
                for dj in (-1, 0, 1)
                if (di, dj) != (0, 0) and not math.isnan(p[i + di][j + dj])
            ]
            if len(nb) < 3:
                continue
            avg = sum(nb) / len(nb)
            is_h = all(val > n for n in nb) and (val - avg) > _HL_THRESHOLD
            is_l = all(val < n for n in nb) and (avg - val) > _HL_THRESHOLD
            if not (is_h or is_l):
                continue
            centers.append({
                "type": "H" if is_h else "L",
                "lat": grid.lats[i],
                "lon": grid.lons[j],
                "pressure": round(val),
            })
    return centers


def day_data(grid: SynopticGrid, day_num: int) -> dict[str, Any]:
    """Compute one day's dashboard payload from a SynopticGrid."""
    return {
        "day": day_num,
        "valid_time_utc": grid.valid_time.isoformat(),
        "label": grid.valid_time.strftime("%a %d %b %HZ"),
        "model": grid.model,
        "isobars": _contour_paths(grid),
        "centers": _pressure_centers(grid),
        "wind": {
            "lats": list(grid.lats),
            "lons": list(grid.lons),
            "speed_kn": [
                [round(v, 1) if v is not None else None for v in row]
                for row in grid.wind_speed_kn
            ],
            "from_deg": [
                [round(v) if v is not None else None for v in row]
                for row in grid.wind_from_deg
            ],
        },
        "pressure": {
            "lats": list(grid.lats),
            "lons": list(grid.lons),
            "hpa": [
                [round(v, 1) if v is not None else None for v in row]
                for row in grid.pressure_hpa
            ],
        },
    }


def fronts_data(analyses: list[FrontalAnalysis]) -> list[dict[str, Any]]:
    """Flatten frontal analyses into a list of boundary dicts."""
    boundaries: list[dict[str, Any]] = []
    for analysis in analyses:
        for fb in analysis.fronts:
            boundaries.append({
                "type": fb.front_type,
                "coords": [
                    [round(lat, 2), round(lon, 2)] for lat, lon in fb.vertices
                ],
            })
    return boundaries


def parker_data(var_dir: Path) -> dict[str, Any] | None:
    """Chris Parker forecast for the dashboard panel: the newest drop-folder
    email inside the freshness window (parker_ingest), else the older
    var/parker/latest.json written by tools/parker_fetch.py."""
    try:
        from .chris_parker import FORMAT, parse
        from .parker_ingest import latest
        fresh, _ = latest(var_dir, window_hours=FORMAT.freshness_window_hours)
        if fresh is not None:
            text = fresh.text()
            pf = parse(text)
            return {
                "subject": pf.header or "Wx Update",
                "received_utc": fresh.received.isoformat(),
                "age_hours": fresh.age_hours(datetime.now(UTC)),
                "body_text": text,
                "parsed": pf.parsed,
                "confidence": pf.confidence,
                "peak_wind_kn": pf.peak_wind_kn,
                "notice": None if pf.parsed else
                "Not parsed - format changed. Parker's text is shown as received.",
            }
    except Exception:  # the dashboard must never fail on Parker text
        pass
    path = var_dir / "parker" / "latest.json"
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        received = raw.get("received_utc", "")
        age_hours: float | None = None
        if received:
            try:
                recv_dt = datetime.fromisoformat(received)
                if recv_dt.tzinfo is None:
                    recv_dt = recv_dt.replace(tzinfo=UTC)
                age_hours = round(
                    (datetime.now(UTC) - recv_dt).total_seconds() / 3600, 1
                )
            except (ValueError, TypeError):
                pass
        return {
            "subject": raw.get("subject", ""),
            "received_utc": received,
            "age_hours": age_hours,
            "body_text": raw.get("body_text", ""),
        }
    except (json.JSONDecodeError, OSError):
        return None
