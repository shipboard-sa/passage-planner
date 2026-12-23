"""Depth, clearance, and tide-gate assessment for a route.

Tides come from NOAA CO-OPS (everywhere in US waters). Charted depth is
best-effort from NOAA ENC where it has coverage, otherwise operator-supplied
via ``waypoint_depths.toml``. When the local chart store is populated,
obstacle checks use ENC/GEBCO/OSM data from disk with no network call.

Tidal currents also come from NOAA CO-OPS (separate station network).
"""

from __future__ import annotations

from .assess import assess_route
from .bathy import BathyClient
from .currents import CurrentsClient, bracketing_predictions, current_at_time, current_window
from .depths import depths_template, load_waypoint_depths
from .enc import EncClient
from .model import (
    ChartedDepth,
    CurrentPrediction,
    CurrentStation,
    CurrentWindow,
    HydroReport,
    TideExtreme,
    TideStation,
    TideWindow,
    WaypointHydro,
)
from .obstacles import ObstacleQuery
from .tides import TidesClient, bracketing_extremes, gate_windows, load_max_station_nm, tide_height

__all__ = [
    "BathyClient",
    "ChartedDepth",
    "CurrentPrediction",
    "CurrentStation",
    "CurrentWindow",
    "CurrentsClient",
    "EncClient",
    "HydroReport",
    "ObstacleQuery",
    "TideExtreme",
    "TideStation",
    "TideWindow",
    "TidesClient",
    "WaypointHydro",
    "assess_route",
    "bracketing_extremes",
    "bracketing_predictions",
    "current_at_time",
    "current_window",
    "depths_template",
    "gate_windows",
    "load_max_station_nm",
    "load_waypoint_depths",
    "tide_height",
]
