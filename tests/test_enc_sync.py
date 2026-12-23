"""Tests for hydro/enc_sync.py — catalogue parsing and sync logic.

Purpose: catalogue XML parsing, cell download/install, manifest, withdraw,
    budget, dry-run, CLI. Uses httpx.MockTransport — no network.
Version: v1 (2026-11-11) - initial test suite for enc_sync.
Scope: TEST - passage-planner. No network.
"""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import httpx
import pytest

from passage_planner.hydro import enc_sync as es


def _make_catalog_xml(cells: list[tuple[str, str]]) -> bytes:
    """Build a minimal ISO 19115 catalogue XML matching NOAA's actual structure."""
    datasets = []
    for cell, date in cells:
        datasets.append(f"""
    <composedOf xmlns="http://www.isotc211.org/2005/gmd"
                xmlns:gco="http://www.isotc211.org/2005/gco">
      <DS_DataSet><has>
        <MD_Metadata>
          <dateStamp><gco:DateTime>{date}T00:00:00Z</gco:DateTime></dateStamp>
          <identificationInfo><MD_DataIdentification><citation><CI_Citation>
            <title><gco:CharacterString>{cell}</gco:CharacterString></title>
            <date><CI_Date><date><gco:Date>{date}</gco:Date></date>
              <dateType><CI_DateTypeCode codeListValue="revision"/></dateType>
            </CI_Date></date>
          </CI_Citation></citation></MD_DataIdentification></identificationInfo>
          <distributionInfo><MD_Distribution><transferOptions>
            <MD_DigitalTransferOptions><onLine><CI_OnlineResource>
              <linkage><URL>https://www.charts.noaa.gov/ENCs/{cell}.zip</URL></linkage>
            </CI_OnlineResource></onLine></MD_DigitalTransferOptions>
          </transferOptions></MD_Distribution></distributionInfo>
        </MD_Metadata>
      </has></DS_DataSet>
    </composedOf>""")
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<DS_Series xmlns="http://www.isotc211.org/2005/gmd"
           xmlns:gco="http://www.isotc211.org/2005/gco">
{"".join(datasets)}
</DS_Series>""".encode()


def _make_cell_zip(cell: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(f"{cell}/{cell}.000", b"S57DATA")
    return buf.getvalue()


class FakeServer:
    def __init__(self) -> None:
        self.bodies: dict[str, bytes] = {}
        self.requests: list[httpx.Request] = []

    def put(self, url: str, body: bytes) -> None:
        self.bodies[url] = body

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        url = str(request.url)
        if url in self.bodies:
            return httpx.Response(200, content=self.bodies[url])
        return httpx.Response(404)

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handler))


@pytest.fixture
def srv() -> FakeServer:
    s = FakeServer()
    cat = _make_catalog_xml([("US5FL12M", "2026-01-15"), ("US5FL34M", "2026-02-20")])
    s.put(es.CATALOG_URL, cat)
    s.put("https://www.charts.noaa.gov/ENCs/US5FL12M.zip", _make_cell_zip("US5FL12M"))
    s.put("https://www.charts.noaa.gov/ENCs/US5FL34M.zip", _make_cell_zip("US5FL34M"))
    return s


def test_parse_catalog_extracts_cells() -> None:
    xml = _make_catalog_xml([("US5FL12M", "2026-01-15"), ("US4PR01M", "2026-03-01")])
    entries = es.parse_catalog(xml)
    assert len(entries) == 2
    assert entries[0].cell == "US5FL12M"
    assert entries[0].issue_date == "2026-01-15"
    assert entries[1].cell == "US4PR01M"


def test_parse_catalog_fallback_on_non_iso() -> None:
    xml = b"<root>some text US5FL12M and US4PR01M cells</root>"
    entries = es.parse_catalog(xml)
    assert {e.cell for e in entries} == {"US5FL12M", "US4PR01M"}


def test_first_sync_installs_cells(tmp_path: Path, srv: FakeServer) -> None:
    cat = _make_catalog_xml([("US5FL12M", "2026-01-15")])
    entries = es.parse_catalog(cat)
    with srv.client() as http:
        result = es.run_sync(tmp_path, entries, http=http)
    assert result.updated == ["US5FL12M"]
    assert (tmp_path / "ENC_ROOT" / "US5FL12M" / "US5FL12M.000").exists()
    manifest = json.loads((tmp_path / "manifest.json").read_text())
    assert "US5FL12M" in manifest["cells"]


def test_unchanged_cell_is_skipped(tmp_path: Path, srv: FakeServer) -> None:
    cat = _make_catalog_xml([("US5FL12M", "2026-01-15")])
    entries = es.parse_catalog(cat)
    with srv.client() as http:
        es.run_sync(tmp_path, entries, http=http)
        srv.requests.clear()
        result = es.run_sync(tmp_path, entries, http=http)
    assert result.unchanged == ["US5FL12M"]
    assert result.updated == []
    assert not any(str(r.url).endswith(".zip") for r in srv.requests)


def test_changed_cell_is_updated(tmp_path: Path, srv: FakeServer) -> None:
    cat1 = _make_catalog_xml([("US5FL12M", "2026-01-15")])
    cat2 = _make_catalog_xml([("US5FL12M", "2026-03-01")])
    entries1 = es.parse_catalog(cat1)
    entries2 = es.parse_catalog(cat2)
    with srv.client() as http:
        es.run_sync(tmp_path, entries1, http=http)
        result = es.run_sync(tmp_path, entries2, http=http)
    assert result.updated == ["US5FL12M"]


def test_withdrawn_cell_is_moved(tmp_path: Path, srv: FakeServer) -> None:
    cat_full = _make_catalog_xml([("US5FL12M", "2026-01-15"), ("US5FL34M", "2026-02-20")])
    cat_partial = _make_catalog_xml([("US5FL12M", "2026-01-15")])
    entries_full = es.parse_catalog(cat_full)
    entries_partial = es.parse_catalog(cat_partial)
    with srv.client() as http:
        es.run_sync(tmp_path, entries_full, http=http)
        result = es.run_sync(tmp_path, entries_partial, http=http)
    assert result.withdrawn == ["US5FL34M"]
    assert (tmp_path / "withdrawn" / "US5FL34M" / "US5FL34M.000").exists()
    assert not (tmp_path / "ENC_ROOT" / "US5FL34M").exists()


def test_catalog_filter(tmp_path: Path, srv: FakeServer) -> None:
    cat = _make_catalog_xml([("US5FL12M", "2026-01-15"), ("US4PR01M", "2026-03-01")])
    srv.put(es.CATALOG_URL, cat)
    srv.put("https://www.charts.noaa.gov/ENCs/US4PR01M.zip", _make_cell_zip("US4PR01M"))
    entries = es.parse_catalog(cat)
    with srv.client() as http:
        result = es.run_sync(tmp_path, entries, http=http, catalog_filter={"FL"})
    assert result.updated == ["US5FL12M"]
    assert result.unchanged == []


def test_budget_stops_early(tmp_path: Path, srv: FakeServer) -> None:
    cat = _make_catalog_xml([("US5FL12M", "2026-01-15"), ("US5FL34M", "2026-02-20")])
    entries = es.parse_catalog(cat)
    with srv.client() as http:
        result = es.run_sync(tmp_path, entries, http=http, max_bytes=10)
    assert result.budget_reached


def test_dry_run_does_not_download(tmp_path: Path, srv: FakeServer) -> None:
    cat = _make_catalog_xml([("US5FL12M", "2026-01-15")])
    entries = es.parse_catalog(cat)
    with srv.client() as http:
        result = es.run_sync(tmp_path, entries, http=http, dry_run=True)
    assert result.updated == ["US5FL12M"]
    assert not (tmp_path / "ENC_ROOT" / "US5FL12M").exists()


def test_cli(tmp_path: Path, srv: FakeServer, monkeypatch: pytest.MonkeyPatch) -> None:
    cat = _make_catalog_xml([("US5FL12M", "2026-01-15")])
    srv.put(es.CATALOG_URL, cat)
    real = httpx.Client

    def fake(**kw: object) -> httpx.Client:
        return real(transport=httpx.MockTransport(srv.handler))

    monkeypatch.setattr("passage_planner.hydro.enc_sync.httpx.Client", fake)
    root = tmp_path / "enc"
    assert es.main(["--root", str(root)]) == 0
    assert (root / "ENC_ROOT" / "US5FL12M" / "US5FL12M.000").exists()
    status = json.loads((root / "sync_status.json").read_text())
    assert status["updated"] == ["US5FL12M"]
