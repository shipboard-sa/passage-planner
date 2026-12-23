"""Prepare the local reef GeoPackage from the UNEP-WCMC shapefile.

Purpose: take the downloaded UNEP-WCMC "Global Distribution of Coral Reefs"
    shapefile and produce a Caribbean-clipped GeoPackage with R-tree spatial
    index for fast per-point queries by reef.py.
Version: v1 (2026-11-23)
Scope: STANDALONE UTILITY - run once after downloading the shapefile.
Architecture:
    The UNEP-WCMC dataset (v4.1) is a global shapefile of warm-water coral
    reef polygons. This script clips to the Caribbean cruising box, repairs
    invalid geometries (buffer(0)), and writes a GeoPackage with a single
    "reef" layer. The output goes to <charts_root>/reef/reef.gpkg.
    Data source: https://data.unep-wcmc.org/datasets/1
    Licence: UNEP-WCMC General Data License (non-commercial, attribution).
    Citation: UNEP-WCMC, WorldFish Centre, WRI, TNC (2021).
Invocation:
    python -m passage_planner.hydro.reef_prepare --shapefile PATH --root E:\\charts\\reef
    python -m passage_planner.hydro.reef_prepare --shapefile PATH --root ... --status
    python -m passage_planner.hydro.reef_prepare --root ... --status   (check what is installed)
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..errors import HydroError

log = logging.getLogger("passage_planner.reef_prepare")

try:
    import numpy as np
    import pyogrio
    import pyogrio.raw
    import shapely
    from shapely.geometry import MultiPolygon, Polygon  # noqa: F401
    _HAS_LIBS = True
except ImportError:  # pragma: no cover
    _HAS_LIBS = False

# Caribbean + Bahamas + Lesser Antilles cruising box (matches coast.py CRUISING_BOX).
CARIBBEAN_BBOX: tuple[float, float, float, float] = (-99.0, 4.0, -55.0, 33.0)

GPKG_NAME = "reef.gpkg"
LAYER = "reef"
STATUS_FILE = "reef_status.json"


def _find_shp(path: Path) -> Path:
    """Resolve shapefile: exact .shp, or search a directory."""
    if path.is_file() and path.suffix.lower() == ".shp":
        return path
    if path.is_dir():
        candidates = list(path.glob("**/*.shp"))
        if len(candidates) == 1:
            return candidates[0]
        if len(candidates) > 1:
            raise HydroError(
                f"Multiple .shp files in {path} — specify the exact file")
        raise HydroError(f"No .shp file found in {path}")
    raise HydroError(f"{path} is not a shapefile or directory")


def prepare(
    shapefile: Path,
    root: Path,
    *,
    bbox: tuple[float, float, float, float] = CARIBBEAN_BBOX,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Clip the UNEP-WCMC shapefile to the Caribbean and write a GeoPackage.

    Returns a status dict with polygon counts and the output path.
    """
    if not _HAS_LIBS:
        raise HydroError(
            "pyogrio/shapely not installed — run: pip install 'passage-planner[charts]'")

    shp = _find_shp(shapefile)
    log.info("Reading %s (bbox=%s)...", shp, bbox)

    _meta, _fids, geom_bytes, _field_data = pyogrio.raw.read(
        str(shp), bbox=bbox, read_geometry=True, force_2d=True,
    )
    if geom_bytes is None or len(geom_bytes) == 0:
        raise HydroError(f"No reef polygons found in bbox {bbox}")

    # Repair invalid geometries and filter empties
    good_geoms: list[bytes] = []
    repaired = 0
    dropped = 0
    for gb in geom_bytes:
        if gb is None:
            dropped += 1
            continue
        geom = shapely.from_wkb(gb)
        if geom.is_empty:
            dropped += 1
            continue
        if not geom.is_valid:
            geom = geom.buffer(0)
            repaired += 1
            if geom.is_empty:
                dropped += 1
                continue
        good_geoms.append(geom.wkb)

    status: dict[str, Any] = {
        "source": str(shp),
        "bbox": list(bbox),
        "total_in_bbox": len(geom_bytes),
        "valid": len(good_geoms),
        "repaired": repaired,
        "dropped": dropped,
        "prepared_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }

    if dry_run:
        status["dry_run"] = True
        return status

    root.mkdir(parents=True, exist_ok=True)
    output = root / GPKG_NAME
    tmp = root / "reef_new.gpkg"

    geom_array = np.array(good_geoms, dtype=object)
    pyogrio.raw.write(
        str(tmp),
        geom_array,
        field_data=[],
        fields=[],
        crs="EPSG:4326",
        geometry_type="MultiPolygon",
        driver="GPKG",
        layer=LAYER,
    )

    # Atomic replace
    import os
    os.replace(tmp, output)

    status["output"] = str(output)
    status["output_size_mb"] = round(output.stat().st_size / 1048576, 1)

    # Write status file
    (root / STATUS_FILE).write_text(
        json.dumps(status, indent=2), encoding="utf-8")

    log.info(
        "Wrote %d reef polygons to %s (%.1f MB; %d repaired, %d dropped)",
        len(good_geoms), output, status["output_size_mb"], repaired, dropped,
    )
    return status


def print_status(root: Path) -> int:
    """Print what is installed in the reef store."""
    gpkg = root / GPKG_NAME
    if not gpkg.is_file():
        print(f"{root}: no reef data installed")
        print("  Download from: https://data.unep-wcmc.org/datasets/1")
        print(f"  Then: python -m passage_planner.hydro.reef_prepare"
              f" --shapefile <PATH> --root {root}")
        return 1
    status_file = root / STATUS_FILE
    if status_file.is_file():
        try:
            st = json.loads(status_file.read_text(encoding="utf-8"))
            print(f"Reef data: {st.get('valid', '?')} polygons, "
                  f"{st.get('output_size_mb', '?')} MB, prepared {st.get('prepared_utc', '?')}")
            print(f"  Source: {st.get('source', '?')}")
            print(f"  Bbox: {st.get('bbox', '?')}")
        except (OSError, ValueError):
            print(f"Reef data: {gpkg} exists but status file unreadable")
    else:
        size_mb = gpkg.stat().st_size / 1048576
        print(f"Reef data: {gpkg} ({size_mb:.1f} MB, no status file)")
    from .reef import CITATION, LICENCE
    print(f"  {CITATION}")
    print(f"  {LICENCE}")
    return 0


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="python -m passage_planner.hydro.reef_prepare",
        description="Prepare the local reef GeoPackage from UNEP-WCMC shapefile.",
    )
    p.add_argument("--shapefile", type=Path,
                   help="path to the UNEP-WCMC .shp file or its parent directory")
    p.add_argument("--root", type=Path, required=True,
                   help="reef store root (e.g. E:\\charts\\reef)")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--status", action="store_true",
                   help="show what is installed (no network)")
    p.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        stream=sys.stderr, format="%(asctime)s %(levelname)s %(message)s",
    )

    if args.status:
        return print_status(args.root)

    if args.shapefile is None:
        print("error: --shapefile is required (unless --status)", file=sys.stderr)
        return 3

    try:
        status = prepare(args.shapefile, args.root, dry_run=args.dry_run)
    except HydroError as exc:
        log.error("%s", exc)
        return 1

    if args.dry_run:
        print(f"dry run: {status['valid']} polygons would be written "
              f"({status['repaired']} repaired, {status['dropped']} dropped)")
    else:
        print(f"prepared: {status['valid']} polygons, "
              f"{status.get('output_size_mb', '?')} MB -> {status.get('output')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
