"""Tests for the ActiveCaptain marker types, tile query and fuel table.

Purpose: Pin PoiType to Garmin's numbering and check that each marker type in a
    tile becomes the right dataclass and lands in the right briefing section.
Version: v3 (2026-12-02) - v3: both lists in briefing section 5, RT-F-17.
    v2: fuel from priceList, RT-F-16. v1: RT-F-15.
Scope: PRODUCTION - test suite.
Architecture: passage-planner tests; builds a minimal tile SQLite in tmp_path with
    only the tables activecaptain/query.py reads.
Invocation: .venv/Scripts/python.exe -m pytest tests/test_activecaptain.py -q
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from test_briefing import _inputs

from passage_planner.activecaptain import PoiType
from passage_planner.activecaptain.model import (
    AnchorageInfo,
    DockageInfo,
    FuelInfo,
    HazardInfo,
    MarinaInfo,
    RoutePoi,
)
from passage_planner.activecaptain.query import query_bbox
from passage_planner.briefing import (
    _ac_bridges_hazards,
    _ac_fuel_stops,
    _ac_marinas,
    build_briefing,
)

_SEMI = (2**31) / 180.0
# Literal tile values, not PoiType members: these are what Garmin's server writes.
_MARKERS = [(1, 2, "Quiet Cove"), (2, 4, "Shoaling"), (3, 8, "Town Marina"), (4, 128, "Chandlery")]


def _tile(path: Path) -> Path:
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE markers (id INTEGER, poi_type INTEGER, name TEXT, searchFilter INTEGER);
        CREATE TABLE rIndex (id INTEGER, minLon INTEGER, maxLon INTEGER,
                             minLat INTEGER, maxLat INTEGER);
        CREATE TABLE navigation (id INTEGER, labeled TEXT, sectionNote TEXT, distanceUnit INTEGER);
        CREATE TABLE contact (id INTEGER, phone TEXT, vhfChannel TEXT);
        CREATE TABLE fuel (id INTEGER, dieselPrice REAL, gasPrice REAL, currency TEXT,
                           volumeUnit INTEGER, priceList TEXT, yesNo TEXT, labeled TEXT,
                           sectionNote TEXT, distanceUnit INTEGER);
        CREATE TABLE dockage (id INTEGER, labeled TEXT, sectionNote TEXT, distanceUnit INTEGER);
        CREATE TABLE reviews (markerId INTEGER, rating REAL);
        CREATE TABLE translations (id INTEGER, langId INTEGER, translation TEXT);
        """
    )
    lat, lon = int(25.0 * _SEMI), int(-80.0 * _SEMI)
    for mid, ptype, name in _MARKERS:
        conn.execute("INSERT INTO markers VALUES (?, ?, ?, 0)", (mid, ptype, name))
        conn.execute("INSERT INTO rIndex VALUES (?, ?, ?, ?, ?)", (mid, lon, lon, lat, lat))
    # Text handles as they appear in a real tile.
    conn.executemany(
        "INSERT INTO translations VALUES (?, 1, ?)",
        [(67, "Gas"), (69, "Diesel"), (73, "per gallon")],
    )
    price_list = [
        {"fieldTextHandle": 67, "value": "No"},
        {"fieldTextHandle": 69, "value": "Yes", "pricingUnitTextHandle": 73, "price": "4.50 USD"},
    ]
    note = {"value": "Call ahead.\r\nCash | card"}
    conn.execute(
        "INSERT INTO fuel VALUES (3, 4.5, NULL, 'USD', 3, ?, NULL, NULL, ?, 2)",
        (json.dumps(price_list), json.dumps(note)),
    )
    conn.commit()
    conn.close()
    return path


def _query(tmp_path: Path, types: frozenset[PoiType] | None = None):
    pois = query_bbox(_tile(tmp_path / "tile.db"), 24.0, -81.0, 26.0, -79.0, types)
    return {p.name: p for p in pois}


