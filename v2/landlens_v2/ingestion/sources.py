"""Local source discovery, hashing, archive handling, and feature readers."""

from __future__ import annotations

import csv
import hashlib
import json
import shutil
import tempfile
from collections.abc import Iterator, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from zipfile import BadZipFile, ZipFile

from .types import ArtifactMetadata, VectorFeature


class SourceReadError(RuntimeError):
    """The supplied artifact cannot safely be interpreted as parcel data."""


def validate_complete_acquisition_artifact(path: Path, observed_count: int) -> None:
    """Require a matching, explicit completeness manifest before reconciliation.

    Complete-snapshot mode can retire data, so an operator flag alone is not
    sufficient. The adjacent manifest is produced atomically by our ArcGIS
    acquirer and binds its expected inventory to the exact artifact checksum.
    Other publishers can be supported later with an equally explicit manifest
    contract; they are never silently assumed complete.
    """
    artifact_path = path.expanduser().resolve(strict=True)
    manifest_path = artifact_path.with_suffix(f"{artifact_path.suffix}.manifest.json")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise SourceReadError(
            "complete-snapshot reconciliation requires a readable adjacent acquisition manifest"
        ) from exc
    artifact = manifest.get("artifact") if isinstance(manifest, Mapping) else None
    arcgis = manifest.get("arcgis") if isinstance(manifest, Mapping) else None
    if not isinstance(artifact, Mapping) or not isinstance(arcgis, Mapping):
        raise SourceReadError("complete-snapshot acquisition manifest is malformed")
    if artifact.get("sha256") != sha256_file(artifact_path):
        raise SourceReadError("complete-snapshot manifest checksum does not match the artifact")
    expected = arcgis.get("expected_object_id_count")
    feature_count = arcgis.get("feature_count")
    if (
        arcgis.get("complete") is not True
        or isinstance(expected, bool)
        or not isinstance(expected, int)
        or expected <= 0
        or isinstance(feature_count, bool)
        or not isinstance(feature_count, int)
        or feature_count != expected
        or observed_count != expected
    ):
        raise SourceReadError(
            "complete-snapshot manifest count is empty, incomplete, or does not match "
            "parsed records"
        )


VECTOR_SUFFIXES = (".gpkg", ".shp", ".geojson", ".json")
ATTRIBUTE_SUFFIXES = (".csv", ".dbf", ".gpkg", ".shp", ".geojson", ".json")


def sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def describe_artifact(
    path: str | Path,
    *,
    effective_date: date,
    role: str,
    source_uri: str | None = None,
) -> ArtifactMetadata:
    artifact_path = Path(path).expanduser().resolve(strict=True)
    if not artifact_path.is_file():
        raise SourceReadError(f"source artifact is not a file: {artifact_path}")
    return ArtifactMetadata(
        path=artifact_path,
        original_filename=artifact_path.name,
        source_uri=source_uri or artifact_path.as_uri(),
        sha256=sha256_file(artifact_path),
        byte_size=artifact_path.stat().st_size,
        effective_date=effective_date,
        role=role,
    )


@dataclass(slots=True)
class PreparedSource(AbstractContextManager["PreparedSource"]):
    artifact: ArtifactMetadata
    data_path: Path
    temporary_root: Path | None = None

    def __enter__(self) -> PreparedSource:
        return self

    def __exit__(self, *args: object) -> None:
        if self.temporary_root is not None:
            shutil.rmtree(self.temporary_root, ignore_errors=True)


def prepare_source(
    artifact: ArtifactMetadata,
    *,
    allowed_suffixes: tuple[str, ...],
    member: str | None = None,
) -> PreparedSource:
    if artifact.path.suffix.lower() != ".zip":
        _validate_suffix(artifact.path, allowed_suffixes)
        return PreparedSource(artifact=artifact, data_path=artifact.path)

    # macOS exposes the temporary directory through ``/var`` while resolving
    # children to ``/private/var``. Resolve the root once so the ZIP-slip guard
    # compares canonical paths on every platform.
    temporary_root = Path(tempfile.mkdtemp(prefix="landlens-ingest-")).resolve()
    try:
        with ZipFile(artifact.path) as archive:
            members = [item for item in archive.infolist() if not item.is_dir()]
            for item in members:
                destination = (temporary_root / item.filename).resolve()
                if temporary_root not in destination.parents:
                    raise SourceReadError(f"unsafe ZIP member path: {item.filename}")
                if item.external_attr >> 16 & 0o170000 == 0o120000:
                    raise SourceReadError(
                        f"symbolic links are not allowed in ZIP files: {item.filename}"
                    )
            archive.extractall(temporary_root)
    except (BadZipFile, OSError) as exc:
        shutil.rmtree(temporary_root, ignore_errors=True)
        raise SourceReadError(f"cannot extract {artifact.path.name}: {exc}") from exc

    candidates = sorted(
        path
        for path in temporary_root.rglob("*")
        if path.is_file() and path.suffix.lower() in allowed_suffixes
    )
    if member is not None:
        member_key = Path(member).as_posix().lstrip("./")
        candidates = [
            path
            for path in candidates
            if path.relative_to(temporary_root).as_posix() == member_key or path.name == member
        ]
    # A shapefile's DBF is a sidecar, not a second input candidate.
    if any(path.suffix.lower() == ".shp" for path in candidates):
        candidates = [path for path in candidates if path.suffix.lower() != ".dbf"]
    if len(candidates) != 1:
        discovered = ", ".join(path.relative_to(temporary_root).as_posix() for path in candidates)
        shutil.rmtree(temporary_root, ignore_errors=True)
        if not candidates:
            raise SourceReadError(f"no supported data file found in {artifact.path.name}")
        raise SourceReadError(
            f"multiple data files found in {artifact.path.name}; select one with --geometry-member "
            f"or --attributes-member: {discovered}"
        )
    return PreparedSource(artifact=artifact, data_path=candidates[0], temporary_root=temporary_root)


