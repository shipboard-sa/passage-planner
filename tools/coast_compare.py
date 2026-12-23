"""
Purpose: Measure how far the Natural Earth 1:10m coastline (the engine's offshore watch and
    coastal.py) differs from the OpenStreetMap coastline, along routes and over regions, and
    what that does to a "more than 12 NM from land" decision (TODO-046c).
Version: v1 (2026-12-02)
Scope: STANDALONE UTILITY - report only; changes no data and no setting.
Architecture: passage-planner tools/. Both coastlines go through the same nearest-segment code
    (hydro/landdist.CoastSegments, the projection coastal.py and the engine use), so a
    difference is a difference of data. Natural Earth: data/coastline_caribbean.geojson
    (the same file the engine bundles). OSM: <charts_root>/osm_water. The engine's rule
    (offshore above 12 NM, inshore again below 10 NM, offshore outside the data box) is
    restated here from SwallowAutomation engine.yml / builtins/offshore_watch.py.
Invocation: .venv/Scripts/python.exe tools/coast_compare.py [--charts charts/osm_water]
    [--route FILE.gpx ...] [--spacing 2.0] [--no-regions] > report.md
    About 10 minutes with all regions at 2 NM. Needs the [charts] extras.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
import time
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from passage_planner.coastal import BOUNDS  # noqa: E402
from passage_planner.geo import great_circle_nm  # noqa: E402
from passage_planner.hydro.landdist import CoastSegments, LandIndex  # noqa: E402
from passage_planner.passage import PassagePlan  # noqa: E402
from passage_planner.route import parse_gpx  # noqa: E402

NE_FILE = ROOT / "data" / "coastline_caribbean.geojson"
LIMIT_NM = 12.0
BACK_NM = 10.0              # the engine's inshore threshold (12 - 2 hysteresis)
NEAR_NM = 25.0              # regional statistics: sea within this of either coastline
SPEED_KN = 6.0
ROUTE_STEP_NM = 0.25
READ_NM = 60.0              # coastline read beyond a region or route; must exceed NEAR_NM
LACKS_NM = 2.0              # a coast point this far from the other coastline is "missing" there

# name, lat_min, lat_max, lon_min, lon_max (inside the data box, away from its edges)
REGIONS = [
    ("US Gulf coast", 27.5, 30.8, -97.5, -83.5),
    ("Florida peninsula and Keys", 24.0, 30.8, -83.5, -79.6),
    ("Georgia / South Carolina", 30.8, 32.3, -81.5, -78.5),
    ("Bahamas", 22.0, 27.4, -79.6, -72.6),
    ("Turks and Caicos", 20.8, 22.1, -72.6, -70.8),
    ("Hispaniola north, Puerto Rico, Virgins", 17.4, 20.8, -72.6, -64.0),
    ("Leeward and Windward Islands", 11.8, 18.9, -64.0, -59.3),
    ("ABC islands and Venezuela coast", 10.6, 13.2, -70.6, -66.8),
    ("Belize to Panama (Caribbean side)", 9.2, 21.5, -88.8, -79.0),
]


def natural_earth() -> CoastSegments:
    data = json.loads(NE_FILE.read_text(encoding="utf-8"))
    a: list[list[float]] = []
    b: list[list[float]] = []
    line: list[int] = []
    for i, feat in enumerate(data["features"]):
        if feat["geometry"]["type"] != "LineString":
            continue
        pts = feat["geometry"]["coordinates"]
        for p, q in pairwise(pts):
            a.append(p[:2])
            b.append(q[:2])
            line.append(i)
    return CoastSegments(np.array(a, float), np.array(b, float), np.array(line))


def engine_offshore(distances: list[float | None]) -> list[bool]:
    """The engine's state along a series of fixes (None = outside its data box)."""
    state = False
    out: list[bool] = []
    for d in distances:
        if d is None or (not state and d > LIMIT_NM):
            state = True
        elif state and d < BACK_NM:
            state = False
        out.append(state)
    return out


