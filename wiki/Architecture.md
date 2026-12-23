<!--
Purpose: How passage-planner is put together - processes, hosts, module map, how the CLI and the web
    app share one pipeline, frontend structure, deployment topology.
Version: v10 (2026-12-23) - v10: departure_trade.py, /api/departure-trade, DepartureTrade.tsx (RT-D-25..28).
    v9 (2026-12-03) - v9: merged: restricted_zones.py, restricted_audit.py, GET /api/restricted/near (TODO-038).
    v8 (2026-12-02) - hydro/landdist.py (distance from land) and tools/coast_compare.py.
    v7 (2026-12-02) - weather dashboard: wx_refresh.py, once per 4 h (RT-D-17).
    v6 (2026-12-02) - route.py: passage legs and stops.
    v5 (2026-11-19) - wx-dashboard (wx_dashboard.py, GET /api/wx-dashboard, WeatherDashboard.tsx,
    multi-page Vite build, tools/parker_fetch.py; landed 2026-11-12) and the ProtectedSeas restricted-area
    data layer (hydro/restricted*.py, config/restricted_overrides.toml; Phase 1, 2026-11-19) added to the
    module map, backend and frontend sections. Verified against the source on 2026-11-19.
    v4 (2026-11-12) - weather/fronts.py added, synoptic.py updated for frontal boundaries
    (WindSloth 06 Part B). v3 (2026-11-11) - synoptic.py added to module map (WindSloth 06 Part A:
    synoptic chart rendering). v2 (2026-10-07) - rebuild-from-spec pass: module map completed (isochrone, sweep,
    chris_parker, boat_lookup, weather/field, research_jobs), backend routes moved to the endpoint
    table in Data-Flows-and-Interfaces.md, frontend panels completed, deployment topology updated
    (laptop is the interim host, Ship's PC at repair, Docker image built but not deployed), CI noted.
    v1 (2026-09-17..21, no header).
Scope: PRODUCTION - engineering wiki for passage-planner (D:/boat/routing/).
Architecture: passage-planner documentation. Linked from Home.md.
Invocation: n/a (reference doc)
-->

# Architecture

## Process layout

One Python package (`passage_planner`, `src/`) that runs three ways: a CLI, a FastAPI backend
importing it in-process, and (through the backend) a React frontend. No message queue, no worker
process, no database server. The web backend is a thin form-to-pipeline wrapper plus a few small
form screens that edit config files.

```
  terminal ---> cli.py (argparse)  passage-planner brief | solve | sweep | export-polar | papers | ...
                     |
                     |  same Namespace shape
                     v
  browser ---> mx-inv :8000 /routing/** --reverse proxy--> backend/main.py (FastAPI, uvicorn,
                                                          127.0.0.1:8100, --reload)
                     |                                     |  serves frontend/dist (Vite build)
                     |  in-process import (no HTTP hop)    |
                     v                                     v
              service.run_brief()   <-- the ONE briefing pipeline both callers use
                     |
   config -> route -> passage -> polar -> analysis.refine() -> optional sections (compare, tropical,
   hydro, notices, advisories, papers, maintenance, comms, Parker) -> briefing -> export -> float plan
```

Ways to run the web form ([Operations](Operations.md) has the commands):

- **Production**: mx-inv's `run-live.bat` builds this project's `frontend/`, starts
  `backend/main.py` on `127.0.0.1:8100` in a separate minimized window with `--reload` (watching
  `backend/` and `src/`), then starts mx-inv on `0.0.0.0:8000` with `MXINV_ROUTING_URL` set so mx-inv
  mounts its `/routing/{path}` proxy. Users open `http://<host>:8000/routing`.
- **Dev**: `uvicorn backend.main:app --reload --port 8100` plus `npm run dev` in `frontend/` (Vite,
  port 5174, proxies `/api` to 8100 or to `VITE_API_TARGET`).
- **Container (built, not deployed)**: `Dockerfile` builds `frontend/dist` with Node 24, then runs
  `uvicorn backend.main:app --host 0.0.0.0 --port 8100 --proxy-headers` on python:3.13-slim-bookworm;
  `config/` and `var/` are bind-mounted, never baked in; healthcheck `GET /api/health`. Written to
  mx-inv's Docker deployment spec v5 (2026-09-24). CI builds it and starts it as UID 2300; nothing is
  pushed to a registry.

Because the production build is served under `/routing/`, `vite.config.ts` sets `base: '/routing/'`
for `build` only (dev stays `/`), and `App.tsx` builds API URLs from `import.meta.env.BASE_URL`
(`API_BASE`), never a hardcoded `/api/...`. A standalone build opened at `:8100/` therefore does not
resolve its assets; use the dev server for standalone work.

## `src/passage_planner/` module map

| Module | Role |
|---|---|
| `config.py` | TOML loader (`vessel.toml`) -> frozen dataclasses; secrets read from env by name; `PASSAGE_INFLUX_URL` override. Pure apart from reading the files. (`sources.toml` retired 2026-11-06.) |
| `errors.py` | One root `RoutingError`; per-subsystem branches (`ConfigError` incl. `MissingSecretError`, `RouteError`, `PolarError`, `InfluxError`, `OpsPanelError`, `PapersError`, `HydroError`, `WeatherError`, `FloatPlanError`, `CommsError`, `NoticeError`, `CoastalError`, `ActiveCaptainError` incl. `ActiveCaptainFetchError` / `ActiveCaptainDataError`, research errors). |
| `geo.py` | Spherical geodesy: haversine, bearing, destination point, TWA, point-of-sail label, along-course current component. |
| `route.py` | GPX -> `Route` (rte-then-trk, namespace-agnostic); cuts it into passage legs at picked stops, turn-backs and short-leg runs (`plan_stops`). |
| `passage.py` | Route + departure + speed -> timed fixes (`PassagePlan.sample_fixes`). |
| `polar.py` | `.pol` read/write, bilinear interpolation, best VMG, `polar_from_grid` (sparse cells). |
| `analysis.py` | Per-leg sail/motor/motorsail decision, SOG with current, fuel, flags; `refine()` convergence loop; fleet checks. |
| `clock.py` | Position-local time labels via `timezonefinder` (lazy import). |
| `fleet.py` | `config/fleet.json` library, per-passage fleet choice -> `VesselConfig.buddy_boats`. |
| `boat_lookup.py` | Parses pasted MarineTraffic / ORC text into spec fields and a polar. |
| `weather/openmeteo.py` | Route-corridor forecast (forecast + marine APIs) at future fix times. `fetch_pressure_wind()`: forecast-API-only fetch for synoptic grids (no marine API — halves HTTP calls, RT-D-6). |
| `weather/compare.py` | GFS vs ECMWF divergence classification (`--compare`). |
| `weather/tropical.py` | NHC systems, dead-reckoned and screened against the corridor; outlook text. |
| `weather/field.py` | Corridor grid around the route, `Field.at(time, lat, lon)`, JSON cache under `var/cache/`. Also: `fetch_synoptic_grids()` — wide-area pressure/wind grids (±5° from route center, 1° step) for synoptic chart rendering, cached under `var/cache/synoptic_*.json`. Also: `fetch_dashboard_grids()` — fixed-box grids for the weather dashboard (0–55°N, 103–40°W, 2° step, 5 forecast days at 12:00; one `SynopticGrid` per day; each location asked for once over the whole span, paced to 400 locations a minute; no cache of its own; forecast API only). |
| `wx_refresh.py` | `DashboardRefresher`: at most one dashboard fetch per 4 h (RT-D-17), in a background thread; last good payload, attempt time and last error kept in `var/cache/wx_dashboard.json`; nothing older than 12 h is served. |
| `isochrone.py` | Corridor solver (per-leg DAG dynamic program over the grid), `to_gpx()`. EXPERIMENTAL. |
| `sweep.py` | Departure-window sweep using the fixed-route `analyze()`; Markdown table. v2 (12-23): rows add wave height/period and motoring hours; optional pacing, HTTP 429 backoff, progress and stop hooks. |
| `departure_trade.py` | Departure-trade page backend (RT-D-25..28): runs `sweep_departures` unchanged on the configured models, adds the Open-Meteo ensemble spread (ECMWF 51 + GFS 31 members, one `analyze()` per member per departure, payloads cached under `var/cache/ensemble/`), advisory notes, and `DepartureTradeJobs` (background thread, one job at a time, result saved to `var/departure_trade/`). Thresholds in `[departure_trade]` of `vessel.toml` (`config.DepartureTradeConfig`). |
| `chris_parker.py` | Parses a pasted MWXC email; peak-wind comparison (section 3d). |
| `weather/fronts.py` | WPC frontal boundary fetcher and parser: fetches JavaScript data files from NOAA's Weather Prediction Center National Forecast Chart (`wpc.ncep.noaa.gov/NationalForecastChart/mapdata/`), parses the array-push format into `FrontalBoundary`/`FrontalAnalysis` dataclasses. Cached under `var/cache/` with a 6-hour TTL. Coverage: ~20-58°N (Gulf of Mexico + western Atlantic; Caribbean south of ~20°N generally not covered). Graceful degradation: network/parse errors return empty results, never raise. |
| `synoptic.py` | Renders synoptic weather charts as inline SVG (no caller from the briefing since `0f6639a`, 2026-11-26: section 3e prints links): isobars (4 hPa contours via `contourpy`), wind barbs (standard met convention), H/L pressure centers, frontal boundaries (cold/warm/stationary/occluded/trough with standard met symbology), route track overlay, lat/lon grid. Pure renderer — takes a `SynopticGrid` + `Route` + optional `FrontalAnalysis`, returns SVG strings; no I/O. |
| `wx_dashboard.py` | Data provider for the interactive 5-day weather dashboard (2026-11-12). Pure functions over `SynopticGrid` / `FrontalAnalysis`, no I/O except `parker_data()`: `day_data(grid, n)` builds one day's payload — server-side isobars (4 hPa, `contourpy`, lat/lon polylines), H/L centre detection (a cell strictly above/below all its valid neighbours by > 2 hPa versus the neighbour mean; same rule as `synoptic.py`) and the raw wind and pressure grids; `fronts_data()` flattens WPC `FrontalAnalysis` objects to `{type, coords}`; `parker_data(var_dir)` reads `var/parker/latest.json` and adds `age_hours`. `contourpy` is optional: without it `isobars` is empty and the dashboard still renders wind and H/L. The endpoint that assembles these is in `backend/main.py` (see "Weather dashboard endpoint" below); the grid fetch is `weather.field.fetch_dashboard_grids()`. 12 tests in `tests/test_wx_dashboard.py`. |
| `hydro/` | `bathy.py` (GEBCO triage, remote), `enc.py` (NOAA ENC soundings, remote), `tides.py` (CO-OPS + curve), `depths.py` (legacy `waypoint_depths.toml`), `soundings.py` (saved depths by position), `assess.py` (per-waypoint go/no-go + tide gate + optional obstacle query). **Local chart modules** (optional `[charts]` deps): `data_sync.py` (bulk dataset fetcher), `enc_sync.py` (NOAA S-57 catalogue syncer), `enc_local.py` (S-57 cell reader via pyogrio), `bathy_local.py` (GEBCO netCDF reader), `coast.py` (OSM land/water classifier), `landdist.py` (distance to the nearest OSM coastline and off-sea track along a route, briefing 5g; [Logic Flows 5b](Logic-Flows.md); `tools/coast_compare.py` measures it against Natural Earth), `obstacles.py` (combined obstacle query with area-based rules). See [Chart Data Pipeline](Chart-Data-Pipeline.md). **Restricted-area layer** (ProtectedSeas Navigator, Phase 1 data layer, 2026-11-19; same `[charts]` extra, separate from the obstacle rules): `restricted_sync.py`, `restricted_derive.py`, `restricted.py` — see the next section. |
| `notices.py` | NGA broadcast warnings, corridor-screened; USCG LNM pointer. A 503 carrying the portal's "under maintenance" page raises `NoticeMaintenanceError` (a `NoticeFetchError`), and the PENDING text then says the portal is under maintenance (3e4d2dc). |
| `consular.py` | State Department advisory + embassy per country, cached. |
| `ciq/` | Static CIQ dossier registry (7 countries) + renderer + unknown-country skeleton. |
| `papers/` | `scan.py` (filename classification), `overrides.py` (papers.toml read/write), `checklist.py` (trip-type matrix), `model.py` (DocKind, labels). |
| `comms.py` | Per-country comms registry, Starlink billing-cycle pacing, Calendar check; comms.toml read/write. |
| `coastal.py` | Point-to-coastline distance (shapely + bundled coastline) for the 12 NM comms heuristic. |
| `logistics.py` | Shore-logistics template, port splitting, coverage check. |
| `arrival.py` | Arrival-places schema, validator, loader, nearest lookup, merge CLI (`python -m passage_planner.arrival`). |
| `research.py` | Research with Claude: prompt, CLI discovery, child env, subprocess run, reply validation. |
| `research_jobs.py` | In-memory job registry: one job at a time, one port per subprocess, saves ok ports to `var/logistics/`. In `src/` so the test/mypy gate covers it. |
| `activecaptain/` | Garmin ActiveCaptain Community API client: tile download, SQLite cache, R-tree spatial query. `client.py` (API + cache), `query.py` (SQLite), `model.py` (dataclasses). See [ActiveCaptain Integration](ActiveCaptain-Integration.md). |
| `influx.py` | Read-only InfluxDB client (now pointed at a retired server - see Data Flows). |
| `ops.py` | Read-only sqlite pull of maintenance due from mx-inv's `vessel_local.db`. |
| `floatplan.py` | Fills the USPS Float Plan AcroForm (`pypdf`); crew roster loader. |
| `briefing.py` | Assembles sections 1-9 into Markdown; PENDING blocks for missing feeds. |
| `export.py` | Markdown -> HTML (markdown-it-py) and -> docx (python-docx). |
| `service.py` | `run_brief()`, `resolve_polar()`, `resolve_buddy_polars()`, `export_polar()`, path resolution. |
| `cli.py` | argparse entry point (`passage-planner` console script); forces UTF-8 stdout/stderr. |

Every module is independently testable and `mypy --strict` clean; `briefing.py` is the one place that
knows every other module's output shape.

## Restricted-area layer (`hydro/restricted*.py`, ProtectedSeas Navigator)

A **separate advisory layer, not an obstacle rule** — a depth obstacle is a physical go/no-go, a
restricted zone is a legal/advisory flag — and it never changes `ObstacleReport.safe` (RT-D-9).
Built in phases: data layer (11-19), route corridor + briefing sections 5e / 6 (11-20), anchor-zone
file for the rules engine, cockpit view and per-release audit (12-02; `restricted_zones.py`,
`restricted_audit.py`, `GET /api/restricted/near`, described in
[Chart Data Pipeline](Chart-Data-Pipeline.md#restricted-areas-protectedseas-navigator--phase-1-data-layer)).
**Advisory only:** a clean result means "no KNOWN restriction", never "legal to anchor".

| Module | Role | Called by |
|---|---|---|
| `hydro/restricted_sync.py` | Offline-first mirror of the upstream weekly release (`dirkwa/restricted-areas-data`, GitHub API). Selects the FULL `<region>.fgb` per region (default `caribbean` + `nw-atlantic`), streams each asset to a staging directory and checks size + sha256 against the manifest before it goes near the live store, copies an unchanged asset instead of re-downloading, derives `restricted.gpkg` in staging, then moves the staged version into `versions/<tag>/` and atomically rewrites `current.json`. Any failure leaves the previous version live; the previous version is kept for rollback (`KEEP_VERSIONS = 2`). A lock file (stale after 6 h) stops concurrent runs. Re-derives automatically when the overrides file's sha256 differs from the one recorded in `derive_report.json`. | CLI only (`python -m passage_planner.hydro.restricted_sync`); not scheduled |
| `hydro/restricted_derive.py` | Raw regional `.fgb` files + overrides -> one GeoPackage. Repairs geometry once (`shapely.make_valid`, `buffer(0)` fallback), keeps polygonal parts only, flattens the upstream activity levels (consumed as published strings, never re-decoded), applies `config/restricted_overrides.toml`, tags each component with a `confidence`, writes layer `zones` (MultiPolygon, EPSG:4326, R-tree). Raises `HydroError` on an upstream schema change, an invalid overrides file or an empty result, so a bad build is never installed. | `restricted_sync.py` (`derive`, `rederive`) |
| `hydro/restricted.py` | Read-only `RestrictedAreaReader(root)`: `zones_at(lat, lon, radius_nm=)`, `zones_in_bbox(w, s, e, n)`, `.info` (`DatasetInfo`: version, dates, licence, citations; stale after 60 days), `attribution_short/full` (built from the stored manifest, never hard-coded), `window_active()` for recurring `MM-DD` seasonal windows (may wrap the year). Reads with `pyogrio` (bbox pushdown through the R-tree) + `shapely` for the exact test. A missing store, missing libraries or a corrupt store degrade to "not available" / empty results — never an exception, so a briefing cannot fail on it. | future briefing code (Phase 2); `restricted_sync --status / --at` |
| `config/restricted_overrides.toml` | OUR corrections to the upstream data (in git; not CC BY material). Every override carries mandatory `evidence`. Four overrides today (RO-001..004). Format: [Data Model](Data-Model.md#restricted-area-store-protectedseas-navigator). | `restricted_derive.load_overrides` |

The store lives outside the repo at `<charts_root>/protectedseas` (`charts/protectedseas`),
resolved by `ChartsConfig.restricted_root`. Layout, schema and override format:
[Data Model](Data-Model.md#restricted-area-store-protectedseas-navigator). 57 tests across
`tests/test_restricted.py`, `test_restricted_derive.py` and `test_restricted_sync.py` (shared builders
in `tests/restricted_fixtures.py`; no network, no real upstream data).

## `service.py`: how CLI and web share one pipeline

`service.run_brief(args) -> BriefResult` is the whole pipeline: load config -> apply the fleet choice
-> parse GPX -> build `Clock` -> parse departure (bare time = local at WP1) -> `PassagePlan` ->
resolve the polar (and buddy polars) -> `analysis.refine()` -> optional sections, each in its own
`try/except` for that subsystem's error type -> `briefing.build_briefing()` ->
`export.write_briefing()` -> optional float-plan fill. It takes the `argparse.Namespace` the CLI's
`brief` subcommand parses; `backend/main.py`'s `_brief_args()` builds an equivalent `SimpleNamespace`
from form fields with every other attribute at the CLI default. `warn()` both appends to
`BriefResult.warnings` (returned to the web caller) and prints to stderr (CLI). Extracted from
`cli.py` on 2026-09-17 with byte-for-byte parity.

`solve` and `export-polar` are CLI-only (`sweep` is also on the web: `/api/departure-trade`, below) and call `isochrone`, `sweep` and
`service.export_polar` directly; they do not go through `run_brief`.

## Backend (`backend/main.py`)

One file, `FastAPI(title="Passage Planner — Passage Briefing")`, no CORS middleware, no auth. Endpoint
contracts: [Data Flows (7)](Data-Flows-and-Interfaces.md#7-the-web-apps-own-api-backend-8100-reached-as-routingapi-through-mx-inv).
Module-level state, all in memory and lost on restart: `_RUNS` (run id -> output paths),
`_RESEARCH` (the research job registry). The weather dashboard payload is the exception: it is kept on
disk (below). Uploads go to `var/web_uploads/` and are deleted in a
`finally`; outputs to `var/web_briefings/<run-id>/`, separate from the CLI's `var/briefings/` so a
web run never overwrites a CLI briefing (which mx-inv's cockpit reads). The form screens (fleet,
depth soundings, papers, comms) write their config files atomically through the library functions,
never directly.

### Weather dashboard endpoint (`GET /api/wx-dashboard`)

Added 2026-11-12. Independent of the briefing pipeline: it does not call `service.run_brief()` and has
no per-passage inputs. The handler never waits on the network: it asks `wx_refresh.DashboardRefresher`
for the newest payload (shape: [Data Model](Data-Model.md#wx-dashboard-response-get-apiwx-dashboard)).

1. **Refresh rule** (RT-D-17) — the first request after 4 h have passed since the last attempt starts
   `_build_dashboard()` in a thread. Requests get the last good payload, if under 12 h old, else
   `HTTP 502` saying why and when the next attempt is. The Parker file is re-read on every request,
   because it updates every 15 minutes.
2. **Grids** — `weather.field.fetch_dashboard_grids()` through an `httpx.AsyncClient` (120 s timeout,
   `max_points_per_request=200`): 5 daily `SynopticGrid`s at 12:00 over the fixed box 0–55°N,
   103–40°W (Gulf of Mexico, Caribbean, western Atlantic) at 2° spacing, 957 locations, two pauses of
   61 s. A failure here fails the refresh; nothing else in the build is fatal.
3. **Fronts** — `weather.fronts.fetch_wpc_fronts()` for WPC panels 91–96 (forecast fronts, 0–60 h),
   flattened by `fronts_data()`. Any exception -> no fronts; the dashboard is still served.
4. **Coastline** — `hydro.coast.coastline_for_bbox()` over the OSM water-polygons shapefile at
   `<charts_root>/osm_water/water-polygons-split-4326/` (`charts/osm_water\...`, resolved from
   `cfg.charts.root`, i.e. `[infra.charts]`; falls back to `<repo>/data/water-polygons-split-4326/` only
   when the charts section is absent), simplified at 0.1°, rounded to 2 decimals. Optional: any failure
   -> empty list. History: until 2026-11-19 the handler used only the repo path, which does not exist,
   so the coastline was silently `[]` (RT-F-9, RT-Q-4); fixed in `27fa176`.
5. **Vessel position** — currently a **fixed placeholder** `{lat: 30.0, lon: -90.1}` (Seabrook, LA).
   The handler loads the config once (for the charts root) but does not read a live position; no SignalK / Pi feed is wired in.
6. **Per-day computation** — `wx_dashboard.day_data()` (isobars, H/L centres, wind, pressure) for each
   grid, `fronts_data()`, and `parker_data()` for the forecast text.

The Parker text is produced by a separate standalone poller, **`tools/parker_fetch.py`** (IMAP poll of
the Gmail account for mail from the MWXC forecaster; `GMAIL_APP_PASSWORD` from the environment;
one-shot, or `--daemon` polling every 15 min by default, runnable as an NSSM service). It writes
`var/parker/latest.json` atomically (tmp + rename). The dashboard works without it: `parker` is
`null` and the panel reads "(none)". The poller is not part of `src/` and is not under the mypy gate.

## Departure-trade endpoints (12-23)

`POST /api/departure-trade` (multipart: `route` GPX, `depart`, `window_days` 5, `step_hours` 6, `fleet`) starts a
job and returns `{id}` (409 while another runs, 400 on bad input). `GET /api/departure-trade/{id}` returns
`{status, phase, done, total, error, result}`; `DELETE` cancels. A finished result is also on disk
(`var/departure_trade/departure_trade_<id>.json`) so a restart keeps it. Result JSON: `departures[]` each with
`rows{model}` (eta, duration, peak wind, wave ft/period, motor h, fuel, flags), `ensemble{model|all}` (p10/p50/p90
of peak wind, duration, arrival; `share_wind_over`), `worst_case` (p90) and `advisories[]`.

## Frontend (`frontend/src/`)

| File | Role |
|---|---|
| `App.tsx` | The single page: route GPX, departure, speed, arrival & stops, travelling with, crew roster + guests, watch hours, float plan, collapsible Depth check / Documents / Comms plan / Advanced options / Shore logistics sections, submit guard, result view (stats, warnings, downloads, Markdown preview). Owns the logistics textarea and the merge rule (research never overwrites a hand edit; orphaned sections get a warning + Remove). |
| `ArrivalPicker.tsx` | Country-first pick list over the arrival places, search, "Other", route-end suggestions, per-stop role (check in / check out / fuel). |
| `FleetPanel.tsx` | "Travelling with": boat list editor + "Look up this boat" paste box. |
| `DepthCheckPanel.tsx` | Waypoints needing a chart depth; feet + source; Save / Forget. |
| `DocumentsPanel.tsx` | The 16 document kinds: path, issued, expires, note; one Save. |
| `CommsPanel.tsx` | Starlink / T-Mobile / Maya / router fields; one Save. |
| `ResearchPanel.tsx` | Research with Claude: availability, consent, progress, cancel, "Wrong place? Research as...". |
| `logisticsSections.ts` | Pure helpers: read / replace / remove one `### ` port section (checked by `node checks/logisticsSections.check.ts`). |
| `WeatherDashboard.tsx` | The weather dashboard page (2026-11-12): a full-page SVG map in an equirectangular projection over the fixed box 0–55°N, 103–40°W. Fetches `GET {BASE_URL}api/wx-dashboard` once; day tabs (Day 1–5); isobar polylines with labels; H/L markers with pressure; frontal boundaries; wind barbs (thinned by zoom, step `round(6 / zoom)`); graticule and coastline; vessel-position marker; zoom/pan; tap-for-details popup (pressure and wind at the tapped point); collapsible Parker forecast panel. Its own TypeScript interfaces mirror the response (`DayData`, `FrontBoundary`, `ParkerData`, `DashboardData`). Plain `useState`, no map library. |
| `weather-main.tsx`, `../weather.html` | Second Vite entry: `weather.html` -> `weather-main.tsx` mounts `<WeatherDashboard />`. Built to `dist/weather.html`, served at `/routing/weather.html`; the landing page in `App.tsx` links to it via `BASE_URL`. |
| `DepartureTrade.tsx`, `departure-main.tsx`, `../departure.html`, `DepartureTrade.css` | Third Vite entry (12-23): the departure-trade page at `/routing/departure.html` (linked from the briefing form header; `?job=<id>` reopens a saved result). Route + first departure + window + step form -> `POST api/departure-trade`, polls `GET api/departure-trade/{id}` every 2 s. Static SVG chart of peak wind vs departure time (one line per model, ensemble p10-p90 band, dotted median, advisory line) and a grid: departure down, models and ensembles across, advisory badges last. No map, no animation. |
| `api/types.ts` | Hand-mirrored request/response types (briefing form only; the dashboard's types live in `WeatherDashboard.tsx`). |
| `main.tsx`, `App.css`, `index.css` | Bootstrap and plain CSS. |

The Vite build is **multi-page** (`vite.config.ts` v4, `build.rollupOptions.input`: `index.html` = briefing form, `weather.html` = dashboard); the two pages share no component state and are linked by plain anchors. Plain `useState`, no router, no state library. React 19.2, Vite 8, TypeScript ~6.0, `oxlint`. Dev port
5174 (mx-inv's dev server uses 5173).

## Repo shape and CI

Separate git repo (`hutchel/passage-planner`, private, branch `main`) inside the `sailboat` tree at
`D:/boat/routing/`. Python and the frontend share the repo with no monorepo tool. The web dependencies
are an optional extra (`pip install -e ".[web]"`), so a CLI-only install needs neither Node nor
FastAPI. GitHub Actions (`.github/workflows/ci.yml`) on push to `main` and on pull requests: job
`quality` (Python 3.13: `ruff check src tests`, `mypy src`, `pytest -q`) and job `image` (docker build,
run as UID 2300 with an empty `var/` mount, probe `/api/health`).

## Deployment topology (2026-10-07)

| Component | Where | Port |
|---|---|---|
| CLI | `D:/boat/routing/.venv` on the machine that runs mx-inv | terminal |
| Web backend | same machine, started by mx-inv's `run-live.bat` | `127.0.0.1:8100` (never in the firewall) |
| Web frontend (built) | served by the backend from `frontend/dist` | via 8100 |
| Public entry | mx-inv backend `/routing/{path}` reverse proxy | 8000 (LAN; tailnet) |
| Boat data (not read yet) | boat-automation, Ship's Automation | SignalK 3000, history 8090 |

The machine is **the owner's laptop (interim live host, 192.168.1.144)** while the Ship's PC is away for
repair; mx-inv and this backend move back to the Ship's PC when it returns. Routing must sit beside
mx-inv on disk (`../mx-inv/vessel_local.db`) for the maintenance read and beside `Papers of Record/`
two levels up for the papers check. Reachability is exactly mx-inv's.
