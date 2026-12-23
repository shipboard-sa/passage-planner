"""Tests for passage_planner.briefing.

Purpose: Assert what a passage briefing contains, section by section.
Version: v6 (2026-12-03) - a leg block lists only the restricted areas with an
    anchoring or entry limit and counts the rest (TODO-106).
    v5 (2026-12-02) - each ActiveCaptain bridge and hazard prints in one
    leg block (RT-F-23).
    v4 (2026-12-02) - passage legs hold every waypoint leg (RT-F-22).
    v3 (2026-12-02) - leg references name section 4 passage legs; leg
    block flag order and left-out count (RT-F-21).
    v2 (2026-12-02) - leg-centric layout: sections 1-9, leg blocks for the
    per-waypoint table, restored sections 5 and 7 (RT-F-18).
Scope: PRODUCTION - part of the passage-planner test suite.
Architecture: build_briefing() on the shipped config with a synthetic forecast.
Invocation: .venv/Scripts/python.exe -m pytest tests/test_briefing.py
"""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from passage_planner import (
    BriefingInputs,
    PassagePlan,
    analyze,
    build_briefing,
    load,
    load_polar,
    parse_gpx,
)
from passage_planner.activecaptain import ActiveCaptainClient
from passage_planner.activecaptain.model import BridgeInfo, HazardInfo, NavigationInfo, RoutePoi
from passage_planner.analysis import BELOW_FLEET_TARGET, Flag, Severity
from passage_planner.arrival import load_places
from passage_planner.briefing import _leg_depth_lines, _leg_ref
from passage_planner.hydro.model import ChartedDepth, WaypointHydro
from passage_planner.polar import Polar
from passage_planner.weather.compare import ForecastComparison, LegDivergence
from passage_planner.weather.model import ForecastPoint, RouteForecast

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures"
DEPART = datetime(2026, 10, 15, 12, 0, tzinfo=UTC)


def _forecast(
    plan: PassagePlan, *, tws: float, wind_from: float, hs: float,
    current_kn: float | None = None, current_to: float | None = None,
) -> RouteForecast:
    pts = tuple(
        ForecastPoint(
            cumulative_nm=f.cumulative_nm, leg_index=f.leg_index, lat=f.lat, lon=f.lon,
            valid_time=f.eta, source="test", model="synthetic", provenance_tier="secondary",
            wind_speed_kn=tws, wind_from_deg=wind_from, wind_gust_kn=tws * 1.3,
            pressure_hpa=1014.0, wave_hs_m=hs, wave_from_deg=wind_from, wave_period_s=6.0,
            swell_hs_m=hs * 0.5, current_kn=current_kn, current_to_deg=current_to,
        )
        for f in plan.sample_fixes(8.0)
    )
    return RouteForecast(route_name=plan.route.name, issued=DEPART, points=pts)


def _inputs(**over) -> BriefingInputs:
    app = load(ROOT / "config")
    route = parse_gpx(FIXTURES / "nola_to_gulfport.gpx")
    plan = PassagePlan(route=route, depart_utc=DEPART, planning_speed_kn=6.5)
    fc = _forecast(
        plan, tws=over.pop("tws", 13.0), wind_from=over.pop("wind_from", 170.0),
        hs=over.pop("hs", 0.8), current_kn=over.pop("current_kn", None),
        current_to=over.pop("current_to", None),
    )
    analysis = analyze(app.vessel, plan, fc, load_polar(ROOT / "config" / "baseline.pol"))
    base = {
        "vessel": app.vessel, "plan": plan, "analysis": analysis, "forecast": fc,
        "crew": ("Skipper", "Mate"), "generated_at": DEPART,
    }
    base.update(over)
    return BriefingInputs(**base)


def test_all_sections_present() -> None:
    md = build_briefing(_inputs())
    for heading in [
        "# Passage Briefing",
        "## 1. Executive Voyage Briefing",
        "## 2. Vessel & Planning Assumptions",
        "## 3. Weather Picture",
        "## 4. Passage Plan — Leg by Leg",
        "## 5. Depth, Clearance, Tide & Navigational Notices",
        "## 6. Arrival & Immigration Dossier",
        "## 7. Logistics & Support Matrix",
        "## 8. Watch Plan",
        "## 9. Float Plan",
        "CRITICAL NOTICE:",
    ]:
        assert heading in md, heading


def _section(md: str, number: int) -> str:
    return md.split(f"\n## {number}. ")[1].split("\n## ")[0]


def test_sections_run_in_order() -> None:
    md = build_briefing(_inputs())
    numbers = [int(n) for n in re.findall(r"^## (\d)\. ", md, flags=re.MULTILINE)]
    assert numbers == list(range(1, 10))


def test_leg_block_current_is_a_dash_when_no_current_data() -> None:
    legs = _section(build_briefing(_inputs()), 4)
    assert "### Leg 1:" in legs
    assert "SOG " in legs and "current —" in legs


def test_leg_block_current_shows_the_signed_correction_in_sog() -> None:
    plan = PassagePlan(
        route=parse_gpx(FIXTURES / "nola_to_gulfport.gpx"), depart_utc=DEPART,
        planning_speed_kn=6.5,
    )
    inp = _inputs(current_kn=1.2, current_to=plan.route.legs[0].bearing_deg)
    las = inp.analysis.legs
    mean = sum(la.current_component_kn * la.distance_nm for la in las) / sum(
        la.distance_nm for la in las
    )
    assert mean > 0  # the fixture's legs all run roughly with this set
    assert f"current {mean:+.1f} kn" in _section(build_briefing(inp), 4)


def test_provisional_polar_banner_and_disclaimer() -> None:
    md = build_briefing(_inputs())
    assert "PROVISIONAL POLAR" in md
    assert md.rstrip().endswith(
        "the final on-the-water discretion of the Master."
    )


def test_polar_table_row_shows_actually_used_source_not_just_config_mode() -> None:
    """§2's Polar row must name what was actually resolved (e.g. a fallback to
    the static file), not just echo `[performance] polar_source`'s declared
    mode - a `derived` config with an unreachable InfluxDB should be visibly
    distinguishable from a `derived` config that actually read live data."""
    inputs = _inputs()
    # pin the declared mode here - the real config/vessel.toml says "baseline" since 2026-10-07
    v = inputs.vessel
    derived = replace(v.performance, polar_source="derived")
    inputs = replace(inputs, vessel=replace(v, performance=derived))
    fallback_analysis = replace(
        inputs.analysis, polar_source="config\\baseline.pol", polar_provisional=True
    )
    md = build_briefing(replace(inputs, analysis=fallback_analysis))
    assert "config\\baseline.pol" in md
    assert "`derived` mode" in md

    live_analysis = replace(
        inputs.analysis,
        polar_source="influxdb:boat/polar_baseline",
        polar_provisional=False,
    )
    md_live = build_briefing(replace(inputs, analysis=live_analysis))
    assert "influxdb:boat/polar_baseline" in md_live


