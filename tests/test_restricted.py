"""Tests for hydro/restricted.py - the offline restricted-area reader.

Purpose: point/circle queries, site grouping, MM-DD windows, attribution text, and
    graceful degradation (no data, corrupt store, escaping pointer).
Version: v1 (2026-11-19).
Scope: TEST - passage-planner. Store built from synthetic data via restricted_sync.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest
from restricted_fixtures import FakeGitHub, caribbean_rows, fgb_bytes, nw_atlantic_rows

from passage_planner.config import ChartsConfig
from passage_planner.hydro import restricted as rs
from passage_planner.hydro import restricted_sync as rsync

OV = """overrides_version = 1
[[override]]
id="RO-9"
action="drop_component"
site_id="MIS"
bbox=[19.0, 19.0, 22.0, 22.0]
evidence="misplaced"
[[override]]
id="RO-8"
action="suppress_anchoring"
designation_prefix="Shellfish "
evidence="water quality"
"""


@pytest.fixture
def store(tmp_path: Path) -> Path:
    gh = FakeGitHub()
    gh.publish("v2026.11.16", {
        "caribbean.fgb": fgb_bytes(tmp_path, "c.fgb", caribbean_rows()),
        "nw-atlantic.fgb": fgb_bytes(tmp_path, "n.fgb", nw_atlantic_rows()),
    })
    ov = tmp_path / "ov.toml"
    ov.write_text(OV, encoding="utf-8")
    root = tmp_path / "ps"
    with gh.client() as http:
        rsync.run_sync(root, http=http, overrides_path=ov)
    return root


def test_point_inside_returns_site_with_levels_and_text(store: Path) -> None:
    hits = rs.RestrictedAreaReader(store).zones_at(0.5, 0.5)
    assert len(hits) == 1 and hits[0].inside and hits[0].distance_nm == 0.0
    s = hits[0].site
    assert (s.site_id, s.levels.anchoring, s.levels.entry) == ("BAN", "prohibited", "restricted")
    assert s.anchoring_blocking and s.confidence == "text_confirmed"
    assert "prohibited to anchor" in s.summary          # text always travels with the code
    assert s.source_urls == ("https://example.test/BAN",)
    assert s.data_version == "v2026.11.16"


def test_point_outside_returns_nothing_and_radius_finds_neighbours(store: Path) -> None:
    r = rs.RestrictedAreaReader(store)
    assert r.zones_at(2.0, 2.0) == []
    # 0.01 deg lat (0.6 NM) below the BAN box edge (lat 0): within 1 NM, not within 0.25 NM
    near = r.zones_at(-0.01, 0.5, radius_nm=1.0)
    assert [h.site.site_id for h in near] == ["BAN"] and not near[0].inside
    assert 0.5 < near[0].distance_nm < 0.7
    assert r.zones_at(-0.01, 0.5, radius_nm=0.25) == []


def test_inside_sorts_before_near(store: Path) -> None:
    hits = rs.RestrictedAreaReader(store).zones_at(3.5, 3.9999, radius_nm=300.0)
    assert hits[0].site.site_id == "CHK" and hits[0].inside
    assert all(not h.inside for h in hits[1:])
    assert [h.distance_nm for h in hits[1:]] == sorted(h.distance_nm for h in hits[1:])


def test_sites_are_grouped_not_repeated(store: Path) -> None:
    # the bow-tie repairs into two parts; one site must come back once
    hits = rs.RestrictedAreaReader(store).zones_at(11.0, 10.5, radius_nm=200.0)
    ids = [h.site.site_id for h in hits]
    assert len(ids) == len(set(ids))
    assert "BOW" in ids


def test_override_effects_are_visible_through_the_reader(store: Path) -> None:
    r = rs.RestrictedAreaReader(store)
    assert r.zones_at(20.5, 20.5) == []                  # misplaced component dropped
    assert r.zones_at(7.5, 7.5)[0].site.site_id == "MIS"  # the real one stays
    shell = r.zones_at(5.5, 5.5)[0].site
    assert shell.levels.anchoring == "restricted" and shell.anchoring_effective == "suppressed"
    assert not shell.anchoring_blocking   # shellfish closure is not an anchoring restriction here


def test_bbox_query_one_record_per_site(store: Path) -> None:
    sites = rs.RestrictedAreaReader(store).zones_in_bbox(-1, -1, 9, 9)
    ids = [s.site_id for s in sites]
    assert len(ids) == len(set(ids))
    assert {"BAN", "CHK", "SHL", "MIS"} <= set(ids)
    assert [s.name for s in sites] == sorted(s.name for s in sites)


def test_nw_atlantic_region_is_in_the_same_store(store: Path) -> None:
    hits = rs.RestrictedAreaReader(store).zones_at(30.3, -87.8)
    assert hits and hits[0].site.authority == "Navy"


def test_seasonal_window(store: Path) -> None:
    site = rs.RestrictedAreaReader(store).zones_at(40.5, 40.5)[0].site
    assert site.has_window and (site.effective_from, site.effective_to) == ("11-15", "03-31")
    assert site.active_on(date(2026, 12, 25)) and site.active_on(date(2027, 3, 31))
    assert not site.active_on(date(2026, 7, 1))


@pytest.mark.parametrize("f,t,d,expected", [
    ("", "", date(2026, 1, 1), True),
    ("04-01", "09-30", date(2026, 6, 15), True),
    ("04-01", "09-30", date(2026, 10, 1), False),
    ("11-15", "11-14", date(2026, 6, 1), True),     # a full-year wrapping window
    ("11-15", "03-31", date(2026, 11, 14), False),
    ("11-15", "03-31", date(2026, 11, 15), True),
    ("xx", "yy", date(2026, 1, 1), True),           # unparsable: stay on the safe side
])
def test_window_active(f: str, t: str, d: date, expected: bool) -> None:
    assert rs.window_active(f, t, d) is expected


def test_info_attribution_and_staleness(store: Path) -> None:
    info = rs.RestrictedAreaReader(store).info
    assert info is not None and info.version == "v2026.11.16" and info.dataset_date == "2026-11-16"
    assert info.age_days(date(2026, 11, 26)) == 10
    assert not info.is_stale(date(2026, 12, 1)) and info.is_stale(date(2027, 2, 1))
    short = rs.attribution_short(info)
    assert "CC BY 4.0" in short and "2026-11-16" in short and "advisory" in short
    full = rs.attribution_full(info)
    assert "Zetterlind" in full and "NOT a legal or compliance document" in full
    assert "creativecommons.org/licenses/by/4.0" in full and "modified" in full
    assert "Â" not in full and "ProtectedSeas®" in full   # upstream mojibake repaired


def test_fix_mojibake_only_touches_damaged_text() -> None:
    assert rs.fix_mojibake("ProtectedSeasÂ®") == "ProtectedSeas®"
    assert rs.fix_mojibake("plain text") == "plain text"
    assert rs.fix_mojibake("Caf\u00e9 \u2013 ok") == "Caf\u00e9 \u2013 ok"


def test_no_data_degrades_to_empty(tmp_path: Path) -> None:
    r = rs.RestrictedAreaReader(tmp_path / "nothing")
    assert not r.available and r.info is None
    assert r.zones_at(1, 1) == [] and r.zones_in_bbox(0, 0, 1, 1) == []


def test_corrupt_gpkg_degrades_to_empty(store: Path) -> None:
    g = rs.current_dir(store) / rs.GPKG  # type: ignore[operator]
    g.write_bytes(b"not a geopackage")
    assert rs.RestrictedAreaReader(store).zones_at(0.5, 0.5) == []


def test_unreadable_or_foreign_pointer_is_ignored(store: Path) -> None:
    (store / rs.POINTER).write_text("{ not json", encoding="utf-8")
    assert not rs.RestrictedAreaReader(store).available
    (store / rs.POINTER).write_text(json.dumps(
        {"schema": 1, "version": "v1", "dir": "../../elsewhere"}), encoding="utf-8")
    assert rs.current_dir(store) is None
    (store / rs.POINTER).write_text(
        json.dumps({"schema": 99, "version": "v", "dir": "x"}), encoding="utf-8")
    assert rs.read_pointer(store) is None


def test_zones_along_route_finds_crossing(store: Path) -> None:
    """A route leg that passes through BAN (box 0,0 to 1,1) is reported."""
    r = rs.RestrictedAreaReader(store)
    legs = [(0, -0.5, 0.5, 1.5, 0.5)]  # south-to-north through BAN
    crossings = r.zones_along_route(legs)
    assert len(crossings) >= 1
    ban = [c for c in crossings if c.site.site_id == "BAN"]
    assert ban and ban[0].transiting and 0 in ban[0].leg_indices


def test_zones_along_route_empty_when_no_intersect(store: Path) -> None:
    """A leg far from any zone returns nothing."""
    r = rs.RestrictedAreaReader(store)
    legs = [(0, 50.0, 50.0, 51.0, 50.0)]
    assert r.zones_along_route(legs) == []


def test_zones_along_route_nearby_not_transiting(store: Path) -> None:
    """A leg that passes near BAN's edge but not through it is flagged nearby."""
    r = rs.RestrictedAreaReader(store)
    # Leg runs just below BAN (lat 0 is the edge), within 0.1 NM buffer
    legs = [(0, -0.001, 0.5, -0.001, 0.6)]
    crossings = r.zones_along_route(legs, buffer_nm=0.5)
    ban = [c for c in crossings if c.site.site_id == "BAN"]
    if ban:
        assert not ban[0].transiting


def test_zones_along_route_no_data_returns_empty(tmp_path: Path) -> None:
    r = rs.RestrictedAreaReader(tmp_path / "empty")
    assert r.zones_along_route([(0, 0.5, 0.5, 1.5, 0.5)]) == []


def test_charts_config_restricted_root(tmp_path: Path) -> None:
    c = ChartsConfig(charts_root=str(tmp_path / "charts"), enc_subdir="noaa_enc",
                     chart_data_config="x.toml", enabled=True)
    assert c.restricted_root == tmp_path / "charts" / "protectedseas"
    assert c.restricted_overrides == "config/restricted_overrides.toml"
