"""Tests for hydro/restricted_derive.py - validation, overrides, confidence.

Purpose: geometry repair, override parsing/application, the text-vs-code confidence tag.
Version: v1 (2026-11-19).
Scope: TEST - passage-planner. No network; synthetic FlatGeobuf files only.
"""

from __future__ import annotations

from pathlib import Path

import pyogrio
import pytest
import shapely
from restricted_fixtures import caribbean_rows, write_fgb

from passage_planner.errors import HydroError
from passage_planner.hydro import restricted_derive as rd


def _overrides(tmp_path: Path, body: str) -> Path:
    p = tmp_path / "ov.toml"
    p.write_text("overrides_version = 1\n" + body, encoding="utf-8")
    return p


@pytest.mark.parametrize("level,text,expected", [
    ("prohibited", "It is prohibited to anchor in the Marine Park.", "text_confirmed"),
    ("restricted", "Anchoring is not allowed within 100 ft of the shoreline.", "text_confirmed"),
    ("restricted", "No anchoring in the seagrass beds.", "text_confirmed"),
    ("prohibited", "Fishing with nets is prohibited. Boats may anchor freely.", "code_only"),
    ("restricted", "Aquatic preserve managed for seagrass.", "code_only"),
    ("unknown", "It is prohibited to anchor here.", "none"),
    ("allowed", "", "none"),
])
def test_anchoring_confidence(level: str, text: str, expected: str) -> None:
    assert rd.anchoring_confidence(level, text) == expected


def test_load_overrides_missing_file_is_empty(tmp_path: Path) -> None:
    assert rd.load_overrides(None) == []
    assert rd.load_overrides(tmp_path / "nope.toml") == []


def test_shipped_overrides_file_parses() -> None:
    ov = rd.load_overrides(Path("config/restricted_overrides.toml"))
    assert {o.id for o in ov} >= {"RO-001", "RO-002", "RO-003", "RO-004"}
    assert all(o.evidence for o in ov)


@pytest.mark.parametrize("body,msg", [
    ('[[override]]\nid="X"\naction="set_anchoring"\nsite_id="A"\nlevel="prohibited"\n', "evidence"),
    ('[[override]]\nid="X"\naction="explode"\nsite_id="A"\nevidence="e"\n', "action"),
    ('[[override]]\nid="X"\naction="set_anchoring"\nsite_id="A"\nlevel="maybe"\n'
     'evidence="e"\n', "level"),
    ('[[override]]\nid="X"\naction="drop_component"\nsite_id="A"\nevidence="e"\n', "bbox"),
    ('[[override]]\nid="X"\naction="suppress_anchoring"\nevidence="e"\n', "exactly one"),
    ('[[override]]\nid="X"\naction="suppress_anchoring"\nsite_id="A"\ndesignation_prefix="S"\nevidence="e"\n',
     "exactly one"),
    ('[[override]]\nid="X"\naction="suppress_anchoring"\nsite_id="A"\nevidence="e"\n'
     '[[override]]\nid="X"\naction="suppress_anchoring"\nsite_id="B"\nevidence="e"\n',
     "duplicated"),
])
def test_load_overrides_rejects_bad_entries(tmp_path: Path, body: str, msg: str) -> None:
    with pytest.raises(HydroError, match=msg):
        rd.load_overrides(_overrides(tmp_path, body))


def test_load_overrides_rejects_wrong_version(tmp_path: Path) -> None:
    p = tmp_path / "ov.toml"
    p.write_text("overrides_version = 2\n", encoding="utf-8")
    with pytest.raises(HydroError, match="overrides_version"):
        rd.load_overrides(p)


Cols = dict[str, list[object]]


def _derive(tmp_path: Path, overrides: list[rd.Override]) -> tuple[rd.DeriveReport, Cols]:
    raw = tmp_path / "caribbean.fgb"
    write_fgb(raw, caribbean_rows())
    out = tmp_path / "out" / "restricted.gpkg"
    rep = rd.derive([raw], out, overrides, data_version="v-test")
    meta, _fid, geom, data = pyogrio.raw.read(str(out), layer="zones")
    cols: dict[str, list[object]] = {str(n): list(data[i]) for i, n in enumerate(meta["fields"])}
    cols["_geom"] = [shapely.from_wkb(g) for g in geom]
    return rep, cols