def test_watch_table_short_passage_single_rotation() -> None:
    md = build_briefing(_inputs(crew=("Skipper", "Mate"), watch_hours=6.0))
    assert "Skipper" in md and "Mate" in md
    assert "6-hour watches" in md
    assert "Handover checklist" in md
    assert "shorter than one watch rotation" in md


def test_watch_table_long_passage_rotates_all_crew() -> None:
    inp = _inputs(crew=("Skipper", "Mate", "Sam"), watch_hours=6.0)
    long_analysis = replace(inp.analysis, eta=inp.analysis.depart + timedelta(hours=36))
    md = build_briefing(replace(inp, analysis=long_analysis))
    assert "**Skipper**" in md and "**Mate**" in md and "**Sam**" in md


def test_bahamas_ciq_populates() -> None:
    md = build_briefing(_inputs(destination_country="Bahamas"))
    assert "Click2Clear" in md
    assert "click2clear.bahamas.gov.bs" in md
    assert "yellow Q flag" in md


def test_ciq_alias_resolves_tci() -> None:
    md = build_briefing(_inputs(destination_country="TCI"))
    assert "Turks & Caicos Islands" in md
    assert "Sapodilla Bay" in md


def test_unknown_country_gets_a_named_skeleton() -> None:
    md = build_briefing(_inputs(destination_country="Freedonia"))
    sec6 = md.split("## 6.")[1].split("## 7.")[0]
    assert "### Freedonia" in sec6
    assert "Not in the built-in registry" in sec6
    assert "ports of entry" in sec6.lower()


def test_multi_country_dossier() -> None:
    md = build_briefing(_inputs(destination_country="Bahamas, Turks and Caicos"))
    sec6 = md.split("## 6.")[1].split("## 7.")[0]
    assert "### The Bahamas" in sec6
    assert "### Turks & Caicos Islands" in sec6
    assert "click2clear.bahamas.gov.bs" in sec6


def test_unknown_destination_is_pending_not_omitted() -> None:
    md = build_briefing(_inputs(destination_country=None))
    assert "## 6. Arrival & Immigration Dossier" in md
    assert "PENDING" in md.split("## 6.")[1].split("## 7.")[0]


def test_supplied_ciq_markdown_wins() -> None:
    md = build_briefing(_inputs(ciq_markdown="Custom clearance notes for Cat Island."))
    assert "Custom clearance notes for Cat Island." in md


def test_fuel_shortfall_surfaces_in_executive() -> None:
    app = load(ROOT / "config")
    thin = replace(app.vessel, propulsion=replace(app.vessel.propulsion, fuel_capacity_gal=4.0))
    route = parse_gpx(FIXTURES / "nola_to_gulfport.gpx")
    plan = PassagePlan(route=route, depart_utc=DEPART, planning_speed_kn=6.5)
    fc = _forecast(plan, tws=2.0, wind_from=180.0, hs=0.5)  # calm -> all motor
    analysis = analyze(thin, plan, fc, load_polar(ROOT / "config" / "baseline.pol"))
    md = build_briefing(BriefingInputs(
        vessel=thin, plan=plan, analysis=analysis, forecast=fc, generated_at=DEPART,
    ))
    assert "SHORTFALL" in md


def test_jerry_cans_print_as_range_extension_only() -> None:
    app = load(ROOT / "config")
    pr = replace(app.vessel.propulsion, fuel_capacity_gal=150.0, jerry_can_gal=15.0)
    vessel = replace(app.vessel, propulsion=pr)
    assert pr.usable_fuel_gal == 150.0 * (1.0 - pr.fuel_reserve_frac)
    md = build_briefing(replace(_inputs(), vessel=vessel))
    sec1 = md.split("## 1.")[1].split("## 2.")[0]
    assert "jerry cans +15 gal, range extension only" in sec1
    assert "+15 gal in jerry cans, range extension only" in md.split("## 2.")[1].split("## 3.")[0]
    assert "Range extension: 15 gal in jerry cans" in md.split("## 7.")[1].split("## 8.")[0]
    bare = replace(vessel, propulsion=replace(pr, jerry_can_gal=0.0))
    assert "jerry cans +" not in build_briefing(replace(_inputs(), vessel=bare))


def test_jerry_cans_do_not_hide_a_fuel_shortfall() -> None:
    app = load(ROOT / "config")
    pr = replace(app.vessel.propulsion, fuel_capacity_gal=4.0, jerry_can_gal=500.0)
    thin = replace(app.vessel, propulsion=pr)
    route = parse_gpx(FIXTURES / "nola_to_gulfport.gpx")
    plan = PassagePlan(route=route, depart_utc=DEPART, planning_speed_kn=6.5)
    fc = _forecast(plan, tws=2.0, wind_from=180.0, hs=0.5)
    analysis = analyze(thin, plan, fc, load_polar(ROOT / "config" / "baseline.pol"))
    assert analysis.usable_fuel_gal == pr.usable_fuel_gal
    assert analysis.fuel_shortfall
    assert "range extension only: +500 gal" in analysis.hazards[0].text


def test_buddy_boat_drives_fleet_governing_depth_and_clearance() -> None:
    md = build_briefing(_inputs())
    assert "SV Steel Breeze" in md
    sec5 = md.split("## 5.")[1].split("## 6.")[0]
    # Arrival, departure and anchoring use the keel-UP draft: 8 ft + 2 ft UKC = 10;
    # 90 ft air draft + 5 ft buffer = 95. The 14 ft keel-down draft is open water only.
    assert "**10 ft** charted" in sec5
    assert "95 ft" in sec5
    assert "16 ft" not in sec5
    assert "shared stops govern" in sec5
    assert "Travelling in company with SV Steel Breeze." in md


def _briefing_with_buddies(buddies) -> str:
    app = load(ROOT / "config")
    vessel = replace(app.vessel, buddy_boats=tuple(buddies))
    route = parse_gpx(FIXTURES / "nola_to_gulfport.gpx")
    plan = PassagePlan(route=route, depart_utc=DEPART, planning_speed_kn=6.5)
    fc = _forecast(plan, tws=13.0, wind_from=170.0, hs=0.8)
    analysis = analyze(vessel, plan, fc, load_polar(ROOT / "config" / "baseline.pol"))
    return build_briefing(BriefingInputs(
        vessel=vessel, plan=plan, analysis=analysis, forecast=fc, generated_at=DEPART,
    ))


