"""Download and maintain a local mirror of NOAA S-57 ENC cells.

Purpose: keep a full, current copy of NOAA's free S-57 nautical charts so the
    router (and OpenCPN) can read them locally. The first run downloads every
    cell; later runs fetch only cells whose edition or date changed.
Version: v1 (2026-11-11) - initial build for passage-planner chart data pipeline.
Scope: PRODUCTION - passage-planner hydro subsystem. Standalone CLI + importable.
Architecture:
    - Fetches the NOAA ENC product catalogue XML from
      https://charts.noaa.gov/ENCs/ENCProdCat_19115.xml (ISO 19115 metadata).
    - Parses each <gmd:MD_Metadata> entry to extract cell name, issue date, and
      download URL (each cell is a .zip at charts.noaa.gov/ENCs/<CELL>.zip).
    - Compares against a local manifest.json to detect new/changed cells.
    - Downloads changed cells, extracts into ENC_ROOT/<cell>/, updates manifest.
    - Withdrawn cells (in catalogue last run, gone this run) are moved to
      withdrawn/<cell>/ — never deleted.
    - <root>/catalog/ stores the last fetched catalogue XML.
    - <root>/manifest.json records what is installed.
    - <root>/sync_status.json records the last run outcome.
Invocation:
    python -m passage_planner.hydro.enc_sync --root "E:\\charts\\noaa_enc" --dry-run
    python -m passage_planner.hydro.enc_sync --root "E:\\charts\\noaa_enc" --log enc.log
    python -m passage_planner.hydro.enc_sync ... --catalog FL --catalog PR
    Exit codes: 0 ok, 1 partial failure / budget reached, 2 catalogue unreachable,
    3 bad arguments or another run in progress.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import shutil
import sys
import time
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

import httpx

from ..errors import HydroError, HydroFetchError

log = logging.getLogger("passage_planner.enc_sync")

USER_AGENT = "passage-planner-enc-sync/1 (private vessel; offline ENC cache)"
CATALOG_URL = "https://charts.noaa.gov/ENCs/ENCProdCat_19115.xml"
CELL_BASE_URL = "https://charts.noaa.gov/ENCs/"
RETRIES = 3
LOCK_STALE_S = 12 * 3600
MANIFEST_SCHEMA = 1

_GMD = "http://www.isotc211.org/2005/gmd"
_GCO = "http://www.isotc211.org/2005/gco"
_NS = {"gmd": _GMD, "gco": _GCO}
_CELL_RE = re.compile(r"^US\d[A-Z0-9]{3,8}$")


@dataclass(frozen=True)
class CatalogEntry:
    cell: str
    issue_date: str
    url: str


@dataclass
class SyncResult:
    updated: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    withdrawn: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)
    bytes_downloaded: int = 0
    budget_reached: bool = False


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _atomic_json(path: Path, data: object) -> None:
    tmp = path.with_name(path.name + ".tmp")
    text = json.dumps(data, indent=1, sort_keys=True)
    with tmp.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


# -------------------------------------------------------------------------- catalogue


def fetch_catalog(http: httpx.Client, url: str = CATALOG_URL) -> bytes:
    for attempt in range(1, RETRIES + 1):
        try:
            resp = http.get(url)
            if resp.status_code == 200:
                return resp.content
            raise HydroFetchError(f"catalog HTTP {resp.status_code}")
        except httpx.TransportError as exc:
            if attempt == RETRIES:
                raise HydroFetchError(
                    f"catalog unreachable after {RETRIES} attempts: {exc}"
                ) from exc
            time.sleep(2.0 ** attempt)
    raise HydroFetchError("catalog: no attempts made")  # pragma: no cover


def _text(el: ET.Element | None) -> str:
    return el.text.strip() if el is not None and el.text else ""


def parse_catalog(xml_bytes: bytes) -> list[CatalogEntry]:
    root = ET.fromstring(xml_bytes)
    entries: list[CatalogEntry] = []
    # NOAA's catalogue uses default namespace = gmd. Elements are unprefixed
    # in the XML but ET requires the full namespace URI in tag searches.
    for md in root.iter(f"{{{_GMD}}}MD_Metadata"):
        # Cell name: title inside identificationInfo/citation
        title_el = md.find(
            f".//{{{_GMD}}}identificationInfo//{{{_GMD}}}CI_Citation"
            f"/{{{_GMD}}}title/{{{_GCO}}}CharacterString"
        )
        cell = _text(title_el)
        if not _CELL_RE.fullmatch(cell):
            continue
        # Publication/revision date from the citation
        date_el = md.find(
            f".//{{{_GMD}}}CI_Citation/{{{_GMD}}}date"
            f"/{{{_GMD}}}CI_Date/{{{_GMD}}}date/{{{_GCO}}}Date"
        )
        if date_el is None:
            date_el = md.find(f"{{{_GMD}}}dateStamp/{{{_GCO}}}Date")
        if date_el is None:
            date_el = md.find(f"{{{_GMD}}}dateStamp/{{{_GCO}}}DateTime")
        issue = _text(date_el)
        # Download URL from distributionInfo/onLine/linkage
        link_el = md.find(
            f".//{{{_GMD}}}CI_OnlineResource/{{{_GMD}}}linkage/{{{_GMD}}}URL"
        )
        url = _text(link_el) or f"{CELL_BASE_URL}{cell}.zip"
        entries.append(CatalogEntry(cell, issue, url))
    if not entries:
        log.warning("ISO 19115 parse yielded no cells — trying plain-text fallback")
        entries = _fallback_parse(xml_bytes)
    return entries


def _fallback_parse(xml_bytes: bytes) -> list[CatalogEntry]:
    text = xml_bytes.decode("utf-8", errors="replace")
    seen: set[str] = set()
    entries: list[CatalogEntry] = []
    for m in re.finditer(r"US\d[A-Z0-9]{3,8}", text):
        cell = m.group()
        if cell not in seen:
            seen.add(cell)
            entries.append(CatalogEntry(cell, "", f"{CELL_BASE_URL}{cell}.zip"))
    return entries


# -------------------------------------------------------------------------- manifest


def _load_manifest(path: Path) -> dict[str, dict[str, str]]:
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema") != MANIFEST_SCHEMA:
        raise HydroError(f"manifest {path}: unknown schema")
    return dict(data.get("cells", {}))


def _save_manifest(path: Path, cells: dict[str, dict[str, str]]) -> None:
    _atomic_json(path, {"schema": MANIFEST_SCHEMA, "cells": cells})


# -------------------------------------------------------------------------- download + install


def _download_cell(http: httpx.Client, url: str, dest: Path, max_bytes: int | None) -> int:
    for attempt in range(1, RETRIES + 1):
        try:
            got = 0
            with http.stream("GET", url) as resp:
                if resp.status_code == 404:
                    raise HydroFetchError(f"{url}: 404")
                if resp.status_code != 200:
                    raise _Retryable(f"{url}: HTTP {resp.status_code}")
                with dest.open("wb") as fh:
                    for chunk in resp.iter_bytes():
                        got += len(chunk)
                        if max_bytes is not None and got > max_bytes:
                            fh.write(chunk[: max(0, len(chunk) - (got - max_bytes))])
                            raise _Budget()
                        fh.write(chunk)
            return got
        except (_Retryable, httpx.TransportError) as exc:
            if attempt == RETRIES:
                raise HydroFetchError(f"{url}: {exc}") from exc
            time.sleep(2.0 ** attempt)
    raise HydroFetchError(f"{url}: no attempts")  # pragma: no cover


class _Retryable(Exception):
    pass


class _Budget(Exception):
    pass


def _install_cell(archive: Path, enc_root: Path, cell: str) -> int:
    try:
        zf = zipfile.ZipFile(archive)
    except zipfile.BadZipFile as exc:
        raise HydroError(f"{cell}: bad zip") from exc
    cell_dir = enc_root / cell
    staging = enc_root.parent / ".enc_staging" / cell
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    count = 0
    with zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            name = PurePosixPath(info.filename).name
            if not name:
                continue
            target = staging / name
            with zf.open(info) as src, target.open("wb") as out:
                shutil.copyfileobj(src, out)
            count += 1
    if cell_dir.exists():
        old = enc_root.parent / ".enc_staging" / f"{cell}.old"
        if old.exists():
            shutil.rmtree(old)
        os.replace(cell_dir, old)
    staging.rename(cell_dir)
    return count


# -------------------------------------------------------------------------- sync


def run_sync(
    root: Path, entries: list[CatalogEntry], *, http: httpx.Client,
    dry_run: bool = False, max_bytes: int | None = None,
    catalog_filter: set[str] | None = None,
) -> SyncResult:
    enc_root = root / "ENC_ROOT"
    enc_root.mkdir(parents=True, exist_ok=True)
    manifest_path = root / "manifest.json"
    manifest = _load_manifest(manifest_path)
    staging = root.parent / ".enc_staging" if root.parent != root else root / ".staging"
    staging.mkdir(parents=True, exist_ok=True)
    result = SyncResult()

    if catalog_filter:
        upper = {f.upper() for f in catalog_filter}
        entries = [e for e in entries if any(f in e.cell.upper() for f in upper)]

    catalog_cells = {e.cell for e in entries}

    for cell in sorted(set(manifest) - catalog_cells):
        if dry_run:
            log.info("%s: would withdraw", cell)
            result.withdrawn.append(cell)
            continue
        src = enc_root / cell
        if src.exists():
            withdrawn_dir = root / "withdrawn"
            withdrawn_dir.mkdir(exist_ok=True)
            dest = withdrawn_dir / cell
            if dest.exists():
                shutil.rmtree(dest)
            os.replace(src, dest)
        del manifest[cell]
        _save_manifest(manifest_path, manifest)
        result.withdrawn.append(cell)
        log.info("%s: withdrawn", cell)

    for entry in entries:
        held = manifest.get(entry.cell)
        if held and held.get("issue_date") == entry.issue_date and (enc_root / entry.cell).exists():
            result.unchanged.append(entry.cell)
            continue
        if dry_run:
            log.info("%s: would %s (date %s)", entry.cell,
                     "update" if held else "install", entry.issue_date)
            result.updated.append(entry.cell)
            continue
        remaining = None if max_bytes is None else max_bytes - result.bytes_downloaded
        if remaining is not None and remaining <= 0:
            result.budget_reached = True
            break
        archive = staging / f"{entry.cell}.zip"
        try:
            got = _download_cell(http, entry.url, archive, remaining)
            result.bytes_downloaded += got
            files = _install_cell(archive, enc_root, entry.cell)
            archive.unlink(missing_ok=True)
        except _Budget:
            result.budget_reached = True
            log.info("%s: budget reached — will resume next run", entry.cell)
            break
        except (HydroFetchError, HydroError, OSError) as exc:
            result.failed[entry.cell] = str(exc)
            log.warning("%s: %s", entry.cell, exc)
            archive.unlink(missing_ok=True)
            continue
        manifest[entry.cell] = {
            "issue_date": entry.issue_date, "url": entry.url,
            "files": str(files), "fetched_utc": _now(),
        }
        _save_manifest(manifest_path, manifest)
        result.updated.append(entry.cell)
        log.info("%s: installed (%d files)", entry.cell, files)

    return result


# -------------------------------------------------------------------------- lock


class _Lock:
    def __init__(self, path: Path) -> None:
        self.path = path

    def __enter__(self) -> _Lock:
        try:
            if time.time() - self.path.stat().st_mtime > LOCK_STALE_S:
                self.path.unlink()
        except FileNotFoundError:
            pass
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError as exc:
            raise HydroError(f"another enc_sync holds {self.path}") from exc
        with os.fdopen(fd, "w") as fh:
            fh.write(f"{os.getpid()} {_now()}\n")
        return self

    def __exit__(self, *exc: object) -> None:
        self.path.unlink(missing_ok=True)


# -------------------------------------------------------------------------- CLI


def _parse_args(argv: Iterable[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="python -m passage_planner.hydro.enc_sync",
        description="Sync NOAA S-57 ENC cells to a local mirror.",
    )
    p.add_argument("--root", type=Path, required=True,
                   help="ENC store root (e.g. E:\\charts\\noaa_enc)")
    p.add_argument("--catalog", action="append", default=[],
                   help="filter to cells matching this substring (e.g. FL, PR); repeatable")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--max-mb", type=float, help="stop downloading after this many MB")
    p.add_argument("--timeout", type=float, default=120.0)
    p.add_argument("--log", type=Path)
    p.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args(list(argv) if argv is not None else None)


def main(argv: Iterable[str] | None = None) -> int:
    args = _parse_args(argv)
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stderr)]
    if args.log is not None:
        handlers.append(logging.FileHandler(args.log, encoding="utf-8"))
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, handlers=handlers,
                        format="%(asctime)s %(levelname)s %(message)s")
    root: Path = args.root
    started = _now()
    max_bytes = int(args.max_mb * 1024 * 1024) if args.max_mb is not None else None
    catalog_filter = set(args.catalog) if args.catalog else None

    try:
        root.mkdir(parents=True, exist_ok=True)
        with _Lock(root / ".enc_sync.lock"), httpx.Client(
            timeout=args.timeout, follow_redirects=True,
            headers={"User-Agent": USER_AGENT},
        ) as http:
            log.info("fetching catalogue...")
            cat_bytes = fetch_catalog(http)
            cat_dir = root / "catalog"
            cat_dir.mkdir(exist_ok=True)
            (cat_dir / "ENCProdCat_19115.xml").write_bytes(cat_bytes)

            entries = parse_catalog(cat_bytes)
            if not entries:
                log.error("no cell records found in the catalogue — check the log")
                return 2
            log.info("catalogue: %d cells", len(entries))

            result = run_sync(root, entries, http=http, dry_run=args.dry_run,
                              max_bytes=max_bytes, catalog_filter=catalog_filter)
    except HydroFetchError as exc:
        log.error("catalogue unreachable: %s", exc)
        return 2
    except (HydroError, OSError) as exc:
        log.error("%s", exc)
        return 3

    if not args.dry_run:
        _atomic_json(root / "sync_status.json", {
            "started_utc": started, "finished_utc": _now(),
            "updated": result.updated, "unchanged": len(result.unchanged),
            "withdrawn": result.withdrawn, "failed": result.failed,
            "bytes_downloaded": result.bytes_downloaded,
            "budget_reached": result.budget_reached,
            "cells_on_board": len(result.updated) + len(result.unchanged),
        })
    log.info("done: %d updated, %d unchanged, %d withdrawn, %d failed, %.1f MB",
             len(result.updated), len(result.unchanged), len(result.withdrawn),
             len(result.failed), result.bytes_downloaded / 1048576)
    return 1 if (result.failed or result.budget_reached) else 0


if __name__ == "__main__":
    raise SystemExit(main())
