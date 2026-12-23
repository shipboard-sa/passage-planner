"""Synoptic weather chart rendering — isobars, wind barbs, H/L centers.

Purpose: Render synoptic-scale weather charts as inline SVG for the passage
    briefing, from gridded forecast data (SynopticGrid).
Version: v3 (2026-11-12) - v3: hemisphere-scale support (political borders from
    Natural Earth, geographic labels, auto-scaling grid/barb density).  v2: light
    theme, coastline fill from OSM water polygons, improved barb visibility.
    v1 (2026-11-11) - initial.
Scope: PRODUCTION - passage-planner subsystem, called by briefing.py section 3e.
Architecture: Pure rendering module — takes a SynopticGrid + route geometry,
    returns SVG strings.  No I/O, no API calls.  contourpy for isobar
    contouring; everything else is geometry + SVG string building.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

from .route import Route
from .weather.model import FrontalAnalysis, SynopticGrid

try:
    from contourpy import LineType, contour_generator

    _HAS_CONTOURPY = True
except ImportError:  # pragma: no cover
    _HAS_CONTOURPY = False

# Chart dimensions (pixels, SVG viewBox)
_WIDTH = 1000.0
_HEIGHT = 720.0
_MARGIN = 50.0

# Meteorological conventions
_ISOBAR_INTERVAL = 4  # hPa
_HL_THRESHOLD = 2.0  # hPa above/below neighbour average to qualify as a center

# Wind barb geometry (SVG pixels)
_BARB_STAFF = 26.0
_BARB_LONG = 12.0
_BARB_SHORT = 6.0
_BARB_GAP = 5.0
_PENNANT_W = 12.0
_PENNANT_H = 5.5


# ---------------------------------------------------------------------------
# Equirectangular projection
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Vp:
    lat_min: float
    lat_max: float
    lon_min: float
    lon_max: float
    x0: float
    y0: float
    pw: float
    ph: float

    def x(self, lon: float) -> float:
        return self.x0 + (lon - self.lon_min) / (self.lon_max - self.lon_min) * self.pw

    def y(self, lat: float) -> float:
        return self.y0 + (self.lat_max - lat) / (self.lat_max - self.lat_min) * self.ph


def _viewport(grid: SynopticGrid) -> _Vp:
    return _Vp(
        lat_min=min(grid.lats), lat_max=max(grid.lats),
        lon_min=min(grid.lons), lon_max=max(grid.lons),
        x0=_MARGIN, y0=_MARGIN,
        pw=_WIDTH - 2 * _MARGIN, ph=_HEIGHT - 2 * _MARGIN,
    )


# ---------------------------------------------------------------------------
# Grid lines & labels
# ---------------------------------------------------------------------------


def _grid_lines(vp: _Vp) -> str:
    span = max(vp.lat_max - vp.lat_min, vp.lon_max - vp.lon_min)
    step = 10.0 if span > 40 else (5.0 if span > 20 else (2.0 if span > 6 else 1.0))
    parts: list[str] = []

    lat = math.ceil(vp.lat_min / step) * step
    while lat <= vp.lat_max + 0.01:
        yv = vp.y(lat)
        parts.append(
            f'<line x1="{vp.x0:.1f}" y1="{yv:.1f}" '
            f'x2="{vp.x0 + vp.pw:.1f}" y2="{yv:.1f}" class="g"/>'
        )
        ns = "N" if lat >= 0 else "S"
        parts.append(
            f'<text x="{vp.x0 - 3:.1f}" y="{yv:.1f}" class="gl" '
            f'text-anchor="end" dominant-baseline="middle">{abs(lat):.0f}°{ns}</text>'
        )
        lat += step

    lon = math.ceil(vp.lon_min / step) * step
    while lon <= vp.lon_max + 0.01:
        xv = vp.x(lon)
        parts.append(
            f'<line x1="{xv:.1f}" y1="{vp.y0:.1f}" '
            f'x2="{xv:.1f}" y2="{vp.y0 + vp.ph:.1f}" class="g"/>'
        )
        ew = "W" if lon < 0 else ("E" if lon > 0 else "")
        parts.append(
            f'<text x="{xv:.1f}" y="{vp.y0 + vp.ph + 13:.1f}" class="gl" '
            f'text-anchor="middle">{abs(lon):.0f}°{ew}</text>'
        )
        lon += step

    return "\n  ".join(parts)


# ---------------------------------------------------------------------------
# Isobars
# ---------------------------------------------------------------------------


def _isobars(grid: SynopticGrid, vp: _Vp) -> str:
    if not _HAS_CONTOURPY:
        return "<!-- contourpy not installed; isobars unavailable -->"

    pressure: NDArray[np.float64] = np.array(
        [[v if v is not None else np.nan for v in row] for row in grid.pressure_hpa],
        dtype=np.float64,
    )
    if np.all(np.isnan(pressure)):
        return "<!-- no pressure data -->"

    lats = np.array(grid.lats, dtype=np.float64)
    lons = np.array(grid.lons, dtype=np.float64)
    lon2d, lat2d = np.meshgrid(lons, lats)

    p_min, p_max = float(np.nanmin(pressure)), float(np.nanmax(pressure))
    lo = math.floor(p_min / _ISOBAR_INTERVAL) * _ISOBAR_INTERVAL
    hi = math.ceil(p_max / _ISOBAR_INTERVAL) * _ISOBAR_INTERVAL
    levels = list(range(lo, hi + 1, _ISOBAR_INTERVAL))

    gen = contour_generator(lon2d, lat2d, pressure, line_type=LineType.Separate)

    parts: list[str] = []
    for level in levels:
        segs = gen.lines(level)
        for seg in segs:
            if seg is None or len(seg) < 2:
                continue
            svg = [(vp.x(float(pt[0])), vp.y(float(pt[1]))) for pt in seg]  # type: ignore[index]
            d = "M" + "L".join(f"{sx:.1f},{sy:.1f}" for sx, sy in svg)
            parts.append(f'<path d="{d}" class="iso"/>')
            mid = len(svg) // 2
            mx, my = svg[mid]
            parts.append(
                f'<rect x="{mx - 13}" y="{my - 7}" width="26" height="13" '
                f'class="iso-bg"/>'
                f'<text x="{mx:.1f}" y="{my + 3:.1f}" class="iso-t" '
                f'text-anchor="middle">{level}</text>'
            )
    return "\n  ".join(parts)


# ---------------------------------------------------------------------------
# H / L pressure centers
# ---------------------------------------------------------------------------


def _pressure_centers(grid: SynopticGrid, vp: _Vp) -> str:
    p = [
        [v if v is not None else float("nan") for v in row]
        for row in grid.pressure_hpa
    ]
    nr, nc = len(grid.lats), len(grid.lons)
    parts: list[str] = []

    for i in range(1, nr - 1):
        for j in range(1, nc - 1):
            val = p[i][j]
            if math.isnan(val):
                continue
            nb = [
                p[i + di][j + dj]
                for di in (-1, 0, 1) for dj in (-1, 0, 1)
                if (di, dj) != (0, 0) and not math.isnan(p[i + di][j + dj])
            ]
            if len(nb) < 3:
                continue
            avg = sum(nb) / len(nb)
            is_h = all(val > n for n in nb) and (val - avg) > _HL_THRESHOLD
            is_l = all(val < n for n in nb) and (avg - val) > _HL_THRESHOLD
            if not (is_h or is_l):
                continue
            xv, yv = vp.x(grid.lons[j]), vp.y(grid.lats[i])
            letter = "H" if is_h else "L"
            cls = "ch" if is_h else "clo"
            parts.append(
                f'<text x="{xv:.1f}" y="{yv:.1f}" class="{cls}" '
                f'text-anchor="middle" dominant-baseline="central">{letter}</text>'
            )
            parts.append(
                f'<text x="{xv:.1f}" y="{yv + 14:.1f}" class="cv" '
                f'text-anchor="middle">{val:.0f}</text>'
            )
    return "\n  ".join(parts)


# ---------------------------------------------------------------------------
# Wind barbs
# ---------------------------------------------------------------------------


def _barb(speed_kn: float, from_deg: float, cx: float, cy: float) -> str:
    if speed_kn < 2.5:
        return f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="3" class="bc"/>'

    theta = math.radians(from_deg)
    ux, uy = math.sin(theta), -math.cos(theta)
    px, py = -math.cos(theta), -math.sin(theta)

    spd = round(speed_kn / 5) * 5
    pennants = int(spd // 50)
    rem = spd - pennants * 50
    longs = int(rem // 10)
    shorts = 1 if rem % 10 >= 5 else 0

    tip_x, tip_y = cx + ux * _BARB_STAFF, cy + uy * _BARB_STAFF
    parts = [
        f'<line x1="{cx:.1f}" y1="{cy:.1f}" '
        f'x2="{tip_x:.1f}" y2="{tip_y:.1f}" class="bs"/>'
    ]
    pos = 0.0
    for _ in range(pennants):
        bx, by = tip_x - ux * pos, tip_y - uy * pos
        ex, ey = tip_x - ux * (pos + _PENNANT_H), tip_y - uy * (pos + _PENNANT_H)
        fx, fy = bx + px * _PENNANT_W, by + py * _PENNANT_W
        parts.append(
            f'<polygon points="{bx:.1f},{by:.1f} {ex:.1f},{ey:.1f} '
            f'{fx:.1f},{fy:.1f}" class="bp"/>'
        )
        pos += _PENNANT_H + 1.0
    for _ in range(longs):
        bx, by = tip_x - ux * pos, tip_y - uy * pos
        ex, ey = bx + px * _BARB_LONG, by + py * _BARB_LONG
        parts.append(
            f'<line x1="{bx:.1f}" y1="{by:.1f}" x2="{ex:.1f}" y2="{ey:.1f}" class="bl"/>'
        )
        pos += _BARB_GAP
    if shorts:
        bx, by = tip_x - ux * pos, tip_y - uy * pos
        ex, ey = bx + px * _BARB_SHORT, by + py * _BARB_SHORT
        parts.append(
            f'<line x1="{bx:.1f}" y1="{by:.1f}" x2="{ex:.1f}" y2="{ey:.1f}" class="bl"/>'
        )
    return "\n    ".join(parts)


def _wind_barbs(grid: SynopticGrid, vp: _Vp, thin: int = 2) -> str:
    parts: list[str] = []
    for i, lat in enumerate(grid.lats):
        if i % thin != 0:
            continue
        for j, lon in enumerate(grid.lons):
            if j % thin != 0:
                continue
            spd = grid.wind_speed_kn[i][j]
            d = grid.wind_from_deg[i][j]
            if spd is None or d is None:
                continue
            parts.append(_barb(spd, d, vp.x(lon), vp.y(lat)))
    return "\n  ".join(parts)


# ---------------------------------------------------------------------------
# Frontal boundaries
# ---------------------------------------------------------------------------


_FRONT_SYMBOL_SPACING = 30.0  # px between symbols along a front line
_FRONT_TRI_SIZE = 6.0  # triangle half-base
_FRONT_SEMI_R = 5.0  # semicircle radius

_FRONT_COLORS: dict[str, str] = {
    "cold": "#2255bb",
    "warm": "#cc2200",
    "stationary_cold": "#2255bb",
    "stationary_warm": "#cc2200",
    "occluded": "#7733aa",
    "trough": "#996633",
}


def _polyline_svg_points(
    vertices: tuple[tuple[float, float], ...], vp: _Vp,
) -> list[tuple[float, float]]:
    return [(vp.x(lon), vp.y(lat)) for lat, lon in vertices]


def _segment_length(p1: tuple[float, float], p2: tuple[float, float]) -> float:
    return math.hypot(p2[0] - p1[0], p2[1] - p1[1])


def _interpolate_along(
    pts: list[tuple[float, float]], spacing: float,
) -> list[tuple[float, float, float, float]]:
    """Walk along a polyline, yielding (x, y, nx, ny) at regular intervals.

    nx, ny is the unit normal (perpendicular, right-hand side looking forward).
    """
    if len(pts) < 2:
        return []
    results: list[tuple[float, float, float, float]] = []
    accum = spacing / 2  # start offset so symbols don't sit on the first vertex
    for i in range(len(pts) - 1):
        x1, y1 = pts[i]
        x2, y2 = pts[i + 1]
        seg_len = _segment_length(pts[i], pts[i + 1])
        if seg_len < 0.5:
            continue
        dx, dy = (x2 - x1) / seg_len, (y2 - y1) / seg_len
        nx, ny = -dy, dx  # right-hand normal
        while accum <= seg_len:
            px, py = x1 + dx * accum, y1 + dy * accum
            results.append((px, py, nx, ny))
            accum += spacing
        accum -= seg_len
    return results


def _triangle_symbol(
    cx: float, cy: float, nx: float, ny: float, size: float, color: str,
) -> str:
    """Filled triangle pointing in the normal direction."""
    dx, dy = -ny, nx  # tangent direction (parallel to line)
    tip_x = cx + nx * size * 1.5
    tip_y = cy + ny * size * 1.5
    b1_x, b1_y = cx - dx * size, cy - dy * size
    b2_x, b2_y = cx + dx * size, cy + dy * size
    return (
        f'<polygon points="{b1_x:.1f},{b1_y:.1f} {tip_x:.1f},{tip_y:.1f} '
        f'{b2_x:.1f},{b2_y:.1f}" fill="{color}" stroke="none"/>'
    )


def _semicircle_symbol(
    cx: float, cy: float, nx: float, ny: float, r: float, color: str,
) -> str:
    """Filled semicircle bulging in the normal direction."""
    dx, dy = -ny, nx  # tangent direction
    start_x, start_y = cx - dx * r, cy - dy * r
    end_x, end_y = cx + dx * r, cy + dy * r
    sweep = 1 if (nx * dy - ny * dx) >= 0 else 0
    return (
        f'<path d="M{start_x:.1f},{start_y:.1f} '
        f'A{r:.1f},{r:.1f} 0 0 {sweep} {end_x:.1f},{end_y:.1f}" '
        f'fill="{color}" stroke="none"/>'
    )


def _front_line(
    pts: list[tuple[float, float]], color: str, dash: str = "",
) -> str:
    if len(pts) < 2:
        return ""
    d = "M" + "L".join(f"{x:.1f},{y:.1f}" for x, y in pts)
    style = f'stroke="{color}" stroke-width="1.8" fill="none"'
    if dash:
        style += f' stroke-dasharray="{dash}"'
    return f'<path d="{d}" {style}/>'


def _render_cold_front(pts: list[tuple[float, float]]) -> str:
    color = _FRONT_COLORS["cold"]
    parts = [_front_line(pts, color)]
    for cx, cy, nx, ny in _interpolate_along(pts, _FRONT_SYMBOL_SPACING):
        parts.append(_triangle_symbol(cx, cy, nx, ny, _FRONT_TRI_SIZE, color))
    return "\n    ".join(parts)


def _render_warm_front(pts: list[tuple[float, float]]) -> str:
    color = _FRONT_COLORS["warm"]
    parts = [_front_line(pts, color)]
    for cx, cy, nx, ny in _interpolate_along(pts, _FRONT_SYMBOL_SPACING):
        parts.append(_semicircle_symbol(cx, cy, nx, ny, _FRONT_SEMI_R, color))
    return "\n    ".join(parts)


def _render_stationary_front(pts: list[tuple[float, float]]) -> str:
    cold_c = _FRONT_COLORS["stationary_cold"]
    warm_c = _FRONT_COLORS["stationary_warm"]
    parts = [_front_line(pts, "#666688")]
    for idx, (cx, cy, nx, ny) in enumerate(
        _interpolate_along(pts, _FRONT_SYMBOL_SPACING)
    ):
        if idx % 2 == 0:
            parts.append(_triangle_symbol(cx, cy, nx, ny, _FRONT_TRI_SIZE, cold_c))
        else:
            parts.append(
                _semicircle_symbol(cx, cy, -nx, -ny, _FRONT_SEMI_R, warm_c)
            )
    return "\n    ".join(parts)


def _render_occluded_front(pts: list[tuple[float, float]]) -> str:
    color = _FRONT_COLORS["occluded"]
    parts = [_front_line(pts, color)]
    for idx, (cx, cy, nx, ny) in enumerate(
        _interpolate_along(pts, _FRONT_SYMBOL_SPACING)
    ):
        if idx % 2 == 0:
            parts.append(_triangle_symbol(cx, cy, nx, ny, _FRONT_TRI_SIZE, color))
        else:
            parts.append(_semicircle_symbol(cx, cy, nx, ny, _FRONT_SEMI_R, color))
    return "\n    ".join(parts)


def _render_trough(pts: list[tuple[float, float]]) -> str:
    return _front_line(pts, _FRONT_COLORS["trough"], dash="6,4")


_FRONT_RENDERERS: dict[str, object] = {
    "cold": _render_cold_front,
    "warm": _render_warm_front,
    "stationary": _render_stationary_front,
    "occluded": _render_occluded_front,
    "trough": _render_trough,
}


def _frontal_boundaries(analysis: FrontalAnalysis, vp: _Vp) -> str:
    parts: list[str] = []
    for fb in analysis.fronts:
        renderer = _FRONT_RENDERERS.get(fb.front_type)
        if renderer is None:
            continue
        pts = _polyline_svg_points(fb.vertices, vp)
        if len(pts) < 2:
            continue
        svg = renderer(pts)  # type: ignore[operator]
        if svg:
            parts.append(svg)
    return "\n  ".join(parts)


# ---------------------------------------------------------------------------
# Coastline (OSM water polygons)
# ---------------------------------------------------------------------------

CoastlinePolys = list[list[tuple[float, float]]]
CountryBorders = list[list[tuple[float, float]]]
GeoLabel = tuple[float, float, str, str]


def _coastline_layer(polys: CoastlinePolys, vp: _Vp) -> str:
    """Land background + water polygon fills.  The boundary is the coastline."""
    parts: list[str] = [
        f'<rect x="{vp.x0:.1f}" y="{vp.y0:.1f}" '
        f'width="{vp.pw:.1f}" height="{vp.ph:.1f}" class="land"/>',
    ]
    for ring in polys:
        svg_pts = [(vp.x(lon), vp.y(lat)) for lat, lon in ring]
        if len(svg_pts) < 3:
            continue
        d = "M" + "L".join(f"{x:.1f},{y:.1f}" for x, y in svg_pts) + "Z"
        parts.append(f'<path d="{d}" class="water"/>')
    return "\n  ".join(parts)


def _border_layer(borders: CountryBorders, vp: _Vp) -> str:
    """Country border outlines from Natural Earth polygons."""
    parts: list[str] = []
    for ring in borders:
        svg_pts = [(vp.x(lon), vp.y(lat)) for lat, lon in ring]
        if len(svg_pts) < 3:
            continue
        d = "M" + "L".join(f"{x:.1f},{y:.1f}" for x, y in svg_pts) + "Z"
        parts.append(f'<path d="{d}" class="bd"/>')
    return "\n  ".join(parts)


# Water body labels — hardcoded; Natural Earth admin-0 has no ocean features
_WATER_LABELS: list[GeoLabel] = [
    (25.0, -90.0, "Gulf of Mexico", "lb-w"),
    (15.0, -72.0, "Caribbean Sea", "lb-w"),
    (35.0, -50.0, "Atlantic Ocean", "lb-w"),
    (24.5, -79.5, "Straits of Florida", "lb-ws"),
    (22.0, -83.0, "Yucatán Channel", "lb-ws"),
    (19.0, -67.0, "Mona Passage", "lb-ws"),
    (14.0, -62.0, "Windward Is.", "lb-ws"),
    (17.0, -62.5, "Leeward Is.", "lb-ws"),
    (11.5, -66.0, "Leeward Antilles", "lb-ws"),
    (9.0, -80.0, "Isthmus of Panamá", "lb-ws"),
]


def _label_layer(labels: list[GeoLabel], vp: _Vp) -> str:
    """Country and water body name labels."""
    parts: list[str] = []
    for lat, lon, name, css in labels:
        if not (vp.lat_min <= lat <= vp.lat_max
                and vp.lon_min <= lon <= vp.lon_max):
            continue
        sx, sy = vp.x(lon), vp.y(lat)
        parts.append(
            f'<text x="{sx:.1f}" y="{sy:.1f}" class="{css}" '
            f'text-anchor="middle" dominant-baseline="middle">{name}</text>'
        )
    return "\n  ".join(parts)


# ---------------------------------------------------------------------------
# Route track
# ---------------------------------------------------------------------------


def _route_track(route: Route, vp: _Vp) -> str:
    pts = [(vp.x(w.lon), vp.y(w.lat)) for w in route.waypoints]
    if not pts:
        return ""
    d = "M" + "L".join(f"{x:.1f},{y:.1f}" for x, y in pts)
    parts = [f'<path d="{d}" class="rt"/>']
    step = max(1, len(pts) // 10)
    for i, (x, y) in enumerate(pts):
        if i == 0 or i == len(pts) - 1 or i % step == 0:
            parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="2.5" class="rw"/>')
    return "\n  ".join(parts)


# ---------------------------------------------------------------------------
# Chart assembly
# ---------------------------------------------------------------------------


_STYLE = """\
.cbg{fill:#f8f8fa}
.land{fill:#e8e2d6}
.water{fill:#dce8f0;stroke:#dce8f0;stroke-width:.3}
.bd{fill:none;stroke:#aaa;stroke-width:.4}
.g{stroke:#ccc;stroke-width:.3}
.gl{font:9px sans-serif;fill:#777}
.iso{stroke:#4477aa;stroke-width:.9;fill:none}
.iso-bg{fill:rgba(248,248,250,.85);stroke:none}
.iso-t{font:9px sans-serif;fill:#4477aa}
.ch{font:bold 18px sans-serif;fill:#0055aa}
.clo{font:bold 18px sans-serif;fill:#cc2200}
.cv{font:10px sans-serif;fill:#444}
.bs{stroke:#222;stroke-width:1.5}
.bl{stroke:#222;stroke-width:1.5}
.bp{fill:#222;stroke:none}
.bc{fill:none;stroke:#222;stroke-width:1.5}
.rt{stroke:#dd4400;stroke-width:2.8;fill:none;stroke-linecap:round;stroke-linejoin:round}
.rw{fill:#dd4400}
.ti{font:bold 12px sans-serif;fill:#333}
.bo{fill:none;stroke:#999;stroke-width:.5}
.lb-lg{font:bold 11px sans-serif;fill:#555}
.lb-md{font:bold 9px sans-serif;fill:#666}
.lb-sm{font:8px sans-serif;fill:#777}
.lb-w{font:italic bold 11px sans-serif;fill:#4477aa}
.lb-ws{font:italic 8px sans-serif;fill:#5588bb}"""


def render_chart(
    grid: SynopticGrid,
    route: Route,
    day_num: int = 1,
    fronts: FrontalAnalysis | None = None,
    coastline: CoastlinePolys | None = None,
    borders: CountryBorders | None = None,
    labels: list[GeoLabel] | None = None,
) -> str:
    """Assemble one synoptic chart as self-contained inline SVG."""
    vp = _viewport(grid)
    lat_span = vp.lat_max - vp.lat_min
    lon_span = vp.lon_max - vp.lon_min
    hemisphere = max(lat_span, lon_span) > 20

    barb_thin = 3 if hemisphere else 2

    vt = grid.valid_time.strftime("%a %d %b %H%MZ")
    title = (
        f'<text x="{_WIDTH / 2:.0f}" y="16" class="ti" '
        f'text-anchor="middle">Day {day_num}: {vt} — {grid.model}</text>'
    )
    bg = (
        f'<rect x="0" y="0" width="{_WIDTH:.0f}" height="{_HEIGHT:.0f}" class="cbg"/>'
    )
    border = (
        f'<rect x="{vp.x0:.1f}" y="{vp.y0:.1f}" '
        f'width="{vp.pw:.1f}" height="{vp.ph:.1f}" class="bo"/>'
    )
    clip = (
        f'<defs><clipPath id="chart-clip-{day_num}">'
        f'<rect x="{vp.x0:.1f}" y="{vp.y0:.1f}" '
        f'width="{vp.pw:.1f}" height="{vp.ph:.1f}"/>'
        f'</clipPath></defs>'
    )
    clip_open = f'<g clip-path="url(#chart-clip-{day_num})">'
    clip_close = "</g>"

    coast_svg = ""
    if coastline:
        coast_svg = f"{clip_open}\n  {_coastline_layer(coastline, vp)}\n  {clip_close}"

    borders_svg = ""
    if borders:
        borders_svg = f"{clip_open}\n  {_border_layer(borders, vp)}\n  {clip_close}"

    fronts_svg = ""
    if fronts is not None and fronts.fronts:
        inner = _frontal_boundaries(fronts, vp)
        if inner:
            fronts_svg = f"{clip_open}\n  {inner}\n  {clip_close}"

    all_labels = list(_WATER_LABELS)
    if labels:
        all_labels.extend(labels)
    labels_svg = _label_layer(all_labels, vp) if all_labels else ""

    barbs_svg = _wind_barbs(grid, vp, thin=barb_thin)
    return "\n".join([
        f'<svg xmlns="http://www.w3.org/2000/svg" '
        f'viewBox="0 0 {_WIDTH:.0f} {_HEIGHT:.0f}" '
        f'style="width:100%">',
        f"<style>{_STYLE}</style>",
        clip,
        bg,
        coast_svg,
        borders_svg,
        border,
        _grid_lines(vp),
        _isobars(grid, vp),
        fronts_svg,
        _pressure_centers(grid, vp),
        barbs_svg,
        _route_track(route, vp),
        labels_svg,
        title,
        "</svg>",
    ])
