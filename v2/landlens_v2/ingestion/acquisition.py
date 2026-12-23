"""Auditable ArcGIS REST acquisition into immutable local GeoJSON artifacts."""

from __future__ import annotations

import hashlib
import json
import os
import random
import secrets
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener


class ArcGisAcquisitionError(RuntimeError):
    """The source cannot be acquired without compromising completeness or provenance."""


class TransientNetworkError(ArcGisAcquisitionError):
    """A retryable connection-level failure."""


class HttpResponse(Protocol):
    status: int
    body: bytes


class HttpTransport(Protocol):
    def get(self, url: str, params: Mapping[str, str], timeout_seconds: float) -> HttpResponse: ...


@dataclass(frozen=True, slots=True)
class Response:
    status: int
    body: bytes


@dataclass(frozen=True, slots=True)
class ArcGisAcquisitionRequest:
    layer_url: str
    output_path: Path
    effective_date: date
    out_fields: tuple[str, ...]
    where: str = "1=1"
    page_size: int | None = None
    timeout_seconds: float = 30.0
    maximum_retries: int = 3
    source_url: str | None = None
    expected_geometry_types: tuple[str, ...] = ("polygon",)

    def __post_init__(self) -> None:
        parsed = _validate_public_https_url(self.layer_url, "layer_url")
        path = parsed.path.rstrip("/")
        if not ("/FeatureServer" in path or "/MapServer" in path):
            raise ValueError("layer_url must identify a FeatureServer or MapServer layer")
        if not path.rsplit("/", 1)[-1].isdigit():
            raise ValueError("layer_url must end with a numeric layer ID")
        if parsed.query or parsed.fragment:
            raise ValueError("layer_url must not contain query parameters or a fragment")
        if not self.out_fields:
            raise ValueError("at least one explicit out_field is required")
        if any(field.strip() == "*" for field in self.out_fields):
            raise ValueError("wildcard out_fields are prohibited; enumerate approved fields")
        prohibited = [field for field in self.out_fields if is_prohibited_ownership_field(field)]
        if prohibited:
            raise ValueError(
                "ownership and mailing fields are outside the approved acquisition scope: "
                + ", ".join(prohibited)
            )
        if self.page_size is not None and self.page_size <= 0:
            raise ValueError("page_size must be positive")
        if self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if not 0 <= self.maximum_retries <= 10:
            raise ValueError("maximum_retries must be between 0 and 10")
        if self.source_url is not None:
            _validate_public_https_url(self.source_url, "source_url")
        supported_geometry_types = {"point", "multipoint", "polyline", "polygon"}
        if not self.expected_geometry_types:
            raise ValueError("at least one expected_geometry_type is required")
        unexpected = sorted(set(self.expected_geometry_types).difference(supported_geometry_types))
        if unexpected:
            raise ValueError(
                "expected_geometry_types contains unsupported values: " + ", ".join(unexpected)
            )


@dataclass(frozen=True, slots=True)
class ArcGisAcquisitionResult:
    output_path: Path
    manifest_path: Path
    sha256: str
    byte_size: int
    feature_count: int
    object_id_field: str
    page_size: int
    pages: int


class SameHostHttpTransport:
    """Standard-library HTTP transport that refuses cross-host redirects."""

    def get(self, url: str, params: Mapping[str, str], timeout_seconds: float) -> Response:
        expected_host = urlparse(url).hostname
        opener = build_opener(_SameHostRedirectHandler(expected_host))
        request = Request(
            f"{url}?{urlencode(params)}",
            headers={"Accept": "application/json, application/geo+json"},
            method="GET",
        )
        try:
            with opener.open(request, timeout=timeout_seconds) as response:
                return Response(status=response.status, body=response.read())
        except HTTPError as exc:
            return Response(status=exc.code, body=exc.read())
        except URLError as exc:
            raise TransientNetworkError(f"network request failed for {url}: {exc.reason}") from exc