def read_vector_features(path: Path, *, layer: str | None = None) -> Iterator[VectorFeature]:
    suffix = path.suffix.lower()
    if suffix in {".json", ".geojson"}:
        yield from _read_geojson(path)
        return
    if suffix not in {".gpkg", ".shp"}:
        raise SourceReadError(f"unsupported vector format: {path.suffix}")
    yield from _read_with_pyogrio(path, layer=layer)


def read_attribute_records(path: Path, *, layer: str | None = None) -> Iterator[Mapping[str, Any]]:
    if path.suffix.lower() == ".csv":
        try:
            with path.open("r", encoding="utf-8-sig", newline="") as handle:
                for row in csv.DictReader(handle):
                    yield dict(row)
        except (OSError, UnicodeError, csv.Error) as exc:
            raise SourceReadError(f"cannot read attribute CSV {path}: {exc}") from exc
        return
    for feature in read_vector_features(path, layer=layer):
        yield feature.properties


def json_safe_mapping(properties: Mapping[str, Any]) -> dict[str, Any]:
    return {str(key): _json_safe(value) for key, value in properties.items()}


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if hasattr(value, "item"):
        return _json_safe(value.item())
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, Mapping):
        return json_safe_mapping(value)
    return str(value)


def _read_geojson(path: Path) -> Iterator[VectorFeature]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise SourceReadError(f"cannot read GeoJSON {path}: {exc}") from exc
    if payload.get("type") != "FeatureCollection" or not isinstance(payload.get("features"), list):
        raise SourceReadError(f"GeoJSON must be a FeatureCollection: {path}")
    crs = _geojson_crs(payload) or "EPSG:4326"
    for sequence, feature in enumerate(payload["features"], start=1):
        if not isinstance(feature, Mapping) or feature.get("type") != "Feature":
            raise SourceReadError(f"GeoJSON feature {sequence} is not a valid Feature")
        properties = feature.get("properties")
        yield VectorFeature(
            sequence=sequence,
            properties=json_safe_mapping(properties if isinstance(properties, Mapping) else {}),
            geometry=(
                feature.get("geometry") if isinstance(feature.get("geometry"), Mapping) else None
            ),
            source_crs=crs,
        )


def _geojson_crs(payload: Mapping[str, Any]) -> str | None:
    crs = payload.get("crs")
    if not isinstance(crs, Mapping):
        return None
    properties = crs.get("properties")
    if not isinstance(properties, Mapping):
        return None
    name = properties.get("name")
    if not isinstance(name, str):
        return None
    if "EPSG::" in name:
        return f"EPSG:{name.rsplit('EPSG::', 1)[1]}"
    if "EPSG:" in name.upper():
        return f"EPSG:{name.upper().rsplit('EPSG:', 1)[1]}"
    return name


def _read_with_pyogrio(path: Path, *, layer: str | None) -> Iterator[VectorFeature]:
    try:
        from pyogrio.raw import read as ogr_read
        from shapely import from_wkb
        from shapely.geometry import mapping
    except ImportError as exc:
        raise SourceReadError(
            "pyogrio and shapely are required to read GeoPackage, shapefile, and DBF inputs"
        ) from exc
    try:
        metadata, _fids, geometry_values, field_values = ogr_read(path, layer=layer)
    except Exception as exc:
        raise SourceReadError(f"cannot read vector source {path}: {exc}") from exc
    fields = [str(value) for value in metadata.get("fields", ())]
    crs = metadata.get("crs")
    source_layer = metadata.get("layer_name") or layer
    record_count = len(field_values[0]) if field_values else len(geometry_values or ())
    for index in range(record_count):
        properties = {
            field: _json_safe(values[index])
            for field, values in zip(fields, field_values, strict=True)
        }
        geometry = None
        if geometry_values is not None and geometry_values[index] is not None:
            geometry = mapping(from_wkb(geometry_values[index]))
        yield VectorFeature(
            sequence=index + 1,
            properties=properties,
            geometry=geometry,
            source_crs=str(crs) if crs else None,
            source_layer=str(source_layer) if source_layer else None,
        )


def _validate_suffix(path: Path, allowed_suffixes: tuple[str, ...]) -> None:
    if path.suffix.lower() not in allowed_suffixes:
        raise SourceReadError(
            f"unsupported source format {path.suffix!r}; expected one of "
            f"{', '.join(allowed_suffixes)}"
        )
