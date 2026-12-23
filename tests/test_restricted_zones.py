"""Tests for the anchor-zone tiers, the engine zone file, the cockpit view and its endpoint.

Purpose: TODO-038 phases 3 and 4 on synthetic ProtectedSeas data (restricted_fixtures.py).
Version: v1 (2026-12-02).
Scope: TEST - passage-planner. No network, no real data.
Architecture: builds a store with run_sync against the fake release, then exercises
    hydro/restricted_zones.py, the sync CLI's --anchor-zones and /api/restricted/near.
Invocation: .venv\\Scripts\\python.exe -m pytest tests/test_restricted_zones.py
"""

from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("pyogrio")
import shapely
from restricted_fixtures import FakeGitHub, fgb_bytes, site

from passage_planner.hydro import restricted as rs
from passage_planner.hydro import restricted_sync as rsync
from passage_planner.hydro import restricted_zones as rz

M = rz.M_PER_DEG_LAT


def square(lon: float, lat: float, side_m: float) -> Any:
    return shapely.box(lon, lat, lon + side_m / M, lat + side_m / M)


def rows() -> list[dict[str, Any]]:
    hole = square(0.1 + 200 / M, 200 / M, 200)
    donut = shapely.Polygon(square(0.1, 0.0, 600).exterior.coords, [hole.exterior.coords])
    return [
        site("BAN", "Ban Reef", square(0.0, 0.0, 200), anchoring="prohibited",
             summary="A purpose clause. It is prohibited to anchor in the Reef Reserve."),
        site("HARD", "Navy Box", square(0.01, 0.0, 200), anchoring="prohibited",
             designation="Security Zone", summary="Vessels keep out."),
        site("CODE", "Aquatic Preserve X", square(0.02, 0.0, 200), anchoring="prohibited",
             designation="Aquatic Preserve", summary="Managed for seagrass."),
        site("LIM", "Limited Park", square(0.03, 0.0, 200), anchoring="restricted"),
        site("ENT", "Manatee No Entry", square(0.04, 0.0, 200), entry="prohibited",
             designation="Manatee Protection Zone", eff=("11-15", "04-30")),
        site("OK", "Open Bay", square(0.05, 0.0, 200), anchoring="allowed"),
        site("UNK", "Silent Bay", square(0.06, 0.0, 200)),
        site("DON", "Ring Reserve", donut, anchoring="restricted"),
    ]


@pytest.fixture
def store(tmp_path: Path) -> Path:
    root = tmp_path / "protectedseas"
    hub = FakeGitHub()
    hub.publish("v2026.11.16", {"caribbean.fgb": fgb_bytes(tmp_path, "c.fgb", rows())})
    with hub.client() as http:
        rsync.run_sync(root, http=http, regions=("caribbean",))
    return root


@pytest.mark.parametrize(("eff", "entry", "conf", "desig", "tier"), [
    ("prohibited", "unknown", "text_confirmed", "Park", 1),
    ("prohibited", "unknown", "override", "Park", 1),
    ("prohibited", "unknown", "code_only", "Security Zone", 1),
    ("prohibited", "unknown", "code_only", "Restricted Area", 1),
    ("prohibited", "unknown", "code_only", "Aquatic Preserve", 2),
    ("restricted", "unknown", "text_confirmed", "Restricted Area", 2),
    ("unknown", "prohibited", "none", "Manatee Zone", 2),
    ("allowed", "prohibited", "none", "Manatee Zone", 2),
    ("suppressed", "unknown", "none", "Shellfish Area", None),
    ("allowed", "restricted", "none", "Park", None),
    ("unknown", "unknown", "none", "Park", None),
])
def test_tiers(eff: str, entry: str, conf: str, desig: str, tier: int | None) -> None:
    assert rz.anchor_tier(eff, entry, conf, desig) == tier


def test_key_sentence_prefers_the_ban_and_stays_short() -> None:
    text = "To manage access. Vessels are restricted from anchoring here. Other text."
    assert rz.key_sentence(text) == "Vessels are restricted from anchoring here."
    long = "Word " * 100 + "and anchoring is prohibited."
    got = rz.key_sentence(long)
    assert len(got) <= rz.SENTENCE_MAX and "anchoring" in got
    assert rz.key_sentence("") == ""


def test_sync_writes_the_engine_file(store: Path) -> None:
    vdir = rs.current_dir(store)
    assert vdir is not None
    doc = json.loads((vdir / rz.ANCHOR_ZONES).read_text(encoding="ascii"))
    assert doc["schema"] == 1 and doc["kind"] == "anchor_zones"
    assert "ProtectedSeas" in doc["dataset"]["attribution_full"]
    by_id = {s["id"]: s for s in doc["sites"]}
    assert sorted(by_id) == ["BAN", "CODE", "DON", "ENT", "HARD", "LIM"]
    assert {k: v["tier"] for k, v in by_id.items()} == {
        "BAN": 1, "HARD": 1, "CODE": 2, "LIM": 2, "ENT": 2, "DON": 2}
    assert by_id["ENT"]["reason"] == "entry prohibited"
    assert (by_id["ENT"]["from"], by_id["ENT"]["to"]) == ("11-15", "04-30")
    assert by_id["BAN"]["note"] == "It is prohibited to anchor in the Reef Reserve."
    assert len(by_id["DON"]["parts"][0]["r"]) == 2          # outer ring and hole survive


