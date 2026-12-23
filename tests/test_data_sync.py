"""Tests for hydro/data_sync.py against a fake server (httpx.MockTransport).

Purpose: conditional GET (304 skip), zip and file installs, resume with Range across runs,
    server that ignores Range, budget stop, bad zips, unsafe paths, config validation, CLI.
Version: v2 (2026-11-11) - moved into passage-planner repo; renamed passage_planner to
    passage_planner.
Scope: TEST - passage-planner. No network.
"""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import httpx
import pytest

from passage_planner.errors import HydroError
from passage_planner.hydro import data_sync as ds

URL_ZIP = "https://example.org/water.zip"
URL_FILE = "https://example.org/tiles/fl.mbtiles"


def make_zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


class Server:
    def __init__(self) -> None:
        self.bodies: dict[str, bytes] = {}
        self.etags: dict[str, str] = {}
        self.honour_range = True
        self.status: dict[str, int] = {}
        self.requests: list[httpx.Request] = []

    def put(self, url: str, body: bytes, etag: str) -> None:
        self.bodies[url], self.etags[url] = body, etag

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        url = str(request.url)
        if url in self.status:
            return httpx.Response(self.status[url])
        if url not in self.bodies:
            return httpx.Response(404)
        body, etag = self.bodies[url], self.etags[url]
        if request.headers.get("If-None-Match") == etag:
            return httpx.Response(304)
        rng = request.headers.get("Range")
        if rng and self.honour_range and request.headers.get("If-Range") == etag:
            start = int(rng.removeprefix("bytes=").rstrip("-"))
            return httpx.Response(206, content=body[start:], headers={"ETag": etag})
        return httpx.Response(200, content=body, headers={"ETag": etag})

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handler))


def sources() -> list[ds.Source]:
    return [ds.Source("osm_water", URL_ZIP, "zip", "osm_water"),
            ds.Source("ncds_fl", URL_FILE, "file", "ncds")]


def run(store: Path, srv: Server, srcs: list[ds.Source] | None = None,
        **kw: object) -> ds.SyncResult:
    with srv.client() as http:
        return ds.run_sync(store, srcs or sources(), http=http,
                           sleep=lambda _s: None, **kw)  # type: ignore[arg-type]


@pytest.fixture
def srv() -> Server:
    s = Server()
    s.put(URL_ZIP, make_zip({"water-polygons/a.shp": b"shp", "water-polygons/a.dbf": b"dbf"}),
          '"v1"')
    s.put(URL_FILE, b"M" * 1000, '"t1"')
    return s


def test_first_run_installs_zip_and_file(tmp_path: Path, srv: Server) -> None:
    res = run(tmp_path, srv)
    assert res.updated == ["osm_water", "ncds_fl"] and not res.failed
    assert (tmp_path / "osm_water" / "water-polygons" / "a.shp").read_bytes() == b"shp"
    assert (tmp_path / "ncds" / "fl.mbtiles").stat().st_size == 1000
    m = json.loads((tmp_path / "data_manifest.json").read_text())
    assert m["sources"]["osm_water"]["etag"] == '"v1"'


def test_unchanged_costs_one_request_and_304(tmp_path: Path, srv: Server) -> None:
    run(tmp_path, srv)
    srv.requests.clear()
    res = run(tmp_path, srv)
    assert res.unchanged == ["osm_water", "ncds_fl"] and res.updated == []
    assert len(srv.requests) == 2
    assert all(r.headers.get("If-None-Match") for r in srv.requests)


def test_changed_zip_replaces_old_contents(tmp_path: Path, srv: Server) -> None:
    run(tmp_path, srv)
    srv.put(URL_ZIP, make_zip({"water-polygons/b.shp": b"new"}), '"v2"')
    res = run(tmp_path, srv)
    assert res.updated == ["osm_water"]
    assert not (tmp_path / "osm_water" / "water-polygons" / "a.shp").exists()
    assert (tmp_path / "osm_water" / "water-polygons" / "b.shp").read_bytes() == b"new"


def test_deleted_install_is_refetched(tmp_path: Path, srv: Server) -> None:
    run(tmp_path, srv)
    (tmp_path / "ncds" / "fl.mbtiles").unlink()
    (tmp_path / "ncds").rmdir()
    assert run(tmp_path, srv).updated == ["ncds_fl"]


