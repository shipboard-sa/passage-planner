<!--
Purpose: Front page of the passage-planner engineering wiki - what the system is, page index, reading
    order for a rebuild, facts at a glance.
Version: v9 (2026-12-02) - v9: Coastline Comparison page, section 5g, test count (TODO-046b/c).
    v8 (2026-12-02) - v8: test count (RT-F-23).
    v7 (2026-12-02) - v7: test count.
    v6 (2026-11-23) - v6: Ship's PC host, sa_push, 767 tests, tidal currents, restricted areas,
    reef polygons, CoastChecker fix, weather dashboard, AIS destination push.
    v5 (2026-11-12) - v5: frontal boundaries in Output, Status, history (WindSloth 06 Part B).
    v4 (2026-11-11) - synoptic chart rendering in Output and history (WindSloth 06).
    v3 (2026-11-11) - chart data pipeline at-a-glance entry and local chart store in
    External data (WindSloth Phase 1). v2 (2026-10-07) - rebuild-from-spec pass: reframed from the
    the previous automation partner / your-pi-hostname boundary to the current boat (Ship's Automation on boat-automation); added
    Requirements and Data Model pages; at-a-glance refreshed (561 tests, CI, interim host, polar
    fallback); history paragraph brought to date. v1 (2026-09-17..22, no header).
Scope: PRODUCTION - engineering wiki for passage-planner (D:/boat/routing/), pushed to GitHub with the
    code (private repo).
Architecture: passage-planner documentation entry point. Current state and open items:
    ../CHECKPOINT.md. Every wiki page is linked from here.
Invocation: n/a (reference doc)
-->

# Passage Planner - Wiki

Engineering documentation for `passage_planner`, the pre-departure passage planner for Your Vessel (your vessel): GPX route in, a weather-informed, boat-specific briefing out - leg-by-leg
sail/motor plan, fuel, depth and tide, warnings, arrival paperwork, shore logistics, maintenance,
comms, watch and float plan - from a CLI or a web form served behind mx-inv. This wiki is meant to
be enough, with the code, to rebuild the subsystem to the same behaviour.

**Audience**: whoever maintains it next - the owner, Claude in a later session, or another engineer. The
web GUI's counterpart is mx-inv (`path/to/vessel-ops`, same machine); the boat's automation is Ship's
Automation on the Pi `boat-automation` (192.168.1.21); routing pushes route plans to it after each
briefing run (`sa_push.py` → `POST /route-plan`; see [Data Flows](Data-Flows-and-Interfaces.md)).

## Pages (suggested reading order for a rebuild)

1. **[Requirements](Requirements.md)** - purpose, users, functional requirements, the owner's standing
   rules, vessel planning figures, non-goals.
2. **[Architecture](Architecture.md)** - processes, module map, how CLI and web share
   `service.run_brief()`, frontend, CI, deployment topology.
3. **[Data Model](Data-Model.md)** - every config, data, cache and output file with fields and units;
   the briefing's section format.
4. **[Data Flows & Interfaces](Data-Flows-and-Interfaces.md)** - every boundary: boat data (Ship's
   Automation, the retired InfluxDB read), external APIs, pasted inputs, mx-inv's database and
   cockpit, the papers folders, the full web API table, the Claude research subprocess.
5. **[Logic Flows](Logic-Flows.md)** - timing and the refine loop, sail/motor decision, current,
   every flag and threshold, fleet rules, papers, depth/tide, CIQ, maintenance, comms, the corridor
   solver, the sweep, Chris Parker, research jobs.
6. **[Operations](Operations.md)** - build from a blank machine, environment variables, running,
   the polar today, testing, backup/restore, failure modes.
7. **[Design Decisions](Design-Decisions.md)** - the why, so a settled question is not re-litigated.
8. **[Roadmap](Roadmap.md)** - done, open (including the re-point to Ship's Automation and step 7),
   decided-not-to-build.
9. **[Arrival places](Arrival-Places.md)** - the Caribbean arrival pick list (310 places, 34
   countries), the picker, maintenance of the data file.
10. **[Logistics research design](Logistics-Research-Design.md)** - "Research with Claude": design
    record, decisions, live results.
11. **[ActiveCaptain Integration](ActiveCaptain-Integration.md)** - Garmin's crowd-sourced marina,
    fuel, bridge, hazard and anchorage data: API workflow, tile-based SQLite export model, data
    schema, briefing wiring, configuration, limitations.
12. **[Chart Data Pipeline](Chart-Data-Pipeline.md)** - local chart store for offline obstacle/depth
    queries: NOAA ENC, GEBCO bathymetry, OSM coastline download and sync, area-based obstacle
    rules, integration with assess.py.
    Also [Restricted-Areas-Audit](Restricted-Areas-Audit.md) - the last data-quality report on the
    ProtectedSeas store.
13. **[Coastline Comparison](Coastline-Comparison.md)** - measured difference between Natural Earth
    and OSM coastlines, along routes and by region, and what it means for the engine's 12 NM watch.

## At a glance

| | |
|---|---|
| **Stack** | Python 3.11+ library + CLI (`argparse`); FastAPI backend + React 19 / TypeScript / Vite frontend (optional `web` extra) |
| **Repo** | `D:\boat\routing\`, its own git repo, GitHub `hutchel/passage-planner` (private), branch `main` |
| **Run (CLI)** | `passage-planner brief ROUTE.gpx --depart 2026-10-15T07:00 --to bahamas` -> `var/briefings/` |
| **Run (web)** | `D:\boat\vessel-ops\run-live.bat` -> `http://<host>:8000/routing` (mx-inv proxies to `127.0.0.1:8100`) |
| **Host today** | Ship's PC (192.168.1.113), NSSM service `routing` (LocalSystem); end-to-end verified 2026-11-22 |
| **Output** | `.md` / `.html` / `.docx` briefing (sections 1-9, including synoptic charts in 3e, restricted areas in 5e, tidal currents in 5f, distance from land in 5g), optional filled USPS Float Plan PDF, `solve` GPX, `sweep` table, departure-trade web page (`/routing/departure.html`, ensemble spread + advisory notes, built 12-23) |
| **Tests** | 869 passing (`pytest -q`, 2026-12-03), network refused by `tests/conftest.py`, ruff clean, `mypy --strict`; GitHub Actions CI (quality + Docker image job) |
| **Auth** | none; LAN / tailnet trust boundary, exposure = mx-inv's `:8000` |
| **External data** | keyless public APIs (Open-Meteo, NHC, NGA, NOAA tides + CO-OPS tidal currents, opentopodata, State Dept); Garmin ActiveCaptain (free API key, tile-based SQLite); ProtectedSeas Navigator (CC BY 4.0, restricted areas); UNEP-WCMC coral reefs v4.1 (reef polygons); local chart store `charts/` (NOAA ENC, GEBCO, OSM, ProtectedSeas, reef — see [Chart Data Pipeline](Chart-Data-Pipeline.md)); Claude Code CLI on the owner's subscription for research |
| **Polar** | PROVISIONAL `config/baseline.pol` (fallback) - the InfluxDB `polar_baseline` it used to read was retired 2026-10-06; re-point open |
| **Status** | complete and departure-ready (the owner 11-23); routing service live on Ship's PC; weather dashboard, tidal currents (5f), restricted areas (5e), reef polygons, AIS destination push all live; `solve`/`sweep` EXPERIMENTAL; step 7 (current calibration) waits on the shakedown passage |

## History in one paragraph

Built 2026-09-08 as a CLI (config, GPX, passage timing, Open-Meteo, NHC, polar, leg analyzer,
Markdown/HTML/docx export). Then: papers readiness, hydro (GEBCO/ENC/tides), the CIQ registry, comms
and logistics advisories, the USPS float plan. 2026-09-17: `service.run_brief()` extracted and the
FastAPI + React web form built, served behind mx-inv's `:8000/routing`. 2026-09-18: the live polar
read from the previous automation partner's InfluxDB (`polar_baseline`) and the crew roster. 2026-09-21: arrival pick list (310
places), State Department block, depth check, fleet list, Research with Claude. 2026-09-22:
weather-routing steps 1-6 (export-polar, currents, corridor field, isochrone solver, departure sweep,
Chris Parker), fleet boat lookup, Documents and Comms forms, terse-facts briefing style.
2026-09-24: Docker readiness. 2026-10-06: the boat's Pi was rebuilt as Ship's Automation and the old
InfluxDB went away, leaving the polar on its fallback. 2026-11-11: synoptic chart rendering
(`synoptic.py`) — inline SVG isobars, wind barbs, H/L centers and route overlay in briefing section
3e, from Open-Meteo forecast-only wide-area grids cached under `var/cache/`. 2026-11-12: frontal
boundaries added to synoptic charts (`weather/fronts.py`) — cold/warm/stationary/occluded fronts and
troughs from NOAA WPC National Forecast Chart data, with standard met symbology. 2026-11-12: weather
dashboard v1 (interactive 5-day SVG map with isobars, H/L, fronts, wind barbs, Parker panel) at
`/routing/weather.html`. 2026-11-19: ProtectedSeas restricted-area data layer (Phase 1) and corridor
pipeline (Phase 2) — `zones_along_route()`, briefing section 5e, arrival dossier restricted notes;
wx-dashboard coastline path fixed (RT-F-9). 2026-11-20: `CoastChecker` reimplemented on `pyogrio.raw`
+ shapely (the original `read_dataframe` needed geopandas, never installed; every call returned
`None`); regional GPKG with R-tree, 5 ms queries (TODO-046a). 2026-11-22: end-to-end pipeline run on
`routing` NSSM service (Ship's PC); float-plan template found via `[infra.papers] extra_dirs`
(RT-F-13); AIS destination field + people-aboard count pushed to Ship's Automation. 2026-11-23: reef
polygons (TODO-027, `reef.py`, Caribbean GPKG from UNEP-WCMC); tidal current predictions (TODO-045
slice A, `currents.py`, NOAA CO-OPS, briefing 5f). 767 tests. Detail: `CHECKPOINT.md` (current) and
`history/CHECKPOINT_ARCHIVE_2026-09-21.md` (grep only).
