"""Query the locally stored GEBCO bathymetry grid for ocean depth.

Purpose: read the GEBCO 2024 netCDF grid from disk (downloaded by data_sync.py)
    to return depth at a point using bilinear interpolation — no network call.
Version: v1 (2026-11-11) - initial build for the chart data pipeline.
Scope: PRODUCTION - passage-planner hydro subsystem.
Architecture:
    Reads the GEBCO netCDF file with netCDF4. The grid has ~450 m resolution
    globally. Elevation values are negative for ocean floor (positive = land).
    This module returns depths as positive feet below sea level (same sign
    convention as the remote BathyClient).
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from ..errors import HydroError
from .model import METERS_TO_FEET

log = logging.getLogger("passage_planner.bathy_local")

try:
    import netCDF4
    _HAS_NC = True
except ImportError:
    _HAS_NC = False

try:
    import numpy as np
    _HAS_NUMPY = True
except ImportError:
    _HAS_NUMPY = False


class BathyLocalReader:
    """Read GEBCO netCDF grid from disk for offline bathymetry queries."""

    def __init__(self, gebco_dir: Path) -> None:
        if not _HAS_NC:
            raise HydroError("netCDF4 is not installed — run: pip install netCDF4")
        if not _HAS_NUMPY:
            raise HydroError("numpy is not installed — run: pip install numpy")
        self.gebco_dir = gebco_dir
        self._ds: Any = None
        self._lat: Any = None
        self._lon: Any = None
        self._elev: Any = None

    @property
    def available(self) -> bool:
        return self.gebco_dir.exists() and any(self.gebco_dir.glob("*.nc"))

    def _open(self) -> None:
        if self._ds is not None:
            return
        nc_files = sorted(self.gebco_dir.glob("*.nc"))
        if not nc_files:
            nc_files = sorted(self.gebco_dir.glob("**/*.nc"))
        if not nc_files:
            raise HydroError(f"no netCDF files in {self.gebco_dir}")
        ds = netCDF4.Dataset(str(nc_files[0]), "r")
        self._ds = ds
        self._lat = ds.variables["lat"][:]
        self._lon = ds.variables["lon"][:]
        self._elev = ds.variables["elevation"]

    def close(self) -> None:
        if self._ds is not None:
            self._ds.close()
            self._ds = None

    def depth_ft(self, lat: float, lon: float) -> float | None:
        if not self.available:
            return None
        try:
            self._open()
        except (HydroError, OSError) as exc:
            log.warning("GEBCO open failed: %s", exc)
            return None
        lat_arr = self._lat
        lon_arr = self._lon
        lat_idx = int(np.searchsorted(lat_arr, lat))
        lon_idx = int(np.searchsorted(lon_arr, lon))
        lat_idx = max(0, min(lat_idx, len(lat_arr) - 2))
        lon_idx = max(0, min(lon_idx, len(lon_arr) - 2))
        try:
            e00 = float(self._elev[lat_idx, lon_idx])
            e01 = float(self._elev[lat_idx, lon_idx + 1])
            e10 = float(self._elev[lat_idx + 1, lon_idx])
            e11 = float(self._elev[lat_idx + 1, lon_idx + 1])
        except (IndexError, TypeError):
            return None
        lat0 = float(lat_arr[lat_idx])
        lat1 = float(lat_arr[lat_idx + 1])
        lon0 = float(lon_arr[lon_idx])
        lon1 = float(lon_arr[lon_idx + 1])
        dlat = (lat - lat0) / (lat1 - lat0) if lat1 != lat0 else 0.0
        dlon = (lon - lon0) / (lon1 - lon0) if lon1 != lon0 else 0.0
        elev = (e00 * (1 - dlat) * (1 - dlon) + e01 * (1 - dlat) * dlon +
                e10 * dlat * (1 - dlon) + e11 * dlat * dlon)
        if elev >= 0:
            return None
        return abs(elev) * METERS_TO_FEET

    def depths_ft(self, points: list[tuple[float, float]]) -> list[float | None]:
        return [self.depth_ft(lat, lon) for lat, lon in points]
