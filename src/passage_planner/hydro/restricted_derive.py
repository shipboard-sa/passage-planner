"""Validate, normalise and apply local overrides to ProtectedSeas regional extracts.

Purpose: turn the raw dirkwa regional FlatGeobuf files into the derived store the
    router reads: geometries repaired once (not at briefing time), upstream
    levels flattened to columns, our local overrides applied, a confidence tag
    derived, everything written to one GeoPackage (layer "zones", R-tree indexed).
Version: v1 (2026-11-19) - Phase 1 data layer (session-notes/protectedseas-feasibility.md).
Scope: PRODUCTION - passage-planner hydro subsystem; run by restricted_sync.py.
Architecture:
    - Input: <region>.fgb files (FULL variant, never the simplified "display"
      one - feasibility Q-5/Q-6). Upstream fields are consumed as published:
      the activity levels arrive already decoded as strings and are NEVER
      re-decoded (upstream's numeric 1 = PROHIBITED trap; feasibility 3.2).
    - Local overrides (config/restricted_overrides.toml) are OUR data, kept in
      git, each with the evidence that justifies it. They never edit the raw
      files; the original upstream level is kept beside the effective one.
    - Output columns: see _FIELDS. ``anchoring`` is upstream; ``anchoring_eff``
      is after overrides ("suppressed" = not an anchoring restriction).
Invocation: imported by restricted_sync.py (``derive`` after a download,
    ``--rederive`` after editing the overrides file). Needs the [charts] extra.
"""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..errors import HydroError

try:
    import numpy as np
    import pyogrio
    import shapely
    from shapely.geometry import MultiPolygon, Polygon
    _HAS_LIBS = True
except ImportError:  # pragma: no cover
    _HAS_LIBS = False

OVERRIDES_SCHEMA = 1
LEVELS = frozenset({"allowed", "prohibited", "restricted", "unknown", "na"})
ACTIONS = frozenset({"drop_component", "set_anchoring", "suppress_anchoring"})

_FIELDS = (
    "site_id", "name", "country", "state", "authority", "designation", "category", "lfp",
    "anchoring", "mooring", "entry", "speed", "discharge", "fishing",
    "anchoring_eff", "confidence", "override_ids",
    "summary", "source_urls", "season", "eff_from", "eff_to", "data_version",
)

# A sentence that ties "anchor" to a prohibition/restriction word, either order.
_VERB = (r"(?:prohibit\w*|forbid\w*|forbidden|not\s+(?:permitted|allowed)"
         r"|illegal|ban(?:ned)?|restrict\w*)")
_BAN_RE = re.compile(
    rf"(?:{_VERB}[^.\n]{{0,80}}\banchor\w*|\banchor\w*[^.\n]{{0,80}}{_VERB}|\bno\s+anchoring\b)",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class Override:
    """One local correction. ``evidence`` is mandatory: no unexplained overrides."""

    id: str
    action: str
    evidence: str
    site_id: str = ""
    designation_prefix: str = ""
    # W S E N, matched against the component centroid
    bbox: tuple[float, float, float, float] | None = None
    level: str = ""

    def matches(self, site_id: str, designation: str) -> bool:
        if self.site_id:
            return site_id == self.site_id
        return bool(self.designation_prefix) and designation.startswith(self.designation_prefix)


@dataclass(slots=True)
class DeriveReport:
    components_in: int = 0
    components_out: int = 0
    repaired: int = 0
    repair_fallback: int = 0          # make_valid failed; buffer(0) used
    dropped_empty: int = 0
    dropped_by_override: int = 0
    bad_restrictions_json: int = 0
    override_hits: dict[str, int] = field(default_factory=dict)
    by_confidence: dict[str, int] = field(default_factory=dict)
    sources: dict[str, str] = field(default_factory=dict)   # file name -> sha256
    overrides_sha256: str = ""
    derived_utc: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "components_in": self.components_in, "components_out": self.components_out,
            "repaired": self.repaired, "repair_fallback": self.repair_fallback,
            "dropped_empty": self.dropped_empty, "dropped_by_override": self.dropped_by_override,
            "bad_restrictions_json": self.bad_restrictions_json,
            "override_hits": self.override_hits, "by_confidence": self.by_confidence,
            "sources": self.sources, "overrides_sha256": self.overrides_sha256,
            "derived_utc": self.derived_utc,
        }


