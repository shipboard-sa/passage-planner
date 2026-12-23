"""Assemble a passage briefing (Markdown) from the analysis, on the phase
structure of the owner's Departure/Arrival SOP.

Purpose: Build the 9-section passage briefing Markdown (executive summary,
    assumptions, weather, leg-by-leg plan, depth/clearance, arrival dossier,
    logistics, watch plan, float plan) from BriefingInputs.
Version: v15 (2026-12-04) - jerry-can diesel printed as range extension only in
    sections 1, 2 and 7a (TODO-159).
    v14 (2026-12-03) - distance from land (TODO-046b): section 5g (time more
    than 12 NM off, track not in OSM sea water), a "From land" line in each
    section 4 leg block, and a section 1 caution for off-sea track between the
    route ends.
    v13 (2026-12-03) - a section 4 leg block lists only the restricted
    areas with an anchoring or entry limit, each name and limit once, and counts
    the rest, which section 5e lists in full (TODO-106).
    v12 (2026-12-02) - section 3e: the broken OPC surface analysis link
    replaced, tropics analysis added, and the links print without fetched grids.
    v11 (2026-12-02) - a section 4 leg block lists only the ActiveCaptain
    bridges and hazards whose nearest route waypoint is on that leg, each in one
    block (RT-F-23).
    v10 (2026-12-02) - section 4's passage legs hold every waypoint leg, so
    its distance, fuel and water figures match the analysis totals (RT-F-22);
    named stops (BriefingInputs.stops) set the breaks; a leg block counts shallow
    waypoints past the first few; section 8 counts the day-sail legs.
    v9 (2026-12-02) - every leg reference outside section 4's blocks
    (section 1 hazard and fleet lines, 3c biggest split, 5e Legs column) names
    section 4 passage legs instead of waypoint-leg indices (RT-F-21); section 1
    says a repeated hazard once; a leg block lists warnings first and counts the
    flags it leaves out.
    v8 (2026-12-02) - restored what the leg-centric redesign stopped
    rendering (RT-F-18): section 5 (depth/tide, 5c bridges and hazards, 5d
    navigational warnings, 5e restricted areas, 5f tidal currents); fuel,
    water, maintenance and comms are section 7 again, with any supplied
    logistics not tied to a leg and every coverage gap; leg blocks show the
    current in SOG, the fleet flags and the research quote lines.
    v7 (2026-12-02) - ActiveCaptain transient-dockage list back in the
    briefing, after the diesel table (RT-F-17).
    v6 (2026-12-02) - ActiveCaptain diesel table: one line per row,
    price shown with its currency and unit; the transient-dockage list drops
    only the marinas that table shows (RT-F-16).
    v5 (2026-09-22) - a new grouped executive-summary line for
    BUDDY_BELOW_TARGET (a buddy boat's own real polar falling below the
    fleet target, see analysis.py/boat_lookup.py). v4: trimmed all sections' rendered text to terse
    facts/limitation callouts, no commentary; wired comms Calendar-check
    arrival date through; section 4's speed column is now labeled SOG kn
    with a Current column (weather-routing step 2 - the value already
    includes the current correction, see analysis.py); section 3d, the
    optional Chris Parker professional forecast (weather-routing step 6) -
    renders only when BriefingInputs.parker_text is set, no PENDING block
    when absent (see chris_parker.py's module docstring for why).
Scope: PRODUCTION - core output of passage-planner; called by service.py
    (CLI and web) and converted by export.write_briefing().
Architecture: Sections the tool can fully compute are populated from the
    passage analysis. Sections that depend on data feeds not yet wired (NHC
    tropical, ENC depth, the CIQ portals, the maintenance DB) render a clear
    **PENDING** block naming what is needed, and accept hand-supplied
    Markdown via :class:`BriefingInputs` so the document is complete now.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .activecaptain.model import BridgeInfo, HazardInfo, MarinaInfo, RoutePoi
from .analysis import (
    BELOW_FLEET_TARGET,
    BUDDY_BELOW_TARGET,
    MULTIHULL_UPWIND,
    Flag,
    LegAnalysis,
    PassageAnalysis,
    SailMode,
    Severity,
)
from .arrival import ArrivalPlace, load_places
from .chris_parker import compare_with_model, render_parker_markdown
from .chris_parker import parse as parse_parker
from .ciq import render_dossier
from .clock import Clock
from .comms import CommsConfig, render_comms
from .config import VesselConfig
from .consular import ConsularReport, render_consular_markdown
from .errors import RoutingError
from .geo import initial_bearing_deg
from .hydro.landdist import LandRun, OffshoreStretch, RouteLandReport
from .hydro.model import CurrentWindow, HydroReport, WaypointHydro
from .hydro.restricted import DatasetInfo as RestrictedInfo
from .hydro.restricted import RouteCrossing, Site, attribution_short
from .logistics import _split_sections as _split_logistics_sections
from .logistics import coverage_gaps, strip_template_preamble
from .notices import NoticeReport, render_notices_markdown
from .ops import DueStatus as MaintenanceDue
from .ops import MaintenanceItem, MaintenanceReport
from .papers.model import DocFinding, PapersReport
from .passage import PassagePlan, TimedLeg
from .route import PassageSegment, StopPlan, Waypoint
from .weather.compare import ForecastComparison, render_confidence_markdown
from .weather.model import FrontalAnalysis, RouteForecast, SynopticGrid
from .weather.tropical import TropicalOutlook, render_tropical_markdown

TOOL_TAG = "passage-planner"

MARITIME_DISCLAIMER = (
    "CRITICAL NOTICE: This analysis is a preliminary planning draft generated using AI "
    "modeling and crowd-sourced data. It does not replace official hydrographic office "
    "publications, active local Notice to Mariners, localized ECDIS/Garmin MFD mapping, or "
    "the final on-the-water discretion of the Master."
)


@dataclass(frozen=True, slots=True)
class BriefingInputs:
    vessel: VesselConfig
    plan: PassagePlan
    analysis: PassageAnalysis
    forecast: RouteForecast

    crew: tuple[str, ...] = ("Skipper", "Mate")
    watch_hours: float = 6.0
    destination_country: str | None = None

    hydro: HydroReport | None = None
    notices: NoticeReport | None = None
    notices_markdown: str | None = None
    consular: ConsularReport | None = None
    maintenance: MaintenanceReport | None = None
    papers: PapersReport | None = None
    forecast_comparison: ForecastComparison | None = None
    ciq_markdown: str | None = None
    logistics_markdown: str | None = None
    comms_config: CommsConfig | None = None
    tropical: TropicalOutlook | None = None
    tropical_markdown: str | None = None
    float_plan_recipient: str = "Patti"
    generated_at: datetime | None = None
    forecast_models_note: str | None = None
    clock: Clock | None = None
    parker_text: str | None = None
    parker_note: str | None = None   # issue time / "stale, not used" line for section 3d
    activecaptain_pois: tuple[RoutePoi, ...] = ()
    tidal_currents: tuple[CurrentWindow, ...] = ()
    restricted_crossings: tuple[RouteCrossing, ...] = ()
    restricted_info: RestrictedInfo | None = None
    synoptic_grids: tuple[SynopticGrid, ...] = ()
    frontal_analyses: tuple[FrontalAnalysis, ...] = ()
    coastline_polys: list[list[tuple[float, float]]] | None = None
    stops: tuple[str, ...] = ()  # named stops; empty = take them from the route shape
    land: RouteLandReport | None = None  # distance from land along the route


# ---------------------------------------------------------------------------
# small format helpers
# ---------------------------------------------------------------------------

_DEFAULT_CLOCK = Clock()
# Flag kinds shown once in the executive summary (and per leg in the Flags column)
# instead of again as a caution and a leg call-out.
_GROUPED_FLAG_KINDS = frozenset({BELOW_FLEET_TARGET, MULTIHULL_UPWIND, BUDDY_BELOW_TARGET})
# Flags a section 4 leg block prints; it counts the rest, which section 1 lists.
_MAX_LEG_FLAGS = 4
# Waypoints a leg block names per depth problem; section 5 lists them all.
_MAX_LEG_DEPTHS = 4
# A passage leg shorter than this under way is counted as a day-sail in section 8.
_DAY_SAIL_H = 12.0


def _clk(inp: BriefingInputs) -> Clock:
    return inp.clock or _DEFAULT_CLOCK


def _hm(hours: float) -> str:
    h = int(hours)
    m = round((hours - h) * 60)
    if m == 60:
        h, m = h + 1, 0
    return f"{h} h {m:02d} m"


def _compass(deg: float) -> str:
    pts = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
           "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]
    return pts[int((deg % 360) / 22.5 + 0.5) % 16]


# ---------------------------------------------------------------------------
# sections
# ---------------------------------------------------------------------------


def _header(inp: BriefingInputs) -> str:
    a = inp.analysis
    gen = inp.generated_at or datetime.now(inp.plan.depart.tzinfo)
    wp0 = inp.plan.route.waypoints[0]
    lines = [
        f"# Passage Briefing — {a.route_name}",
        "",
        f"*Generated {_clk(inp).label(gen, wp0.lat, wp0.lon)} by {TOOL_TAG} v{_version()} · "
        f"{a.iterations} analysis iteration(s)*",
        "",
        "*All times are local to the position they describe.*",
    ]
    if a.polar_provisional:
        lines += [
            "",
            "> **PROVISIONAL POLAR** — hand-built, not measured. Sail-leg timings: "
            "wide-band. Motoring: firm.",
        ]
    return "\n".join(lines)


def _number_ranges(numbers: list[int]) -> str:
    """Ascending numbers, runs of three or more written as a range: ``1–3, 5, 6``."""
    runs: list[list[int]] = []
    for n in numbers:
        if runs and n == runs[-1][-1] + 1:
            runs[-1].append(n)
        else:
            runs.append([n])
    return ", ".join(
        f"{r[0]}–{r[-1]}" if len(r) > 2 else ", ".join(str(n) for n in r) for r in runs
    )


def _leg_ref(
    segments: list[PassageSegment], leg_indices: Iterable[int], *, word: bool = True,
) -> str:
    """Which of section 4's passage legs hold these waypoint legs, e.g.
    ``Legs 1–3, 5``. ``word=False`` drops the leading "Leg(s)", for a column
    already headed Legs.
    """
    owner = {lg.index: s.index + 1 for s in segments for lg in s.legs}
    numbers = sorted({owner[i] for i in leg_indices})
    if not word:
        return _number_ranges(numbers)
    return ("Leg " if len(numbers) == 1 else "Legs ") + _number_ranges(numbers)


def _hazard_lines(
    segments: list[PassageSegment], hazards: list[Flag], mark: str = "",
) -> list[str]:
    """Section 1 bullets: each distinct hazard once, with every place it applies."""
    legs_by_text: dict[str, list[int]] = {}
    for h in hazards:
        legs = legs_by_text.setdefault(h.text, [])
        if h.leg_index is not None:
            legs.append(h.leg_index)
    return [
        f"- {mark}{text}" + (f" ({_leg_ref(segments, legs)})" if legs else "")
        for text, legs in legs_by_text.items()
    ]


def _executive(inp: BriefingInputs) -> str:
    a = inp.analysis
    v = inp.vessel
    wps = inp.plan.route.waypoints
    dep = _clk(inp).label(a.depart, wps[0].lat, wps[0].lon)
    eta = _clk(inp).label(a.eta, wps[-1].lat, wps[-1].lon)
    segments = _segments(inp)
    hazards_warn = [h for h in a.hazards if h.severity is Severity.WARNING]
    hazards_caution = [h for h in a.hazards if h.severity is Severity.CAUTION]
    slow = [h for h in hazards_caution if h.kind == BELOW_FLEET_TARGET]
    upwind_multi = [h for h in hazards_caution if h.kind == MULTIHULL_UPWIND]
    buddy_slow = [h for h in hazards_caution if h.kind == BUDDY_BELOW_TARGET]
    hazards_caution = [h for h in hazards_caution if h.kind not in _GROUPED_FLAG_KINDS]

    def where(flags: list[Flag]) -> str:
        return _leg_ref(segments, [f.leg_index for f in flags if f.leg_index is not None])

    days = a.duration_h / 24.0
    lines = [
        "## 1. Executive Voyage Briefing",
        "",
        f"- **Route:** {a.route_name} — **{a.total_nm:.0f} NM**, "
        f"{len(segments)} passage legs between **{len(segments) + 1} stops** "
        f"(~{days:.0f} days island-hopping)",
        f"- **Depart:** {dep}  →  **ETA:** {eta}  "
        f"(**{_hm(a.duration_h)}**, avg {a.total_nm / max(a.duration_h, 0.1):.1f} kn)",
        f"- **Under sail:** {a.sail_nm:.0f} NM ({a.sailing_fraction * 100:.0f}%) · "
        f"**under power:** {a.motor_nm + a.motorsail_nm:.0f} NM "
        f"({a.under_power_fraction * 100:.0f}%)",
        f"- **Fuel:** projected **{a.total_fuel_gal:.0f} gal** of "
        f"{a.usable_fuel_gal:.0f} usable (reserve {v.propulsion.fuel_reserve_frac * 100:.0f}% "
        f"held back) — margin **{a.fuel_margin_gal:.0f} gal**"
        + ("  ⚠️ **SHORTFALL**" if a.fuel_shortfall else "")
        + (
            f" · jerry cans +{v.propulsion.jerry_can_gal:.0f} gal, range extension only"
            if v.propulsion.jerry_can_gal else ""
        ),
    ]

    # Forecast horizon note
    forecast_days = min(7, days)
    lines.append(
        f"- **Weather:** model forecast covers first ~{forecast_days:.0f} days; "
        "beyond that, check forecasts at each stop before the next leg."
    )

    lines.append("")
    if hazards_warn:
        lines.append("**Critical hazards:**")
        lines += _hazard_lines(segments, hazards_warn, "⚠️ ")
    else:
        lines.append("**Critical hazards:** none flagged against the current forecast.")
    off_sea = _off_sea_en_route(inp)
    if hazards_caution or slow or upwind_multi or buddy_slow or off_sea:
        lines.append("")
        lines.append("**Cautions:**")
        if off_sea:
            places = "place" if len(off_sea) == 1 else "places"
            lines.append(
                f"- ⚠️ Track leaves OpenStreetMap sea water in {len(off_sea)} {places} between "
                f"the route ends ({_leg_ref(segments, _run_legs(off_sea))}) — land or inland "
                "water, see section 5g."
            )
        lines += _hazard_lines(segments, hazards_caution)
        if slow:
            target = inp.vessel.performance.fleet_target_avg_kn
            lines.append(
                f"- {len(slow)} of {len(a.legs)} waypoint legs below {target:.1f} kn fleet "
                f"target ({where(slow)}) — engine time needed to hold it."
            )
        if upwind_multi:
            boats = ", ".join(sorted({b.name for b in v.buddy_boats if b.is_multihull}))
            lines.append(
                f"- Upwind legs with multihull in company ({boats}), "
                f"{where(upwind_multi)} — expect her to fall off or motor; "
                "plan fleet pace/fuel accordingly."
            )
        if buddy_slow:
            lines.append(
                f"- {len(buddy_slow)} waypoint leg(s) where a buddy boat's own polar falls "
                f"below the fleet target ({where(buddy_slow)})."
            )
    lines += [
        "",
        "**Go/no-go:** manual call. Confirm NWS Offshore/Coastal Waters text forecast and "
        "NHC Tropical Weather Outlook agree with the model picture below.",
    ]
    return "\n".join(lines)


def _assumptions(inp: BriefingInputs) -> str:
    v = inp.vessel
    d, ad, pr, pf, th, wa = (
        v.draft, v.air_draft, v.propulsion, v.performance, v.safety.thresholds,
        v.safety.watch_alert,
    )
    lines = [
        "## 2. Vessel & Planning Assumptions",
        "",
        "| Item | Value |",
        "|---|---|",
        f"| Vessel | {v.name} — {v.model} ({v.year}), {v.rig} |",
        f"| Planning draft | {d.planning_ft:.1f} ft + {d.ukc_margin_ft:.1f} ft UKC → "
        f"need **{d.required_charted_ft:.1f} ft** charted + tide |",
        f"| Air draft | {ad.planning_ft:.0f} ft + {ad.clearance_buffer_ft:.0f} ft buffer → "
        f"need **{ad.required_clearance_ft:.0f} ft** clearance (no fixed-bridge ICW) |",
        f"| Engine | {pr.engine} — cruise {pr.cruise.speed_kn:.1f} kn @ "
        f"{pr.cruise.burn_gph:.2f} gph (motorsail {pr.cruise.motorsail_burn_gph:.2f} gph) |",
        f"| Fuel | {pr.fuel_capacity_gal:.0f} gal capacity, {pr.usable_fuel_gal:.0f} usable"
        + (
            f"; +{pr.jerry_can_gal:.0f} gal in jerry cans, range extension only"
            if pr.jerry_can_gal else ""
        )
        + " |",
        f"| Polar | `{pf.polar_source}` mode → actually used `{inp.analysis.polar_source}`"
        + ("  *(PROVISIONAL)*" if inp.analysis.polar_provisional else "") + " |",
        f"| Sail/motor rule | sail to {pf.light_air_speed_kn:.1f} kn, motor below; "
        f"hold {pf.fleet_target_avg_kn:.1f} kn fleet average with the engine |",
        "",
        "**Watch-standing limits (from the SOP — wake the captain):**",
        "",
        f"- Sustained wind over **{th.wind_sustained_max_kn:.0f} kn** or gusts over "
        f"**{th.wind_gust_max_kn:.0f} kn**; forecast seas over **{th.wave_hs_max_m:.1f} m**",
        f"- Wind speed change of **±{wa.wind_speed_change_kn:.0f} kn** or a persistent "
        f"shift of **{wa.wind_dir_shift_deg:.0f}°**",
        f"- Barometric drop of **{wa.pressure_drop_mb_3h:.0f} mb in 3 h**",
        f"- Any CPA under **{wa.hazard_cpa_nm:.1f} NM** without a VHF-coordinated passing plan",
        f"- Reef above **{pf.reef_heel_deg:.0f}° heel** or ahead of any expected squall",
    ]
    if v.buddy_boats:
        lines += ["", "**Fleet (joint planning):**", ""]
        for b in v.buddy_boats:
            tele = "live data" if b.telemetry else "no live data"
            if b.keel_up_known:
                draft = (
                    f"draws {b.draft_up_ft:.0f} ft for arrival, departure and anchoring "
                    f"(keel up); {b.draft_ft:.0f} ft keel down is for open water only"
                )
            elif b.lifting_keel:
                draft = f"draft {b.draft_ft:.0f} ft keel-down (lifting keel, up-draft TBD)"
            else:
                draft = f"draft {b.draft_ft:.0f} ft"
            kind = f" ({b.description})" if b.make or b.model or b.is_multihull else ""
            size = ", ".join(
                x for x in (
                    f"{b.loa_ft:.0f} ft LOA" if b.loa_ft else "",
                    f"beam {b.beam_ft:.0f} ft" if b.beam_ft else "",
                ) if x
            )
            lines.append(
                f"- **{b.name}**{kind} — {draft}, air draft {b.air_draft_ft:.0f} ft"
                + (f", {size}" if size else "")
                + f" ({tele})"
                + (f". {b.notes}" if b.notes else "")
            )
        if v.fleet_has_lifting_keel and all(
            b.keel_up_known for b in v.buddy_boats if b.lifting_keel
        ):
            draft_note = (
                f"draft **{v.fleet_draft_min_ft:.0f} ft** for arrival, departure and "
                "anchoring (lifting keels up; the keel-down draft matters at sea only)"
            )
        else:
            draft_note = f"draft **{v.fleet_draft_ft:.0f} ft**"
        lines.append(
            f"- **Fleet planning figures:** {draft_note}, "
            f"air draft **{v.fleet_air_draft_ft:.0f} ft** — governs shared anchorages, "
            f"channels, bridges (§5). Routing analysis below is {v.name} only; buddy "
            "polars differ."
        )
    return "\n".join(lines)


def _weather(inp: BriefingInputs) -> str:
    fc = inp.forecast
    winds = [p.wind_speed_kn for p in fc.points if p.wind_speed_kn is not None]
    gusts = [p.wind_gust_kn for p in fc.points if p.wind_gust_kn is not None]
    hs = [p.wave_hs_m for p in fc.points if p.wave_hs_m is not None]
    press = [p.pressure_hpa for p in fc.points if p.pressure_hpa is not None]
    dirs = [p.wind_from_deg for p in fc.points if p.wind_from_deg is not None]

    lines = ["## 3. Weather Picture", "", "### 3a. Tropical outlook", ""]
    if inp.tropical is not None:
        lines.append(render_tropical_markdown(inp.tropical))
    elif inp.tropical_markdown:
        lines.append(inp.tropical_markdown.strip())
    else:
        lines.append(
            "> **PENDING** — NHC feed not supplied. Check the NHC Tropical Weather Outlook "
            "and 5-day graphical outlook (nhc.noaa.gov). Hurricane season (Jun–Nov): not "
            "clear if an Invest or named system's cone touches route corridor + 200 NM / "
            "96 h."
        )

    lines += ["", "### 3b. Model summary (along the route)", ""]
    if winds:
        lines.append(
            f"- **Wind:** {min(winds):.0f}–{max(winds):.0f} kn"
            + (f", gusts to {max(gusts):.0f} kn" if gusts else "")
            + (f", generally from the {_compass(_avg_dir(dirs))}" if dirs else "")
        )
    if hs:
        lines.append(f"- **Seas:** Hs {min(hs):.1f}–{max(hs):.1f} m")
    if len(press) >= 2:
        trend = press[-1] - press[0]
        if trend > 0.5:
            note = f"rising {trend:+.0f} hPa"
        elif trend < -0.5:
            note = f"falling {trend:+.0f} hPa"
        else:
            note = "steady"
        lines.append(
            f"- **Pressure:** {press[0]:.0f} → {press[-1]:.0f} hPa over the passage ({note})"
        )
    lines.append(
        f"- **Source:** {inp.forecast_models_note or _models_note(inp, fc)} "
        "`[Primary model via Open-Meteo]`"
    )
    lines += ["", "### 3c. Forecast confidence", ""]
    if inp.forecast_comparison is not None:
        worst = inp.forecast_comparison.worst_leg
        split_at = (
            _leg_ref(_segments(inp), [worst.leg_index])
            if worst is not None else None
        )
        lines.append(render_confidence_markdown(inp.forecast_comparison, split_at))
    elif inp.forecast_models_note:
        lines.append("See the model note above for the multi-model comparison.")
    else:
        lines.append(
            "> **PENDING** — run with `--compare` for ECMWF-vs-GFS divergence. Single-model: "
            "no spread estimate."
        )
    # No section, not a PENDING block, when nothing was pasted — this input is
    # optional and normally absent (the owner is not subscribed most of the time),
    # not a wired-but-missing feed. See chris_parker.py's module docstring.
    if inp.parker_text:
        parker = parse_parker(inp.parker_text)
        comparison = compare_with_model(parker, inp.analysis)
        lines += ["", "### 3d. Professional forecast", "",
                   render_parker_markdown(parker, comparison)]
        if inp.parker_note:
            lines += ["", f"*{inp.parker_note}*"]
    elif inp.parker_note:
        lines += ["", "### 3d. Professional forecast", "", f"*{inp.parker_note}*"]

    lines += _synoptic_charts(inp)
    return "\n".join(lines)


_OPC_ATLANTIC_CHART = "https://ocean.weather.gov/A_sfc_full_ocean_color.png"
_OPC_TROPICS_CHART = "https://ocean.weather.gov/UA/Atl_Tropics.gif"


def _synoptic_charts(inp: BriefingInputs) -> list[str]:
    """Section 3e: links to current charts. They need no fetched data, so they always print."""
    bbox = inp.plan.route.bounding_box(margin_deg=0.5)
    min_lat, min_lon, max_lat, max_lon = bbox
    center_lat = (min_lat + max_lat) / 2
    center_lon = (min_lon + max_lon) / 2

    lines = [
        "", "### 3e. Synoptic charts", "",
        "*Current charts (open for the latest issue):*",
        "",
        f"- [OPC Atlantic surface analysis]({_OPC_ATLANTIC_CHART})",
        f"- [OPC tropical Atlantic and Caribbean analysis]({_OPC_TROPICS_CHART})",
        f"- [Windy.com — route corridor]"
        f"(https://www.windy.com/{center_lat:.1f}/{center_lon:.1f}?wind,"
        f"{center_lat:.1f},{center_lon:.1f},7)",
    ]
    return lines


# ---------------------------------------------------------------------------
# leg-centric briefing
# ---------------------------------------------------------------------------


def _places() -> list[ArrivalPlace]:
    """The arrival places DB, or nothing if it cannot be read (waypoint names are kept)."""
    try:
        return list(load_places())
    except RoutingError:
        return []


def _stop_plan(inp: BriefingInputs) -> StopPlan:
    """The passage legs every section refers to, named from the arrival places DB."""
    return inp.plan.route.plan_stops(_places(), inp.stops)


def _segments(inp: BriefingInputs) -> list[PassageSegment]:
    return list(_stop_plan(inp).segments)


def _port_sections(inp: BriefingInputs) -> dict[str, str]:
    """The supplied logistics, split into its ``### <port>`` sections."""
    if not inp.logistics_markdown:
        return {}
    return _split_logistics_sections(strip_template_preamble(inp.logistics_markdown))


