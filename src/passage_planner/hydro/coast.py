"""Land/water classification using OSM water polygons.

Purpose: determine whether a point is on land or water using the OpenStreetMap
    water-polygons-split-4326 shapefile (downloaded by data_sync.py). Used by
    the obstacle checker to identify land crossings and by the corridor solver
    for waypoint validation.
Version: v3 (2026-12-02) - data_path() for landdist.py (TODO-046b).
    v2 (2026-11-20) - TODO-046a: reimplemented is_water on pyogrio.raw +
    shapely (removed silent geopandas dependency); added regional GeoPackage
    builder for millisecond per-point queries via R-tree spatial index.
Scope: PRODUCTION - passage-planner hydro subsystem.
Architecture:
    Reads water-polygons-split-4326/ shapefile or a regional GeoPackage clip
    with pyogrio.raw (NOT pyogrio.read_dataframe, which needs geopandas).
    Each polygon is ocean/lake; a point NOT inside any polygon is land.
    build_regional_gpkg() clips the global dataset to the cruising box and
    writes a GPKG with built-in R-tree index; CoastChecker prefers the GPKG
    when present, falls back to the shapefile.
Invocation: CoastChecker(osm_water_dir) for queries; build_regional_gpkg()
    as a one-time data-prep step (see Operations.md).
"""

from __future__ import annotations

import logging
from pathlib import Path

from ..errors import HydroError

log = logging.getLogger("passage_planner.coast")

try:
    import pyogrio
    _HAS_PYOGRIO = True
except ImportError:
    _HAS_PYOGRIO = False

try:
    from shapely.geometry import Point
    _HAS_SHAPELY = True
except ImportError:
    _HAS_SHAPELY = False

# Regional clip constants
REGIONAL_GPKG_NAME = "cruising_region.gpkg"
CRUISING_BOX: tuple[float, float, float, float] = (-99.0, 4.0, -55.0, 33.0)


def _find_shp_in(directory: Path) -> Path | None:
    """Find the first .shp file under *directory*."""
    candidates = list(directory.glob("**/*.shp"))
    return candidates[0] if candidates else None


class CoastChecker:
    """Check whether a point is on land or water using OSM water polygons.

    Prefers a regional GeoPackage (``cruising_region.gpkg``, built by
    :func:`build_regional_gpkg`) for millisecond queries via its R-tree
    spatial index. Falls back to the original shapefile (~0.5 s/query).
    """

    def __init__(self, osm_water_dir: Path) -> None:
        if not _HAS_PYOGRIO:
            raise HydroError(
                "pyogrio is not installed — run: pip install 'passage-planner[charts]'"
            )
        if not _HAS_SHAPELY:
            raise HydroError("shapely is not installed — run: pip install shapely")
        self.osm_water_dir = osm_water_dir
        self._data: Path | None = None

    @property
    def available(self) -> bool:
        return self.osm_water_dir.exists() and self._resolve_data() is not None

    def _resolve_data(self) -> Path | None:
        """Find the best data source: regional GPKG (fast) or shapefile."""
        if self._data is not None:
            return self._data
        gpkg = self.osm_water_dir / REGIONAL_GPKG_NAME
        if gpkg.exists():
            self._data = gpkg
            return gpkg
        shp = _find_shp_in(self.osm_water_dir)
        if shp is not None:
            self._data = shp
        return self._data

    def data_path(self) -> Path | None:
        """The water-polygon file queries read, or None if there is none."""
        return self._resolve_data() if self.osm_water_dir.exists() else None

    def is_water(self, lat: float, lon: float) -> bool | None:
        """Return True if the point is in a water polygon, False if not, None if no data."""
        path = self._resolve_data()
        if path is None:
            return None
        deg = 0.01
        bbox = (lon - deg, lat - deg, lon + deg, lat + deg)
        try:
            _, _, geom_bytes, _ = pyogrio.raw.read(
                str(path), bbox=bbox, read_geometry=True, force_2d=True,
            )
        except Exception as exc:
            log.warning("OSM water read failed: %s", exc)
            return None
        if geom_bytes is None or len(geom_bytes) == 0:
            return False
        from shapely import wkb
        pt = Point(lon, lat)
        for gb in geom_bytes:
            if gb is None:
                continue
            if wkb.loads(gb).contains(pt):
                return True
        return False

    def is_land(self, lat: float, lon: float) -> bool | None:
        result = self.is_water(lat, lon)
        if result is None:
            return None
        return not result