def test_derive_repairs_invalid_geometry_and_keeps_every_component(tmp_path: Path) -> None:
    rep, cols = _derive(tmp_path, [])
    assert rep.components_in == 8 and rep.components_out == 8
    assert rep.repaired == 1 and rep.repair_fallback == 0
    assert all(shapely.is_valid(g) for g in cols["_geom"])  # type: ignore[arg-type]
    assert all(g.geom_type == "MultiPolygon" for g in cols["_geom"])  # type: ignore[attr-defined]


def test_derive_keeps_upstream_levels_and_marks_confidence(tmp_path: Path) -> None:
    rep, cols = _derive(tmp_path, [])
    triples = zip(cols["anchoring"], cols["anchoring_eff"], cols["confidence"], strict=True)
    by = dict(zip(cols["site_id"], triples, strict=True))
    assert by["BAN"] == ("prohibited", "prohibited", "text_confirmed")
    assert by["CHK"] == ("restricted", "restricted", "code_only")
    assert by["BON"] == ("allowed", "allowed", "none")   # no override: upstream stays as published
    assert rep.by_confidence["text_confirmed"] >= 1
    assert set(cols["data_version"]) == {"v-test"}


def test_overrides_drop_component_set_and_suppress(tmp_path: Path) -> None:
    ov = rd.load_overrides(_overrides(tmp_path, """
[[override]]
id="RO-A"
action="drop_component"
site_id="MIS"
bbox=[19.0, 19.0, 22.0, 22.0]
evidence="misplaced"
[[override]]
id="RO-B"
action="set_anchoring"
site_id="BON"
level="prohibited"
evidence="text bans it"
[[override]]
id="RO-C"
action="suppress_anchoring"
designation_prefix="Shellfish "
evidence="water quality"
"""))
    rep, cols = _derive(tmp_path, ov)
    assert rep.components_out == 7 and rep.dropped_by_override == 1
    assert rep.override_hits == {"RO-A": 1, "RO-B": 1, "RO-C": 1}
    mis = [g for s, g in zip(cols["site_id"], cols["_geom"], strict=True) if s == "MIS"]
    assert len(mis) == 1 and mis[0].bounds[0] == 7.0  # type: ignore[attr-defined]  # the real one stays
    by = {s: (a, e, c, o) for s, a, e, c, o in zip(
        cols["site_id"], cols["anchoring"], cols["anchoring_eff"], cols["confidence"],
        cols["override_ids"], strict=True)}
    # upstream level kept beside the effective one
    assert by["BON"] == ("allowed", "prohibited", "override", "RO-B")
    assert by["SHL"] == ("restricted", "suppressed", "none", "RO-C")


def test_derive_refuses_empty_result(tmp_path: Path) -> None:
    raw = tmp_path / "x.fgb"
    write_fgb(raw, [caribbean_rows()[0]])
    ov = [rd.Override("D", "drop_component", "e", site_id="BAN", bbox=(-1, -1, 2, 2))]
    with pytest.raises(HydroError, match="no zones"):
        rd.derive([raw], tmp_path / "o.gpkg", ov, data_version="v")


def test_derive_rejects_schema_drift(tmp_path: Path) -> None:
    import numpy as np
    raw = tmp_path / "bad.fgb"
    geom = shapely.to_wkb(np.array([shapely.box(0, 0, 1, 1)], dtype=object))
    pyogrio.raw.write(str(raw), geometry=geom,
                      field_data=[np.array(["a"], dtype=object)], fields=["other"],
                      crs="EPSG:4326", geometry_type="Polygon", driver="FlatGeobuf")
    with pytest.raises(HydroError, match="schema changed"):
        rd.derive([raw], tmp_path / "o.gpkg", [], data_version="v")
