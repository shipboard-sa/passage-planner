<!--
Purpose: Front page of the passage-planner repo: what it does, how to run the CLI and the web GUI, where the detail lives.
Version: v4 (2026-11-23) - v4: 767 tests, wx-dashboard, tidal currents, reef polygons, ProtectedSeas, AIS destination push, CoastChecker fix, What's New section. v3 (2026-10-07): polar PROVISIONAL fallback, 561 tests. v2 (2026-09-21): web GUI, /routing proxy, Research with Claude. v1 (2026-09-10): CLI-only page.
Invocation: n/a (reference doc)
Scope: PRODUCTION - documentation for the passage-planning subsystem.
Architecture: Entry-level doc only. Current state and open items: CHECKPOINT.md. How things work: wiki/Home.md. Do not let this page grow into either.
-->

# passage-planner

Route & arrival planning for a bluewater cruising vessel. Manual-mode analysis
engine: weather routing, polar/fuel evaluation, customs/immigration arrival dossiers,
port logistics — output as a scannable Markdown briefing.

**Where to look:** [`wiki/Home.md`](wiki/Home.md) documents how the
system is built. This page is the short version.

Cruising 2026–onward: NOLA → Port A → Port B shakedown (~Oct 2026),
then Florida → the Bahamas → down the island chain → Panama and the western Caribbean.

## Status — 2026-12-23

`ruff` + `mypy --strict` + `pytest` all green (969 tests). Two ways in: the CLI below,
or the web form (next section), which calls the same generation code.

## What's New

### December 2026

- **Departure-trade page** - sweeps candidate departure times across weather models, with the ensemble spread, so the best window is visible at a glance.
- **Tide-aware timing** - tidal-current assumptions are capped so a favourable tide is never over-credited.
- **Forecast paste box** - paste a professional forecaster's email into the form and it is parsed and compared with the model forecast.
- **Advisory notes and p90 timing** - passage advisories are worded as advice, and arrival times carry a p90 bound.
- **AIS destination filter** - the destination text sent to the AIS transponder is filtered to the characters NMEA allows.
- **Acknowledgements** - data sources and credits are listed in ACKNOWLEDGEMENTS.md.

### November 2026

- **Tidal current predictions** — NOAA CO-OPS tidal current data for Gulf coast inlets, integrated into passage timing.
- **Reef polygon obstacle layers** — UNEP-WCMC/TNC coral reef data (UNEP-WCMC General Data License: non-commercial, attribution; not redistributed here - see ACKNOWLEDGEMENTS.md) wired into Caribbean obstacle screening.
- **ProtectedSeas restricted areas (Phase 1)** — ProtectedSeas Navigator data layer for marine protected areas and restricted zones along the corridor.
- **Weather dashboard** — interactive 5-day synoptic weather charts with isobar contours, H/L pressure centers, wind barbs, and frontal analysis (GFS-driven).
- **Corridor solver + obstacle pipeline** — restricted-area and obstacle corridor checks against the route, with briefing section 5e output.
- **CoastChecker fix** — silently dead `is_land`/`is_water` check (OSM land polygons) repaired.
- **AIS destination + people-aboard push** — form field for AIS voyage data destination; crew count forwarded to the automation engine for the vessel's AIS transponder.
- **NGA MSI maintenance handling** — graceful fallback when the NGA Maritime Safety Information portal is under maintenance.
- **Float plan AES-encrypted template** — locate the USPS float plan template via Papers of Record config; support AES-encrypted templates.
- **Shore logistics research** — headless Claude Code researches per-port shore logistics (fuel, groceries, laundry, customs) and fills the template for review.
- **767 tests** — up from 561 in October; `ruff` + `mypy --strict` CI gate on every push.

### October 2026

- **Chart data pipeline (Phase 1)** — local chart store for offline obstacle and depth queries; NOAA ENC sync, GEBCO bathymetry download.
- **Synoptic chart rendering** — GFS isobars, wind barbs, H/L centers, frontal boundaries on hemisphere-scale charts with OSM coastline fill.
- **ActiveCaptain community data** — tile-based marina, fuel, bridge, and hazard POI data wired into briefing sections 5 and 7.
- **Route-plan push to automation engine** — after briefing generation, push the route plan to the automation engine for departure-readiness integration.
- **D/F/Q/R decision registers** — structured decision, finding, question, and requirement registers added to the project.

---

Give it a GPX route and a departure time; it fetches weather along the corridor at
future waypoint times, times the passage against a polar + the engine, and writes a
briefing (`.md` / styled `.html` / native `.docx`) on the phases of the vessel's
Departure/Arrival SOP:

| § | What it computes / pulls |
|---|---|
| 1 Executive | route, ETA, sail-vs-power split, fuel margin, critical hazards |
| 2 Assumptions | draft / air-draft / engine / polar, the fleet draft for shared stops (a lifting keel counts keel-up) |
| 3 Weather | NHC tropical (systems dead-reckoned, screened against the corridor) · along-route model summary · GFS-vs-ECMWF confidence (`--compare`) |
| 4 Routing | leg-by-leg: wind, seas, point of sail, sail/motor/motorsail, projected speed, ETA, flags |
| 5 Depth & notices | NOAA CO-OPS tides + best-effort ENC/GEBCO depth per waypoint, tide gates · **5d** NGA broadcast warnings (NAVAREA IV + HYDROLANT) within 75 NM, SAR broadcasts split out |
| 6 Arrival dossier | per-country CIQ — ports, pre-arrival system, fees, clearance offices, `verified` date, checked against official gov sources |
| 7 Logistics | fuel (computed) · fresh-water autonomy · per-port shore logistics (`--logistics-file`) · maintenance due this passage (from the vessel-ops-panel DB) · **7d** comms configuration (Starlink Personal Maritime/T-Mobile/Maya eSIM) per destination country, with Ocean Mode economics and billing-cycle date |
| 8 Watch plan | rotation from crew count + watch length, boat-time zone |
| 9 Float plan | auto-drafted summary for the shore contact + an optional auto-filled **USPS Float Plan PDF** (`--float-plan`) |

