"""Combined obstacle / depth query with area-based rules.

Purpose: answer "is this waypoint safe to transit?" by combining local chart
    data (ENC, GEBCO, OSM coastline, TNC reef) with the area-appropriate rules
    for draft and under-keel clearance.
Version: v2 (2026-11-23) - v2: TNC/UNEP-WCMC reef polygons wired into
    BAHAMAS_TC and ANTILLES area rules (TODO-027). v1 (2026-11-11).
Scope: PRODUCTION - passage-planner hydro subsystem.
Architecture:
    Area rules (from the WindSloth integration brief):
    - US / PR / USVI: NOAA ENC + fleet draft + 2 ft UKC
    - Bahamas / T&C / Antilles: OSM coastline + TNC reef + GEBCO 10-15 m floor
    - Open Caribbean / offshore: OSM coastline + GEBCO only
    The ObstacleQuery class is the single entry point for assess.py; it
    delegates to the local readers and falls back gracefully when a dataset
    is not installed (warning, not crash).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from .bathy_local import BathyLocalReader
from .coast import CoastChecker
from .enc_local import EncLocalReader, Obstruction
from .model import ChartedDepth
from .reef import ReefChecker

log = logging.getLogger("passage_planner.obstacles")


class Area(Enum):
    US = "us"
    BAHAMAS_TC = "bahamas_tc"
    ANTILLES = "antilles"
    OFFSHORE = "offshore"


# Rough bounding boxes for area classification
_AREA_BOUNDS: list[tuple[Area, float, float, float, float]] = [
    # Order matters: more specific regions checked first.
    # (area, lat_min, lat_max, lon_min, lon_max)
    (Area.US, 17.5, 18.6, -67.5, -65.0),             # PR + USVI (before CONUS)
    (Area.BAHAMAS_TC, 20.0, 27.5, -80.0, -72.0),     # Bahamas + T&C (before CONUS)
    (Area.ANTILLES, 10.0, 20.0, -65.0, -59.0),       # Lesser Antilles
    (Area.US, 24.0, 49.0, -125.0, -66.0),            # CONUS (last — Bahamas overlap)
]

GEBCO_FLOOR_FT: dict[Area, float] = {
    Area.BAHAMAS_TC: 33.0,    # ~10 m — shallow banks
    Area.ANTILLES: 49.0,      # ~15 m
    Area.OFFSHORE: 66.0,      # ~20 m
}


def classify_area(lat: float, lon: float) -> Area:
    for area, lat_min, lat_max, lon_min, lon_max in _AREA_BOUNDS:
        if lat_min <= lat <= lat_max and lon_min <= lon <= lon_max:
            return area
    return Area.OFFSHORE


@dataclass(frozen=True, slots=True)
class ObstacleReport:
    lat: float
    lon: float
    area: Area
    is_land: bool | None
    charted_depth: ChartedDepth | None
    gebco_depth_ft: float | None
    obstructions: list[Obstruction]
    reef_warning: bool
    safe: bool
    notes: str


class ObstacleQuery:
    """Combined obstacle checker using local chart data with area-based rules."""

    def __init__(self, charts_root: Path, *, reef_subdir: str = "reef") -> None:
        self.charts_root = charts_root
        self._enc: EncLocalReader | None = None
        self._bathy: BathyLocalReader | None = None
        self._coast: CoastChecker | None = None
        self._reef: ReefChecker | None = None
        self._reef_subdir = reef_subdir
        self._warnings_issued: set[str] = set()

    @property
    def enc(self) -> EncLocalReader | None:
        if self._enc is None:
            enc_root = self.charts_root / "noaa_enc" / "ENC_ROOT"
            try:
                reader = EncLocalReader(enc_root)
                if reader.available:
                    self._enc = reader
                else:
                    self._warn("enc", f"ENC data not found at {enc_root}")
            except Exception as exc:
                self._warn("enc", f"ENC reader init failed: {exc}")
        return self._enc

    @property
    def bathy(self) -> BathyLocalReader | None:
        if self._bathy is None:
            gebco_dir = self.charts_root / "gebco"
            try:
                reader = BathyLocalReader(gebco_dir)
                if reader.available:
                    self._bathy = reader
                else:
                    self._warn("bathy", f"GEBCO data not found at {gebco_dir}")
            except Exception as exc:
                self._warn("bathy", f"GEBCO reader init failed: {exc}")
        return self._bathy

    @property
    def coast(self) -> CoastChecker | None:
        if self._coast is None:
            osm_dir = self.charts_root / "osm_water"
            try:
                checker = CoastChecker(osm_dir)
                if checker.available:
                    self._coast = checker
                else:
                    self._warn("coast", f"OSM water data not found at {osm_dir}")
            except Exception as exc:
                self._warn("coast", f"Coast checker init failed: {exc}")
        return self._coast

    @property
    def reef(self) -> ReefChecker | None:
        if self._reef is None:
            reef_dir = self.charts_root / self._reef_subdir
            try:
                checker = ReefChecker(reef_dir)
                if checker.available:
                    self._reef = checker
                else:
                    self._warn("reef", f"Reef data not found at {reef_dir}")
            except Exception as exc:
                self._warn("reef", f"Reef checker init failed: {exc}")
        return self._reef

    def _warn(self, key: str, msg: str) -> None:
        if key not in self._warnings_issued:
            log.warning("obstacles: %s", msg)
            self._warnings_issued.add(key)

    def check(
        self, lat: float, lon: float, draft_ft: float, ukc_ft: float = 2.0,
    ) -> ObstacleReport:
        area = classify_area(lat, lon)
        notes_parts: list[str] = []

        # Land check (all areas)
        is_land: bool | None = None
        if self.coast:
            is_land = self.coast.is_land(lat, lon)
            if is_land:
                notes_parts.append("point is on land")

        # GEBCO depth (all areas)
        gebco_ft: float | None = None
        if self.bathy:
            gebco_ft = self.bathy.depth_ft(lat, lon)

        charted: ChartedDepth | None = None
        obstructions: list[Obstruction] = []
        reef_warning = False

        if area == Area.US:
            if self.enc:
                charted = self.enc.sounding_near(lat, lon)
                obstructions = self.enc.obstructions_near(lat, lon)
            else:
                notes_parts.append("ENC data unavailable — no local charted depth")
        elif area in (Area.BAHAMAS_TC, Area.ANTILLES):
            floor_ft = GEBCO_FLOOR_FT.get(area, 33.0)
            if gebco_ft is not None and gebco_ft < floor_ft:
                notes_parts.append(f"GEBCO depth {gebco_ft:.0f} ft < {floor_ft:.0f} ft floor")
            # Reef polygon check (UNEP-WCMC / TNC data)
            if self.reef:
                reef_hit = self.reef.reefs_near(lat, lon, radius_nm=0.25)
                if reef_hit:
                    reef_warning = True
                    notes_parts.append("reef polygon nearby (UNEP-WCMC)")
            # Fallback: shallow Bahamas water without reef data
            if (not reef_warning and area == Area.BAHAMAS_TC
                    and gebco_ft is not None and gebco_ft < 20.0):
                reef_warning = True
                notes_parts.append("shallow Bahamas water — check for reef/coral (no reef data)")
        else:
            pass

        required = draft_ft + ukc_ft
        safe = True
        if is_land:
            safe = False
        elif charted is not None and charted.depth_ft < required:
            safe = False
            notes_parts.append(f"charted {charted.depth_ft:.1f} ft < required {required:.1f} ft")
        elif gebco_ft is not None:
            floor = GEBCO_FLOOR_FT.get(area, 66.0)
            if gebco_ft < floor and charted is None:
                safe = False
                notes_parts.append(
                    f"GEBCO {gebco_ft:.0f} ft below area floor {floor:.0f} ft, no chart data"
                )
        elif charted is None and gebco_ft is None:
            notes_parts.append("no depth data available")

        if obstructions:
            notes_parts.append(f"{len(obstructions)} obstruction(s) nearby")

        return ObstacleReport(
            lat=lat, lon=lon, area=area, is_land=is_land,
            charted_depth=charted, gebco_depth_ft=gebco_ft,
            obstructions=obstructions, reef_warning=reef_warning,
            safe=safe, notes="; ".join(notes_parts),
        )

    def corridor_check(
        self,
        legs: list[tuple[int, float, float, float, float]],
        draft_ft: float,
        ukc_ft: float = 2.0,
        *,
        sample_step_nm: float = 5.0,
    ) -> list[ObstacleReport]:
        """Check obstacles along a route corridor, sampling each leg.

        Each leg is ``(index, start_lat, start_lon, end_lat, end_lon)``.
        Returns one ``ObstacleReport`` per sampled point that is NOT safe.
        An empty list means the corridor is clear.
        """
        from ..geo import destination_point, great_circle_nm

        unsafe: list[ObstacleReport] = []
        for _idx, slat, slon, elat, elon in legs:
            dist = great_circle_nm(slat, slon, elat, elon)
            from ..geo import initial_bearing_deg
            brg = initial_bearing_deg(slat, slon, elat, elon)
            d = 0.0
            while d <= dist:
                if d == 0.0:
                    lat, lon = slat, slon
                elif d >= dist:
                    lat, lon = elat, elon
                else:
                    lat, lon = destination_point(slat, slon, brg, d)
                report = self.check(lat, lon, draft_ft, ukc_ft)
                if not report.safe:
                    unsafe.append(report)
                d += sample_step_nm
            # Always check endpoint
            if dist > 0.0 and d - sample_step_nm < dist:
                report = self.check(elat, elon, draft_ft, ukc_ft)
                if not report.safe:
                    unsafe.append(report)
        return unsafe
