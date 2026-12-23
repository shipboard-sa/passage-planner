"""Data-quality report on the installed restricted-area store - run it after every refresh.

Purpose: re-check, per release, what the ProtectedSeas data can and cannot tell us: anchoring
    coverage by cruising area, texts that state an anchoring ban the code misses, polygons far
    from the rest of their site, overrides that no longer match, what changed since the previous
    installed version, and which listed arrival places sit in a flagged zone.
Version: v1 (2026-12-02) - Phase 5 data upkeep (session-notes/protectedseas-feasibility.md 9);
    repeats the checks of the Phase 0 probe (protectedseas-phase0.py) on the derived store.
Scope: STANDALONE UTILITY - read-only; never changes the store or the overrides file.
Architecture: passage-planner hydro subsystem; reads the store restricted_sync.py installs
    (restricted.gpkg, derive_report.json) and data/arrival_places.toml. A text match is a
    CANDIDATE for config/restricted_overrides.toml, not an override: read the summary first
    (e.g. a ban that names only some sub-zones).
Invocation:
    python -m passage_planner.hydro.restricted_audit --root E:\\charts\\protectedseas [--out R.md]
"""

from __future__ import annotations

import argparse
import json
import math
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..errors import HydroError
from . import restricted as rs
from .restricted_zones import anchor_tier, key_sentence

try:
    import numpy as np
    import pyogrio
    import shapely
    _HAS_LIBS = True
except ImportError:  # pragma: no cover
    _HAS_LIBS = False

FAR_KM = 150.0
LISTED = 40

# A statement that anchoring itself is banned - stricter than the derive step's confidence regex.
_TEXT_BAN = re.compile(
    r"\bno anchoring\b|\banchoring (?:of [a-z ]{0,40})?(?:is |shall be )?"
    r"(?:prohibited|not (?:permitted|allowed))|\bfishing and anchoring is prohibited"
    r"|prohibited (?:to|from) anchor|\bmay not anchor\b|\bshall not anchor\b"
    r"|(?:unlawful|illegal) to anchor|prohibit\w* (?:the )?anchoring",
    re.IGNORECASE,
)

Row = dict[str, Any]
Area = tuple[str, Callable[[Row], bool]]


def _box(s: float, n: float, w: float, e: float) -> Callable[[Row], bool]:
    return lambda r: bool(s <= r["lat"] <= n and w <= r["lon"] <= e)


def _state(code: str) -> Callable[[Row], bool]:
    return lambda r: bool(r["state"] == code)


def _country(*names: str) -> Callable[[Row], bool]:
    return lambda r: r["country"] in names


AREAS: tuple[Area, ...] = (
    ("NOLA - Port B box (27-30.6 N, 90.5-82.5 W)", _box(27.0, 30.6, -90.5, -82.5)),
    ("Louisiana", _state("LA")), ("Mississippi", _state("MS")), ("Alabama", _state("AL")),
    ("Florida", _state("FL")), ("Bahamas", _country("Bahamas")),
    ("Turks and Caicos", _country("Turks and Caicos Islands")),
    ("Puerto Rico", _state("PR")), ("US Virgin Islands", _state("US-VI")),
    ("British Virgin Islands", _country("British Virgin Islands")),
    ("Lesser Antilles (11.5-18.8 N, 63.5-60.5 W)", _box(11.5, 18.8, -63.5, -60.5)),
    ("ABC islands (11.9-12.7 N, 70.2-68.1 W)", _box(11.9, 12.7, -70.2, -68.1)),
)


def load_rows(version_dir: Path) -> list[Row]:
    if not _HAS_LIBS:
        raise HydroError("pyogrio/shapely not installed - run: pip install -e .[charts]")
    try:
        meta, _fid, wkb, data = pyogrio.raw.read(str(version_dir / rs.GPKG), layer=rs.LAYER)
    except Exception as exc:
        raise HydroError(f"cannot read the store in {version_dir}: {exc}") from exc
    names = [str(n) for n in meta["fields"]]
    f = {n: data[i] for i, n in enumerate(names)}
    bounds = shapely.bounds(shapely.from_wkb(wkb)) if len(wkb) else np.zeros((0, 4))
    keep = ("site_id", "name", "country", "state", "designation", "anchoring", "anchoring_eff",
            "entry", "confidence", "summary")
    out: list[Row] = []
    for i in range(len(wkb)):
        r: Row = {k: "" if f[k][i] is None else str(f[k][i]) for k in keep}
        w, s, e, n = (float(v) for v in bounds[i])
        r["lon"], r["lat"] = (w + e) / 2.0, (s + n) / 2.0
        r["bounds"] = (w, s, e, n)
        out.append(r)
    return out


