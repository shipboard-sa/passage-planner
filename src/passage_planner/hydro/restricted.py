"""Query the local ProtectedSeas Navigator restricted-area store.

Purpose: answer "which restricted / protected areas is this point (or circle)
    in, and what do they say about anchoring, entry, speed?" from the offline
    store built by restricted_sync.py - no network, no raw-file parsing.
Version: v2 (2026-12-02) - geometries_in_bbox() for the cockpit map (restricted_zones.py).
    v1 (2026-11-19) - Phase 1 data layer (session-notes/protectedseas-feasibility.md).
Scope: PRODUCTION - passage-planner hydro subsystem. ADVISORY data only: a clean
    result means "no KNOWN restriction", never "legal to anchor" (feasibility Q-1).
Architecture:
    - Store layout (root = <charts_root>/protectedseas):
        current.json                       pointer {version, dir, ...}
        versions/<tag>/manifest.json       upstream manifest (attribution source)
        versions/<tag>/restricted.gpkg     derived, validated store (layer "zones")
        versions/<tag>/derive_report.json  what the derive step did
      restricted_sync.py writes it; this module only reads it.
    - Reads the GeoPackage with pyogrio (bbox pushdown through the R-tree) and
      shapely for the exact test. Missing data, missing libraries or a corrupt
      store degrade to "not available" / empty results - never an exception.
    - Corridor (route) queries, briefing text and the engine's anchor-set rule
      are later phases; this module provides the primitives they build on.
Invocation: imported by the briefing code (Phase 2) and by
    ``python -m passage_planner.hydro.restricted_sync --status`` / ``--at LAT LON``.
"""

from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

log = logging.getLogger("passage_planner.restricted")

try:
    import numpy as np
    import pyogrio
    import shapely
    from shapely.geometry import LineString, Point
    _HAS_LIBS = True
except ImportError:  # pragma: no cover - the [charts] extra is optional
    _HAS_LIBS = False

POINTER = "current.json"
GPKG = "restricted.gpkg"
LAYER = "zones"
MANIFEST = "manifest.json"
DERIVE_REPORT = "derive_report.json"
POINTER_SCHEMA = 1
STALE_DAYS = 60
NM_PER_DEG_LAT = 60.0

# Anchoring "effective" levels: the five upstream strings plus "suppressed"
# (local rule: not an anchoring restriction - e.g. shellfish water-quality closures).
ANCHOR_BLOCKING = ("prohibited", "restricted")


@dataclass(frozen=True, slots=True)
class Levels:
    """Upstream activity levels, exactly as published (never re-decoded)."""

    anchoring: str
    mooring: str
    entry: str
    speed: str
    discharge: str
    fishing: str


@dataclass(frozen=True, slots=True)
class Site:
    """One restricted area (a site); a site may have several polygon components."""

    site_id: str
    name: str
    country: str
    state: str
    authority: str
    designation: str
    category: str
    lfp: int
    levels: Levels
    anchoring_effective: str   # levels.anchoring after local overrides/rules
    confidence: str            # text_confirmed | code_only | override | none
    override_ids: tuple[str, ...]
    summary: str               # ALWAYS show with any alert (feasibility Q-2)
    source_urls: tuple[str, ...]
    season: str
    effective_from: str        # "MM-DD" or ""
    effective_to: str          # "MM-DD" or ""
    data_version: str

    @property
    def has_window(self) -> bool:
        return bool(self.effective_from and self.effective_to)

    def active_on(self, day: date) -> bool:
        """True if the recurring MM-DD window covers ``day`` (or there is no window)."""
        return window_active(self.effective_from, self.effective_to, day)

    @property
    def anchoring_blocking(self) -> bool:
        return self.anchoring_effective in ANCHOR_BLOCKING


@dataclass(frozen=True, slots=True)
class ZoneHit:
    """A site found by a query: inside the point, or within the search radius."""

    site: Site
    inside: bool
    distance_nm: float   # 0.0 when inside; else nearest-edge distance (approximate)


@dataclass(frozen=True, slots=True)
class RouteCrossing:
    """A restricted zone that a route corridor passes through or near."""

    site: Site
    leg_indices: tuple[int, ...]   # which legs of the route intersect this zone
    transiting: bool               # True = route passes through, False = nearby only