def pct(values: list[float], q: float) -> float:
    return float(np.percentile(values, q)) if values else float("nan")


def ne_distance(ne: CoastSegments, lat: float, lon: float) -> tuple[float, float, float] | None:
    if not BOUNDS.contains(lat, lon):
        return None
    return ne.nearest(lat, lon)


def route_report(path: Path, charts: Path, ne: CoastSegments) -> None:
    route = parse_gpx(path)
    plan = PassagePlan(route, datetime(2026, 1, 1, tzinfo=UTC), SPEED_KN)
    index = LandIndex.load(charts, [(w.lat, w.lon) for w in route.waypoints], search_nm=200.0)
    fixes = plan.sample_fixes(ROUTE_STEP_NM)
    rows = []
    for f in fixes:
        o = index.fix(f.lat, f.lon)
        n = ne_distance(ne, f.lat, f.lon)
        rows.append((f.cumulative_nm, f.lat, f.lon, o, n[0] if n else None))
    sea = [
        (nm, n - o.distance_nm, o.distance_nm, n)
        for nm, _, _, o, n in rows
        if o is not None and o.in_sea and not o.at_least and n is not None
    ]
    print(f"\n### {path.name} ({route.total_nm:.0f} NM, a fix every {ROUTE_STEP_NM} NM)\n")
    near = [d for _, d, o, n in sea if min(o, n) <= NEAR_NM]
    print(f"- Sea fixes within {NEAR_NM:.0f} NM of land: {len(near)}. Natural Earth minus OSM: "
          f"median {pct(near, 50):+.2f} NM, median size {pct([abs(d) for d in near], 50):.2f}, "
          f"95th {pct([abs(d) for d in near], 95):.2f}, "
          f"largest {max(near, key=abs, default=float('nan')):+.2f}.")
    band = [d for _, d, o, n in sea if 8.0 <= o <= 16.0]
    if band:
        print(f"- Of those, OSM distance 8-16 NM ({len(band)} fixes): median size "
              f"{pct([abs(d) for d in band], 50):.2f} NM, 95th "
              f"{pct([abs(d) for d in band], 95):.2f}, range {min(band):+.2f} to {max(band):+.2f}.")

    # off the sea polygons the vessel is inshore by definition: OSM distance 0
    osm_state = engine_offshore([None if o is None else o.distance_nm for *_, o, _n in rows])
    ne_state = engine_offshore([n for *_, n in rows])
    step_h = [
        (rows[i][0] - rows[i - 1][0]) / SPEED_KN for i in range(1, len(rows))
    ]
    only_ne = sum(h for h, a, b in zip(step_h, ne_state[1:], osm_state[1:], strict=True)
                  if a and not b)
    only_osm = sum(h for h, a, b in zip(step_h, ne_state[1:], osm_state[1:], strict=True)
                   if b and not a)
    total = sum(h for h, a in zip(step_h, ne_state[1:], strict=True) if a)
    print(f"- Engine rule on each coastline, at {SPEED_KN:.0f} kn: offshore {total:.1f} h on "
          f"Natural Earth; offshore only on Natural Earth {only_ne:.2f} h; offshore only on "
          f"OSM {only_osm:.2f} h.")
    print("\n| Switch | Natural Earth at NM | OSM at NM | Difference |")
    print("|---|--:|--:|--:|")
    switches = {}
    for name, state in (("ne", ne_state), ("osm", osm_state)):
        switches[name] = [
            (rows[i][0], state[i]) for i in range(1, len(state)) if state[i] != state[i - 1]
        ]
    used: set[int] = set()
    for nm, offshore in switches["ne"]:
        match = min(
            (i for i, (m, s) in enumerate(switches["osm"])
             if s == offshore and i not in used and abs(m - nm) < 15.0),
            key=lambda i: abs(switches["osm"][i][0] - nm), default=None,
        )
        word = "to offshore" if offshore else "to inshore"
        if match is None:
            print(f"| {word} | {nm:.2f} | none | |")
        else:
            used.add(match)
            other = switches["osm"][match][0]
            print(f"| {word} | {nm:.2f} | {other:.2f} | {nm - other:+.2f} NM |")
    for i, (nm, offshore) in enumerate(switches["osm"]):
        if i not in used:
            print(f"| {'to offshore' if offshore else 'to inshore'} | none | {nm:.2f} | |")