def test_shipped_lifting_keel_gives_a_keel_up_minimum() -> None:
    md = build_briefing(_inputs())
    sec2 = md.split("## 2.")[1].split("## 3.")[0]
    assert "lifting keel" in sec2
    assert "for arrival, departure and anchoring" in sec2
    assert "open water only" in sec2 or "at sea only" in sec2
    assert "Fleet worst case" not in sec2
    sec5 = md.split("## 5.")[1].split("## 6.")[0]
    # keel-up fleet minimum: max(8 US, 8 SB up) + 2 UKC = 10 ft, and no 16 ft keel-down figure
    assert "**10 ft** charted" in sec5 and "16 ft" not in sec5


def test_unknown_retracted_draft_prompts_for_it() -> None:
    app = load(ROOT / "config")
    buddies = [replace(b, draft_up_ft=None) for b in app.vessel.buddy_boats]
    sec5 = _briefing_with_buddies(buddies).split("## 5.")[1].split("## 6.")[0]
    assert "retracted draft not on file" in sec5


def test_fuel_section_reports_computed_engine_hours() -> None:
    md = build_briefing(_inputs(tws=2.0, wind_from=180.0))
    seg = md.split("### 7a. Fuel")[1].split("### 7b.")[0]
    assert "Engine time: **" in seg and "NM under power" in seg
    assert "gal" in seg


def test_times_render_local_to_position() -> None:
    from passage_planner import Clock

    clock = Clock("America/Chicago", lambda la, lo: "America/Chicago")
    md = build_briefing(_inputs(clock=clock))
    assert "CDT" in md or "CST" in md
    assert "12:00Z" not in md
    assert "All times are local" in md
    assert "Boat time = departure zone" in md  # watch plan note


def test_water_autonomy_block_flags_uncommissioned_watermaker() -> None:
    seg = build_briefing(_inputs()).split("### 7b.")[1].split("### 7c.")[0]
    assert "160 gal tankage" in seg
    assert "not commissioned" in seg
    assert "26.7 days" in seg  # 160 / (2 crew * 3 gpd)


def test_water_block_absent_when_unconfigured() -> None:
    inp = _inputs()
    vessel_no_water = replace(inp.vessel, water=None)
    md = build_briefing(replace(inp, vessel=vessel_no_water))
    assert "gal tankage" not in md
    assert "water " not in _section(md, 4).split("**Resources:**")[1].split("\n")[0]


def test_logistics_pending_points_at_the_template_command() -> None:
    seg = build_briefing(_inputs()).split("### 7b.")[1].split("### 7c.")[0]
    assert "logistics-template" in seg


def test_logistics_markdown_renders_with_coverage_note() -> None:
    lm = "\n".join([
        "### Port A",
        "- **Groceries:** Publix, 1.2 mi — marina courtesy car",
        "- **Fuel dock:** Palafox Pier, diesel, 8 ft alongside",
    ])
    seg = build_briefing(_inputs(logistics_markdown=lm)).split("### 7b.")[1]
    assert "### Port A" in seg
    assert "Publix" in seg
    assert "⚠️ **Port A** — still to research:" in seg
    assert "Chandlery" in seg  # a missing field is named


def test_logistics_for_a_stop_prints_under_its_leg_with_research_quotes() -> None:
    stop = _section(build_briefing(_inputs()), 4).split("### Leg 1: ")[1].split("\n")[0]
    stop = stop.split(" → ")[1]
    lm = "\n".join([
        f"### {stop}",
        "> RESEARCH INCOMPLETE: usage cap at 2026-10-01 00:00 UTC",
        "- **Groceries:** Corner Market",
    ])
    md = build_briefing(_inputs(logistics_markdown=lm))
    legs = _section(md, 4)
    assert f"**At {stop}:**" in legs
    assert "Corner Market" in legs
    assert "> RESEARCH INCOMPLETE: usage cap" in legs
    seg = md.split("### 7b.")[1].split("### 7c.")[0]
    assert "Corner Market" not in seg  # printed once
    assert f"⚠️ **{stop}** — still to research:" in seg


def test_logistics_for_a_port_off_the_stops_prints_in_7b_with_the_preamble() -> None:
    lm = "#### Research notes\n\n### Zanzibar\n- **Groceries:** Spice Market"
    md = build_briefing(_inputs(logistics_markdown=lm))
    seg = md.split("### 7b.")[1].split("### 7c.")[0]
    assert "#### Research notes" in seg
    assert "### Zanzibar" in seg and "Spice Market" in seg


def test_free_form_logistics_text_is_not_dropped() -> None:
    md = build_briefing(_inputs(logistics_markdown="Call the harbormaster before arrival."))
    assert "Call the harbormaster before arrival." in md.split("### 7b.")[1]


def test_notices_section_pending_without_feed() -> None:
    md = build_briefing(_inputs())
    seg = md.split("## 5.")[1].split("## 6.")[0]
    assert "5d. Navigational warnings" in seg
    assert "PENDING" in seg and "msi.nga.mil" in seg


def test_notices_section_renders_warnings() -> None:
    from datetime import UTC, datetime

    from passage_planner.notices import NavWarning, NoticePosition, NoticeReport

    w = NavWarning(
        area="NAVAREA IV", number=42, year=2026, subregion="28",
        issued=datetime(2026, 9, 1, tzinfo=UTC), authority="NGA",
        text="GULF OF MEXICO.\nWRECK REPORTED IN 30-12.0N 089-00.0W.",
        positions=(NoticePosition(30.2, -89.0),), closest_nm=3.0,
    )
    report = NoticeReport(
        route_name="x", generated=datetime.now(UTC), corridor_nm=75.0,
        areas_checked=("NAVAREA IV", "HYDROLANT"), warnings=(w,), total_in_force=9,
    )
    seg = build_briefing(_inputs(notices=report)).split("### 5d.")[1]
    assert "NAVAREA IV 42/26" in seg
    assert "WRECK REPORTED" in seg
    assert "3 NM off track" in seg


def test_below_fleet_target_cautions_collapse_to_one_summary_line() -> None:
    from passage_planner.analysis import BELOW_FLEET_TARGET

    inp = _inputs(tws=10.0, wind_from=135.0)
    slow = [f for la in inp.analysis.legs for f in la.flags if f.kind == BELOW_FLEET_TARGET]
    assert slow, "fixture should produce at least one slow sailing leg"
    md = build_briefing(inp)
    executive = md.split("## 2.")[0]
    # one summary line, not one caution per leg
    assert executive.count("fleet target") == 1
    assert f"{len(slow)} of {len(inp.analysis.legs)} waypoint legs below" in executive
    assert "(Leg 1)" in executive
    # the passage leg says it once, with its count, instead of once per waypoint leg
    legs = _section(md, 4)
    assert f"below the 7.0 kn fleet target on {len(slow)} of 3 waypoint legs" in legs
    assert "is below the" not in md