def test_export_does_not_touch_the_store(store: Path, tmp_path: Path) -> None:
    vdir = rs.current_dir(store)
    assert vdir is not None
    before = sorted((p.name, p.stat().st_mtime_ns) for p in vdir.iterdir())
    out = tmp_path / "out" / "z.json"
    assert rsync.main(["--root", str(store), "--anchor-zones", str(out)]) == 0
    assert json.loads(out.read_text())["sites"]
    assert sorted((p.name, p.stat().st_mtime_ns) for p in vdir.iterdir()) == before


def test_export_without_a_store(tmp_path: Path) -> None:
    assert rsync.main(["--root", str(tmp_path / "none"), "--anchor-zones",
                       str(tmp_path / "z.json")]) == 1


def test_zones_near_relations_and_geometry(store: Path) -> None:
    reader = rs.RestrictedAreaReader(store)
    got = rz.zones_near(reader, 100 / M, 100 / M, radius_m=60, view_m=1500, today=date(2026, 12, 2))
    assert got["available"] and got["tier"] == 1
    z = {r["site_id"]: r for r in got["zones"]}
    assert z["BAN"]["relation"] == "inside" and z["BAN"]["distance_m"] == 0
    assert z["HARD"]["relation"] == "view" and z["HARD"]["tier"] == 0
    assert "OK" not in z and "UNK" not in z
    xs = [p[0] for p in z["BAN"]["rings"][0]]
    assert min(xs) == pytest.approx(-100, abs=2) and max(xs) == pytest.approx(100, abs=2)
    assert got["dataset"]["attribution_short"].startswith("Restricted-area data: ProtectedSeas")
    off = rz.zones_near(reader, 100 / M, 300 / M, radius_m=60, today=date(2026, 12, 2))
    assert off["tier"] == 3 and off["zones"][0]["relation"] == "near"


def test_zones_near_season_and_nothing(store: Path) -> None:
    reader = rs.RestrictedAreaReader(store)
    lat, lon = 100 / M, 0.04 + 100 / M
    assert rz.zones_near(reader, lat, lon, today=date(2026, 12, 2))["tier"] == 2
    summer = rz.zones_near(reader, lat, lon, today=date(2026, 7, 1))
    assert summer["tier"] == 0 and summer["zones"][0]["in_season"] is False
    far = rz.zones_near(reader, 5.0, 5.0)
    assert far["zones"] == [] and far["note"] == rz.NO_DATA_NOTE


def test_zones_near_without_a_store(tmp_path: Path) -> None:
    got = rz.zones_near(rs.RestrictedAreaReader(tmp_path), 0.0, 0.0)
    assert got["available"] is False and "not installed" in got["note"]


def test_endpoint(store: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("multipart")
    from types import SimpleNamespace

    from fastapi.testclient import TestClient

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import backend.main as backend

    charts = SimpleNamespace(enabled=True, restricted_root=store)
    cfg = SimpleNamespace(vessel=SimpleNamespace(infra=SimpleNamespace(charts=charts)))
    monkeypatch.setattr(backend.routing_config, "load", lambda _d: cfg)
    c = TestClient(backend.app)
    r = c.get("/api/restricted/near", params={"lat": 100 / M, "lon": 100 / M})
    assert r.status_code == 200 and r.json()["zones"][0]["site_id"] == "BAN"
    assert c.get("/api/restricted/near", params={"lat": 100, "lon": 0}).status_code == 422
    charts.enabled = False
    r = c.get("/api/restricted/near", params={"lat": 0, "lon": 0})
    assert r.json()["available"] is False


# --- the per-release audit --------------------------------------------------------------------


def test_audit_report(store: Path, tmp_path: Path) -> None:
    from passage_planner.hydro import restricted_audit as ra

    vdir = rs.current_dir(store)
    assert vdir is not None
    data = ra.load_rows(vdir)
    area = ra.coverage(data, [("all", lambda _r: True)])[0]
    assert area.sites == 8 and area.levels["allowed"] == 1
    assert ra.text_conflicts(data) == []
    wrong = [dict(r, anchoring_eff="unknown") for r in data if r["site_id"] == "BAN"]
    assert ra.text_conflicts(wrong)[0][0] == "BAN"
    assert ra.changes(data, [r for r in data if r["site_id"] != "BAN"])["removed"][0][0] == "BAN"
    out = tmp_path / "audit.md"
    assert ra.main(["--root", str(store), "--out", str(out), "--no-places"]) == 0
    text = out.read_text(encoding="utf-8")
    assert "Anchoring coverage by area" in text and "No previous version installed" in text


def test_audit_finds_a_stray_polygon() -> None:
    from passage_planner.hydro import restricted_audit as ra

    def row(lon: float) -> dict[str, Any]:
        return {"site_id": "X", "name": "Stray", "anchoring_eff": "prohibited", "entry": "unknown",
                "confidence": "none", "designation": "", "lat": 27.0, "lon": lon,
                "bounds": (lon, 27.0, lon + 0.01, 27.01)}

    assert [s[0] for s in ra.far_components([row(-82.0), row(-85.0)])] == ["X", "X"]
    assert ra.far_components([row(-82.0), row(-82.1)]) == []


def test_audit_without_a_store(tmp_path: Path) -> None:
    from passage_planner.hydro import restricted_audit as ra

    assert ra.main(["--root", str(tmp_path)]) == 1