# --------------------------------------------------------------------------- overrides


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_overrides(path: Path | None) -> list[Override]:
    """Parse and strictly validate the overrides file. None / missing file -> no overrides."""
    if path is None or not path.exists():
        return []
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise HydroError(f"{path}: cannot read overrides: {exc}") from exc
    if raw.get("overrides_version") != OVERRIDES_SCHEMA:
        raise HydroError(f"{path}: overrides_version must be {OVERRIDES_SCHEMA}")
    out: list[Override] = []
    seen: set[str] = set()
    for i, o in enumerate(raw.get("override", [])):
        where = f"{path} override #{i + 1}"
        oid = str(o.get("id", ""))
        action = str(o.get("action", ""))
        evidence = str(o.get("evidence", "")).strip()
        site_id = str(o.get("site_id", ""))
        prefix = str(o.get("designation_prefix", ""))
        level = str(o.get("level", ""))
        if not oid or oid in seen:
            raise HydroError(f"{where}: id missing or duplicated")
        seen.add(oid)
        if action not in ACTIONS:
            raise HydroError(f"{where} ({oid}): action must be one of {sorted(ACTIONS)}")
        if not evidence:
            raise HydroError(f"{where} ({oid}): evidence is required")
        if bool(site_id) == bool(prefix):
            raise HydroError(f"{where} ({oid}): give exactly one of site_id / designation_prefix")
        bbox: tuple[float, float, float, float] | None = None
        if "bbox" in o:
            b = o["bbox"]
            ok = isinstance(b, list) and len(b) == 4 and all(isinstance(x, (int, float)) for x in b)
            if not ok:
                raise HydroError(f"{where} ({oid}): bbox must be [west, south, east, north]")
            bbox = (float(b[0]), float(b[1]), float(b[2]), float(b[3]))
        if action == "drop_component" and (bbox is None or not site_id):
            raise HydroError(f"{where} ({oid}): drop_component needs site_id and bbox")
        if action == "set_anchoring" and level not in LEVELS:
            raise HydroError(f"{where} ({oid}): level must be one of {sorted(LEVELS)}")
        out.append(Override(oid, action, evidence, site_id, prefix, bbox, level))
    return out


# --------------------------------------------------------------------------- normalisation


def anchoring_confidence(anchoring_level: str, summary: str) -> str:
    """text_confirmed | code_only | none - how well the text backs the anchoring code."""
    if anchoring_level not in ("prohibited", "restricted"):
        return "none"
    return "text_confirmed" if _BAN_RE.search(summary) else "code_only"


def _levels(raw: object) -> tuple[dict[str, str], bool]:
    try:
        d = json.loads(str(raw))
    except ValueError:
        return {}, True
    if not isinstance(d, dict):
        return {}, True
    return {str(k): str(v) for k, v in d.items()}, False


def _lvl(d: dict[str, str], key: str) -> str:
    v = d.get(key, "unknown")
    return v if v in LEVELS else "unknown"


def _repair(geom: Any, report: DeriveReport) -> Any:
    if shapely.is_valid(geom):
        return geom
    report.repaired += 1
    try:
        return shapely.make_valid(geom)
    except Exception:
        report.repair_fallback += 1
        return geom.buffer(0)


def _to_multipolygon(geom: Any) -> Any:
    """Keep polygonal parts only (make_valid can emit lines/points/collections)."""
    polys: list[Any] = []
    for part in shapely.get_parts(geom):
        if isinstance(part, Polygon):
            if not part.is_empty:
                polys.append(part)
        elif isinstance(part, MultiPolygon):
            polys.extend(p for p in part.geoms if not p.is_empty)
    return MultiPolygon(polys) if polys else None


def _in_bbox(geom: Any, bbox: tuple[float, float, float, float]) -> bool:
    minx, miny, maxx, maxy = shapely.bounds(geom)
    cx, cy = (minx + maxx) / 2.0, (miny + maxy) / 2.0
    return bool(bbox[0] <= cx <= bbox[2] and bbox[1] <= cy <= bbox[3])


