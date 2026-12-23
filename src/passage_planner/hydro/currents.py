"""NOAA CO-OPS tidal-current predictions.

Purpose: Fetch tidal-current predictions (max flood/ebb/slack events) from the
    NOAA CO-OPS API for inlet approach planning.
Version: v1 (2026-11-23)
Scope: PRODUCTION - tidal current data for the passage briefing.
Architecture: passage-planner hydro subpackage. Mirrors tides.py's pattern:
    station list cached on disk, nearest-station is a local great-circle search,
    predictions pulled per station per time window. Called by service.py and
    wired into the briefing's section 5 (depth/clearance/tide).
Invocation: imported by passage_planner.hydro; used via CurrentsClient.

The station list (~4400 current-prediction stations) is fetched once and cached
on disk; nearest-station is then a local great-circle search.  Predictions are
pulled as max-flood / max-ebb / slack events (interval=MAX_SLACK).

All times are UTC.  Velocities are in knots: positive = flood, negative = ebb.
"""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from ..errors import HydroFetchError
from ..geo import great_circle_nm
from .model import CurrentPrediction, CurrentStation, CurrentWindow

_STATIONS_URL = (
    "https://api.tidesandcurrents.noaa.gov/mdapi/prod/webapi/stations.json"
    "?type=currentpredictions"
)
_DATAGETTER_URL = "https://api.tidesandcurrents.noaa.gov/api/prod/datagetter"
_APP = "passage-planner"
_CACHE_MAX_AGE = timedelta(days=30)


