"""Anchor-zone tiers, the engine's anchor_zones.json, and the cockpit's "zones near me" view.

Purpose: turn the derived restricted-area store into (1) the compact zone file the Ship's
    Automation rules engine tests the swing circle against and (2) the list + map geometry
    the cockpit shows around the boat. The tier rules live here and nowhere else.
Version: v1 (2026-12-02) - Phases 3 and 4 (session-notes/protectedseas-feasibility.md 4.5, 5.x).
Scope: PRODUCTION - passage-planner hydro subsystem. ADVISORY data only: a clean result means
    "no KNOWN restriction", never "legal to anchor" (feasibility Q-1).
Architecture:
    - Which components count: effective anchoring prohibited / restricted, or entry
      prohibited (where you may not go you may not anchor; 70 of those sites have no
      anchoring code at all in the 2026-11-16 release). "suppressed" anchoring (local
      overrides, e.g. shellfish) does not count on its own.
    - Tier 1 "banned": effective anchoring prohibited AND (the text confirms it, or a local
      override set it, or the designation is a hard class - security / danger zone,
      restricted or closed area, no-boat / exclusion / no-access).
      Tier 2 "check": everything else that counts.
    - anchor_zones.json: sites with their polygons simplified at about 11 m and rounded to
      5 decimals, so the Pi needs no shapely. The engine contract is that file
      (schema 1); wiki/Data-Model.md "Anchor zone file".
    - zones_near(): the same tiers and the same circle test, with shapely, for the cockpit.
Invocation: imported by restricted_sync.py (writes anchor_zones.json at derive time;
    ``--anchor-zones OUT`` exports from the installed store) and by web/app.py
    (GET /api/restricted/near).
"""

from __future__ import annotations

import json
import math
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from ..errors import HydroError
from . import restricted as rs

try:
    import pyogrio
    import shapely
    from shapely.geometry import Point
    _HAS_LIBS = True
except ImportError:  # pragma: no cover - the [charts] extra is optional
    _HAS_LIBS = False

ANCHOR_ZONES = "anchor_zones.json"
SCHEMA = 1
KIND = "anchor_zones"
SIMPLIFY_DEG = 0.0001          # about 11 m (feasibility 4.5)
DECIMALS = 5                   # about 1.1 m
SENTENCE_MAX = 220

TIER_BANNED = 1
TIER_CHECK = 2
TIER_NEAR = 3                  # a tier 1/2 zone just outside the swing circle: cockpit only

DEFAULT_RADIUS_M = 60.0        # swing circle when the anchor box has no locked circle
NEAR_M = 100.0
M_PER_DEG_LAT = 111_120.0      # 60 NM per degree

NO_DATA_NOTE = "No restriction data here - not a clearance."

_HARD_CLASS = re.compile(
    r"security zone|danger zone|restricted area|vessel restricted|closed area|closure area"
    r"|no[- ]?boat|exclusion zone|no[- ]?entry|no[- ]?access|motorboats prohibited",
    re.IGNORECASE,
)
_ANCHOR_WORD = re.compile(r"anchor", re.IGNORECASE)
_BAN_WORD = re.compile(
    r"prohibit|forbid|not permitted|not allowed|illegal|\bban|restrict|no anchoring|no person",
    re.IGNORECASE,
)


def anchor_tier(anchoring_eff: str, entry: str, confidence: str, designation: str) -> int | None:
    """1 banned / 2 check / None = this component says nothing against anchoring."""
    if anchoring_eff == "prohibited":
        hard = bool(_HARD_CLASS.search(designation))
        return TIER_BANNED if confidence in ("text_confirmed", "override") or hard else TIER_CHECK
    if anchoring_eff == "restricted" or entry == "prohibited":
        return TIER_CHECK
    return None


def reason_for(anchoring_eff: str, entry: str) -> str:
    if anchoring_eff == "prohibited":
        return "anchoring prohibited"
    if entry == "prohibited":
        return "entry prohibited"
    return "anchoring restricted"