@dataclass(frozen=True, slots=True)
class DatasetInfo:
    """What is installed - printed beside every output that uses the data."""

    version: str
    dataset_date: str
    download_date: str
    license: str
    citations: tuple[str, ...]
    disclaimer: str
    derived_utc: str
    components: int
    root: Path

    def age_days(self, today: date | None = None) -> int | None:
        try:
            d = date.fromisoformat(self.dataset_date)
        except ValueError:
            return None
        return ((today or date.today()) - d).days

    def is_stale(self, today: date | None = None) -> bool:
        age = self.age_days(today)
        return age is None or age > STALE_DAYS


def fix_mojibake(text: str) -> str:
    """The upstream manifest ships "(R)" as a UTF-8 double-encoded sequence; repair it."""
    if "Â" not in text:
        return text
    try:
        return text.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return text


def window_active(effective_from: str, effective_to: str, day: date) -> bool:
    """Evaluate a recurring MM-DD window; it may wrap the year (``11-15`` .. ``11-14``)."""
    if not effective_from or not effective_to:
        return True
    try:
        f = (int(effective_from[:2]), int(effective_from[3:5]))
        t = (int(effective_to[:2]), int(effective_to[3:5]))
    except (ValueError, IndexError):
        return True  # unparsable window: treat as always active (the safe side)
    today = (day.month, day.day)
    if f <= t:
        return f <= today <= t
    return today >= f or today <= t


# --------------------------------------------------------------------------- pointer