def _briefing_with_cat(wind_from: float, boats=None) -> tuple[str, list]:
    from passage_planner import fleet
    from passage_planner.analysis import MULTIHULL_UPWIND

    app = load(ROOT / "config")
    cat = fleet.boat_from_dict({
        "name": "SV Salt Cat", "hull": "catamaran", "make": "Lagoon", "model": "45",
        "draft_ft": 4.0, "air_draft_ft": 62.0, "loa_ft": 45, "beam_ft": 24,
    })
    vessel = replace(app.vessel, buddy_boats=tuple(boats if boats is not None else [cat]))
    route = parse_gpx(FIXTURES / "nola_to_gulfport.gpx")
    plan = PassagePlan(route=route, depart_utc=DEPART, planning_speed_kn=6.5)
    fc = _forecast(plan, tws=12.0, wind_from=wind_from, hs=0.8)
    analysis = analyze(vessel, plan, fc, load_polar(ROOT / "config" / "baseline.pol"))
    md = build_briefing(BriefingInputs(
        vessel=vessel, plan=plan, analysis=analysis, forecast=fc, generated_at=DEPART,
    ))
    flags = [f for la in analysis.legs for f in la.flags if f.kind == MULTIHULL_UPWIND]
    return md, flags


def test_catamaran_in_company_flags_upwind_legs_once_in_the_summary() -> None:
    md, flags = _briefing_with_cat(60.0)  # legs 0 and 1 are close to the wind
    assert {f.leg_index for f in flags} == {0, 1}
    executive = md.split("## 2.")[0]
    assert executive.count("Upwind legs with multihull in company") == 1
    assert "SV Salt Cat" in executive and "company (SV Salt Cat), Leg 1 —" in executive
    # the passage leg says it once, with its count of flagged waypoint legs
    assert md.count("upwind with SV Salt Cat (catamaran) in company") == 1
    assert "(2 of 3 waypoint legs)" in _section(md, 4)


def test_no_multihull_flag_for_a_monohull_or_when_travelling_alone() -> None:
    from passage_planner import fleet

    mono = fleet.boat_from_dict({"name": "SV Blue Mono", "draft_ft": 6, "air_draft_ft": 60})
    for boats in ([mono], []):
        md, flags = _briefing_with_cat(60.0, boats)
        assert flags == [] and "multihull in company" not in md


def test_section_2_describes_the_boat_with_make_model_hull_and_size() -> None:
    md, _ = _briefing_with_cat(180.0)
    sec2 = md.split("## 2.")[1].split("## 3.")[0]
    assert "**SV Salt Cat** (Lagoon 45, catamaran)" in sec2
    assert "45 ft LOA, beam 24 ft" in sec2
    assert "Fleet planning figures" in sec2
    # a boat with no make, model or size stays terse
    mono_md, _ = _briefing_with_cat(180.0, [])
    assert "Fleet (joint planning)" not in mono_md


def _briefing_with_buddy_polar(buddy_polars) -> tuple[str, list]:
    from passage_planner import fleet
    from passage_planner.analysis import BUDDY_BELOW_TARGET, MULTIHULL_UPWIND, refine

    app = load(ROOT / "config")
    cat = fleet.boat_from_dict({
        "name": "SV Salt Cat", "hull": "catamaran", "make": "Lagoon", "model": "45",
        "draft_ft": 4.0, "air_draft_ft": 62.0, "loa_ft": 45, "beam_ft": 24,
    })
    vessel = replace(app.vessel, buddy_boats=(cat,))
    route = parse_gpx(FIXTURES / "nola_to_gulfport.gpx")
    plan = PassagePlan(route=route, depart_utc=DEPART, planning_speed_kn=6.5)
    fc = _forecast(plan, tws=12.0, wind_from=60.0, hs=0.8)
    polars = {cat.id: buddy_polars} if buddy_polars is not None else {}
    analysis = refine(
        vessel, plan, load_polar(ROOT / "config" / "baseline.pol"),
        lambda _fixes: fc, buddy_polars=polars,
    )
    md = build_briefing(BriefingInputs(
        vessel=vessel, plan=plan, analysis=analysis, forecast=fc, generated_at=DEPART,
    ))
    below = [f for la in analysis.legs for f in la.flags if f.kind == BUDDY_BELOW_TARGET]
    upwind = [f for la in analysis.legs for f in la.flags if f.kind == MULTIHULL_UPWIND]
    return md, below, upwind


def test_buddy_with_slow_real_polar_flags_below_target_every_leg() -> None:
    # A polar that never reaches the (default) fleet target, at any TWA/TWS -
    # so it should catch legs the crude multihull-upwind heuristic wouldn't
    # (this fixture's route has legs both upwind and off the wind at 60 deg).
    slow = Polar(
        twa_axis=(0.0, 180.0), tws_axis=(0.0, 40.0),
        grid=((1.0, 1.0), (1.0, 1.0)), source="test", provisional=False,
    )
    md, below, upwind = _briefing_with_buddy_polar(slow)
    assert below, "a boat that never makes the fleet target should be flagged"
    assert upwind == [], "a real polar replaces the crude multihull heuristic, not adds to it"
    assert "SV Salt Cat: own polar below the fleet target on" in md
    executive = md.split("## 2.")[0]
    assert "own polar falls below the fleet target" in executive
    assert executive.count("own polar falls below the fleet target") == 1


def test_buddy_with_fast_real_polar_flags_nothing() -> None:
    fast = Polar(
        twa_axis=(0.0, 180.0), tws_axis=(0.0, 40.0),
        grid=((20.0, 20.0), (20.0, 20.0)), source="test", provisional=False,
    )
    md, below, upwind = _briefing_with_buddy_polar(fast)
    assert below == [] and upwind == []
    assert "own polar falls below" not in md


def test_no_real_polar_keeps_the_multihull_heuristic() -> None:
    _md, below, upwind = _briefing_with_buddy_polar(None)
    assert below == []
    assert upwind, "with no real polar on file, the generic heuristic should still fire upwind"


# -- section 3d: Chris Parker professional forecast (weather-routing step 6) -

_PARKER_SAMPLE = (
    Path(__file__).resolve().parent / "fixtures" / "parker_sample.txt"
).read_text(encoding="utf-8")


def test_parker_section_absent_when_no_text_supplied() -> None:
    md = build_briefing(_inputs())
    assert "3d. Professional forecast" not in md
    assert "Professional Forecast" not in md


def test_parker_section_renders_when_text_supplied() -> None:
    md = build_briefing(_inputs(parker_text=_PARKER_SAMPLE))
    assert "### 3d. Professional forecast" in md
    assert "[Professional Forecast: Marine Weather Center]" in md
    assert "Wx Update, E Caribbean, Mon15, 8am" in md


