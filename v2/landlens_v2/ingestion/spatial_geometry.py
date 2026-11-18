"""Generic spatial evidence geometry validation, repair, and projection."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .spatial_config import SpatialLayerAdapter


class SpatialGeometryError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class SpatialGeometry:
    wkb_4326: bytes
    geojson_4326: Mapping[str, Any]
    geometry_type: str
    repaired: bool
    source_crs: str


def normalize_spatial_geometry(
    geometry: Mapping[str, Any] | None,
    *,
    source_crs: str | None,
    adapter: SpatialLayerAdapter,
) -> SpatialGeometry:
    from pyproj import CRS, Transformer
    from shapely import force_2d, from_geojson, is_valid, make_valid, to_wkb, transform
    from shapely.geometry import mapping

    if geometry is None:
        raise SpatialGeometryError("geometry is null")
    try:
        shape = from_geojson(json.dumps(geometry))
    except Exception as exc:
        raise SpatialGeometryError(f"geometry cannot be parsed: {exc}") from exc
    if shape is None or shape.is_empty:
        raise SpatialGeometryError("geometry is empty")
    shape = force_2d(shape)
    repaired = not bool(is_valid(shape))
    if repaired:
        shape = make_valid(shape)
    if shape.is_empty or not is_valid(shape):
        raise SpatialGeometryError("geometry remains invalid after repair")
    if shape.geom_type not in adapter.allowed_geometry_types:
        raise SpatialGeometryError(
            f"geometry type {shape.geom_type!r} is not allowed; expected "
            f"{', '.join(adapter.allowed_geometry_types)}"
        )
    resolved_crs = source_crs or adapter.source_crs_fallback
    if not resolved_crs:
        raise SpatialGeometryError("source CRS is missing and the adapter has no fallback")
    try:
        source = CRS.from_user_input(resolved_crs)
        output = CRS.from_user_input(adapter.output_crs)
        transformer = Transformer.from_crs(source, output, always_xy=True)
        result = transform(shape, transformer.transform, interleaved=False)
    except Exception as exc:
        raise SpatialGeometryError(f"geometry transformation failed: {exc}") from exc
    if result.is_empty or not is_valid(result):
        raise SpatialGeometryError("transformed geometry is empty or invalid")
    bounds = result.bounds
    if output.to_epsg() == 4326 and (
        bounds[0] < -180 or bounds[2] > 180 or bounds[1] < -90 or bounds[3] > 90
    ):
        raise SpatialGeometryError("transformed geometry falls outside EPSG:4326 bounds")
    return SpatialGeometry(
        wkb_4326=to_wkb(result, byte_order=1, include_srid=False),
        geojson_4326=mapping(result),
        geometry_type=result.geom_type,
        repaired=repaired,
        source_crs=source.to_string(),
    )