def region_report(
    name: str, box: tuple[float, float, float, float], charts: Path, ne: CoastSegments,
    spacing: float,
) -> dict[str, object]:
    lat0, lat1, lon0, lon1 = box
    index = LandIndex.load(charts, [(lat0, lon0), (lat1, lon1)], search_nm=READ_NM)
    cell = spacing * spacing
    sizes: list[float] = []
    signed: list[float] = []
    area = {"near": 0.0, "ne_far": 0.0, "osm_far": 0.0, "ne_far_back": 0.0, "osm_far_back": 0.0,
            "ne_far_missing": 0.0, "osm_far_missing": 0.0, "decided": 0.0}
    worst: dict[str, list[tuple[float, float, float, float, float, float, float]]] = {
        "ne_far": [], "osm_far": [],
    }
    lat = lat0
    while lat <= lat1:
        dlon = spacing / (60.0 * math.cos(math.radians(lat)))
        lon = lon0
        while lon <= lon1:
            point_lon, lon = lon, lon + dlon
            if not index.in_sea(lat, point_lon):
                continue
            n = ne.nearest(lat, point_lon)
            o = index.fix(lat, point_lon)
            assert n is not None and o is not None
            nd, od = n[0], o.distance_nm
            if min(nd, od) > NEAR_NM:
                continue
            area["near"] += cell
            if not o.at_least:
                sizes.append(abs(nd - od))
                signed.append(nd - od)
            if nd > LIMIT_NM or od > LIMIT_NM:
                area["decided"] += cell
            if nd > LIMIT_NM >= od:
                # Natural Earth says offshore, OSM says within 12 NM
                assert o.land_lat is not None and o.land_lon is not None
                area["ne_far"] += cell
                if od < BACK_NM:
                    area["ne_far_back"] += cell
                there = ne.nearest(o.land_lat, o.land_lon)
                assert there is not None
                if there[0] > LACKS_NM:
                    area["ne_far_missing"] += cell
                worst["ne_far"].append(
                    (nd - od, lat, point_lon, nd, od, o.land_lat, o.land_lon))
            elif od > LIMIT_NM >= nd:
                # Natural Earth says within 12 NM, OSM says offshore
                area["osm_far"] += cell
                if nd < BACK_NM:
                    area["osm_far_back"] += cell
                there = index.coast.nearest(n[1], n[2])
                if there is None or there[0] > LACKS_NM:
                    area["osm_far_missing"] += cell
                worst["osm_far"].append((od - nd, lat, point_lon, nd, od, n[1], n[2]))
        lat += spacing / 60.0
    return {"name": name, "sizes": sizes, "signed": signed, "area": area, "worst": worst}


