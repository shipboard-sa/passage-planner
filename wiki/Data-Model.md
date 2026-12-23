<!--
Purpose: Every file passage-planner reads or writes - config, reference data, saved libraries,
    caches, outputs - with field meanings, units, invariants, and the briefing's output format.
Version: v13 (2026-12-04) - v13: [propulsion] jerry_can_gal.
    v12 (2026-12-03) - v12: anchor_zones.json (schema 1); overrides v2 (RO-005..RO-010).
    v11 (2026-12-03) - v11: briefing section 5g, distance from land.
    v10 (2026-12-03) - v10: section 4 leg blocks name only restricted areas with a limit (TODO-106).
    v9 (2026-12-02) - v9: dashboard state file and refresh rule (RT-D-17).
    v8 (2026-12-02) - v8: passage legs hold every waypoint leg; how stops are chosen (RT-F-22, RT-D-16).
    v7 (2026-12-02) - v7: how the briefing refers to legs; leg-block flag limit (RT-F-21, RT-F-22).
    v6 (2026-12-02) - v6: briefing output table matches the leg-centric layout (RT-F-18).
    v5 (2026-11-19) - v5: wx-dashboard response shape, dashboard grid cache and Parker file added;
    ProtectedSeas restricted-area store (dataclasses, GeoPackage schema, overrides TOML, pointer/version
    layout) and the ChartsConfig restricted fields added. Verified against the source on 2026-11-19.
    v4 (2026-11-12) - v4: fronts cache file and FrontalBoundary/FrontalAnalysis added,
    section 3e updated for frontal boundaries (WindSloth 06 Part B). v3 (2026-11-11) - SynopticGrid
    dataclass and briefing section 3e added (WindSloth 06 synoptic chart rendering). v2 (2026-11-11) - [infra.charts] config section and chart store files
    added (WindSloth Phase 1 chart data pipeline). v1 (2026-10-07) - new page for the rebuild-from-spec
    wiki pass; replaces the short config inventory that was in Operations.md (now a pointer here).
    Verified against the code (config.py, fleet.py, hydro/soundings.py, arrival.py, polar.py,
    briefing.py) on 2026-10-07.
Scope: PRODUCTION - engineering wiki for passage-planner (D:/boat/routing/).
Architecture: passage-planner documentation. Linked from Home.md. Module-level detail is in each
    file's own header; this page is the cross-file view.
Invocation: n/a (reference doc)
-->

# Data model

passage-planner has **no database of its own**. State lives in small files: hand- or form-maintained
config under `config/`, Claude-maintained reference data under `data/` and in code registries,
caches and outputs under `var/`. Paths in config resolve from the repo root (`D:/boat/routing/`) unless
absolute (`service.resolve_path`). Secrets are never in any of these files: a field ending in `_env`
names an environment variable.

## Files at a glance