def _match_logistics_to_stop(
    port_sections: dict[str, str], stop_name: str,
) -> str | None:
    """Find the logistics port heading that best matches *stop_name*."""
    low = stop_name.lower()
    # Pass 1: exact or strong substring match
    for port in port_sections:
        pl = port.lower()
        base = pl.split("(")[0].strip()
        if pl == low or low.startswith(base) or base in low:
            return port
    # Pass 2: best word-overlap match (require >= 60% of stop words)
    def _words(s: str) -> set[str]:
        return set(s.lower().replace(",", " ").replace("(", " ").replace(")", " ").split()) - {""}
    stop_words = _words(stop_name)
    if not stop_words:
        return None
    best_port: str | None = None
    best_score = 0.0
    for port in port_sections:
        overlap = _words(port) & stop_words
        if not overlap:
            continue
        score = len(overlap) / len(stop_words)
        if score > best_score and score >= 0.6:
            best_score = score
            best_port = port
    return best_port


def _seg_weather(
    seg: PassageSegment, forecast: RouteForecast,
) -> list[str]:
    """Weather summary lines for one passage segment from forecast points."""
    leg_indices = {lg.index for lg in seg.legs}
    pts = [p for p in forecast.points if p.leg_index in leg_indices]
    if not pts:
        return []
    winds = [p.wind_speed_kn for p in pts if p.wind_speed_kn is not None]
    gusts = [p.wind_gust_kn for p in pts if p.wind_gust_kn is not None]
    seas = [p.wave_hs_m for p in pts if p.wave_hs_m is not None]
    dirs = [p.wind_from_deg for p in pts if p.wind_from_deg is not None]
    lines: list[str] = []
    if winds:
        avg_dir = _avg_dir(dirs) if dirs else 0
        lo, hi = min(winds), max(winds)
        speed = f"{lo:.0f}–{hi:.0f}" if hi - lo > 2 else f"{lo:.0f}"
        w = f"{speed} kn from {_compass(avg_dir)}"
        if gusts and max(gusts) > hi + 3:
            w += f", gusts {max(gusts):.0f}"
        lines.append(f"Wind {w}")
    if seas:
        lo, hi = min(seas), max(seas)
        s = f"{lo:.1f}–{hi:.1f} m" if hi - lo > 0.2 else f"{lo:.1f} m"
        lines.append(f"Seas {s}")
    return lines


