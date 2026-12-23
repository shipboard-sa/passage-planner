<!--
Purpose: Open questions register for passage-planner — what is not yet decided or confirmed
  about the passage planning pipeline.
Version: v3 (2026-11-19) - v3: RT-Q-4 dashboard coastline source. v2: RT-Q-1..3 from ProtectedSeas feasibility study.
Scope: PRODUCTION - documentation for the live routing pipeline.
Architecture: Routing register. Prefix RT-Q-.
Invocation: n/a (reference doc)
-->

# Routing — Open Questions Register

Prefix: **RT-Q-**. One row per unresolved question.

| ID | Question | Blocks | Status | Cross-refs |
|----|----------|--------|--------|------------|
| RT-Q-1 | **Port A Navy restricted area on planned Gulf shakedown route (~NM 168-174 on NOLA-to-Port B.gpx).** Verify against chart and regulation before departure. | Shakedown route clearance | OPEN | TODO-038, RT-D-9 |
| RT-Q-2 | **ProtectedSeas → dirkwa → us licence chain.** Redistribution OK for internal use under CC BY 4.0, but verify before publishing to passage-planner-pub. | Public repo publication | OPEN | RT-D-9, RT-F-8 |
| RT-Q-3 | **Can the engine read the anchor box's watch-circle radius?** Needed for Phase 5 anchor-zone restricted-area rule. | TODO-038 Phase 5 | OPEN | TODO-038, AnchorAlarm |
| RT-Q-4 | **Where should the wx-dashboard read its OSM coastline from?** ~~Today it points at a non-existent `<repo>/data/water-polygons-split-4326`.~~ **RESOLVED 2026-11-20:** `backend/main.py` now resolves `<charts_root>/osm_water/water-polygons-split-4326` via `ChartsConfig`; falls back to old path if charts config absent. 704 tests pass. | Dashboard coastline layer | RESOLVED | RT-F-9 |
