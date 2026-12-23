"""Tests for the CLI wiring (forecast fetches are stubbed).

Purpose: Assert that CLI flags reach the briefing and its output files.
Version: v4 (2026-12-05) - the AIS destination warning from run_brief.
    v3 (2026-12-02) - distance-from-land wiring and `--no-land` (TODO-046b);
    the PC's chart store is not read.
    v2 (2026-12-02) - remote feeds the tests do not exercise are stubbed or
    switched off; the route-plan push is recorded by conftest, never sent.
Scope: PRODUCTION - part of the passage-planner test suite.
Architecture: cli.main() on the shipped config; network blocked by conftest.py.
Invocation: .venv/Scripts/python.exe -m pytest tests/test_cli.py
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from passage_planner import cli, service
from passage_planner.weather.model import ForecastPoint, RouteForecast

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "nola_to_gulfport.gpx"
ROOT = Path(__file__).resolve().parents[1]


def _fake_forecast(fixes, route_name: str) -> RouteForecast:
    pts = tuple(
        ForecastPoint(
            cumulative_nm=f.cumulative_nm, leg_index=f.leg_index, lat=f.lat, lon=f.lon,
            valid_time=f.eta, source="test", model="stub", provenance_tier="secondary",
            wind_speed_kn=12.0, wind_from_deg=150.0, wind_gust_kn=16.0, pressure_hpa=1015.0,
            wave_hs_m=0.7, wave_from_deg=150.0, wave_period_s=6.0, swell_hs_m=0.3,
        )
        for f in fixes
    )
    return RouteForecast(route_name=route_name, issued=datetime.now(UTC), points=pts)


class _NoChartStore:
    """Stands in for CoastChecker, so these tests never read the PC's chart store."""

    available = False

    def __init__(self, osm_water_dir: Path) -> None:
        pass


@pytest.fixture(autouse=True)
def _no_remote_feeds(monkeypatch: pytest.MonkeyPatch) -> None:
    """Feeds `brief` fetches unless told not to; the tests here do not exercise them."""
    monkeypatch.setattr(service, "fetch_synoptic_grids_sync", lambda *a, **kw: [])
    monkeypatch.setattr(service, "CoastChecker", _NoChartStore)


@pytest.mark.parametrize("skip", [False, True])
def test_brief_wires_distance_from_land(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, skip: bool
) -> None:
    pytest.importorskip("pyogrio.raw")
    from shapely.geometry import box
    from test_landdist import write_tiles

    from passage_planner.hydro.landdist import LandIndex

    chart = write_tiles(tmp_path, range(-91, -86), range(27, 32), [box(-92.0, 30.9, -85.0, 33.0)])

    class _Store(_NoChartStore):
        available = True

    load = LandIndex.load
    monkeypatch.setattr(service, "CoastChecker", _Store)
    monkeypatch.setattr(service.LandIndex, "load", lambda _dir, points: load(chart, points))
    monkeypatch.setattr(service, "fetch_route_forecast", _fake_forecast)
    monkeypatch.chdir(ROOT)
    depart = (datetime.now(UTC) + timedelta(days=1)).strftime("%Y-%m-%dT12:00Z")
    rc = cli.main([
        "brief", str(FIXTURE), "--depart", depart, "--no-tropical", "--no-tides",
        "--no-maintenance", "--no-papers", "--no-notices", "--out-dir", str(tmp_path),
        "--stem", "l", *(["--no-land"] if skip else []),
    ])
    assert rc == 0
    md = (tmp_path / "l.md").read_text(encoding="utf-8")
    assert ("5g. Distance from land" in md) is not skip


def test_brief_writes_three_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sa_pushes: list[dict[str, object]]
) -> None:
    monkeypatch.setattr(service, "fetch_route_forecast", _fake_forecast)
    monkeypatch.chdir(ROOT)  # so config/ and config/baseline.pol resolve

    depart = (datetime.now(UTC) + timedelta(days=1)).strftime("%Y-%m-%dT12:00Z")
    rc = cli.main([
        "brief", str(FIXTURE), "--depart", depart, "--to", "bahamas",
        "--crew", "Skipper,Mate", "--no-tropical", "--no-tides", "--no-maintenance",
        "--no-papers", "--no-notices", "--no-advisories", "--out-dir", str(tmp_path), "--stem", "t",
    ])
    assert rc == 0
    for ext in ("md", "html", "docx"):
        assert (tmp_path / f"t.{ext}").exists()
    md = (tmp_path / "t.md").read_text(encoding="utf-8")
    assert "# Passage Briefing" in md
    assert "Click2Clear" in md  # Bahamas CIQ
    assert "SV Steel Breeze" in md  # buddy boat from shipped config
    assert "CDT" in md or "CST" in md  # times are boat-local, not UTC
    # the shipped config pushes to Ship's Automation; conftest records it instead
    assert sa_pushes == [{"destination": None, "pob": 2}]