def _leg_depth_lines(problems: list[WaypointHydro]) -> list[str]:
    """Shallow-water waypoints of one passage leg: the tightest ones one to a line,
    the rest counted, and the waypoints still lacking a charted depth."""
    tight = sorted(
        (w for w in problems if w.charted is not None),
        key=lambda w: (not w.marginal, w.clearance_at_eta_ft or 0.0),
    )
    lines: list[str] = []
    for w in tight[:_MAX_LEG_DEPTHS]:
        assert w.charted is not None
        c = w.clearance_at_eta_ft
        lines.append(
            f"⚠️ {w.name}: {'marginal' if w.marginal else 'under 2 ft margin'} "
            f"({w.charted.depth_ft:.0f} ft charted"
            + (f", {c:+.1f} ft clearance" if c is not None else "")
            + ")"
        )
    if len(tight) > _MAX_LEG_DEPTHS:
        lines.append(
            f"⚠️ {len(tight) - _MAX_LEG_DEPTHS} more shallow waypoints on this leg — see section 5"
        )
    missing = [w.name for w in problems if w.charted is None]
    if len(missing) == 1:
        lines.append(f"⚠️ {missing[0]}: charted depth needed")
    elif missing:
        named = ", ".join(missing[:_MAX_LEG_DEPTHS])
        if len(missing) > _MAX_LEG_DEPTHS:
            named += ", … see section 5"
        lines.append(f"⚠️ Charted depth needed at {len(missing)} waypoints: {named}")
    return lines


def _seg_pois(seg: PassageSegment, pois: tuple[RoutePoi, ...]) -> list[RoutePoi]:
    """The ActiveCaptain points of one passage leg: those whose nearest route
    waypoint lies on it. A waypoint where two passage legs meet counts for the
    one that arrives there, so each point is in exactly one leg (RT-F-23)."""
    # nearest_wp_index indexes the route waypoints; waypoint leg i runs i -> i + 1.
    after = seg.legs[0].index if seg.index else -1
    upto = seg.legs[-1].index + 1
    return [rp for rp in pois if after < rp.nearest_wp_index <= upto]


def _restriction_limits(site: Site) -> list[str]:
    """The anchoring and entry limits recorded for a restricted area."""
    limits: list[str] = []
    if site.anchoring_blocking:
        limits.append(f"anchoring {site.anchoring_effective}")
    if site.levels.entry in ("prohibited", "restricted"):
        limits.append(f"entry {site.levels.entry}")
    return limits


def _seg_restricted_lines(
    seg: PassageSegment, crossings: tuple[RouteCrossing, ...],
) -> list[str]:
    """The restricted areas of one passage leg: those with an anchoring or entry
    limit, each name and limit once, then a count of the rest, which section 5e
    lists. An area reaching over several passage legs is in each of their blocks.
    """
    leg_indices = {lg.index for lg in seg.legs}
    limited: dict[str, None] = {}  # an ordered set of printed lines
    others = 0
    for rc in crossings:
        if leg_indices.isdisjoint(rc.leg_indices):
            continue
        limits = _restriction_limits(rc.site)
        if limits:
            limited[f"⛔ {rc.site.name} — {', '.join(limits)}"] = None
        else:
            others += 1
    lines = list(limited)
    if others:
        what = ("other " if lines else "") + ("area" if others == 1 else "areas")
        lines.append(f"{others} {what} with no anchoring or entry limit recorded — see section 5e")
    return lines


def _seg_depth_issues(
    seg: PassageSegment, inp: BriefingInputs,
) -> list[str]:
    """Depth/hazard notes for one segment."""
    lines: list[str] = []
    if inp.hydro is not None:
        # Hydro waypoints don't carry leg_index directly; use waypoint names
        # from the segment's legs to match
        seg_wp_names = set()
        for lg in seg.legs:
            seg_wp_names.add(lg.start.name)
            seg_wp_names.add(lg.end.name)
        problems = [
            w for w in inp.hydro.waypoints
            if w.name in seg_wp_names and not w.deep_water
            and (w.marginal or w.charted is None
                 or (w.clearance_at_eta_ft is not None and w.clearance_at_eta_ft < 2.0))
        ]
        lines += _leg_depth_lines(problems)

    # ActiveCaptain bridges / hazards of this passage leg
    for rp in _seg_pois(seg, inp.activecaptain_pois):
        if isinstance(rp.poi, BridgeInfo):
            b = rp.poi
            nav = b.navigation
            ht = nav.bridge_closed_height_ft
            fleet_clearance = inp.vessel.air_draft.required_clearance_ft
            if ht is not None and ht < fleet_clearance:
                lines.append(
                    f"⚠️ Bridge: {b.name} — {ht:.0f} ft closed "
                    f"({fleet_clearance - ht:.0f} ft short)"
                )
        elif isinstance(rp.poi, HazardInfo):
            h = rp.poi
            if rp.distance_nm < 2.0:
                lines.append(f"Hazard: {h.name} ({rp.distance_nm:.1f} NM)")

    lines += _seg_restricted_lines(seg, inp.restricted_crossings)
    return lines


