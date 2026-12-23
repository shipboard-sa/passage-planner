<!--
Purpose: How passage-planner downloads and queries local chart data (NOAA ENC, GEBCO bathymetry, OSM
    coastline) for offline obstacle and depth assessment — the data sources, download pipeline,
    local query modules, area-based obstacle rules, and integration with assess.py.
Version: v6 (2026-12-04) - v6: the engine rule live.
    v5 (2026-12-04) - v5: TODO-038 phases 3-5 live.
    v4 (2026-12-03) - v4: restricted areas: anchor-zone file, cockpit view, per-release audit (TODO-038 phases 3-5).
    v3 (2026-12-02) - v3: landdist.py, the split-tile seams and distance from land.
    v2 (2026-11-19) - v2: restricted-area layer (ProtectedSeas Navigator) added; v1 (2026-11-11) initial build.
Scope: PRODUCTION - engineering wiki for passage-planner (D:/boat/routing/).
Architecture: passage-planner documentation. Linked from Home.md.
Invocation: n/a (reference doc)
-->

# Chart Data Pipeline

The chart data pipeline gives the passage planner offline access to nautical chart data —
depth soundings, obstructions, bathymetry, and coastline — so `assess.py` can answer "is this
waypoint safe to transit?" without hitting remote APIs at briefing time. The pipeline has two
halves: a **download side** that syncs datasets from public sources into a local chart store, and
a **query side** that reads the store for per-waypoint obstacle checks.

## Why local

The remote depth sources (NOAA ArcGIS, opentopodata.org GEBCO) have rate limits and add latency.
A corridor sweep of 42 solves with hundreds of waypoints each would hammer the APIs. With a local
chart store, the obstacle check is a disk read — fast, offline-capable, and unlimited. The remote
sources remain as fallback when the local store is not installed.

## Data sources