@dataclass(frozen=True, slots=True)
class Coverage:
    area: str
    components: int
    sites: int
    levels: dict[str, int]           # effective anchoring level -> components


def coverage(rows: list[Row], areas: Iterable[Area] = AREAS) -> list[Coverage]:
    out = []
    for name, want in areas:
        hit = [r for r in rows if want(r)]
        out.append(Coverage(name, len(hit), len({r["site_id"] for r in hit}),
                            dict(Counter(r["anchoring_eff"] for r in hit))))
    return out


def text_conflicts(rows: list[Row]) -> list[tuple[str, str, str, str]]:
    """(site_id, name, effective code, sentence) where the text bans anchoring, the code not."""
    seen: dict[str, tuple[str, str, str, str]] = {}
    for r in rows:
        if r["anchoring_eff"] not in ("allowed", "unknown", "na") or r["site_id"] in seen:
            continue
        text = f"{r['name']}. {r['summary']}"
        m = _TEXT_BAN.search(text)
        if m:
            at = text[max(m.start() - 200, 0): m.end() + 200]
            seen[r["site_id"]] = (r["site_id"], r["name"], r["anchoring_eff"], key_sentence(at))
    return [seen[k] for k in sorted(seen)]


def _gap_km(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    dx = max(a[0] - b[2], b[0] - a[2], 0.0)
    dy = max(a[1] - b[3], b[1] - a[3], 0.0)
    return math.hypot(dx * math.cos(math.radians((a[1] + b[1]) / 2.0)), dy) * 111.12


def far_components(rows: list[Row], far_km: float = FAR_KM) -> list[tuple[str, str, float, str]]:
    """A site of 2-5 polygons with one that is far from all the others (the Terra Ceia defect).

    Only anchor-relevant sites; big multi-part fishery sites are legitimately scattered.
    """
    by: dict[str, list[Row]] = defaultdict(list)
    for r in rows:
        by[r["site_id"]].append(r)
    out: list[tuple[str, str, float, str]] = []
    for sid, parts in sorted(by.items()):
        if not 2 <= len(parts) <= 5:
            continue
        for i, r in enumerate(parts):
            tier = anchor_tier(r["anchoring_eff"], r["entry"], r["confidence"], r["designation"])
            if tier is None:
                continue
            gap = min(_gap_km(r["bounds"], o["bounds"]) for j, o in enumerate(parts) if j != i)
            if gap > far_km:
                out.append((sid, r["name"], round(gap), f"{r['lat']:.2f}, {r['lon']:.2f}"))
    return out


def changes(old: list[Row], new: list[Row]) -> dict[str, list[tuple[str, str, str]]]:
    def key(rows: list[Row]) -> dict[str, tuple[str, str]]:
        return {r["site_id"]: (r["name"], f"{r['anchoring_eff']}/entry {r['entry']}")
                for r in rows}
    a, b = key(old), key(new)
    return {
        "added": [(k, b[k][0], b[k][1]) for k in sorted(b.keys() - a.keys())],
        "removed": [(k, a[k][0], a[k][1]) for k in sorted(a.keys() - b.keys())],
        "changed": [(k, b[k][0], f"{a[k][1]} -> {b[k][1]}")
                    for k in sorted(a.keys() & b.keys()) if a[k][1] != b[k][1]],
    }


def arrival_hits(reader: rs.RestrictedAreaReader) -> tuple[int, list[tuple[str, str, str]]]:
    """(places checked, [(place, kind, zones)]) for listed places inside a flagged zone."""
    from ..arrival import load_places
    places = load_places()
    out = []
    for p in places:
        flagged = []
        for h in reader.zones_at(p.lat, p.lon):
            s = h.site
            tier = anchor_tier(s.anchoring_effective, s.levels.entry, s.confidence, s.designation)
            if tier is not None:
                flagged.append(f"{s.name} ({'banned' if tier == 1 else 'check'})")
        if flagged:
            out.append((p.name, str(p.kind), "; ".join(flagged)))
    return len(places), out


def _table(head: list[str], rows: list[list[Any]]) -> list[str]:
    def cell(v: Any) -> str:
        return " ".join(str(v).split()).replace("|", "/")
    return ["| " + " | ".join(head) + " |", "|" + "---|" * len(head),
            *("| " + " | ".join(cell(v) for v in r) + " |" for r in rows), ""]


def _listed(lines: list[str], head: list[str], rows: list[list[Any]]) -> None:
    if not rows:
        lines += ["None.", ""]
        return
    lines += _table(head, rows[:LISTED])
    if len(rows) > LISTED:
        lines += [f"... and {len(rows) - LISTED} more.", ""]


def report(root: Path, *, places: bool = True) -> str:
    vdir = rs.current_dir(root)
    reader = rs.RestrictedAreaReader(root)
    info = reader.info
    if vdir is None or info is None:
        raise HydroError(f"{root}: no restricted-area data installed")
    rows = load_rows(vdir)
    lines = [f"# Restricted-area data audit - {info.version} (dataset {info.dataset_date})", "",
             f"{len(rows)} polygons, {len({r['site_id'] for r in rows})} sites. "
             f"{rs.attribution_short(info)}", "",
             "## Anchoring coverage by area (polygons, effective level after our overrides)", ""]
    levels = ("prohibited", "restricted", "allowed", "unknown", "suppressed")
    lines += _table(["Area", "Polygons", "Sites", *levels],
                    [[c.area, c.components, c.sites, *(c.levels.get(k, 0) for k in levels)]
                     for c in coverage(rows)])

    lines += ["## Text states an anchoring ban, code does not (read before overriding)", ""]
    _listed(lines, ["Site", "Name", "Code", "Text"], [list(x) for x in text_conflicts(rows)])
    lines += [f"## Polygon more than {FAR_KM:.0f} km from the rest of its site", ""]
    _listed(lines, ["Site", "Name", "Gap km", "Centre"], [list(x) for x in far_components(rows)])

    lines += ["## Our overrides", ""]
    try:
        hits = json.loads((vdir / rs.DERIVE_REPORT).read_text(encoding="utf-8"))["override_hits"]
    except (OSError, ValueError, KeyError):
        hits = {}
    _listed(lines, ["Override", "Polygons matched"],
            [[k, v if v else "0 - upstream may have changed: re-read"] for k, v in
             sorted(hits.items())])

    lines += ["## Changes since the previous installed version", ""]
    others = sorted(d for d in (root / "versions").iterdir() if d.is_dir() and d != vdir
                    and (d / rs.GPKG).is_file())
    if not others:
        lines += ["No previous version installed.", ""]
    else:
        diff = changes(load_rows(others[-1]), rows)
        lines += [f"Against {others[-1].name}: {len(diff['added'])} sites added, "
                  f"{len(diff['removed'])} removed, {len(diff['changed'])} changed level.", ""]
        _listed(lines, ["Site", "Name", "Change"],
                [[k, n, f"{what}: {c}"] for what in diff for k, n, c in diff[what]])

    if places:
        total, found = arrival_hits(reader)
        lines += [f"## Listed arrival places inside a flagged zone ({len(found)} of {total})", ""]
        _listed(lines, ["Place", "Kind", "Zones"], [list(x) for x in found])
    return "\n".join(lines)


def main(argv: Iterable[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m passage_planner.hydro.restricted_audit",
                                description="Data-quality report on the restricted-area store.")
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--out", type=Path, help="write the Markdown report here (default: stdout)")
    p.add_argument("--no-places", action="store_true", help="skip the arrival-place check")
    args = p.parse_args(list(argv) if argv is not None else None)
    try:
        text = report(args.root, places=not args.no_places)
    except HydroError as exc:
        print(exc)
        return 1
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + "\n", encoding="utf-8", newline="\n")
        print(f"written: {args.out}")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
