"""
Purpose: Log observed wind at NDBC stations along our itinerary next to what GFS and ECMWF
    forecast for the same hour at 1/2/3/5 days lead, and score each model (bias, RMSE, peak error).
Version: v1 (2026-12-23)
Scope: PRODUCTION - passage-planner subsystem (the owner 2026-12-23 gate, option B). Advisory data
    only; nothing in the solver, the sweep or the briefing reads it yet (no weights, no
    corrections - the owner 12-23).
Architecture: tools/model_verify.py calls run_update() nightly and write_report() on demand.
    State is one SQLite file (var/model_verify/verify.db, git-ignored). Observations come from
    NDBC realtime2 (last 45 days per station, so the log must be kept); forecasts come from
    the Open-Meteo Previous Runs API (value forecast N days before the valid time, up to ~90
    days back, so a first run backfills). All network access goes through injected `get`
    callables so tests never touch the network. Limitation: raw buoy/C-MAN wind is scored as
    reported - no height correction to 10 m (anemometer heights not recorded here).
Invocation: imported by tools/model_verify.py; no network at import.
"""

from __future__ import annotations

import html
import math
import sqlite3
import time
import tomllib
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

NDBC_URL = "https://www.ndbc.noaa.gov/data/realtime2/{id}.txt"
PREVIOUS_RUNS_URL = "https://previous-runs-api.open-meteo.com/v1/forecast"
MS_TO_KN = 1.0 / 0.514444
MAX_BACKFILL_DAYS = 90
TOP_OF_HOUR_WINDOW_MIN = 20  # an NDBC reading counts for an hour if within this of the hour
MIN_PAIRS = 30  # fewer matched hours than this: shown as "too few", never as a number
MIN_PEAK_DAYS = 10

TextGet = Callable[[str, dict[str, str] | None], str]


@dataclass(frozen=True)
class Station:
    id: str
    name: str
    area: str
    lat: float
    lon: float


@dataclass(frozen=True)
class VerifyConfig:
    stations: tuple[Station, ...]
    models: tuple[str, ...]
    lead_days: tuple[int, ...]


def load_config(path: Path) -> VerifyConfig:
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    stations = tuple(
        Station(str(s["id"]), str(s["name"]), str(s["area"]), float(s["lat"]), float(s["lon"]))
        for s in raw["station"]
    )
    return VerifyConfig(
        stations, tuple(str(m) for m in raw["models"]), tuple(int(d) for d in raw["lead_days"])
    )


def http_get(url: str, params: dict[str, str] | None = None) -> str:
    """Real GET with one retry on 429/5xx (Open-Meteo throttles bursts)."""
    last: httpx.Response | None = None
    for attempt in range(3):
        resp = httpx.get(url, params=params, timeout=60.0, follow_redirects=True)
        if resp.status_code < 400:
            return resp.text
        last = resp
        if resp.status_code not in (429, 500, 502, 503, 504):
            break
        time.sleep(10 * (attempt + 1))
    assert last is not None
    last.raise_for_status()
    return ""


# ---------------------------------------------------------------- store