def test_parker_section_flags_a_real_disagreement() -> None:
    # The sample's WIND section peaks at 27 kn; force a low model forecast
    # (light air) so the two peaks diverge past the default threshold.
    md = build_briefing(_inputs(parker_text=_PARKER_SAMPLE, tws=6.0, wind_from=170.0))
    sec3d = md.split("### 3d. Professional forecast")[1].split("## 4.")[0]
    assert "disagree" in sec3d.lower()


# -- section 5e: Restricted areas (ProtectedSeas) --

def _make_crossing(*, site_id: str = "TEST", name: str = "Test Reserve",
                   anchoring: str = "prohibited", entry: str = "restricted",
                   confidence: str = "text_confirmed", summary: str = "No anchoring.",
                   leg_indices: tuple[int, ...] = (0,), transiting: bool = True):
    from passage_planner.hydro.restricted import Levels, RouteCrossing, Site
    site = Site(
        site_id=site_id, name=name, country="USA", state="FL",
        authority="NOAA", designation="Marine Reserve", category="MPA", lfp=3,
        levels=Levels(anchoring=anchoring, mooring="unknown", entry=entry,
                      speed="unknown", discharge="unknown", fishing="unknown"),
        anchoring_effective=anchoring, confidence=confidence,
        override_ids=(), summary=summary, source_urls=(), season="",
        effective_from="", effective_to="", data_version="v2026.11.16",
    )
    return RouteCrossing(site=site, leg_indices=leg_indices, transiting=transiting)


def test_section_5e_absent_when_no_crossings() -> None:
    md = build_briefing(_inputs())
    assert "5e. Restricted" not in md


def test_section_5e_renders_crossing_table() -> None:
    from passage_planner.hydro.restricted import DatasetInfo
    info = DatasetInfo(
        version="v2026.11.16", dataset_date="2026-11-16", download_date="2026-11-16",
        license="CC BY 4.0", citations=("Test cite",), disclaimer="Test",
        derived_utc="2026-11-16T00:00:00Z", components=5, root=Path("."),
    )
    crossing = _make_crossing()
    md = build_briefing(_inputs(restricted_crossings=(crossing,), restricted_info=info))
    assert "### 5e. Restricted & protected areas" in md
    assert "Test Reserve" in md
    assert "prohibited" in md.lower()
    assert "CC BY 4.0" in md


def test_section_5e_unverified_level_shows_warning() -> None:
    crossing = _make_crossing(confidence="code_only", anchoring="restricted")
    md = build_briefing(_inputs(restricted_crossings=(crossing,)))
    sec5e = md.split("### 5e.")[1].split("##")[0]
    assert "unverified" in sec5e.lower()


def test_arrival_restricted_notes_on_last_leg() -> None:
    inp = _inputs()
    last_idx = max(lg.index for lg in inp.plan.route.legs)
    crossing = _make_crossing(leg_indices=(last_idx,), name="Arrival Zone")
    md = build_briefing(replace(inp, restricted_crossings=(crossing,)))
    assert "Restricted areas near destination" in md
    assert "Arrival Zone" in md


def test_arrival_restricted_notes_absent_when_crossing_on_first_leg() -> None:
    crossing = _make_crossing(leg_indices=(0,), name="Departure Zone")
    inp = _inputs(restricted_crossings=(crossing,))
    sec6 = build_briefing(inp).split("## 6.")[1].split("## 7.")[0]
    assert "Restricted areas near destination" not in sec6


def test_multi_line_restricted_summary_stays_inside_its_table_row() -> None:
    last_idx = max(lg.index for lg in _inputs().plan.route.legs)
    crossing = _make_crossing(summary="No anchoring.\nA person may | not land.",
                              leg_indices=(last_idx,))
    md = build_briefing(_inputs(restricted_crossings=(crossing,)))
    row = next(ln for ln in md.splitlines() if ln.startswith("| Test Reserve"))
    assert row.endswith("| No anchoring. A person may / not land. |")
    assert "  - No anchoring. A person may | not land." in md.split("## 6.")[1]


# ---------------------------------------------------------------------------
# leg references (RT-F-21): every one names a section 4 passage leg
# ---------------------------------------------------------------------------

# Waypoint legs, N = 15 NM, s = 2 NM. Two or more short ones in a row between long
# ones are a stop, and the passage legs meet in the middle of the run:
# Leg 1 = 0-3 | Leg 2 = 4-7 | Leg 3 = 8-10 | Leg 4 = 11-14
_STOPS_PATTERN = "ssNssNNssNssNss"


def _stops_inputs(tmp_path: Path, pattern: str = _STOPS_PATTERN) -> BriefingInputs:
    lat = 25.0
    lats = [lat]
    for step in pattern:
        lat += (15.0 if step == "N" else 2.0) / 60.0
        lats.append(lat)
    points = "".join(
        f'<rtept lat="{y:.5f}" lon="-87.0"><name>P{i}</name></rtept>' for i, y in enumerate(lats)
    )
    gpx = tmp_path / "stops.gpx"
    gpx.write_text(f'<gpx version="1.1"><rte><name>Stops</name>{points}</rte></gpx>', "utf-8")
    app = load(ROOT / "config")
    plan = PassagePlan(route=parse_gpx(gpx), depart_utc=DEPART, planning_speed_kn=6.5)
    fc = _forecast(plan, tws=13.0, wind_from=90.0, hs=0.8)
    analysis = analyze(app.vessel, plan, fc, load_polar(ROOT / "config" / "baseline.pol"))
    return BriefingInputs(
        vessel=app.vessel, plan=plan, analysis=analysis, forecast=fc, generated_at=DEPART,
    )


def _with_flags(inp: BriefingInputs, flags: list[Flag]) -> BriefingInputs:
    """Replace the analysis flags with these, on the legs and in the passage list."""
    legs = tuple(
        replace(la, flags=tuple(f for f in flags if f.leg_index == la.leg_index))
        for la in inp.analysis.legs
    )
    return replace(inp, analysis=replace(inp.analysis, legs=legs, hazards=tuple(flags)))


def _warn(text: str, leg: int | None) -> Flag:
    return Flag(Severity.WARNING, text, leg)


def _caution(text: str, leg: int | None, kind: str = "") -> Flag:
    return Flag(Severity.CAUTION, text, leg, kind)


def _leg_text(md: str, number: int) -> str:
    return _section(md, 4).split(f"### Leg {number}: ")[1].split("### Leg ")[0]


def test_stops_route_has_the_expected_passage_legs(tmp_path: Path) -> None:
    segments = _stops_inputs(tmp_path).plan.route.detect_stops()
    assert [[lg.index for lg in s.legs] for s in segments] == [
        [0, 1, 2, 3], [4, 5, 6, 7], [8, 9, 10], [11, 12, 13, 14],
    ]