def test_budget_stops_then_next_run_resumes_with_range(tmp_path: Path, srv: Server) -> None:
    only_file = [ds.Source("ncds_fl", URL_FILE, "file", "ncds")]
    first = run(tmp_path, srv, only_file, max_bytes=400)
    assert first.budget_reached and first.updated == []
    assert (tmp_path / ".data_staging" / "ncds_fl.part").stat().st_size == 400
    srv.requests.clear()
    second = run(tmp_path, srv, only_file)
    assert second.updated == ["ncds_fl"]
    assert srv.requests[0].headers["Range"] == "bytes=400-"
    assert (tmp_path / "ncds" / "fl.mbtiles").read_bytes() == b"M" * 1000


def test_server_ignoring_range_restarts_cleanly(tmp_path: Path, srv: Server) -> None:
    only_file = [ds.Source("ncds_fl", URL_FILE, "file", "ncds")]
    run(tmp_path, srv, only_file, max_bytes=400)
    srv.honour_range = False
    assert run(tmp_path, srv, only_file).updated == ["ncds_fl"]
    assert (tmp_path / "ncds" / "fl.mbtiles").read_bytes() == b"M" * 1000


def test_file_changed_mid_resume_restarts(tmp_path: Path, srv: Server) -> None:
    only_file = [ds.Source("ncds_fl", URL_FILE, "file", "ncds")]
    run(tmp_path, srv, only_file, max_bytes=400)
    srv.put(URL_FILE, b"N" * 900, '"t2"')
    assert run(tmp_path, srv, only_file).updated == ["ncds_fl"]
    assert (tmp_path / "ncds" / "fl.mbtiles").read_bytes() == b"N" * 900


def test_bad_zip_and_unsafe_path_fail_without_touching_install(
    tmp_path: Path, srv: Server,
) -> None:
    run(tmp_path, srv)
    srv.put(URL_ZIP, b"not a zip", '"v2"')
    res = run(tmp_path, srv)
    assert "osm_water" in res.failed
    assert (tmp_path / "osm_water" / "water-polygons" / "a.shp").exists()
    srv.put(URL_ZIP, make_zip({"../../evil.txt": b"x"}), '"v3"')
    res = run(tmp_path, srv)
    assert "unsafe" in res.failed["osm_water"]
    assert not (tmp_path.parent / "evil.txt").exists()


def test_server_errors_retry_then_fail(tmp_path: Path, srv: Server) -> None:
    srv.status[URL_FILE] = 503
    res = run(tmp_path, srv)
    assert "ncds_fl" in res.failed and res.updated == ["osm_water"]
    assert sum(1 for r in srv.requests if str(r.url) == URL_FILE) == ds.RETRIES


def test_config_validation(tmp_path: Path) -> None:
    cfg = tmp_path / "c.toml"
    cfg.write_text('[[source]]\nname="ok_one"\nurl="https://x.org/a.zip"\nkind="zip"\n'
                   '[[source]]\nname="off"\nurl="https://x.org/b"\nenabled=false\n')
    assert [s.name for s in ds.load_config(cfg)] == ["ok_one"]
    for bad in ('name="Bad Name"\nurl="https://x.org/a"',
                'name="a"\nurl="http://x.org/a"',
                'name="a"\nurl="https://x.org/a"\nkind="tar"',
                'name="a"\nurl="https://x.org/a"\ndest="../up"'):
        cfg.write_text(f"[[source]]\n{bad}\n")
        with pytest.raises(HydroError):
            ds.load_config(cfg)


def test_shipped_config_parses() -> None:
    cfg = Path(__file__).resolve().parents[1] / "config" / "chart_data.toml"
    names = [s.name for s in ds.load_config(cfg)]
    assert names == ["osm_water", "gebco"]


def test_cli(tmp_path: Path, srv: Server, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = tmp_path / "c.toml"
    cfg.write_text(f'[[source]]\nname="ncds_fl"\nurl="{URL_FILE}"\nkind="file"\ndest="ncds"\n')
    real = httpx.Client

    def fake_client(**kw: object) -> httpx.Client:
        return real(transport=httpx.MockTransport(srv.handler))

    monkeypatch.setattr("passage_planner.hydro.data_sync.httpx.Client", fake_client)
    store = tmp_path / "store"
    assert ds.main(["--store", str(store), "--config", str(cfg)]) == 0
    assert json.loads((store / "data_status.json").read_text())["updated"] == ["ncds_fl"]
    assert ds.main(["--store", str(store), "--config", str(cfg), "--only", "nope"]) == 3
    assert ds.main(["--store", str(store), "--config", str(tmp_path / "missing.toml")]) == 3
