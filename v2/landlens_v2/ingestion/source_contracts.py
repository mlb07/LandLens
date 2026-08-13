"""Checksum-bound source and geography contracts for strict ingestion adapters.

The generic ingestion engines intentionally remain usable without this contract.  A
production adapter opts in by declaring ``source_contract``; once it does, an
adjacent manifest and every record must satisfy the declared source, field,
geometry, predicate, and geography assertions before repository writes begin.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import urlunparse

from .acquisition import _validate_public_https_url, is_prohibited_ownership_field


class SourceContractConfigurationError(ValueError):
    """A configured source contract is unsafe or internally inconsistent."""


class SourceContractError(RuntimeError):
    """An artifact or feature does not satisfy its configured source contract."""


_MANIFEST_KINDS = {"arcgis_acquisition", "operator_asserted_official_download"}
_GEOMETRY_FAMILIES = {"point", "multipoint", "polyline", "polygon"}


@dataclass(frozen=True, slots=True)
class GeographyContract:
    country: str
    state_code: str
    county_fips: str
    wgs84_bounds: tuple[float, float, float, float]
    tolerance_degrees: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "country": self.country,
            "state_code": self.state_code,
            "county_fips": self.county_fips,
            "wgs84_bounds": list(self.wgs84_bounds),
            "tolerance_degrees": self.tolerance_degrees,
        }


@dataclass(frozen=True, slots=True)
class SourceContract:
    manifest_required: bool
    manifest_kinds: tuple[str, ...]
    source_urls: tuple[str, ...]
    required_fields: tuple[str, ...]
    required_nonblank_fields: tuple[str, ...]
    required_numeric_fields: tuple[str, ...]
    required_nonnegative_fields: tuple[str, ...]
    expected_geometry_types: tuple[str, ...]
    record_equalities: Mapping[str, Any]
    geography: GeographyContract
    arcgis_layer_url: str | None = None
    arcgis_where: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "manifest_required": self.manifest_required,
            "manifest_kinds": list(self.manifest_kinds),
            "source_urls": [_normalize_url(value) for value in self.source_urls],
            "required_fields": list(self.required_fields),
            "required_nonblank_fields": list(self.required_nonblank_fields),
            "required_numeric_fields": list(self.required_numeric_fields),
            "required_nonnegative_fields": list(self.required_nonnegative_fields),
            "expected_geometry_types": list(self.expected_geometry_types),
            "record_equalities": dict(self.record_equalities),
            "geography": self.geography.to_dict(),
            "arcgis_layer_url": (
                _normalize_url(self.arcgis_layer_url) if self.arcgis_layer_url else None
            ),
            "arcgis_where": (
                normalize_where_clause(self.arcgis_where) if self.arcgis_where else None
            ),
        }

    @property
    def fingerprint(self) -> str:
        payload = json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class ValidatedSourceManifest:
    payload: Mapping[str, Any]
    kind: str
    expected_feature_count: int
    artifact_sha256: str


def load_source_contract(raw: Any, *, label: str = "source_contract") -> SourceContract | None:
    """Parse an opt-in source contract from an adapter JSON value."""

    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise SourceContractConfigurationError(f"{label} must be an object")
    allowed_keys = {
        "manifest_required",
        "manifest_kinds",
        "source_urls",
        "required_fields",
        "required_nonblank_fields",
        "required_numeric_fields",
        "required_nonnegative_fields",
        "expected_geometry_types",
        "record_equalities",
        "geography",
        "arcgis_layer_url",
        "arcgis_where",
    }
    unknown = sorted(set(raw).difference(allowed_keys))
    if unknown:
        raise SourceContractConfigurationError(
            f"{label} contains unsupported keys: {', '.join(unknown)}"
        )

    manifest_required = raw.get("manifest_required", True)
    if not isinstance(manifest_required, bool):
        raise SourceContractConfigurationError(f"{label}.manifest_required must be boolean")
    manifest_kinds = _nonempty_unique_strings(raw.get("manifest_kinds"), "manifest_kinds")
    unsupported_kinds = sorted(set(manifest_kinds).difference(_MANIFEST_KINDS))
    if unsupported_kinds:
        raise SourceContractConfigurationError(
            f"{label}.manifest_kinds contains unsupported values: {', '.join(unsupported_kinds)}"
        )

    source_urls = _nonempty_unique_strings(raw.get("source_urls"), "source_urls")
    for value in source_urls:
        _validate_public_https_url(value, f"{label}.source_urls")
    required_fields = _unique_strings(raw.get("required_fields", []), "required_fields")
    if any(not value.strip() or value.strip() == "*" for value in required_fields):
        raise SourceContractConfigurationError(
            f"{label}.required_fields must be explicit non-empty field names"
        )
    sensitive = sorted(field for field in required_fields if is_prohibited_ownership_field(field))
    if sensitive:
        raise SourceContractConfigurationError(
            f"{label}.required_fields contains prohibited ownership or mailing fields: "
            + ", ".join(sensitive)
        )
    required_nonblank_fields = _unique_strings(
        raw.get("required_nonblank_fields", []), "required_nonblank_fields"
    )
    if not set(required_nonblank_fields).issubset(required_fields):
        raise SourceContractConfigurationError(
            f"{label}.required_nonblank_fields must also appear in required_fields"
        )
    required_numeric_fields = _unique_strings(
        raw.get("required_numeric_fields", []), "required_numeric_fields"
    )
    if not set(required_numeric_fields).issubset(required_nonblank_fields):
        raise SourceContractConfigurationError(
            f"{label}.required_numeric_fields must also appear in required_nonblank_fields"
        )
    required_nonnegative_fields = _unique_strings(
        raw.get("required_nonnegative_fields", []), "required_nonnegative_fields"
    )
    if not set(required_nonnegative_fields).issubset(required_numeric_fields):
        raise SourceContractConfigurationError(
            f"{label}.required_nonnegative_fields must also appear in required_numeric_fields"
        )

    expected_geometry_types = tuple(
        value.lower()
        for value in _nonempty_unique_strings(
            raw.get("expected_geometry_types"), "expected_geometry_types"
        )
    )
    unsupported_geometries = sorted(set(expected_geometry_types).difference(_GEOMETRY_FAMILIES))
    if unsupported_geometries:
        raise SourceContractConfigurationError(
            f"{label}.expected_geometry_types contains unsupported values: "
            + ", ".join(unsupported_geometries)
        )

    equalities = raw.get("record_equalities", {})
    if not isinstance(equalities, Mapping):
        raise SourceContractConfigurationError(f"{label}.record_equalities must be an object")
    equality_fields = tuple(str(value) for value in equalities)
    if not set(equality_fields).issubset(required_fields):
        raise SourceContractConfigurationError(
            f"{label}.record_equalities fields must also appear in required_fields"
        )
    if any(isinstance(value, (Mapping, list, tuple, set)) for value in equalities.values()):
        raise SourceContractConfigurationError(
            f"{label}.record_equalities values must be scalar JSON values"
        )

    geography = _load_geography(raw.get("geography"), label=label)
    layer_url = raw.get("arcgis_layer_url")
    where = raw.get("arcgis_where")
    if "arcgis_acquisition" in manifest_kinds:
        if not isinstance(layer_url, str) or not layer_url.strip():
            raise SourceContractConfigurationError(
                f"{label}.arcgis_layer_url is required for ArcGIS manifests"
            )
        _validate_public_https_url(layer_url, f"{label}.arcgis_layer_url")
        if _normalize_url(layer_url) not in {_normalize_url(value) for value in source_urls}:
            raise SourceContractConfigurationError(
                f"{label}.arcgis_layer_url must appear in source_urls"
            )
        if not isinstance(where, str) or not where.strip():
            raise SourceContractConfigurationError(
                f"{label}.arcgis_where must be an explicit non-empty predicate"
            )
        normalize_where_clause(where)
    elif layer_url is not None or where is not None:
        raise SourceContractConfigurationError(
            f"{label}.arcgis_layer_url/arcgis_where require arcgis_acquisition"
        )

    return SourceContract(
        manifest_required=manifest_required,
        manifest_kinds=manifest_kinds,
        source_urls=source_urls,
        required_fields=required_fields,
        required_nonblank_fields=required_nonblank_fields,
        required_numeric_fields=required_numeric_fields,
        required_nonnegative_fields=required_nonnegative_fields,
        expected_geometry_types=expected_geometry_types,
        record_equalities={str(key): value for key, value in equalities.items()},
        geography=geography,
        arcgis_layer_url=str(layer_url) if layer_url is not None else None,
        arcgis_where=str(where) if where is not None else None,
    )


def normalize_where_clause(value: str) -> str:
    """Canonicalize harmless ArcGIS SQL whitespace/casing without rewriting literals."""

    if not isinstance(value, str) or not value.strip():
        raise SourceContractConfigurationError("ArcGIS where predicate must not be empty")
    result: list[str] = []
    in_quote = False
    index = 0
    while index < len(value):
        character = value[index]
        if character == "'":
            result.append(character)
            if in_quote and index + 1 < len(value) and value[index + 1] == "'":
                result.append("'")
                index += 2
                continue
            in_quote = not in_quote
        elif in_quote:
            result.append(character)
        elif not character.isspace():
            result.append(character.upper())
        index += 1
    if in_quote:
        raise SourceContractConfigurationError("ArcGIS where predicate has an unmatched quote")
    normalized = "".join(result)
    if not normalized:
        raise SourceContractConfigurationError("ArcGIS where predicate must not be empty")
    return normalized


def validate_source_manifest(
    path: Path,
    *,
    adapter_key: str,
    adapter_version: str,
    contract: SourceContract,
    source_uri: str | None,
    coverage: Mapping[str, Any],
    coverage_complete: bool,
    effective_date: Any,
) -> ValidatedSourceManifest | None:
    """Validate an adjacent manifest before an artifact is opened or registered."""

    requested_source = _normalize_url(source_uri) if source_uri is not None else None
    if requested_source is not None and requested_source not in {
        _normalize_url(value) for value in contract.source_urls
    }:
        raise SourceContractError("requested source URI does not match the adapter source contract")
    if not contract.manifest_required:
        return None

    artifact_path = path.expanduser().resolve(strict=True)
    manifest_path = artifact_path.with_suffix(f"{artifact_path.suffix}.manifest.json")
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise SourceContractError(
            "strict source contract requires a readable adjacent checksum manifest"
        ) from exc
    if not isinstance(payload, Mapping):
        raise SourceContractError("source manifest must be a JSON object")
    artifact = payload.get("artifact")
    artifact_sha256 = _sha256(artifact_path)
    if not isinstance(artifact, Mapping) or artifact.get("sha256") != artifact_sha256:
        raise SourceContractError("source manifest checksum does not match the artifact")

    acquisition = payload.get("acquisition")
    arcgis = payload.get("arcgis")
    assertion = payload.get("landlens_source_assertion")
    if isinstance(acquisition, Mapping) and isinstance(arcgis, Mapping):
        kind = "arcgis_acquisition"
        expected_count = _validate_arcgis_manifest(
            acquisition, arcgis, contract, effective_date=effective_date
        )
        if requested_source != _normalize_url(str(acquisition.get("source_url", ""))):
            raise SourceContractError(
                "ArcGIS manifest source URL does not match the ingestion request"
            )
        if isinstance(assertion, Mapping):
            asserted_count = _validate_operator_assertion(
                assertion,
                adapter_key=adapter_key,
                adapter_version=adapter_version,
                contract=contract,
                effective_date=effective_date,
            )
            if asserted_count != expected_count:
                raise SourceContractError(
                    "operator source assertion count does not match ArcGIS inventory"
                )
    elif isinstance(assertion, Mapping):
        kind = str(assertion.get("kind", ""))
        expected_count = _validate_operator_assertion(
            assertion,
            adapter_key=adapter_key,
            adapter_version=adapter_version,
            contract=contract,
            effective_date=effective_date,
        )
        if requested_source != _normalize_url(str(assertion.get("source_url", ""))):
            raise SourceContractError(
                "operator source assertion URL does not match the ingestion request"
            )
    else:
        raise SourceContractError(
            "source manifest is neither an ArcGIS acquisition nor an operator assertion"
        )
    if kind not in contract.manifest_kinds:
        raise SourceContractError(
            f"manifest kind {kind!r} is not allowed by the adapter source contract"
        )

    if coverage_complete:
        if not isinstance(assertion, Mapping):
            raise SourceContractError(
                "coverage_complete requires a manifest-bound independent coverage assertion"
            )
        _validate_coverage_assertion(assertion.get("coverage_verification"), coverage)
    return ValidatedSourceManifest(
        payload=payload,
        kind=kind,
        expected_feature_count=expected_count,
        artifact_sha256=artifact_sha256,
    )


def validate_manifest_feature_count(
    manifest: ValidatedSourceManifest | None, observed_count: int
) -> None:
    if manifest is None:
        return
    if observed_count != manifest.expected_feature_count:
        raise SourceContractError(
            "source manifest feature count does not match parsed records: "
            f"expected {manifest.expected_feature_count}, observed {observed_count}"
        )


def validate_manifest_artifact(
    manifest: ValidatedSourceManifest | None, path: Path, described_sha256: str
) -> None:
    """Refuse a file replaced before or during ingestion after strict preflight."""

    if manifest is None:
        return
    current_sha256 = _sha256(path.expanduser().resolve(strict=True))
    if manifest.artifact_sha256 != described_sha256 or current_sha256 != described_sha256:
        raise SourceContractError(
            "source artifact changed after its checksum-bound manifest was validated"
        )


def validate_feature_contract(
    contract: SourceContract,
    *,
    properties: Mapping[str, Any],
    geometry_4326: Mapping[str, Any] | None,
    geometry_type: str | None,
    sequence: int,
) -> None:
    """Validate one source record against field, predicate, geometry, and county scope."""

    missing = [field for field in contract.required_fields if field not in properties]
    if missing:
        raise SourceContractError(
            f"feature {sequence} is missing source-contract fields: {', '.join(missing)}"
        )
    blank = [
        field
        for field in contract.required_nonblank_fields
        if properties.get(field) is None or str(properties.get(field)).strip() == ""
    ]
    if blank:
        raise SourceContractError(
            f"feature {sequence} has blank required source-contract fields: {', '.join(blank)}"
        )
    invalid_numeric = []
    negative_numeric = []
    for field in contract.required_numeric_fields:
        try:
            value = Decimal(str(properties[field]).replace(",", "").strip())
        except (InvalidOperation, ValueError):
            invalid_numeric.append(field)
            continue
        if not value.is_finite():
            invalid_numeric.append(field)
        elif field in contract.required_nonnegative_fields and value < 0:
            negative_numeric.append(field)
    if invalid_numeric:
        raise SourceContractError(
            f"feature {sequence} has invalid numeric source-contract fields: "
            + ", ".join(invalid_numeric)
        )
    if negative_numeric:
        raise SourceContractError(
            f"feature {sequence} has negative source-contract fields: "
            + ", ".join(negative_numeric)
        )
    for field, expected in contract.record_equalities.items():
        actual = properties.get(field)
        if not _equal_scalar(actual, expected):
            raise SourceContractError(
                f"feature {sequence} violates source predicate {field}={expected!r}; "
                f"observed {actual!r}"
            )
    if geometry_type is not None:
        family = _geometry_family(geometry_type)
        if family not in contract.expected_geometry_types:
            raise SourceContractError(
                f"feature {sequence} geometry {geometry_type!r} violates expected source "
                f"geometry {', '.join(contract.expected_geometry_types)}"
            )
    if geometry_4326 is None:
        return
    try:
        from shapely.geometry import shape

        bounds = shape(geometry_4326).bounds
    except Exception as exc:
        raise SourceContractError(
            f"feature {sequence} normalized geometry cannot be checked against county bounds"
        ) from exc
    west, south, east, north = contract.geography.wgs84_bounds
    tolerance = contract.geography.tolerance_degrees
    if (
        bounds[0] < west - tolerance
        or bounds[1] < south - tolerance
        or bounds[2] > east + tolerance
        or bounds[3] > north + tolerance
    ):
        raise SourceContractError(
            f"feature {sequence} falls outside the declared {contract.geography.county_fips} "
            "county WGS84 envelope (including configured tolerance)"
        )


def build_operator_assertion(
    *,
    adapter_key: str,
    adapter_version: str,
    contract: SourceContract,
    expected_feature_count: int,
    asserted_by: str,
    basis: str,
    asserted_at: datetime,
    effective_date: Any,
    coverage: Mapping[str, Any] | None = None,
    coverage_complete_reviewed: bool = False,
    coverage_basis: str | None = None,
) -> dict[str, Any]:
    """Create the explicit human assertion portion of a local-source manifest."""

    if expected_feature_count <= 0:
        raise ValueError("expected_feature_count must be positive")
    if not asserted_by.strip() or not basis.strip():
        raise ValueError("asserted_by and basis must be non-empty")
    assertion: dict[str, Any] = {
        "kind": "operator_asserted_official_download",
        "adapter_key": adapter_key,
        "adapter_version": adapter_version,
        "contract_fingerprint": contract.fingerprint,
        "source_url": contract.source_urls[0],
        "effective_date": effective_date.isoformat(),
        "geography": contract.geography.to_dict(),
        "expected_feature_count": expected_feature_count,
        "asserted_by": asserted_by.strip(),
        "asserted_at": asserted_at.isoformat(),
        "basis": basis.strip(),
        # This helper records a local operator assertion.  It never upgrades it
        # into a publisher attestation.
        "publisher_verified": False,
    }
    if coverage_complete_reviewed:
        if coverage is None or not coverage_basis or not coverage_basis.strip():
            raise ValueError(
                "coverage and a non-empty coverage_basis are required for complete review"
            )
        assertion["coverage_verification"] = {
            "complete": True,
            "independently_verified": True,
            "coverage": dict(coverage),
            "reviewed_by": asserted_by.strip(),
            "reviewed_at": asserted_at.isoformat(),
            "basis": coverage_basis.strip(),
        }
    return assertion


def _validate_arcgis_manifest(
    acquisition: Mapping[str, Any],
    arcgis: Mapping[str, Any],
    contract: SourceContract,
    *,
    effective_date: Any,
) -> int:
    if contract.arcgis_layer_url is None or contract.arcgis_where is None:
        raise SourceContractError("adapter does not declare an ArcGIS acquisition contract")
    if _normalize_url(str(acquisition.get("layer_url", ""))) != _normalize_url(
        contract.arcgis_layer_url
    ):
        raise SourceContractError("ArcGIS manifest layer URL does not match the adapter contract")
    if _normalize_url(str(acquisition.get("source_url", ""))) not in {
        _normalize_url(value) for value in contract.source_urls
    }:
        raise SourceContractError("ArcGIS manifest source URL does not match the adapter contract")
    if acquisition.get("effective_date") != effective_date.isoformat():
        raise SourceContractError(
            "ArcGIS manifest effective date does not match the ingestion request"
        )
    try:
        actual_where = normalize_where_clause(str(acquisition.get("where", "")))
    except SourceContractConfigurationError as exc:
        raise SourceContractError("ArcGIS manifest has an invalid where predicate") from exc
    if actual_where != normalize_where_clause(contract.arcgis_where):
        raise SourceContractError("ArcGIS manifest where predicate does not match the adapter")
    out_fields = acquisition.get("out_fields")
    if not isinstance(out_fields, list) or any(not isinstance(value, str) for value in out_fields):
        raise SourceContractError("ArcGIS manifest out_fields is malformed")
    if "*" in {field.strip() for field in out_fields}:
        raise SourceContractError("ArcGIS manifest cannot use wildcard out_fields")
    missing = sorted(set(contract.required_fields).difference(out_fields))
    if missing:
        raise SourceContractError(
            "ArcGIS manifest is missing required out_fields: " + ", ".join(missing)
        )
    actual_geometries = acquisition.get("expected_geometry_types")
    if not isinstance(actual_geometries, list) or {
        str(value).lower() for value in actual_geometries
    } != set(contract.expected_geometry_types):
        raise SourceContractError(
            "ArcGIS manifest expected geometry does not match the adapter contract"
        )
    if str(acquisition.get("output_crs", "")).upper() != "EPSG:4326":
        raise SourceContractError("ArcGIS manifest output CRS must be EPSG:4326")
    expected = arcgis.get("expected_object_id_count")
    count = arcgis.get("feature_count")
    initial_count = arcgis.get("initial_object_id_count")
    final_count = arcgis.get("final_object_id_count")
    initial_hash = arcgis.get("initial_inventory_sha256")
    final_hash = arcgis.get("final_inventory_sha256")
    if (
        arcgis.get("complete") is not True
        or isinstance(expected, bool)
        or not isinstance(expected, int)
        or expected <= 0
        or isinstance(count, bool)
        or not isinstance(count, int)
        or count != expected
        or isinstance(initial_count, bool)
        or initial_count != expected
        or isinstance(final_count, bool)
        or final_count != expected
        or not isinstance(initial_hash, str)
        or not re.fullmatch(r"[0-9a-f]{64}", initial_hash)
        or final_hash != initial_hash
    ):
        raise SourceContractError(
            "ArcGIS manifest does not prove a positive, stable, complete ID inventory"
        )
    if "initial_edit_timestamp" not in arcgis or "final_edit_timestamp" not in arcgis:
        raise SourceContractError("ArcGIS manifest does not record edit-timestamp stability")
    initial_edit = arcgis.get("initial_edit_timestamp")
    final_edit = arcgis.get("final_edit_timestamp")
    if initial_edit is not None and final_edit is not None and initial_edit != final_edit:
        raise SourceContractError("ArcGIS manifest edit timestamp changed during acquisition")
    return count


def _validate_operator_assertion(
    assertion: Mapping[str, Any],
    *,
    adapter_key: str,
    adapter_version: str,
    contract: SourceContract,
    effective_date: Any,
) -> int:
    if assertion.get("kind") != "operator_asserted_official_download":
        raise SourceContractError("operator source manifest kind is invalid")
    if assertion.get("adapter_key") != adapter_key:
        raise SourceContractError("operator source assertion names the wrong adapter")
    if assertion.get("adapter_version") != adapter_version:
        raise SourceContractError("operator source assertion names the wrong adapter version")
    if assertion.get("contract_fingerprint") != contract.fingerprint:
        raise SourceContractError("operator source assertion does not match the adapter contract")
    if assertion.get("effective_date") != effective_date.isoformat():
        raise SourceContractError(
            "operator source assertion effective date does not match the ingestion request"
        )
    if _normalize_url(str(assertion.get("source_url", ""))) not in {
        _normalize_url(value) for value in contract.source_urls
    }:
        raise SourceContractError("operator source assertion names the wrong source URL")
    if assertion.get("geography") != contract.geography.to_dict():
        raise SourceContractError("operator source assertion names the wrong geography")
    expected = assertion.get("expected_feature_count")
    if isinstance(expected, bool) or not isinstance(expected, int) or expected <= 0:
        raise SourceContractError("operator source assertion requires a positive feature count")
    for field in ("asserted_by", "asserted_at", "basis"):
        if not isinstance(assertion.get(field), str) or not assertion[field].strip():
            raise SourceContractError(f"operator source assertion requires {field}")
    return expected


def _validate_coverage_assertion(value: Any, coverage: Mapping[str, Any]) -> None:
    if not isinstance(value, Mapping):
        raise SourceContractError(
            "coverage_complete requires a manifest-bound independent coverage assertion"
        )
    if value.get("complete") is not True or value.get("independently_verified") is not True:
        raise SourceContractError("coverage assertion must be complete and independently verified")
    if value.get("coverage") != dict(coverage):
        raise SourceContractError("coverage assertion does not match adapter coverage")
    for field in ("reviewed_by", "reviewed_at", "basis"):
        if not isinstance(value.get(field), str) or not value[field].strip():
            raise SourceContractError(f"coverage assertion requires {field}")


def _load_geography(value: Any, *, label: str) -> GeographyContract:
    if not isinstance(value, Mapping):
        raise SourceContractConfigurationError(f"{label}.geography must be an object")
    allowed = {"country", "state_code", "county_fips", "wgs84_bounds", "tolerance_degrees"}
    unknown = sorted(set(value).difference(allowed))
    if unknown:
        raise SourceContractConfigurationError(
            f"{label}.geography contains unsupported keys: {', '.join(unknown)}"
        )
    if str(value.get("country", "")).upper() != "US":
        raise SourceContractConfigurationError(f"{label}.geography.country must be US")
    state = str(value.get("state_code", "")).upper()
    county = str(value.get("county_fips", ""))
    if not re.fullmatch(r"[A-Z]{2}", state):
        raise SourceContractConfigurationError(
            f"{label}.geography.state_code must be a two-letter code"
        )
    if not re.fullmatch(r"[0-9]{5}", county):
        raise SourceContractConfigurationError(f"{label}.geography.county_fips must be five digits")
    raw_bounds = value.get("wgs84_bounds")
    if (
        not isinstance(raw_bounds, list)
        or len(raw_bounds) != 4
        or any(isinstance(item, bool) or not isinstance(item, (int, float)) for item in raw_bounds)
    ):
        raise SourceContractConfigurationError(
            f"{label}.geography.wgs84_bounds must contain four numbers"
        )
    bounds = tuple(float(item) for item in raw_bounds)
    west, south, east, north = bounds
    if not (-180 <= west < east <= 180 and -90 <= south < north <= 90):
        raise SourceContractConfigurationError(
            f"{label}.geography.wgs84_bounds is not a valid lon/lat envelope"
        )
    tolerance = value.get("tolerance_degrees", 0)
    if isinstance(tolerance, bool) or not isinstance(tolerance, (int, float)):
        raise SourceContractConfigurationError(
            f"{label}.geography.tolerance_degrees must be numeric"
        )
    tolerance_float = float(tolerance)
    if not 0 <= tolerance_float <= 0.25:
        raise SourceContractConfigurationError(
            f"{label}.geography.tolerance_degrees must be between 0 and 0.25"
        )
    return GeographyContract(
        country="US",
        state_code=state,
        county_fips=county,
        wgs84_bounds=(west, south, east, north),
        tolerance_degrees=tolerance_float,
    )


def _nonempty_unique_strings(value: Any, field: str) -> tuple[str, ...]:
    result = _unique_strings(value, field)
    if not result:
        raise SourceContractConfigurationError(f"source_contract.{field} must not be empty")
    return result


def _unique_strings(value: Any, field: str) -> tuple[str, ...]:
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise SourceContractConfigurationError(f"source_contract.{field} must be a string array")
    result = tuple(item.strip() for item in value)
    if len(set(result)) != len(result):
        raise SourceContractConfigurationError(f"source_contract.{field} must be unique")
    return result


def _normalize_url(value: str) -> str:
    try:
        parsed = _validate_public_https_url(value, "source URL")
    except ValueError as exc:
        raise SourceContractError(str(exc)) from exc
    host = (parsed.hostname or "").lower()
    netloc = host if parsed.port in {None, 443} else f"{host}:{parsed.port}"
    return urlunparse(("https", netloc, parsed.path.rstrip("/"), "", "", ""))


def _geometry_family(value: str) -> str:
    mapping = {
        "Point": "point",
        "MultiPoint": "multipoint",
        "LineString": "polyline",
        "MultiLineString": "polyline",
        "Polygon": "polygon",
        "MultiPolygon": "polygon",
    }
    return mapping.get(value, value.lower())


def _equal_scalar(actual: Any, expected: Any) -> bool:
    if isinstance(actual, str) and isinstance(expected, str):
        return actual.strip().casefold() == expected.strip().casefold()
    return actual == expected


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
