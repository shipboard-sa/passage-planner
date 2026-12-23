"""Tests for passage_planner.service.resolve_polar (loads the configured polar
file) and resolve_buddy_polars (a fleet boat's own real polar, when one is on
file)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from passage_planner import fleet, service
from passage_planner.config import load
from passage_planner.polar import Polar, write_pol

CONFIG_DIR = Path(__file__).resolve().parents[1] / "config"


def _app(*, polar_file: str = "config/baseline.pol") -> SimpleNamespace:
    return SimpleNamespace(
        vessel=SimpleNamespace(
            performance=SimpleNamespace(
                polar_source="baseline", polar_file=polar_file
            ),
        )
    )


def test_resolve_polar_loads_baseline(monkeypatch: pytest.MonkeyPatch) -> None:
    app = _app()
    warnings: list[str] = []
    pol = service.resolve_polar(app, CONFIG_DIR, warnings.append)
    assert pol.provisional is True
    assert warnings == []


# -- resolve_buddy_polars (a fleet boat's own real polar, when one is on file) --


def _boat(**over: object) -> object:
    return fleet.boat_from_dict({
        "name": "SV Steel Breeze", "draft_ft": 14.0, "air_draft_ft": 90.0, **over,
    })


def test_no_polar_file_means_no_entry() -> None:
    vessel = replace(load(CONFIG_DIR).vessel, buddy_boats=(_boat(),))
    warnings: list[str] = []
    assert service.resolve_buddy_polars(vessel, CONFIG_DIR, warnings.append) == {}
    assert warnings == []


def test_polar_file_on_disk_is_loaded_and_keyed_by_boat_id(tmp_path: Path) -> None:
    pol_path = tmp_path / "steel_breeze.pol"
    real = Polar(
        twa_axis=(60.0, 120.0), tws_axis=(10.0, 20.0),
        grid=((7.0, 9.0), (8.0, 10.0)), source="orc", provisional=False,
    )
    write_pol(real, pol_path)
    boat = _boat(polar_file="steel_breeze.pol")
    vessel = replace(load(CONFIG_DIR).vessel, buddy_boats=(boat,))
    warnings: list[str] = []
    loaded = service.resolve_buddy_polars(vessel, tmp_path, warnings.append)
    assert warnings == []
    assert set(loaded) == {boat.id}
    assert loaded[boat.id].speed(10.0, 60.0) == 7.0


def test_missing_polar_file_warns_but_does_not_raise(tmp_path: Path) -> None:
    boat = _boat(polar_file="does_not_exist.pol")
    vessel = replace(load(CONFIG_DIR).vessel, buddy_boats=(boat,))
    warnings: list[str] = []
    loaded = service.resolve_buddy_polars(vessel, tmp_path, warnings.append)
    assert loaded == {}
    assert len(warnings) == 1
    assert "SV Steel Breeze" in warnings[0] and "multihull heuristic" in warnings[0]


def test_default_float_plan_template_follows_configured_papers_dir(tmp_path, monkeypatch):
    """The blank float plan PDF is found under an [infra.papers] extra_dirs folder."""
    from types import SimpleNamespace

    from passage_planner import service

    papers = tmp_path / "Papers of Record"
    tpl = papers / "Beneteau" / "float plan template.pdf"
    tpl.parent.mkdir(parents=True)
    tpl.write_bytes(b"%PDF")
    cfg_dir = tmp_path / "proj" / "config"
    cfg_dir.mkdir(parents=True)
    pp = SimpleNamespace(extra_dirs=(str(papers),))
    app = SimpleNamespace(vessel=SimpleNamespace(infra=SimpleNamespace(papers=pp)))
    assert service.default_float_plan_template(app, cfg_dir) == tpl
    # nothing configured, nothing at the legacy spot: the legacy path is returned (for the error)
    app2 = SimpleNamespace(vessel=SimpleNamespace(infra=SimpleNamespace(papers=None)))
    assert service.default_float_plan_template(app2, cfg_dir).name == "float plan template.pdf"