def build_regional_gpkg(
    osm_water_dir: Path,
    output: Path | None = None,
    *,
    bbox: tuple[float, float, float, float] = CRUISING_BOX,
) -> Path:
    """Clip OSM water polygons to a bounding box and write a GeoPackage.

    The GPKG format includes a built-in R-tree spatial index, so per-point
    queries drop from ~0.5 s (cold shapefile read) to milliseconds.

    Parameters
    ----------
    osm_water_dir
        Directory containing the ``water-polygons-split-4326`` shapefile.
    output
        Destination GPKG.  Defaults to ``<osm_water_dir>/cruising_region.gpkg``.
    bbox
        ``(lon_min, lat_min, lon_max, lat_max)`` for the clip.

    Returns
    -------
    Path
        The written GeoPackage.
    """
    if not _HAS_PYOGRIO:
        raise HydroError("pyogrio is required — run: pip install 'passage-planner[charts]'")
    import pyogrio.raw

    shp = _find_shp_in(osm_water_dir)
    if shp is None:
        raise HydroError(f"No .shp found in {osm_water_dir}")

    if output is None:
        output = osm_water_dir / REGIONAL_GPKG_NAME

    log.info("Clipping OSM water polygons bbox=%s → %s ...", bbox, output)
    meta, _fids, geom_bytes, field_data = pyogrio.raw.read(
        str(shp), bbox=bbox, read_geometry=True, force_2d=True,
    )
    if geom_bytes is None or len(geom_bytes) == 0:
        raise HydroError("No water polygons found in the bounding box")

    fields = list(meta.get("fields", []))
    pyogrio.raw.write(
        str(output),
        geom_bytes,
        field_data if field_data else [],
        fields,
        crs=meta.get("crs", "EPSG:4326"),
        geometry_type=meta.get("geometry_type", "Polygon"),
        driver="GPKG",
    )
    log.info("Wrote %d polygons to %s", len(geom_bytes), output)
    return output


def coastline_for_bbox(
    osm_water_dir: Path,
    lat_min: float, lat_max: float,
    lon_min: float, lon_max: float,
    simplify_deg: float = 0.02,
) -> list[list[tuple[float, float]]] | None:
    """Extract simplified water-polygon exteriors for a bounding box.

    Returns list of closed polylines ``[(lat, lon), ...]`` — the exterior
    rings of every OSM water polygon that intersects *bbox*, simplified to
    *simplify_deg* degrees.  The caller renders them as filled water areas;
    the boundary between fill and the chart background is the coastline.

    Returns ``None`` when the data directory is missing or the required
    libraries (pyogrio, shapely) are not installed.
    """
    if not _HAS_PYOGRIO or not _HAS_SHAPELY:
        return None
    candidates = list(osm_water_dir.glob("**/*.shp"))
    if not candidates:
        return None
    shp = candidates[0]

    bbox = (lon_min, lat_min, lon_max, lat_max)
    try:
        _, _, geom_bytes, _ = pyogrio.raw.read(
            str(shp), bbox=bbox, read_geometry=True, force_2d=True,
        )
    except Exception as exc:
        log.warning("OSM water coastline read failed: %s", exc)
        return None
    if geom_bytes is None or len(geom_bytes) == 0:
        return None

    from shapely import wkb
    from shapely.geometry import MultiPolygon, Polygon

    polys: list[list[tuple[float, float]]] = []
    for gb in geom_bytes:
        if gb is None:
            continue
        geom = wkb.loads(gb)
        simplified = geom.simplify(simplify_deg, preserve_topology=False)
        if simplified.is_empty:
            continue
        parts: list[Polygon] = []
        if isinstance(simplified, Polygon):
            parts = [simplified]
        elif isinstance(simplified, MultiPolygon):
            parts = list(simplified.geoms)
        for p in parts:
            coords = list(p.exterior.coords)
            if len(coords) >= 3:
                polys.append([(lat, lon) for lon, lat in coords])
    return polys if polys else None