def _fleet_notes(inp: BriefingInputs, seg_la: list[LegAnalysis]) -> list[str]:
    """The fleet flags of one passage leg, each said once with its waypoint-leg count."""
    def having(kind: str) -> list[Flag]:
        return [f for la in seg_la for f in la.flags if f.kind == kind]

    of = f"of {len(seg_la)} waypoint legs"
    notes: list[str] = []
    slow = having(BELOW_FLEET_TARGET)
    if slow:
        target = inp.vessel.performance.fleet_target_avg_kn
        notes.append(f"sailing below the {target:.1f} kn fleet target on {len(slow)} {of}")
    upwind: dict[str, int] = {}
    for f in having(MULTIHULL_UPWIND):
        upwind[f.text] = upwind.get(f.text, 0) + 1
    notes += [f"{text} ({n} {of})" for text, n in upwind.items()]
    buddy = having(BUDDY_BELOW_TARGET)
    if buddy:
        names = ", ".join(
            b.name for b in inp.vessel.buddy_boats
            if any(f.text.startswith(f"{b.name}'s own polar") for f in buddy)
        )
        notes.append(f"{names}: own polar below the fleet target on {len(buddy)} {of}")
    return notes


def _leg_flags_line(flags: list[Flag]) -> str:
    """The flags of one passage leg: each text once, warnings first, at most
    ``_MAX_LEG_FLAGS`` printed and the rest counted."""
    found: dict[str, bool] = {}  # text -> is a warning
    for f in sorted(flags, key=lambda f: f.severity is not Severity.WARNING):
        if f.kind not in _GROUPED_FLAG_KINDS:
            found.setdefault(f.text, f.severity is Severity.WARNING)
    if not found:
        return ""
    items = list(found.items())
    line = "**Flags:** " + " · ".join(
        ("⚠️ " if warning else "") + text for text, warning in items[:_MAX_LEG_FLAGS]
    )
    left = items[_MAX_LEG_FLAGS:]
    if left:
        warnings = sum(warning for _, warning in left)
        counted = f", {warnings} of them warning{'s' if warnings > 1 else ''}" if warnings else ""
        line += f" · *{len(left)} more not shown{counted} — see section 1*"
    return line


def _leg_block(
    seg: PassageSegment,
    inp: BriefingInputs,
    la_by_idx: dict[int, LegAnalysis],
    tl_by_idx: dict[int, TimedLeg],
    port_sections: dict[str, str],
    *,
    fuel_remaining_gal: float | None = None,
    water_remaining_gal: float | None = None,
    cum_nm: float = 0.0,
    dest_place: ArrivalPlace | None = None,
    prev_country: str | None = None,
) -> str:
    """Render one passage leg as a self-contained block."""
    seg_la = [la_by_idx[lg.index] for lg in seg.legs if lg.index in la_by_idx]
    seg_tl = [tl_by_idx[lg.index] for lg in seg.legs if lg.index in tl_by_idx]

    # Bearing
    brg = initial_bearing_deg(
        seg.from_wp.lat, seg.from_wp.lon, seg.to_wp.lat, seg.to_wp.lon
    )

    # Mode
    sail_nm = sum(la.distance_nm for la in seg_la if la.mode == SailMode.SAIL)
    motor_nm = sum(
        la.distance_nm for la in seg_la if la.mode in (SailMode.MOTOR, SailMode.MOTORSAIL)
    )
    whole = max(seg.total_nm, 0.1)
    if sail_nm >= motor_nm:
        mode = "Sail" if motor_nm == 0 else f"Sail ({sail_nm / whole * 100:.0f}% sail)"
    else:
        mode = "Motor" if sail_nm == 0 else f"Motor ({motor_nm / whole * 100:.0f}% motor)"

    # Speed
    if seg_la:
        total_dist = sum(la.distance_nm for la in seg_la)
        total_time = sum(la.distance_nm / max(la.projected_speed_kn, 0.1) for la in seg_la)
        avg_speed = total_dist / max(total_time, 0.01)
    else:
        avg_speed = 0.0

    # Along-course current already folded into SOG (distance-weighted)
    current = "—"
    if any(la.conditions.current_kn is not None for la in seg_la):
        weighted = sum(la.current_component_kn * la.distance_nm for la in seg_la)
        current = f"{weighted / max(sum(la.distance_nm for la in seg_la), 0.01):+.1f} kn"

    # ETA
    eta_str = "—"
    if seg_tl:
        last_tl = seg_tl[-1]
        eta_str = _clk(inp).label(last_tl.end_eta, seg.to_wp.lat, seg.to_wp.lon)

    # Duration and fuel for this leg
    if seg_la and avg_speed > 0:
        hours = seg.total_nm / avg_speed
        dur_str = _hm(hours)
    else:
        hours = 0.0
        dur_str = "—"

    seg_fuel = sum(la.fuel_gal for la in seg_la)
    seg_motor_h = sum(
        la.duration_h for la in seg_la
        if la.mode in (SailMode.MOTOR, SailMode.MOTORSAIL)
    )

    lines = [
        f"### Leg {seg.index + 1}: {seg.from_name} → {seg.to_name}",
        "",
        f"**{seg.total_nm:.0f} NM** · {brg:03.0f}° · {mode} · SOG {avg_speed:.1f} kn avg "
        f"· current {current} · {dur_str}",
    ]
    if eta_str != "—":
        lines.append(f"**Arrive:** {eta_str}")

    # Fuel and water line
    fuel_parts = []
    if seg_fuel > 0.1:
        fuel_parts.append(f"Fuel this leg: {seg_fuel:.1f} gal ({seg_motor_h:.1f} h engine)")
    if fuel_remaining_gal is not None:
        cap = inp.vessel.propulsion.fuel_capacity_gal
        tank_pct = fuel_remaining_gal / max(cap, 1) * 100
        fuel_parts.append(f"tank {fuel_remaining_gal:.0f} gal ({tank_pct:.0f}%)")
        if fuel_remaining_gal < cap * 0.20:
            fuel_parts.append("⚠️ below 20%")
    if water_remaining_gal is not None:
        crew = max(len(inp.crew), 1)
        water_days = water_remaining_gal / (3.0 * crew)
        fuel_parts.append(f"water {water_remaining_gal:.0f} gal (~{water_days:.0f} days)")
    if fuel_parts:
        lines.append("**Resources:** " + " · ".join(fuel_parts))

    # Cumulative distance
    if cum_nm > 0:
        done = cum_nm / max(inp.analysis.total_nm, 1) * 100
        lines.append(f"**Trip:** {cum_nm:.0f} of {inp.analysis.total_nm:.0f} NM ({done:.0f}%)")

    lines.append("")

    # Border crossing / clearance
    dest_country = dest_place.country if dest_place else None
    if dest_country and dest_country != prev_country:
        if prev_country:
            lines.append(f"🏴 **Leaving {prev_country}** — check out before departing.")
        lines.append(f"🏳️ **Entering {dest_country}**")
        if dest_place and dest_place.kind == "port_of_entry" and dest_place.clearance:
            lines.append(f"- ✅ **Port of entry** — {dest_place.clearance}")
        elif dest_place and dest_place.kind != "port_of_entry":
            lines.append("- ⚠️ **Not a port of entry** — clear in elsewhere first.")
            if dest_place.clearance:
                lines.append(f"- {dest_place.clearance}")
        lines.append("")
    elif dest_place and dest_place.kind == "port_of_entry" and dest_country == prev_country:
        lines.append(f"📋 Port of entry ({dest_country}) — {dest_place.clearance}")
        lines.append("")

    # Weather for this leg
    wx = _seg_weather(seg, inp.forecast)
    if wx:
        lines.append("**Conditions:** " + " · ".join(wx))

    # Flags / hazards from analysis
    flags_line = _leg_flags_line([f for la in seg_la for f in la.flags])
    if flags_line:
        lines.append(flags_line)
    fleet = _fleet_notes(inp, seg_la)
    if fleet:
        lines.append("**Fleet:** " + " · ".join(fleet))
    from_land = _seg_land_line(seg, inp)
    if from_land:
        lines.append(from_land)

    # Land / depth / hazards / restricted areas
    depth_notes = _seg_off_sea_lines(seg, inp) + _seg_depth_issues(seg, inp)
    if depth_notes:
        lines.append("")
        for note in depth_notes:
            lines.append(f"- {note}")

    # Logistics at the destination stop. Quote lines stay: research marks
    # "RESEARCH INCOMPLETE" and "Resolved as" that way.
    port = _match_logistics_to_stop(port_sections, seg.to_name)
    if port is not None and port_sections[port].strip():
        lines.append("")
        lines.append(f"**At {seg.to_name}:**")
        lines += [ln.strip() for ln in port_sections[port].strip().splitlines() if ln.strip()]
    lines.append("")
    return "\n".join(lines)


