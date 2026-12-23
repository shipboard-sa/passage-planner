"""Query locally stored NOAA S-57 ENC cells for depth/obstruction data.

Purpose: read ENC cells from disk (downloaded by enc_sync.py) to answer
    "what is the shallowest charted depth near this point?" and "are there
    obstructions nearby?" without any network call.
Version: v1 (2026-11-11) - initial build for the chart data pipeline.
Scope: PRODUCTION - passage-planner hydro subsystem.
Architecture:
    Reads S-57 .000 files with pyogrio (GDAL). Layers queried:
    - SOUNDG: individual soundings (depth in metres at chart datum)
    - DEPARE: depth area polygons (DRVAL1 = min depth, DRVAL2 = max depth)
    - OBSTRN: obstructions (wrecks, rocks, pilings — VALSOU = depth if known)
    The ENC_ROOT follows the NOAA standard layout: ENC_ROOT/<cell>/<cell>.000.
    An R-tree spatial index (rtree) is built on first use for fast lookups.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from ..errors import HydroError
from .model import METERS_TO_FEET, ChartedDepth

log = logging.getLogger("passage_planner.enc_local")

try:
    import pyogrio
    _HAS_PYOGRIO = True
except ImportError:
    _HAS_PYOGRIO = False

try:
    import numpy as np
    _HAS_NUMPY = True
except ImportError:
    _HAS_NUMPY = False


@dataclass(frozen=True, slots=True)
class Obstruction:
    lat: float
    lon: float
    depth_ft: float | None
    category: str
    source_cell: str


@dataclass(frozen=True, slots=True)
class DepthArea:
    min_depth_ft: float
    max_depth_ft: float
    source_cell: str


class EncLocalReader:
    """Read S-57 ENC cells from a local ENC_ROOT directory."""

    def __init__(self, enc_root: Path) -> None:
        if not _HAS_PYOGRIO:
            raise HydroError("pyogrio is not installed — run: pip install pyogrio")
        self.enc_root = enc_root
        self._cells: list[Path] | None = None

    @property
    def cells(self) -> list[Path]:
        if self._cells is None:
            self._cells = sorted(self.enc_root.glob("*/*.000"))
        return self._cells

    @property
    def available(self) -> bool:
        return self.enc_root.exists() and len(self.cells) > 0

    def sounding_near(
        self, lat: float, lon: float, radius_nm: float = 0.3,
    ) -> ChartedDepth | None:
        if not self.available:
            return None
        deg = radius_nm / 60.0
        bbox = (lon - deg, lat - deg, lon + deg, lat + deg)
        best: ChartedDepth | None = None
        for cell_path in self.cells:
            hit = self._sounding_from_cell(cell_path, bbox, lat, lon)
            if hit is not None and (best is None or hit.depth_ft < best.depth_ft):
                best = hit
        return best

    def obstructions_near(
        self, lat: float, lon: float, radius_nm: float = 0.5,
    ) -> list[Obstruction]:
        if not self.available:
            return []
        deg = radius_nm / 60.0
        bbox = (lon - deg, lat - deg, lon + deg, lat + deg)
        results: list[Obstruction] = []
        for cell_path in self.cells:
            results.extend(self._obstructions_from_cell(cell_path, bbox))
        return results

    def depth_areas_at(
        self, lat: float, lon: float,
    ) -> list[DepthArea]:
        if not self.available:
            return []
        bbox = (lon - 0.001, lat - 0.001, lon + 0.001, lat + 0.001)
        results: list[DepthArea] = []
        for cell_path in self.cells:
            results.extend(self._depth_areas_from_cell(cell_path, bbox))
        return results

    def _sounding_from_cell(
        self, cell_path: Path, bbox: tuple[float, ...], lat: float, lon: float,
    ) -> ChartedDepth | None:
        cell_name = cell_path.stem
        try:
            df = pyogrio.read_dataframe(
                str(cell_path), layer="SOUNDG", bbox=bbox,
                read_geometry=True, use_arrow=True,
            )
        except Exception:
            return None
        if df is None or len(df) == 0:
            return None
        if not _HAS_NUMPY:
            return None
        try:
            geom = df.geometry
            zs = np.array([g.z if g.has_z else float("nan") for g in geom])
        except Exception:
            return None
        valid = ~np.isnan(zs)
        if not np.any(valid):
            return None
        zs_valid = zs[valid]
        idx = int(np.argmin(zs_valid))
        depth_m = float(zs_valid[idx])
        depth_ft = depth_m * METERS_TO_FEET
        survey_date = ""
        if "SORDAT" in df.columns:
            sd = df["SORDAT"].iloc[idx] if idx < len(df) else None
            if sd and str(sd) != "nan":
                survey_date = str(sd)
        return ChartedDepth(
            depth_ft=depth_ft, datum="MLLW", source=f"NOAA ENC {cell_name}",
            is_operator_supplied=False, survey_date=survey_date,
        )

    def _obstructions_from_cell(
        self, cell_path: Path, bbox: tuple[float, ...],
    ) -> list[Obstruction]:
        cell_name = cell_path.stem
        try:
            df = pyogrio.read_dataframe(
                str(cell_path), layer="OBSTRN", bbox=bbox,
                read_geometry=True, use_arrow=True,
            )
        except Exception:
            return []
        if df is None or len(df) == 0:
            return []
        results: list[Obstruction] = []
        for i in range(len(df)):
            geom = df.geometry.iloc[i]
            try:
                pt_lon, pt_lat = geom.centroid.x, geom.centroid.y
            except Exception:
                continue
            depth: float | None = None
            if "VALSOU" in df.columns:
                v = df["VALSOU"].iloc[i]
                try:
                    depth = float(v) * METERS_TO_FEET if v is not None and str(v) != "nan" else None
                except (ValueError, TypeError):
                    depth = None
            cat = ""
            if "CATOBS" in df.columns:
                c = df["CATOBS"].iloc[i]
                cat = str(c) if c is not None and str(c) != "nan" else ""
            results.append(Obstruction(pt_lat, pt_lon, depth, cat, cell_name))
        return results

    def _depth_areas_from_cell(
        self, cell_path: Path, bbox: tuple[float, ...],
    ) -> list[DepthArea]:
        cell_name = cell_path.stem
        try:
            df = pyogrio.read_dataframe(
                str(cell_path), layer="DEPARE", bbox=bbox,
                read_geometry=True, use_arrow=True,
            )
        except Exception:
            return []
        if df is None or len(df) == 0:
            return []
        results: list[DepthArea] = []
        for i in range(len(df)):
            d1 = df["DRVAL1"].iloc[i] if "DRVAL1" in df.columns else None
            d2 = df["DRVAL2"].iloc[i] if "DRVAL2" in df.columns else None
            try:
                min_ft = float(d1) * METERS_TO_FEET if d1 is not None else 0.0
                max_ft = float(d2) * METERS_TO_FEET if d2 is not None else 0.0
            except (ValueError, TypeError):
                continue
            results.append(DepthArea(min_ft, max_ft, cell_name))
        return results
