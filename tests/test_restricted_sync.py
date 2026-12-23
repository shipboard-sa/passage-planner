"""Tests for hydro/restricted_sync.py - release handling, verification, install, rollback.

Purpose: sha256 verification before install, reuse of unchanged assets, atomic version
    switch, failure leaves the old version live, pruning, dry-run, verify, CLI helpers.
Version: v1 (2026-11-19).
Scope: TEST - passage-planner. httpx.MockTransport; no network.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from restricted_fixtures import FakeGitHub, caribbean_rows, fgb_bytes, nw_atlantic_rows

from passage_planner.errors import HydroError, HydroFetchError
from passage_planner.hydro import restricted as rs
from passage_planner.hydro import restricted_sync as rsync

OVERRIDES = "overrides_version = 1\n"


@pytest.fixture
def gh(tmp_path: Path) -> FakeGitHub:
    g = FakeGitHub()
    g.publish("v2026.11.16", {
        "caribbean.fgb": fgb_bytes(tmp_path, "c.fgb", caribbean_rows()),
        "nw-atlantic.fgb": fgb_bytes(tmp_path, "n.fgb", nw_atlantic_rows()),
    })
    return g


def _sync(root: Path, gh: FakeGitHub, **kw: object) -> rsync.SyncResult:
    with gh.client() as http:
        return rsync.run_sync(root, http=http, **kw)  # type: ignore[arg-type]


def test_first_sync_installs_verifies_and_points(tmp_path: Path, gh: FakeGitHub) -> None:
    root = tmp_path / "ps"
    res = _sync(root, gh)
    assert res.version == "v2026.11.16" and not res.unchanged
    assert sorted(res.downloaded) == ["caribbean.fgb", "nw-atlantic.fgb"]
    vdir = root / "versions" / "v2026.11.16"
    assert (vdir / "restricted.gpkg").is_file() and (vdir / "manifest.json").is_file()
    ptr = json.loads((root / "current.json").read_text())
    assert ptr["version"] == "v2026.11.16" and ptr["dir"] == "versions/v2026.11.16"
    assert rsync.verify_installed(root) == []
    assert not (root / ".staging").exists()
    assert "display" not in " ".join(res.downloaded)   # the full variant only


def test_second_sync_same_release_downloads_nothing(tmp_path: Path, gh: FakeGitHub) -> None:
    root = tmp_path / "ps"
    _sync(root, gh)
    gh.downloads.clear()
    res = _sync(root, gh)
    assert res.unchanged and gh.downloads == []


def test_new_release_reuses_identical_assets_downloads_changed(
    tmp_path: Path, gh: FakeGitHub,
) -> None:
    root = tmp_path / "ps"
    _sync(root, gh)
    gh.downloads.clear()
    changed = caribbean_rows()[:-1]   # a different caribbean file; nw-atlantic is byte-identical
    gh.publish("v2026.11.23", {
        "caribbean.fgb": fgb_bytes(tmp_path, "c2.fgb", changed),
        "nw-atlantic.fgb": gh.assets["nw-atlantic.fgb"],
    })
    res = _sync(root, gh)
    assert res.version == "v2026.11.23" and res.previous == "v2026.11.16"
    assert res.reused == ["nw-atlantic.fgb"] and res.downloaded == ["caribbean.fgb"]
    assert "nw-atlantic.fgb" not in gh.downloads
    assert rs.read_pointer(root)["version"] == "v2026.11.23"  # type: ignore[index]
    assert (root / "versions" / "v2026.11.16").is_dir()       # previous kept for rollback


def test_old_versions_are_pruned_beyond_one_previous(tmp_path: Path, gh: FakeGitHub) -> None:
    root = tmp_path / "ps"
    for i, tag in enumerate(["v2026.11.16", "v2026.11.23", "v2026.11.30"]):
        gh.publish(tag, {"caribbean.fgb": fgb_bytes(tmp_path, "c.fgb", caribbean_rows()[: 3 + i]),
                         "nw-atlantic.fgb": fgb_bytes(tmp_path, "n.fgb", nw_atlantic_rows())})
        _sync(root, gh)
    assert sorted(p.name for p in (root / "versions").iterdir()) == ["v2026.11.23", "v2026.11.30"]


def test_corrupt_download_leaves_old_version_live(tmp_path: Path, gh: FakeGitHub) -> None:
    root = tmp_path / "ps"
    _sync(root, gh)
    gh.publish("v2026.11.23", {
        "caribbean.fgb": fgb_bytes(tmp_path, "c2.fgb", caribbean_rows()[:-1]),
        "nw-atlantic.fgb": gh.assets["nw-atlantic.fgb"],
    })
    gh.corrupt = {"caribbean.fgb"}
    with pytest.raises(HydroError, match="verification failed"):
        _sync(root, gh)
    assert rs.read_pointer(root)["version"] == "v2026.11.16"  # type: ignore[index]
    assert not (root / "versions" / "v2026.11.23").exists()
    assert not (root / ".staging" / "v2026.11.23").exists()
    assert rs.RestrictedAreaReader(root).available


def test_unreachable_release_api_raises_fetch_error_and_changes_nothing(
    tmp_path: Path, gh: FakeGitHub, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(rsync.time, "sleep", lambda s: None)
    root = tmp_path / "ps"
    _sync(root, gh)
    gh.api_status = 503
    with pytest.raises(HydroFetchError):
        _sync(root, gh, force=True)
    assert rs.RestrictedAreaReader(root).available


def test_dry_run_changes_nothing(tmp_path: Path, gh: FakeGitHub) -> None:
    root = tmp_path / "ps"
    res = _sync(root, gh, dry_run=True)
    assert res.dry_run and sorted(res.downloaded) == ["caribbean.fgb", "nw-atlantic.fgb"]
    assert set(gh.downloads) <= {"manifest.json"}   # only the manifest is read
    assert rs.read_pointer(root) is None


def test_plan_assets_rejects_missing_region_and_bad_sha() -> None:
    good = {"regions": [{"region": "caribbean", "assets": [
        {"name": "caribbean.fgb", "size": 10, "sha256": "a" * 64, "featureCount": 1}]}]}
    assert rsync.plan_assets(good, ["caribbean"])[0].sha256 == "a" * 64
    with pytest.raises(HydroError, match="no region"):
        rsync.plan_assets(good, ["nw-atlantic"])
    bad = {"regions": [{"region": "caribbean", "assets": [
        {"name": "caribbean.fgb", "size": 10, "sha256": "zz", "featureCount": 1}]}]}
    with pytest.raises(HydroError, match="bad sha256"):
        rsync.plan_assets(bad, ["caribbean"])
    display_only = {"regions": [{"region": "caribbean", "assets": [
        {"name": "caribbean.display.fgb", "size": 10, "sha256": "a" * 64, "featureCount": 1}]}]}
    with pytest.raises(HydroError, match="full variant"):
        rsync.plan_assets(display_only, ["caribbean"])


def test_verify_detects_tampering(tmp_path: Path, gh: FakeGitHub) -> None:
    root = tmp_path / "ps"
    _sync(root, gh)
    f = root / "versions" / "v2026.11.16" / "nw-atlantic.fgb"
    f.write_bytes(f.read_bytes() + b"\0")
    assert any("nw-atlantic.fgb" in p for p in rsync.verify_installed(root))


def test_overrides_change_triggers_rederive_no_download(tmp_path: Path, gh: FakeGitHub) -> None:
    root = tmp_path / "ps"
    ov = tmp_path / "ov.toml"
    ov.write_text(OVERRIDES, encoding="utf-8")
    _sync(root, gh, overrides_path=ov)
    gh.downloads.clear()
    ov.write_text(OVERRIDES + '[[override]]\nid="Z"\naction="set_anchoring"\nsite_id="BON"\n'
                  'level="prohibited"\nevidence="e"\n', encoding="utf-8")
    res = _sync(root, gh, overrides_path=ov)
    assert res.unchanged and res.rederived and gh.downloads == []
    site = rs.RestrictedAreaReader(root).zones_at(30.5, 30.5)[0].site
    assert site.levels.anchoring == "allowed" and site.anchoring_effective == "prohibited"


def test_rederive_requires_an_installed_version(tmp_path: Path) -> None:
    with pytest.raises(HydroError, match="no installed version"):
        rsync.rederive(tmp_path / "empty", None)


def test_concurrent_run_is_refused(tmp_path: Path) -> None:
    lock = tmp_path / ".restricted_sync.lock"
    with rsync._Lock(lock), pytest.raises(HydroError, match="another restricted_sync"):
        rsync._Lock(lock).__enter__()
    assert not lock.exists()


def test_cli_status_and_at_on_empty_store(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    assert rsync.main(["--root", str(tmp_path / "none"), "--status"]) == 1
    assert "no restricted-area data" in capsys.readouterr().out
    assert rsync.main(["--root", str(tmp_path / "none"), "--at", "1", "1"]) == 1


def test_cli_verify_and_status_after_install(
    tmp_path: Path, gh: FakeGitHub, capsys: pytest.CaptureFixture[str],
) -> None:
    root = tmp_path / "ps"
    _sync(root, gh)
    assert rsync.main(["--root", str(root), "--verify"]) == 0
    assert rsync.main(["--root", str(root), "--status"]) == 0
    out = capsys.readouterr().out
    assert "v2026.11.16" in out and "CC BY 4.0" in out
