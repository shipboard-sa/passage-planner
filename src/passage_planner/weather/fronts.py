"""WPC frontal boundary fetcher and parser.

Purpose: Fetch and parse frontal boundary data (cold/warm/stationary/occluded
    fronts, troughs) from NOAA's Weather Prediction Center National Forecast
    Chart data files, for overlay on synoptic weather charts.
Version: v1 (2026-11-12)
Scope: PRODUCTION - passage-planner subsystem, called by service.py alongside
    the synoptic grid fetch.
Architecture: Fetches JavaScript data files from WPC's NFC map data directory,
    parses the array-push format into FrontalBoundary/FrontalAnalysis
    dataclasses.  Cached under var/cache/ with a 6-hour TTL (WPC updates
    every 3-6 hours).  Graceful degradation: network/parse errors return
    empty results, never raise into the briefing pipeline.

Data source: https://www.wpc.ncep.noaa.gov/NationalForecastChart/mapdata/
    Files fronts91f.js through fronts99f.js (no 97) contain forecast frontal
    positions as JavaScript array-push calls.  Each file corresponds to a
    forecast panel; the approximate mapping is 12-hour intervals starting
    from the current analysis.

Coverage: ~20-58 N, 58-138 W (CONUS + Gulf of Mexico + western Atlantic).
    Caribbean south of ~20 N is generally not covered.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx

from .model import FrontalAnalysis, FrontalBoundary

_WPC_BASE = "https://www.wpc.ncep.noaa.gov/NationalForecastChart/mapdata"

_PANEL_IDS = ("91", "92", "93", "94", "95", "96", "98", "99")

_PANEL_OFFSET_H: dict[str, float] = {
    "91": 0, "92": 12, "93": 24, "94": 36,
    "95": 48, "96": 60, "98": 72, "99": 84,
}

_TYPE_MAP: dict[str, str] = {
    "COLD": "cold",
    "WARM": "warm",
    "STNRY": "stationary",
    "OCFNT": "occluded",
    "TROF": "trough",
}

_FRONT_TYPES = frozenset(_TYPE_MAP)

_PUSH_RE = re.compile(r"^(\w+)\.push\((.+)\);\s*$")

_CACHE_TTL_S = 6 * 3600


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------


def parse_wpc_fronts_js(text: str) -> FrontalAnalysis:
    """Parse a WPC fronts JavaScript file into a FrontalAnalysis.

    Each line is ``TYPE.push([...]);`` where TYPE is one of TROF, COLD, WARM,
    STNRY, OCFNT, LOWS, HIGHS.  Front types contain a list of polylines
    (each polyline is a list of [lat, lon] pairs).  LOWS and HIGHS contain
    center points — we skip those (grid-based H/L detection handles them).
    """
    fronts: list[FrontalBoundary] = []

    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        m = _PUSH_RE.match(line)
        if m is None:
            continue
        name = m.group(1)
        if name not in _FRONT_TYPES:
            continue
        front_type = _TYPE_MAP[name]

        try:
            payload = json.loads(m.group(2))
        except json.JSONDecodeError:
            continue

        if not isinstance(payload, list):
            continue

        for polyline in payload:
            if not isinstance(polyline, list) or len(polyline) < 2:
                continue
            if not isinstance(polyline[0], list):
                continue
            vertices: list[tuple[float, float]] = []
            for pt in polyline:
                if isinstance(pt, list) and len(pt) == 2:
                    try:
                        vertices.append((float(pt[0]), float(pt[1])))
                    except (ValueError, TypeError):
                        continue
            if len(vertices) >= 2:
                fronts.append(FrontalBoundary(
                    front_type=front_type,
                    vertices=tuple(vertices),
                ))

    return FrontalAnalysis(
        fronts=tuple(fronts),
        source="WPC National Forecast Chart",
    )


# ---------------------------------------------------------------------------
# Cache helpers
# ---------------------------------------------------------------------------


def _cache_key(panel_id: str, date_str: str) -> str:
    payload = f"wpc_fronts_{panel_id}_{date_str}"
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:16]


def _read_cache(
    panel_id: str, date_str: str, cache_dir: Path,
) -> FrontalAnalysis | None:
    key = _cache_key(panel_id, date_str)
    path = cache_dir / f"fronts_{key}.json"
    if not path.is_file():
        return None
    try:
        stat = path.stat()
        if time.time() - stat.st_mtime > _CACHE_TTL_S:
            return None
        raw = json.loads(path.read_text(encoding="utf-8"))
        return _analysis_from_json(raw)
    except (json.JSONDecodeError, KeyError, OSError):
        return None


def _write_cache(
    analysis: FrontalAnalysis, panel_id: str, date_str: str, cache_dir: Path,
) -> None:
    key = _cache_key(panel_id, date_str)
    path = cache_dir / f"fronts_{key}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = _analysis_to_json(analysis)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload), encoding="utf-8")
    os.replace(tmp, path)


def _analysis_to_json(a: FrontalAnalysis) -> dict[str, object]:
    return {
        "source": a.source,
        "fronts": [
            {"front_type": f.front_type, "vertices": [list(v) for v in f.vertices]}
            for f in a.fronts
        ],
    }


def _analysis_from_json(raw: dict[str, object]) -> FrontalAnalysis:
    fronts_list = raw.get("fronts")
    if not isinstance(fronts_list, list):
        fronts_list = []
    fronts: list[FrontalBoundary] = []
    for fr in fronts_list:
        if not isinstance(fr, dict):
            continue
        verts_raw = fr.get("vertices", [])
        if not isinstance(verts_raw, list):
            continue
        verts = tuple(
            (float(v[0]), float(v[1]))
            for v in verts_raw
            if isinstance(v, (list, tuple)) and len(v) >= 2
        )
        fronts.append(FrontalBoundary(
            front_type=str(fr.get("front_type", "")),
            vertices=verts,
        ))
    return FrontalAnalysis(fronts=tuple(fronts), source=str(raw.get("source", "")))


# ---------------------------------------------------------------------------
# Panel selection
# ---------------------------------------------------------------------------


def panels_for_chart_times(
    depart: datetime,
    passage_hours: float,
    max_charts: int = 3,
) -> list[str]:
    """Pick the WPC panel ID closest to each synoptic chart time.

    Returns one panel ID per chart (departure, +24 h, +48 h, etc.), capped
    at *passage_hours* and *max_charts*.
    """
    chart_offsets_h: list[float] = []
    for day in range(max_charts):
        offset_h = day * 24.0
        if day > 0 and offset_h > passage_hours:
            break
        chart_offsets_h.append(offset_h)

    panels: list[str] = []
    for offset_h in chart_offsets_h:
        best = min(_PANEL_OFFSET_H, key=lambda pid: abs(_PANEL_OFFSET_H[pid] - offset_h))
        panels.append(best)
    return panels


# ---------------------------------------------------------------------------
# Fetcher
# ---------------------------------------------------------------------------


async def fetch_wpc_fronts(
    panel_ids: list[str],
    *,
    cache_dir: Path | None = Path("var/cache"),
    client: httpx.AsyncClient | None = None,
) -> list[FrontalAnalysis]:
    """Fetch WPC frontal data for the given panel IDs.

    Returns one FrontalAnalysis per panel, in the same order as *panel_ids*.
    Missing or unparseable panels return an empty FrontalAnalysis (never raises).
    """
    date_str = datetime.now(tz=UTC).strftime("%Y-%m-%d")
    results: list[FrontalAnalysis] = []
    own_client = client is None
    if own_client:
        client = httpx.AsyncClient(timeout=15.0)

    try:
        for pid in panel_ids:
            if cache_dir is not None:
                cached = _read_cache(pid, date_str, cache_dir)
                if cached is not None:
                    results.append(cached)
                    continue

            url = f"{_WPC_BASE}/fronts{pid}f.js"
            try:
                resp = await client.get(url)  # type: ignore[union-attr]
                resp.raise_for_status()
                analysis = parse_wpc_fronts_js(resp.text)
            except (httpx.HTTPError, httpx.HTTPStatusError):
                analysis = FrontalAnalysis(fronts=(), source="WPC National Forecast Chart")

            if cache_dir is not None:
                _write_cache(analysis, pid, date_str, cache_dir)

            results.append(analysis)
    finally:
        if own_client and client is not None:
            await client.aclose()

    return results


def fetch_wpc_fronts_sync(
    panel_ids: list[str],
    **kwargs: object,
) -> list[FrontalAnalysis]:
    """Blocking wrapper around :func:`fetch_wpc_fronts` for CLI use."""
    import asyncio

    return asyncio.run(fetch_wpc_fronts(panel_ids, **kwargs))  # type: ignore[arg-type]
