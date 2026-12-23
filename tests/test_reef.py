"""Tests for passage_planner.hydro.reef and reef_prepare.

Purpose: reef checker queries, graceful degradation with no data, and the
    prepare pipeline that clips a shapefile into a GeoPackage.
Version: v1 (2026-11-23).
Scope: TEST - passage-planner. No network, no real data.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pyogrio.raw
import pytest
import shapely

from passage_planner.hydro.reef import GPKG_NAME, LAYER, ReefChecker, attribution_short
from passage_planner.hydro.reef_prepare import prepare


def _make_reef_gpkg(root: Path, polygons: list[object]) -> Path:
    """Write a minimal reef.gpkg with the given shapely polygons."""
    root.mkdir(parents=True, exist_ok=True)
    gpkg = root / GPKG_NAME
    geom_wkb = np.array([shapely.to_wkb(p) for p in polygons], dtype=object)
    pyogrio.raw.write(
        str(gpkg),
        geom_wkb,
        field_data=[],
        fields=[],
        crs="EPSG:4326",
        geometry_type="MultiPolygon",
        driver="GPKG",
        layer=LAYER,
    )
    return gpkg


def _make_reef_shp(root: Path, polygons: list[object]) -> Path:
    """Write a minimal shapefile of reef polygons for reef_prepare tests."""
    root.mkdir(parents=True, exist_ok=True)
    shp = root / "reef_polygons.shp"
    geom_wkb = np.array([shapely.to_wkb(p) for p in polygons], dtype=object)
    pyogrio.raw.write(
        str(shp),
        geom_wkb,
        field_data=[],
        fields=[],
        crs="EPSG:4326",
        geometry_type="MultiPolygon",
        driver="ESRI Shapefile",
    )
    return shp


# --- ReefChecker tests ---


class TestReefCheckerNoData:
    def test_unavailable_when_dir_missing(self, tmp_path: Path) -> None:
        rc = ReefChecker(tmp_path / "nonexistent")
        assert not rc.available

    def test_is_reef_returns_none_when_unavailable(self, tmp_path: Path) -> None:
        rc = ReefChecker(tmp_path / "nonexistent")
        assert rc.is_reef(25.0, -77.0) is None

    def test_reefs_near_returns_none_when_unavailable(self, tmp_path: Path) -> None:
        rc = ReefChecker(tmp_path / "nonexistent")
        assert rc.reefs_near(25.0, -77.0, radius_nm=1.0) is None


class TestReefCheckerWithData:
    @pytest.fixture
    def reef_store(self, tmp_path: Path) -> Path:
        reef_dir = tmp_path / "reef"
        # Reef polygon near Nassau: box from -77.4 to -77.3 lon, 25.0 to 25.1 lat
        reef_poly = shapely.box(-77.4, 25.0, -77.3, 25.1)
        # Second reef near Dominica: -61.5 to -61.4 lon, 15.4 to 15.5 lat
        antilles_reef = shapely.box(-61.5, 15.4, -61.4, 15.5)
        _make_reef_gpkg(reef_dir, [reef_poly, antilles_reef])
        return reef_dir

    def test_available(self, reef_store: Path) -> None:
        rc = ReefChecker(reef_store)
        assert rc.available

    def test_point_inside_reef(self, reef_store: Path) -> None:
        rc = ReefChecker(reef_store)
        assert rc.is_reef(25.05, -77.35) is True

    def test_point_outside_reef(self, reef_store: Path) -> None:
        rc = ReefChecker(reef_store)
        assert rc.is_reef(26.0, -77.0) is False

    def test_reefs_near_inside(self, reef_store: Path) -> None:
        rc = ReefChecker(reef_store)
        assert rc.reefs_near(25.05, -77.35, radius_nm=0.5) is True

    def test_reefs_near_just_outside(self, reef_store: Path) -> None:
        rc = ReefChecker(reef_store)
        # Point ~0.1 deg lat (~6 NM) north of the reef box
        assert rc.reefs_near(25.2, -77.35, radius_nm=0.25) is False

    def test_reefs_near_within_radius(self, reef_store: Path) -> None:
        rc = ReefChecker(reef_store)
        # ~0.02 deg lat (~1.2 NM) north of reef edge
        assert rc.reefs_near(25.12, -77.35, radius_nm=2.0) is True

    def test_antilles_reef_hit(self, reef_store: Path) -> None:
        rc = ReefChecker(reef_store)
        assert rc.is_reef(15.45, -61.45) is True

    def test_antilles_reef_miss(self, reef_store: Path) -> None:
        rc = ReefChecker(reef_store)
        assert rc.is_reef(15.0, -61.0) is False


# --- reef_prepare tests ---


class TestReefPrepare:
    @pytest.fixture
    def source_shp(self, tmp_path: Path) -> Path:
        shp_dir = tmp_path / "source"
        # Three polygons: two in Caribbean bbox, one outside (North Atlantic)
        caribbean_1 = shapely.box(-77.4, 25.0, -77.3, 25.1)
        caribbean_2 = shapely.box(-61.5, 15.4, -61.4, 15.5)
        outside = shapely.box(-10.0, 50.0, -9.0, 51.0)
        _make_reef_shp(shp_dir, [caribbean_1, caribbean_2, outside])
        return shp_dir

    def test_prepare_clips_to_bbox(self, source_shp: Path, tmp_path: Path) -> None:
        root = tmp_path / "reef_store"
        status = prepare(source_shp, root)
        assert status["valid"] == 2
        assert status["dropped"] == 0
        assert (root / GPKG_NAME).is_file()
        assert (root / "reef_status.json").is_file()

    def test_prepare_dry_run(self, source_shp: Path, tmp_path: Path) -> None:
        root = tmp_path / "reef_store"
        status = prepare(source_shp, root, dry_run=True)
        assert status.get("dry_run") is True
        assert not (root / GPKG_NAME).exists()

    def test_prepare_repairs_invalid_geometry(self, tmp_path: Path) -> None:
        shp_dir = tmp_path / "invalid_src"
        # Bowtie polygon (self-intersecting)
        bowtie = shapely.Polygon([(-77.0, 25.0), (-76.0, 26.0), (-76.0, 25.0),
                                   (-77.0, 26.0), (-77.0, 25.0)])
        _make_reef_shp(shp_dir, [bowtie])
        root = tmp_path / "reef_repair"
        status = prepare(shp_dir, root)
        assert status["repaired"] >= 1
        assert status["valid"] >= 1

    def test_prepare_no_polygons_in_bbox_raises(self, tmp_path: Path) -> None:
        shp_dir = tmp_path / "empty_src"
        outside = shapely.box(-10.0, 50.0, -9.0, 51.0)
        _make_reef_shp(shp_dir, [outside])
        with pytest.raises(Exception, match="No reef polygons"):
            prepare(shp_dir, tmp_path / "reef_empty")


# --- Obstacle integration tests ---


class TestObstacleReefIntegration:
    @pytest.fixture
    def charts_with_reef(self, tmp_path: Path) -> Path:
        reef_dir = tmp_path / "reef"
        reef_poly = shapely.box(-77.4, 25.0, -77.3, 25.1)
        antilles_reef = shapely.box(-61.5, 15.4, -61.4, 15.5)
        _make_reef_gpkg(reef_dir, [reef_poly, antilles_reef])
        return tmp_path

    def test_bahamas_reef_warning_from_data(self, charts_with_reef: Path) -> None:
        from passage_planner.hydro.obstacles import Area, ObstacleQuery
        oq = ObstacleQuery(charts_with_reef)
        report = oq.check(25.05, -77.35, draft_ft=8.0)
        assert report.area == Area.BAHAMAS_TC
        assert report.reef_warning is True
        assert "UNEP-WCMC" in report.notes

    def test_bahamas_no_reef_no_data_fallback(self, tmp_path: Path) -> None:
        from passage_planner.hydro.obstacles import Area, ObstacleQuery
        oq = ObstacleQuery(tmp_path)
        report = oq.check(25.05, -77.35, draft_ft=8.0)
        assert report.area == Area.BAHAMAS_TC
        # Without reef data or GEBCO, no reef warning (fallback needs GEBCO < 20 ft)
        # The fallback only fires when gebco_ft is not None and < 20
        assert report.reef_warning is False

    def test_antilles_reef_warning_from_data(self, charts_with_reef: Path) -> None:
        from passage_planner.hydro.obstacles import Area, ObstacleQuery
        oq = ObstacleQuery(charts_with_reef)
        report = oq.check(15.45, -61.45, draft_ft=8.0)
        assert report.area == Area.ANTILLES
        assert report.reef_warning is True
        assert "UNEP-WCMC" in report.notes

    def test_no_false_reef_warning_in_clear_water(self, charts_with_reef: Path) -> None:
        from passage_planner.hydro.obstacles import Area, ObstacleQuery
        oq = ObstacleQuery(charts_with_reef)
        report = oq.check(26.0, -77.0, draft_ft=8.0)
        assert report.area == Area.BAHAMAS_TC
        assert report.reef_warning is False


# --- Attribution ---


def test_attribution_short() -> None:
    text = attribution_short()
    assert "UNEP-WCMC" in text
    assert "advisory" in text.lower() or "Advisory" in text
