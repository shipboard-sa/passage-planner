<!--
Purpose: How to build passage-planner from a blank machine, run it (CLI and web), configure it, test
    it, keep it backed up, and recover from the failures seen so far.
Version: v8 (2026-12-02) - v8: `brief --no-land`; coastline comparison tool; test count.
    v7 (2026-12-02) - v7: test count (RT-F-23).
    v6 (2026-12-02) - v6: `brief --stop`; test count (RT-F-22).
    v5 (2026-12-02) - v5: testing section: network guard, test count (RT-F-19).
    v4 (2026-11-22) - v4: routing service environment, float plan template + cryptography, CLI discovery under LocalSystem. v3 (2026-11-11) - v3: chart store setup + sync procedures, [charts] optional extra
    (WindSloth Phase 1). v2 (2026-10-07) - rebuild-from-spec pass: added build-from-blank, environment variables,
    testing, backup/restore and a failure-mode table; polar section rewritten (the InfluxDB it read is
    retired, briefings fall back to the PROVISIONAL file); config inventory moved to Data-Model.md;
    historical 2026-09-18 path-bug notes trimmed to one line. v1 (2026-09-17..22, no header).
Scope: PRODUCTION - engineering wiki for passage-planner (D:/boat/routing/).
Architecture: passage-planner documentation. Linked from Home.md. Day-to-day state and open items
    live in ../CHECKPOINT.md; this page is the procedures.
Invocation: n/a (reference doc)
-->

# Operations

## Build from a blank machine (Windows 11)

Prerequisites: Git, Python >= 3.11 (the live venv is 3.14.7; CI uses 3.13), Node.js (24.x in use;
the Docker build uses node:24), and - for Research with Claude - the Claude desktop app or the
Claude Code CLI. mx-inv must be checked out beside this repo (`path/to/vessel-ops/`) if the web GUI is to
be reached through `:8000` and for the maintenance-due section.

```
cd D:\Documents\sailboat\code
git clone https://github.com/hutchel/passage-planner.git routing     (private repo)
cd routing
python -m venv .venv
.venv\Scripts\pip install -e ".[dev,web]"        # add [charts] for local chart queries
.venv\Scripts\pip install -e ".[dev,web,charts]"  # optional: pyogrio, netCDF4, rtree
cd frontend && npm install && npm run build && cd ..
```

Then:

1. Set the persistent user environment variables below (`setx NAME value`, then start a **new**
   process tree - see the `setx` gotcha).
2. Check `config/vessel.toml` paths resolve: `[infra.ops_panel].db_path` ->
   `path/to/vessel-ops/vessel_local.db`; `[infra.papers].records_dir` -> `D:\Documents\sailboat\Papers of
   Record` (`service.resolve_path(...).exists()`).
3. Smoke test: `.venv\Scripts\python.exe -m passage_planner.cli brief Navionics_archive_export.gpx
   --depart <tomorrow>T08:00 --to bahamas --no-papers` writes `var/briefings/fld_to_tc.*`.
4. Web: double-click `D:\boat\vessel-ops\run-live.bat` from a normal window, open
   `http://localhost:8000/routing`.

`config/` and `data/` come with the clone (private repo). `var/` does not: briefings, research
results and caches are local (see Backup).

### Environment variables

| Variable | Needed for | Notes |
|---|---|---|
| `PASSAGE_INFLUX_TOKEN` | the old InfluxDB polar read | still set on the laptop; the server is gone, so it no longer matters (see Polar) |
| `PASSAGE_INFLUX_URL` | overrides `[infra.influx].url` | for the container plan; unset on the laptop |
| `CLAUDE_CODE_OAUTH_TOKEN` | Research with Claude | long-lived token from `claude setup-token`; persistent user variable |
| `PASSAGE_CLAUDE_EXE` | optional | full path to `claude.exe` when discovery fails. Discovery (research.py, 2026-11-22) also searches `%LOCALAPPDATA%\Claude-Data\claude_<id>\claude-code\<version>\<hash>\claude.exe` and, for the LocalSystem service, every `C:/Users/*\AppData\Local\Claude-Data\...` |
| `ACTIVECAPTAIN_API_KEY` | ActiveCaptain dockage / hazards in the briefing | the routing service runs as LocalSystem and does NOT see a user-level variable - it is in the service environment (below) |
| `ENGINE_SA_TOKEN` | the route-plan push to Ship's Automation (`[infra.sa] token_env`) | the engine's API token (the full `ENGINE_API_TOKEN`, the same one mx-inv uses); service environment only |
| `PASSAGE_SIGNALK_TOKEN` | nothing yet | named in `[infra.signalk]`, unused |
| `VITE_API_TARGET` | frontend dev server | default `http://127.0.0.1:8100` |
| `MXINV_ROUTING_URL` | mx-inv side | `http://127.0.0.1:8100`; set by `run-live.bat`; without it mx-inv mounts no `/routing` |
| `MXINV_ROUTING_BRIEFINGS_DIR` | mx-inv side | where the cockpit looks for briefings; default `D:/boat/routing/var/briefings` |