def open_db(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS obs (
            station TEXT NOT NULL, valid_utc TEXT NOT NULL,
            wspd_kn REAL, gst_kn REAL, wdir REAL,
            PRIMARY KEY (station, valid_utc));
        CREATE TABLE IF NOT EXISTS fc (
            station TEXT NOT NULL, model TEXT NOT NULL, lead_d INTEGER NOT NULL,
            valid_utc TEXT NOT NULL, wspd_kn REAL, wdir REAL,
            PRIMARY KEY (station, model, lead_d, valid_utc));
        CREATE TABLE IF NOT EXISTS runs (
            ran_utc TEXT NOT NULL, station TEXT NOT NULL, obs_rows INTEGER,
            fc_rows INTEGER, error TEXT);
        """
    )
    return db


# ---------------------------------------------------------------- observations


def parse_ndbc(text: str) -> list[tuple[str, float | None, float | None, float | None]]:
    """NDBC realtime2 text -> hourly (valid_utc ISO, wind kn, gust kn, direction deg).

    Columns: YY MM DD hh mm WDIR WSPD GST ... ; "MM" = missing; speeds are m/s. For each
    hour the reading closest to the top of the hour within TOP_OF_HOUR_WINDOW_MIN is kept.
    """
    best: dict[datetime, tuple[float, tuple[float | None, float | None, float | None]]] = {}
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        f = line.split()
        if len(f) < 8:
            continue
        try:
            t = datetime(int(f[0]), int(f[1]), int(f[2]), int(f[3]), int(f[4]), tzinfo=UTC)
        except ValueError:
            continue
        hour = t.replace(minute=0)
        off = min(t.minute, 60 - t.minute)
        if t.minute > 30:
            hour += timedelta(hours=1)
        if off > TOP_OF_HOUR_WINDOW_MIN:
            continue

        def num(s: str, scale: float = 1.0) -> float | None:
            if s == "MM":
                return None
            try:
                return float(s) * scale
            except ValueError:
                return None

        vals = (num(f[6], MS_TO_KN), num(f[7], MS_TO_KN), num(f[5]))
        if vals[0] is None:
            continue
        if hour not in best or off < best[hour][0]:
            best[hour] = (off, vals)
    return [(h.strftime("%Y-%m-%dT%H:%M"), *v) for h, (_, v) in sorted(best.items())]


def store_obs(db: sqlite3.Connection, station: str, rows: Iterable[Any]) -> int:
    n = 0
    for valid, wspd, gst, wdir in rows:
        db.execute(
            "INSERT OR REPLACE INTO obs VALUES (?,?,?,?,?)", (station, valid, wspd, gst, wdir)
        )
        n += 1
    db.commit()
    return n


# ---------------------------------------------------------------- forecasts


def parse_previous_runs(
    payload: dict[str, Any], models: tuple[str, ...], leads: tuple[int, ...]
) -> list[tuple[str, int, str, float | None, float | None]]:
    """Open-Meteo previous-runs JSON -> (model, lead_d, valid_utc, wind kn, dir)."""
    hourly = payload["hourly"]
    times: list[str] = hourly["time"]
    out: list[tuple[str, int, str, float | None, float | None]] = []
    for m in models:
        for d in leads:
            spd = hourly.get(f"wind_speed_10m_previous_day{d}_{m}")
            if spd is None:
                continue
            dirs = hourly.get(f"wind_direction_10m_previous_day{d}_{m}") or [None] * len(times)
            for t, s, w in zip(times, spd, dirs, strict=True):
                if s is not None:
                    out.append((m, d, t, s, w))
    return out


def fetch_forecasts(
    get: TextGet, st: Station, cfg: VerifyConfig, past_days: int
) -> list[tuple[str, int, str, float | None, float | None]]:
    import json

    hourly = ",".join(
        f"{v}_previous_day{d}"
        for d in cfg.lead_days
        for v in ("wind_speed_10m", "wind_direction_10m")
    )
    params = {
        "latitude": f"{st.lat:.4f}", "longitude": f"{st.lon:.4f}", "hourly": hourly,
        "models": ",".join(cfg.models), "past_days": str(past_days), "forecast_days": "1",
        "wind_speed_unit": "kn", "timezone": "UTC",
    }
    payload = json.loads(get(PREVIOUS_RUNS_URL, params))
    if "hourly" not in payload:
        raise ValueError(f"Open-Meteo: {payload.get('reason', 'no hourly block')}")
    return parse_previous_runs(payload, cfg.models, cfg.lead_days)


def store_fc(db: sqlite3.Connection, station: str, rows: Iterable[Any]) -> int:
    n = 0
    for m, d, t, s, w in rows:
        db.execute("INSERT OR REPLACE INTO fc VALUES (?,?,?,?,?,?)", (station, m, d, t, s, w))
        n += 1
    db.commit()
    return n


# ---------------------------------------------------------------- update


def run_update(
    db: sqlite3.Connection,
    cfg: VerifyConfig,
    *,
    get: TextGet = http_get,
    now: datetime | None = None,
    pause_s: float = 1.0,
) -> list[tuple[str, int, int, str | None]]:
    """One nightly pass: every station's observations then forecasts. A station failing is
    recorded (runs table) and skipped - it never stops the others. Returns per-station results."""
    now = now or datetime.now(UTC)
    first = db.execute("SELECT COUNT(*) FROM fc").fetchone()[0] == 0
    past_days = MAX_BACKFILL_DAYS if first else 7
    results: list[tuple[str, int, int, str | None]] = []
    for st in cfg.stations:
        n_obs = n_fc = 0
        err: str | None = None
        try:
            n_obs = store_obs(db, st.id, parse_ndbc(get(NDBC_URL.format(id=st.id), None)))
        except Exception as exc:
            err = f"observations: {exc}"
        try:
            n_fc = store_fc(db, st.id, fetch_forecasts(get, st, cfg, past_days))
        except Exception as exc:
            err = (err + "; " if err else "") + f"forecasts: {exc}"
        db.execute(
            "INSERT INTO runs VALUES (?,?,?,?,?)",
            (now.strftime("%Y-%m-%dT%H:%MZ"), st.id, n_obs, n_fc, err),
        )
        db.commit()
        results.append((st.id, n_obs, n_fc, err))
        if pause_s:
            time.sleep(pause_s)
    return results


# ---------------------------------------------------------------- scoring


@dataclass(frozen=True)
class Score:
    n: int
    bias: float | None  # forecast - observed, kn
    rmse: float | None
    dir_mae: float | None
    peak_days: int
    peak_bias: float | None  # daily max forecast - daily max observed, kn


def _angle_diff(a: float, b: float) -> float:
    return abs((a - b + 180.0) % 360.0 - 180.0)


def score_pairs(rows: list[tuple[str, float, float | None, float, float | None]]) -> Score:
    """rows: (valid_utc, fc kn, fc dir, obs kn, obs dir)."""
    n = len(rows)
    if n == 0:
        return Score(0, None, None, None, 0, None)
    errs = [f - o for _, f, _, o, _ in rows]
    dirs = [_angle_diff(fd, od) for _, _, fd, _, od in rows if fd is not None and od is not None]
    by_day: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for t, f, _, o, _ in rows:
        by_day[t[:10]].append((f, o))
    peaks = [max(f for f, _ in v) - max(o for _, o in v) for v in by_day.values() if len(v) >= 18]
    return Score(
        n,
        sum(errs) / n,
        math.sqrt(sum(e * e for e in errs) / n),
        sum(dirs) / len(dirs) if dirs else None,
        len(peaks),
        sum(peaks) / len(peaks) if peaks else None,
    )


def load_pairs(
    db: sqlite3.Connection, station: str, model: str, lead: int
) -> list[tuple[str, float, float | None, float, float | None]]:
    cur = db.execute(
        """SELECT f.valid_utc, f.wspd_kn, f.wdir, o.wspd_kn, o.wdir
           FROM fc f JOIN obs o ON o.station=f.station AND o.valid_utc=f.valid_utc
           WHERE f.station=? AND f.model=? AND f.lead_d=?
             AND f.wspd_kn IS NOT NULL AND o.wspd_kn IS NOT NULL
           ORDER BY f.valid_utc""",
        (station, model, lead),
    )
    return [tuple(r) for r in cur.fetchall()]


def score_table(
    db: sqlite3.Connection, cfg: VerifyConfig
) -> dict[str, dict[tuple[str, int], Score]]:
    """area -> (model, lead) -> Score, pooling the area's stations."""
    out: dict[str, dict[tuple[str, int], Score]] = {}
    areas: dict[str, list[Station]] = defaultdict(list)
    for s in cfg.stations:
        areas[s.area].append(s)
    for area, sts in areas.items():
        out[area] = {}
        for m in cfg.models:
            for d in cfg.lead_days:
                pairs: list[tuple[str, float, float | None, float, float | None]] = []
                peak_days: list[float] = []
                for s in sts:
                    p = load_pairs(db, s.id, m, d)
                    pairs.extend(p)
                    sc = score_pairs(p)
                    if sc.peak_bias is not None:
                        peak_days.extend([sc.peak_bias] * sc.peak_days)
                sc = score_pairs(pairs)
                pb = sum(peak_days) / len(peak_days) if peak_days else None
                out[area][(m, d)] = Score(sc.n, sc.bias, sc.rmse, sc.dir_mae, len(peak_days), pb)
    return out


def _fmt(v: float | None, enough: bool, signed: bool = False) -> str:
    if v is None or not enough:
        return "too few"
    return f"{v:+.1f}" if signed else f"{v:.1f}"


def render_report(
    db: sqlite3.Connection, cfg: VerifyConfig, now: datetime | None = None
) -> str:
    now = now or datetime.now(UTC)
    table = score_table(db, cfg)
    span = db.execute("SELECT MIN(valid_utc), MAX(valid_utc), COUNT(*) FROM obs").fetchone()
    last = db.execute("SELECT MAX(ran_utc) FROM runs").fetchone()[0]
    fails = db.execute(
        "SELECT station, error FROM runs WHERE ran_utc=? AND error IS NOT NULL", (last,)
    ).fetchall() if last else []
    e = html.escape
    parts = [
        "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
        "<title>Model accuracy log</title>",
        "<style>body{font:15px/1.5 system-ui,Segoe UI,sans-serif;max-width:1000px;"
        "margin:24px auto;padding:0 16px}"
        "table{border-collapse:collapse;width:100%;margin:8px 0;font-size:13.5px}"
        "th,td{border:1px solid #ccc;padding:4px 8px;text-align:right}th{background:#eef2f6}"
        "td:first-child,th:first-child{text-align:left}small{color:#555}</style></head><body>",
        "<h1>Model accuracy log - wind vs NDBC buoys</h1>",
        f"<small>Generated {now:%Y-%m-%d %H:%MZ}. Observations: {span[2]} hours"
        f" ({e(str(span[0]))} to {e(str(span[1]))}). Last update run: {e(str(last))}."
        " Advisory only - nothing in routing uses these numbers.</small>",
        "<p>Bias = forecast minus observed wind speed in knots (negative = model too light). "
        "Peak bias = daily maximum forecast minus daily maximum observed. Lead = how many days "
        f"before the valid hour the forecast was issued. Cells need {MIN_PAIRS} matched hours "
        f"(peak: {MIN_PEAK_DAYS} days) or they read 'too few'. Raw buoy wind, no height "
        "correction to 10 m. Areas pool their stations; one front is not a sample.</p>",
    ]
    if fails:
        parts.append("<p><b>Stations failing in the last run:</b> " + "; ".join(
            f"{e(s)}: {e(str(x))}" for s, x in fails) + "</p>")
    for area, rows in table.items():
        sts = ", ".join(s.id for s in cfg.stations if s.area == area)
        parts.append(f"<h2>{e(area)} <small>({e(sts)})</small></h2>"
                     "<table><tr><th>Model</th><th>Lead (d)</th>"
                     "<th>Hours</th><th>Bias kn</th><th>RMSE kn</th><th>Dir MAE deg</th>"
                     "<th>Peak days</th><th>Peak bias kn</th></tr>")
        for (m, d), sc in rows.items():
            ok = sc.n >= MIN_PAIRS
            okp = sc.peak_days >= MIN_PEAK_DAYS
            parts.append(
                f"<tr><td>{e(m)}</td><td>{d}</td><td>{sc.n}</td><td>{_fmt(sc.bias, ok, True)}</td>"
                f"<td>{_fmt(sc.rmse, ok)}</td><td>{_fmt(sc.dir_mae, ok)}</td>"
                f"<td>{sc.peak_days}</td>"
                f"<td>{_fmt(sc.peak_bias, okp, True)}</td></tr>"
            )
        parts.append("</table>")
    parts.append("</body></html>")
    return "".join(parts)


def write_report(db: sqlite3.Connection, cfg: VerifyConfig, out: Path) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_report(db, cfg), encoding="utf-8")
    return out