def _leg_centric_plan(inp: BriefingInputs) -> str:
    """The main passage plan: one block per leg with everything for that leg."""
    a = inp.analysis
    plan = inp.plan
    timed = plan.timed_legs(a.leg_speeds)
    stop_plan = _stop_plan(inp)
    segments = list(stop_plan.segments)

    la_by_idx = {la.leg_index: la for la in a.legs}
    tl_by_idx = {tl.leg.index: tl for tl in timed}
    place_by_name = {p.name: p for p in _places()}  # country / clearance lookup
    port_sections = _port_sections(inp)

    # Count nations crossed
    nations: list[str] = []
    for seg in segments:
        dp = place_by_name.get(seg.to_name)
        if dp and dp.country and (not nations or nations[-1] != dp.country):
            nations.append(dp.country)
    nations_str = ", ".join(dict.fromkeys(nations))  # unique, ordered

    lines = [
        "## 4. Passage Plan — Leg by Leg",
        "",
        f"*{len(segments)} legs between {len(segments) + 1} stops"
        f" across {len(dict.fromkeys(nations))} nations ({nations_str})."
        f" Each leg below includes routing, conditions, resources, clearance, and logistics.*",
        "",
    ]
    if not stop_plan.named and len(segments) > 1:
        lines += [
            "*Leg breaks taken from the route shape (out-and-back tracks, runs of short "
            "waypoint legs); no named stop sets one.*",
            "",
        ]
    if stop_plan.unplaced:
        lines += [f"> ⚠️ Named stops with no leg break: {'; '.join(stop_plan.unplaced)}.", ""]

    # Running totals — start with usable fuel and full water tanks
    fuel_remaining = inp.vessel.propulsion.usable_fuel_gal
    water_remaining = inp.vessel.water.tank_gal if inp.vessel.water is not None else None
    cum_nm = 0.0
    prev_country: str | None = None
    # Identify departure country
    fp = place_by_name.get(segments[0].from_name) if segments else None
    if fp:
        prev_country = fp.country

    for seg in segments:
        # Fuel burn for this segment
        seg_fuel = sum(
            la_by_idx[lg.index].fuel_gal
            for lg in seg.legs if lg.index in la_by_idx
        )
        # Water consumption estimate: 3 gal/person/day while underway
        seg_hours = sum(
            la_by_idx[lg.index].duration_h
            for lg in seg.legs if lg.index in la_by_idx
        )
        crew = max(len(inp.crew), 1)
        seg_water = (seg_hours / 24.0) * 3.0 * crew

        cum_nm += seg.total_nm
        dest_place = place_by_name.get(seg.to_name)

        fuel_remaining -= seg_fuel
        if water_remaining is not None:
            water_remaining -= seg_water

        lines.append(_leg_block(
            seg, inp, la_by_idx, tl_by_idx, port_sections,
            fuel_remaining_gal=fuel_remaining,
            water_remaining_gal=water_remaining,
            cum_nm=cum_nm,
            dest_place=dest_place,
            prev_country=prev_country,
        ))

        if dest_place and dest_place.country:
            prev_country = dest_place.country

    return "\n".join(lines)


def _depth_clearance(inp: BriefingInputs) -> str:
    body = _depth_clearance_hydro(inp) if inp.hydro is not None else _depth_clearance_pending(inp)
    ac_block = _ac_bridges_hazards(inp)
    if ac_block:
        body += "\n\n" + ac_block
    notices = _notices_block(inp)
    if notices:
        body += "\n\n### 5d. Navigational warnings (NGA broadcast / NTM)\n\n" + notices
    restricted = _restricted_areas(inp)
    if restricted:
        body += "\n\n" + restricted
    currents = _tidal_currents(inp)
    if currents:
        body += "\n\n" + currents
    land = _distance_from_land(inp)
    if land:
        body += "\n\n" + land
    return body


# ---------------------------------------------------------------------------
# distance from land (OpenStreetMap)
# ---------------------------------------------------------------------------


def _run_legs(runs: list[LandRun]) -> list[int]:
    return [i for r in runs for i in r.leg_indices]


def _off_sea_en_route(inp: BriefingInputs) -> list[LandRun]:
    """Off-sea runs that are not simply the way out of or into an inland berth."""
    if inp.land is None:
        return []
    return [r for r in inp.land.runs if not (r.at_departure or r.at_arrival)]


def _miles(nm: float) -> str:
    return f"{nm:.1f} NM" if nm < 10 else f"{nm:.0f} NM"


def _farthest(land: RouteLandReport, start_nm: float, end_nm: float) -> str:
    s = land.farthest_between(start_nm, end_nm)
    if s is None or s.fix is None:
        return "—"
    return ("at least " if s.fix.at_least else "") + _miles(s.fix.distance_nm)


def _at_nm(inp: BriefingInputs, nm: float, when: datetime) -> str:
    lat, lon = inp.plan.route.position_at_distance(min(nm, inp.plan.route.total_nm))
    return _clk(inp).label(when, lat, lon)


def _hours(stretches: list[OffshoreStretch]) -> float:
    return sum((s.end_eta - s.start_eta).total_seconds() for s in stretches) / 3600.0


def _seg_land_line(seg: PassageSegment, inp: BriefingInputs) -> str:
    """One passage leg's time more than the limit from land."""
    land = inp.land
    if land is None:
        return ""
    a, b = seg.legs[0].cumulative_start_nm, seg.legs[-1].cumulative_end_nm
    unknown = any(
        s.beyond(land.limit_nm) is None for s in land.samples if a <= s.cumulative_nm <= b
    )
    gap = " · not known for part of this leg" if unknown else ""
    far = land.offshore_between(a, b)
    if not far:
        if unknown:
            return "**From land:** distance not known for part of this leg (section 5g)"
        return f"**From land:** within {land.limit_nm:.0f} NM throughout"
    first = _at_nm(inp, far[0].start_nm, far[0].start_eta)
    last = _at_nm(inp, far[-1].end_nm, far[-1].end_eta)
    when = (
        f", {first} → {last}" if len(far) == 1
        else f" in {len(far)} stretches between {first} and {last}"
    )
    return (
        f"**From land:** more than {land.limit_nm:.0f} NM off for {_hm(_hours(far))}{when}"
        f" · farthest {_farthest(land, a, b)}{gap}"
    )


def _seg_off_sea_lines(seg: PassageSegment, inp: BriefingInputs) -> list[str]:
    if inp.land is None:
        return []
    mine = {lg.index for lg in seg.legs}
    lines: list[str] = []
    for r in inp.land.runs:
        if not mine & set(r.leg_indices):
            continue
        span = f"{_miles(r.length_nm)}, {r.from_name}–{r.to_name}"
        if r.at_departure or r.at_arrival:
            end = "departure" if r.at_departure else "arrival"
            lines.append(
                f"Track not in OSM sea water at {end} ({span}): inland water or land, "
                "not checked"
            )
        else:
            lines.append(
                f"⚠️ Track leaves OSM sea water ({span}, at {r.lat:.4f}, {r.lon:.4f}): "
                "land or inland water — check the chart"
            )
    return lines


def _distance_from_land(inp: BriefingInputs) -> str:
    """Section 5g — time more than the limit from land, and track off the sea."""
    land = inp.land
    if land is None:
        return ""
    segments = _segments(inp)
    limit = f"{land.limit_nm:.0f} NM"
    lines = ["### 5g. Distance from land (OpenStreetMap coastline)", ""]

    if land.offshore:
        far = list(land.offshore)
        track = sum(s.end_nm - s.start_nm for s in far)
        lines += [
            f"More than {limit} from land: **{_hm(_hours(far))}**, {track:.0f} NM of "
            f"{inp.plan.route.total_nm:.0f} NM.",
            "",
            "| Leg | From | Until | Duration | Track | Farthest |",
            "|---|---|---|--:|--:|--:|",
        ]
        for s in far:
            legs = [
                lg.index for lg in inp.plan.route.legs
                if lg.cumulative_end_nm > s.start_nm and lg.cumulative_start_nm < s.end_nm
            ]
            lines.append(
                f"| {_leg_ref(segments, legs, word=False)} "
                f"| {_at_nm(inp, s.start_nm, s.start_eta)} (NM {s.start_nm:.0f}) "
                f"| {_at_nm(inp, s.end_nm, s.end_eta)} (NM {s.end_nm:.0f}) "
                f"| {_hm(_hours([s]))} | {_miles(s.end_nm - s.start_nm)} "
                f"| {_farthest(land, s.start_nm, s.end_nm)} |"
            )
    elif any(s.beyond(land.limit_nm) is None for s in land.samples):
        lines.append(f"No stretch known to be more than {limit} from land.")
    else:
        lines.append(f"The whole route is within {limit} of land.")

    lines += ["", "**Track not in OSM sea water** (land, or a lake, river or canal):", ""]
    if land.runs:
        lines += [
            "| Leg | Route NM | Length | Waypoints | Middle | Where |",
            "|---|--:|--:|---|---|---|",
        ]
        for r in land.runs:
            where = "departure" if r.at_departure else "arrival" if r.at_arrival else "⚠️ en route"
            lines.append(
                f"| {_leg_ref(segments, r.leg_indices, word=False)} "
                f"| {r.start_nm:.1f}–{r.end_nm:.1f} | {_miles(r.length_nm)} "
                f"| {r.from_name} – {r.to_name} | {r.lat:.4f}, {r.lon:.4f} | {where} |"
            )
    else:
        lines.append("None found.")
    if land.short_runs:
        lines += ["", f"{land.short_runs} shorter piece(s) (under 0.05 NM) not listed."]
    if land.unchecked_nm > 0:
        unchecked = _miles(land.unchecked_nm)
        lines += ["", f"{unchecked} of track is outside the data read: not checked."]

    lines += [
        "",
        "*Straight lines between waypoints; times at the planned speeds. Ship's Automation's "
        "offshore watch measures from a coarser coastline (Natural Earth 1:10m) and goes back "
        "to inshore only below 10 NM, so it can switch at other times.*",
        "",
        "*Coastline © OpenStreetMap contributors (ODbL).*",
    ]
    return "\n".join(lines)


def _ac_bridges_hazards(inp: BriefingInputs) -> str:
    if not inp.activecaptain_pois:
        return ""
    bridges = [
        rp for rp in inp.activecaptain_pois
        if isinstance(rp.poi, BridgeInfo)
    ]
    hazards = [
        rp for rp in inp.activecaptain_pois
        if isinstance(rp.poi, HazardInfo)
    ]
    if not bridges and not hazards:
        return ""

    v = inp.vessel
    fleet_clearance = v.air_draft.required_clearance_ft
    lines = ["### 5c. Bridge clearances & hazards (ActiveCaptain)"]

    if bridges:
        lines += [
            "",
            f"Fleet required clearance: **{fleet_clearance:.0f} ft** "
            f"(air draft {v.air_draft.planning_ft:.0f} ft + "
            f"{v.air_draft.clearance_buffer_ft:.0f} ft buffer).",
            "",
            "| Bridge | Closed height | Clears? | Type | Dist (NM) | Notes |",
            "|---|--:|---|---|--:|---|",
        ]
        for rp in bridges:
            b = rp.poi
            assert isinstance(b, BridgeInfo)
            nav = b.navigation
            ht = nav.bridge_closed_height_ft
            if ht is not None:
                ht_str = f"{ht:.0f} ft"
                if ht >= fleet_clearance:
                    clears = f"✅ +{ht - fleet_clearance:.0f} ft"
                else:
                    clears = f"⚠️ **{fleet_clearance - ht:.0f} ft short**"
            else:
                ht_str = "unknown"
                clears = "?"
            btype = nav.bridge_type or "—"
            notes = nav.restriction_notes or nav.navigational_notes or "—"
            if len(notes) > 60:
                notes = notes[:57] + "…"
            lines.append(
                f"| {b.name} | {ht_str} | {clears} | {btype} | {rp.distance_nm:.1f} | {notes} |"
            )

    if hazards:
        lines += ["", "**Hazards near route:**", ""]
        for rp in hazards:
            h = rp.poi
            assert isinstance(h, HazardInfo)
            note = h.navigation.navigational_notes or h.navigation.restriction_notes or ""
            depth = h.navigation.depth_low_water_ft
            parts = [f"**{h.name}** ({rp.distance_nm:.1f} NM)"]
            if depth is not None:
                parts.append(f"depth {depth:.1f} ft")
            if note:
                short = note[:80] + ("…" if len(note) > 80 else "")
                parts.append(short)
            lines.append(f"- {' — '.join(parts)}")

    return "\n".join(lines)