class _SameHostRedirectHandler(HTTPRedirectHandler):
    def __init__(self, expected_host: str | None) -> None:
        self.expected_host = expected_host

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str):
        parsed = urlparse(newurl)
        if parsed.scheme != "https" or parsed.hostname != self.expected_host:
            raise ArcGisAcquisitionError(
                f"refusing redirect away from HTTPS source host {self.expected_host}: {newurl}"
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class ArcGisAcquirer:
    def __init__(
        self,
        transport: HttpTransport | None = None,
        *,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.transport = transport or SameHostHttpTransport()
        self.sleep = sleep

    def acquire(self, request: ArcGisAcquisitionRequest) -> ArcGisAcquisitionResult:
        output = request.output_path.expanduser().resolve()
        output.parent.mkdir(parents=True, exist_ok=True)
        with _exclusive_output_lock(output):
            return self._acquire_locked(request)

    def _acquire_locked(self, request: ArcGisAcquisitionRequest) -> ArcGisAcquisitionResult:
        metadata = self._request_json(
            request.layer_url,
            {"f": "json"},
            timeout=request.timeout_seconds,
            maximum_retries=request.maximum_retries,
        )
        object_id_field = _validate_layer_metadata(
            metadata,
            request.out_fields,
            request.expected_geometry_types,
        )
        server_max = int(metadata.get("maxRecordCount") or 1000)
        page_size = min(request.page_size or server_max, server_max)
        if page_size <= 0:
            raise ArcGisAcquisitionError("ArcGIS layer reports an invalid maxRecordCount")
        id_payload = self._request_json(
            f"{request.layer_url}/query",
            {
                "f": "json",
                "where": request.where,
                "returnIdsOnly": "true",
                "returnGeometry": "false",
            },
            timeout=request.timeout_seconds,
            maximum_retries=request.maximum_retries,
        )
        expected_ids = _validate_object_id_inventory(id_payload, object_id_field)
        initial_inventory_sha256 = _inventory_sha256(expected_ids)
        initial_edit_timestamp = _edit_timestamp(metadata)

        output = request.output_path.expanduser().resolve()
        temporary = _unique_sibling(output, suffix=".part")
        feature_count = 0
        pages = 0
        returned_ids: set[int | str] = set()
        try:
            with temporary.open("w", encoding="utf-8", newline="\n") as handle:
                acquisition_metadata = {
                    "layer_url": request.layer_url,
                    "source_url": request.source_url or request.layer_url,
                    "effective_date": request.effective_date.isoformat(),
                    "acquired_at": datetime.now(UTC).isoformat(),
                    "where": request.where,
                    "out_fields": list(request.out_fields),
                    "object_id_field": object_id_field,
                    "expected_object_id_count": len(expected_ids),
                    "output_crs": "EPSG:4326",
                    "expected_geometry_types": list(request.expected_geometry_types),
                }
                handle.write('{"type":"FeatureCollection","landlens_acquisition":')
                json.dump(acquisition_metadata, handle, separators=(",", ":"), sort_keys=True)
                handle.write(',"features":[')
                first_feature = True
                for batch_start in range(0, len(expected_ids), page_size):
                    batch_ids = expected_ids[batch_start : batch_start + page_size]
                    payload = self._request_json(
                        f"{request.layer_url}/query",
                        {
                            "f": "geojson",
                            "objectIds": ",".join(str(value) for value in batch_ids),
                            "outFields": ",".join(request.out_fields),
                            "returnGeometry": "true",
                            "outSR": "4326",
                        },
                        timeout=request.timeout_seconds,
                        maximum_retries=request.maximum_retries,
                    )
                    features = _validate_feature_page(payload)
                    if payload.get("exceededTransferLimit") is True:
                        raise ArcGisAcquisitionError(
                            "ArcGIS exceeded its transfer limit for an explicit object-ID batch"
                        )
                    pages += 1
                    features = sorted(
                        features,
                        key=lambda feature: _feature_order_key(feature, object_id_field),
                    )
                    batch_returned_ids: list[int | str] = []
                    for feature in features:
                        properties = feature.get("properties")
                        object_id = (
                            properties.get(object_id_field)
                            if isinstance(properties, dict)
                            else None
                        )
                        if object_id is None:
                            raise ArcGisAcquisitionError(
                                f"feature is missing ordering field {object_id_field!r}"
                            )
                        if object_id in returned_ids:
                            raise ArcGisAcquisitionError(
                                "ArcGIS returned a duplicate object ID across batches: "
                                f"{object_id!r}"
                            )
                        returned_ids.add(object_id)
                        batch_returned_ids.append(object_id)
                        if not first_feature:
                            handle.write(",")
                        json.dump(feature, handle, separators=(",", ":"), sort_keys=True)
                        first_feature = False
                        feature_count += 1
                    if {_order_key(value) for value in batch_returned_ids} != {
                        _order_key(value) for value in batch_ids
                    }:
                        missing = sorted(
                            {_order_key(value) for value in batch_ids}.difference(
                                {_order_key(value) for value in batch_returned_ids}
                            )
                        )
                        raise ArcGisAcquisitionError(
                            f"ArcGIS object-ID batch was incomplete; missing IDs: {missing[:10]}"
                        )
                if len(returned_ids) != len(expected_ids):
                    raise ArcGisAcquisitionError(
                        f"ArcGIS acquisition incomplete: expected {len(expected_ids)} IDs, "
                        f"received {len(returned_ids)}"
                    )
                final_id_payload = self._request_json(
                    f"{request.layer_url}/query",
                    {
                        "f": "json",
                        "where": request.where,
                        "returnIdsOnly": "true",
                        "returnGeometry": "false",
                    },
                    timeout=request.timeout_seconds,
                    maximum_retries=request.maximum_retries,
                )
                final_ids = _validate_object_id_inventory(final_id_payload, object_id_field)
                if [_order_key(value) for value in final_ids] != [
                    _order_key(value) for value in expected_ids
                ]:
                    raise ArcGisAcquisitionError(
                        "ArcGIS object-ID inventory changed during acquisition"
                    )
                final_metadata = self._request_json(
                    request.layer_url,
                    {"f": "json"},
                    timeout=request.timeout_seconds,
                    maximum_retries=request.maximum_retries,
                )
                final_edit_timestamp = _edit_timestamp(final_metadata)
                if (
                    initial_edit_timestamp is not None
                    and final_edit_timestamp is not None
                    and final_edit_timestamp != initial_edit_timestamp
                ):
                    raise ArcGisAcquisitionError("ArcGIS edit timestamp changed during acquisition")
                handle.write("]}\n")
                handle.flush()
                os.fsync(handle.fileno())
        except Exception:
            temporary.unlink(missing_ok=True)
            raise

        digest = _sha256(temporary)
        manifest_path = output.with_suffix(f"{output.suffix}.manifest.json")
        manifest_staging = _unique_sibling(manifest_path, suffix=".next")
        manifest = {
            "manifest_version": "1.0",
            "artifact": {
                "filename": output.name,
                "sha256": digest,
                "byte_size": temporary.stat().st_size,
                "media_type": "application/geo+json",
            },
            "acquisition": acquisition_metadata,
            "arcgis": {
                "layer_name": metadata.get("name"),
                "service_item_id": metadata.get("serviceItemId"),
                "feature_count": feature_count,
                "expected_object_id_count": len(expected_ids),
                "initial_object_id_count": len(expected_ids),
                "final_object_id_count": len(final_ids),
                "initial_inventory_sha256": initial_inventory_sha256,
                "final_inventory_sha256": _inventory_sha256(final_ids),
                "initial_edit_timestamp": initial_edit_timestamp,
                "final_edit_timestamp": final_edit_timestamp,
                "complete": feature_count == len(expected_ids),
                "page_size": page_size,
                "pages": pages,
            },
        }
        try:
            _atomic_json(manifest_staging, manifest)
            _install_artifact_pair(
                staged_artifact=temporary,
                staged_manifest=manifest_staging,
                artifact=output,
                manifest=manifest_path,
            )
        except Exception:
            # Staging failures must never destroy a previously published pair.
            temporary.unlink(missing_ok=True)
            manifest_staging.unlink(missing_ok=True)
            manifest_staging.with_name(f".{manifest_staging.name}.part").unlink(missing_ok=True)
            raise
        return ArcGisAcquisitionResult(
            output_path=output,
            manifest_path=manifest_path,
            sha256=digest,
            byte_size=output.stat().st_size,
            feature_count=feature_count,
            object_id_field=object_id_field,
            page_size=page_size,
            pages=pages,
        )

    def _request_json(
        self,
        url: str,
        params: Mapping[str, str],
        *,
        timeout: float,
        maximum_retries: int,
    ) -> Mapping[str, Any]:
        for attempt in range(maximum_retries + 1):
            try:
                response = self.transport.get(url, params, timeout)
            except TransientNetworkError:
                if attempt < maximum_retries:
                    self.sleep(min(8.0, 0.25 * 2**attempt + random.random() * 0.1))
                    continue
                raise
            if response.status == 429 or 500 <= response.status <= 599:
                if attempt < maximum_retries:
                    self.sleep(min(8.0, 0.25 * 2**attempt + random.random() * 0.1))
                    continue
                raise ArcGisAcquisitionError(
                    f"ArcGIS request failed after {attempt + 1} attempts with HTTP "
                    f"{response.status}"
                )
            if not 200 <= response.status <= 299:
                raise ArcGisAcquisitionError(f"ArcGIS request failed with HTTP {response.status}")
            try:
                payload = json.loads(response.body)
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ArcGisAcquisitionError("ArcGIS response is not valid JSON") from exc
            if not isinstance(payload, Mapping):
                raise ArcGisAcquisitionError("ArcGIS response must be a JSON object")
            if "error" in payload:
                error = payload["error"]
                raise ArcGisAcquisitionError(f"ArcGIS service error: {error}")
            return payload
        raise AssertionError("retry loop exhausted")


def is_prohibited_ownership_field(field: str) -> bool:
    normalized = "".join(character for character in field.lower() if character.isalnum())
    sensitive_fragments = (
        "owner",
        "taxpayer",
        "grantee",
        "grantor",
        "mail",
        "careof",
        "cowner",
        "contactname",
        "assessee",
        "occupant",
        "residentname",
        "personname",
    )
    return any(fragment in normalized for fragment in sensitive_fragments)


def _validate_public_https_url(value: str, label: str):
    try:
        parsed = urlparse(value)
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"{label} is not a valid URL: {exc}") from exc
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError(f"{label} must be an absolute HTTPS URL")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError(f"{label} must not contain embedded credentials")
    if port not in {None, 443}:
        raise ValueError(f"{label} must use the default HTTPS port")
    return parsed


def _validate_layer_metadata(
    metadata: Mapping[str, Any],
    requested_fields: Sequence[str],
    expected_geometry_types: Sequence[str] = ("polygon",),
) -> str:
    if metadata.get("type") not in {"Feature Layer", None}:
        raise ArcGisAcquisitionError("ArcGIS resource is not a feature layer")
    arcgis_geometry_types = {
        "point": "esriGeometryPoint",
        "multipoint": "esriGeometryMultipoint",
        "polyline": "esriGeometryPolyline",
        "polygon": "esriGeometryPolygon",
    }
    allowed_geometry_types = {arcgis_geometry_types[value] for value in expected_geometry_types}
    geometry_type = metadata.get("geometryType")
    if geometry_type not in allowed_geometry_types:
        expected = ", ".join(expected_geometry_types)
        raise ArcGisAcquisitionError(
            f"ArcGIS layer geometry {geometry_type!r} does not match expected type(s): {expected}"
        )
    capabilities = {
        value.strip().lower() for value in str(metadata.get("capabilities") or "").split(",")
    }
    if "query" not in capabilities:
        raise ArcGisAcquisitionError("ArcGIS layer does not advertise the Query capability")
    query_formats = str(metadata.get("supportedQueryFormats") or "").lower()
    if "geojson" not in query_formats:
        raise ArcGisAcquisitionError("ArcGIS layer does not advertise GeoJSON query support")
    fields = metadata.get("fields")
    if not isinstance(fields, list):
        raise ArcGisAcquisitionError("ArcGIS layer metadata has no fields array")
    by_name = {
        str(item.get("name")): item
        for item in fields
        if isinstance(item, Mapping) and item.get("name")
    }
    missing = sorted(set(requested_fields).difference(by_name))
    if missing:
        raise ArcGisAcquisitionError(
            f"requested fields are missing from layer: {', '.join(missing)}"
        )
    object_id = metadata.get("objectIdField")
    if object_id not in by_name:
        oid_fields = [
            name for name, item in by_name.items() if item.get("type") == "esriFieldTypeOID"
        ]
        if len(oid_fields) != 1:
            raise ArcGisAcquisitionError("ArcGIS layer must expose exactly one object ID field")
        object_id = oid_fields[0]
    if object_id not in requested_fields:
        raise ArcGisAcquisitionError(f"out_fields must include ArcGIS ordering field {object_id!r}")
    return str(object_id)


def _validate_object_id_inventory(
    payload: Mapping[str, Any], object_id_field: str
) -> list[int | str]:
    if payload.get("exceededTransferLimit") is True:
        raise ArcGisAcquisitionError("ArcGIS object-ID inventory exceeded its transfer limit")
    reported_field = payload.get("objectIdFieldName")
    if reported_field is not None and str(reported_field) != object_id_field:
        raise ArcGisAcquisitionError(
            f"object-ID inventory field changed from {object_id_field!r} to {reported_field!r}"
        )
    object_ids = payload.get("objectIds")
    if not isinstance(object_ids, list):
        raise ArcGisAcquisitionError("ArcGIS returnIdsOnly response has no objectIds array")
    if any(
        isinstance(value, bool) or not isinstance(value, (int, float, str)) for value in object_ids
    ):
        raise ArcGisAcquisitionError("ArcGIS object-ID inventory contains an invalid value")
    ordered = sorted(object_ids, key=_order_key)
    if any(
        _order_key(left) == _order_key(right)
        for left, right in zip(ordered, ordered[1:], strict=False)
    ):
        raise ArcGisAcquisitionError("ArcGIS object-ID inventory contains duplicates")
    return ordered


def _validate_feature_page(payload: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    if payload.get("type") != "FeatureCollection" or not isinstance(payload.get("features"), list):
        raise ArcGisAcquisitionError("ArcGIS query response is not a GeoJSON FeatureCollection")
    features = payload["features"]
    if any(
        not isinstance(feature, Mapping) or feature.get("type") != "Feature" for feature in features
    ):
        raise ArcGisAcquisitionError("ArcGIS query returned a malformed GeoJSON feature")
    return features


def _feature_order_key(feature: Mapping[str, Any], object_id_field: str) -> tuple[int, Any]:
    properties = feature.get("properties")
    if not isinstance(properties, Mapping) or properties.get(object_id_field) is None:
        raise ArcGisAcquisitionError(f"feature is missing ordering field {object_id_field!r}")
    return _order_key(properties[object_id_field])


def _order_key(value: Any) -> tuple[int, Any]:
    if isinstance(value, bool):
        return (1, str(value))
    if isinstance(value, (int, float)):
        return (0, value)
    text = str(value)
    try:
        return (0, int(text))
    except ValueError:
        return (1, text)


def _inventory_sha256(values: Sequence[int | str]) -> str:
    canonical = json.dumps(
        [_order_key(value) for value in values], separators=(",", ":"), ensure_ascii=True
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def _edit_timestamp(metadata: Mapping[str, Any]) -> int | float | str | None:
    editing = metadata.get("editingInfo")
    if isinstance(editing, Mapping):
        for key in ("lastEditDate", "dataLastEditDate", "schemaLastEditDate"):
            value = editing.get(key)
            if isinstance(value, (int, float, str)) and not isinstance(value, bool):
                return value
    for key in ("lastEditDate", "dataLastEditDate"):
        value = metadata.get(key)
        if isinstance(value, (int, float, str)) and not isinstance(value, bool):
            return value
    return None


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


@contextmanager
def _exclusive_output_lock(output: Path):
    """Serialize acquisition and publication for one resolved output path.

    The lock file is intentionally retained. Unlinking a lock file while a
    writer waits on it can split future writers across different inodes.
    """

    import fcntl

    lock_path = output.with_name(f".{output.name}.lock")
    flags = os.O_CREAT | os.O_RDWR
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC
    descriptor = os.open(lock_path, flags, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def _unique_sibling(path: Path, *, suffix: str) -> Path:
    descriptor, name = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=suffix,
    )
    os.close(descriptor)
    return Path(name)


def _atomic_json(path: Path, payload: Mapping[str, Any]) -> None:
    temporary = path.with_name(f".{path.name}.part")
    try:
        with temporary.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _install_artifact_pair(
    *,
    staged_artifact: Path,
    staged_manifest: Path,
    artifact: Path,
    manifest: Path,
) -> None:
    """Swap a staged artifact/manifest pair with exception-safe rollback.

    POSIX does not provide a two-file rename transaction, so we retain explicit
    backups until both replacements succeed. Any raised failure restores the
    prior published pair byte-for-byte. The checksum-bound pair is verified
    immediately before and after the swap while the caller holds the output lock.
    """

    _verify_artifact_pair(
        staged_artifact,
        staged_manifest,
        expected_filename=artifact.name,
    )
    backup_token = secrets.token_hex(16)
    artifact_backup = artifact.with_name(f".{artifact.name}.{backup_token}.backup")
    manifest_backup = manifest.with_name(f".{manifest.name}.{backup_token}.backup")
    had_artifact = artifact.exists()
    had_manifest = manifest.exists()
    if had_artifact != had_manifest:
        raise ArcGisAcquisitionError(
            "refusing to replace an incomplete prior artifact/manifest publication pair"
        )
    try:
        if had_artifact:
            artifact.replace(artifact_backup)
            manifest.replace(manifest_backup)
        staged_artifact.replace(artifact)
        staged_manifest.replace(manifest)
        _verify_artifact_pair(artifact, manifest, expected_filename=artifact.name)
    except Exception:
        if artifact_backup.exists():
            artifact.unlink(missing_ok=True)
            artifact_backup.replace(artifact)
        elif not had_artifact:
            artifact.unlink(missing_ok=True)
        if manifest_backup.exists():
            manifest.unlink(missing_ok=True)
            manifest_backup.replace(manifest)
        elif not had_manifest:
            manifest.unlink(missing_ok=True)
        raise
    else:
        artifact_backup.unlink(missing_ok=True)
        manifest_backup.unlink(missing_ok=True)


def _verify_artifact_pair(
    artifact: Path,
    manifest: Path,
    *,
    expected_filename: str,
) -> None:
    try:
        payload = json.loads(manifest.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ArcGisAcquisitionError("artifact manifest is not valid JSON") from exc
    artifact_contract = payload.get("artifact") if isinstance(payload, Mapping) else None
    if not isinstance(artifact_contract, Mapping):
        raise ArcGisAcquisitionError("artifact manifest has no artifact contract")
    filename = artifact_contract.get("filename")
    checksum = artifact_contract.get("sha256")
    byte_size = artifact_contract.get("byte_size")
    if filename != expected_filename:
        raise ArcGisAcquisitionError("artifact manifest filename does not match publication target")
    if not isinstance(checksum, str) or len(checksum) != 64:
        raise ArcGisAcquisitionError("artifact manifest has an invalid SHA-256 checksum")
    if isinstance(byte_size, bool) or not isinstance(byte_size, int) or byte_size < 0:
        raise ArcGisAcquisitionError("artifact manifest has an invalid byte size")
    if artifact.stat().st_size != byte_size:
        raise ArcGisAcquisitionError("published artifact byte size does not match its manifest")
    if _sha256(artifact) != checksum:
        raise ArcGisAcquisitionError("published artifact checksum does not match its manifest")
