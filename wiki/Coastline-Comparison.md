<!--
Purpose: Measured difference between the Natural Earth 1:10m coastline (Ship's Automation's offshore
    watch, coastal.py) and the OpenStreetMap coastline, and what it means for a 12 NM decision.
Version: v1 (2026-12-02) - TODO-046c.
Scope: PRODUCTION - engineering wiki for passage-planner. Report only: no engine or data change.
Architecture: passage-planner documentation. Linked from Home.md and Chart-Data-Pipeline.md.
    Numbers come from tools/coast_compare.py.
Invocation: n/a (reference doc)
-->

# Coastline comparison: Natural Earth 1:10m against OpenStreetMap

Measured 2026-12-02 (TODO-046c). Register row: RT-F-26.

## Summary

- **On the Gulf shakedown tracks the two agree closely.** The 12 NM switch points are within 2.0 NM
  of each other (NOLA to Port B) and 3.25 NM (NOLA to Port B).
- **Among islands they do not.** Natural Earth often has no coast where OSM shows a cay or bank, so
  it reports the boat farther out than it is: up to 48 NM in the Florida region box, 31 NM in the
  Bahamas, 140 NM in the western Caribbean.
- **The error is mostly one way.** Of the sea within 25 NM of land, 8.4 % is "more than 12 NM" on
  Natural Earth but within 12 NM on OSM. The reverse is 0.3 %.
- **For the engine's offshore watch** that means it mostly errs toward throttling when it need not.
  Staying unthrottled while OSM says more than 12 NM out is rare, and nearly all of it is inside the
  engine's 10-12 NM hysteresis band.

## Method

- Both coastlines go through the same nearest-segment code and projection
  (`hydro/landdist.CoastSegments`), so a difference is a difference of data.
- Natural Earth: `data/coastline_caribbean.geojson`, sha256 `bafa09c65a7e5f46...`. The engine's copy
  in the SwallowAutomation repo has the same hash (the copy deployed on the Pi was not read). The
  tool's distance equals the engine's own `coast_distance_nm` on 400 random points (largest
  difference 0.0 NM).
- OSM: `charts/osm_water` (water polygons, installed 2026-11-11), coastline taken as in
  [Logic Flows 5b](Logic-Flows.md). That extraction matches a brute-force union of the tiles on 300
  points (largest difference under 0.00001 NM); on 4,500 further points no nearest "coast" was a tile
  seam and no land was found closer than the answer.
- Both distances are to the nearest coastline. Statistics use sea points (inside an OSM sea polygon).
- Distance projection against great circle: median error under 0.1 %, largest 0.6 %.

Re-run: `python tools/coast_compare.py --route "NOLA to Port B.gpx" > report.md`.

## Along routes

A fix every 0.25 NM. "Switch" applies the engine's rule (offshore above 12 NM, inshore again below
10 NM) to each coastline, at 6 kn.

| Route | NM | Median size of difference | 95th | Largest | Switch points differ by | Offshore on NE only | Offshore on OSM only |
|---|--:|--:|--:|--:|---|--:|--:|
| NOLA to Port B | 513 | 0.32 NM | 1.56 | +3.3 | 0.25 - 2.0 NM | 0.38 h | 0.38 h |
| NOLA to Port B | 444 | 0.31 NM | 3.27 | +3.5 | 0.25 - 3.25 NM | 1.12 h | 0.04 h |
| Fort Lauderdale to West End | 70 | 0.20 NM | 0.39 | +0.7 | 0 - 0.5 NM | 0.08 h | 0.00 h |
| Fort Lauderdale to Turks and Caicos | 583 | 0.38 NM | 3.82 | +16.4 | 0.25 - 3.75 NM, plus two inshore periods only OSM has | 6.50 h | 0.00 h |

(Differences are over sea fixes within 25 NM of land; + means Natural Earth reads farther.)

On the Turks and Caicos route OSM goes back inshore at NM 58-70 and NM 173-186 and Natural Earth
never does. In the first, the nearest OSM land (26.03 N, 79.09 W) has no Natural Earth coast within
17 NM.

## By region

Grid of sea points 2 NM apart, keeping those within 25 NM of land on either coastline. Difference is
Natural Earth minus OSM, NM.

| Region | Points | Median | Median size | 95th size | 99th size | Least | Most |
|---|--:|--:|--:|--:|--:|--:|--:|
| US Gulf coast | 7135 | +0.12 | 0.31 | 1.98 | 4.14 | -2.3 | +12.8 |
| Florida peninsula and Keys | 7224 | +0.35 | 0.42 | 33.11 | 42.11 | -1.0 | +47.8 |
| Georgia / South Carolina (to 32.3 N) | 710 | +0.04 | 0.27 | 0.91 | 1.47 | -0.5 | +1.8 |
| Bahamas | 16944 | +1.28 | 1.28 | 15.78 | 23.37 | -1.3 | +31.2 |
| Turks and Caicos | 1695 | +1.53 | 1.53 | 8.60 | 13.56 | -0.9 | +15.3 |
| Hispaniola north, Puerto Rico, Virgins | 8344 | +0.20 | 0.29 | 3.88 | 8.37 | -1.0 | +12.6 |
| Leeward and Windward Islands | 9328 | +0.23 | 0.37 | 2.05 | 4.61 | -2.2 | +40.8 |
| ABC islands and Venezuela coast | 4571 | +0.13 | 0.32 | 6.79 | 12.04 | -1.0 | +15.8 |
| Belize to Panama (Caribbean side) | 23284 | +0.36 | 0.56 | 49.54 | 126.29 | -6.1 | +140.1 |