| Path | In git | Written by | Read by |
|---|---|---|---|
| `config/vessel.toml` | yes | hand | everything (`config.load`) |
| ~~`config/sources.toml`~~ | — | — | retired 2026-11-06 (validated but never consumed; URLs are module constants) |
| `config/baseline.pol` | yes | hand | `polar.load_polar` (current polar, see Operations) |
| `config/crew.toml` | yes | hand | float plan, `/api/crew` |
| `config/float_plan.toml` | yes | hand | `floatplan.py` |
| `config/papers.toml` | yes | Documents form (`/api/papers`) or hand | `papers/overrides.py` |
| `config/comms.toml` | yes | Comms form (`/api/comms`) or hand | `comms.py` |
| `config/fleet.json` | yes when it exists | Fleet form only (`/api/fleet`) | `fleet.py` |
| `config/polars/<boat-id>.pol` | yes when it exists | Fleet form's "Look up this boat" | `service.resolve_buddy_polars` |
| `config/depth_soundings.json` | yes when it exists | Depth check form only | `hydro/soundings.py` |
| `waypoint_depths.toml` (repo root) | yes | hand (legacy, CLI `--depths-file`) | `hydro/depths.py` |
| `config/chart_data.toml` | yes | hand | `hydro/data_sync.py` (chart dataset download list) |
| `config/restricted_overrides.toml` | yes | hand (each override needs `evidence`) | `hydro/restricted_derive.load_overrides` (path = `ChartsConfig.restricted_overrides`; CLI `--overrides`) |
| `data/arrival_places.toml` | yes | Claude sessions via `python -m passage_planner.arrival merge` | `arrival.py`, `/api/arrival-places` |
| `data/coastline_caribbean.geojson` | yes | one-off (Natural Earth) | `coastal.py` |
| `charts/` (external chart store) | no (outside repo) | `hydro/enc_sync.py`, `hydro/data_sync.py` | `hydro/enc_local.py`, `hydro/bathy_local.py`, `hydro/coast.py`, `hydro/obstacles.py` |
| `var/briefings/<stem>.*` | no | CLI `brief` | the owner; mx-inv cockpit (newest `.md`) |
| `var/web_briefings/<run-id>/` | no | web `/api/brief` | download endpoint |
| `var/web_uploads/` | no | web, per request, deleted in `finally` | the run |
| `var/logistics/` | no | research jobs; hand-researched files | the owner, `--logistics-file` |
| `var/cache/coops_stations.json` | no | `hydro/tides.py` (30 days) | tides |
| `var/cache/state_dept/state_dept.json` | no | `consular.py` (24 h) | section 6 |
| `var/cache/activecaptain/tile_<x>_<y>.db` | no | `activecaptain/client.py` (7 days) | `activecaptain/query.py` |
| `var/cache/<key>.json` | no | `weather/field.py` (corridor fields) | `solve` |
| `var/cache/synoptic_<key>.json` | no | `weather/field.py` (synoptic grids: pressure, wind speed, wind direction on a lat/lon grid per forecast time) | `synoptic.py` via `briefing.py` |
| `var/cache/fronts_<hash>.json` | no | `weather/fronts.py` (WPC frontal boundary data: front type, vertices; 6-hour TTL; keyed by panel ID + date) | `synoptic.py` via `briefing.py` |
| `var/cache/wx_dashboard.json` | no | `wx_refresh.py` (last attempt and build times, last error, last good dashboard payload) | `/api/wx-dashboard` |
| `var/parker/latest.json` | no | `tools/parker_fetch.py` (IMAP poller, atomic write, every 15 min) | `wx_dashboard.parker_data()` |
| `<charts_root>/protectedseas/` (`charts/protectedseas`) | no (outside repo) | `hydro/restricted_sync.py` | `hydro/restricted.py` (layout: "Restricted-area store" below) |
| `var/polar_baseline.pol` | no | `export-polar` | qtVlm / OpenCPN / Windy |
| `var/influx_buffer.jsonl` | no | nothing yet (reserved for write-back) | - |

`config/fleet.json`, `config/polars/` and `config/depth_soundings.json` did not exist on disk on
2026-10-07: the fleet is still `vessel.toml`'s `[[buddy_boat]]`, and no depth has been saved.

## `config/vessel.toml` (`config_version = 1`)

| Table | Key fields (units) | Notes |
|---|---|---|
| `[vessel]` | `name`, `model`, `designer`, `rig`, `year`, `mmsi`, `loa_ft`, `beam_ft`, `displacement_lb`, `influx_vessel_tag` | identity; `name` is printed in the briefing |
| `[vessel.draft]` | `static_ft`, `actual_min_ft`, `actual_max_ft`, `planning_ft` (8.0), `ukc_margin_ft` (2.0) | **only `planning_ft` + `ukc_margin_ft` drive depth math** |
| `[vessel.air_draft]` | `masthead_measured_ft`, `antenna_ft`, `freeboard_ft`, `planning_ft` (70), `clearance_buffer_ft` (5) | required clearance = planning + buffer |
| `[vessel.water]` | `tank_gal`, `per_person_gpd`, `watermaker_installed`, `watermaker_commissioned`, `watermaker_gph` | water autonomy in 7b |
| `[propulsion]` | `engine`, `rated_hp`, `fuel_capacity_gal`, `fuel_reserve_frac`, `jerry_can_gal` (optional, 0) | capacity = tanks only; jerry cans are range extension, printed in sections 1, 2 and 7a and in the research prompt; the float plan prints tank capacity |
| `[propulsion.cruise]` | `speed_kn`, `burn_gph`, `motorsail_burn_gph` | motor / motorsail speed and burn |
| `[performance]` | `polar_source` (`baseline` or `derived`), `polar_file`, `fleet_target_avg_kn`, `light_air_speed_kn`, `hull_max_speed_kn`, `reef_heel_deg` | see Logic Flows for how each is used |
| `[safety.thresholds]` | `wave_hs_max_m`, `wind_sustained_max_kn`, `wind_gust_max_kn`, `beat_twa_min_deg` | leg WARNING flags |
| `[safety.current]` | `wind_against_current_tws_min_kn`, `_current_min_kn`, `_angle_deg` | required section; PROVISIONAL rule-of-thumb values |
| `[safety.watch_alert]` | wind change, wind shift, 3 h pressure drop, CPA | printed verbatim in the watch orders |
| `[safety.depth]` | `tide_gate_enabled`, `live_sounder_available`, `sounder_depth_path` | |
| `[[buddy_boat]]` | `name`, `mmsi`, `draft_ft` (keel down), `lifting_keel`, `draft_up_ft`, `air_draft_ft`, `telemetry`, `notes` | the fleet until `fleet.json` is first saved |
| `[shore_contact]` | `name`, `email` | float-plan summary (personal data - do not copy into docs) |
| `[infra]` | `timezone` | fallback zone only |
| `[infra.influx]` | `url`, `org`, `org_id`, `bucket`, `bucket_id`, `token_env`, `route_forecast_measurement`, `read_timeout_s`, `write_timeout_s`, `local_buffer_path`, `enabled` | env `PASSAGE_INFLUX_URL` overrides `url`. **The server this points at no longer exists** - see [Data Flows](Data-Flows-and-Interfaces.md) |
| `[infra.signalk]` | `url`, `token_env`, `enabled` (false) | parsed, **not used by any code** |
| `[infra.ops_panel]` | `db_path` (`../mx-inv/vessel_local.db`), `soon_buffer_days`, `enabled` | maintenance-due read |
| `[infra.papers]` | `records_dir`, `extra_dirs`, `acquired_after`, `overrides_path`, `enabled` | papers scan |
| `[infra.activecaptain]` | `token_env`, `env` (stage/production), `cache_dir`, `tile_max_age_days`, `search_radius_nm`, `timeout_s`, `enabled` | crowd-sourced marina/bridge/hazard/anchorage data; see [ActiveCaptain Integration](ActiveCaptain-Integration.md) |
| `[infra.charts]` | `charts_root` (`charts`), `enc_subdir` (`noaa_enc`), `chart_data_config` (`config/chart_data.toml`), `restricted_subdir` (`protectedseas`), `restricted_overrides` (`config/restricted_overrides.toml`), `enabled` | local chart store for offline obstacle/depth queries and the ProtectedSeas restricted-area store; optional — absent section = no local chart queries; the two `restricted_*` keys are optional with those defaults. See [Chart Data Pipeline](Chart-Data-Pipeline.md) and "Restricted-area store" below |