class CurrentsClient:
    def __init__(
        self,
        *,
        cache_dir: str | Path = "var/cache",
        timeout_s: float = 20.0,
        http: httpx.Client | None = None,
    ) -> None:
        self._cache = Path(cache_dir) / "coops_current_stations.json"
        self._timeout = timeout_s
        self._http = http
        self._stations: list[dict[str, Any]] | None = None

    # -- stations ----------------------------------------------------

    def _client(self) -> tuple[httpx.Client, bool]:
        if self._http is not None:
            return self._http, False
        return httpx.Client(timeout=self._timeout), True

    def _load_stations(self) -> list[dict[str, Any]]:
        if self._stations is not None:
            return self._stations

        if self._cache.is_file():
            age = datetime.now(UTC).timestamp() - self._cache.stat().st_mtime
            if age < _CACHE_MAX_AGE.total_seconds():
                try:
                    cached: list[dict[str, Any]] = json.loads(
                        self._cache.read_text(encoding="utf-8")
                    )
                    self._stations = cached
                    return cached
                except (OSError, ValueError):
                    pass

        http, own = self._client()
        try:
            resp = http.get(_STATIONS_URL)
        except (httpx.TransportError, httpx.TimeoutException) as exc:
            raise HydroFetchError(
                f"CO-OPS current station list unreachable: {exc}"
            ) from exc
        finally:
            if own:
                http.close()
        if resp.status_code != 200:
            raise HydroFetchError(
                f"CO-OPS current station list: HTTP {resp.status_code}"
            )
        try:
            payload = resp.json()
        except ValueError as exc:
            raise HydroFetchError(
                "CO-OPS current station list: not JSON"
            ) from exc

        # Deduplicate by station ID, keeping only bin 1 (surface).
        seen: set[str] = set()
        stations: list[dict[str, Any]] = []
        for s in payload.get("stations", []):
            if s.get("lat") is None or s.get("lng") is None:
                continue
            sid = str(s["id"])
            if sid in seen:
                continue
            seen.add(sid)
            stations.append({
                "id": sid,
                "name": str(s.get("name", "")),
                "lat": float(s["lat"]),
                "lon": float(s["lng"]),
            })
        if not stations:
            raise HydroFetchError("CO-OPS current station list came back empty")
        try:
            self._cache.parent.mkdir(parents=True, exist_ok=True)
            self._cache.write_text(
                json.dumps(stations), encoding="utf-8"
            )
        except OSError:
            pass
        self._stations = stations
        return stations

    def nearest_station(
        self, lat: float, lon: float, *, max_nm: float = 50.0
    ) -> CurrentStation | None:
        """Find the nearest current-prediction station within *max_nm*."""
        best: dict[str, Any] | None = None
        best_nm = math.inf
        for s in self._load_stations():
            d = great_circle_nm(lat, lon, s["lat"], s["lon"])
            if d < best_nm:
                best, best_nm = s, d
        if best is None or best_nm > max_nm:
            return None
        return CurrentStation(
            station_id=best["id"],
            name=best["name"],
            lat=best["lat"],
            lon=best["lon"],
            distance_nm=round(best_nm, 1),
        )

    # -- predictions -----------------------------------------------

    def predictions(
        self,
        station_id: str,
        start: datetime,
        end: datetime,
    ) -> list[CurrentPrediction]:
        """Max flood/ebb/slack predictions covering [start, end], padded ±1 day."""
        s = (start.astimezone(UTC) - timedelta(days=1)).strftime("%Y%m%d")
        e = (end.astimezone(UTC) + timedelta(days=1)).strftime("%Y%m%d")
        params = {
            "product": "currents_predictions",
            "application": _APP,
            "station": station_id,
            "begin_date": s,
            "end_date": e,
            "interval": "MAX_SLACK",
            "units": "english",
            "time_zone": "gmt",
            "format": "json",
        }
        http, own = self._client()
        try:
            resp = http.get(_DATAGETTER_URL, params=params)
        except (httpx.TransportError, httpx.TimeoutException) as exc:
            raise HydroFetchError(
                f"CO-OPS current predictions unreachable: {exc}"
            ) from exc
        finally:
            if own:
                http.close()
        if resp.status_code != 200:
            raise HydroFetchError(
                f"CO-OPS current predictions: HTTP {resp.status_code}"
            )
        try:
            payload = resp.json()
        except ValueError as exc:
            raise HydroFetchError(
                "CO-OPS current predictions: not JSON"
            ) from exc
        if "error" in payload:
            raise HydroFetchError(
                f"CO-OPS: {payload['error'].get('message', 'error')}"
            )

        cp_data = payload.get("current_predictions", {})
        out: list[CurrentPrediction] = []
        for row in cp_data.get("cp", []):
            if not isinstance(row, dict):
                continue
            try:
                t = datetime.strptime(
                    str(row["Time"]), "%Y-%m-%d %H:%M"
                ).replace(tzinfo=UTC)
                ctype = str(row.get("Type", "")).lower()
                if ctype not in ("flood", "ebb", "slack"):
                    continue
                vel = float(row.get("Velocity_Major", 0))
                flood_dir = _int_or_none(row.get("meanFloodDir"))
                ebb_dir = _int_or_none(row.get("meanEbbDir"))
                bin_num = int(row.get("Bin", 1))
                depth = _float_or_none(row.get("Depth"))
                out.append(CurrentPrediction(
                    time=t,
                    type=ctype,
                    velocity_kn=vel,
                    flood_dir=flood_dir,
                    ebb_dir=ebb_dir,
                    bin_number=bin_num,
                    depth_ft=depth,
                ))
            except (KeyError, ValueError):
                continue
        out.sort(key=lambda x: x.time)
        return out


def _int_or_none(v: Any) -> int | None:
    if v is None:
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _float_or_none(v: Any) -> float | None:
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def bracketing_predictions(
    preds: list[CurrentPrediction],
    when: datetime,
    *,
    each_side: int = 3,
) -> tuple[CurrentPrediction, ...]:
    """The predictions bracketing *when*: up to *each_side* before and after."""
    when = when.astimezone(UTC)
    before = [p for p in preds if p.time <= when][-each_side:]
    after = [p for p in preds if p.time > when][:each_side]
    return tuple(before + after)


def current_at_time(
    preds: list[CurrentPrediction], when: datetime
) -> CurrentPrediction | None:
    """The prediction event nearest to *when*."""
    when = when.astimezone(UTC)
    if not preds:
        return None
    return min(preds, key=lambda p: abs((p.time - when).total_seconds()))


def current_window(
    station: CurrentStation,
    preds: list[CurrentPrediction],
    eta: datetime,
) -> CurrentWindow:
    """Build a CurrentWindow summarising the tidal current state at *eta*."""
    bracket = bracketing_predictions(preds, eta)
    nearest = current_at_time(preds, eta)
    return CurrentWindow(
        station=station,
        predictions=bracket,
        at_arrival=nearest,
    )
