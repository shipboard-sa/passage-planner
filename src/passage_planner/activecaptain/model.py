"""Data models for ActiveCaptain POI data.

Purpose: Frozen dataclasses representing the POI types the routing pipeline
    cares about (marinas, fuel, bridges, hazards, anchorages) plus the
    container that ties a POI to its distance from a route waypoint.
Version: v3 (2026-12-02) - v3: FuelInfo.diesel_price_unit (RT-F-16).
    v2: PoiType values corrected to Garmin's (RT-F-15); v1 had
    anchorages and hazards swapped and marina on the "unknown" bit.
Scope: PRODUCTION
Architecture: passage-planner activecaptain subpackage, model layer.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field


class PoiType(enum.IntEnum):
    """ActiveCaptain marker type bit values, as stored in the tile ``markers.poi_type``.

    Source: ``ACDB_type_type`` in Garmin's ActiveCaptainCommunitySDK-common,
    ``Include/Public/ACDB_pub_types.h``. Bits 4, 5 and 13 are retired there.
    """

    UNKNOWN = 1 << 0
    ANCHORAGE = 1 << 1
    HAZARD = 1 << 2
    MARINA = 1 << 3
    BOAT_RAMP = 1 << 6
    BUSINESS = 1 << 7
    INLET = 1 << 8
    BRIDGE = 1 << 9
    LOCK = 1 << 10
    DAM = 1 << 11
    FERRY = 1 << 12


@dataclass(frozen=True, slots=True)
class ContactInfo:
    phone: str = ""
    vhf_channel: str = ""


@dataclass(frozen=True, slots=True)
class FuelInfo:
    has_diesel: bool = False
    has_gas: bool = False
    diesel_price: float | None = None
    gas_price: float | None = None
    currency: str = "USD"
    diesel_price_unit: str = ""  # tile text, e.g. "per gallon" / "per liter"
    fuel_depth_ft: float | None = None
    notes: str = ""


@dataclass(frozen=True, slots=True)
class DockageInfo:
    total_slips: str = ""
    transient_slips: str = ""
    loa_max_ft: float | None = None
    beam_max_ft: float | None = None
    notes: str = ""


@dataclass(frozen=True, slots=True)
class NavigationInfo:
    depth_low_water_ft: float | None = None
    tide: str = ""
    current: str = ""
    bridge_type: str = ""
    bridge_closed_height_ft: float | None = None
    restriction_notes: str = ""
    navigational_notes: str = ""


@dataclass(frozen=True, slots=True)
class ServiceFlags:
    fuel_station: bool = False
    repair: bool = False
    grocery: bool = False
    restaurant: bool = False
    retail: bool = False
    restrooms: bool = False
    taxi_launch: bool = False
    dealer: bool = False
    boat_ramp: bool = False


@dataclass(frozen=True, slots=True)
class MarinaInfo:
    """A marina or mooring field with structured detail from multiple AC tables."""

    marker_id: int = 0
    name: str = ""
    lat: float = 0.0
    lon: float = 0.0
    poi_type: PoiType = PoiType.MARINA
    contact: ContactInfo = field(default_factory=ContactInfo)
    fuel: FuelInfo = field(default_factory=FuelInfo)
    dockage: DockageInfo = field(default_factory=DockageInfo)
    navigation: NavigationInfo = field(default_factory=NavigationInfo)
    services: ServiceFlags = field(default_factory=ServiceFlags)
    rating: float | None = None
    review_count: int = 0


@dataclass(frozen=True, slots=True)
class BridgeInfo:
    marker_id: int = 0
    name: str = ""
    lat: float = 0.0
    lon: float = 0.0
    navigation: NavigationInfo = field(default_factory=NavigationInfo)


@dataclass(frozen=True, slots=True)
class HazardInfo:
    marker_id: int = 0
    name: str = ""
    lat: float = 0.0
    lon: float = 0.0
    navigation: NavigationInfo = field(default_factory=NavigationInfo)


@dataclass(frozen=True, slots=True)
class AnchorageInfo:
    marker_id: int = 0
    name: str = ""
    lat: float = 0.0
    lon: float = 0.0
    navigation: NavigationInfo = field(default_factory=NavigationInfo)
    rating: float | None = None
    review_count: int = 0


@dataclass(frozen=True, slots=True)
class RoutePoi:
    """A POI paired with its distance from the nearest route waypoint."""

    poi: MarinaInfo | BridgeInfo | HazardInfo | AnchorageInfo
    distance_nm: float
    nearest_wp_index: int
