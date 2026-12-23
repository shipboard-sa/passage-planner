"""Synthetic ProtectedSeas data for the restricted-area tests.

Purpose: build tiny upstream-shaped FlatGeobuf files, a matching manifest.json and a
    fake GitHub release served through httpx.MockTransport - no network, no real data.
Version: v1 (2026-11-19).
Scope: TEST helper - passage-planner. Imported by test_restricted*.py.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pyogrio
import shapely

from passage_planner.hydro import restricted_sync as rsync

LEVELS = ("anchoring", "mooring", "entry", "speed", "discharge", "fishing")


def site(site_id: str, name: str, geom: Any, *, anchoring: str = "unknown", entry: str = "unknown",
         speed: str = "unknown", designation: str = "Marine Reserve", summary: str = "",
         authority: str = "Test Authority", eff: tuple[str, str] | None = None) -> dict[str, Any]:
    return {"siteId": site_id, "name": name, "geom": geom, "anchoring": anchoring, "entry": entry,
            "speed": speed, "designation": designation, "summary": summary,
            "authority": authority, "eff": eff}


def write_fgb(path: Path, rows: list[dict[str, Any]]) -> None:
    def lv(r: dict[str, Any]) -> str:
        d = {k: "unknown" for k in LEVELS}
        d.update(anchoring=r["anchoring"], entry=r["entry"], speed=r["speed"])
        return json.dumps(d)

    def col(fn: Any) -> Any:
        return np.array([fn(r) for r in rows], dtype=object)

    fields = {
        "siteId": col(lambda r: r["siteId"]), "name": col(lambda r: r["name"]),
        "country": col(lambda r: "USA"), "state": col(lambda r: "Florida"),
        "authority": col(lambda r: r["authority"]), "designation": col(lambda r: r["designation"]),
        "category": col(lambda r: "Marine Protected Area"),
        "lfp": np.array([3] * len(rows), dtype=np.int32),
        "restrictions": col(lv), "summary": col(lambda r: r["summary"]),
        "sourceUrls": col(lambda r: json.dumps(["https://example.test/" + r["siteId"]])),
        "season": col(lambda r: "Seasonal" if r["eff"] else "Year-round"),
        "effectiveFrom": col(lambda r: r["eff"][0] if r["eff"] else None),
        "effectiveTo": col(lambda r: r["eff"][1] if r["eff"] else None),
    }
    pyogrio.raw.write(
        str(path), geometry=shapely.to_wkb(np.array([r["geom"] for r in rows], dtype=object)),
        field_data=list(fields.values()), fields=list(fields), crs="EPSG:4326",
        geometry_type="Polygon", driver="FlatGeobuf")


# A region file with: a clean prohibited-anchoring box (text confirms), a self-intersecting
# bow-tie (invalid), a restricted-anchoring box with no text, a shellfish area, a misplaced
# component of site MISPLACED and a Bonaire-like "allowed" site whose text bans anchoring.
BOWTIE = [(10.0, 10.0), (12.0, 12.0), (12.0, 10.0), (10.0, 12.0), (10.0, 10.0)]


def caribbean_rows() -> list[dict[str, Any]]:
    return [
        site("BAN", "Ban Reef", shapely.box(0, 0, 1, 1), anchoring="prohibited", entry="restricted",
             summary="It is prohibited to anchor in the Reef Reserve."),
        site("BOW", "Bowtie Zone", shapely.Polygon(BOWTIE), anchoring="restricted",
             speed="restricted"),
        site("CHK", "Check Preserve", shapely.box(3, 3, 4, 4), anchoring="restricted",
             summary="Aquatic preserve managed for seagrass."),
        site("SHL", "Shellfish Area 1", shapely.box(5, 5, 6, 6), anchoring="restricted",
             designation="Shellfish Harvesting Area", summary="Harvest classification."),
        site("MIS", "Misplaced Preserve", shapely.box(7, 7, 8, 8), anchoring="prohibited"),
        site("MIS", "Misplaced Preserve", shapely.box(20, 20, 21, 21), anchoring="prohibited"),
        site("BON", "Bonaire-like Park", shapely.box(30, 30, 31, 31), anchoring="allowed",
             summary="It is prohibited to anchor in the Marine Park."),
        site("WIN", "Seasonal Zone", shapely.box(40, 40, 41, 41), entry="prohibited",
             eff=("11-15", "03-31")),
    ]


def nw_atlantic_rows() -> list[dict[str, Any]]:
    return [site("NAV", "Navy Area", shapely.box(-88, 30.2, -87.5, 30.5), entry="restricted",
                 designation="Restricted Area", authority="Navy")]


def build_release(tag: str, files: dict[str, bytes]) -> tuple[dict[str, bytes], dict[str, Any]]:
    """files: asset name -> bytes (full .fgb per region).

    Returns (all assets including manifest.json, the manifest dict).
    """
    regions = []
    for name, data in files.items():
        region = name.removesuffix(".fgb")
        regions.append({"region": region, "assets": [{
            "name": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest(),
            "bbox": [-100, 0, 0, 40], "featureCount": 1}]})
    manifest = {
        "version": tag, "datasetDate": tag[1:].replace(".", "-"), "downloadDate": "2026-06-02",
        "license": "CC BY 4.0",
        "citations": ["Zetterlind, V. et al. (2025). Navigator.",
                      "The ProtectedSeas Navigator Map, ProtectedSeasÂ®, https://map.navigatormap.org."],
        "disclaimer": ("This is summary data and may be incomplete. "
                       "It is NOT a legal or compliance document."),
        "regions": regions,
    }
    return {**files, "manifest.json": json.dumps(manifest).encode()}, manifest


class FakeGitHub:
    """Serves releases/latest and asset downloads; counts asset downloads per name."""

    def __init__(self) -> None:
        self.tag = ""
        self.assets: dict[str, bytes] = {}
        self.downloads: list[str] = []
        self.api_status = 200
        self.corrupt: set[str] = set()

    def publish(self, tag: str, files: dict[str, bytes]) -> None:
        self.tag = tag
        self.assets, _ = build_release(tag, files)

    def _url(self, name: str) -> str:
        return f"https://github.test/dl/{self.tag}/{name}"

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == rsync.RELEASE_URL:
            if self.api_status != 200:
                return httpx.Response(self.api_status)
            return httpx.Response(200, json={
                "tag_name": self.tag, "draft": False, "prerelease": False,
                "assets": [{"name": n, "browser_download_url": self._url(n)} for n in self.assets]})
        for name, data in self.assets.items():
            if url == self._url(name):
                self.downloads.append(name)
                body = data[:-1] + b"X" if name in self.corrupt else data
                return httpx.Response(200, content=body)
        return httpx.Response(404)

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handler))


def fgb_bytes(tmp: Path, name: str, rows: list[dict[str, Any]]) -> bytes:
    p = tmp / name
    write_fgb(p, rows)
    data = p.read_bytes()
    p.unlink()
    return data
