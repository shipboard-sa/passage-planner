"""Departure-trade: the departure sweep across models plus ensemble spread and advisory notes.

Purpose: answer "which departure time?" for a route and window - per departure and per model
    the arrival, peak wind, wave height/period, motoring hours and fuel; per departure the
    ECMWF (51) and GFS (31) ensemble spread (p10/p50/p90 of peak wind, duration, arrival,
    worst case = p90); and ADVISORY notes (wind over 30 kn, seas over 15 ft, with the share
    of ensemble members over the wind limit). A note never hides, blocks or ranks down a
    departure (RT-D-26).
Version: v1 (2026-12-23) - RT-D-25..28, TODO-430.
Scope: PRODUCTION - passage-planner; the backend's /api/departure-trade endpoints call it and the
    frontend's DepartureTrade page shows its JSON.
Architecture: reuses `sweep.sweep_departures` unchanged for the deterministic grid (the solver
    is not rewritten); adds `fetch_ensemble_field` (Open-Meteo ensemble API, one request per
    model per 40 locations for the WHOLE window, cached on disk), one `analysis.analyze` pass
    per member per departure (wind only - the ensemble API carries no wave data), and
    `DepartureTradeJobs`, a background-thread job registry shaped like research_jobs.py.
Invocation: imported by backend/main.py; tests call `run_departure_trade` with an
    httpx.MockTransport client. No CLI.

Ensemble facts (checked against api responses 2026-12-23, not assumed): endpoint
``ensemble-api.open-meteo.com/v1/ensemble``; model ids ``ecmwf_ifs025`` (control + 50 members)
and ``gfs025`` (control + 30); hourly keys ``wind_speed_10m`` (control) and
``wind_speed_10m_memberNN``; wave_height returns all-null there, so the seas note uses the
deterministic marine forecast only and says so. Free tier (provider's pricing page): 600
calls/min, 5,000/h, 10,000/day, non-commercial use, CC BY 4.0 attribution. A full job
makes about 84 deterministic + 2-4 ensemble requests and caches the ensemble payloads.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import threading
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from .analysis import analyze
from .config import DepartureTradeConfig, VesselConfig
from .errors import RoutingError, WeatherFetchError, WeatherParseError
from .passage import PassagePlan, TimedFix
from .polar import Polar
from .route import Route
from .sweep import SweepResult, SweepRow, candidate_departures, sweep_departures
from .weather.model import ForecastPoint, RouteForecast
from .weather.openmeteo import OpenMeteoClient, OpenMeteoConfig, _interp

ENSEMBLE_URL = "https://ensemble-api.open-meteo.com/v1/ensemble"
FT_PER_M = 3.28084
_CHUNK = 40
_SAMPLE_STEP_NM = 15.0
MODEL_LABEL = {
    "ecmwf_ifs025": "ECMWF ens",
    "gfs025": "GFS ens",
    "gfs_seamless": "GFS",
}


class DepartureTradeBusyError(RoutingError):
    """A departure-trade job is already running; only one at a time."""


# ---------------------------------------------------------------------------
# statistics
# ---------------------------------------------------------------------------


def percentile(values: Sequence[float], pct: float) -> float:
    """Linear-interpolated percentile (``pct`` 0-100) of a non-empty sequence."""
    if not values:
        raise ValueError("percentile of an empty sequence")
    xs = sorted(values)
    if len(xs) == 1:
        return xs[0]
    k = (len(xs) - 1) * pct / 100.0
    lo = math.floor(k)
    hi = math.ceil(k)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


# ---------------------------------------------------------------------------
# ensemble fetch
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class EnsembleField:
    """One model's ensemble wind at the route sample locations over the window.

    ``members[loc][member]`` = (speed_kn, direction_deg, gust_kn) hourly series on ``times``."""

    model: str
    times: list[datetime]
    members: list[dict[str, tuple[list[float | None], list[float | None], list[float | None]]]]


def _vals(hourly: dict[str, Any], key: str) -> list[float | None]:
    raw = hourly.get(key)
    if not isinstance(raw, list):
        return []
    return [float(v) if isinstance(v, int | float) else None for v in raw]


def parse_ensemble_payload(model: str, payload: object, n_loc: int) -> EnsembleField:
    """Open-Meteo returns one object for one location, a list for several."""
    raw_blocks: list[Any] = payload if isinstance(payload, list) else [payload]
    if len(raw_blocks) != n_loc or not all(isinstance(b, dict) for b in raw_blocks):
        raise WeatherParseError(f"ensemble {model}: expected {n_loc} location blocks")
    blocks: list[dict[str, Any]] = raw_blocks
    times: list[datetime] = []
    out: list[dict[str, tuple[list[float | None], list[float | None], list[float | None]]]] = []
    for block in blocks:
        hourly = block.get("hourly")
        if not isinstance(hourly, dict) or not isinstance(hourly.get("time"), list):
            raise WeatherParseError(f"ensemble {model}: no hourly block")
        times = [
            datetime.fromisoformat(str(t)).replace(tzinfo=UTC) for t in hourly["time"]
        ]
        members: dict[str, tuple[list[float | None], list[float | None], list[float | None]]] = {}
        for key in hourly:
            if not key.startswith("wind_speed_10m"):
                continue
            suffix = key[len("wind_speed_10m"):]
            members[suffix or "_control"] = (
                _vals(hourly, key),
                _vals(hourly, "wind_direction_10m" + suffix),
                _vals(hourly, "wind_gusts_10m" + suffix),
            )
        out.append(members)
    return EnsembleField(model=model, times=times, members=out)


def _merge_fields(model: str, parts: list[EnsembleField]) -> EnsembleField:
    members: list[dict[str, tuple[list[float | None], list[float | None], list[float | None]]]] = []
    for part in parts:
        members.extend(part.members)
    return EnsembleField(model=model, times=parts[0].times, members=members)


async def fetch_ensemble_field(
    model: str,
    locations: list[tuple[float, float]],
    start_day: str,
    end_day: str,
    *,
    client: httpx.AsyncClient,
    cache_dir: Path | None,
    ttl_h: float,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> EnsembleField:
    """Ensemble wind for every location, whole window, one request per 40 locations.
    The raw payload is cached under ``cache_dir`` for ``ttl_h`` hours (runs update every 6 h)."""
    parts: list[EnsembleField] = []
    api = OpenMeteoClient(config=OpenMeteoConfig(model=model))
    for i in range(0, len(locations), _CHUNK):
        chunk = locations[i:i + _CHUNK]
        params = {
            "latitude": ",".join(f"{lat:.4f}" for lat, _ in chunk),
            "longitude": ",".join(f"{lon:.4f}" for _, lon in chunk),
            "hourly": "wind_speed_10m,wind_direction_10m,wind_gusts_10m",
            "wind_speed_unit": "kn", "timezone": "UTC",
            "start_date": start_day, "end_date": end_day, "models": model,
        }
        payload = _cache_read(cache_dir, params, ttl_h, now())
        if payload is None:
            payload = await api.get_json(client, ENSEMBLE_URL, params)
            _cache_write(cache_dir, params, payload)
        parts.append(parse_ensemble_payload(model, payload, len(chunk)))
    return _merge_fields(model, parts)


def _cache_path(cache_dir: Path, params: dict[str, str]) -> Path:
    key = hashlib.sha1(json.dumps(params, sort_keys=True).encode()).hexdigest()[:16]
    return cache_dir / f"ensemble_{params['models']}_{key}.json"


def _cache_read(
    cache_dir: Path | None, params: dict[str, str], ttl_h: float, now: datetime
) -> object | None:
    if cache_dir is None or ttl_h <= 0.0:
        return None
    path = _cache_path(cache_dir, params)
    try:
        if now.timestamp() - path.stat().st_mtime > ttl_h * 3600.0:
            return None
        cached: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return cached


def _cache_write(cache_dir: Path | None, params: dict[str, str], payload: object) -> None:
    if cache_dir is None:
        return
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        _cache_path(cache_dir, params).write_text(json.dumps(payload), encoding="utf-8")
    except OSError:
        pass  # a cache that cannot be written only costs a refetch


# ---------------------------------------------------------------------------
# per-member solves
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MemberResult:
    peak_wind_kn: float
    duration_h: float
    eta: datetime


def member_results(
    vessel: VesselConfig,
    polar: Polar,
    route: Route,
    depart: datetime,
    field_: EnsembleField,
) -> list[MemberResult]:
    """One `analyze()` pass per ensemble member for one departure. A member with a missing
    wind value anywhere on the route (e.g. beyond the model's range) is skipped."""
    plan = PassagePlan(
        route=route, depart_utc=depart, planning_speed_kn=vessel.performance.fleet_target_avg_kn
    )
    fixes = plan.sample_fixes(_SAMPLE_STEP_NM)
    names = sorted(field_.members[0]) if field_.members else []
    out: list[MemberResult] = []
    for name in names:
        points = _member_points(fixes, field_, name)
        if points is None:
            continue
        forecast = RouteForecast(route.name, depart, tuple(points))
        result = analyze(vessel, plan, forecast, polar)
        out.append(MemberResult(result.peak_wind_kn, result.duration_h, result.eta))
    return out


def _member_points(
    fixes: list[TimedFix], field_: EnsembleField, name: str
) -> list[ForecastPoint] | None:
    points: list[ForecastPoint] = []
    for fix, per_loc in zip(fixes, _locations_for(fixes, field_), strict=True):
        series = per_loc.get(name)
        if series is None:
            return None
        speed = _interp(field_.times, series[0], fix.eta)
        direction = _interp(field_.times, series[1], fix.eta)
        gust = _interp(field_.times, series[2], fix.eta)
        if speed is None or direction is None:
            return None
        points.append(ForecastPoint(
            cumulative_nm=fix.cumulative_nm, leg_index=fix.leg_index, lat=fix.lat, lon=fix.lon,
            valid_time=fix.eta.astimezone(UTC), source="open-meteo", model=field_.model,
            provenance_tier="secondary", wind_speed_kn=speed, wind_from_deg=direction,
            wind_gust_kn=gust,
        ))
    return points


def _locations_for(
    fixes: list[TimedFix], field_: EnsembleField
) -> list[dict[str, tuple[list[float | None], list[float | None], list[float | None]]]]:
    if len(field_.members) != len(fixes):
        raise WeatherParseError("ensemble locations do not match the route samples")
    return field_.members


# ---------------------------------------------------------------------------
# advisory notes (never a gate)
# ---------------------------------------------------------------------------


def _spread(values: list[float]) -> dict[str, float]:
    return {p: round(percentile(values, v), 1) for p, v in (("p10", 10), ("p50", 50), ("p90", 90))}


def ensemble_stats(
    members: list[MemberResult], cfg: DepartureTradeConfig
) -> dict[str, Any]:
    """Spread of one set of members; empty dict-with-zero-members if none were usable."""
    if not members:
        return {"n_members": 0}
    arrivals = [m.eta.timestamp() for m in members]
    winds = [m.peak_wind_kn for m in members]
    pct = cfg.worst_case_percentile
    return {
        "n_members": len(members),
        "peak_wind_kn": _spread(winds),
        "duration_h": _spread([m.duration_h for m in members]),
        "arrival": {
            p: datetime.fromtimestamp(percentile(arrivals, v), UTC).isoformat()
            for p, v in (("p10", 10), ("p50", 50), ("p90", 90))
        },
        "worst_case": {
            "percentile": pct,
            "peak_wind_kn": round(percentile(winds, pct), 1),
            "duration_h": round(percentile([m.duration_h for m in members], pct), 1),
            "arrival": datetime.fromtimestamp(percentile(arrivals, pct), UTC).isoformat(),
        },
        "share_wind_over": round(
            100.0 * sum(1 for w in winds if w > cfg.advisory_wind_kn) / len(winds), 1
        ),
    }


def advisory_notes(
    cfg: DepartureTradeConfig,
    rows: dict[str, dict[str, Any]],
    ensemble: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Notes for one departure. Wind: raised when a deterministic run's peak wind exceeds the
    limit, or the pooled ensemble worst case (p90) does; always quotes the share of ensemble
    members over the limit. Seas: raised on a deterministic run's wave height (the ensemble
    carries no wave data). These are information; nothing is excluded."""
    notes: list[dict[str, Any]] = []
    wind_models = [
        m for m, r in rows.items() if r["peak_wind_kn"] is not None
        and r["peak_wind_kn"] > cfg.advisory_wind_kn
    ]
    pooled = ensemble.get("all", {})
    worst = pooled.get("worst_case", {}).get("peak_wind_kn")
    worst_over = worst is not None and worst > cfg.advisory_wind_kn
    if wind_models or worst_over:
        shares = {
            m: s["share_wind_over"] for m, s in ensemble.items()
            if m != "all" and s.get("n_members")
        }
        parts = [f"forecast wind over {cfg.advisory_wind_kn:g} kn"]
        if wind_models:
            peak = max(rows[m]["peak_wind_kn"] for m in wind_models)
            names = ", ".join(MODEL_LABEL.get(m, m) for m in wind_models)
            parts.append(f"peak {peak:.0f} kn in {names}")
        if shares:
            parts.append(
                "ensemble members over the limit: "
                + ", ".join(f"{MODEL_LABEL.get(m, m)} {v:g}%" for m, v in shares.items())
            )
        if worst_over:
            parts.append(f"worst case (p{cfg.worst_case_percentile:g}) {worst:.0f} kn")
        notes.append({"kind": "wind", "text": "Advisory: " + "; ".join(parts),
                      "limit": cfg.advisory_wind_kn, "share_over_pct": shares or None})
    seas_models = [
        m for m, r in rows.items() if r["peak_wave_hs_ft"] is not None
        and r["peak_wave_hs_ft"] > cfg.advisory_seas_ft
    ]
    if seas_models:
        peak = max(rows[m]["peak_wave_hs_ft"] for m in seas_models)
        notes.append({
            "kind": "seas",
            "text": (
                f"Advisory: forecast seas over {cfg.advisory_seas_ft:g} ft; peak {peak:.0f} ft in "
                f"{', '.join(MODEL_LABEL.get(m, m) for m in seas_models)} "
                "(ensemble sea state not available)"
            ),
            "limit": cfg.advisory_seas_ft, "share_over_pct": None,
        })
    return notes


# ---------------------------------------------------------------------------
# result assembly
# ---------------------------------------------------------------------------


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat()


def _row_dict(row: SweepRow, cfg: DepartureTradeConfig) -> dict[str, Any]:
    hs_ft = None if row.peak_wave_hs_m is None else round(row.peak_wave_hs_m * FT_PER_M, 1)
    return {
        "eta": _iso(row.eta), "duration_h": round(row.duration_h, 1),
        "peak_wind_kn": round(row.peak_wind_kn, 1),
        "peak_wave_hs_ft": hs_ft,
        "peak_wave_period_s": None if row.peak_wave_period_s is None
        else round(row.peak_wave_period_s, 1),
        "motor_h": round(row.motor_h, 1), "fuel_gal": round(row.fuel_gal, 1),
        "fuel_shortfall": row.fuel_shortfall, "sail_pct": round(row.sailing_fraction * 100.0),
        "warnings": row.warning_count,
        "over_wind": row.peak_wind_kn > cfg.advisory_wind_kn,
        "over_seas": hs_ft is not None and hs_ft > cfg.advisory_seas_ft,
    }


def assemble_result(
    sweep: SweepResult,
    ensembles: dict[str, dict[datetime, list[MemberResult]]],
    ensemble_errors: dict[str, str],
    cfg: DepartureTradeConfig,
    times: list[datetime],
) -> dict[str, Any]:
    """The JSON the page shows. Every candidate departure appears, whatever its notes."""
    departures: list[dict[str, Any]] = []
    for depart in times:
        rows = {r.model: _row_dict(r, cfg) for r in sweep.rows if r.depart == depart}
        ens: dict[str, dict[str, Any]] = {}
        pooled: list[MemberResult] = []
        for model, by_depart in ensembles.items():
            members = by_depart.get(depart, [])
            ens[model] = ensemble_stats(members, cfg)
            pooled.extend(members)
        if len(ensembles) > 1 and pooled:
            ens["all"] = ensemble_stats(pooled, cfg)
        elif len(ensembles) == 1 and pooled:
            ens["all"] = ens[next(iter(ensembles))]
        departures.append({
            "depart": _iso(depart), "rows": rows, "ensemble": ens,
            "worst_case": ens.get("all", {}).get("worst_case"),
            "advisories": advisory_notes(cfg, rows, ens),
        })
    return {
        "route_name": sweep.route_name,
        "window": {"start": _iso(sweep.window_start), "end": _iso(sweep.window_end)},
        "generated": _iso(datetime.now(UTC)),
        "thresholds": {
            "wind_kn": cfg.advisory_wind_kn, "seas_ft": cfg.advisory_seas_ft,
            "worst_case_percentile": cfg.worst_case_percentile,
        },
        "models": sorted({r.model for r in sweep.rows} | {f.model for f in sweep.failures}),
        "ensemble_models": list(ensembles),
        "departures": departures,
        "failures": [
            {"depart": _iso(f.depart), "model": f.model, "error": f.error}
            for f in sweep.failures
        ],
        "ensemble_errors": ensemble_errors,
        "notes": [
            "Advisory notes inform; no departure is excluded or ranked down by them.",
            "Ensemble runs are wind only: the Open-Meteo ensemble API returns no wave data, "
            "so seas notes come from the deterministic marine forecast.",
            "Weather: Open-Meteo (CC BY 4.0), non-commercial use.",
        ],
    }


# ---------------------------------------------------------------------------
# the run
# ---------------------------------------------------------------------------

ProgressFn = Callable[[str, int, int], None]


async def run_departure_trade(
    vessel: VesselConfig,
    polar: Polar,
    route: Route,
    start: datetime,
    *,
    window_days: float = 5.0,
    step_hours: float = 6.0,
    cfg: DepartureTradeConfig | None = None,
    client: httpx.AsyncClient | None = None,
    cache_dir: Path | None = None,
    throttle_backoff_s: float = 20.0,
    on_progress: ProgressFn | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Sweep, then ensemble, then assemble. A model whose ensemble cannot be fetched is
    reported in ``ensemble_errors`` and the rest of the page still renders."""
    cfg = cfg or vessel.departure_trade
    times = candidate_departures(start, window_days=window_days, step_hours=step_hours)
    own = client is None
    http = client or httpx.AsyncClient(timeout=20.0)
    progress = on_progress or (lambda phase, done, total: None)
    try:
        sweep = await sweep_departures(
            vessel, polar, route, start, window_days=window_days, step_hours=step_hours,
            models=cfg.sweep_models, client=http, pace_s=cfg.sweep_pace_s,
            throttle_retries=2, throttle_backoff_s=throttle_backoff_s,
            on_progress=lambda d, t: progress("sweep", d, t), should_stop=should_stop,
        )
        ensembles: dict[str, dict[datetime, list[MemberResult]]] = {}
        errors: dict[str, str] = {}
        first = PassagePlan(
            route=route, depart_utc=times[0],
            planning_speed_kn=vessel.performance.fleet_target_avg_kn,
        ).sample_fixes(_SAMPLE_STEP_NM)
        locations = [(f.lat, f.lon) for f in first]
        last = PassagePlan(
            route=route, depart_utc=times[-1],
            planning_speed_kn=vessel.performance.fleet_target_avg_kn,
        ).sample_fixes(_SAMPLE_STEP_NM)
        start_day = times[0].astimezone(UTC).date().isoformat()
        end_day = (max(f.eta for f in last).astimezone(UTC) + timedelta(days=1)).date().isoformat()
        for i, model in enumerate(cfg.ensemble_models):
            if should_stop is not None and should_stop():
                break
            progress("ensemble", i, len(cfg.ensemble_models))
            try:
                fld = await fetch_ensemble_field(
                    model, locations, start_day, end_day, client=http,
                    cache_dir=cache_dir, ttl_h=cfg.ensemble_cache_hours,
                )
            except (WeatherFetchError, WeatherParseError) as exc:
                errors[model] = str(exc)
                continue
            by_depart: dict[datetime, list[MemberResult]] = {}
            for depart in times:
                by_depart[depart] = await asyncio.to_thread(
                    member_results, vessel, polar, route, depart, fld
                )
            ensembles[model] = by_depart
        progress("done", 1, 1)
        return assemble_result(sweep, ensembles, errors, cfg, times)
    finally:
        if own:
            await http.aclose()


# ---------------------------------------------------------------------------
# background jobs (same shape as research_jobs.ResearchJobs)
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class TradeJob:
    id: str
    started_at: datetime
    params: dict[str, Any]
    status: str = "running"  # running | done | cancelled | error
    phase: str = "sweep"
    done: int = 0
    total: int = 0
    error: str | None = None
    result: dict[str, Any] | None = None
    finished_at: datetime | None = None
    cancel: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None


class DepartureTradeJobs:
    """Job index: one active job at a time; finished results are also saved as
    ``<out_dir>/departure_trade_<id>.json`` so a restart does not lose them."""

    def __init__(self, out_dir: Path, *, cache_dir: Path | None = None,
                 runner: Callable[..., Any] = run_departure_trade) -> None:
        self._out_dir = out_dir
        self._cache_dir = cache_dir
        self._runner = runner
        self._jobs: dict[str, TradeJob] = {}
        self._lock = threading.Lock()

    def start(
        self, vessel: VesselConfig, polar: Polar, route: Route, depart: datetime,
        *, window_days: float, step_hours: float, params: dict[str, Any] | None = None,
    ) -> str:
        with self._lock:
            if any(j.status == "running" for j in self._jobs.values()):
                raise DepartureTradeBusyError("a departure-trade job is already running")
            job = TradeJob(
                id=uuid.uuid4().hex[:12], started_at=datetime.now(UTC),
                params=dict(params or {}),
            )
            job.thread = threading.Thread(
                target=self._run, name=f"departure-trade-{job.id}", daemon=True,
                args=(job, vessel, polar, route, depart, window_days, step_hours),
            )
            self._jobs[job.id] = job
            job.thread.start()
        return job.id

    def cancel(self, job_id: str) -> bool:
        job = self._jobs.get(job_id)
        if job is None:
            return False
        job.cancel.set()
        return True

    def snapshot(self, job_id: str) -> dict[str, Any] | None:
        job = self._jobs.get(job_id)
        if job is None:
            return self._load_saved(job_id)
        with self._lock:
            return {
                "id": job.id, "status": job.status, "phase": job.phase,
                "done": job.done, "total": job.total, "error": job.error,
                "started_at": job.started_at.isoformat(),
                "finished_at": job.finished_at.isoformat() if job.finished_at else None,
                "params": job.params, "result": job.result,
            }

    def wait(self, job_id: str, timeout: float = 10.0) -> None:
        job = self._jobs.get(job_id)
        if job is not None and job.thread is not None:
            job.thread.join(timeout)

    def _load_saved(self, job_id: str) -> dict[str, Any] | None:
        if not job_id.isalnum():
            return None
        path = self._out_dir / f"departure_trade_{job_id}.json"
        try:
            result = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return {"id": job_id, "status": "done", "phase": "done", "done": 1, "total": 1,
                "error": None, "started_at": None, "finished_at": None, "params": {},
                "result": result}

    def _progress(self, job: TradeJob, phase: str, done: int, total: int) -> None:
        with self._lock:
            job.phase, job.done, job.total = phase, done, total

    def _run(
        self, job: TradeJob, vessel: VesselConfig, polar: Polar, route: Route,
        depart: datetime, window_days: float, step_hours: float,
    ) -> None:
        try:
            result = asyncio.run(self._runner(
                vessel, polar, route, depart, window_days=window_days, step_hours=step_hours,
                cache_dir=self._cache_dir,
                on_progress=lambda p, d, t: self._progress(job, p, d, t),
                should_stop=job.cancel.is_set,
            ))
            saved = False
            try:
                self._out_dir.mkdir(parents=True, exist_ok=True)
                (self._out_dir / f"departure_trade_{job.id}.json").write_text(
                    json.dumps(result), encoding="utf-8")
                saved = True
            except OSError:
                pass  # the in-memory result still serves the page
            with self._lock:
                job.result = result
                job.status = "cancelled" if job.cancel.is_set() else "done"
                job.finished_at = datetime.now(UTC)
                if not saved:
                    job.params["saved"] = False
        except Exception as exc:  # a worker thread must never die silently
            with self._lock:
                job.status, job.error = "error", f"{type(exc).__name__}: {exc}"
                job.finished_at = datetime.now(UTC)


__all__ = [
    "DepartureTradeBusyError", "DepartureTradeJobs", "EnsembleField", "MemberResult",
    "advisory_notes", "assemble_result", "ensemble_stats", "fetch_ensemble_field",
    "member_results", "parse_ensemble_payload", "percentile",
    "run_departure_trade",
]
