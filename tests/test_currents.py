"""Tests for the tidal-current predictions module (mocked HTTP — no NOAA calls).

Purpose: Verify CurrentsClient station lookup, prediction parsing, bracketing,
    current_at_time, current_window, and CurrentWindow.summary.
Version: v1 (2026-11-23)
Scope: PRODUCTION - test suite for passage_planner.hydro.currents.
Architecture: passage-planner test suite. Uses httpx.MockTransport, same pattern
    as test_hydro.py for tide predictions.
Invocation: pytest tests/test_currents.py
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from passage_planner.hydro.currents import (
    CurrentsClient,
    bracketing_predictions,
    current_at_time,
    current_window,
)
from passage_planner.hydro.model import CurrentPrediction, CurrentStation

_T = datetime(2026, 12, 1, tzinfo=UTC)


# -- fixtures ----------------------------------------------------------

_CURRENT_STATIONS = {
    "count": 3,
    "stations": [
        {"id": "PCT0101", "name": "Port A Bay Entrance", "lat": 30.35, "lng": -87.3,
         "currbin": 1, "type": "S"},
        {"id": "TPC4111", "name": "Port B Bay Entrance (Egmont Channel)", "lat": 27.6, "lng": -82.76,
         "currbin": 1, "type": "S"},
        {"id": "mb2111", "name": "Mobile Bay Entrance", "lat": 30.23, "lng": -88.02,
         "currbin": 1, "type": "S"},
        # bin 2 of same station — should be deduped
        {"id": "PCT0101", "name": "Port A Bay Entrance", "lat": 30.35, "lng": -87.3,
         "currbin": 2, "type": "S"},
    ],
}

_CURRENT_PREDICTIONS = {
    "current_predictions": {
        "units": "feet, knots",
        "cp": [
            {"Type": "slack", "Time": "2026-12-01 00:30", "Bin": "1", "Depth": "14",
             "Velocity_Major": 0.0, "meanFloodDir": 133, "meanEbbDir": 317},
            {"Type": "flood", "Time": "2026-12-01 03:15", "Bin": "1", "Depth": "14",
             "Velocity_Major": 1.2, "meanFloodDir": 133, "meanEbbDir": 317},
            {"Type": "slack", "Time": "2026-12-01 06:00", "Bin": "1", "Depth": "14",
             "Velocity_Major": 0.0, "meanFloodDir": 133, "meanEbbDir": 317},
            {"Type": "ebb", "Time": "2026-12-01 09:30", "Bin": "1", "Depth": "14",
             "Velocity_Major": -0.9, "meanFloodDir": 133, "meanEbbDir": 317},
            {"Type": "slack", "Time": "2026-12-01 12:15", "Bin": "1", "Depth": "14",
             "Velocity_Major": 0.0, "meanFloodDir": 133, "meanEbbDir": 317},
            {"Type": "flood", "Time": "2026-12-01 15:30", "Bin": "1", "Depth": "14",
             "Velocity_Major": 1.0, "meanFloodDir": 133, "meanEbbDir": 317},
        ],
    }
}


def _currents_client(
    *, stations: dict = _CURRENT_STATIONS,
    predictions: dict = _CURRENT_PREDICTIONS,
    tmp: Path,
) -> CurrentsClient:
    def handler(request: httpx.Request) -> httpx.Response:
        if "mdapi" in request.url.host or "stations" in str(request.url):
            return httpx.Response(200, json=stations)
        return httpx.Response(200, text=json.dumps(predictions))

    return CurrentsClient(
        cache_dir=tmp, http=httpx.Client(transport=httpx.MockTransport(handler)),
    )


# -- CurrentsClient tests ---------------------------------------------


def test_nearest_station_picks_closest(tmp_path: Path) -> None:
    c = _currents_client(tmp=tmp_path)
    stn = c.nearest_station(30.33, -87.35)
    assert stn is not None
    assert stn.station_id == "PCT0101"
    assert stn.distance_nm < 5
    assert stn.is_distant is False


def test_nearest_station_returns_none_when_all_distant(tmp_path: Path) -> None:
    c = _currents_client(tmp=tmp_path)
    stn = c.nearest_station(0.0, 0.0, max_nm=1.0)
    assert stn is None


def test_station_dedup_on_id(tmp_path: Path) -> None:
    c = _currents_client(tmp=tmp_path)
    stations = c._load_stations()
    ids = [s["id"] for s in stations]
    assert ids.count("PCT0101") == 1


def test_predictions_parsed(tmp_path: Path) -> None:
    c = _currents_client(tmp=tmp_path)
    preds = c.predictions("PCT0101", _T, _T + timedelta(hours=18))
    assert len(preds) == 6
    types = [p.type for p in preds]
    assert types == ["slack", "flood", "slack", "ebb", "slack", "flood"]
    assert preds[0].time.tzinfo is UTC
    assert preds[1].velocity_kn == pytest.approx(1.2)
    assert preds[3].velocity_kn == pytest.approx(-0.9)
    assert preds[1].flood_dir == 133
    assert preds[1].ebb_dir == 317


def test_predictions_handles_error_response(tmp_path: Path) -> None:
    error_resp = {"error": {"message": "No data was found"}}
    c = _currents_client(predictions=error_resp, tmp=tmp_path)
    with pytest.raises(Exception, match="No data was found"):
        c.predictions("INVALID", _T, _T + timedelta(hours=1))


def test_predictions_handles_empty_cp(tmp_path: Path) -> None:
    empty = {"current_predictions": {"units": "feet, knots", "cp": []}}
    c = _currents_client(predictions=empty, tmp=tmp_path)
    preds = c.predictions("PCT0101", _T, _T + timedelta(hours=1))
    assert preds == []


def test_station_cache_round_trip(tmp_path: Path) -> None:
    c1 = _currents_client(tmp=tmp_path)
    c1._load_stations()
    cache_file = tmp_path / "coops_current_stations.json"
    assert cache_file.is_file()
    cached = json.loads(cache_file.read_text(encoding="utf-8"))
    assert len(cached) == 3  # deduplicated from 4


# -- pure functions ----------------------------------------------------


def _pred(hours: float, ctype: str, vel: float) -> CurrentPrediction:
    return CurrentPrediction(
        time=_T + timedelta(hours=hours),
        type=ctype,
        velocity_kn=vel,
        flood_dir=133,
        ebb_dir=317,
    )


_SERIES = [
    _pred(0, "slack", 0.0),
    _pred(3, "flood", 1.2),
    _pred(6, "slack", 0.0),
    _pred(9, "ebb", -0.9),
    _pred(12, "slack", 0.0),
]


def test_bracketing_predictions() -> None:
    b = bracketing_predictions(_SERIES, _T + timedelta(hours=4), each_side=2)
    assert len(b) == 4
    types = [p.type for p in b]
    assert types == ["slack", "flood", "slack", "ebb"]


def test_bracketing_predictions_at_edge() -> None:
    b = bracketing_predictions(_SERIES, _T, each_side=2)
    assert len(b) >= 1
    assert b[0].type == "slack"


def test_current_at_time_picks_nearest() -> None:
    nearest = current_at_time(_SERIES, _T + timedelta(hours=2.5))
    assert nearest is not None
    assert nearest.type == "flood"
    assert nearest.velocity_kn == pytest.approx(1.2)


def test_current_at_time_empty() -> None:
    assert current_at_time([], _T) is None


def test_current_at_time_exact_match() -> None:
    nearest = current_at_time(_SERIES, _T + timedelta(hours=6))
    assert nearest is not None
    assert nearest.type == "slack"


# -- CurrentWindow tests -----------------------------------------------


_STN = CurrentStation(
    station_id="PCT0101", name="Port A Bay Entrance",
    lat=30.35, lon=-87.3, distance_nm=2.0,
)


def test_current_window_summary_flood() -> None:
    cw = current_window(_STN, _SERIES, _T + timedelta(hours=2.5))
    assert "flood" in cw.summary
    assert "1.2 kn" in cw.summary
    assert "133°T" in cw.summary


def test_current_window_summary_ebb() -> None:
    cw = current_window(_STN, _SERIES, _T + timedelta(hours=8.5))
    assert "ebb" in cw.summary
    assert "0.9 kn" in cw.summary
    assert "317°T" in cw.summary


def test_current_window_summary_slack() -> None:
    cw = current_window(_STN, _SERIES, _T)
    assert cw.summary == "slack water"


def test_current_window_predictions_bracket_eta() -> None:
    cw = current_window(_STN, _SERIES, _T + timedelta(hours=4))
    assert len(cw.predictions) > 0
    times = [p.time for p in cw.predictions]
    assert any(t <= _T + timedelta(hours=4) for t in times)
    assert any(t > _T + timedelta(hours=4) for t in times)


def test_current_station_is_distant() -> None:
    near = CurrentStation("X", "X", 30.0, -87.0, distance_nm=5.0)
    far = CurrentStation("X", "X", 30.0, -87.0, distance_nm=30.0)
    assert near.is_distant is False
    assert far.is_distant is True
