"""Geometry repair, projection, and deterministic parcel measurements."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from .adapters import CountyAdapter


class GeometryNormalizationError(ValueError):
    """A source feature cannot become a trustworthy polygon snapshot."""


@dataclass(frozen=True, slots=True)
class NormalizedGeometry:
    wkb_4326: bytes
    geojson_4326: Mapping[str, Any]
    gis_acres: Decimal
    repaired: bool
    source_crs: str


def normalize_geometry(
    geometry: Mapping[str, Any] | None,
    *,
    source_crs: str | None,
    adapter: CountyAdapter,
) -> NormalizedGeometry:
    try:
        from pyproj import CRS, Transformer
        from shapely import force_2d, from_geojson, is_valid, make_valid, to_wkb, transform
        from shapely.geometry import MultiPolygon, mapping
    except ImportError as exc:
        raise RuntimeError("shapely and pyproj are required for parcel ingestion") from exc

    if geometry is None:
        raise GeometryNormalizationError("geometry is null")
    try:
        shape = from_geojson(__import__("json").dumps(geometry))
    except Exception as exc:
        raise GeometryNormalizationError(f"geometry cannot be parsed: {exc}") from exc
    if shape is None or shape.is_empty:
        raise GeometryNormalizationError("geometry is empty")
    shape = force_2d(shape)
    repaired = not bool(is_valid(shape))
    if repaired:
        shape = make_valid(shape)
    polygons = _polygonal_parts(shape)
    if not polygons:
        raise GeometryNormalizationError("geometry has no polygonal area after repair")
    polygon = MultiPolygon(polygons)

    resolved_source_crs = source_crs or adapter.source_crs_fallback
    if not resolved_source_crs:
        raise GeometryNormalizationError("source CRS is missing and the adapter has no fallback")
    try:
        source = CRS.from_user_input(resolved_source_crs)
        output = CRS.from_user_input(adapter.output_crs)
        area = CRS.from_user_input(adapter.area_crs)
    except Exception as exc:
        raise GeometryNormalizationError(f"invalid CRS configuration: {exc}") from exc

    try:
        output_transformer = Transformer.from_crs(source, output, always_xy=True)
        output_polygon = transform(polygon, output_transformer.transform, interleaved=False)
        area_transformer = Transformer.from_crs(source, area, always_xy=True)
        projected_polygon = transform(polygon, area_transformer.transform, interleaved=False)
    except Exception as exc:
        raise GeometryNormalizationError(f"geometry transformation failed: {exc}") from exc
    if output_polygon.is_empty or not output_polygon.is_valid:
        output_polygon = make_valid(output_polygon)
        repaired = True
    output_polygons = _polygonal_parts(output_polygon)
    if not output_polygons:
        raise GeometryNormalizationError("transformed geometry has no polygonal area")
    output_polygon = MultiPolygon(output_polygons)
    west, south, east, north = output_polygon.bounds
    if west < -180 or east > 180 or south < -90 or north > 90:
        raise GeometryNormalizationError("transformed geometry falls outside EPSG:4326 bounds")

    acres = (Decimal(str(projected_polygon.area)) / adapter.acre_square_units).quantize(
        Decimal("0.000001"), rounding=ROUND_HALF_UP
    )
    if acres < adapter.minimum_geometry_area_acres:
        raise GeometryNormalizationError(
            f"geometry area {acres} acres is below minimum {adapter.minimum_geometry_area_acres}"
        )
    return NormalizedGeometry(
        wkb_4326=to_wkb(output_polygon, byte_order=1, include_srid=False),
        geojson_4326=mapping(output_polygon),
        gis_acres=acres,
        repaired=repaired,
        source_crs=source.to_string(),
    )


def _polygonal_parts(shape: Any) -> list[Any]:
    if shape.geom_type == "Polygon":
        return [shape]
    if shape.geom_type == "MultiPolygon":
        return list(shape.geoms)
    if hasattr(shape, "geoms"):
        return [part for child in shape.geoms for part in _polygonal_parts(child)]
    return []