def _notices_block(inp: BriefingInputs) -> str:
    if inp.notices is not None:
        return render_notices_markdown(inp.notices)
    if inp.notices_markdown:
        return inp.notices_markdown.strip()
    return (
        "> **PENDING** — NGA broadcast-warning feed not supplied. Check active NAVAREA IV / "
        "HYDROLANT warnings at msi.nga.mil, and the USCG Local Notice to Mariners for the "
        "district(s) on the route, before departure."
    )


def _restricted_areas(inp: BriefingInputs) -> str:
    """Section 5e — restricted/protected areas along the corridor."""
    crossings = inp.restricted_crossings
    info = inp.restricted_info
    if not crossings and info is None:
        return ""

    lines = ["### 5e. Restricted & protected areas (ProtectedSeas)"]

    if not crossings:
        lines += ["", "No restricted areas intersect this route corridor."]
    else:
        lines += [
            "",
            "| Area | Legs | Transit? | Anchoring | Entry | Confidence | Notes |",
            "|---|---|---|---|---|---|---|",
        ]
        segments = _segments(inp)
        for rc in crossings:
            s = rc.site
            legs_str = _leg_ref(segments, rc.leg_indices, word=False)
            transit = "through" if rc.transiting else "nearby"
            anchor = _restricted_level_cell(s.anchoring_effective, s.confidence)
            entry = _restricted_level_cell(s.levels.entry, s.confidence)
            conf = s.confidence.replace("_", " ")
            summary = _table_cell(s.summary)
            if len(summary) > 80:
                summary = summary[:80] + "…"
            season = ""
            if s.has_window:
                season = f" ({s.effective_from} to {s.effective_to})"
            lines.append(
                f"| {s.name}{season} | {legs_str} | {transit} "
                f"| {anchor} | {entry} | {conf} | {summary} |"
            )

    if info is not None:
        lines += ["", f"*{attribution_short(info)}*"]

    return "\n".join(lines)


def _restricted_level_cell(level: str, confidence: str) -> str:
    """Format a restriction level for display using the tiered wording."""
    if not level or level in ("none", "unknown"):
        return "—"
    if confidence == "text_confirmed" and level in ("prohibited", "restricted"):
        return f"⛔ **{level}**"
    if confidence == "code_only":
        return f"⚠️ {level} (unverified)"
    return level


def _tidal_currents(inp: BriefingInputs) -> str:
    """Section 5f — tidal current predictions at inlets/passes."""
    if not inp.tidal_currents:
        return ""
    lines = [
        "### 5f. Tidal currents at inlets (NOAA CO-OPS)",
        "",
        "| Waypoint ETA | Station | Current at ETA | Next events |",
        "|---|---|---|---|",
    ]
    for cw in inp.tidal_currents:
        stn = (
            f"{cw.station.name} ({cw.station.distance_nm:.0f} NM)"
            + (" ⚠️" if cw.station.is_distant else "")
        )
        state = cw.summary
        events: list[str] = []
        for p in cw.predictions:
            speed = abs(p.velocity_kn)
            label = "slack" if p.type == "slack" else f"{p.type} {speed:.1f} kn"
            events.append(f"{_clk(inp).hhmm(p.time, cw.station.lat, cw.station.lon)} {label}")
        events_str = " → ".join(events) if events else "—"
        # Use the at_arrival time as the ETA label if available
        eta_label = ""
        if cw.at_arrival is not None:
            eta_label = _clk(inp).label(
                cw.at_arrival.time, cw.station.lat, cw.station.lon
            )
        lines.append(f"| {eta_label} | {stn} | **{state}** | {events_str} |")

    lines += [
        "",
        "*Current speeds are surface-bin predictions; actual currents vary with "
        "depth, wind, and river discharge. Plan inlet transits for slack or "
        "fair current where possible.*",
    ]
    return "\n".join(lines)


def _depth_clearance_hydro(inp: BriefingInputs) -> str:
    h = inp.hydro
    assert h is not None
    concern = [w for w in h.waypoints if not w.deep_water]
    deep = [w for w in h.waypoints if w.deep_water and w.ocean_depth_ft is not None]
    # Filter to problems: marginal, failing, or missing charted depth
    problems = [
        w for w in concern
        if w.marginal or w.charted is None
        or (w.clearance_at_eta_ft is not None and w.clearance_at_eta_ft < 2.0)
    ]

    lines = [
        "## 5. Depth, Clearance, Tide & Navigational Notices",
        "",
        f"- **Water needed at a shared stop:** **{h.required_charted_ft:.0f} ft** "
        "charted + height of tide.",
        f"- **Overhead:** **{h.required_clearance_ft:.0f} ft** clearance for any fixed "
        "structure — rules out the fixed-bridge ICW, stay outside.",
    ]
    if deep:
        depths = sorted(w.ocean_depth_ft for w in deep if w.ocean_depth_ft is not None)
        lines.append(
            f"- **{len(deep)} of {len(h.waypoints)} waypoints open water** "
            f"(GEBCO {depths[0]:.0f}–{depths[-1]:.0f} ft)."
        )
    no_pred = [w for w in concern if w.no_prediction]
    if no_pred:
        lines.append(
            f"- **No tide or current prediction here:** {len(no_pred)} waypoint(s) "
            "have no NOAA CO-OPS station in range "
            f"({', '.join(w.name for w in no_pred[:6])}"
            f"{', …' if len(no_pred) > 6 else ''}). No tide height is assumed; "
            "use the plotter or a local tide table."
        )
    clear_count = len(concern) - len(problems)
    if clear_count > 0:
        lines.append(
            f"- {clear_count} shallow-water waypoints clear with adequate margin — not listed."
        )
    if not concern:
        lines.append("")
        lines.append("Every waypoint open water. Nothing to gate on this route.")
        return "\n".join(lines)
    if not problems:
        lines.append("")
        lines.append("All shallow-water waypoints clear with adequate margin.")
        return "\n".join(lines)

    lines += [
        "",
        f"**{len(problems)} waypoint(s) need attention** "
        "(marginal, missing depth, or < 2 ft margin):",
        "",
        "| Waypoint | ETA (local) | Nearest tide stn | Tide @ETA | Charted | Clears? | Tide gate |",
        "|---|---|---|--:|---|---|---|",
    ]
    for w in problems:
        stn = (
            f"{w.station.name} ({w.station.distance_nm:.0f} NM)"
            + ("⚠️" if w.station.is_distant else "")
            if w.station else ("no tide or current prediction here" if w.no_prediction else "—")
        )
        tide = f"{w.tide_at_eta_ft:+.1f} ft" if w.tide_at_eta_ft is not None else "—"
        if w.charted is None:
            charted = "**screenshot needed**"
            clears = "?"
        else:
            charted = f"{w.charted.depth_ft:.1f} ft ({w.charted.source})"
            c = w.clearance_at_eta_ft
            if c is None:
                clears = "?"
            elif c >= 0:
                clears = f"✅ +{c:.1f} ft"
            else:
                clears = f"⚠️ **{-c:.1f} ft short**"
        gate = "—"
        if w.gate_window is not None:
            gate = (
                f"{_clk(inp).hhmm(w.gate_window.start, w.lat, w.lon)}–"
                f"{_clk(inp).hhmm(w.gate_window.end, w.lat, w.lon)} "
                f"(≥{w.gate_window.threshold_ft:.1f} ft tide)"
            )
        elif w.marginal and w.charted is not None:
            need = w.required_charted_ft - w.charted.depth_ft
            gate = f"**needs {need:.1f} ft of tide — no window ±6 h**"
        lines.append(
            f"| {w.name} | {_clk(inp).label(w.eta, w.lat, w.lon)} | {stn} | {tide} "
            f"| {charted} | {clears} | {gate} |"
        )

    missing = h.missing_depth
    if missing:
        lines += [
            "",
            "**Charted depth still needed** for: "
            + ", ".join(w.name for w in missing)
            + " — enter via the web form's Depth check, or `passage-planner "
            "depths-template`, then re-run.",
        ]
    return "\n".join(lines)


def _depth_clearance_pending(inp: BriefingInputs) -> str:
    v = inp.vessel
    wps = inp.plan.route.waypoints
    ukc = v.draft.ukc_margin_ft
    buf = v.air_draft.clearance_buffer_ft

    lines = [
        "## 5. Depth, Clearance, Tide & Navigational Notices",
        "",
        "> **PENDING** — no tide/depth assessment supplied (run with `--tides`). Check "
        "each waypoint/leg by hand on MFD/Navionics against the figures below.",
        "",
        f"- **{v.name}:** need **{v.draft.required_charted_ft:.0f} ft** charted + tide "
        f"(draft {v.draft.planning_ft:.0f} ft + {ukc:.0f} ft UKC); "
        f"**{v.air_draft.required_clearance_ft:.0f} ft** clearance for any fixed "
        "structure — no fixed-bridge ICW, stay outside.",
    ]
    if v.buddy_boats:
        drivers = ", ".join(b.name for b in v.buddy_boats)
        # Arrival, departure and anchoring use the keel-up draft; the keel-down draft
        # only matters in open water. An unknown keel-up draft falls back to keel-down.
        lines.append(
            f"- **Fleet (shared stops govern):** need "
            f"**{v.fleet_draft_min_ft + ukc:.0f} ft** charted + tide and "
            f"**{v.fleet_air_draft_ft + buf:.0f} ft** clearance — driven by {drivers}."
        )
        unknown_boats = [b.name for b in v.buddy_boats if b.lifting_keel and not b.keel_up_known]
        if unknown_boats:
            lines.append(
                f"- **{', '.join(unknown_boats)}:** lifting keel, retracted draft not on "
                "file — keel-down draft used above."
            )
    lines += [
        "- Marginal crossing: compute the tide window where governing draft + tide "
        "clears, time the passage to it.",
    ]
    # List only stop waypoints, not all 400+ micro-waypoints
    segments = _segments(inp)
    stop_wps: list[Waypoint] = [segments[0].from_wp] if segments else []
    for seg in segments:
        stop_wps.append(seg.to_wp)
    if stop_wps:
        lines += [
            "",
            f"**Stop waypoints to verify** ({len(stop_wps)} of {len(wps)}):",
            "",
        ]
        lines += [f"- {w.name} ({w.lat:.4f}, {w.lon:.4f})"
                  + (f" — {w.description}" if w.description else "")
                  for w in stop_wps]
    return "\n".join(lines)