def test_poi_type_values_match_garmin_sdk() -> None:
    assert {t.name: int(t) for t in PoiType} == {
        "UNKNOWN": 1, "ANCHORAGE": 2, "HAZARD": 4, "MARINA": 8, "BOAT_RAMP": 64,
        "BUSINESS": 128, "INLET": 256, "BRIDGE": 512, "LOCK": 1024, "DAM": 2048,
        "FERRY": 4096,
    }


def test_marker_types_become_the_right_records(tmp_path: Path) -> None:
    pois = _query(tmp_path)
    assert isinstance(pois["Quiet Cove"], AnchorageInfo)
    assert isinstance(pois["Shoaling"], HazardInfo)
    marina, shop = pois["Town Marina"], pois["Chandlery"]
    assert isinstance(marina, MarinaInfo) and marina.poi_type == PoiType.MARINA
    assert isinstance(shop, MarinaInfo) and shop.poi_type == PoiType.BUSINESS


def test_type_filter_selects_marinas_and_anchorages(tmp_path: Path) -> None:
    pois = _query(tmp_path, frozenset({PoiType.MARINA, PoiType.ANCHORAGE}))
    assert set(pois) == {"Quiet Cove", "Town Marina"}


def test_briefing_hazard_list_has_hazards_not_anchorages(tmp_path: Path) -> None:
    pois = tuple(
        RoutePoi(poi=p, distance_nm=0.5, nearest_wp_index=0) for p in _query(tmp_path).values()
    )
    inp = SimpleNamespace(
        activecaptain_pois=pois,
        vessel=SimpleNamespace(
            air_draft=SimpleNamespace(
                required_clearance_ft=80.0, planning_ft=75.0, clearance_buffer_ft=5.0
            )
        ),
    )
    text = _ac_bridges_hazards(inp)  # type: ignore[arg-type]
    assert "Shoaling" in text
    assert "Quiet Cove" not in text


def test_fuel_availability_comes_from_price_list(tmp_path: Path) -> None:
    marina = _query(tmp_path)["Town Marina"]
    assert isinstance(marina, MarinaInfo)
    assert marina.fuel.has_diesel and not marina.fuel.has_gas
    assert marina.fuel.diesel_price_unit == "per gallon"


def test_fuel_table_row_stays_on_one_line(tmp_path: Path) -> None:
    pois = tuple(
        RoutePoi(poi=p, distance_nm=0.5, nearest_wp_index=0) for p in _query(tmp_path).values()
    )
    text = _ac_fuel_stops(SimpleNamespace(activecaptain_pois=pois))  # type: ignore[arg-type]
    rows = [line for line in text.splitlines() if "Town Marina" in line]
    assert rows == [
        "| Town Marina | 0.5 | 4.50 USD per gallon | — | — | — | Call ahead. Cash / card |"
    ]


def _diesel_marinas(count: int) -> tuple[RoutePoi, ...]:
    return tuple(
        RoutePoi(
            poi=MarinaInfo(
                marker_id=n, name=f"Marina {n:02d}", lat=25.0, lon=-80.0,
                poi_type=PoiType.MARINA, fuel=FuelInfo(has_diesel=True),
                dockage=DockageInfo(transient_slips="4"),
            ),
            distance_nm=float(n), nearest_wp_index=0,
        )
        for n in range(1, count + 1)
    )


def test_transient_list_keeps_diesel_marinas_the_fuel_table_cut_off() -> None:
    inp = SimpleNamespace(activecaptain_pois=_diesel_marinas(17))
    table, transient = _ac_fuel_stops(inp), _ac_marinas(inp)  # type: ignore[arg-type]
    assert "Marina 15" in table and "Marina 16" not in table
    assert "Marina 16" in transient and "Marina 15" not in transient


def test_briefing_section_7_carries_the_fuel_table_and_the_transient_list() -> None:
    md = build_briefing(replace(_inputs(), activecaptain_pois=_diesel_marinas(17)))
    section = md.split("## 7. Logistics & Support Matrix")[1].split("\n## ")[0]
    assert "Diesel stops near route (ActiveCaptain)" in section
    assert "Transient dockage near route (ActiveCaptain)" in section
    assert "**Marina 16** (16.0 NM)" in section
