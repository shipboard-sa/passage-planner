"""Guard tests for CoastChecker (TODO-046a).

Purpose: ensure is_water/is_land never silently returns None when data is
    present — the latent bug that TODO-046a fixes.
Version: v1 (2026-11-20)
Scope: TEST - passage-planner hydro subsystem.
Architecture: creates a synthetic GPKG in tmp_path; exercises CoastChecker
    with known points.  Skipped when pyogrio is not installed (CI without
    [charts] extras).
Invocation: pytest tests/test_coast_checker.py
"""

from __future__ import annotations

from pathlib import Path

import pytest

pyogrio_raw = pytest.importorskip("pyogrio.raw")


@pytest.fixture()
def water_dir(tmp_path: Path) -> Path:
    """Create a dir with a small GPKG containing one water polygon.

    The polygon covers lon 0..1, lat 0..1 (a 1x1 degree square of "water").
    """
    import numpy as np
    from shapely import wkb as shapely_wkb
    from shapely.geometry import box

    from passage_planner.hydro.coast import REGIONAL_GPKG_NAME

    poly = box(0.0, 0.0, 1.0, 1.0)  # minx, miny, maxx, maxy
    geom_bytes = np.array([shapely_wkb.dumps(poly)], dtype=object)

    pyogrio_raw.write(
        str(tmp_path / REGIONAL_GPKG_NAME),
        geom_bytes,
        [],
        [],
        crs="EPSG:4326",
        geometry_type="Polygon",
        driver="GPKG",
    )
    return tmp_path


def test_checker_available_with_gpkg(water_dir: Path) -> None:
    from passage_planner.hydro.coast import CoastChecker

    checker = CoastChecker(water_dir)
    assert checker.available


def test_is_water_true_inside_polygon(water_dir: Path) -> None:
    from passage_planner.hydro.coast import CoastChecker

    checker = CoastChecker(water_dir)
    assert checker.is_water(0.5, 0.5) is True


def test_is_water_false_outside_polygon(water_dir: Path) -> None:
    from passage_planner.hydro.coast import CoastChecker

    checker = CoastChecker(water_dir)
    assert checker.is_water(5.0, 5.0) is False


def test_is_land_complement(water_dir: Path) -> None:
    from passage_planner.hydro.coast import CoastChecker

    checker = CoastChecker(water_dir)
    assert checker.is_land(0.5, 0.5) is False
    assert checker.is_land(5.0, 5.0) is True


def test_guard_is_water_never_none_with_data(water_dir: Path) -> None:
    """THE GUARD: is_water must return bool, never None, when data is present."""
    from passage_planner.hydro.coast import CoastChecker

    checker = CoastChecker(water_dir)
    assert checker.available, "test data should be found"
    test_points = [
        (0.5, 0.5),   # inside polygon
        (5.0, 5.0),   # outside polygon
        (0.0, 0.0),   # corner of polygon
        (1.0, 1.0),   # opposite corner
        (-1.0, -1.0), # well outside
    ]
    for lat, lon in test_points:
        result = checker.is_water(lat, lon)
        assert result is not None, (
            f"is_water({lat}, {lon}) returned None with data present"
        )


def test_guard_is_land_never_none_with_data(water_dir: Path) -> None:
    """THE GUARD: is_land must return bool, never None, when data is present."""
    from passage_planner.hydro.coast import CoastChecker

    checker = CoastChecker(water_dir)
    result = checker.is_land(0.5, 0.5)
    assert result is not None, "is_land returned None with data present"


def test_no_data_returns_none(tmp_path: Path) -> None:
    """With no data files at all, is_water correctly returns None."""
    from passage_planner.hydro.coast import CoastChecker

    checker = CoastChecker(tmp_path)
    assert not checker.available
    assert checker.is_water(0.5, 0.5) is None
    assert checker.is_land(0.5, 0.5) is None