All briefing times render **local to the position they describe** (offline lat/lon →
IANA zone), so a passage that crosses a timezone line reads correctly on both sides.
**Polar: currently the PROVISIONAL fallback.** The empirical polar is not yet derived
from logged sail data, so every briefing warns and uses the hand-built
`config/baseline.pol`; briefing §2 says which polar was used. Once enough sail time is
logged in the automation engine's history database, a derived polar will replace it.

`brief --float-plan` auto-fills the vessel's real USPS Float Plan PDF (346-field
AcroForm) from the same passage data — the whole itinerary block, fuel/water
autonomy, and the static vessel/operator/equipment facts in `config/float_plan.toml`.
The crew complement is a CLI-level choice per passage: `--float-plan-crew` looks
names up in `config/crew.toml` (the regulars) or takes an inline
`Name:phone:gender:YYYY-MM-DD` for a guest, independent of the briefing's own
`--crew` display names.

§7d recommends which of Starlink/T-Mobile/Maya eSIM to lean on at each destination
country, weighing local conditions (is Starlink even licensed there yet, T-Mobile
roaming speed, Maya coverage) against economics and calendar. The boat's confirmed plan
is Starlink **Personal Maritime** ($185/mo): unlimited data within 12 NM of any
coastline worldwide, metered "Ocean Mode" beyond that, and no 30-day-outside-home-region
cap (unlike Roam) — those provisions plus the monthly billing-cycle date
(`config/comms.toml`'s `starlink.billing_cycle_day`) are evergreen reminders, not
per-country facts.

### Web GUI

A form that collects the same inputs as `brief` and runs the same code in-process:
route GPX, departure, speed, destination country, crew (checkboxes from the
`config/crew.toml` roster plus one-off guests), watch length, an optional USPS float plan,
an Advanced section (the skip switches, `--compare` and the override files) and a
shore-logistics section. It is served behind the vessel-ops app at
`http://localhost:8000/routing` (the routing backend itself listens only on
`127.0.0.1:8100`, with `--reload`, so backend edits go live without a manual restart;
frontend edits need the launcher's build step or `npm run build`).

The shore-logistics section has a **Research with Claude** button that researches each
listed port on the web (headless Claude Code, on your own subscription; asks before
every run) and fills the template for you to review. It needs `CLAUDE_CODE_OAUTH_TOKEN`;
setup and behavior are in [`wiki/Operations.md`](wiki/Operations.md).

### CLI

```
passage-planner brief ROUTE.gpx --depart 2026-10-15T07:00 --to bahamas [--compare]
    [--float-plan --float-plan-crew "skipper,mate,Guest:555-1212:M:1990-06-15" --food-days 21]
passage-planner depths-template ROUTE.gpx        # waypoint_depths.toml skeleton
passage-planner ciq-template --to "usa,bahamas"  # arrival-dossier skeleton
passage-planner logistics-template --ports "West End,George Town"   # per-port shore-logistics skeleton
passage-planner papers --trip international       # document-readiness check
```

Run these from the repo root with the project venv (`.venv\Scripts\python.exe -m
passage_planner.cli ...` if the `passage-planner` script is not on PATH). `--help` on any
subcommand lists every option.

### Dev

```
python -m venv .venv
.venv\Scripts\pip install -e ".[dev]"
.venv\Scripts\python -m pytest -q
.venv\Scripts\ruff check src tests backend
.venv\Scripts\python -m mypy src
```

`backend/main.py` is covered by `tests/test_backend_*.py`; still verify UI changes live in the
browser. The frontend (`frontend/`, Vite + React) builds with `npm run build`; it has no test
runner, its pure helpers are checked with `node checks/logisticsSections.check.ts`.

## How this relates to the automation engine

The passage planner runs independently — it fetches route-corridor forecasts at future
waypoint times and does not read live instrument data. The companion
[automation-engine](https://github.com/shipboard-sa/automation-engine) provides SignalK
and a history read API on the vessel's LAN; re-pointing the polar and SOG/STW
calibration at that history API is planned (see `wiki/Data-Flows-and-Interfaces.md`).

The instrument suite on N2K (Airmar DST810 depth / STW / water temp, Garmin masthead
wind via a GND 10, MSC 10 sat-compass, Reactor 40 autopilot, A-100 AIS) meets the
preconditions for an empirical polar once enough sail time is logged; until then,
`baseline.pol` governs.

## Vessel planning figures

Engine Yanmar 4JH80 (80 hp) · fuel ~200 gal (uncalibrated) · cruise 7.0 kn @ ~2.25 gph
(provisional) · **planning draft 8'0" + 2' UKC** · **air draft 70' → 75' clearance
required (no ICW, outside routes only)** · fresh water 150 gal (cooking + hygiene;
drinking is bottled) · beam 14'9" · watermaker installed, not yet commissioned.

## Acknowledgements

Data sources and credits: [ACKNOWLEDGEMENTS.md](ACKNOWLEDGEMENTS.md).
