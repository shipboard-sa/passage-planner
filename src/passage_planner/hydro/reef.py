"""Coral reef polygon queries from the local reef GeoPackage.

Purpose: answer "is this point in or near a coral reef?" from the offline
    store built by reef_prepare.py — no network, no raw-file parsing.
Version: v1 (2026-11-23)
Scope: PRODUCTION - passage-planner hydro subsystem.
Architecture:
    - Store layout (root = <charts_root>/reef):
        reef.gpkg        GeoPackage with layer "reef", R-tree indexed.
                          Built by reef_prepare.py from the UNEP-WCMC
                          "Global Distribution of Coral Reefs" shapefile
                          (v4.1, UNEP-WCMC/WorldFish/WRI/TNC 2021,
                          non-commercial use, attribution required).
    - Reads the GeoPackage with pyogrio.raw (bbox pushdown through the
      R-tree spatial index) and shapely for the exact point-in-polygon test.
      Missing data, missing libraries or a corrupt store degrade to
      "not available" / empty results — never an exception.
    - Used by obstacles.py for BAHAMAS_TC and ANTILLES area rules.
Invocation: imported by obstacles.py; reef_prepare.py builds the store.
"""

from __future__ import annotations

import logging
import math
from pathlib import Path

log = logging.getLogger("passage_planner.reef")

try:
    import pyogrio
    import shapely
    from shapely.geometry import Point
    _HAS_LIBS = True
except ImportError:  # pragma: no cover - the [charts] extra is optional
    _HAS_LIBS = False

GPKG_NAME = "reef.gpkg"
LAYER = "reef"
NM_PER_DEG_LAT = 60.0

# Attribution (from the UNEP-WCMC dataset metadata).
CITATION = (
    "UNEP-WCMC, WorldFish Centre, WRI, TNC (2021). Global distribution "
    "of warm-water coral reefs, compiled from multiple sources including "
    "the Millennium Coral Reef Mapping Project. Version 4.1, updated by "
    "UNEP-WCMC. DOI: https://doi.org/10.34892/t2wk-5t34"
)
LICENCE = "UNEP-WCMC General Data License (non-commercial, attribution required)"


class ReefChecker:
    """Read-only access to the local reef polygon store.

    Instantiate with the directory containing ``reef.gpkg`` (built by
    ``reef_prepare.py``).  All queries degrade gracefully: if the store
    is absent or the optional libraries are not installed, every query
    returns the "unknown" value (``None`` for ``is_reef``, ``[]`` for
    ``reefs_near``).
    """

    def __init__(self, reef_dir: Path) -> None:
        self.reef_dir = Path(reef_dir)
        self._gpkg: Path | None = None
        self._probed = False

    @property
    def available(self) -> bool:
        self._probe()
        return self._gpkg is not None

    def _probe(self) -> None:
        if self._probed:
            return
        self._probed = True
        if not _HAS_LIBS:
            log.info("reef: pyogrio/shapely not installed — layer unavailable")
            return
        gpkg = self.reef_dir / GPKG_NAME
        if gpkg.is_file():
            self._gpkg = gpkg
        else:
            log.info("reef: %s not found — reef layer unavailable", gpkg)

    def is_reef(self, lat: float, lon: float) -> bool | None:
        """True if the point is inside a reef polygon, False if not, None if no data."""
        if not self.available or self._gpkg is None:
            return None
        deg = 0.005  # ~0.3 NM search box
        bbox = (lon - deg, lat - deg, lon + deg, lat + deg)
        try:
            _, _, geom_bytes, _ = pyogrio.raw.read(
                str(self._gpkg), layer=LAYER, bbox=bbox,
                read_geometry=True, force_2d=True,
            )
        except Exception as exc:
            log.warning("reef: read failed (%s) — treating as no data", exc)
            return None
        if geom_bytes is None or len(geom_bytes) == 0:
            return False
        pt = Point(lon, lat)
        for gb in geom_bytes:
            if gb is None:
                continue
            geom = shapely.from_wkb(gb)
            if geom.contains(pt) or geom.touches(pt):
                return True
        return False

    def reefs_near(
        self, lat: float, lon: float, radius_nm: float = 0.5,
    ) -> bool | None:
        """True if any reef polygon is within ``radius_nm`` of the point.

        Returns None when the store is unavailable.
        """
        if not self.available or self._gpkg is None:
            return None
        deg_lat = radius_nm / NM_PER_DEG_LAT
        cos_lat = max(math.cos(math.radians(lat)), 0.01)
        deg_lon = radius_nm / (NM_PER_DEG_LAT * cos_lat)
        bbox = (lon - deg_lon, lat - deg_lat, lon + deg_lon, lat + deg_lat)
        try:
            _, _, geom_bytes, _ = pyogrio.raw.read(
                str(self._gpkg), layer=LAYER, bbox=bbox,
                read_geometry=True, force_2d=True,
            )
        except Exception as exc:
            log.warning("reef: read failed (%s) — treating as no data", exc)
            return None
        if geom_bytes is None or len(geom_bytes) == 0:
            return False
        pt = Point(lon, lat)
        for gb in geom_bytes:
            if gb is None:
                continue
            geom = shapely.from_wkb(gb)
            if geom.contains(pt) or geom.touches(pt):
                return True
            dist_deg = geom.distance(pt)
            dist_nm = dist_deg * NM_PER_DEG_LAT * cos_lat
            if dist_nm <= radius_nm:
                return True
        return False


def attribution_short() -> str:
    """One-line tag for every briefing/cockpit use."""
    return (
        f"Reef data: {CITATION} — {LICENCE}. Advisory: verify with charts."
    )