def derive(
    raw_files: list[Path], out_gpkg: Path, overrides: list[Override], *,
    data_version: str, overrides_sha256: str = "",
) -> DeriveReport:
    """Build ``out_gpkg`` from the raw regional files. Raises HydroError on failure.

    The caller stages ``out_gpkg`` in a temporary location and swaps it in only on
    success, so a failure here leaves the live store untouched.
    """
    if not _HAS_LIBS:
        raise HydroError("pyogrio/shapely not installed - run: pip install -e .[charts]")
    report = DeriveReport(overrides_sha256=overrides_sha256)
    cols: dict[str, list[Any]] = {n: [] for n in _FIELDS}
    geoms: list[Any] = []
    hits = {o.id: 0 for o in overrides}

    for path in raw_files:
        report.sources[path.name] = file_sha256(path)
        try:
            meta, _fid, wkb, data = pyogrio.raw.read(str(path))
        except Exception as exc:
            raise HydroError(f"{path.name}: cannot read: {exc}") from exc
        names = [str(n) for n in meta["fields"]]
        f = {n: data[i] for i, n in enumerate(names)}
        missing = {"siteId", "restrictions", "summary", "designation"} - set(f)
        if missing:
            raise HydroError(f"{path.name}: upstream schema changed, missing {sorted(missing)}")
        for i in range(len(wkb)):
            report.components_in += 1
            site_id = str(f["siteId"][i])
            designation = "" if f["designation"][i] is None else str(f["designation"][i])
            g = shapely.from_wkb(wkb[i])
            if g is None or g.is_empty:
                report.dropped_empty += 1
                continue
            g = _repair(g, report)

            applied: list[str] = []
            dropped = False
            for o in overrides:
                if (o.action == "drop_component" and o.matches(site_id, designation)
                        and o.bbox is not None and _in_bbox(g, o.bbox)):
                    hits[o.id] += 1
                    dropped = True
                    break
            if dropped:
                report.dropped_by_override += 1
                continue
            mp = _to_multipolygon(g)
            if mp is None:
                report.dropped_empty += 1
                continue

            lv, bad = _levels(f["restrictions"][i])
            if bad:
                report.bad_restrictions_json += 1
            summary = "" if f["summary"][i] is None else str(f["summary"][i])
            anchoring = _lvl(lv, "anchoring")
            eff = anchoring
            confidence = anchoring_confidence(anchoring, summary)
            for o in overrides:
                if o.action == "drop_component" or not o.matches(site_id, designation):
                    continue
                if o.action == "set_anchoring":
                    eff = o.level
                    confidence = "override"
                elif o.action == "suppress_anchoring":
                    eff = "suppressed"
                    confidence = "none"
                hits[o.id] += 1
                applied.append(o.id)

            row = {
                "site_id": site_id, "name": _s(f["name"][i]), "country": _s(f["country"][i]),
                "state": _s(f["state"][i]), "authority": _s(f["authority"][i]),
                "designation": designation, "category": _s(f["category"][i]),
                "lfp": int(f["lfp"][i]) if f["lfp"][i] is not None else 0,
                "anchoring": anchoring, "mooring": _lvl(lv, "mooring"), "entry": _lvl(lv, "entry"),
                "speed": _lvl(lv, "speed"), "discharge": _lvl(lv, "discharge"),
                "fishing": _lvl(lv, "fishing"),
                "anchoring_eff": eff, "confidence": confidence,
                "override_ids": ",".join(applied),
                "summary": summary, "source_urls": _s(f["sourceUrls"][i]) or "[]",
                "season": _s(f["season"][i]),
                "eff_from": _s(f["effectiveFrom"][i]), "eff_to": _s(f["effectiveTo"][i]),
                "data_version": data_version,
            }
            for n in _FIELDS:
                cols[n].append(row[n])
            geoms.append(mp)
            report.by_confidence[confidence] = report.by_confidence.get(confidence, 0) + 1

    # An override that matched nothing is a finding, not an error (upstream may have fixed it).
    report.override_hits = hits
    report.components_out = len(geoms)
    if not geoms:
        raise HydroError("derive produced no zones - refusing to replace the store")

    report.derived_utc = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    field_data = [
        np.array(cols[n], dtype=np.int32 if n == "lfp" else object) for n in _FIELDS
    ]
    out_gpkg.parent.mkdir(parents=True, exist_ok=True)
    out_gpkg.unlink(missing_ok=True)
    try:
        pyogrio.raw.write(
            str(out_gpkg), geometry=shapely.to_wkb(np.array(geoms, dtype=object)),
            field_data=field_data, fields=list(_FIELDS), crs="EPSG:4326",
            geometry_type="MultiPolygon", driver="GPKG", layer="zones",
        )
    except Exception as exc:
        out_gpkg.unlink(missing_ok=True)
        raise HydroError(f"cannot write {out_gpkg.name}: {exc}") from exc
    return report


def _s(v: object) -> str:
    return "" if v is None else str(v)