@pytest.mark.parametrize(
    ("waypoint_legs", "expected"),
    [
        ([2], "Leg 1"),
        ([6, 5], "Leg 2"),
        ([2, 5], "Legs 1, 2"),
        ([2, 5, 6, 9], "Legs 1\u20133"),
        ([2, 5, 9, 12], "Legs 1\u20134"),
        ([2, 9, 12], "Legs 1, 3, 4"),
        ([0], "Leg 1"),
        ([3, 4], "Legs 1, 2"),
        ([14], "Leg 4"),
        ([0, 3, 7, 10], "Legs 1\u20133"),
    ],
)
def test_waypoint_legs_are_named_as_passage_legs(
    tmp_path: Path, waypoint_legs: list[int], expected: str,
) -> None:
    segments = _stops_inputs(tmp_path).plan.route.detect_stops()
    assert _leg_ref(segments, waypoint_legs) == expected


def test_a_route_of_short_legs_only_is_one_passage_leg(tmp_path: Path) -> None:
    inp = _stops_inputs(tmp_path, "sss")
    assert [len(s.legs) for s in inp.plan.route.detect_stops()] == [3]
    md = build_briefing(_with_flags(inp, [_warn("squall line", 1)]))
    assert "- ⚠️ squall line (Leg 1)" in _section(md, 1)
    assert "**Flags:** ⚠️ squall line" in _leg_text(md, 1)


def test_section_1_hazards_name_passage_legs_and_say_each_once(tmp_path: Path) -> None:
    flags = [
        _warn("squall line", 5), _warn("squall line", 6), _warn("squall line", 9),
        _warn("harbour surge", 0), _warn("bar breaking", 12),
        _caution("lumpy", 2), _caution("lumpy", 5), _caution("lumpy", 9), _caution("lumpy", 10),
        _warn("fuel short", None),
    ]
    executive = _section(build_briefing(_with_flags(_stops_inputs(tmp_path), flags)), 1)
    assert [ln for ln in executive.splitlines() if "squall" in ln] == [
        "- ⚠️ squall line (Legs 2, 3)"
    ]
    assert "- ⚠️ harbour surge (Leg 1)" in executive
    assert "- ⚠️ bar breaking (Leg 4)" in executive
    assert "- lumpy (Legs 1\u20133)" in executive
    assert "- ⚠️ fuel short\n" in executive
    assert "(leg " not in executive


def test_fleet_summary_line_places_flags_around_a_stop(tmp_path: Path) -> None:
    flags = [_caution("slow", 3, BELOW_FLEET_TARGET), _caution("slow", 4, BELOW_FLEET_TARGET)]
    executive = _section(build_briefing(_with_flags(_stops_inputs(tmp_path), flags)), 1)
    assert "fleet target (Legs 1, 2) —" in executive


def test_section_5e_legs_column_names_passage_legs(tmp_path: Path) -> None:
    crossing = _make_crossing(leg_indices=(2, 5, 6, 9, 10))
    inp = replace(_stops_inputs(tmp_path), restricted_crossings=(crossing,))
    row = next(
        ln for ln in build_briefing(inp).splitlines() if ln.startswith("| Test Reserve")
    )
    assert row.split("|")[2].strip() == "1\u20133"


# ---------------------------------------------------------------------------
# restricted areas in section 4's leg blocks (TODO-106)
# ---------------------------------------------------------------------------


def _area(site_id: str, name: str, anchoring: str = "unknown", entry: str = "unknown",
          legs: tuple[int, ...] = (1,)):
    return _make_crossing(
        site_id=site_id, name=name, anchoring=anchoring, entry=entry, leg_indices=legs,
    )


def _area_lines(md: str, number: int) -> list[str]:
    """The restricted-area lines of one section 4 leg block."""
    return [
        ln for ln in _leg_text(md, number).splitlines()
        if ln.startswith("- \u26d4") or "anchoring or entry limit recorded" in ln
    ]


def test_leg_block_lists_limited_areas_and_counts_the_rest(tmp_path: Path) -> None:
    crossings = (
        _area("A", "No Anchor", anchoring="prohibited"),
        _area("B", "Keep Out", entry="restricted"),
        _area("C", "Both", anchoring="restricted", entry="prohibited"),
        _area("D", "Crab Closure"),
        _area("E", "Shellfish Water", anchoring="suppressed", entry="allowed"),
        _area("F", "Open Reserve", anchoring="allowed", entry="allowed"),
    )
    md = build_briefing(replace(_stops_inputs(tmp_path), restricted_crossings=crossings))
    assert _area_lines(md, 1) == [
        "- \u26d4 No Anchor \u2014 anchoring prohibited",
        "- \u26d4 Keep Out \u2014 entry restricted",
        "- \u26d4 Both \u2014 anchoring restricted, entry prohibited",
        "- 3 other areas with no anchoring or entry limit recorded \u2014 see section 5e",
    ]
    for name in ("Crab Closure", "Shellfish Water", "Open Reserve"):
        assert name not in _section(md, 4)
        assert f"| {name} |" in _section(md, 5)
    assert _area_lines(md, 2) == []


def test_leg_block_says_the_same_name_and_limit_once(tmp_path: Path) -> None:
    crossings = (
        _area("A", "Fairway", anchoring="restricted"),
        _area("B", "Fairway", anchoring="restricted"),
        _area("C", "Fairway", anchoring="restricted", entry="restricted"),
    )
    md = build_briefing(replace(_stops_inputs(tmp_path), restricted_crossings=crossings))
    assert _area_lines(md, 1) == [
        "- \u26d4 Fairway \u2014 anchoring restricted",
        "- \u26d4 Fairway \u2014 anchoring restricted, entry restricted",
    ]
    assert _section(md, 5).count("| Fairway |") == 3  # section 5e keeps every area


def test_an_area_over_two_passage_legs_is_in_both_blocks(tmp_path: Path) -> None:
    crossing = _area("A", "Long Zone", entry="prohibited", legs=(2, 5))
    md = build_briefing(replace(_stops_inputs(tmp_path), restricted_crossings=(crossing,)))
    line = "- \u26d4 Long Zone \u2014 entry prohibited"
    assert [_area_lines(md, n) for n in (1, 2, 3)] == [[line], [line], []]


def test_leg_block_with_no_limited_area_only_counts(tmp_path: Path) -> None:
    md = build_briefing(replace(
        _stops_inputs(tmp_path), restricted_crossings=(_area("A", "Crab Closure"),),
    ))
    assert _area_lines(md, 1) == [
        "- 1 area with no anchoring or entry limit recorded \u2014 see section 5e"
    ]