def read_pointer(root: Path) -> dict[str, Any] | None:
    """Read <root>/current.json; None if absent, unreadable or of an unknown schema."""
    try:
        data = json.loads((root / POINTER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("schema") != POINTER_SCHEMA:
        return None
    if not isinstance(data.get("dir"), str) or not isinstance(data.get("version"), str):
        return None
    return data


def current_dir(root: Path) -> Path | None:
    ptr = read_pointer(root)
    if ptr is None:
        return None
    d = (root / str(ptr["dir"]))
    # The pointer must stay inside the store (a hand-edited pointer must not escape it).
    try:
        d.resolve().relative_to(root.resolve())
    except ValueError:
        return None
    return d if d.is_dir() else None


# --------------------------------------------------------------------------- reader


def _str(v: object) -> str:
    return "" if v is None else str(v)


def _json_list(v: object) -> tuple[str, ...]:
    try:
        data = json.loads(_str(v) or "[]")
    except ValueError:
        return ()
    return tuple(str(x) for x in data) if isinstance(data, list) else ()


class RestrictedAreaReader:
    """Read-only access to the current restricted-area store under ``root``."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self._dir: Path | None = None
        self._info: DatasetInfo | None = None
        self._probed = False

    # ---- state

    def _probe(self) -> None:
        if self._probed:
            return
        self._probed = True
        if not _HAS_LIBS:
            log.info("restricted: pyogrio/shapely not installed - layer unavailable")
            return
        d = current_dir(self.root)
        if d is None or not (d / GPKG).is_file():
            return
        try:
            manifest = json.loads((d / MANIFEST).read_text(encoding="utf-8"))
            report = json.loads((d / DERIVE_REPORT).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            log.warning("restricted: store at %s has no readable manifest/report", d)
            return
        self._dir = d
        self._info = DatasetInfo(
            version=_str(manifest.get("version")),
            dataset_date=_str(manifest.get("datasetDate")),
            download_date=_str(manifest.get("downloadDate")),
            license=_str(manifest.get("license")),
            citations=tuple(fix_mojibake(_str(c)) for c in manifest.get("citations", [])),
            disclaimer=fix_mojibake(_str(manifest.get("disclaimer"))),
            derived_utc=_str(report.get("derived_utc")),
            components=int(report.get("components_out", 0)),
            root=self.root,
        )

    @property
    def available(self) -> bool:
        self._probe()
        return self._info is not None

    @property
    def info(self) -> DatasetInfo | None:
        self._probe()
        return self._info

    # ---- queries

    def zones_at(
        self, lat: float, lon: float, *, radius_nm: float = 0.0,
    ) -> list[ZoneHit]:
        """Sites containing the point, plus (if ``radius_nm`` > 0) sites within that radius.

        Grouped by site (a site's several polygons yield one hit, nearest component).
        Sorted: inside first, then by distance. Empty if the store is unavailable.
        """
        if not self.available or self._dir is None:
            return []
        deg_lat = radius_nm / NM_PER_DEG_LAT
        cos_lat = max(math.cos(math.radians(lat)), 0.01)
        deg_lon = radius_nm / (NM_PER_DEG_LAT * cos_lat)
        pad = 1e-6
        bbox = (lon - deg_lon - pad, lat - deg_lat - pad, lon + deg_lon + pad, lat + deg_lat + pad)
        rows = self._read(bbox)
        if rows is None:
            return []
        fields, geoms = rows
        pt = Point(lon, lat)
        best: dict[str, ZoneHit] = {}
        for i in range(len(geoms)):
            g = geoms[i]
            inside = bool(g.contains(pt) or g.touches(pt))
            if inside:
                dist = 0.0
            elif radius_nm > 0.0:
                dist = _distance_nm(g, lat, lon, cos_lat)
                if dist > radius_nm:
                    continue
            else:
                continue
            site = _site_from_row(fields, i)
            prior = best.get(site.site_id)
            hit = ZoneHit(site, inside, dist)
            if prior is None or (hit.inside, -hit.distance_nm) > (prior.inside, -prior.distance_nm):
                best[site.site_id] = hit
        return sorted(best.values(), key=lambda h: (not h.inside, h.distance_nm, h.site.name))

    def zones_in_bbox(self, west: float, south: float, east: float, north: float) -> list[Site]:
        """All sites whose polygons touch the box (one record per site)."""
        if not self.available or self._dir is None:
            return []
        rows = self._read((west, south, east, north))
        if rows is None:
            return []
        fields, geoms = rows
        seen: dict[str, Site] = {}
        for i in range(len(geoms)):
            sid = _str(fields["site_id"][i])
            if sid not in seen:
                seen[sid] = _site_from_row(fields, i)
        return sorted(seen.values(), key=lambda s: (s.name, s.site_id))

    def geometries_in_bbox(
        self, west: float, south: float, east: float, north: float,
    ) -> list[tuple[Site, Any]]:
        """(site, polygon component) for every component touching the box - for maps."""
        if not self.available or self._dir is None:
            return []
        rows = self._read((west, south, east, north))
        if rows is None:
            return []
        fields, geoms = rows
        return [(_site_from_row(fields, i), geoms[i]) for i in range(len(geoms))]

    def zones_along_route(
        self,
        legs: list[tuple[int, float, float, float, float]],
        *,
        buffer_nm: float = 0.1,
    ) -> list[RouteCrossing]:
        """Restricted zones crossed or nearby for a sequence of legs.

        Each leg is ``(index, start_lat, start_lon, end_lat, end_lon)``.
        The buffer (NM) widens the corridor; default 0.1 NM (~185 m).

        Returns one ``RouteCrossing`` per distinct site, sorted by first
        leg encountered.  Empty if the store is unavailable.
        """
        if not self.available or self._dir is None or not _HAS_LIBS:
            return []

        # Collect per-site hits keyed by site_id -> (Site, set of leg indices, transiting?)
        per_site: dict[str, tuple[Site, set[int], bool]] = {}

        for leg_idx, slat, slon, elat, elon in legs:
            # Bounding box for this leg plus the buffer
            pad_lat = buffer_nm / NM_PER_DEG_LAT
            cos_lat = max(math.cos(math.radians((slat + elat) / 2.0)), 0.01)
            pad_lon = buffer_nm / (NM_PER_DEG_LAT * cos_lat)
            w = min(slon, elon) - pad_lon
            s = min(slat, elat) - pad_lat
            e = max(slon, elon) + pad_lon
            n = max(slat, elat) + pad_lat
            rows = self._read((w, s, e, n))
            if rows is None:
                continue
            fields, geoms = rows

            # Build a line from start to end for intersection testing
            leg_line = LineString([(slon, slat), (elon, elat)])
            leg_buf = leg_line.buffer(buffer_nm / NM_PER_DEG_LAT)

            for i in range(len(geoms)):
                g = geoms[i]
                intersects = bool(g.intersects(leg_buf))
                if not intersects:
                    continue
                site = _site_from_row(fields, i)
                sid = site.site_id
                transiting = bool(g.intersects(leg_line))
                if sid in per_site:
                    existing_site, existing_legs, existing_transit = per_site[sid]
                    existing_legs.add(leg_idx)
                    per_site[sid] = (existing_site, existing_legs, existing_transit or transiting)
                else:
                    per_site[sid] = (site, {leg_idx}, transiting)

        result: list[RouteCrossing] = []
        for site, leg_set, transiting in per_site.values():
            result.append(RouteCrossing(
                site=site,
                leg_indices=tuple(sorted(leg_set)),
                transiting=transiting,
            ))
        result.sort(key=lambda c: (c.leg_indices[0] if c.leg_indices else 0, c.site.name))
        return result

    # ---- internals

    def _read(self, bbox: tuple[float, float, float, float]) -> tuple[dict[str, Any], Any] | None:
        assert self._dir is not None
        try:
            meta, _fid, geom, data = pyogrio.raw.read(
                str(self._dir / GPKG), layer=LAYER, bbox=bbox,
            )
        except Exception as exc:  # corrupt store, GDAL error: degrade, do not crash a briefing
            log.warning("restricted: read failed (%s) - treating as no data", exc)
            return None
        names = [str(n) for n in meta["fields"]]
        fields = {n: data[i] for i, n in enumerate(names)}
        geoms = shapely.from_wkb(geom) if len(geom) else np.array([], dtype=object)
        return fields, geoms


def _distance_nm(geom: Any, lat: float, lon: float, cos_lat: float) -> float:
    """Approximate point-to-polygon distance in NM (equirectangular, fine below ~1 degree)."""
    scaled = shapely.transform(geom, lambda c: c * np.array([cos_lat, 1.0]))
    p = Point(lon * cos_lat, lat)
    return float(scaled.distance(p)) * NM_PER_DEG_LAT


def _site_from_row(f: dict[str, Any], i: int) -> Site:
    return Site(
        site_id=_str(f["site_id"][i]), name=_str(f["name"][i]),
        country=_str(f["country"][i]), state=_str(f["state"][i]),
        authority=_str(f["authority"][i]), designation=_str(f["designation"][i]),
        category=_str(f["category"][i]), lfp=int(f["lfp"][i]),
        levels=Levels(
            anchoring=_str(f["anchoring"][i]), mooring=_str(f["mooring"][i]),
            entry=_str(f["entry"][i]), speed=_str(f["speed"][i]),
            discharge=_str(f["discharge"][i]), fishing=_str(f["fishing"][i]),
        ),
        anchoring_effective=_str(f["anchoring_eff"][i]),
        confidence=_str(f["confidence"][i]),
        override_ids=tuple(x for x in _str(f["override_ids"][i]).split(",") if x),
        summary=_str(f["summary"][i]), source_urls=_json_list(f["source_urls"][i]),
        season=_str(f["season"][i]),
        effective_from=_str(f["eff_from"][i]), effective_to=_str(f["eff_to"][i]),
        data_version=_str(f["data_version"][i]),
    )


# --------------------------------------------------------------------------- attribution


def attribution_short(info: DatasetInfo) -> str:
    """One-line tag for every briefing/cockpit use (feasibility section 7)."""
    return (f"Restricted-area data: ProtectedSeas Navigator ({info.license}), dataset "
            f"{info.dataset_date} - advisory, verify with the managing authority.")


def attribution_full(info: DatasetInfo) -> str:
    """Full citation block, built from the stored manifest (never hard-coded)."""
    lines = [f"Data: ProtectedSeas Navigator ({info.license}).",
             *info.citations,
             info.disclaimer,
             "Licence: https://creativecommons.org/licenses/by/4.0/ - modified: filtered, "
             "geometry-repaired and merged by Your Vessel."]
    return " ".join(x for x in lines if x)