def test_brief_warns_when_the_ais_destination_is_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sa_pushes: list[dict[str, object]]
) -> None:
    monkeypatch.setattr(service, "fetch_route_forecast", _fake_forecast)
    monkeypatch.chdir(ROOT)
    results: list[service.BriefResult] = []

    def _keep(args):
        results.append(service.run_brief(args))
        return results[-1]

    monkeypatch.setattr(cli, "run_brief", _keep)
    depart = (datetime.now(UTC) + timedelta(days=1)).strftime("%Y-%m-%dT12:00Z")
    rc = cli.main([
        "brief", str(FIXTURE), "--depart", depart, "--destination", "Fort Myers, FL",
        "--no-tropical", "--no-tides", "--no-maintenance", "--no-papers", "--no-notices",
        "--no-advisories", "--no-land", "--out-dir", str(tmp_path), "--stem", "a",
    ])
    assert rc == 0
    assert sa_pushes[0]["destination"] == "Fort Myers, FL"  # the push itself cleans it
    assert results[0].ais_destination == "FORT MYERS FL"
    assert [w for w in results[0].warnings if w.startswith("AIS destination changed")]


def test_brief_wires_nga_notices(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from passage_planner.notices import NavWarning, NoticePosition, NoticeReport

    monkeypatch.setattr(service, "fetch_route_forecast", _fake_forecast)
    monkeypatch.chdir(ROOT)

    def _fake_notices(route, **kw):
        w = NavWarning(
            area="NAVAREA IV", number=7, year=2026, subregion="28",
            issued=datetime(2026, 9, 1, tzinfo=UTC), authority="NGA",
            text="GULF OF MEXICO.\nLIGHT 30-12.0N 089-00.0W UNLIT.",
            positions=(NoticePosition(30.2, -89.0),), closest_nm=4.0,
        )
        return NoticeReport(
            route_name=route.name, generated=datetime.now(UTC), corridor_nm=75.0,
            areas_checked=("NAVAREA IV", "HYDROLANT"), warnings=(w,), total_in_force=5,
        )

    monkeypatch.setattr(service, "fetch_nav_warnings_sync", _fake_notices)
    depart = (datetime.now(UTC) + timedelta(days=1)).strftime("%Y-%m-%dT12:00Z")
    rc = cli.main([
        "brief", str(FIXTURE), "--depart", depart, "--no-tropical", "--no-tides",
        "--no-maintenance", "--no-papers", "--out-dir", str(tmp_path), "--stem", "n",
    ])
    assert rc == 0
    md = (tmp_path / "n.md").read_text(encoding="utf-8")
    assert "5d. Navigational warnings" in md
    assert "NAVAREA IV 7/26" in md


def test_brief_wires_parker_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "fetch_route_forecast", _fake_forecast)
    monkeypatch.chdir(ROOT)

    parker_file = tmp_path / "parker.txt"
    parker_file.write_text(
        "Wx Update, E Caribbean, Mon15, 8am\n\n"
        "WIND:\nTrinidad-StVincent: E-SE@12-20g24k/3-5' today.\n",
        encoding="utf-8",
    )
    depart = (datetime.now(UTC) + timedelta(days=1)).strftime("%Y-%m-%dT12:00Z")
    rc = cli.main([
        "brief", str(FIXTURE), "--depart", depart, "--no-tropical", "--no-tides",
        "--no-maintenance", "--no-papers", "--no-notices", "--out-dir", str(tmp_path),
        "--stem", "p",
        "--parker-file", str(parker_file),
    ])
    assert rc == 0
    md = (tmp_path / "p.md").read_text(encoding="utf-8")
    assert "3d. Professional forecast" in md
    assert "[Professional Forecast: Marine Weather Center]" in md


def test_brief_omits_parker_section_without_the_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "fetch_route_forecast", _fake_forecast)
    monkeypatch.chdir(ROOT)
    depart = (datetime.now(UTC) + timedelta(days=1)).strftime("%Y-%m-%dT12:00Z")
    rc = cli.main([
        "brief", str(FIXTURE), "--depart", depart, "--no-tropical", "--no-tides",
        "--no-maintenance", "--no-papers", "--no-notices", "--out-dir", str(tmp_path),
        "--stem", "q",
    ])
    assert rc == 0
    md = (tmp_path / "q.md").read_text(encoding="utf-8")
    assert "3d. Professional forecast" not in md