| Dataset | Source | Format | Coverage | Size on disk | Licence |
|---|---|---|---|---|---|
| **NOAA ENC** | [NOAA](https://charts.noaa.gov/ENCs/ENCs.shtml) | S-57 (.000 cells) | US waters, PR, USVI | ~120 MB (1,173 cells) | Public domain |
| **GEBCO 2024** | [GEBCO](https://www.gebco.net/) | netCDF grid | Global, ~450 m resolution | ~4 GB | Public, attribution |
| **OSM water polygons** | [osmdata.openstreetmap.de](https://osmdata.openstreetmap.de/) | Shapefile (WGS84 split) | Global coastline | ~870 MB | ODbL |
| **UNEP-WCMC reef** | UNEP-WCMC/WorldFish/WRI/TNC | GeoPackage (clipped) | Caribbean cruising box | ~1-5 MB | UNEP-WCMC General Data License (non-commercial, attribution, no redistribution; verified 2026-12-23 at unep-wcmc.org/en/general-data-license) |

GEBCO is not yet wired (TODO-026). Reef data requires manual download (TODO-027 done). The chart store currently holds NOAA
ENC and OSM water polygons.

## Chart store layout

The chart store lives outside the repo at `charts/` (configured in `vessel.toml`
`[infra.charts].charts_root`). Structure:

```
charts/
  noaa_enc/
    ENC_ROOT/           ← standard NOAA layout
      US5FL12M/
        US5FL12M.000    ← S-57 cell
      US4PR01M/
        ...
    manifest.json       ← cell name → issue_date, downloaded timestamp
    sync_status.json    ← last sync result
  osm_water/
    water-polygons-split-4326/
      water_polygons.shp   (+ .shx, .dbf, .prj, .cpg)
    manifest.json
  gebco/                ← empty until GEBCO is enabled
  protectedseas/        ← restricted-area store (see "Restricted areas" below)
    current.json        ← pointer to the live version
    versions/<tag>/     ← raw regional .fgb + manifest.json + restricted.gpkg + derive_report.json
```

## Download modules

### `data_sync.py` — bulk dataset fetcher

General-purpose downloader for large datasets (OSM water, GEBCO, NCDS). Configured by
`config/chart_data.toml`, which lists sources with URL, expected content type, and install
instructions (unzip, rename, etc.).

- **Conditional GET**: uses `ETag` and `Last-Modified` headers to skip unchanged downloads.
- **Resume**: uses `Range` header if the server supports it.
- **Atomic install**: downloads to a temp file, then moves into place.
- **Budget**: optional `--max-mb` limit to avoid downloading everything at once.
- **Manifest**: records what was fetched and when, for change detection on the next sync.

CLI: `python -m passage_planner.hydro.data_sync [--config config/chart_data.toml] [--root charts]`

### `enc_sync.py` — NOAA ENC catalogue syncer

Downloads the NOAA S-57 ENC Product Catalogue (`ENCProdCat_19115.xml`, ~52 MB), parses it, and
syncs individual cell zip files into the chart store.

- **Catalogue format**: ISO 19115 XML with a default namespace `http://www.isotc211.org/2005/gmd`
  (elements have NO `gmd:` prefix — RT-F-1). Cell names are in
  `identificationInfo/citation/CI_Citation/title/gco:CharacterString`. Download URLs are in
  `distributionInfo/.../linkage/URL`. URLs use `www.charts.noaa.gov`.
- **Selective sync**: `--catalog FL,PR` downloads only cells matching those substrings.
- **Change detection**: compares issue dates against the manifest; skips unchanged cells.
- **Withdrawn cells**: cells present locally but absent from the catalogue are moved to
  `withdrawn/<cell>/` (never deleted).
- **Budget / dry-run**: `--max-mb` and `--dry-run` flags.

CLI: `python -m passage_planner.hydro.enc_sync [--root charts/noaa_enc] [--catalog FL,PR,VI]`

Exit codes: 0 = ok, 1 = partial/budget, 2 = catalogue unreachable, 3 = bad args.

### `config/chart_data.toml` — source list

Each `[[sources]]` entry defines a dataset with `name`, `url`, `content_type`, and install
instructions. Only `osm_water` is enabled; `gebco` and the NCDS current sources are disabled
pending URL verification (TODO-026).

## Query modules

All readers follow the same pattern: try to import the optional dependency, set a `_HAS_*` flag,
and degrade gracefully (return `None` or `[]`) if the library or data is missing.

### `enc_local.py` — S-57 ENC reader

Reads `.000` cells using pyogrio (GDAL). Queries three S-57 layers:

| Layer | What it returns |
|---|---|
| `SOUNDG` | Individual depth soundings (metres at chart datum MLLW) → `ChartedDepth` |
| `OBSTRN` | Obstructions (wrecks, rocks, pilings — `VALSOU` depth if known) → `Obstruction` |
| `DEPARE` | Depth area polygons (`DRVAL1`/`DRVAL2` min/max depth) → `DepthArea` |

Methods on `EncLocalReader`:
- `sounding_near(lat, lon, radius_nm=0.3)` → shallowest `ChartedDepth` or `None`
- `obstructions_near(lat, lon, radius_nm=0.5)` → `list[Obstruction]`
- `depth_areas_at(lat, lon)` → `list[DepthArea]`

Searches all cells in `ENC_ROOT/` via bbox filter — pyogrio reads only matching features.

### `bathy_local.py` — GEBCO netCDF reader

Reads the GEBCO 2024 global grid with netCDF4. Returns depth in positive feet (GEBCO uses
negative-for-ocean convention; this module negates).

- `depth_ft(lat, lon)` → bilinear-interpolated depth or `None`
- `depths_ft(points)` → batch query

Not yet wired — the GEBCO file has not been downloaded (TODO-026).

### `coast.py` — OSM water polygon classifier

Reads the OSM `water-polygons-split-4326` shapefile with pyogrio + shapely. A point inside a
water polygon is water; outside is land.

- `is_water(lat, lon)` → `bool | None`
- `is_land(lat, lon)` → `bool | None`

Loads only the bounding-box slice for each query, so memory stays bounded.

### `landdist.py` — distance from land

`LandIndex.load(<charts_root>/osm_water, points)` reads the sea polygons around a route, drops
the tile cut lines and keeps the rest as coastline (blocks of segments searched with numpy, no
extra build step and no new file in the chart store).

- `fix(lat, lon)` → distance to the nearest coast (0 off the sea polygons, "at least" past the
  data read), `None` outside it
- `off_sea_parts(lat1, lon1, lat2, lon2)` → the exact parts of a straight track not in sea water
- `route_land_report(index, plan, leg_speeds)` → what briefing section 5g prints
  ([Logic Flows 5b](Logic-Flows.md))

How far this coastline differs from Natural Earth: [Coastline Comparison](Coastline-Comparison.md).

ODbL: the OSM data stays in the chart store. Nothing derived from it is bundled in this repo, the
engine or the public repos; a briefing that prints distances carries the OpenStreetMap credit.

## Area-based obstacle rules (`obstacles.py`)

The obstacle checker classifies each waypoint into one of four areas and applies area-appropriate
rules. This is the design recorded as RT-D-5.

### Area classification

| Area | Bounds | Rule set |
|---|---|---|
| **US** (PR/USVI) | lat 17.5–18.6, lon -67.5– -65.0 | NOAA ENC + draft + UKC |
| **BAHAMAS_TC** | lat 20.0–27.5, lon -80.0– -72.0 | GEBCO floor + reef caution |
| **ANTILLES** | lat 10.0–20.0, lon -65.0– -59.0 | GEBCO floor |
| **US** (CONUS) | lat 24.0–49.0, lon -125.0– -66.0 | NOAA ENC + draft + UKC |
| **OFFSHORE** | everywhere else | GEBCO + OSM only |

**Order matters** (RT-F-2): PR/USVI and Bahamas/T&C are checked before CONUS because their
latitude ranges overlap. Nassau at lat 25 falls in both Bahamas (20–27.5) and CONUS (24–49);
without the specific ordering, Bahamas waters are misclassified as US and get the wrong rules.

### GEBCO floor thresholds

For areas without NOAA ENC coverage, the obstacle checker uses GEBCO depth as a go/no-go signal.
If the GEBCO depth is below the area's floor threshold and no chart data is available, the
waypoint is flagged unsafe.

| Area | Floor | Rationale |
|---|---|---|
| BAHAMAS_TC | 33 ft (~10 m) | Shallow banks, coral heads |
| ANTILLES | 49 ft (~15 m) | Reef margins |
| OFFSHORE | 66 ft (~20 m) | Default open-water floor |

### `ObstacleQuery` class

Single entry point for `assess.py`. Lazy-initialises the ENC, GEBCO, and coast readers from the
chart store root. Warns once per missing dataset (not once per query).

`check(lat, lon, draft_ft, ukc_ft=2.0)` returns an `ObstacleReport`:

| Field | Type | Meaning |
|---|---|---|
| `area` | `Area` | Classified area |
| `is_land` | `bool \| None` | OSM coastline check |
| `charted_depth` | `ChartedDepth \| None` | Shallowest ENC sounding nearby (US waters) |
| `gebco_depth_ft` | `float \| None` | GEBCO grid depth |
| `obstructions` | `list[Obstruction]` | Nearby ENC obstructions (US waters) |
| `reef_warning` | `bool` | Shallow Bahamas water — check for reef/coral |
| `safe` | `bool` | Combined go/no-go |
| `notes` | `str` | Human-readable explanation of findings |

## Integration with `assess.py`

`assess_route()` accepts an optional `obstacle_query: ObstacleQuery` parameter. When provided,
each waypoint in the loop gets an obstacle check after the existing `_charted_for()` call:

- If the obstacle query returns a `charted_depth` and the existing remote lookup returned `None`,
  the local depth supplements it.
- Obstacle notes are logged at `DEBUG` level.
- Any exception from the obstacle check is caught and logged at `WARNING` — the briefing
  continues without local chart data rather than crashing.

This means the local chart store is purely additive: it improves depth coverage when present but
the briefing works exactly as before without it.

## Configuration

In `vessel.toml`:

```toml
[infra.charts]
charts_root = "E:\\charts"
enc_subdir = "noaa_enc"
chart_data_config = "config/chart_data.toml"
restricted_subdir = "protectedseas"                              # optional, this is the default
restricted_overrides = "config/restricted_overrides.toml"        # optional, this is the default
enabled = true
```

Parsed into `ChartsConfig` (frozen dataclass in `config.py`). Properties:
- `.root` → `Path(charts_root)`
- `.enc_root` → `root / enc_subdir / "ENC_ROOT"`
- `.restricted_root` → `root / restricted_subdir` (ProtectedSeas store)

The `[infra.charts]` section is optional — if absent, `InfraConfig.charts` is `None` and
no local chart queries are attempted.

## Restricted areas (ProtectedSeas Navigator) — Phase 1 data layer

A **separate layer, not an obstacle rule**: a depth obstacle is a physical go/no-go; a restricted
zone is a legal/advisory flag with levels, authority and text. It never changes
`ObstacleReport.safe`. Design, data assessment and phases: `session-notes/protectedseas-feasibility.md`
(ships-pc repo). **Advisory only: no zone found means "no KNOWN restriction", never "legal to anchor"**
(anchoring is `unknown` for 74 % of sites; no USCG anchorage grounds; Bahamas/ABC blank; MS/AL empty).

| Module | Role |
|---|---|
| `hydro/restricted_sync.py` | Fetch latest `dirkwa/restricted-areas-data` release; select the FULL `caribbean.fgb` + `nw-atlantic.fgb` (everything north of 30 N is in `nw-atlantic`); stream-download, check size + sha256 against the manifest BEFORE install; copy an unchanged asset instead of re-downloading; derive in staging; flip `current.json` only on success; keep the previous version for rollback; lock file. |
| `hydro/restricted_derive.py` | Validate/repair geometry once (`make_valid`, `buffer(0)` fallback), flatten the upstream levels (consumed as published strings, never re-decoded), apply `config/restricted_overrides.toml`, derive a `confidence` tag, write `restricted.gpkg` (layer `zones`, R-tree). Refuses an empty result. |
| `hydro/restricted.py` | Read-only `RestrictedAreaReader`: `zones_at(lat, lon, radius_nm=)`, `zones_in_bbox`, `info` (version/dates/citations), `attribution_short/full` (from the stored manifest), `window_active` (recurring MM-DD windows, may wrap the year). Missing data/libs or a corrupt store degrade to empty, never raise. |
| `config/restricted_overrides.toml` | OUR corrections, each with evidence: drop the misplaced Terra Ceia component (RO-001), Bonaire + Klein Bonaire anchoring prohibited per their own text (RO-002/003), suppress shellfish water-quality areas for anchoring (RO-004). Upstream level is kept beside the effective one (`anchoring` vs `anchoring_eff`). |

**Derived columns:** `anchoring_eff` (`suppressed` = not an anchoring restriction) and `confidence`
= `text_confirmed` (summary text states the ban) / `code_only` (code only - show the text, tier 2) /
`override` (our correction) / `none`. **Every displayed alert must carry the summary text and source
URL** (code and text disagree in both directions).

**Operate:**
```
python -m passage_planner.hydro.restricted_sync --root charts/protectedseas            # sync (offline-safe)
python -m passage_planner.hydro.restricted_sync --root charts/protectedseas --status    # what is installed, age
python -m passage_planner.hydro.restricted_sync --root charts/protectedseas --verify    # re-hash raw files
python -m passage_planner.hydro.restricted_sync --root charts/protectedseas --rederive  # after editing overrides
python -m passage_planner.hydro.restricted_sync --root charts/protectedseas --at 27.58 -82.62 --radius 0.5
```
Cadence: monthly or before a major leg (our two regions changed once in four weekly releases).
Staleness: `DatasetInfo.is_stale()` after 60 days. Exit codes: 0 ok, 1 verify problems, 2 network (old
data left in place), 3 bad arguments / lock / derive failure. Measured on the 2026-11-16 release:
244 MB download, 26,805 components in / 26,804 out, 52 repaired (matches the 52 invalid found in
Phase 0), about 9 ms per point query.

### Anchor-zone file, cockpit view, audit (phases 3-5, 2026-12-02)

| Module | Role |
|---|---|
| `hydro/restricted_zones.py` | **The tier rules, in one place.** Counts a component when effective anchoring is `prohibited` / `restricted` or entry is `prohibited`. Tier 1 "banned" = anchoring prohibited AND (text confirms it, or our override set it, or the designation is a hard class: security / danger zone, restricted or closed area, no-boat / exclusion / no-access). Tier 2 "check" = all other counted components. `build_anchor_zones()` writes `anchor_zones.json` (the Ship's Automation engine's input, [Data Model](Data-Model.md#anchor-zone-file-anchor_zonesjson-schema-1)); `zones_near()` serves the cockpit map. |
| `GET /api/restricted/near?lat=&lon=&radius_m=&view_m=` (`backend/main.py`) | Zones around a position with tier, relation (inside / overlaps / near / view), summary, sources, attribution, and ring geometry in metres east / north of the position. Offline; `available: false` without a store. Called by mx-inv `GET /api/cockpit/anchor-zones`. |
| `hydro/restricted_audit.py` | Read-only report to run after every refresh: anchoring coverage by area, texts that ban anchoring where the code does not (candidates for overrides - read first), stray polygons, override hits, changes since the previous version, listed arrival places in flagged zones. Last report: [Restricted-Areas-Audit](Restricted-Areas-Audit.md). |

```
python -m passage_planner.hydro.restricted_sync  --root charts/protectedseas --anchor-zones OUT.json  # export; store untouched
python -m passage_planner.hydro.restricted_audit --root charts/protectedseas --out var\restricted-audit.md
```

**Refresh procedure (monthly, or before a major leg):**
1. `restricted_sync --root charts/protectedseas` (derives `restricted.gpkg` and `anchor_zones.json`).
2. `restricted_audit` - read the changes, the text-ban candidates and any override that matched 0.
3. Edit `config/restricted_overrides.toml` if needed (evidence mandatory), `--rederive`.
4. Copy the new `anchor_zones.json` to Ship's Automation `stacks/rules-engine/data/`, run its
   `tests/test_anchor_zone.py`, commit; it reaches the Pi with the next engine deploy.

## Optional Python dependencies

The chart query modules require libraries not in the base install:

```
pip install "passage-planner[charts]"
```

Which installs: `pyogrio>=0.10` (bundles GDAL), `netCDF4>=1.7`, `rtree>=1.3`.

Without these, the modules detect the missing imports at load time and degrade to returning
`None` / empty lists. No crash, no import error.

## Still open

- **TODO-026**: verify GEBCO and NCDS download URLs, run first GEBCO sync (~4 GB).
- ~~**TODO-027**~~: done 2026-11-23. UNEP-WCMC reef polygons wired into BAHAMAS_TC + ANTILLES area
  rules (`reef.py`, `reef_prepare.py`, commit `a6f9cc0`). Manual download from
  https://data.unep-wcmc.org/datasets/1.
- **TODO-028**: corridor solver integration — `corridor_check()` uses obstacle classification
  output for per-leg go/no-go.
- **TODO-038**: restricted-area phases 2-5 are live (3-5 since 2026-12-04; engine rule the engine rule live,
  the engine rule still `dry_run`) - open items in `../CHECKPOINT.md`.
- **TODO-029**: chart display tiles (Phase 4) — render chart data as viewable map tiles in the
  briefing and cockpit display.