Values marked `# PROVISIONAL` in the file are estimates awaiting measurement. The loader
(`config.py`) builds frozen dataclasses and raises `ConfigValidationError` on a missing required
table, a wrong type, or a bad value.

## ~~`config/sources.toml`~~ (retired 2026-11-06)

Was: `[[weather_source]]` and `[[data_source]]` entries declaring weather providers and their
endpoints. Validated by the config loader but **never consulted by any fetcher** — every fetch URL
was a constant in its module. Retired rather than wired: the indirection added nothing.

## Polar files (`.pol`)

Tab-separated grid (the qtVlm / Expedition / OpenCPN format; Windy's polar plugin reads it). First
non-comment row: `twa/tws` then the TWS axis in knots. Each following row: a TWA in degrees, then
boat speed in knots per TWS column. `#` lines are comments; a `# PROVISIONAL` comment (or
"provisional" in the filename) sets `Polar.provisional`. Separators `,`, tab, `;` or space are all
accepted on read. `polar.py` interpolates bilinearly and caps every cell at `hull_max_speed_kn`.

`config/baseline.pol`: TWA 0-180 (16 rows), TWS 4-25 kn (10 columns), hand-estimated, PROVISIONAL.
TWA 0 and 30 are zero (no sailing that high).

## `config/fleet.json` and `config/polars/`

```json
{"boats": [ {"name": "SV Steel Breeze", "hull": "monohull", "make": "", "model": "",
  "draft_ft": 14.0, "lifting_keel": true, "draft_up_ft": 8.0, "air_draft_ft": 90.0,
  "loa_ft": null, "beam_ft": null, "displacement_lb": null, "mmsi": "...", "call_sign": "",
  "notes": "", "telemetry": false, "usual_companion": true, "polar_file": ""} ]}
```

Fields are `config.BuddyBoat`; a boat's `id` is not stored, it is the slug of its name (so a rename
is a replace, `BoatSaveIn.replaces`). `hull` is one of monohull / catamaran / trimaran. Limits enforced by
`fleet.boat_from_dict`: draft <= 30 ft, air draft <= 200 ft, LOA <= 300 ft, beam <= 80 ft,
displacement <= 2,000,000 lb, text length caps. `polar_file` is set **server-side only** to
`polars/<id>.pol` when a parsed ORC polar is saved; a client-supplied path is never accepted (a path
traversal guard). Sorted by name, written atomically (temp file + replace).

## `config/depth_soundings.json`

```json
{"soundings": [ {"id": "...", "lat": 26.7, "lon": -79.0, "depth_ft": 14.5,
  "source": "Navionics", "notes": "", "label": "WP5", "recorded": "2026-09-21"} ]}
```

Depth in feet at chart datum as shown on the chart; 0 < depth <= 200 ft. Keyed by **position**: a
waypoint within 0.5 NM uses it (shallowest wins when several match); saving within 0.1 NM of an
existing sounding updates that one. Written atomically.