def test_bad_depart_is_rejected() -> None:
    with pytest.raises(SystemExit):
        cli.main(["brief", str(FIXTURE), "--depart", "not-a-date"])


def test_missing_route_returns_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(ROOT)
    depart = (datetime.now(UTC) + timedelta(days=1)).strftime("%Y-%m-%dT12:00Z")
    rc = cli.main(["brief", str(tmp_path / "nope.gpx"), "--depart", depart, "--no-tropical"])
    assert rc == 1


# -- solve (weather-routing step 4, EXPERIMENTAL) ----------------------------


async def _fake_fetch_field(grid, times, route_name, *, config=None, cache_dir=None, client=None):
    from passage_planner.weather.field import Field
    from passage_planner.weather.model import ForecastPoint

    points = {
        cell: (ForecastPoint(
            cumulative_nm=0.0, leg_index=0, lat=cell[0], lon=cell[1], valid_time=times[0],
            source="test", model="stub", provenance_tier="secondary",
            wind_speed_kn=12.0, wind_from_deg=150.0,
        ),)
        for cell in grid
    }
    return Field(by_point=points)


def test_solve_writes_gpx(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(ROOT)
    monkeypatch.setattr(cli, "fetch_field", _fake_fetch_field)
    depart = (datetime.now(UTC) + timedelta(days=1)).strftime("%Y-%m-%dT12:00Z")
    out = tmp_path / "solved.gpx"
    rc = cli.main([
        "solve", str(FIXTURE), "--depart", depart, "--out", str(out),
        "--along-step-nm", "1000", "--cross-offsets-nm", "0",
    ])
    assert rc == 0
    text = out.read_text(encoding="utf-8")
    assert text.startswith("<?xml")
    assert "<rte>" in text


def test_solve_reports_field_fetch_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from passage_planner.errors import WeatherFetchError

    monkeypatch.chdir(ROOT)

    async def _raise(*a, **k):
        raise WeatherFetchError("rate limited")

    monkeypatch.setattr(cli, "fetch_field", _raise)
    depart = (datetime.now(UTC) + timedelta(days=1)).strftime("%Y-%m-%dT12:00Z")
    rc = cli.main(["solve", str(FIXTURE), "--depart", depart])
    assert rc == 1


# -- sweep (weather-routing step 5, EXPERIMENTAL) -----------------------------


def test_sweep_writes_markdown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from passage_planner.sweep import SweepResult, SweepRow

    async def _fake_sweep(vessel, polar, route, start, *, window_days, step_hours, models, **k):
        row = SweepRow(
            depart=start, model=models[0], eta=start + timedelta(hours=10),
            duration_h=10.0, total_nm=100.0, fuel_gal=20.0, fuel_shortfall=False,
            peak_wind_kn=15.0, sailing_fraction=0.5, warning_count=0,
        )
        return SweepResult(
            route_name=route.name, window_start=start, window_end=start, rows=(row,),
        )

    monkeypatch.chdir(ROOT)
    monkeypatch.setattr(cli, "sweep_departures", _fake_sweep)
    depart = (datetime.now(UTC) + timedelta(days=1)).strftime("%Y-%m-%dT12:00Z")
    out = tmp_path / "sweep.md"
    rc = cli.main(["sweep", str(FIXTURE), "--depart", depart, "--out", str(out)])
    assert rc == 0
    text = out.read_text(encoding="utf-8")
    assert "Departure-window sweep" in text


def test_sweep_rejects_empty_models(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(ROOT)
    depart = (datetime.now(UTC) + timedelta(days=1)).strftime("%Y-%m-%dT12:00Z")
    with pytest.raises(SystemExit):
        cli.main(["sweep", str(FIXTURE), "--depart", depart, "--models", " , "])


def test_brief_stop_flags_name_the_leg_breaks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(service, "fetch_route_forecast", _fake_forecast)
    monkeypatch.chdir(ROOT)
    depart = (datetime.now(UTC) + timedelta(days=1)).strftime("%Y-%m-%dT12:00Z")
    rc = cli.main([
        "brief", str(ROOT / "tests" / "fixtures" / "nola_to_tampa_dense.gpx"),
        "--depart", depart, "--no-tropical", "--no-tides", "--no-maintenance", "--no-papers",
        "--no-notices", "--out-dir", str(tmp_path), "--stem", "s",
        "--stop", "Cat Island, Mississippi (United States)", "--stop", "Atlantis",
    ])
    assert rc == 0
    md = (tmp_path / "s.md").read_text(encoding="utf-8")
    assert "### Leg 1: New Orleans → Cat Island" in md
    assert "Atlantis (not on the arrival list)" in md
    assert "no leg break at stop Atlantis" in capsys.readouterr().err