Values never go in the repo, `config/`, or this wiki.

**the routing NSSM service (Ship's PC, LocalSystem; 2026-11-22):** its environment is `PYTHONUTF8=1`, `ACTIVECAPTAIN_API_KEY`, `CLAUDE_CODE_OAUTH_TOKEN`, `ENGINE_SA_TOKEN`. Read it with `.nssm\nssm.exe get routing AppEnvironmentExtra`. **`nssm set routing AppEnvironmentExtra ...` REPLACES the whole list (a `+VAR=` prefix is not an append) - always re-list every variable** (an admin prompt is needed to set it and to `nssm restart routing`). The service runs without `--reload`, so Python edits need a restart. Never start a second copy from `run-live.bat` (it would fight the service for :8100).

## Running the CLI

From `D:\boat\routing\` (`.venv\Scripts\python.exe -m passage_planner.cli ...` or the `passage-planner`
script):

```
passage-planner brief ROUTE.gpx --depart 2026-10-05T07:00 --to bahamas --speed 6.5 \
    --crew "the owner,the mate" --watch-hours 6 [--stop "Port A" --stop "Port St. Joe"] [--compare] [--float-plan --float-plan-crew "skipper,mate"]
    [--fleet id,id | --solo] [--logistics-file F.md] [--parker-file F.txt] [--no-tropical ...]
passage-planner solve ROUTE.gpx --depart ... --out var/solved.gpx        # EXPERIMENTAL
passage-planner sweep ROUTE.gpx --depart ... --out var/sweep.md          # EXPERIMENTAL
passage-planner export-polar [--out var/polar_baseline.pol]
passage-planner fleet | papers --trip international | depths-template ROUTE.gpx
passage-planner ciq-template --to "usa,bahamas" | logistics-template --ports "West End;George Town"
passage-planner influx ping|measurements|position|latest
python -m passage_planner.arrival [merge] data/arrival_places.toml [FILE.toml ...]
```

`brief` writes `var/briefings/<stem>.md|.html|.docx` (stem = route name in the GPX). A bare
`--depart` is local time at WP1. Skip flags: `--no-tropical`, `--no-tides`, `--no-notices`,
`--no-advisories`, `--no-maintenance`, `--no-papers`, `--no-synoptic`, `--no-land`. `--help` on any subcommand is the full list.
**The cockpit tablet shows the newest CLI briefing**, so a briefing meant for the watch should be
generated with the CLI (or copied into `var/briefings/`).

`python tools/coast_compare.py [--route FILE.gpx ...] > report.md` re-measures the Natural Earth
coastline against OSM (about 10 minutes; needs `charts/osm_water`; reads only).

## Running the web GUI

**Production**: double-click `D:\boat\vessel-ops\run-live.bat` from a normal window (not from inside a
Claude session - a process started there inherits a stale environment). It builds both frontends,
starts this backend on `127.0.0.1:8100` in a minimized window titled "Routing GUI backend (internal,
port 8100)" with `--reload --reload-dir backend --reload-dir src`, then mx-inv on `0.0.0.0:8000`.
Python edits go live by themselves; frontend edits need `npm run build` (or a relaunch). If 8100 is
already listening, the launcher leaves it alone - kill that process to pick up new environment
variables.

**Headless through the live API**: `POST /routing/api/logistics-research` (`ports`
newline-separated and newline-terminated, `roles` JSON, `route`, `fleet`), poll `GET
/routing/api/logistics-research/{id}`, then `POST /routing/api/brief` with `logistics_markdown`. Do
not edit `src/` or `backend/` while a job runs (the reload kills it).

**Scratch backend without touching production**: `uvicorn backend.main:app --host 127.0.0.1 --port
8101` and, in `frontend/`, `VITE_API_TARGET=http://127.0.0.1:8101 npm run dev -- --port 5176
--strictPort`. Do not stop 8100/8000 - they are the live stack.

**Dev**: `uvicorn backend.main:app --reload --port 8100` + `npm run dev` (5174). `.claude/launch.json`
(at `D:\Documents\sailboat\`) has `routing-backend` and `routing-frontend` via `dev.cmd` wrappers.

## Research with Claude

Enabled when the CLI is found and `CLAUDE_CODE_OAUTH_TOKEN` is visible to the 8100 process
(`GET /api/logistics-research/status` says why not). Every run asks for consent (it uses the
subscription's weekly allotment; about 2.5-4 min and $0.50-0.90 API-equivalent per port). Ports run
one at a time; cancel kills the running process; finished ports are saved to
`var/logistics/research_<jobid>_<port>.md`. **Review before submitting**: numbers and prices vary
between runs. Qualify ambiguous names with brackets, e.g. `Spanish Wells (Eleuthera)`.

## Float plan template

The blank USPS float plan PDF defaults to `Beneteau/float plan template.pdf` inside the first `[infra.papers] extra_dirs` folder that has it (`E:/Data/Working/Documents/sailboat/Papers of Record` on the Ship's PC), else the legacy `../../Papers of Record/...` beside the checkout (`service.default_float_plan_template`; `--float-plan-template` overrides). The file is AES-encrypted by its publisher (it opens with an empty password; the permissions allow form filling), so `pypdf` needs the `cryptography` package (a declared dependency since 2026-11-22). A flattened print copy (no form fields, e.g. `Float Plan Template.pdf`) cannot be filled.

## Chart store setup and sync (optional)

The local chart store gives `assess.py` offline obstacle/depth data. It is optional — without it the
briefing works exactly as before, using remote APIs. See [Chart Data Pipeline](Chart-Data-Pipeline.md)
for the full design.

**First-time setup:**

1. Install the optional dependencies: `.venv\Scripts\pip install -e ".[charts]"` (adds pyogrio,
   netCDF4, rtree).
2. Set `[infra.charts].charts_root` in `vessel.toml` (default `charts`).
3. Run the NOAA ENC sync (FL, PR, VI for the planned cruising area):
   ```
   .venv\Scripts\python -m passage_planner.hydro.enc_sync --root charts/noaa_enc --catalog FL,PR,VI
   ```
4. Run the OSM water polygon sync:
   ```
   .venv\Scripts\python -m passage_planner.hydro.data_sync --config config/chart_data.toml --root charts
   ```

**Periodic re-sync:** NOAA updates ENC cells weekly. Run `enc_sync` with `--catalog` as needed before
a passage to pick up new editions. OSM water polygons change rarely; monthly is enough. Both use
conditional GET (ETag / Last-Modified) so a re-run with no upstream change downloads nothing.

**Exit codes** (enc_sync): 0 = ok, 1 = partial/budget hit, 2 = catalogue unreachable, 3 = bad args.

**Disk budget:** NOAA ENC ~120 MB, OSM water ~870 MB, GEBCO ~4 GB (not yet wired — TODO-026).
`--max-mb` on either syncer caps a single run's download.

## Polar: current state and how to change it

- `[performance].polar_source = "derived"` and `[infra.influx].enabled = true` are still set, but the
  InfluxDB at `192.168.1.21:8086` was retired with the old automation stack (2026-10-06). Every
  briefing now warns *"could not read polar_baseline from InfluxDB ...; using baseline.pol"* and uses
  the hand-built **PROVISIONAL** `config/baseline.pol`; section 2 shows the file path.
- The derived 15 x 11 grid used 2026-09-18..22 was never exported to this repo. On the NOLA ->
  Gulfport test route it gave 51% sail against 0% for the PROVISIONAL file.
- To use a better polar now: drop a `.pol` file (format in [Data Model](Data-Model.md#polar-files-pol))
  in `config/`, point `polar_file` at it and set `polar_source = "baseline"`. Where the boat's real
  polar should come from from now on is open (Roadmap).
- Each attempt waits for the dead endpoint before falling back (connect/read timeout,
  `read_timeout_s = 10`); setting `enabled = false` removes the wait and the warning.

## Testing

| Check | Command (from `D:\boat\routing\`) | What it pins |
|---|---|---|
| Unit + integration tests | `.venv\Scripts\python.exe -m pytest -q` | 869 tests (2026-12-03): every module, the backend endpoints through FastAPI's TestClient (`test_backend_*.py`), CLI wiring (`test_cli.py`), the shipped `data/arrival_places.toml` (validator, boxes, duplicates) |
| Lint | `-m ruff check src tests backend` | rules E, F, W, I, UP, B, SIM, RUF; line length 100 |
| Types | `-m mypy src` (strict) | run for both `--platform win32` and `--platform linux` (CI is Linux) |
| Frontend helpers | `node checks/logisticsSections.check.ts` (from `frontend/`) | section read/replace/remove |
| Frontend build | `npm run build` (`tsc -b && vite build`) | type-checks the TSX |
| UI | browser, through `http://localhost:8000/routing` | no frontend test runner; inject a GPX via `DataTransfer`, set React inputs with the native value setter |

Rules: tests use fakes for every HTTP API and a scratch copy of `config/` for anything that writes
(see `tests/test_backend_fleet.py`); a test that writes the real `config/` is a bug.

**Network guard (`tests/conftest.py`):** every outbound TCP connect and DNS lookup from the test
process is refused, loopback included, and the test that tried it fails even if the code under test
swallowed the error. The route-plan push to Ship's Automation is recorded (`sa_pushes` fixture), never
sent, and service tokens and proxy variables are removed from the environment. Child processes are
not covered.

## Backup and restore

| What | Where it lives | Backed up by |
|---|---|---|
| Code, `config/`, `data/`, wiki | git, pushed to GitHub `hutchel/passage-planner` (private) | GitHub; the laptop's `D:\Documents` copy |
| `var/briefings/`, `var/web_briefings/` | local only | regenerable from route + time (but the forecast changes) |
| `var/logistics/` (researched and hand-edited port logistics) | local only, gitignored | **ASSUMED - ask the owner** whether `D:\Documents\sailboat` is in a backup set |
| `var/cache/` | local | regenerable |
| Environment variables | Windows user registry | re-create from their sources (`claude setup-token`) |

Restore = clone, build (above), copy back `var/logistics/` if it was saved. Nothing else is
stateful: `_RUNS` and research jobs are in memory by design.

## Known failure modes

| Symptom | Cause | Fix |
|---|---|---|
| `/routing` returns 502 "Routing GUI backend isn't running" | the 8100 process is not running | look for its minimized window; relaunch `run-live.bat` |
| `/routing` 404 | mx-inv started without `MXINV_ROUTING_URL` | start mx-inv through `run-live.bat` |
| Research button disabled, "token not set" | the 8100 process predates the env var (`setx` reaches only new process trees); or it was started from inside a Claude session | close the 8100 window and relaunch from a normal window (or fully quit and reopen the desktop app) |
| Research job vanished mid-run | `--reload` restarted the backend after a code edit | re-run; finished ports are in `var/logistics/` |
| Briefing warns "could not read polar_baseline" | InfluxDB retired (expected until re-pointed) | see Polar |
| Section 7c PENDING | mx-inv DB path wrong, or mx-inv renamed `tasks` columns | check `[infra.ops_panel].db_path`; compare the query in Data Flows (5) |
| Section 6 Document readiness PENDING | papers directories not found | check `[infra.papers]` paths (two levels up from `D:/boat/routing/`) |
| `--compare` or `sweep` fails "not JSON" / "unreachable" | Open-Meteo burst throttling | wait, retry, or drop `--compare` |
| State Department block "older copy" | cadataapi 429 or old edition served | expected; it retries several times and keeps the newest |
| Web build assets 404 at `:8100/` | production build uses `base: '/routing/'` | use `:8000/routing` or the dev server |
| A port list split wrongly | a picked label contains a comma | send ports newline-terminated (`logistics.split_ports`) |
| Stray `config/depth_soundings.json` after a manual proxy test | a test wrote the real config | delete it; use a scratch config |
| CIQ fee wrong | registries drift | re-verify `ciq/data.py` each season (BVI changed 2026-08-01) |

Other gotchas: `InfluxConfig.token()` returns the env value even when disabled (the `influx`
subcommands need it) - do not "fix" it. The Claude desktop app is an MSIX package with a virtualized
`%APPDATA%`; `research.find_claude_exe()` searches both paths, so a check from inside a session
proves nothing about what the backend sees. Government lookups (FCC ULS, USCG PSIX) lag overnight.
Another tool (Claude Cowork) may also edit this tree: check `git status` before committing.

## History note

On 2026-09-18 three config paths were one level short after the `code/` reorg (`../Python/...`,
`../Papers of Record`); fixed to `../mx-inv/vessel_local.db`, `../../Papers of Record`,
`../../Insurance`. Any new default path should be checked with `service.resolve_path(...).exists()`.
