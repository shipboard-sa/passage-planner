"""Tests for passage_planner.departure_trade and /api/departure-trade (RT-D-25..28, TODO-430).

Purpose: the departure-trade page's backend - ensemble parsing and spread, advisory notes,
    caching, job registry - on synthetic forecasts (tests cannot reach the network, RT-F-19).
Version: v1 (2026-12-23)
Scope: PRODUCTION - part of the passage-planner test suite.
Architecture: httpx.MockTransport stands in for the forecast, marine and ensemble hosts.
Invocation: pytest tests/test_departure_trade.py
"""

from __future__ import annotations

import asyncio
import shutil
import sys
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from passage_planner import load, load_polar, parse_gpx
from passage_planner.config import ConfigValidationError, DepartureTradeConfig, load_vessel_config
from passage_planner.departure_trade import (
    DepartureTradeBusyError,
    DepartureTradeJobs,
    advisory_notes,
    parse_ensemble_payload,
    percentile,
    run_departure_trade,
)

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures"
_ANCHOR = (datetime.now(UTC) + timedelta(days=1)).replace(
    hour=0, minute=0, second=0, microsecond=0
)
_HOURS = 96


def _vessel(**cfg_changes: Any):
    v = load(ROOT / "config").vessel
    base = replace(v.departure_trade, sweep_pace_s=0.0, **cfg_changes)
    return replace(v, departure_trade=base)


def _polar():
    return load_polar(ROOT / "config" / "baseline.pol")


def _route():
    return parse_gpx(FIXTURES / "nola_to_gulfport.gpx")