def test_section_3c_biggest_split_names_the_passage_leg(tmp_path: Path) -> None:
    worst = LegDivergence(
        leg_index=6, wind_speed_delta_kn=8.0, wind_dir_delta_deg=40.0,
        a_speed_kn=20.0, b_speed_kn=12.0, a_dir_deg=90.0, b_dir_deg=130.0,
    )
    comparison = ForecastComparison(
        model_a="gfs", model_b="ecmwf", issued=DEPART, mean_wind_delta_kn=3.0,
        max_wind_delta_kn=8.0, max_dir_delta_deg=40.0, worst_leg=worst, confidence="low",
    )
    md = build_briefing(replace(_stops_inputs(tmp_path), forecast_comparison=comparison))
    assert "- Biggest split (**Leg 2**): gfs 20 kn @ 90°" in _section(md, 3)


def test_leg_block_lists_warnings_first_and_counts_what_it_leaves_out(tmp_path: Path) -> None:
    flags = [_caution(f"caution {n}", 5) for n in range(1, 4)]
    flags += [_warn(f"warning {n}", 6) for n in range(1, 4)]
    flags += [_warn("warning 1", 5)]  # the same text twice is one flag
    block = _leg_text(build_briefing(_with_flags(_stops_inputs(tmp_path), flags)), 2)
    line = next(ln for ln in block.splitlines() if ln.startswith("**Flags:**"))
    assert line == (
        "**Flags:** ⚠️ warning 1 · ⚠️ warning 2 · "
        "⚠️ warning 3 · caution 1 · *2 more not shown — see section 1*"
    )


@pytest.mark.parametrize(
    ("count", "tail"),
    [
        (4, "⚠️ warning 4"),
        (5, "*1 more not shown, 1 of them warning — see section 1*"),
        (7, "*3 more not shown, 3 of them warnings — see section 1*"),
    ],
)
def test_leg_block_says_how_many_warnings_are_left_out(
    tmp_path: Path, count: int, tail: str,
) -> None:
    flags = [_warn(f"warning {n}", 2) for n in range(1, count + 1)]
    md = build_briefing(_with_flags(_stops_inputs(tmp_path), flags))
    line = next(ln for ln in _leg_text(md, 1).splitlines() if ln.startswith("**Flags:**"))
    assert line.endswith(tail)
    # section 1 still lists every one of them
    assert all(f"warning {n} (Leg 1)" in _section(md, 1) for n in range(1, count + 1))


# ---------------------------------------------------------------------------
# section 4 holds the whole route (RT-F-22)
# ---------------------------------------------------------------------------

# A dense Navionics export: 317 waypoint legs, 513 NM, most of them under 8 NM.
_DENSE = FIXTURES / "nola_to_tampa_dense.gpx"
_SHAKEDOWN_STOPS = (
    "Cat Island, Mississippi (United States)",
    "Dauphin Island, Alabama (United States)",
    "Port A, Florida (United States)",
    "Port St. Joe, Florida (United States)",
    "St. Petersburg, Florida (United States)",
)


def _dense_inputs(**over) -> BriefingInputs:
    app = load(ROOT / "config")
    plan = PassagePlan(route=parse_gpx(_DENSE), depart_utc=DEPART, planning_speed_kn=6.5)
    fc = _forecast(plan, tws=7.0, wind_from=100.0, hs=0.5)
    analysis = analyze(app.vessel, plan, fc, load_polar(ROOT / "config" / "baseline.pol"))
    return BriefingInputs(
        vessel=app.vessel, plan=plan, analysis=analysis, forecast=fc,
        crew=("Skipper", "Mate"), generated_at=DEPART, **over,
    )


def _headings(md: str) -> list[str]:
    return [ln for ln in _section(md, 4).splitlines() if ln.startswith("### Leg ")]


@pytest.mark.parametrize("stops", [(), _SHAKEDOWN_STOPS])
def test_section_4_totals_match_the_analysis_on_a_dense_route(stops: tuple[str, ...]) -> None:
    inp = _dense_inputs(stops=stops)
    a, v = inp.analysis, inp.vessel
    plan = inp.plan.route.plan_stops(load_places(), stops)
    assert [lg for s in plan.segments for lg in s.legs] == list(inp.plan.route.legs)
    assert sum(s.total_nm for s in plan.segments) == pytest.approx(a.total_nm)

    section = _section(build_briefing(inp), 4)
    burned = [float(x) for x in re.findall(r"Fuel this leg: ([\d.]+) gal", section)]
    assert a.total_fuel_gal > 10
    assert sum(burned) == pytest.approx(a.total_fuel_gal, abs=0.05 * len(burned) + 0.01)
    last = section.split("### Leg ")[-1]
    assert f"**Trip:** {a.total_nm:.0f} of {a.total_nm:.0f} NM (100%)" in last
    assert f"tank {v.propulsion.usable_fuel_gal - a.total_fuel_gal:.0f} gal" in last
    assert v.water is not None
    water = v.water.tank_gal - a.duration_h / 24.0 * 3.0 * len(inp.crew)
    assert f"water {water:.0f} gal" in last


def test_route_shape_breaks_a_dense_route_at_its_turn_backs() -> None:
    md = build_briefing(_dense_inputs())
    assert [h.split(": ", 1)[1] for h in _headings(md)] == [
        "New Orleans → Port A",
        "Port A → Port St. Joe",
        "Port St. Joe → St. Petersburg",
    ]
    assert "Leg breaks taken from the route shape" in _section(md, 4)


def test_named_stops_break_a_dense_route_into_the_shakedown_legs() -> None:
    inp = _dense_inputs(stops=_SHAKEDOWN_STOPS)
    md = build_briefing(inp)
    assert [h.split(": ", 1)[1] for h in _headings(md)] == [
        "New Orleans → Cat Island",
        "Cat Island → Dauphin Island",
        "Dauphin Island → Port A",
        "Port A → Port St. Joe",
        "Port St. Joe → St. Petersburg",
    ]
    assert "5 passage legs between **6 stops**" in _section(md, 1)
    assert "route shape" not in _section(md, 4)
    assert "Named stops with no leg break" not in md


def test_a_flag_inside_a_harbour_run_appears_in_its_leg_block() -> None:
    inp = _dense_inputs(stops=_SHAKEDOWN_STOPS)
    # waypoint leg 20 is in the New Orleans canals, 250 in the Port St. Joe channel
    md = build_briefing(_with_flags(inp, [_warn("bridge opening", 20), _warn("shoal", 250)]))
    assert "⚠️ bridge opening" in _leg_text(md, 1)
    assert "⚠️ shoal" in _leg_text(md, 5)


def test_stops_that_cannot_be_placed_are_listed_in_section_4() -> None:
    md = build_briefing(_dense_inputs(
        stops=("Atlantis", "Key West", "Port A, Florida (United States)"),
    ))
    note = next(ln for ln in _section(md, 4).splitlines() if "no leg break" in ln)
    assert "Atlantis (not on the arrival list)" in note
    assert re.search(r"Key West \(route passes \d+ NM off\)", note)
    assert "Port A" not in note