# ---------------------------------------------------------------------------
# Political boundaries from Natural Earth 110m admin-0
# ---------------------------------------------------------------------------

CountryBorders = list[list[tuple[float, float]]]
GeoLabel = tuple[float, float, str, str]  # (lat, lon, name, css_class)


def borders_for_bbox(
    ne_shapefile: Path,
    lat_min: float, lat_max: float,
    lon_min: float, lon_max: float,
    simplify_deg: float = 0.05,
) -> CountryBorders | None:
    """Extract country border polylines from a Natural Earth admin-0 shapefile."""
    if not _HAS_PYOGRIO or not _HAS_SHAPELY:
        return None
    if not ne_shapefile.exists():
        return None

    bbox = (lon_min, lat_min, lon_max, lat_max)
    try:
        _, _, geom_bytes, _ = pyogrio.raw.read(
            str(ne_shapefile), bbox=bbox, read_geometry=True, force_2d=True,
        )
    except Exception as exc:
        log.warning("Natural Earth read failed: %s", exc)
        return None
    if geom_bytes is None or len(geom_bytes) == 0:
        return None

    from shapely import wkb
    from shapely.geometry import MultiPolygon, Polygon

    borders: CountryBorders = []
    for gb in geom_bytes:
        if gb is None:
            continue
        geom = wkb.loads(gb)
        simplified = geom.simplify(simplify_deg, preserve_topology=False)
        if simplified.is_empty:
            continue
        parts: list[Polygon] = []
        if isinstance(simplified, Polygon):
            parts = [simplified]
        elif isinstance(simplified, MultiPolygon):
            parts = list(simplified.geoms)
        for p in parts:
            coords = list(p.exterior.coords)
            if len(coords) >= 3:
                borders.append([(lat, lon) for lon, lat in coords])
    return borders if borders else None


def labels_for_bbox(
    ne_shapefile: Path,
    lat_min: float, lat_max: float,
    lon_min: float, lon_max: float,
) -> list[GeoLabel] | None:
    """Extract country name labels from Natural Earth admin-0.

    Returns ``[(lat, lon, name, css_class), ...]`` using the dataset's
    optimized LABEL_X/LABEL_Y positions.
    """
    if not _HAS_PYOGRIO:
        return None
    if not ne_shapefile.exists():
        return None

    bbox = (lon_min, lat_min, lon_max, lat_max)
    cols = ["NAME", "LABEL_X", "LABEL_Y", "LABELRANK"]
    try:
        meta, _, _, field_data = pyogrio.raw.read(
            str(ne_shapefile), bbox=bbox, read_geometry=False, columns=cols,
        )
    except Exception as exc:
        log.warning("Natural Earth label read failed: %s", exc)
        return None
    if field_data is None or len(field_data) == 0:
        return None

    field_names = list(meta.get("fields", []))
    if not field_names or "NAME" not in field_names:
        return None

    ni = field_names.index("NAME")
    xi = field_names.index("LABEL_X")
    yi = field_names.index("LABEL_Y")
    ri = field_names.index("LABELRANK")

    n_rows = len(field_data[0]) if field_data[0] is not None else 0
    if n_rows == 0:
        return None

    labels: list[GeoLabel] = []
    for i in range(n_rows):
        name = str(field_data[ni][i])
        try:
            lx = float(field_data[xi][i])
            ly = float(field_data[yi][i])
            rank = int(field_data[ri][i])
        except (TypeError, ValueError):
            continue
        if not (lat_min <= ly <= lat_max and lon_min <= lx <= lon_max):
            continue
        css = "lb-sm" if rank >= 5 else ("lb-md" if rank >= 3 else "lb-lg")
        labels.append((ly, lx, name, css))
    return labels if labels else None