The region boxes are rectangles (`REGIONS` in the tool), so a box holds neighbors' waters too: the
Florida box reaches the cays near 24.0 N, 80.4 W, south of the Keys.

## The 12 NM decision

Sea area in square NM where the two coastlines put the point on different sides of 12 NM.

| Region | Area within 25 NM | NE says farther than 12, OSM nearer | of which OSM under 10 | of which no NE coast within 2 NM of that OSM land | OSM says farther than 12, NE nearer | of which NE under 10 |
|---|--:|--:|--:|--:|--:|--:|
| US Gulf coast | 28540 | 344 (1.2 %) | 56 | 160 | 128 (0.4 %) | 0 |
| Florida peninsula and Keys | 28896 | 2160 (7.5 %) | 1348 | 2000 | 52 (0.2 %) | 0 |
| Georgia / South Carolina | 2840 | 24 (0.8 %) | 0 | 0 | 4 (0.1 %) | 0 |
| Bahamas | 67776 | 10060 (14.8 %) | 6900 | 9556 | 132 (0.2 %) | 0 |
| Turks and Caicos | 6780 | 952 (14.0 %) | 588 | 916 | 8 (0.1 %) | 0 |
| Hispaniola north, Puerto Rico, Virgins | 33376 | 1108 (3.3 %) | 420 | 828 | 60 (0.2 %) | 0 |
| Leeward and Windward Islands | 37312 | 748 (2.0 %) | 80 | 268 | 180 (0.5 %) | 0 |
| ABC islands and Venezuela coast | 18284 | 868 (4.7 %) | 476 | 748 | 88 (0.5 %) | 0 |
| Belize to Panama (Caribbean side) | 93136 | 10340 (11.1 %) | 7300 | 9716 | 440 (0.5 %) | 84 |
| **All** | 316940 | 26604 (8.4 %) | 17168 | 24192 | 1092 (0.3 %) | 84 |

Examples, Natural Earth distance against OSM: 22.93 N 75.84 W (Bahamas) 31.6 against 0.4 NM;
24.00 N 80.36 W 48.6 against 0.8; 15.90 N 79.72 W (western Caribbean) 140.9 against 0.8. In each,
OSM land is within a mile and Natural Earth has no coast anywhere near.

## What it means for the engine's 12 NM offshore watch

The engine (`builtins/offshore_watch.py`, `engine.yml offshore_watch`) was read, not changed.

1. **Where islands are missing from Natural Earth, the watch calls the boat offshore** and applies the
   offshore throttle although OSM shows land within 12 NM: 91 % of that disagreement area has no
   Natural Earth coast within 2 NM of the OSM land. That blocks updates and streaming when the data
   may well be unmetered. It does not run up metered data.
2. **The costly direction is small.** "Inshore on the engine, more than 12 NM on OSM" is 0.3 % of the
   area; only 84 NM² of it is also under 10 NM on Natural Earth, all in the western Caribbean box
   (one case: 9.8 against 13.6 NM at 18.67 N, 87.08 W). The rest lies in the 10-12 NM band, where the
   engine's state depends on which way the boat is going. The single widest case there is 11.7
   against 17.8 NM at 14.17 N, 82.75 W.
3. **Neither coastline is Starlink's rule.** `coastal.py` records that Starlink's real boundary is a
   hexagon grid of about 15-mile cells (that file's statement, not re-checked here). Whether a small
   uninhabited cay counts as land for billing is not known. A finer coastline is not automatically a
   better predictor of the bill.
4. **No land test.** The distance is to the coastline, from either side. A position far inland of the
   Natural Earth line reads as offshore: a marsh channel at 29.40 N, 90.84 W reads 13.1 NM (OSM: sea
   water 0.3 NM from land). At the Pontchartrain departure the route stays 0.1 - 4.2 NM from the line.
5. **Outside the data box** (lon -99..-55, lat 4..33) the engine counts the boat as offshore (code:
   `coast_distance_nm` returns None). That includes the US east coast north of 33 N. How much the
   clipped line overstates distance just south of 33 N was not measured.

Conclusion for TODO-046: leave the engine's coastline as it is. The gap matters among islands
(Bahamas onward), not on the Gulf coast. OSM data is ODbL and stays out of the engine and the public
repos. Whether Natural Earth's other public-domain layers (small islands, reefs) would close most of
the gap was not checked.

*Coastline © OpenStreetMap contributors (ODbL). Natural Earth is public domain.*
