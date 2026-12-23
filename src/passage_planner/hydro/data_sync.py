"""Fetch and keep current the large free chart datasets listed in config/chart_data.toml.

Purpose: one scheduled job that downloads the router's and the display's bulk datasets (NOAA
    Chart Display Service MBTiles, OSM water polygons, GEBCO grid, ...) and re-downloads one
    only when the server says it changed. Companion to enc_sync.py, which handles NOAA ENC cells.
Version: v2 (2026-11-11) - moved into passage-planner repo from Downloads; renamed passage_planner
    imports to passage_planner.
Scope: PRODUCTION - passage-planner hydro subsystem. Standalone; no other module imports it.
Architecture:
    - Sources are data, not code: config/chart_data.toml, one [[source]] table each with name,
      url, kind ("file" or "zip"), dest (sub-folder of the store) and optional enabled = false.
    - Change detection: a conditional GET with the ETag / Last-Modified saved from the last
      download; 304 means unchanged and costs one request.
    - Big files over a flaky link: the download streams to <name>.part and resumes from its
      length with an HTTP Range request if the link drops (falls back to a full restart when
      the server ignores Range or the file changed underneath).
    - Install is atomic: a "file" is moved into place; a "zip" is tested, extracted into a
      staging folder (unsafe paths rejected) and swapped into <store>/<dest>.
    - <store>/data_manifest.json records what is installed; <store>/data_status.json the last run.
Invocation:
    python -m passage_planner.hydro.data_sync --store "E:\\charts" --config config\\chart_data.toml
    python -m passage_planner.hydro.data_sync ... --only osm_water --dry-run
    Exit codes: 0 ok, 1 some sources failed or the budget was reached, 3 bad arguments / config /
    another run holds the lock.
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
import tomllib
import zipfile
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

import httpx

from ..errors import HydroError, HydroFetchError

log = logging.getLogger("passage_planner.data_sync")

USER_AGENT = "passage-planner-data-sync/1 (private vessel; offline chart cache)"
MANIFEST_SCHEMA = 1
RETRIES = 4
LOCK_STALE_S = 12 * 3600
_NAME_RE = re.compile(r"^[a-z0-9_]{1,40}$")
_DEST_RE = re.compile(r"^[A-Za-z0-9_\-]+(/[A-Za-z0-9_\-]+)*$")


class DataSyncError(HydroError):
    """A dataset could not be fetched or installed."""


@dataclass(frozen=True)
class Source:
    name: str
    url: str
    kind: str
    dest: str
    note: str = ""


def load_config(path: Path) -> list[Source]:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise HydroError(f"config {path}: {exc}") from exc
    sources: list[Source] = []
    seen: set[str] = set()
    for i, raw in enumerate(data.get("source", [])):
        if not isinstance(raw, dict):
            raise HydroError(f"config {path}: source #{i + 1} is not a table")
        if raw.get("enabled", True) is False:
            continue
        name, url = str(raw.get("name", "")), str(raw.get("url", ""))
        kind, dest = str(raw.get("kind", "file")), str(raw.get("dest", raw.get("name", "")))
        problems = []
        if not _NAME_RE.fullmatch(name) or name in seen:
            problems.append("name must be unique lower_snake_case")
        if not url.startswith("https://"):
            problems.append("url must be https://")
        if kind not in ("file", "zip"):
            problems.append('kind must be "file" or "zip"')
        if not _DEST_RE.fullmatch(dest):
            problems.append("dest must be a relative folder name")
        if problems:
            raise HydroError(f"config {path}: source {name or i + 1}: {'; '.join(problems)}")
        seen.add(name)
        sources.append(Source(name, url, kind, dest, str(raw.get("note", ""))))
    return sources


# ---------------------------------------------------------------------------------- manifest


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _load_manifest(path: Path) -> dict[str, dict[str, Any]]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise HydroError(f"manifest unreadable: {path} ({exc})") from exc
    if not isinstance(data, dict) or data.get("schema") != MANIFEST_SCHEMA:
        raise HydroError(f"manifest {path}: unknown schema")
    sources = data.get("sources", {})
    return dict(sources) if isinstance(sources, dict) else {}


def _save_manifest(path: Path, sources: dict[str, dict[str, Any]]) -> None:
    _atomic_write(path, json.dumps({"schema": MANIFEST_SCHEMA, "sources": sources}, indent=1,
                                   sort_keys=True))


# ---------------------------------------------------------------------------------- transfer


@dataclass
class Fetched:
    changed: bool
    bytes: int = 0
    etag: str | None = None
    last_modified: str | None = None


def fetch(
    http: httpx.Client, url: str, part: Path, *, etag: str | None, last_modified: str | None,
    max_bytes: int | None, sleep: Callable[[float], None] | None = None,
) -> Fetched:
    """Conditional, resumable download of url into part. Returns changed=False on 304.

    A partial download keeps its server validator in <part>.meta, so a later attempt or a
    later run resumes with Range + If-Range; a server that ignores Range sends 200 and the
    file restarts from zero."""
    meta = part.with_name(part.name + ".meta")
    got = 0
    for attempt in range(1, RETRIES + 1):
        have = part.stat().st_size if part.exists() else 0
        validator = _read_validator(meta) if have else None
        headers: dict[str, str] = {}
        if have and validator:
            headers["Range"] = f"bytes={have}-"
            headers["If-Range"] = validator
        elif etag:
            headers["If-None-Match"] = etag
        elif last_modified:
            headers["If-Modified-Since"] = last_modified
        try:
            with http.stream("GET", url, headers=headers) as resp:
                if resp.status_code == 304:
                    part.unlink(missing_ok=True)
                    meta.unlink(missing_ok=True)
                    return Fetched(changed=False)
                if resp.status_code == 404:
                    raise HydroFetchError(f"{url}: HTTP 404")
                if resp.status_code not in (200, 206):
                    raise _Retryable(f"{url}: HTTP {resp.status_code}")
                new_etag = resp.headers.get("ETag")
                new_lm = resp.headers.get("Last-Modified")
                mode = "ab" if resp.status_code == 206 else "wb"
                if mode == "wb":
                    _atomic_write(meta, json.dumps({"validator": new_etag or new_lm}))
                with part.open(mode) as fh:
                    for chunk in resp.iter_bytes():
                        got += len(chunk)
                        if max_bytes is not None and got > max_bytes:
                            fh.write(chunk[: max(0, len(chunk) - (got - max_bytes))])
                            raise _Budget(f"{url}: budget reached after {max_bytes} bytes")
                        fh.write(chunk)
                meta.unlink(missing_ok=True)
                return Fetched(changed=True, bytes=got, etag=new_etag, last_modified=new_lm)
        except (_Retryable, httpx.TransportError) as exc:
            if attempt == RETRIES:
                raise HydroFetchError(f"{url}: failed after {RETRIES} attempts ({exc})") from exc
            wait = 2.0 ** attempt
            log.info("retry %d for %s in %.0f s (%s)", attempt, url, wait, exc)
            (sleep or time.sleep)(wait)
    raise HydroFetchError(f"{url}: no attempts made")  # pragma: no cover - loop always returns


def _read_validator(meta: Path) -> str | None:
    try:
        value = json.loads(meta.read_text(encoding="utf-8")).get("validator")
    except (OSError, ValueError, AttributeError):
        return None
    return value if isinstance(value, str) and value else None


class _Retryable(Exception):
    pass


class _Budget(Exception):
    pass


def _install_zip(archive: Path, staging: Path, final: Path) -> int:
    try:
        zf = zipfile.ZipFile(archive)
    except zipfile.BadZipFile as exc:
        raise DataSyncError(f"{archive.name}: not a zip archive") from exc
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    count = 0
    with zf:
        bad = zf.testzip()
        if bad is not None:
            raise DataSyncError(f"{archive.name}: corrupt member {bad}")
        for info in zf.infolist():
            name = info.filename.replace("\\", "/")
            parts = PurePosixPath(name).parts
            if name.startswith("/") or ".." in parts or ":" in name:
                raise DataSyncError(f"{archive.name}: unsafe path {info.filename!r}")
            if info.is_dir():
                continue
            target = staging.joinpath(*parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, target.open("wb") as out:
                shutil.copyfileobj(src, out)
            count += 1
    _swap_in(staging, final)
    return count


def _swap_in(staged: Path, final: Path) -> None:
    final.parent.mkdir(parents=True, exist_ok=True)
    old = final.with_name(final.name + ".old")
    if old.exists():
        shutil.rmtree(old) if old.is_dir() else old.unlink()
    if final.exists():
        os.replace(final, old)
    os.replace(staged, final)
    if old.exists():
        shutil.rmtree(old) if old.is_dir() else old.unlink()


# -------------------------------------------------------------------------------------- sync


@dataclass
class SyncResult:
    updated: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)
    bytes_downloaded: int = 0
    budget_reached: bool = False


def run_sync(
    store: Path, sources: Sequence[Source], *, http: httpx.Client, dry_run: bool = False,
    max_bytes: int | None = None, sleep: Callable[[float], None] | None = None,
) -> SyncResult:
    store.mkdir(parents=True, exist_ok=True)
    manifest_path = store / "data_manifest.json"
    manifest = _load_manifest(manifest_path)
    staging = store / ".data_staging"
    staging.mkdir(exist_ok=True)
    result = SyncResult()

    for src in sources:
        if dry_run:
            held = manifest.get(src.name)
            log.info("%s: %s -> %s (%s)", src.name, src.url, src.dest,
                     f"installed {held['installed_utc']}" if held else "not installed")
            continue
        remaining = None if max_bytes is None else max_bytes - result.bytes_downloaded
        if remaining is not None and remaining <= 0:
            result.budget_reached = True
            break
        held = manifest.get(src.name)
        final = store / src.dest
        present = final.exists()
        part = staging / f"{src.name}.part"
        try:
            got = fetch(http, src.url, part,
                        etag=held.get("etag") if held and present else None,
                        last_modified=held.get("last_modified") if held and present else None,
                        max_bytes=remaining, sleep=sleep)
            result.bytes_downloaded += got.bytes
            if not got.changed:
                result.unchanged.append(src.name)
                log.info("%s: unchanged", src.name)
                continue
            if src.kind == "zip":
                files = _install_zip(part, staging / src.name, final)
                part.unlink(missing_ok=True)
            else:
                final.mkdir(parents=True, exist_ok=True)
                filename = PurePosixPath(httpx.URL(src.url).path).name or src.name
                os.replace(part, final / filename)
                files = 1
        except _Budget as exc:
            result.bytes_downloaded += remaining or 0
            result.budget_reached = True
            log.info("%s: %s - will resume next run", src.name, exc)
            break
        except (HydroFetchError, DataSyncError, OSError) as exc:
            result.failed[src.name] = str(exc)
            log.warning("%s failed: %s", src.name, exc)
            continue
        manifest[src.name] = {"url": src.url, "dest": src.dest, "kind": src.kind,
                              "etag": got.etag, "last_modified": got.last_modified,
                              "files": files, "installed_utc": _now()}
        _save_manifest(manifest_path, manifest)
        result.updated.append(src.name)
        log.info("%s: installed (%d file%s)", src.name, files, "" if files == 1 else "s")
    return result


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
            raise HydroError(f"another data sync holds {self.path}") from exc
        with os.fdopen(fd, "w") as fh:
            fh.write(f"{os.getpid()} {_now()}\n")
        return self

    def __exit__(self, *exc: object) -> None:
        self.path.unlink(missing_ok=True)


def _parse_args(argv: Iterable[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="python -m passage_planner.hydro.data_sync",
                                description="Fetch the bulk chart datasets in chart_data.toml.")
    p.add_argument("--store", type=Path, default=os.environ.get("CHARTS_ROOT"),
                   help="chart store root (or env CHARTS_ROOT)")
    p.add_argument("--config", type=Path, default=Path("config/chart_data.toml"))
    p.add_argument("--only", action="append", default=[], help="source name; repeatable")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--max-mb", type=float, help="stop after this many MB this run")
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
    if args.store is None:
        log.error("no chart store: pass --store or set CHARTS_ROOT")
        return 3
    store: Path = args.store
    try:
        sources = load_config(args.config)
    except HydroError as exc:
        log.error("%s", exc)
        return 3
    if args.only:
        unknown = set(args.only) - {s.name for s in sources}
        if unknown:
            log.error("unknown or disabled source(s): %s", ", ".join(sorted(unknown)))
            return 3
        sources = [s for s in sources if s.name in args.only]

    started = _now()
    max_bytes = int(args.max_mb * 1024 * 1024) if args.max_mb is not None else None
    try:
        store.mkdir(parents=True, exist_ok=True)
        with _Lock(store / ".data_sync.lock"), httpx.Client(
            timeout=args.timeout, follow_redirects=True, headers={"User-Agent": USER_AGENT},
        ) as http:
            result = run_sync(store, sources, http=http, dry_run=args.dry_run,
                              max_bytes=max_bytes)
    except (HydroError, OSError) as exc:
        log.error("%s", exc)
        return 3
    if not args.dry_run:
        _atomic_write(store / "data_status.json", json.dumps({
            "started_utc": started, "finished_utc": _now(), "updated": result.updated,
            "unchanged": result.unchanged, "failed": result.failed,
            "bytes_downloaded": result.bytes_downloaded, "budget_reached": result.budget_reached,
        }, indent=1))
    log.info("done: %d updated, %d unchanged, %d failed, %.1f MB", len(result.updated),
             len(result.unchanged), len(result.failed), result.bytes_downloaded / 1048576)
    return 1 if (result.failed or result.budget_reached) else 0


if __name__ == "__main__":
    raise SystemExit(main())