## `config/papers.toml`

One table per document: `[documents."<label>"]` with `kind` (a `papers.DocKind` value), `path` (file
under the papers directories), `issued`, `expires` (ISO dates), `note` (multi-line allowed). The 16
DocKinds: vessel_documentation, radio_licence, radio_operator, epirb_registration, insurance_policy,
insurance_proof, passport, boater_education, fishing_licence, marpol_placard, float_plan_template,
cbp_decal, survey, crew_id, dinghy_registration, other. An override always wins over the filename
scan. **No document numbers, dates of birth or account numbers** - validity dates and operational
notes only. The Documents form rewrites the whole `[documents]` table on save (multi-line notes kept
as TOML `"""` strings).

## `config/comms.toml`

`[starlink]` (`plan`, `billing_cycle_day` 1-31, `ocean_mode_usd_per_gb`, optional `priority_gb`,
`notes`), `[t_mobile]` (`plan`, `roaming_included`, `notes`), `[maya_esim]` (`scope`, `notes`),
`[router]` (`model`, `notes`). Vessel-level facts only; per-country connectivity is the `comms.py`
registry (21 countries). The Comms form rewrites all four tables.

## `config/crew.toml` and `config/float_plan.toml`

`[[crew]]`: `key` (lookup key, case-insensitive), `name`, `phone`, `gender`, `dob` (ISO), `plb_uin`.
A guest is given inline as `Name:phone:gender:YYYY-MM-DD` and gets no PLB.

`float_plan.toml`: `[vessel]` (hailing port, official number, HIN, type, hull material, colours,
features, anchor line ft), `[comms]` (call sign, phones, operator email, EPIRB UIN, tracking note),
`[equipment] aboard` (list), `[operator]`, `[contacts]` (rescue authority and phone). These fill the
static half of the 346-field USPS Float Plan AcroForm; the itinerary half (up to 21 rows: depart,
waypoints, arrive) comes from the passage.

Both files hold personal data and are committed to the **private** repo; never quote their values in
the wiki.

## `data/arrival_places.toml`

Schema, loader rules and maintenance: [Arrival places](Arrival-Places.md). 310 `[[place]]` entries,
34 countries (161 port_of_entry, 69 harbour, 80 anchorage) on 2026-10-07. Required per place: `id`,
`name`, `country`, `lat`, `lon`, `kind`, `clearance`, `sources`, `verified`.

## Code-resident reference registries

| Registry | Module | Content | Verified |
|---|---|---|---|
| CIQ dossiers | `ciq/data.py` `REGISTRY` | USA, Bahamas, Turks and Caicos, BVI, USVI, Dominican Republic, Puerto Rico (+ aliases) | 2026-09-09 (BVI fee change 2026-08-01 flagged) |
| Comms by country | `comms.py` `REGISTRY` | 21 countries: Starlink licensing, T-Mobile roaming, Maya eSIM | 2026-09-10 / 2026-09-14 (Antilles) |
| Arrival-place countries and boxes | `arrival.py` `COUNTRIES`, `COUNTRY_BOXES` | allowed ISO codes and a coarse lat/lon box per country | - |
| Logistics fields | `logistics.py` `LOGISTICS_FIELDS` | the 15 per-port fields (groceries ... security, notes) and their prompts | - |
| Stop roles | `research.py` `STOP_ROLES` | check-in / check-out / fuel instructions for the researcher | - |

Re-verify CIQ fees each season.

## Shore-logistics Markdown (`var/logistics/*.md`, the 7b textarea)

```
# Shore logistics — <route> — draft
### <Port label>
- **Groceries:** ...
- **Chandlery:** ...
... one bullet per LOGISTICS_FIELDS label ...
- **Notes:** ...
Sources: <urls>
```

A port section is `### <name>`; the coverage check counts a section as unresearched when at least
half of its checked fields are still template text (`_UNRESEARCHED_FRACTION = 0.5`). Research
output adds a "Resolved as" line for an ambiguous name.

## wx-dashboard response (`GET /api/wx-dashboard`)