def _arrival_dossier(inp: BriefingInputs) -> str:
    lines = ["## 6. Arrival & Immigration Dossier", ""]
    if inp.ciq_markdown:
        lines.append(inp.ciq_markdown.strip())
        if inp.consular is not None:
            lines += ["", render_consular_markdown(inp.consular).rstrip()]
        return "\n".join(lines)

    countries = [c.strip() for c in (inp.destination_country or "").split(",") if c.strip()]
    if not countries:
        lines.append(
            "> **PENDING** — no destination given. Set `--to \"country\"` (comma-separate "
            "several if the route crosses jurisdictions) or supply `--ciq-file`."
        )
    else:
        lines.append(render_dossier(countries))

    if inp.consular is not None and countries:
        lines += ["", render_consular_markdown(inp.consular).rstrip()]

    restricted_arrival = _restricted_arrival_notes(inp)
    if restricted_arrival:
        lines += ["", restricted_arrival]
    doc_block = _document_readiness(inp)
    if doc_block:
        lines += ["", doc_block]
    return "\n".join(lines)


def _restricted_arrival_notes(inp: BriefingInputs) -> str:
    """Per-place restricted-area callouts for the arrival area."""
    crossings = inp.restricted_crossings
    if not crossings:
        return ""
    last_leg = max(lg.index for lg in inp.plan.route.legs) if inp.plan.route.legs else 0
    arrival_legs = {last_leg, max(last_leg - 1, 0)}
    arrival = [rc for rc in crossings if set(rc.leg_indices) & arrival_legs]
    if not arrival:
        return ""
    lines = ["### Restricted areas near destination", ""]
    for rc in arrival:
        s = rc.site
        limits = _restriction_limits(s)
        flag_str = (" — " + ", ".join(limits)) if limits else ""
        lines.append(f"- **{s.name}**{flag_str}")
        if s.summary:
            text = " ".join(s.summary.split())
            lines.append(f"  - {text[:120]}" + ("…" if len(text) > 120 else ""))
    return "\n".join(lines)


def _document_readiness(inp: BriefingInputs) -> str:
    p = inp.papers
    if p is None:
        return ""
    article = "an" if p.trip[:1] in "aeiou" else "a"
    lines = ["### Document readiness", "", f"*Checked against {article} {p.trip} trip.*", ""]

    def _entry(f: DocFinding) -> list[str]:
        out = [f"- {f.message}"]
        note = f.doc.note if f.doc is not None else ""
        if note:
            out.append(f"  - {note}")
        return out

    if p.blocking:
        lines.append("**⚠️ Blocking — fix before departure:**")
        for f in p.blocking:
            lines += _entry(f)
        lines.append("")
    if p.warnings:
        lines.append("**Check / renew:**")
        for f in p.warnings:
            lines += _entry(f)
        lines.append("")
    ok = p.ok
    if ok:
        lines.append("**On file:** " + " · ".join(
            f.message.split(":", 1)[0].strip() for f in ok
        ))
    lines.append("")
    dated = any(
        f.doc is not None and (f.doc.issued is not None or f.doc.expires is not None)
        for f in p.findings
    )
    if dated:
        lines.append(
            "*Dates from `config/papers.toml`, transcribed from source PDFs. Re-check "
            "before departure.*"
        )
    else:
        lines.append(
            "*Filenames classify docs only — add issue/expiry dates to "
            "`config/papers.toml` to flag lapses.*"
        )
    return "\n".join(lines)


def _unplaced_logistics(inp: BriefingInputs) -> str:
    """Supplied logistics that no leg block in section 4 printed: free text, and any
    port whose name matched no stop (the departure port among them)."""
    assert inp.logistics_markdown is not None
    text = strip_template_preamble(inp.logistics_markdown)
    sections = _port_sections(inp)
    if not sections:
        return text
    placed = {_match_logistics_to_stop(sections, s.to_name) for s in _segments(inp)}
    preamble = re.split(r"^###\s", text, maxsplit=1, flags=re.MULTILINE)[0].strip()
    blocks = [preamble] if preamble else []
    blocks += [f"### {p}\n{body.rstrip()}" for p, body in sections.items() if p not in placed]
    return "\n\n".join(blocks)


def _logistics(inp: BriefingInputs) -> str:
    """Section 7: trip-wide fuel, water, shore logistics, maintenance, comms."""
    a = inp.analysis
    v = inp.vessel
    motor_h = a.motor_h + a.motorsail_h
    lines = [
        "## 7. Logistics & Support Matrix",
        "",
        "### 7a. Fuel (computed)",
        "",
        f"- Engine time: **{_hm(motor_h)}** ({a.motor_nm + a.motorsail_nm:.0f} NM under power)",
        f"- Burn: **{a.total_fuel_gal:.0f} gal** of "
        f"{v.propulsion.fuel_capacity_gal:.0f} gal capacity",
    ]
    if a.fuel_margin_gal < 0.25 * v.propulsion.fuel_capacity_gal:
        lines.append(
            f"- ⚠️ Margin thin ({a.fuel_margin_gal:.0f} gal) — jerry cans and/or fuel stop"
        )
    else:
        lines.append(f"- Margin comfortable ({a.fuel_margin_gal:.0f} gal)")
    if v.propulsion.jerry_can_gal:
        lines.append(
            f"- Range extension: {v.propulsion.jerry_can_gal:.0f} gal in jerry cans, about "
            f"{v.propulsion.jerry_can_range_nm:.0f} NM at cruise — not in the capacity, "
            "usable or margin figures"
        )

    fuel_block = _ac_fuel_stops(inp)
    if fuel_block:
        lines += ["", fuel_block]

    marinas_block = _ac_marinas(inp)
    if marinas_block:
        lines += ["", marinas_block]

    lines += ["", "### 7b. Water, provisioning, dinghy access", ""]
    water = _water_block(inp)
    if water:
        lines += [water, ""]
    if inp.logistics_markdown:
        lines.append("Per-stop logistics print under their leg in section 4.")
        unplaced = _unplaced_logistics(inp)
        if unplaced:
            lines += ["", "**Supplied logistics not tied to a leg:**", "", unplaced]
        gaps = coverage_gaps(inp.logistics_markdown)
        if gaps:
            lines.append("")
            for port, missing in gaps.items():
                shown = ", ".join(missing[:6]) + (" …" if len(missing) > 6 else "")
                lines.append(f"> ⚠️ **{port}** — still to research: {shown}")
    else:
        lines.append(
            "> **PENDING** — per-port shore logistics (groceries, chandlery, fuel/water, "
            "haul-out, dinghy landing, money, contacts) not supplied. Run "
            "`passage-planner logistics-template --ports \"…\"`, fill it, and pass it with "
            "`brief --logistics-file`."
        )

    lines += ["", "### 7c. Preventative maintenance", ""]
    lines.append(_maintenance_block(inp))

    lines += ["", "### 7d. Communications configuration", ""]
    lines.append(_comms_block(inp))
    return "\n".join(lines)


_AC_DIESEL_ROWS = 15


def _ac_diesel_stops(inp: BriefingInputs) -> list[RoutePoi]:
    """The diesel stops that get a row in section 7a-ii, in the order given."""
    return [
        rp for rp in inp.activecaptain_pois or ()
        if isinstance(rp.poi, MarinaInfo) and rp.poi.fuel.has_diesel
    ][:_AC_DIESEL_ROWS]


def _table_cell(text: str) -> str:
    """Crowd-sourced text on one line, with no pipe to break a Markdown table."""
    return " ".join(text.split()).replace("|", "/") or "—"


def _ac_fuel_stops(inp: BriefingInputs) -> str:
    stops = _ac_diesel_stops(inp)
    if not stops:
        return ""

    lines = [
        "### 7a-ii. Diesel stops near route (ActiveCaptain)",
        "",
        "| Marina | Dist (NM) | Diesel price | Depth | VHF | Phone | Notes |",
        "|---|--:|--:|---|---|---|---|",
    ]
    for rp in stops:
        m = rp.poi
        assert isinstance(m, MarinaInfo)
        f = m.fuel
        price = (
            f"{f.diesel_price:.2f} {f.currency} {f.diesel_price_unit}"
            if f.diesel_price else ""
        )
        depth = f"{f.fuel_depth_ft:.0f} ft" if f.fuel_depth_ft else "—"
        notes = _table_cell(f.notes)
        if len(notes) > 50:
            notes = notes[:47] + "…"
        lines.append(
            f"| {_table_cell(m.name)} | {rp.distance_nm:.1f} | {_table_cell(price)} | {depth} "
            f"| {_table_cell(m.contact.vhf_channel)} | {_table_cell(m.contact.phone)} "
            f"| {notes} |"
        )
    return "\n".join(lines)


def _ac_marinas(inp: BriefingInputs) -> str:
    if not inp.activecaptain_pois:
        return ""
    in_fuel_table = {rp.poi.marker_id for rp in _ac_diesel_stops(inp)}
    marinas = [
        rp for rp in inp.activecaptain_pois
        if isinstance(rp.poi, MarinaInfo)
        and rp.poi.marker_id not in in_fuel_table
    ]
    transient = [
        rp for rp in marinas
        if isinstance(rp.poi, MarinaInfo)
        and rp.poi.dockage.transient_slips
        and rp.poi.dockage.transient_slips not in ("0", "")
    ]
    if not transient:
        return ""

    lines = [
        "**Transient dockage near route (ActiveCaptain):**",
        "",
    ]
    for rp in transient[:10]:
        m = rp.poi
        assert isinstance(m, MarinaInfo)
        parts = [f"**{m.name}** ({rp.distance_nm:.1f} NM)"]
        if m.dockage.transient_slips:
            parts.append(f"{m.dockage.transient_slips} transient slips")
        if m.contact.vhf_channel:
            parts.append(f"VHF {m.contact.vhf_channel}")
        if m.contact.phone:
            parts.append(m.contact.phone)
        svc = []
        if m.services.grocery:
            svc.append("grocery")
        if m.services.repair:
            svc.append("repair")
        if m.services.fuel_station:
            svc.append("fuel")
        if svc:
            parts.append(", ".join(svc))
        lines.append(f"- {' '.join(' — '.join(parts).split())}")
    return "\n".join(lines)


def _comms_block(inp: BriefingInputs) -> str:
    countries = [c.strip() for c in (inp.destination_country or "").split(",") if c.strip()]
    today = inp.analysis.depart.date()
    arrival = inp.analysis.eta.date()
    return render_comms(countries, inp.comms_config, today, arrival)


