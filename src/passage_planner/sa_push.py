"""
Purpose: Push route plan to Ship's Automation after a briefing run.
Version: v3 (2026-12-05) - v3: the destination holds only the characters Ship's Automation will
    send as AIS voyage data (it refuses the rest); resolve_ais_destination() says what changed.
    v2 (2026-11-22) - v2: ais_destination(): the destination text comes from the
    briefing form (or --destination), else the last waypoint name. v1 (2026-11-06) - v1: initial
    build. POST /route-plan with destination, ETA, waypoints and leg summary so SA can set AIS
    destination/ETA via SignalK and show the passage on cockpit displays.
Scope: PRODUCTION - optional (graceful degradation: logs a warning and continues
    if SA is unreachable or the push fails).
Architecture: passage-planner subsystem. Called from service.run_brief() after
    the briefing completes. The SA engine API (stacks/rules-engine/engine/api.py
    v28) accepts POST /route-plan with a RoutePlanBody: route_name, destination
    (<=20 chars), departure, eta, waypoints [{name, lat, lon}], legs
    [{from_wp, to_wp, distance_nm, mode}], total_nm, total_fuel_gal, source, by.
    Auth: mode_writer bearer token (ENGINE_SA_TOKEN env var on the routing host).
Invocation: called by service.run_brief(); also callable standalone via
    push_route_plan(cfg, result).
"""
from __future__ import annotations

import contextlib
import json
import logging
import re
import unicodedata
import urllib.error
import urllib.request
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from .analysis import PassageAnalysis
    from .config import SaConfig
    from .route import Route

log = logging.getLogger(__name__)


# The AIS destination field: its length, and the characters it may hold. Ship's Automation refuses
# to send voyage data with anything else (engine/builtins/departure.py DEST_CHAR; the same set as
# mx-inv's AIS voyage data card, MX-D-013): "," and the other characters NMEA reserves would corrupt
# the sentence. frontend/src/aisDestination.ts mirrors this for the form's preview; the two share
# the cases in tests/fixtures/ais_destination_cases.json.
AIS_DEST_MAX = 20
_AIS_CHAR = re.compile(r"[A-Z0-9 .\-/()'&+:<>#?]")
# typographic punctuation with a plain equivalent in that set
_AIS_EQUIVALENT = {
    **dict.fromkeys("\u2010\u2012\u2013\u2014\u2015\u2212", "-"),
    **dict.fromkeys("\u2018\u2019\u02bb\u02bc\u2032", "'"),
}


class AisDestination(NamedTuple):
    text: str  # what goes into the route plan
    note: str | None  # why it is not what was entered (None: only case, spacing or length differ)


def ais_text(raw: str) -> tuple[str, list[str]]:
    """``raw`` as the AIS destination field can carry it, and the characters of ``raw`` that did not
    go through as typed. Accents are dropped (E-acute -> E), typographic dashes and apostrophes
    become - and ', anything else outside the set becomes a space; then upper case, spaces
    collapsed, at most 20 characters. May return "" (nothing usable)."""
    out: list[str] = []
    changed: list[str] = []
    for char in raw:
        if char.isspace():
            out.append(" ")
            continue
        plain = "".join(
            _AIS_EQUIVALENT.get(c, c)
            for c in unicodedata.normalize("NFKD", char)
            if unicodedata.category(c) not in ("Mn", "Me", "Cf")  # accents, invisible marks
        ).upper()
        kept = "".join(c if _AIS_CHAR.fullmatch(c) else " " for c in plain)
        if kept != char.upper() and char not in changed:
            changed.append(char)
        out.append(kept)
    return " ".join("".join(out).split())[:AIS_DEST_MAX].rstrip(), changed


def resolve_ais_destination(destination: str | None, route: Route) -> AisDestination:
    """The AIS destination: the name given on the briefing form (or --destination), else the last
    waypoint's name (Navionics names them WP1, WP2... so that is usually not a place), else
    "UNKNOWN" - each reduced by ``ais_text``, with a note for the person when that changed more
    than case, spacing or length."""
    given = " ".join((destination or "").split())
    text, changed = ais_text(given)
    if text:
        note = None
        if changed:
            note = (f"AIS destination changed from '{given}' to '{text}': AIS voyage data cannot "
                    f"carry {_listed(changed)}.")
        return AisDestination(text, note)
    name = route.waypoints[-1].name or ""
    text, changed = ais_text(name)
    text = text or "UNKNOWN"
    note = None
    if given:
        note = (f"AIS destination: nothing in '{given}' can go into AIS voyage data. Using the "
                f"last waypoint's name instead: '{text}'.")
    elif changed:
        note = (f"AIS destination taken from the last waypoint's name '{name}' and changed to "
                f"'{text}': AIS voyage data cannot carry {_listed(changed)}.")
    return AisDestination(text, note)


def _listed(chars: list[str]) -> str:
    return ", ".join(repr(c) for c in chars)


def ais_destination(destination: str | None, route: Route) -> str:
    """The AIS destination text alone (see ``resolve_ais_destination``)."""
    return resolve_ais_destination(destination, route).text


def push_route_plan(
    cfg: SaConfig,
    route: Route,
    analysis: PassageAnalysis,
    destination: str | None = None,
    pob: int | None = None,
) -> dict[str, object]:
    """POST the route plan to SA's engine API. Returns the response body on
    success, or a dict with 'error' on failure. Never raises. ``destination`` is the AIS
    destination text from the briefing form (see ``resolve_ais_destination``); ``pob`` the number of
    people aboard for this passage (the crew on the form), kept by the engine for the AIS voyage
    data (VSD) the crew sends at departure."""
    if not cfg.enabled:
        return {"skipped": True, "reason": "sa push disabled"}

    destination = ais_destination(destination, route)

    waypoints = [
        {"name": wp.name[:80], "lat": wp.lat, "lon": wp.lon}
        for wp in route.waypoints
    ]

    legs = []
    for la in analysis.legs:
        if la.leg_index >= len(route.legs):
            continue
        rleg = route.legs[la.leg_index]
        legs.append({
            "from_wp": rleg.start.name[:80],
            "to_wp": rleg.end.name[:80],
            "distance_nm": la.distance_nm,
            "mode": str(la.mode),
        })

    body = {
        "route_name": analysis.route_name[:100],
        "destination": destination,
        "departure": analysis.depart.isoformat(),
        "eta": analysis.eta.isoformat(),
        "waypoints": waypoints,
        "legs": legs,
        "total_nm": analysis.total_nm,
        "total_fuel_gal": analysis.total_fuel_gal,
        "source": "passage-planner",
        "by": "routing-briefing",
    }
    if pob is not None and 1 <= pob <= 99:
        body["pob"] = pob

    url = cfg.url.rstrip("/") + "/route-plan"
    data = json.dumps(body).encode()
    headers = {"Content-Type": "application/json"}

    token = cfg.token()
    if token:
        headers["Authorization"] = f"Bearer {token}"

    req = urllib.request.Request(url, data=data, headers=headers, method="POST")

    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            result: dict[str, object] = json.loads(resp.read())
            log.info("sa_push: route plan pushed to %s — %s", url, result.get("status", "ok"))
            return result
    except urllib.error.HTTPError as exc:
        body_text = ""
        with contextlib.suppress(Exception):
            body_text = exc.read().decode()[:200]
        log.warning("sa_push: HTTP %d from %s — %s", exc.code, url, body_text)
        return {"error": f"HTTP {exc.code}", "detail": body_text}
    except Exception as exc:
        log.warning("sa_push: failed to reach %s — %s", url, exc)
        return {"error": str(exc)}