Produced by `backend/main.py` `wx_dashboard()` with `wx_dashboard.py` helpers (assembly:
[Architecture](Architecture.md#weather-dashboard-endpoint-get-apiwx-dashboard)); consumed by
`frontend/src/WeatherDashboard.tsx` (its `DashboardData` interface mirrors this by hand). Nothing is
The last good payload is kept in `var/cache/wx_dashboard.json` and refreshed at most once per 4 h
(RT-D-17). All coordinates are `[lat, lon]` in degrees, in that order, rounded as shown.

```
{
  "generated_utc":   "2026-11-19T14:02:11+00:00",          // ISO, when the payload was built (up to 12 h ago)
  "vessel_position": {"lat": 30.0, "lon": -90.1} | null,   // hard-coded placeholder today (Seabrook, LA)
  "days": [ DayData x5 ],                                  // Day 1..5, each valid 12Z
  "fronts": [ {"type": "cold|warm|stationary|occluded|trough",
               "coords": [[lat, lon], ...]} ],             // WPC panels 91-96, all panels flattened into one list
  "coastline": [ {"coords": [[lat, lon], ...]} ],          // OSM polygons, simplified 0.1 deg, 2 decimals; [] if unavailable
  "parker": ParkerData | null                              // null when var/parker/latest.json is absent or unreadable
}
```

`DayData` (`wx_dashboard.day_data`):

| Field | Type | Meaning |
|---|---|---|
| `day` | int 1-5 | position in the series |
| `valid_time_utc` | ISO string | `SynopticGrid.valid_time` |
| `label` | string | `"%a %d %b %HZ"` of the valid time, e.g. `Thu 19 Nov 12Z` |
| `model` | string | forecast model name from the grid (Open-Meteo model) |
| `isobars` | `[{"level": int hPa, "paths": [[[lat, lon], ...], ...]}]` | one entry per 4 hPa level (multiples of 4) between the grid's min and max pressure that has at least one contour line; each path has >= 2 points; **empty list if `contourpy` is missing or the grid is all-NaN** |
| `centers` | `[{"type": "H"\|"L", "lat", "lon", "pressure": int hPa}]` | interior grid cells that are strict local max/min over all valid neighbours (>= 3 valid) and differ from the neighbour mean by > 2 hPa |
| `wind` | `{"lats", "lons", "speed_kn", "from_deg"}` | `lats` south->north and `lons` west->east (regular, 2 deg); `speed_kn[lat_idx][lon_idx]` rounded to 0.1 kn, `from_deg` rounded to whole degrees (direction the wind blows FROM); `null` where the model had no value |
| `pressure` | `{"lats", "lons", "hpa"}` | same axes; `hpa[lat_idx][lon_idx]` mean-sea-level pressure rounded to 0.1 hPa, `null` where missing |

`ParkerData` (`wx_dashboard.parker_data`): `{"subject": str, "received_utc": ISO str, "age_hours": float | null, "body_text": str}`.
`age_hours` is computed at request time from `received_utc` (a naive timestamp is taken as UTC;
`null` if it does not parse). The file it comes from, `var/parker/latest.json`, holds `subject`,
`received_utc` and `body_text` among its keys; `tools/parker_fetch.py` writes it. The forecast text
is the subscriber's own email — it stays under `var/` (not in git) and is never copied into the wiki.

Errors: `HTTP 502 {"detail": "Weather data unavailable: ..."}` when no payload under 12 h old is on hand
(a fetch is in progress, or the last one failed: the reason and the next attempt time are in the text).
Fronts, coastline and Parker failures degrade to `[]` / `[]` / `null` and the request succeeds.

Fixed parameters (constants in the endpoint / `fetch_dashboard_grids`, not configurable): box
0-55 N, 103-40 W; 2 deg step; 5 days at 12Z (the 12Z of today, or of yesterday before 12:00 local);
isobar interval 4 hPa; H/L threshold 2 hPa; WPC panel ids `91..96`; refresh interval 4 h, oldest served 12 h, 400 locations a minute.

## Restricted-area store (ProtectedSeas Navigator)

Phase 1 data layer, 2026-11-19. Module roles: [Architecture](Architecture.md#restricted-area-layer-hydrorestricted-protectedseas-navigator).
Operating commands and the dataset's known defects: [Chart Data Pipeline](Chart-Data-Pipeline.md#restricted-areas-protectedseas-navigator--phase-1-data-layer).
Upstream: `dirkwa/restricted-areas-data` weekly releases (ProtectedSeas Navigator, CC BY 4.0).

### Config fields (`ChartsConfig`, `config.py`)

| Field / property | Default | Meaning |
|---|---|---|
| `restricted_subdir` | `"protectedseas"` | directory under `charts_root` holding the store; optional `[infra.charts]` key |
| `restricted_overrides` | `"config/restricted_overrides.toml"` | path of our overrides file (repo-relative); optional `[infra.charts]` key |
| `.restricted_root` (property) | `Path(charts_root) / restricted_subdir` | store root, e.g. `charts/protectedseas` |

These are parsed and validated like the other `[infra.charts]` keys but **no code consumes them yet**:
`restricted_sync` takes `--root` on the command line and defaults to the literal
`config/restricted_overrides.toml` in the current directory. Phase 2 (briefing integration) is the
first consumer. (Tested by `test_charts_config_restricted_root`.)

### On-disk layout (root = `<charts_root>/protectedseas`)

```
current.json                      pointer: {"schema": 1, "version": "v2026.11.16", "dir": "versions/v2026.11.16",
                                            "previous": "<tag>|null", "switched_utc": "..."}
sync_status.json                  last sync: finished_utc, version, previous, downloaded, reused, bytes_downloaded, pruned
.restricted_sync.lock             exists only during a run (stale after 6 h)
.staging/<tag>/                   in-progress install; removed on success or failure
versions/<tag>/                   current + previous only (KEEP_VERSIONS = 2); older ones are pruned
    caribbean.fgb, nw-atlantic.fgb   raw upstream FULL regional files (sha256-verified; kept for --rederive / --verify)
    manifest.json                    upstream manifest (source of the attribution text)
    restricted.gpkg                  DERIVED store, layer "zones"
    anchor_zones.json                DERIVED engine file (below); versions synced before 2026-12-02 lack it until --rederive
    derive_report.json               what the derive step did
```

`current.json` is the only thing that selects the live version, and it is rewritten atomically
(temp + `os.replace`) after the new version is fully in place. `read_pointer` rejects an unknown
`schema`; `current_dir` rejects a `dir` that resolves outside the store root. Tags must match
`v<YYYY>.<MM>.<DD>[...]`.

### Derived GeoPackage: layer `zones` (MultiPolygon, EPSG:4326, R-tree)

One row per polygon **component**; a site (`site_id`) may have several rows.

| Column | Type | Source / meaning |
|---|---|---|
| `site_id` | text | upstream `siteId` (e.g. `AIFL1051`) |
| `name`, `country`, `state`, `authority`, `designation`, `category` | text | upstream, as published (`designation` e.g. `Shellfish ...`) |
| `lfp` | int32 | upstream `lfp` integer, passed through unchanged (meaning is defined by the upstream dataset; not decoded here); 0 if absent |
| `anchoring`, `mooring`, `entry`, `speed`, `discharge`, `fishing` | text | **upstream** activity levels, one of `allowed` `prohibited` `restricted` `unknown` `na` (anything else -> `unknown`); taken from the upstream `restrictions` JSON as already-decoded strings, **never re-decoded** (upstream's numeric 1 = PROHIBITED trap, feasibility 3.2) |
| `anchoring_eff` | text | `anchoring` after local overrides: the five levels, plus `suppressed` (= "not an anchoring restriction") |
| `confidence` | text | `text_confirmed` (summary text states the anchoring ban) / `code_only` (anchoring coded prohibited/restricted but the text does not say so) / `override` (set by `set_anchoring`) / `none` (anchoring not restricted, or suppressed) |
| `override_ids` | text | comma-separated ids of overrides applied to the component (`""` if none) |
| `summary` | text | upstream summary text — must be shown with any alert |
| `source_urls` | text (JSON list) | upstream `sourceUrls`; `[]` when absent |
| `season` | text | upstream free-text season |
| `eff_from`, `eff_to` | text | recurring `MM-DD` window, or `""`; a window may wrap the year (`11-15` .. `04-14`); unparsable -> treated as always active |
| `data_version` | text | release tag the row was derived from |

`confidence` is a text heuristic: an anchoring-restricted summary is `text_confirmed` when a sentence
ties "anchor*" to a prohibition word (prohibit/forbid/not permitted/illegal/ban/restrict) in either
order, or says "no anchoring". Show the summary text with every alert regardless of the tag.

### Python types (`hydro/restricted.py`, all frozen dataclasses with slots)

| Type | Fields |
|---|---|
| `Levels` | `anchoring`, `mooring`, `entry`, `speed`, `discharge`, `fishing` (strings, upstream values) |
| `Site` | `site_id`, `name`, `country`, `state`, `authority`, `designation`, `category`, `lfp`, `levels: Levels`, `anchoring_effective`, `confidence`, `override_ids: tuple[str]`, `summary`, `source_urls: tuple[str]`, `season`, `effective_from`, `effective_to`, `data_version`. Methods: `has_window`, `active_on(date)`, `anchoring_blocking` (True when `anchoring_effective` is `prohibited` or `restricted`). |
| `ZoneHit` | `site: Site`, `inside: bool`, `distance_nm: float` (0.0 inside; else approximate nearest-edge distance, equirectangular — fine below ~1 deg). `zones_at` returns one hit per site (the nearest component), inside first, then by distance. |
| `DatasetInfo` | `version`, `dataset_date`, `download_date`, `license`, `citations: tuple[str]`, `disclaimer`, `derived_utc`, `components`, `root`. `age_days()`, `is_stale()` (> 60 days or an unparsable date). Built from `manifest.json` + `derive_report.json`; the manifest's mojibake "(R)" is repaired (`fix_mojibake`). |

Sync and derive types: `restricted_derive.Override` (frozen; below) and `DeriveReport` (mutable: counts
`components_in/out`, `repaired`, `repair_fallback`, `dropped_empty`, `dropped_by_override`,
`bad_restrictions_json`; `override_hits` {id: n}; `by_confidence` {tag: n}; `sources` {file: sha256};
`overrides_sha256`; `derived_utc`; serialised as `derive_report.json`), and `restricted_sync.Release`
(`tag`, `assets` {name: url}), `AssetSpec` (`region`, `name`, `size`, `sha256`, `feature_count`) and
`SyncResult` (version, previous, unchanged, dry_run, downloaded, reused, bytes_downloaded, pruned,
rederived, derive).

### Overrides file (`config/restricted_overrides.toml`, `overrides_version = 1`)

Our own corrections, in git, never edit the raw upstream files; the original level stays in
`anchoring` beside the corrected `anchoring_eff`. Re-apply with `restricted_sync --root ... --rederive`
(no network); a normal sync also re-derives when the file's sha256 no longer matches the one stored
in `derive_report.json`.

```toml
overrides_version = 1            # must equal 1, else HydroError

[[override]]
id = "RO-002"                    # required, unique
action = "set_anchoring"         # drop_component | set_anchoring | suppress_anchoring
site_id = "AIAN16"               # exactly ONE of site_id / designation_prefix
level = "prohibited"             # set_anchoring only: allowed|prohibited|restricted|unknown|na
evidence = "..."                 # required, non-empty: the fact that justifies the override
```

| Action | Needs | Effect on matching component(s) |
|---|---|---|
| `drop_component` | `site_id` + `bbox = [west, south, east, north]` | removes the polygon whose bbox **centre** is inside `bbox` (a misplaced geometry); counted in `dropped_by_override` |
| `set_anchoring` | `site_id` or `designation_prefix`, `level` | `anchoring_eff = level`, `confidence = "override"` |
| `suppress_anchoring` | `site_id` or `designation_prefix` | `anchoring_eff = "suppressed"`, `confidence = "none"` |

`designation_prefix` is a `startswith` match on `designation`. A malformed file raises `HydroError`
(missing/duplicate id, unknown action, missing evidence, both or neither of site_id/prefix, bad bbox,
`drop_component` without site_id + bbox, `set_anchoring` with a bad level); a missing file means no
overrides. An override that matches nothing is a finding, not an error (upstream may have fixed it):
it shows as `0` in `override_hits`.

Current overrides (v1, 2026-11-19): `RO-001` drop the misplaced St. Joseph Bay component of
`AIFL1051` (Terra Ceia, Port B Bay); `RO-002` / `RO-003` Bonaire and Klein Bonaire (`AIAN16`,
`AIAN22`) anchoring = prohibited, per their own summary text; `RO-004` designation prefix `Shellfish `
-> anchoring suppressed (water-quality closures, not anchoring restrictions). Evidence and the
findings behind them (feasibility Q-2 / Q-3 / Q-4) are in the file itself.

Overrides v2 (2026-12-02), each from a summary or site name read that day: `RO-005` / `RO-006` Statia
National Marine Park reserves (`AIAN33`, `AIAN32`) prohibited; `RO-007` Newfound Harbor Channel no-masted-
vessel anchoring zone (`FLBSZ906`) prohibited; `RO-008` Dry Tortugas Research Natural Area (`NPS14a`)
prohibited; `RO-009` / `RO-010` Portland Bight and Negril (`AIJM29`, `AIJM15`) restricted.

### Anchor zone file (`anchor_zones.json`, schema 1)

Written by `restricted_zones.build_anchor_zones` at derive time and by `--anchor-zones`. ASCII JSON,
about 4.1 MB (887 sites, 1,993 polygons, 170,092 vertices from v2026.11.16 + overrides v2). Read by the
Ship's Automation engine (`builtins/anchor_zone.py`) without shapely.

```
{"schema": 1, "kind": "anchor_zones", "generated_utc": "...",
 "dataset": {"version", "dataset_date", "license", "attribution_short", "attribution_full"},
 "sites": [{"id", "name", "authority", "designation",
            "tier": 1 banned | 2 check,
            "reason": "anchoring prohibited" | "anchoring restricted" | "entry prohibited",
            "confidence": text_confirmed | code_only | override | none,
            "from", "to": "MM-DD" or "",         recurring season window
            "note": the summary sentence that carries the ban (<= 220 chars),
            "url": first source URL or "",
            "parts": [{"b": [w, s, e, n], "r": [outer ring, hole, ...]}]}]}
```
Rings are `[lon, lat]`, simplified at 0.0001 deg (about 11 m) and rounded to 5 decimals. One site id
may appear twice if its components differ in tier or reason.

## The briefing (output format)

One Markdown document (`briefing.build_briefing`), exported to `.md`, styled `.html`
(markdown-it-py, CommonMark + tables) and native `.docx` (python-docx, hand-walked tokens). Filename
stem = slug of the GPX route name unless `--stem`. Section order is fixed:

| Section | Content |
|---|---|
| 1. Executive Voyage Briefing | route, depart/ETA (local), distance, sail/motor split, fuel and margin, critical hazards and cautions (each distinct text once, with every place it applies), fleet notes |
| 2. Vessel & Planning Assumptions | drafts, air draft, engine, **polar actually used**, fleet draft for shared stops |
| 3. Weather Picture | 3a tropical outlook (NHC), 3b model summary along route, 3c forecast confidence (GFS vs ECMWF, `--compare`), 3d professional forecast (only when Parker text was given), 3e synoptic chart links (Windy corridor view, OPC surface analysis; `--no-synoptic` to skip) |
| 4. Passage Plan — Leg by Leg | one block per passage leg between stops: distance, mode, SOG and the current folded into it, ETA, fuel / water / progress, clearance, conditions, flags (each text once, warnings first, 4 printed, the rest counted), fleet flags with their waypoint-leg counts, depth / hazard / restricted-area notes (shallow water: the 4 tightest waypoints one to a line, the rest and those lacking a charted depth counted; restricted areas: those with an anchoring or entry limit by name, the rest counted), logistics for the destination stop. The intro says when the breaks come from the route shape, and lists picked stops that set no break |
| 5. Depth, Clearance, Tide & Navigational Notices | depth / tide / gate for waypoints needing attention; 5c bridges and hazards (ActiveCaptain); 5d NGA broadcast warnings, SAR split out; 5e every restricted area on the route; 5f tidal currents; 5g distance from land (time more than 12 NM off, track not in OSM sea water; only with the OSM chart data, `--no-land` to skip) |
| 6. Arrival & Immigration Dossier | per-country CIQ, State Department advisory + embassy, Document readiness |
| 7. Logistics & Support Matrix | 7a fuel (computed), 7a-ii diesel stops and transient dockage (ActiveCaptain), 7b water + supplied logistics not tied to a leg + coverage gaps, 7c preventative maintenance, 7d communications configuration (per country, Calendar check) |
| 8. Watch Plan | rotation from crew count and watch length; watch-standing orders |
| 9. Float Plan | summary for the shore contact (+ optional USPS PDF beside it) |

### Leg references

Two kinds of leg exist. A **waypoint leg** is one GPX point to the next (`Leg.index`, 0-based): flags,
forecast points, restricted-area crossings and the forecast comparison are keyed by it, and the number
is never printed. A **passage leg** is a section 4 block, `### Leg N` (1-based), a `PassageSegment`
from `Route.plan_stops()`.

**Invariant (RT-F-22):** the passage legs hold every waypoint leg exactly once, in order. A stop is
the waypoint where one passage leg ends and the next begins; no waypoint leg lies "inside a stop". So
section 4's distance, fuel, water and flags add up to the analysis totals.

| `PassageSegment` field | Meaning |
|---|---|
| `index` | 0-based; printed as `Leg index+1` |
| `from_wp`, `to_wp` | the waypoints at the two breaks; `to_wp` of one leg is `from_wp` of the next |
| `from_name`, `to_name` | picked stop's place name, else the nearest listed place within 15 NM, else the waypoint name |
| `legs` | the waypoint legs, a contiguous run, never empty |
| `total_nm` | sum of their distances |

`StopPlan` = `segments`, `named` (a picked stop set a break between the route ends) and `unplaced`
(picked stops that set none, each with why). Where the breaks fall: [Logic-Flows](Logic-Flows.md)
"Passage legs and stops".

Section 1 hazard and fleet lines, the 3c biggest split and the 5e Legs column name places through
`briefing._leg_ref()`:

| Text | Meaning |
|---|---|
| `Leg 2`, `Legs 1, 2`, `Legs 1–3, 5` | passage legs; three or more in a row are written as a range |

The 5e column drops the leading `Leg(s)` (`1–3`). Counts such as "5 of 40 waypoint legs" stay counts
of waypoint legs.

Any feed that was skipped or failed renders `> PENDING ...` with the manual check instead. The mx-inv
cockpit parses the generated line, tropical headline and weather summary out of the newest `.md`, so
renaming these headings is a cross-repo change (mx-inv `backend/routers/cockpit.py`
`parse_briefing`).

Web run outputs: `var/web_briefings/<run-id>/<stem>.md|.html|.docx` and, with a float plan,
`<stem>_float_plan.pdf`. The run index (`_RUNS`, run id -> file kinds) is in memory only.