def key_sentence(summary: str, limit: int = SENTENCE_MAX) -> str:
    """The sentence worth showing: the first that ties anchoring (else entry) to a ban word.

    Many summaries open with a purpose clause that says nothing, so "first sentence" is useless.
    """
    text = " ".join(summary.split())
    if not text:
        return ""
    parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+", text) if p.strip()]
    pick = next((p for p in parts if _ANCHOR_WORD.search(p) and _BAN_WORD.search(p)), None)
    if pick is None:
        pick = next((p for p in parts if _BAN_WORD.search(p)), parts[0])
    if len(pick) <= limit:
        return pick
    m = _ANCHOR_WORD.search(pick)
    if m and m.end() > limit - 3:                 # keep the word that matters in view
        start = pick.rfind(" ", 0, max(m.start() - limit // 2, 0)) + 1
        pick = "..." + pick[start:]
    if len(pick) <= limit:
        return pick
    return pick[: limit - 3].rsplit(" ", 1)[0] + "..."


# --------------------------------------------------------------------------- the engine file


def _ring(coords: Any) -> list[list[float]]:
    out: list[list[float]] = []
    for c in coords:
        p = [round(float(c[0]), DECIMALS), round(float(c[1]), DECIMALS)]
        if not out or out[-1] != p:
            out.append(p)
    return out


def _polygons(geom: Any) -> list[Any]:
    return [g for g in shapely.get_parts(geom) if g.geom_type == "Polygon" and not g.is_empty]


def _encode_parts(geom: Any) -> list[dict[str, Any]]:
    """[{"b": [w, s, e, n], "r": [outer, hole, ...]}] per polygon, simplified and rounded."""
    parts: list[dict[str, Any]] = []
    for poly in _polygons(geom):
        simple = shapely.simplify(poly, SIMPLIFY_DEG, preserve_topology=True)
        if simple.is_empty or simple.geom_type != "Polygon":
            simple = poly
        rings = [_ring(simple.exterior.coords)] + [_ring(i.coords) for i in simple.interiors]
        rings = [r for r in rings if len(r) >= 4]
        if not rings:                              # smaller than the rounding: keep its box
            w, s, e, n = (round(float(v), DECIMALS) for v in poly.bounds)
            step = 10 ** -DECIMALS
            e, n = max(e, w + step), max(n, s + step)
            rings = [[[w, s], [e, s], [e, n], [w, n], [w, s]]]
        xs = [p[0] for p in rings[0]]
        ys = [p[1] for p in rings[0]]
        parts.append({"b": [min(xs), min(ys), max(xs), max(ys)], "r": rings})
    return parts


@dataclass(frozen=True, slots=True)
class ZoneFileReport:
    sites: int
    parts: int
    vertices: int
    banned: int
    check: int
    size_bytes: int


def build_anchor_zones(version_dir: Path, out_path: Path) -> ZoneFileReport:
    """Write ``out_path`` from ``version_dir`` (restricted.gpkg + manifest.json). Atomic."""
    if not _HAS_LIBS:
        raise HydroError("pyogrio/shapely not installed - run: pip install -e .[charts]")
    try:
        manifest = json.loads((version_dir / rs.MANIFEST).read_text(encoding="utf-8"))
        meta, _fid, wkb, data = pyogrio.raw.read(str(version_dir / rs.GPKG), layer=rs.LAYER)
    except Exception as exc:
        raise HydroError(f"cannot read the store in {version_dir}: {exc}") from exc
    names = [str(n) for n in meta["fields"]]
    f = {n: data[i] for i, n in enumerate(names)}
    info = _info_from_manifest(manifest, version_dir)

    sites: dict[tuple[str, int, str], dict[str, Any]] = {}
    for i in range(len(wkb)):
        eff, entry = str(f["anchoring_eff"][i]), str(f["entry"][i])
        tier = anchor_tier(eff, entry, str(f["confidence"][i]), str(f["designation"][i]))
        if tier is None:
            continue
        parts = _encode_parts(shapely.from_wkb(wkb[i]))
        if not parts:
            continue
        site = rs._site_from_row(f, i)
        reason = reason_for(eff, entry)
        key = (site.site_id, tier, reason)
        rec = sites.get(key)
        if rec is None:
            rec = sites[key] = {
                "id": site.site_id, "name": site.name, "authority": site.authority,
                "designation": site.designation, "tier": tier, "reason": reason,
                "confidence": site.confidence, "from": site.effective_from,
                "to": site.effective_to, "note": key_sentence(site.summary),
                "url": site.source_urls[0] if site.source_urls else "", "parts": [],
            }
        rec["parts"].extend(parts)

    ordered = [sites[k] for k in sorted(sites)]
    doc = {
        "schema": SCHEMA, "kind": KIND,
        "generated_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "dataset": {
            "version": info.version, "dataset_date": info.dataset_date,
            "license": info.license, "attribution_short": rs.attribution_short(info),
            "attribution_full": rs.attribution_full(info),
        },
        "sites": ordered,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_name(out_path.name + ".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=True, separators=(",", ":")), encoding="ascii")
    os.replace(tmp, out_path)
    all_parts = [p for s in ordered for p in s["parts"]]
    return ZoneFileReport(
        sites=len({s["id"] for s in ordered}), parts=len(all_parts),
        vertices=sum(len(r) for p in all_parts for r in p["r"]),
        banned=sum(1 for s in ordered if s["tier"] == TIER_BANNED),
        check=sum(1 for s in ordered if s["tier"] == TIER_CHECK),
        size_bytes=out_path.stat().st_size,
    )


def _info_from_manifest(manifest: Mapping[str, Any], version_dir: Path) -> rs.DatasetInfo:
    return rs.DatasetInfo(
        version=str(manifest.get("version", "")),
        dataset_date=str(manifest.get("datasetDate", "")),
        download_date=str(manifest.get("downloadDate", "")),
        license=str(manifest.get("license", "")),
        citations=tuple(rs.fix_mojibake(str(c)) for c in manifest.get("citations", [])),
        disclaimer=rs.fix_mojibake(str(manifest.get("disclaimer", ""))),
        derived_utc="", components=0, root=version_dir,
    )


# --------------------------------------------------------------------------- cockpit view


def zones_near(
    reader: rs.RestrictedAreaReader, lat: float, lon: float, *,
    radius_m: float = DEFAULT_RADIUS_M, near_m: float = NEAR_M, view_m: float = 1500.0,
    today: date | None = None,
) -> dict[str, Any]:
    """Zones that matter around a position, with geometry clipped to the map view.

    Always returns a dict; ``available`` is False when there is no store.
    ``relation``: inside (the boat is in it) / overlaps (the swing circle reaches it) /
    near (within ``near_m`` of the circle) / view (only visible on the map).
    ``tier``: the zone's own 1 / 2, or 3 when it is merely near, or 0 when only in view
    or out of its seasonal window.
    """
    day = today or date.today()
    out: dict[str, Any] = {
        "available": reader.available, "position": {"lat": lat, "lon": lon},
        "radius_m": radius_m, "near_m": near_m, "view_m": view_m,
        "tier": 0, "zones": [], "note": NO_DATA_NOTE,
        "dataset": None,
    }
    info = reader.info
    if info is None:
        out["note"] = "Restricted-area data is not installed on this computer."
        return out
    age = info.age_days(day)
    out["dataset"] = {
        "version": info.version, "dataset_date": info.dataset_date, "age_days": age,
        "stale": info.is_stale(day), "license": info.license,
        "attribution_short": rs.attribution_short(info),
        "attribution_full": rs.attribution_full(info),
    }
    cos_lat = max(math.cos(math.radians(lat)), 0.01)
    span = max(view_m, radius_m + near_m)
    dlat = span / M_PER_DEG_LAT
    dlon = span / (M_PER_DEG_LAT * cos_lat)
    box = (lon - dlon, lat - dlat, lon + dlon, lat + dlat)
    zones: dict[tuple[str, int, str], dict[str, Any]] = {}
    for site, geom in reader.geometries_in_bbox(*box):
        tier = anchor_tier(site.anchoring_effective, site.levels.entry, site.confidence,
                           site.designation)
        if tier is None:
            continue
        clipped = shapely.clip_by_rect(geom, *box)
        if clipped.is_empty:
            continue
        pt = Point(0.0, 0.0)

        def to_m(c: Any) -> Any:
            return (c - [lon, lat]) * [M_PER_DEG_LAT * cos_lat, M_PER_DEG_LAT]

        # distance and containment use the UNCLIPPED geometry: clipping adds false edges
        local = shapely.transform(geom, to_m)
        inside = bool(local.intersects(pt))
        dist = 0.0 if inside else float(local.distance(pt))
        reason = reason_for(site.anchoring_effective, site.levels.entry)
        key = (site.site_id, tier, reason)
        rec = zones.get(key)
        if rec is None:
            rec = zones[key] = {
                "site_id": site.site_id, "name": site.name, "authority": site.authority,
                "designation": site.designation, "zone_tier": tier, "reason": reason,
                "confidence": site.confidence, "anchoring": site.anchoring_effective,
                "entry": site.levels.entry, "window": [site.effective_from, site.effective_to]
                if site.has_window else None,
                "in_season": site.active_on(day), "note": key_sentence(site.summary),
                "summary": site.summary, "source_urls": list(site.source_urls),
                "inside": False, "distance_m": dist, "rings": [],
            }
        rec["inside"] = rec["inside"] or inside
        rec["distance_m"] = 0.0 if rec["inside"] else min(rec["distance_m"], dist)
        step = max(view_m / 600.0, 1.0) / M_PER_DEG_LAT          # about one map pixel
        for poly in _polygons(clipped):
            simple = shapely.simplify(poly, step, preserve_topology=True)
            if simple.is_empty or simple.geom_type != "Polygon":
                simple = poly
            for ring in [simple.exterior, *simple.interiors]:
                # metres east / north of the boat: the map needs no projection of its own
                pts = [[round((x - lon) * M_PER_DEG_LAT * cos_lat, 1),
                        round((y - lat) * M_PER_DEG_LAT, 1)] for x, y in ring.coords]
                rec["rings"].append(pts)

    for rec in zones.values():
        if rec["inside"]:
            rel = "inside"
        elif rec["distance_m"] <= radius_m:
            rel = "overlaps"
        elif rec["distance_m"] <= radius_m + near_m:
            rel = "near"
        else:
            rel = "view"
        rec["relation"] = rel
        rec["distance_m"] = round(rec["distance_m"], 1)
        if not rec["in_season"] or rel == "view":
            rec["tier"] = 0
        elif rel == "near":
            rec["tier"] = TIER_NEAR
        else:
            rec["tier"] = rec["zone_tier"]
    order = {"inside": 0, "overlaps": 1, "near": 2, "view": 3}
    ranked = sorted(zones.values(), key=lambda r: (r["tier"] or 9, order[r["relation"]],
                                                  r["distance_m"], r["name"]))
    out["zones"] = ranked
    live = [r["tier"] for r in ranked if r["tier"] in (TIER_BANNED, TIER_CHECK)]
    out["tier"] = min(live) if live else (TIER_NEAR if any(r["tier"] == TIER_NEAR
                                                           for r in ranked) else 0)
    return out
