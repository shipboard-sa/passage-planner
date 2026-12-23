"""Download, verify and install the ProtectedSeas Navigator regional extracts.

Purpose: keep an offline, sha256-verified mirror of the restricted-area data
    (dirkwa/restricted-areas-data weekly releases) and the derived store the
    router reads. Download once, verify, use locally - never block on the network.
Version: v2 (2026-12-02) - the derive step also writes anchor_zones.json (the rules engine's
    zone file, restricted_zones.py); ``--anchor-zones OUT`` exports it from the installed store.
    v1 (2026-11-19) - Phase 1 data layer (session-notes/protectedseas-feasibility.md).
Scope: PRODUCTION - passage-planner hydro subsystem. Standalone CLI + importable.
Architecture:
    - Fetches the latest release from the GitHub API, reads its manifest.json and
      selects the FULL <region>.fgb asset for each wanted region (default
      caribbean + nw-atlantic: everything north of 30 N, i.e. the whole Gulf
      north shore, is in nw-atlantic - feasibility 3.4).
    - Every asset is streamed to a staging directory and checked for size and
      sha256 against the manifest BEFORE it is allowed near the live store. An
      asset already installed with the same sha256 is copied, not re-downloaded
      (our regions change rarely - feasibility 3.6).
    - Derives restricted.gpkg (restricted_derive.py) and anchor_zones.json
      (restricted_zones.py) in staging; only then moves
      the staged version into versions/<tag>/ and atomically rewrites
      current.json. Any failure leaves the previous version live. The previous
      version is kept for rollback; older ones are pruned.
    - Layout and reader: restricted.py (root = <charts_root>/protectedseas).
Invocation:
    python -m passage_planner.hydro.restricted_sync --root E:\\charts\\protectedseas --status
    python -m passage_planner.hydro.restricted_sync --root ... --dry-run
    python -m passage_planner.hydro.restricted_sync --root ... [--overrides FILE]   (default
        config/restricted_overrides.toml)
    python -m passage_planner.hydro.restricted_sync --root ... --rederive   (no network)
    python -m passage_planner.hydro.restricted_sync --root ... --verify     (no network)
    python -m passage_planner.hydro.restricted_sync --root ... --anchor-zones OUT.json   (no
        network, does not change the store: the file the Pi deploy ships)
    python -m passage_planner.hydro.restricted_sync --root ... --at LAT LON [--radius NM]
    Exit codes: 0 ok / unchanged, 1 verify problems, 2 network or release problem
    (previous data left in place), 3 bad arguments / another run in progress / derive failure.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import shutil
import sys
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from ..errors import HydroError, HydroFetchError
from . import restricted as rs
from .restricted_derive import DeriveReport, derive, file_sha256, load_overrides
from .restricted_zones import ANCHOR_ZONES, ZoneFileReport, build_anchor_zones

log = logging.getLogger("passage_planner.restricted_sync")

REPO = "dirkwa/restricted-areas-data"
RELEASE_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
DEFAULT_REGIONS = ("caribbean", "nw-atlantic")
USER_AGENT = "passage-planner-restricted-sync/1 (private vessel; offline restricted-area cache)"
RETRIES = 3
LOCK_STALE_S = 6 * 3600
KEEP_VERSIONS = 2          # current + previous (rollback)
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_TAG_RE = re.compile(r"^v\d{4}\.\d{2}\.\d{2}(?:[.\-][0-9A-Za-z]+)*$")
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]*$")


@dataclass(frozen=True, slots=True)
class Release:
    tag: str
    assets: dict[str, str]      # asset name -> download URL


@dataclass(frozen=True, slots=True)
class AssetSpec:
    region: str
    name: str
    size: int
    sha256: str
    feature_count: int


@dataclass(slots=True)
class SyncResult:
    version: str = ""
    previous: str | None = None
    unchanged: bool = False
    dry_run: bool = False
    downloaded: list[str] = field(default_factory=list)
    reused: list[str] = field(default_factory=list)
    bytes_downloaded: int = 0
    pruned: list[str] = field(default_factory=list)
    rederived: bool = False
    derive: DeriveReport | None = None
    anchor_zones: ZoneFileReport | None = None


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _atomic_json(path: Path, data: object) -> None:
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(data, indent=1, sort_keys=True))
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


# --------------------------------------------------------------------------- release


def _get(http: httpx.Client, url: str) -> httpx.Response:
    for attempt in range(1, RETRIES + 1):
        try:
            resp = http.get(url)
        except httpx.TransportError as exc:
            if attempt == RETRIES:
                raise HydroFetchError(
                    f"{url}: unreachable after {RETRIES} attempts: {exc}") from exc
            time.sleep(2.0 ** attempt)
            continue
        if resp.status_code == 200:
            return resp
        if resp.status_code in (429, 500, 502, 503, 504) and attempt < RETRIES:
            time.sleep(2.0 ** attempt)
            continue
        raise HydroFetchError(f"{url}: HTTP {resp.status_code}")
    raise HydroFetchError(f"{url}: no attempts")  # pragma: no cover


def fetch_release(http: httpx.Client, url: str = RELEASE_URL) -> Release:
    data = _get(http, url).json()
    tag = str(data.get("tag_name", ""))
    if not _TAG_RE.match(tag):
        raise HydroFetchError(f"release tag {tag!r} not understood")
    if data.get("draft") or data.get("prerelease"):
        raise HydroFetchError(f"release {tag} is a draft/prerelease - not using it")
    assets: dict[str, str] = {}
    for a in data.get("assets", []):
        name, link = str(a.get("name", "")), str(a.get("browser_download_url", ""))
        if _NAME_RE.match(name) and link.startswith("https://"):
            assets[name] = link
    if "manifest.json" not in assets:
        raise HydroFetchError(f"release {tag} has no manifest.json asset")
    return Release(tag, assets)


def plan_assets(manifest: dict[str, Any], regions: Iterable[str]) -> list[AssetSpec]:
    """Pick the FULL <region>.fgb asset per wanted region; validate the manifest entries."""
    by_region = {str(r.get("region")): r for r in manifest.get("regions", [])}
    specs: list[AssetSpec] = []
    for region in regions:
        entry = by_region.get(region)
        if entry is None:
            raise HydroError(f"manifest has no region {region!r}")
        want = f"{region}.fgb"
        asset = next((a for a in entry.get("assets", []) if a.get("name") == want), None)
        if asset is None:
            raise HydroError(f"manifest region {region!r} has no {want} (full variant)")
        sha = str(asset.get("sha256", ""))
        size = asset.get("size")
        if not _SHA_RE.match(sha) or not isinstance(size, int) or size <= 0:
            raise HydroError(f"manifest entry for {want} has bad sha256/size")
        specs.append(AssetSpec(region, want, size, sha, int(asset.get("featureCount", 0))))
    return specs


# --------------------------------------------------------------------------- download


def _download(http: httpx.Client, url: str, dest: Path, spec_size: int, spec_sha: str) -> int:
    """Stream ``url`` to ``dest``; the file stays only if size and sha256 both match."""
    for attempt in range(1, RETRIES + 1):
        h = hashlib.sha256()
        got = 0
        try:
            with http.stream("GET", url) as resp:
                if resp.status_code != 200:
                    if resp.status_code in (429, 500, 502, 503, 504) and attempt < RETRIES:
                        time.sleep(2.0 ** attempt)
                        continue
                    raise HydroFetchError(f"{url}: HTTP {resp.status_code}")
                with dest.open("wb") as fh:
                    for chunk in resp.iter_bytes(1 << 20):
                        got += len(chunk)
                        if got > spec_size:
                            raise HydroError(
                                f"{dest.name}: larger than the manifest says ({spec_size})")
                        h.update(chunk)
                        fh.write(chunk)
        except httpx.TransportError as exc:
            dest.unlink(missing_ok=True)
            if attempt == RETRIES:
                raise HydroFetchError(f"{url}: {exc}") from exc
            time.sleep(2.0 ** attempt)
            continue
        except (HydroError, HydroFetchError):
            dest.unlink(missing_ok=True)
            raise
        if got != spec_size or h.hexdigest() != spec_sha:
            dest.unlink(missing_ok=True)
            raise HydroError(
                f"{dest.name}: verification failed (size {got} vs {spec_size}, "
                f"sha256 {h.hexdigest()[:12]}... vs {spec_sha[:12]}...) - nothing installed")
        return got
    raise HydroFetchError(f"{url}: no attempts")  # pragma: no cover


# --------------------------------------------------------------------------- lock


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
            raise HydroError(f"another restricted_sync holds {self.path}") from exc
        with os.fdopen(fd, "w") as fh:
            fh.write(f"{os.getpid()} {_now()}\n")
        return self

    def __exit__(self, *exc: object) -> None:
        self.path.unlink(missing_ok=True)


# --------------------------------------------------------------------------- operations


def _write_pointer(root: Path, version: str, previous: str | None) -> None:
    _atomic_json(root / rs.POINTER, {
        "schema": rs.POINTER_SCHEMA, "version": version, "dir": f"versions/{version}",
        "previous": previous, "switched_utc": _now(),
    })


def _prune(root: Path, keep: set[str]) -> list[str]:
    gone: list[str] = []
    vroot = root / "versions"
    if not vroot.is_dir():
        return gone
    for d in sorted(vroot.iterdir()):
        if d.is_dir() and d.name not in keep:
            shutil.rmtree(d, ignore_errors=True)
            gone.append(d.name)
    return gone


def _overrides_sha(path: Path | None) -> str:
    return file_sha256(path) if path is not None and path.exists() else ""


def _read_report(version_dir: Path) -> dict[str, Any]:
    try:
        data = json.loads((version_dir / rs.DERIVE_REPORT).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def rederive(root: Path, overrides_path: Path | None) -> DeriveReport:
    """Rebuild restricted.gpkg for the CURRENT version from its raw files (no network)."""
    vdir = rs.current_dir(root)
    if vdir is None:
        raise HydroError(f"{root}: no installed version to re-derive")
    ptr = rs.read_pointer(root) or {}
    version = str(ptr.get("version", ""))
    raws = sorted(vdir.glob("*.fgb"))
    if not raws:
        raise HydroError(f"{vdir}: no raw .fgb files to derive from")
    tmp = vdir / "restricted.new.gpkg"
    report = derive(raws, tmp, load_overrides(overrides_path), data_version=version,
                    overrides_sha256=_overrides_sha(overrides_path))
    os.replace(tmp, vdir / rs.GPKG)
    _atomic_json(vdir / rs.DERIVE_REPORT, report.as_dict())
    build_anchor_zones(vdir, vdir / ANCHOR_ZONES)
    return report


def run_sync(
    root: Path, *, http: httpx.Client, regions: Iterable[str] = DEFAULT_REGIONS,
    overrides_path: Path | None = None, force: bool = False, dry_run: bool = False,
) -> SyncResult:
    """Bring ``root`` up to the latest release. Raises on any failure; old data stays live."""
    regions = tuple(regions)
    root.mkdir(parents=True, exist_ok=True)
    result = SyncResult(dry_run=dry_run)
    ptr = rs.read_pointer(root)
    current_version = str(ptr["version"]) if ptr else None
    result.previous = current_version
    current_dir = rs.current_dir(root)

    release = fetch_release(http)
    result.version = release.tag
    have_gpkg = current_dir is not None and (current_dir / rs.GPKG).is_file()

    if release.tag == current_version and have_gpkg and not force:
        result.unchanged = True
        assert current_dir is not None
        want = _overrides_sha(overrides_path)
        if not dry_run and _read_report(current_dir).get("overrides_sha256", "") != want:
            log.info("overrides changed since the last derive - re-deriving %s", release.tag)
            result.derive = rederive(root, overrides_path)
            result.rederived = True
        return result

    manifest = json.loads(_get(http, release.assets["manifest.json"]).content)
    specs = plan_assets(manifest, regions)
    for s in specs:
        if s.name not in release.assets:
            raise HydroError(
                f"release {release.tag} lists {s.name} in the manifest but has no such asset")
    if dry_run:
        for s in specs:
            reusable = _can_reuse(current_dir, s)
            (result.reused if reusable else result.downloaded).append(s.name)
        return result

    staging = root / ".staging" / release.tag
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    try:
        for s in specs:
            dest = staging / s.name
            if _can_reuse(current_dir, s):
                assert current_dir is not None
                shutil.copy2(current_dir / s.name, dest)
                result.reused.append(s.name)
                log.info("%s: unchanged upstream (sha256 matches installed) - copied", s.name)
            else:
                log.info("%s: downloading %.1f MB", s.name, s.size / 1048576)
                result.bytes_downloaded += _download(
                    http, release.assets[s.name], dest, s.size, s.sha256)
                result.downloaded.append(s.name)
        (staging / rs.MANIFEST).write_text(json.dumps(manifest, indent=1), encoding="utf-8")
        report = derive(
            [staging / s.name for s in specs], staging / rs.GPKG, load_overrides(overrides_path),
            data_version=release.tag, overrides_sha256=_overrides_sha(overrides_path))
        _atomic_json(staging / rs.DERIVE_REPORT, report.as_dict())
        result.derive = report
        result.anchor_zones = build_anchor_zones(staging, staging / ANCHOR_ZONES)

        # Install: move the staged version in, THEN flip the pointer.
        target = root / "versions" / release.tag
        target.parent.mkdir(exist_ok=True)
        if target.exists():
            shutil.rmtree(target)
        os.replace(staging, target)
        _write_pointer(root, release.tag, current_version)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise

    keep = {release.tag}
    if current_version and current_version != release.tag:
        keep.add(current_version)
    result.pruned = _prune(root, keep)
    shutil.rmtree(root / ".staging", ignore_errors=True)
    _atomic_json(root / "sync_status.json", {
        "finished_utc": _now(), "version": release.tag, "previous": current_version,
        "downloaded": result.downloaded, "reused": result.reused,
        "bytes_downloaded": result.bytes_downloaded, "pruned": result.pruned,
    })
    return result


def _can_reuse(current_dir: Path | None, spec: AssetSpec) -> bool:
    if current_dir is None:
        return False
    f = current_dir / spec.name
    try:
        return f.is_file() and f.stat().st_size == spec.size and file_sha256(f) == spec.sha256
    except OSError:
        return False


def verify_installed(root: Path) -> list[str]:
    """Re-hash the installed raw files against the stored manifest; returns problems."""
    vdir = rs.current_dir(root)
    if vdir is None:
        return [f"{root}: nothing installed"]
    problems: list[str] = []
    try:
        manifest = json.loads((vdir / rs.MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [f"{vdir}: manifest.json missing or unreadable"]
    wanted = {a["name"]: a for r in manifest.get("regions", []) for a in r.get("assets", [])}
    for raw in sorted(vdir.glob("*.fgb")):
        a = wanted.get(raw.name)
        if a is None:
            problems.append(f"{raw.name}: not in the stored manifest")
        elif file_sha256(raw) != a.get("sha256"):
            problems.append(f"{raw.name}: sha256 differs from the manifest")
    if not (vdir / rs.GPKG).is_file():
        problems.append("restricted.gpkg missing")
    return problems


# --------------------------------------------------------------------------- CLI


def _parse_args(argv: Iterable[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="python -m passage_planner.hydro.restricted_sync",
        description="Sync the ProtectedSeas Navigator restricted-area store (offline-first).",
    )
    p.add_argument("--root", type=Path, required=True,
                   help="store root (e.g. E:\\charts\\protectedseas)")
    p.add_argument("--region", action="append", default=[],
                   help=f"region to mirror; repeatable (default {', '.join(DEFAULT_REGIONS)})")
    p.add_argument("--overrides", type=Path,
                   help="local overrides file (default: config/restricted_overrides.toml)")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--force", action="store_true", help="re-install even if the version is current")
    p.add_argument("--rederive", action="store_true", help="rebuild the derived store; no network")
    p.add_argument("--verify", action="store_true", help="re-hash installed files; no network")
    p.add_argument("--anchor-zones", type=Path, metavar="OUT",
                   help="write the engine's anchor_zones.json from the installed store; no network")
    p.add_argument("--status", action="store_true", help="print what is installed; no network")
    p.add_argument("--at", nargs=2, type=float, metavar=("LAT", "LON"),
                   help="list zones at a point (no network)")
    p.add_argument("--radius", type=float, default=0.0, help="with --at: search radius in NM")
    p.add_argument("--timeout", type=float, default=300.0)
    p.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args(list(argv) if argv is not None else None)


def _print_status(root: Path) -> int:
    reader = rs.RestrictedAreaReader(root)
    info = reader.info
    if info is None:
        print(f"{root}: no restricted-area data installed")
        return 1
    age = info.age_days()
    print(f"ProtectedSeas Navigator {info.version}  dataset {info.dataset_date}  "
          f"age {age} d{'  STALE - refresh when online' if info.is_stale() else ''}")
    print(f"components {info.components}  derived {info.derived_utc}  store {info.root}")
    print(rs.attribution_short(info))
    return 0


def _print_at(root: Path, lat: float, lon: float, radius: float) -> int:
    reader = rs.RestrictedAreaReader(root)
    if not reader.available:
        print("no restricted-area data installed")
        return 1
    hits = reader.zones_at(lat, lon, radius_nm=radius)
    extra = f" within {radius} NM" if radius else ""
    print(f"{len(hits)} zone(s) at {lat:.5f}, {lon:.5f}{extra}")
    for h in hits:
        s = h.site
        where = "INSIDE" if h.inside else f"{h.distance_nm:.2f} NM"
        print(f"  [{where}] {s.name} ({s.site_id}) - {s.authority}")
        print(f"      anchoring {s.levels.anchoring}->{s.anchoring_effective} ({s.confidence}); "
              f"entry {s.levels.entry}; speed {s.levels.speed}; {s.designation}")
    return 0


def _zones_line(rep: ZoneFileReport) -> str:
    return (f"anchor zones: {rep.sites} sites ({rep.banned} banned, {rep.check} check), "
            f"{rep.parts} polygons, {rep.vertices} vertices, {rep.size_bytes / 1e6:.1f} MB")


def _export_anchor_zones(root: Path, out: Path) -> int:
    vdir = rs.current_dir(root)
    if vdir is None:
        print(f"{root}: no restricted-area data installed")
        return 1
    print(_zones_line(build_anchor_zones(vdir, out)))
    print(f"written: {out}")
    return 0


def main(argv: Iterable[str] | None = None) -> int:
    args = _parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        stream=sys.stderr, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)   # its INFO lines print signed asset URLs
    root: Path = args.root
    overrides: Path | None = args.overrides
    if overrides is None and Path("config/restricted_overrides.toml").exists():
        overrides = Path("config/restricted_overrides.toml")

    try:
        if args.status:
            return _print_status(root)
        if args.at:
            return _print_at(root, args.at[0], args.at[1], args.radius)
        if args.anchor_zones:
            return _export_anchor_zones(root, args.anchor_zones)
        if args.verify:
            problems = verify_installed(root)
            for pr in problems:
                print("PROBLEM:", pr)
            print("verify: ok" if not problems else f"verify: {len(problems)} problem(s)")
            return 1 if problems else 0
        root.mkdir(parents=True, exist_ok=True)
        with _Lock(root / ".restricted_sync.lock"):
            if args.rederive:
                rep = rederive(root, overrides)
                print(f"re-derived: {rep.components_out} components; "
                      f"override hits {rep.override_hits}")
                return 0
            with httpx.Client(timeout=args.timeout, follow_redirects=True,
                              headers={"User-Agent": USER_AGENT}) as http:
                res = run_sync(root, http=http, regions=tuple(args.region) or DEFAULT_REGIONS,
                               overrides_path=overrides, force=args.force, dry_run=args.dry_run)
    except HydroFetchError as exc:
        log.error("network/release problem (previous data left in place): %s", exc)
        return 2
    except (HydroError, OSError) as exc:
        log.error("%s", exc)
        return 3

    if res.unchanged:
        note = " (re-derived: overrides changed)" if res.rederived else ""
        print(f"{res.version}: already installed{note}")
    else:
        verb = "would install" if res.dry_run else "installed"
        print(f"{verb} {res.version}: downloaded {res.downloaded or '-'}, "
              f"reused {res.reused or '-'}, "
              f"{res.bytes_downloaded / 1048576:.1f} MB; previous {res.previous or '-'}")
        if res.derive is not None:
            d = res.derive
            print(f"derive: {d.components_in} in, {d.components_out} out, {d.repaired} repaired "
                  f"({d.repair_fallback} via buffer(0)), "
                  f"{d.dropped_by_override} dropped by override, "
                  f"override hits {d.override_hits}")
        if res.anchor_zones is not None:
            print(_zones_line(res.anchor_zones))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