def test_section_8_counts_the_day_sails() -> None:
    sec8 = _section(build_briefing(_dense_inputs(stops=_SHAKEDOWN_STOPS)), 8)
    assert "This is a **5-stop cruise**" in sec8
    assert "**Longest leg:** Port St. Joe → St. Petersburg (225 NM" in sec8
    assert re.search(r"- [0-4] of 5 legs are day-sails \(< 12 h underway\)", sec8)


# ---------------------------------------------------------------------------
# ActiveCaptain bridges and hazards print in their own leg block (RT-F-23)
# ---------------------------------------------------------------------------


def _bridge(name: str, wp: int, *, closed_ft: float = 10.0) -> RoutePoi:
    nav = NavigationInfo(bridge_closed_height_ft=closed_ft)
    return RoutePoi(
        poi=BridgeInfo(name=name, navigation=nav), distance_nm=0.1, nearest_wp_index=wp,
    )


def _hazard(name: str, wp: int, *, off_nm: float = 0.5) -> RoutePoi:
    return RoutePoi(poi=HazardInfo(name=name), distance_nm=off_nm, nearest_wp_index=wp)


def _legs_naming(md: str, name: str) -> list[int]:
    """The section 4 leg numbers whose block names this, one entry per line."""
    return [
        number
        for number in range(1, len(_headings(md)) + 1)
        for line in _leg_text(md, number).splitlines()
        if name in line
    ]


# _STOPS_PATTERN cuts the route at waypoints 4, 8 and 11; its ends are 0 and 15.
# A waypoint at a cut belongs to the leg that arrives there.
@pytest.mark.parametrize(
    ("waypoint", "leg"),
    [(0, 1), (2, 1), (4, 1), (5, 2), (8, 2), (9, 3), (11, 3), (12, 4), (15, 4)],
)
def test_bridge_and_hazard_print_only_in_the_leg_holding_their_waypoint(
    tmp_path: Path, waypoint: int, leg: int,
) -> None:
    pois = (_bridge("Low Span", waypoint), _hazard("Old Wreck", waypoint))
    md = build_briefing(replace(_stops_inputs(tmp_path), activecaptain_pois=pois))
    assert len(_headings(md)) == 4
    assert _legs_naming(md, "Low Span") == [leg]
    assert _legs_naming(md, "Old Wreck") == [leg]


def test_leg_blocks_share_out_the_bridges_and_hazards(tmp_path: Path) -> None:
    pois = (
        _bridge("Alpha Span", 1), _hazard("Bravo Rock", 4), _bridge("Charlie Span", 6),
        _hazard("Delta Reef", 6), _hazard("Echo Piles", 13),
        _bridge("Tall Span", 6, closed_ft=500.0), _hazard("Far Shoal", 6, off_nm=2.0),
    )
    md = build_briefing(replace(_stops_inputs(tmp_path), activecaptain_pois=pois))
    listed = {
        number: [
            rp.poi.name for rp in pois if rp.poi.name in _leg_text(md, number)
        ]
        for number in range(1, 5)
    }
    assert listed == {
        1: ["Alpha Span", "Bravo Rock"],
        2: ["Charlie Span", "Delta Reef"],
        3: [],
        4: ["Echo Piles"],
    }
    # section 5c still covers the whole route, the clearing bridge and far hazard included
    assert all(rp.poi.name in _section(md, 5) for rp in pois)


def test_near_route_waypoint_indices_place_pois_in_their_legs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """RoutePoi.nearest_wp_index indexes the route waypoints near_route is given."""
    inp = _stops_inputs(tmp_path)
    waypoints = inp.plan.route.waypoints
    marks = [
        HazardInfo(marker_id=n, name=name, lat=waypoints[i].lat, lon=waypoints[i].lon + 0.002)
        for n, (name, i) in enumerate((("Foxtrot Ledge", 2), ("Golf Ledge", 10)), start=1)
    ]
    client = ActiveCaptainClient(cache_dir=tmp_path / "cache", api_key="unused")
    monkeypatch.setattr(client, "ensure_tiles", lambda *_: [tmp_path / "tile.db"])
    monkeypatch.setattr("passage_planner.activecaptain.client.query_bbox", lambda *_: marks)
    pois = tuple(client.near_route([(w.lat, w.lon) for w in waypoints]))
    assert {rp.poi.name: rp.nearest_wp_index for rp in pois} == {
        "Foxtrot Ledge": 2, "Golf Ledge": 10,
    }
    md = build_briefing(replace(inp, activecaptain_pois=pois))
    assert _legs_naming(md, "Foxtrot Ledge") == [1]
    assert _legs_naming(md, "Golf Ledge") == [3]


def test_dense_route_with_named_stops_lists_each_hazard_once() -> None:
    inp = _dense_inputs(stops=_SHAKEDOWN_STOPS)
    segments = inp.plan.route.plan_stops(load_places(), _SHAKEDOWN_STOPS).segments
    ends = [s.legs[-1].index + 1 for s in segments]  # last waypoint of each passage leg
    pois = tuple(_hazard(f"Mark {i:03d}.", i) for i in sorted({0, 20, 250, *ends}))
    md = build_briefing(replace(inp, activecaptain_pois=pois))
    for rp in pois:
        i = rp.nearest_wp_index
        expected = next(n for n, end in enumerate(ends, start=1) if i <= end)
        assert _legs_naming(md, rp.poi.name) == [expected], rp.poi.name


def _shallow(name: str, charted_ft: float | None, marginal: bool = False) -> WaypointHydro:
    charted = None if charted_ft is None else ChartedDepth(charted_ft, "MLLW", "test", False)
    return WaypointHydro(
        name=name, lat=30.0, lon=-90.0, eta=DEPART, leg_index=0, station=None,
        tide_at_eta_ft=0.0, extremes=(), charted=charted, ocean_depth_ft=None,
        deep_water=False, required_charted_ft=10.0, required_keeldown_ft=10.0,
        gate_window=None, marginal=marginal,
    )


def test_leg_block_counts_shallow_waypoints_past_the_first_few() -> None:
    lines = _leg_depth_lines(
        [_shallow(f"M{i}", None) for i in range(60)]
        + [_shallow(f"T{i}", 11.0 + i * 0.1) for i in range(6)]
        + [_shallow("BAD", 7.0, marginal=True)]
    )
    assert lines[0] == "⚠️ BAD: marginal (7 ft charted, -3.0 ft clearance)"
    assert lines[1].startswith("⚠️ T0: under 2 ft margin (11 ft charted")
    assert lines[4] == "⚠️ 3 more shallow waypoints on this leg — see section 5"
    assert lines[5] == "⚠️ Charted depth needed at 60 waypoints: M0, M1, M2, M3, … see section 5"
    assert len(lines) == 6
