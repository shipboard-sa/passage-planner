"""Purpose: tests for the AIS destination text pushed to Ship's Automation.
Version: v2 (2026-12-05) - v2: only AIS voyage-data characters go out, with a note when changed;
    the run_brief warning. v1 (2026-11-22).
Scope: STANDALONE UTILITY - test suite.
Architecture: tests/ of the routing project; no network (conftest.py replaces the service-level
    push). Clean-up cases shared with the frontend: fixtures/ais_destination_cases.json.
Invocation: .venv/Scripts/python -m pytest tests/test_sa_push.py
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from passage_planner.sa_push import ais_destination, ais_text, resolve_ais_destination

CASES = json.loads(
    (Path(__file__).parent / "fixtures" / "ais_destination_cases.json").read_text(encoding="utf-8")
)["cases"]
# Ship's Automation's rule for what it will send (engine/builtins/departure.py DEST_CHAR)
ENGINE_SET = re.compile(r"[A-Z0-9 .\-/()'&+:<>#?]{1,20}")


def _route(last_name: str):
    return SimpleNamespace(waypoints=[SimpleNamespace(name="WP1"), SimpleNamespace(name=last_name)])


def test_given_name_is_upper_cased_and_limited_to_20_chars() -> None:
    assert ais_destination("st petersburg", _route("WP22")) == "ST PETERSBURG"
    name = "  Salt   Pond  Thompson Bay Long Island"
    assert ais_destination(name, _route("WP22")) == "SALT POND THOMPSON B"


def test_blank_or_missing_falls_back_to_last_waypoint_name() -> None:
    assert ais_destination(None, _route("WP22")) == "WP22"
    assert ais_destination("   ", _route("WP22")) == "WP22"
    assert ais_destination("", _route("")) == "UNKNOWN"


@pytest.mark.parametrize("entered,result,changed", CASES)
def test_shared_cases(entered: str, result: str, changed: list[str]) -> None:
    assert ais_text(entered) == (result, changed)


def test_whatever_is_entered_the_engine_will_send_it() -> None:
    every = [chr(i) for i in range(0x3000) if not 0xD800 <= i <= 0xDFFF]
    for start in range(0, len(every), 7):
        text = "".join(every[start:start + 7])
        for out in (ais_destination(text, _route("WP22")), ais_destination(None, _route(text))):
            assert ENGINE_SET.fullmatch(out) and out == out.strip(), (text, out)


def test_comma_is_replaced_and_the_note_says_so() -> None:
    got = resolve_ais_destination("Fort Myers, FL", _route("WP22"))
    assert got.text == "FORT MYERS FL"
    assert got.note is not None
    assert "'Fort Myers, FL'" in got.note and "'FORT MYERS FL'" in got.note and "','" in got.note


def test_case_spacing_and_length_alone_give_no_note() -> None:
    assert resolve_ais_destination("  salt   pond thompson bay ", _route("WP22")).note is None
    assert resolve_ais_destination(None, _route("Wp22")) == ("WP22", None)
    assert resolve_ais_destination(None, _route("")) == ("UNKNOWN", None)


def test_last_waypoint_name_fallback_is_cleaned_too() -> None:
    got = resolve_ais_destination(None, _route("Dauphin Island, AL anchorage"))
    assert got.text == "DAUPHIN ISLAND AL AN"
    assert got.note is not None and "last waypoint's name" in got.note and "','" in got.note
    assert resolve_ais_destination("", _route("***")).text == "UNKNOWN"


def test_given_text_with_nothing_usable_falls_back_and_says_so() -> None:
    got = resolve_ais_destination("***", _route("WP22"))
    assert got.text == "WP22"
    assert got.note is not None and "'***'" in got.note and "'WP22'" in got.note


def test_push_sends_pob_and_the_given_destination(monkeypatch) -> None:
    from passage_planner import sa_push

    sent: dict[str, object] = {}

    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self) -> bytes:
            return b"{}"

    def fake_urlopen(req, timeout=0):
        sent.update(json.loads(req.data))
        return Resp()

    monkeypatch.setattr(sa_push.urllib.request, "urlopen", fake_urlopen)
    wp = [SimpleNamespace(name="WP1", lat=1.0, lon=2.0),
          SimpleNamespace(name="WP22", lat=3.0, lon=4.0)]
    route = SimpleNamespace(waypoints=wp, legs=[])
    analysis = SimpleNamespace(
        legs=[], route_name="R", total_nm=1.0, total_fuel_gal=1.0,
        depart=SimpleNamespace(isoformat=lambda: "2026-12-01T13:00:00+00:00"),
        eta=SimpleNamespace(isoformat=lambda: "2026-12-04T10:30:00+00:00"),
    )
    cfg = SimpleNamespace(enabled=True, url="http://pi:8200", token=lambda: "")
    sa_push.push_route_plan(cfg, route, analysis, destination="st petersburg", pob=3)
    assert sent["pob"] == 3 and sent["destination"] == "ST PETERSBURG"
    sent.clear()
    sa_push.push_route_plan(cfg, route, analysis)
    assert "pob" not in sent and sent["destination"] == "WP22"
    sent.clear()
    sa_push.push_route_plan(cfg, route, analysis, destination="Fort Myers, FL")
    assert sent["destination"] == "FORT MYERS FL"