def _water_block(inp: BriefingInputs) -> str:
    w = inp.vessel.water
    if w is None:
        return ""
    n = max(len(inp.crew), 1)
    passage_days = inp.analysis.duration_h / 24.0
    tank_days = w.tank_days(n)
    lines = [
        f"**Fresh water — {w.tank_gal:.0f} gal tankage (cooking + hygiene; drinking is bottled):**",
        f"- ~{w.per_person_gpd:.1f} gal/person/day for {n} crew → tanks last "
        f"**≈ {tank_days:.1f} days** vs a {passage_days:.1f}-day passage.",
    ]
    if w.watermaker_producing:
        rate = f" (~{w.watermaker_gph:.1f} gph)" if w.watermaker_gph > 0 else ""
        lines.append(
            f"- Watermaker commissioned{rate} — run it to hold the tanks; tankage is a "
            "reserve, not the limit."
        )
    elif w.watermaker_installed:
        lines.append(
            "- ⚠️ Watermaker installed, **not commissioned** — fill tanks dockside, carry "
            "bottled drinking water."
        )
    else:
        lines.append("- No watermaker — fill dockside and carry bottled drinking water.")
    if tank_days < passage_days * 1.5:
        lines.append(
            f"- ⚠️ Tank autonomy ({tank_days:.1f} d) is tight against the passage plus an "
            "arrival buffer — carry water jerry cans or plan a stop."
        )
    return "\n".join(lines)


def _maintenance_block(inp: BriefingInputs) -> str:
    m = inp.maintenance
    if m is None:
        return (
            "> **PENDING** — run with the ops-panel DB reachable to list PM coming due "
            "this passage."
        )
    def interval_days(i: MaintenanceItem) -> int:
        try:
            return int(float(i.period))
        except (TypeError, ValueError):
            return 0

    all_overdue = m.by_status(MaintenanceDue.OVERDUE)
    overdue = [i for i in all_overdue if interval_days(i) >= 30]
    short_overdue = len(all_overdue) - len(overdue)
    due = m.by_status(MaintenanceDue.DUE)
    soon = m.by_status(MaintenanceDue.SOON)
    per_passage = m.by_status(MaintenanceDue.PER_PASSAGE)
    hours = m.by_status(MaintenanceDue.HOURS)

    out: list[str] = []

    # Summary line
    counts = []
    if overdue:
        counts.append(f"**{len(overdue)} overdue** (30-day+)")
    if short_overdue:
        counts.append(f"{short_overdue} short-interval overdue")
    if due:
        counts.append(f"{len(due)} due during passage")
    if soon:
        counts.append(f"{len(soon)} due shortly after")
    if per_passage:
        counts.append(f"{len(per_passage)} per-outing")
    if hours:
        counts.append(f"{len(hours)} engine-hours (not tracked)")
    if counts:
        out.append("**PM summary:** " + " · ".join(counts) + ".")
    else:
        out.append("Nothing due this passage window per the ops-panel.")
        return "\n".join(out)

    # Only list the critical items (overdue 30-day+ and due-during-passage)
    def rows(
        items: list[MaintenanceItem] | tuple[MaintenanceItem, ...],
        *, dated: bool, limit: int = 10,
    ) -> list[str]:
        if not items:
            return []
        head = (
            "| System | Task | Due |\n|---|---|---|" if dated
            else "| System | Task |\n|---|---|"
        )
        shown = items[:limit]
        body = [
            (f"| {i.system} | {i.task} | {i.next_due:%Y-%m-%d} |" if dated and i.next_due
             else f"| {i.system} | {i.task} |")
            for i in shown
        ]
        extra = []
        if len(items) > limit:
            extra = [f"*… and {len(items) - limit} more — see ops panel.*"]
        return [head, *body, *extra, ""]

    if overdue:
        out.append("")
        out.append(f"**⚠️ Overdue, 30-day+ intervals ({len(overdue)})** — clear before departure:")
        out += rows(overdue, dated=True)
    if due:
        out.append(f"**Comes due during the passage ({len(due)})** — do it before you go:")
        out += rows(due, dated=True)

    return "\n".join(out).rstrip()


def _watch_plan(inp: BriefingInputs) -> str:
    crew = list(inp.crew)
    n = max(len(crew), 1)
    wh = inp.watch_hours
    depart = inp.analysis.depart
    total_h = inp.analysis.duration_h
    wps = inp.plan.route.waypoints
    dep_wp, eta_wp = wps[0], wps[-1]
    clk = _clk(inp)
    boat_zone = clk.zone_at(dep_wp.lat, dep_wp.lon)
    boat_abbr = clk.abbr(depart, dep_wp.lat, dep_wp.lon)
    segments = _segments(inp)
    is_multiday = total_h > 48 and len(segments) > 3

    lines = [
        "## 8. Watch Plan",
        "",
        f"- Crew: {', '.join(crew)} ({n}) · **{wh:.0f}-hour watches**",
        f"- Boat time = departure zone (**{boat_abbr}**); switch to arrival zone "
        "once alongside.",
    ]
    arr_abbr = clk.abbr(inp.analysis.eta, eta_wp.lat, eta_wp.lon)
    if arr_abbr != boat_abbr:
        lines.append(
            f"- Crosses into **{arr_abbr}** en route — §5 tide gates and arrival dossier "
            "already local-to-position time."
        )
    if n < 2:
        lines += ["", "> Single-hand: no rotation. Use short sleep cycles, an AIS/CPA "
                  "alarm, and a kitchen timer for horizon scans."]
        return "\n".join(lines)

    if is_multiday:
        # Multi-day island-hopping: pattern description, not a full table
        hours_by_idx = {la.leg_index: la.duration_h for la in inp.analysis.legs}
        underway = [sum(hours_by_idx.get(lg.index, 0.0) for lg in s.legs) for s in segments]
        longest_h, longest_seg = max(
            zip(underway, segments, strict=True), key=lambda pair: pair[0]
        )
        rotations = longest_h / wh
        day_sails = sum(h < _DAY_SAIL_H for h in underway)
        lines += [
            "",
            f"This is a **{len(segments)}-stop cruise**, not a continuous passage. "
            f"Watches apply to each underway leg individually.",
            "",
            f"- **Pattern:** {', '.join(crew)} rotate **{wh:.0f}-hour watches** "
            "starting at each departure.",
            f"- **Longest leg:** {longest_seg.from_name} → {longest_seg.to_name} "
            f"({longest_seg.total_nm:.0f} NM, ~{rotations:.0f} rotations).",
            f"- {day_sails} of {len(segments)} legs are day-sails "
            f"(< {_DAY_SAIL_H:.0f} h underway). Overnight legs: set the rotation before dark.",
            "- At each stop: full rest, re-provision, check weather for the "
            "next leg before departure.",
        ]
    else:
        # Short passage: full watch table
        end_time = depart + timedelta(hours=total_h)
        zi = ZoneInfo(boat_zone)
        lines += ["", f"| Watch ({boat_abbr}) | On | Off |", "|---|---|---|"]
        slot = 0
        t = 0.0
        while t < total_h - 1e-6 and slot < 40:
            on = crew[slot % n]
            start = depart + timedelta(hours=t)
            finish = min(depart + timedelta(hours=t + wh), end_time)
            s_txt = clk.label(start, dep_wp.lat, dep_wp.lon)
            same_day = start.astimezone(zi).date() == finish.astimezone(zi).date()
            fin = (
                clk.hhmm(finish, dep_wp.lat, dep_wp.lon)
                if same_day
                else clk.label(finish, dep_wp.lat, dep_wp.lon)
            )
            offs = ", ".join(c for c in crew if c != on) or "—"
            lines.append(f"| {s_txt} – {fin} | **{on}** | {offs} |")
            slot += 1
            t += wh
        if slot <= 1:
            lines += ["", "*Passage is shorter than one watch rotation — run a single "
                      "watch, skipper's discretion on rest.*"]

    lines += [
        "",
        "**Handover checklist (each watch change):** current conditions · expected events "
        "(weather + traffic) · vessel condition and anything broken · fuel and water "
        "used / remaining · current sail plan · confirm the Garmin Montana is tracking.",
    ]
    return "\n".join(lines)


def _float_plan(inp: BriefingInputs) -> str:
    a = inp.analysis
    sc = inp.vessel.shore_contact
    wps = inp.plan.route.waypoints
    dep = _clk(inp).label(a.depart, wps[0].lat, wps[0].lon)
    eta = _clk(inp).label(a.eta, wps[-1].lat, wps[-1].lon)
    recipient = (
        f"{sc.name} <{sc.email}>" if sc is not None else inp.float_plan_recipient
    )
    return "\n".join([
        "## 9. Float Plan",
        "",
        f"- **Send to:** {recipient} (cc crew designates).",
        f"- Vessel {inp.vessel.name}, {inp.vessel.model}"
        + (f", MMSI {inp.vessel.mmsi}" if inp.vessel.mmsi else "") + ".",
        f"- Departing {dep} from {wps[0].name}.",
        f"- Bound for {wps[-1].name}, ETA {eta} "
        f"({_hm(a.duration_h)} passage, {a.total_nm:.0f} NM).",
        f"- Crew: {', '.join(inp.crew)}.",
        *([f"- Travelling in company with {', '.join(b.name for b in inp.vessel.buddy_boats)}."]
          if inp.vessel.buddy_boats else []),
        "- Tracking: Garmin Montana, position reports at each watch handover.",
        "- Overdue trigger: **ETA + 12 h** with no contact → begin the notification steps "
        "in the float-plan template.",
        "",
        "> Fill and send the full `float plan template.pdf` — this is the summary, not a "
        "substitute for the form.",
    ])


# ---------------------------------------------------------------------------
# assembly
# ---------------------------------------------------------------------------


def build_briefing(inp: BriefingInputs) -> str:
    sections = [
        _header(inp),
        _executive(inp),
        _assumptions(inp),
        _weather(inp),
        _leg_centric_plan(inp),
        _depth_clearance(inp),
        _arrival_dossier(inp),
        _logistics(inp),
        _watch_plan(inp),
        _float_plan(inp),
        "---\n\n" + MARITIME_DISCLAIMER,
    ]
    return "\n\n".join(s.strip() for s in sections) + "\n"


def _version() -> str:
    from . import __version__

    return __version__


def _models_note(inp: BriefingInputs, fc: RouteForecast) -> str:
    models = ", ".join(fc.models) or "unknown"
    wp0 = inp.plan.route.waypoints[0]
    return f"Open-Meteo ({models}), issued {_clk(inp).label(fc.issued, wp0.lat, wp0.lon)}"


def _avg_dir(dirs: list[float]) -> float:
    s = sum(math.sin(math.radians(d)) for d in dirs)
    c = sum(math.cos(math.radians(d)) for d in dirs)
    return (math.degrees(math.atan2(s, c)) + 360.0) % 360.0