def _times() -> list[str]:
    return [(_ANCHOR + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M") for h in range(_HOURS)]


class Net:
    """Mock Open-Meteo: deterministic wind/waves, ensemble members spread around `ens_base`."""

    def __init__(
        self, *, wind: float = 14.0, hs: float = 0.8,
        ens_members: dict[str, int] | None = None, ens_base: float = 14.0,
        ens_spread: float = 1.0, ens_status: int = 200,
    ) -> None:
        self.wind, self.hs, self.ens_base, self.ens_spread = wind, hs, ens_base, ens_spread
        self.members = ens_members if ens_members is not None else {
            "ecmwf_ifs025": 5, "gfs025": 3}
        self.ens_status = ens_status
        self.hosts: list[str] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        self.hosts.append(host)
        n = len(request.url.params["latitude"].split(","))
        t = _times()
        if host.startswith("ensemble"):
            if self.ens_status != 200:
                return httpx.Response(self.ens_status, json={"reason": "nope"})
            model = request.url.params["models"]
            body = [self._ens_block(t, self.members[model]) for _ in range(n)]
            return httpx.Response(200, json=body if n > 1 else body[0])
        if "marine" in host:
            hourly = {
                "time": t, "wave_height": [self.hs] * _HOURS, "wave_direction": [170.0] * _HOURS,
                "wave_period": [7.0] * _HOURS, "swell_wave_height": [self.hs / 2] * _HOURS,
                "ocean_current_velocity": [0.0] * _HOURS,
                "ocean_current_direction": [0.0] * _HOURS,
            }
        else:
            hourly = {
                "time": t, "wind_speed_10m": [self.wind] * _HOURS,
                "wind_direction_10m": [170.0] * _HOURS,
                "wind_gusts_10m": [self.wind + 3.0] * _HOURS, "pressure_msl": [1015.0] * _HOURS,
            }
        return httpx.Response(200, json=[{"latitude": 30.0, "longitude": -89.0, "hourly": hourly}
                                         for _ in range(n)])

    def _ens_block(self, t: list[str], members: int) -> dict[str, Any]:
        hourly: dict[str, Any] = {"time": t}
        for m in range(members + 1):
            suffix = "" if m == 0 else f"_member{m:02d}"
            speed = self.ens_base + (m - members / 2) * self.ens_spread
            hourly["wind_speed_10m" + suffix] = [speed] * _HOURS
            hourly["wind_direction_10m" + suffix] = [170.0] * _HOURS
            hourly["wind_gusts_10m" + suffix] = [speed + 3.0] * _HOURS
        return {"latitude": 30.0, "longitude": -89.0, "hourly": hourly}


def _run(net: Net, *, vessel: Any = None, cache_dir: Path | None = None) -> dict[str, Any]:
    async def go() -> dict[str, Any]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(net.handle)) as http:
            return await run_departure_trade(
                vessel or _vessel(), _polar(), _route(), _ANCHOR, window_days=0.5,
                step_hours=6.0, client=http, cache_dir=cache_dir, throttle_backoff_s=0.0,
            )

    return asyncio.run(go())


# -- statistics and parsing ---------------------------------------------------


def test_percentile_interpolates() -> None:
    assert percentile([1.0, 2.0, 3.0, 4.0, 5.0], 50) == 3.0
    assert percentile([0.0, 10.0], 90) == pytest.approx(9.0)
    assert percentile([7.0], 10) == 7.0
    with pytest.raises(ValueError):
        percentile([], 50)


def test_parse_ensemble_payload_single_and_list() -> None:
    block = Net()._ens_block(_times(), 4)
    one = parse_ensemble_payload("gfs025", block, 1)
    assert len(one.members) == 1
    assert set(one.members[0]) == {"_control", "_member01", "_member02", "_member03", "_member04"}
    many = parse_ensemble_payload("gfs025", [block, block], 2)
    assert len(many.members) == 2
    with pytest.raises(Exception, match="expected 3"):
        parse_ensemble_payload("gfs025", [block, block], 3)


# -- the run -------------------------------------------------------------------


def test_run_returns_grid_ensemble_spread_and_worst_case() -> None:
    res = _run(Net(wind=14.0, ens_base=14.0, ens_spread=1.0))
    deps = res["departures"]
    assert len(deps) == 3  # 0, 6, 12 h
    first = deps[0]
    assert set(first["rows"]) == {"gfs_seamless", "ecmwf_ifs025"}
    row = first["rows"]["gfs_seamless"]
    assert row["peak_wave_hs_ft"] == pytest.approx(0.8 * 3.28084, abs=0.1)
    assert row["peak_wave_period_s"] == 7.0
    assert row["motor_h"] >= 0.0 and row["fuel_gal"] >= 0.0
    ens = first["ensemble"]
    assert ens["ecmwf_ifs025"]["n_members"] == 6  # control + 5
    assert ens["gfs025"]["n_members"] == 4
    assert ens["all"]["n_members"] == 10
    spread = ens["all"]["peak_wind_kn"]
    assert spread["p10"] <= spread["p50"] <= spread["p90"]
    assert first["worst_case"]["peak_wind_kn"] == spread["p90"]
    assert first["worst_case"]["percentile"] == 90.0
    arr = ens["all"]["arrival"]
    assert arr["p10"] <= arr["p50"] <= arr["p90"]
    assert first["worst_case"]["arrival"] == arr["p90"]
    assert res["ensemble_errors"] == {}


def test_calm_forecast_has_no_advisory() -> None:
    res = _run(Net(wind=10.0, hs=0.5, ens_base=10.0))
    assert all(d["advisories"] == [] for d in res["departures"])


def test_wind_advisory_quotes_ensemble_share_and_thresholds_come_from_config() -> None:
    # members 26..32 kn + 3 kn gust -> peaks 29..35; some over 30.
    net = Net(wind=24.0, ens_base=27.0, ens_spread=1.0,
              ens_members={"ecmwf_ifs025": 6, "gfs025": 6})
    res = _run(net)
    notes = res["departures"][0]["advisories"]
    wind = next(n for n in notes if n["kind"] == "wind")
    assert "30 kn" in wind["text"] and "ensemble members over the limit" in wind["text"]
    assert 0.0 < wind["share_over_pct"]["ecmwf_ifs025"] < 100.0
    # raise the limit in config: the note goes away (not hard-coded)
    quiet = _run(net, vessel=_vessel(advisory_wind_kn=60.0))
    assert not [n for d in quiet["departures"] for n in d["advisories"] if n["kind"] == "wind"]


def test_seas_advisory_from_deterministic_marine() -> None:
    res = _run(Net(wind=12.0, hs=5.0, ens_base=12.0))  # 5 m = 16.4 ft
    seas = [n for n in res["departures"][0]["advisories"] if n["kind"] == "seas"]
    assert len(seas) == 1 and seas[0]["share_over_pct"] is None
    assert "ensemble sea state not available" in seas[0]["text"]


def test_a_flag_never_excludes_a_departure() -> None:
    # Everything is over both limits, in every model and every member.
    res = _run(Net(wind=40.0, hs=6.0, ens_base=40.0))
    assert len(res["departures"]) == 3
    for dep in res["departures"]:
        assert dep["advisories"], "limits are exceeded, so notes are shown"
        assert set(dep["rows"]) == {"gfs_seamless", "ecmwf_ifs025"}  # still there, with numbers
        for r in dep["rows"].values():
            assert r["over_wind"] and r["over_seas"]
            assert r["eta"] and r["duration_h"] > 0.0
        assert dep["ensemble"]["all"]["n_members"] > 0
        assert "blocked" not in dep and "excluded" not in dep and "gate" not in dep


def test_advisory_notes_pure_function() -> None:
    cfg = DepartureTradeConfig()
    rows = {"gfs_seamless": {"peak_wind_kn": 31.0, "peak_wave_hs_ft": 3.0}}
    ens = {"gfs025": {"n_members": 10, "share_wind_over": 40.0}}
    notes = advisory_notes(cfg, rows, ens)
    assert [n["kind"] for n in notes] == ["wind"]
    assert "GFS ens 40%" in notes[0]["text"]
    assert advisory_notes(cfg, {"m": {"peak_wind_kn": 29.9, "peak_wave_hs_ft": 14.9}}, {}) == []


def test_ensemble_payload_is_cached(tmp_path: Path) -> None:
    net = Net()
    _run(net, cache_dir=tmp_path)
    first = sum(1 for h in net.hosts if h.startswith("ensemble"))
    assert first == 2  # one request per model for the whole window
    net.hosts.clear()
    _run(net, cache_dir=tmp_path)
    assert not [h for h in net.hosts if h.startswith("ensemble")]
    assert list(tmp_path.glob("ensemble_*.json"))


def test_ensemble_failure_is_reported_and_the_grid_still_renders() -> None:
    res = _run(Net(ens_status=400))
    assert set(res["ensemble_errors"]) == {"ecmwf_ifs025", "gfs025"}
    assert len(res["departures"]) == 3
    assert res["departures"][0]["rows"]
    assert res["departures"][0]["ensemble"] == {}


# -- config ---------------------------------------------------------------------


def test_config_defaults_and_validation(tmp_path: Path) -> None:
    cfg = load(ROOT / "config").vessel.departure_trade
    assert (cfg.advisory_wind_kn, cfg.advisory_seas_ft) == (30.0, 15.0)
    assert cfg.worst_case_percentile == 90.0
    text = (ROOT / "config" / "vessel.toml").read_text(encoding="utf-8")
    bad = tmp_path / "vessel.toml"
    bad.write_text(text.replace("worst_case_percentile = 90.0", "worst_case_percentile = 20.0"),
                   encoding="utf-8")
    with pytest.raises(ConfigValidationError):
        load_vessel_config(bad)
    gone = tmp_path / "v2.toml"
    gone.write_text(text.split("[departure_trade]")[0], encoding="utf-8")
    assert load_vessel_config(gone).departure_trade == DepartureTradeConfig()


# -- jobs and endpoint --------------------------------------------------------------


async def _fake_runner(*_a: Any, on_progress: Any = None, **_k: Any) -> dict[str, Any]:
    on_progress("sweep", 1, 2)
    await asyncio.sleep(0.15)
    return {"departures": [], "route_name": "x"}


def test_jobs_run_save_and_reload(tmp_path: Path) -> None:
    jobs = DepartureTradeJobs(tmp_path, runner=_fake_runner)
    v = _vessel()
    t0 = datetime.now(UTC)
    jid = jobs.start(v, _polar(), _route(), t0, window_days=1.0, step_hours=6.0)
    with pytest.raises(DepartureTradeBusyError):
        jobs.start(v, _polar(), _route(), t0, window_days=1.0, step_hours=6.0)
    jobs.wait(jid)
    snap = jobs.snapshot(jid)
    assert snap is not None and snap["status"] == "done" and snap["result"]["route_name"] == "x"
    assert (tmp_path / f"departure_trade_{jid}.json").exists()
    again = DepartureTradeJobs(tmp_path).snapshot(jid)  # a restarted server
    assert again is not None and again["result"]["route_name"] == "x"
    assert DepartureTradeJobs(tmp_path).snapshot("nope") is None
    assert DepartureTradeJobs(tmp_path).snapshot("../x") is None


def test_job_error_is_reported(tmp_path: Path) -> None:
    async def boom(*_a: Any, **_k: Any) -> dict[str, Any]:
        raise RuntimeError("kaput")

    jobs = DepartureTradeJobs(tmp_path, runner=boom)
    jid = jobs.start(_vessel(), _polar(), _route(), datetime.now(UTC),
                     window_days=1.0, step_hours=6.0)
    jobs.wait(jid)
    snap = jobs.snapshot(jid)
    assert snap is not None and snap["status"] == "error" and "kaput" in snap["error"]


def test_endpoint_start_poll_and_busy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("multipart")
    from fastapi.testclient import TestClient

    sys.path.insert(0, str(ROOT))
    import backend.main as backend

    cfg = tmp_path / "config"
    shutil.copytree(ROOT / "config", cfg,
                    ignore=shutil.ignore_patterns("fleet.json", "papers.toml", "comms.toml"))
    monkeypatch.setattr(backend, "CONFIG_DIR", cfg)
    monkeypatch.setattr(
        backend, "_TRADE", DepartureTradeJobs(tmp_path / "out", runner=_fake_runner))
    client = TestClient(backend.app)
    gpx = (FIXTURES / "nola_to_gulfport.gpx").read_bytes()
    files = {"route": ("r.gpx", gpx, "application/gpx+xml")}
    data = {"depart": "2030-01-01T07:00"}
    resp = client.post("/api/departure-trade", files=files, data=data)
    assert resp.status_code == 200, resp.text
    jid = resp.json()["id"]
    assert client.post("/api/departure-trade", files=files, data=data).status_code == 409
    for _ in range(50):
        snap = client.get(f"/api/departure-trade/{jid}").json()
        if snap["status"] != "running":
            break
        time.sleep(0.1)
    assert snap["status"] == "done"
    assert client.get("/api/departure-trade/zzz").status_code == 404
    bad = client.post("/api/departure-trade", files=files, data={**data, "step_hours": "0"})
    assert bad.status_code == 400


def test_sweep_waits_out_a_429_and_retries() -> None:
    from passage_planner.sweep import sweep_departures

    calls = {"n": 0}
    net = Net()

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, json={"reason": "slow down"})
        return net.handle(request)

    async def go() -> Any:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            return await sweep_departures(
                _vessel(), _polar(), _route(), _ANCHOR, window_days=0.01,
                models=("gfs_seamless",), client=http, throttle_retries=2,
                throttle_backoff_s=0.0,
            )

    result = asyncio.run(go())
    assert len(result.rows) == 1 and not result.failures
