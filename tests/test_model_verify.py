"""
Purpose: Tests for the model-accuracy logger (parsing, storage, scoring, update loop, report).
Version: v1 (2026-12-23)
Scope: PRODUCTION - part of the passage-planner test suite.
Architecture: exercises passage_planner.model_verify with injected `get` callables; no network.
Invocation: pytest tests/test_model_verify.py
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from passage_planner import model_verify as mv

NDBC = """#YY  MM DD hh mm WDIR WSPD GST  WVHT
#yr  mo dy hr mn degT m/s  m/s     m
2026 12 23 14 30  80  6.0  7.0    MM
2026 12 23 14 10  90  5.0  6.0    MM
2026 12 23 13 55 100  MM  MM    MM
2026 12 23 13 05 110  4.0  5.0    MM
2026 12 23 12 40 120  4.0  5.0    MM
"""


def test_parse_ndbc_hourly_pick_and_units() -> None:
    rows = mv.parse_ndbc(NDBC)
    by = {r[0]: r for r in rows}
    # 14:10 is closest to 14:00 (the 14:30 is 30 min off: outside the window)
    assert abs(by["2026-12-23T14:00"][1] - 5.0 * mv.MS_TO_KN) < 1e-9
    # 13:05 beats 12:40 for the 13:00 hour; the 13:55 reading has no wind and is dropped
    assert abs(by["2026-12-23T13:00"][1] - 4.0 * mv.MS_TO_KN) < 1e-9
    assert by["2026-12-23T13:00"][3] == 110
    assert "2026-12-23T12:00" not in by
    assert by["2026-12-23T14:00"][3] == 90


def test_parse_ndbc_skips_missing_and_junk() -> None:
    assert mv.parse_ndbc("#h\nbad line\n2026 12 23 14 00 MM MM MM\n") == []


def _payload(models: tuple[str, ...], leads: tuple[int, ...], hours: int = 48) -> dict[str, object]:
    times = [f"2026-12-{20 + h // 24:02d}T{h % 24:02d}:00" for h in range(hours)]
    h: dict[str, object] = {"time": times}
    for m in models:
        for d in leads:
            off = 2.0 if m == "gfs_seamless" else -1.0
            h[f"wind_speed_10m_previous_day{d}_{m}"] = [10.0 + off] * hours
            h[f"wind_direction_10m_previous_day{d}_{m}"] = [100] * hours
    return {"hourly": h}


def test_parse_previous_runs_keys() -> None:
    rows = mv.parse_previous_runs(_payload(("gfs_seamless", "ecmwf_ifs025"), (1, 3)),
                                  ("gfs_seamless", "ecmwf_ifs025"), (1, 3))
    assert len(rows) == 2 * 2 * 48
    assert ("gfs_seamless", 1, "2026-12-20T00:00", 12.0, 100) in rows


def test_score_pairs_bias_rmse_peak() -> None:
    rows = [(f"2026-12-20T{h:02d}:00", 12.0, 90.0, 10.0, 100.0) for h in range(24)]
    sc = mv.score_pairs(rows)
    assert sc.n == 24 and sc.bias == 2.0 and abs(sc.rmse or 0) == 2.0
    assert sc.dir_mae == 10.0 and sc.peak_days == 1 and sc.peak_bias == 2.0


def test_angle_wraps() -> None:
    assert mv._angle_diff(350, 10) == 20


def _cfg() -> mv.VerifyConfig:
    return mv.VerifyConfig(
        (
            mv.Station("A1", "One", "Gulf", 25.0, -89.0),
            mv.Station("B2", "Two", "Caribbean", 14.0, -76.0),
        ),
        ("gfs_seamless", "ecmwf_ifs025"), (1, 3),
    )


def _get(url: str, params: dict[str, str] | None) -> str:
    if "ndbc" in url:
        lines = ["#YY MM DD hh mm WDIR WSPD GST"]
        for day in (20, 21):
            for hr in range(24):
                lines.append(f"2026 12 {day} {hr:02d} 00 100 5.0 6.0")
        return "\n".join(lines)
    return json.dumps(_payload(("gfs_seamless", "ecmwf_ifs025"), (1, 3)))


def test_run_update_report_and_idempotent(tmp_path: Path) -> None:
    db = mv.open_db(tmp_path / "v.db")
    cfg = _cfg()
    res = mv.run_update(db, cfg, get=_get, now=datetime(2026, 12, 23, tzinfo=UTC), pause_s=0)
    assert all(err is None for *_, err in res)
    n1 = db.execute("SELECT COUNT(*) FROM fc").fetchone()[0]
    mv.run_update(db, cfg, get=_get, pause_s=0)
    assert db.execute("SELECT COUNT(*) FROM fc").fetchone()[0] == n1  # upsert, no growth
    table = mv.score_table(db, cfg)
    gfs = table["Gulf"][("gfs_seamless", 1)]
    # obs 5.0 m/s = 9.72 kn; forecast 12 kn
    assert gfs.n == 48 and abs((gfs.bias or 0) - (12.0 - 5.0 * mv.MS_TO_KN)) < 1e-6
    page = mv.render_report(db, cfg)
    assert "Gulf" in page and "Caribbean" in page
    assert "Bias = forecast minus observed" in page
    out = mv.write_report(db, cfg, tmp_path / "r" / "report.html")
    assert out.exists()


def test_failing_station_is_recorded_not_fatal(tmp_path: Path) -> None:
    db = mv.open_db(tmp_path / "v.db")

    def get(url: str, params: dict[str, str] | None) -> str:
        if "A1" in url or (params and params.get("latitude") == "25.0000"):
            raise RuntimeError("boom")
        return _get(url, params)

    res = mv.run_update(db, _cfg(), get=get, pause_s=0)
    assert res[0][3] is not None and res[1][3] is None
    assert db.execute("SELECT COUNT(*) FROM obs WHERE station='B2'").fetchone()[0] > 0


def test_too_few_pairs_shows_no_number(tmp_path: Path) -> None:
    db = mv.open_db(tmp_path / "v.db")
    mv.store_obs(db, "A1", [("2026-12-20T00:00", 10.0, None, 90.0)])
    mv.store_fc(db, "A1", [("gfs_seamless", 1, "2026-12-20T00:00", 12.0, 90.0)])
    page = mv.render_report(db, _cfg())
    assert "too few" in page


def test_load_config_real_file() -> None:
    cfg = mv.load_config(Path(__file__).resolve().parents[1] / "config" / "model_verify.toml")
    assert len(cfg.stations) == 11 and "ecmwf_ifs025" in cfg.models