def spread(
    found: list[tuple[float, float, float, float, float, float, float]], apart_nm: float, most: int,
) -> list[tuple[float, float, float, float, float, float, float]]:
    """The largest differences, no two from the same neighbourhood."""
    out: list[tuple[float, float, float, float, float, float, float]] = []
    for row in sorted(found, reverse=True):
        if all(great_circle_nm(row[1], row[2], k[1], k[2]) > apart_nm for k in out):
            out.append(row)
        if len(out) == most:
            break
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description="Natural Earth vs OSM coastline distance")
    ap.add_argument("--charts", type=Path, default=Path("charts/osm_water"))
    ap.add_argument("--route", type=Path, action="append", default=[])
    ap.add_argument("--spacing", type=float, default=2.0, help="regional grid spacing, NM")
    ap.add_argument("--no-regions", action="store_true")
    args = ap.parse_args()

    ne = natural_earth()
    digest = hashlib.sha256(NE_FILE.read_bytes()).hexdigest()
    print("## Natural Earth 1:10m against OpenStreetMap\n")
    print(f"- Natural Earth file sha256 `{digest[:16]}...`, {ne.count} segments.")
    print(f"- OSM data: `{args.charts}`.")

    for path in args.route:
        route_report(path, args.charts, ne)
    if args.no_regions:
        return

    results = []
    for name, *box in REGIONS:
        t = time.time()
        results.append(region_report(name, tuple(box), args.charts, ne, args.spacing))
        print(f"{name}: {time.time() - t:.0f} s", file=sys.stderr, flush=True)

    print(f"\n### Regions: sea within {NEAR_NM:.0f} NM of land, grid {args.spacing:g} NM\n")
    print("Distance difference (Natural Earth minus OSM), NM:\n")
    print("| Region | Points | Median | Median size | 95th size | 99th size | Least | Most |")
    print("|---|--:|--:|--:|--:|--:|--:|--:|")
    for r in results:
        s, sg = r["sizes"], r["signed"]
        assert isinstance(s, list) and isinstance(sg, list)
        print(
            f"| {r['name']} | {len(s)} | {pct(sg, 50):+.2f} | {pct(s, 50):.2f} "
            f"| {pct(s, 95):.2f} | {pct(s, 99):.2f} | {min(sg, default=0):+.1f} "
            f"| {max(sg, default=0):+.1f} |"
        )

    print(f"\nThe {LIMIT_NM:.0f} NM decision, sea area in square NM "
          f"(grid points x {args.spacing:g}^2):\n")
    print("| Region | Area within 25 NM | NE far, OSM near | of which OSM < 10 | of which NE lacks "
          "the land | OSM far, NE near | of which NE < 10 | of which OSM lacks NE's coast |")
    print("|---|--:|--:|--:|--:|--:|--:|--:|")
    totals = dict.fromkeys(
        ("near", "ne_far", "ne_far_back", "ne_far_missing", "osm_far", "osm_far_back",
         "osm_far_missing"), 0.0)
    for r in results:
        a = r["area"]
        assert isinstance(a, dict)
        for k in totals:
            totals[k] += a[k]
        print(f"| {r['name']} | {a['near']:.0f} | {a['ne_far']:.0f} "
              f"({100 * a['ne_far'] / max(a['near'], 1):.1f}%) | {a['ne_far_back']:.0f} "
              f"| {a['ne_far_missing']:.0f} | {a['osm_far']:.0f} "
              f"({100 * a['osm_far'] / max(a['near'], 1):.1f}%) | {a['osm_far_back']:.0f} "
              f"| {a['osm_far_missing']:.0f} |")
    t_ = totals
    print(f"| **All** | {t_['near']:.0f} | {t_['ne_far']:.0f} "
          f"({100 * t_['ne_far'] / max(t_['near'], 1):.1f}%) | {t_['ne_far_back']:.0f} "
          f"| {t_['ne_far_missing']:.0f} | {t_['osm_far']:.0f} "
          f"({100 * t_['osm_far'] / max(t_['near'], 1):.1f}%) | {t_['osm_far_back']:.0f} "
          f"| {t_['osm_far_missing']:.0f} |")

    for key, title, side in (
        ("ne_far", "Natural Earth says more than 12 NM, OSM says nearer", "OSM land"),
        ("osm_far", "Natural Earth says within 12 NM, OSM says farther", "NE coast"),
    ):
        print(f"\n### Largest cases: {title}\n")
        print(f"| Region | At | NE distance | OSM distance | {side} nearest at |")
        print("|---|---|--:|--:|---|")
        for r in results:
            w = r["worst"]
            assert isinstance(w, dict)
            for row in spread(w[key], 40.0, 3):
                _, plat, plon, nd, od, clat, clon = row
                print(f"| {r['name']} | {plat:.3f}, {plon:.3f} | {nd:.1f} | {od:.1f} "
                      f"| {clat:.3f}, {clon:.3f} |")


if __name__ == "__main__":
    main()
