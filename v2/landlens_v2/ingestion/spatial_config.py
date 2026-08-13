"""Validated configuration contract for nationally reusable spatial evidence layers."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .acquisition import _validate_public_https_url, is_prohibited_ownership_field
from .source_contracts import SourceContract, load_source_contract


class SpatialLayerConfigurationError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class SpatialLayerAdapter:
    adapter_key: str
    adapter_version: str
    dataset_key: str
    dataset_name: str
    publisher: str
    source_url: str
    license: str | None
    coverage: Mapping[str, Any]
    coverage_complete: bool
    update_cadence: str | None
    limitations: tuple[str, ...]
    layer_key: str
    layer_name: str
    category: str
    metric_key: str
    evidence_domain: str
    evidence_class: str
    is_constraint: bool
    expected_for_residential: bool
    freshness_days: int | None
    constraint_threshold: Mapping[str, Any] | None
    unit: str | None
    value_field: str | None
    aggregation: str
    source_key_fields: tuple[str, ...]
    retained_fields: tuple[str, ...]
    source_crs_fallback: str | None
    output_crs: str
    allowed_geometry_types: tuple[str, ...]
    source_contract: SourceContract | None = None

    @property
    def dataset_identity(self) -> dict[str, Any]:
        """Immutable publisher/dataset contract shared by every layer using its key."""

        return {
            "identity_contract_version": "1",
            "adapter_class": "spatial_layer",
            "dataset_key": self.dataset_key,
            "dataset_name": self.dataset_name,
            "publisher": self.publisher,
            "source_url": self.source_url,
            "license": self.license,
            "coverage": dict(self.coverage),
            "update_cadence": self.update_cadence,
            "limitations": list(self.limitations),
        }

    @property
    def dataset_identity_fingerprint(self) -> str:
        return hashlib.sha256(
            json.dumps(
                self.dataset_identity,
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()

    def source_key(self, properties: Mapping[str, Any]) -> str:
        values: list[str] = []
        for field in self.source_key_fields:
            value = properties.get(field)
            text = "" if value is None else str(value).strip()
            if not text:
                raise ValueError(f"source key field {field!r} is missing")
            values.append(text)
        return "|".join(values)

    def retained_attributes(self, properties: Mapping[str, Any]) -> dict[str, Any]:
        return {field: properties.get(field) for field in self.retained_fields}

    def layer_configuration(self) -> dict[str, Any]:
        configuration = {
            "adapter_key": self.adapter_key,
            "adapter_version": self.adapter_version,
            "dataset_key": self.dataset_key,
            "dataset_publisher": self.publisher,
            "dataset_source_url": self.source_url,
            "coverage": dict(self.coverage),
            "evidence_domain": self.evidence_domain,
            "freshness_days": self.freshness_days,
            "coverage_complete": self.coverage_complete,
            "constraint_threshold": self.constraint_threshold,
            "unit": self.unit,
            "value_field": self.value_field,
            "aggregation": self.aggregation,
            "source_key_fields": list(self.source_key_fields),
            "retained_fields": list(self.retained_fields),
            "allowed_geometry_types": list(self.allowed_geometry_types),
            "source_contract_fingerprint": (
                self.source_contract.fingerprint if self.source_contract else None
            ),
        }
        if self.constraint_threshold is not None:
            configuration.update(self.constraint_threshold)
        return configuration


def load_spatial_layer_adapter(path: str | Path) -> SpatialLayerAdapter:
    config_path = Path(path)
    try:
        raw = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SpatialLayerConfigurationError(f"cannot load {config_path}: {exc}") from exc
    if not isinstance(raw, Mapping):
        raise SpatialLayerConfigurationError("spatial adapter must be a JSON object")
    required = {
        "adapter_key",
        "adapter_version",
        "dataset_key",
        "dataset_name",
        "publisher",
        "source_url",
        "coverage",
        "limitations",
        "layer_key",
        "layer_name",
        "category",
        "metric_key",
        "evidence_domain",
        "evidence_class",
        "is_constraint",
        "expected_for_residential",
        "source_key_fields",
        "retained_fields",
        "output_crs",
        "allowed_geometry_types",
    }
    optional = {
        "license",
        "coverage_complete",
        "update_cadence",
        "freshness_days",
        "constraint_threshold",
        "unit",
        "value_field",
        "aggregation",
        "source_crs_fallback",
        "source_contract",
    }
    missing = sorted(required.difference(raw))
    if missing:
        raise SpatialLayerConfigurationError(f"missing keys: {', '.join(missing)}")
    unknown = sorted(set(raw).difference(required | optional))
    if unknown:
        raise SpatialLayerConfigurationError(
            "adapter contains unsupported keys: " + ", ".join(unknown)
        )
    for key in (
        "adapter_key",
        "adapter_version",
        "dataset_key",
        "dataset_name",
        "publisher",
        "source_url",
        "layer_key",
        "layer_name",
        "category",
        "metric_key",
        "evidence_domain",
        "evidence_class",
        "output_crs",
    ):
        if not isinstance(raw[key], str) or not raw[key].strip():
            raise SpatialLayerConfigurationError(f"{key} must be a non-empty string")
    for key in ("is_constraint", "expected_for_residential"):
        if not isinstance(raw[key], bool):
            raise SpatialLayerConfigurationError(f"{key} must be boolean")
    if not isinstance(raw["limitations"], list) or any(
        not isinstance(value, str) for value in raw["limitations"]
    ):
        raise SpatialLayerConfigurationError("limitations must be a string array")
    for key in ("license", "update_cadence", "source_crs_fallback", "unit", "value_field"):
        if raw.get(key) is not None and not isinstance(raw[key], str):
            raise SpatialLayerConfigurationError(f"{key} must be a string or null")
    if raw["category"] not in {"constraint", "road", "district", "demographic"}:
        raise SpatialLayerConfigurationError("category is not supported by the canonical model")
    if raw["evidence_class"] not in {
        "authoritative",
        "confirmed",
        "strong",
        "context",
        "user_provided",
        "unknown",
    }:
        raise SpatialLayerConfigurationError("invalid evidence_class")
    _validate_public_https_url(raw["source_url"], "source_url")
    for key in ("adapter_key", "dataset_key", "layer_key", "metric_key", "evidence_domain"):
        if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{1,159}", raw[key]):
            raise SpatialLayerConfigurationError(f"{key} must be a stable machine key")
    for key in ("source_key_fields", "retained_fields", "allowed_geometry_types"):
        if not isinstance(raw[key], list) or any(
            not isinstance(value, str) or not value.strip() for value in raw[key]
        ):
            raise SpatialLayerConfigurationError(f"{key} must be a string array")
    source_keys = tuple(raw["source_key_fields"])
    retained = tuple(raw["retained_fields"])
    if not source_keys:
        raise SpatialLayerConfigurationError("source_key_fields must not be empty")
    if len(set(source_keys)) != len(source_keys) or len(set(retained)) != len(retained):
        raise SpatialLayerConfigurationError("configured field lists must not contain duplicates")
    sensitive = [
        field for field in (*source_keys, *retained) if is_prohibited_ownership_field(field)
    ]
    if sensitive:
        raise SpatialLayerConfigurationError(
            "owner and mailing fields are outside the approved spatial-layer scope: "
            + ", ".join(sorted(set(sensitive)))
        )
    freshness = raw.get("freshness_days")
    if freshness is not None and (
        isinstance(freshness, bool) or not isinstance(freshness, int) or freshness <= 0
    ):
        raise SpatialLayerConfigurationError("freshness_days must be a positive integer or null")
    coverage = raw["coverage"]
    allowed_coverage_keys = {
        "country",
        "state",
        "state_code",
        "states",
        "state_codes",
        "county_fips",
        "counties",
    }
    if not isinstance(coverage, Mapping) or not coverage:
        raise SpatialLayerConfigurationError("coverage must be a non-empty object")
    unknown_coverage = set(coverage) - allowed_coverage_keys
    if unknown_coverage:
        raise SpatialLayerConfigurationError(
            "coverage contains unsupported keys: " + ", ".join(sorted(unknown_coverage))
        )
    if coverage.get("country") != "US":
        raise SpatialLayerConfigurationError("coverage.country must be US")
    for key in ("state", "state_code"):
        if key in coverage and (
            not isinstance(coverage[key], str) or not re.fullmatch(r"[A-Za-z]{2}", coverage[key])
        ):
            raise SpatialLayerConfigurationError(f"coverage.{key} must be a two-letter code")
    for key in ("states", "state_codes"):
        if key not in coverage:
            continue
        values = coverage.get(key, [])
        if (
            not isinstance(values, list)
            or not values
            or any(
                not isinstance(value, str) or not re.fullmatch(r"[A-Za-z]{2}", value)
                for value in values
            )
            or len(set(values)) != len(values)
        ):
            raise SpatialLayerConfigurationError(
                f"coverage.{key} must be a non-empty list of two-letter codes"
            )
    for key in ("county_fips", "counties"):
        if key not in coverage:
            continue
        values = coverage.get(key, [])
        if (
            not isinstance(values, list)
            or not values
            or any(
                not isinstance(value, str) or not re.fullmatch(r"[0-9]{5}", value)
                for value in values
            )
            or len(set(values)) != len(values)
        ):
            raise SpatialLayerConfigurationError(
                f"coverage.{key} must be a non-empty list of five-digit FIPS codes"
            )
    coverage_complete = raw.get("coverage_complete", False)
    if not isinstance(coverage_complete, bool):
        raise SpatialLayerConfigurationError("coverage_complete must be boolean")
    source_contract = load_source_contract(raw.get("source_contract"))
    if source_contract is not None:
        state_codes = {
            str(value).upper()
            for key in ("state", "state_code", "states", "state_codes")
            for value in (
                coverage.get(key, [])
                if isinstance(coverage.get(key), list)
                else [coverage.get(key)]
            )
            if value
        }
        county_fips_values = {
            str(value) for key in ("county_fips", "counties") for value in coverage.get(key, [])
        }
        if state_codes and source_contract.geography.state_code not in state_codes:
            raise SpatialLayerConfigurationError(
                "source_contract geography state does not match adapter coverage"
            )
        if county_fips_values and source_contract.geography.county_fips not in county_fips_values:
            raise SpatialLayerConfigurationError(
                "source_contract geography county does not match adapter coverage"
            )
    if coverage_complete and source_contract is None:
        raise SpatialLayerConfigurationError(
            "coverage_complete requires a strict manifest-bound source_contract"
        )
    if coverage_complete and source_contract is not None:
        expected_states = {source_contract.geography.state_code}
        expected_counties = {source_contract.geography.county_fips}
        if state_codes != expected_states or county_fips_values != expected_counties:
            raise SpatialLayerConfigurationError(
                "coverage_complete scope must equal the strict source contract's single "
                "state/county geography; partitioned multi-geography contracts are not supported"
            )
    geometries = tuple(raw["allowed_geometry_types"])
    supported = {"Point", "MultiPoint", "LineString", "MultiLineString", "Polygon", "MultiPolygon"}
    if (
        not geometries
        or not set(geometries) <= supported
        or len(set(geometries)) != len(geometries)
    ):
        raise SpatialLayerConfigurationError("allowed_geometry_types contains an unsupported type")
    category = raw["category"]
    is_constraint = raw["is_constraint"]
    if (category == "constraint") is not is_constraint:
        raise SpatialLayerConfigurationError(
            "category is constraint if and only if is_constraint is true"
        )
    threshold = raw.get("constraint_threshold")
    if is_constraint and not isinstance(threshold, Mapping):
        raise SpatialLayerConfigurationError(
            "constraint layers require constraint_threshold metadata"
        )
    if not is_constraint and threshold is not None:
        raise SpatialLayerConfigurationError(
            "non-constraint layers cannot define constraint_threshold"
        )
    if raw["output_crs"] != "EPSG:4326":
        raise SpatialLayerConfigurationError("output_crs must be EPSG:4326")
    if raw.get("source_crs_fallback") is not None:
        try:
            from pyproj import CRS

            CRS.from_user_input(raw["source_crs_fallback"])
        except Exception as exc:
            raise SpatialLayerConfigurationError(
                f"source_crs_fallback is not a valid CRS: {exc}"
            ) from exc
    aggregation = raw.get("aggregation", "overlap_percent")
    if not isinstance(aggregation, str):
        raise SpatialLayerConfigurationError("aggregation must be a string")
    if aggregation not in {"overlap_percent", "nearest_distance", "intersection", "value"}:
        raise SpatialLayerConfigurationError("aggregation is not supported")
    unit = raw.get("unit")
    supported_units = {
        None,
        "acres",
        "percent",
        "feet",
        "meters",
        "miles",
        "boolean",
        "count",
        "code",
    }
    if unit not in supported_units:
        raise SpatialLayerConfigurationError("unit is not supported")
    value_field = raw.get("value_field")
    if value_field is not None and value_field not in retained:
        raise SpatialLayerConfigurationError("value_field must appear in retained_fields")
    if aggregation == "value" and value_field is None:
        raise SpatialLayerConfigurationError("value aggregation requires value_field")
    if aggregation != "value" and value_field is not None:
        raise SpatialLayerConfigurationError("value_field is only valid for value aggregation")
    if is_constraint:
        if aggregation != "overlap_percent":
            raise SpatialLayerConfigurationError(
                "constraint layers require overlap_percent aggregation"
            )
        if unit != "percent":
            raise SpatialLayerConfigurationError("constraint overlap unit must be percent")
        if not set(geometries) <= {"Polygon", "MultiPolygon"}:
            raise SpatialLayerConfigurationError("constraint layers require polygon geometry")
        allowed_threshold_keys = {"operator", "reject_at_or_above_percent"}
        if (
            set(threshold).difference(allowed_threshold_keys)
            or set(threshold) != allowed_threshold_keys
        ):
            raise SpatialLayerConfigurationError(
                "constraint_threshold requires only operator and reject_at_or_above_percent"
            )
        cutoff = threshold["reject_at_or_above_percent"]
        if threshold["operator"] != "intersects":
            raise SpatialLayerConfigurationError("constraint_threshold operator must be intersects")
        if (
            isinstance(cutoff, bool)
            or not isinstance(cutoff, (int, float))
            or not 0 <= float(cutoff) <= 100
        ):
            raise SpatialLayerConfigurationError(
                "constraint reject_at_or_above_percent must be between 0 and 100"
            )
    if aggregation == "nearest_distance" and unit not in {"feet", "meters", "miles"}:
        raise SpatialLayerConfigurationError("nearest_distance requires a distance unit")
    if aggregation == "overlap_percent" and unit != "percent":
        raise SpatialLayerConfigurationError("overlap_percent requires percent unit")
    if category == "road":
        if aggregation != "nearest_distance" or not set(geometries) <= {
            "Point",
            "MultiPoint",
            "LineString",
            "MultiLineString",
        }:
            raise SpatialLayerConfigurationError(
                "road layers require nearest_distance and point or line geometry"
            )
    if source_contract is not None:
        family_by_geometry = {
            "Point": "point",
            "MultiPoint": "multipoint",
            "LineString": "polyline",
            "MultiLineString": "polyline",
            "Polygon": "polygon",
            "MultiPolygon": "polygon",
        }
        configured_families = {family_by_geometry[value] for value in geometries}
        if configured_families != set(source_contract.expected_geometry_types):
            raise SpatialLayerConfigurationError(
                "source_contract expected geometry must match allowed_geometry_types"
            )
        if not (set(source_keys) | set(retained)) <= set(source_contract.required_fields):
            raise SpatialLayerConfigurationError(
                "source_contract required_fields must include source keys and retained fields"
            )
        normalized_contract_urls = set(source_contract.to_dict()["source_urls"])
        if raw["source_url"].rstrip("/") not in normalized_contract_urls:
            raise SpatialLayerConfigurationError(
                "source_contract source_urls must include adapter source_url"
            )
    return SpatialLayerAdapter(
        adapter_key=str(raw["adapter_key"]),
        adapter_version=str(raw["adapter_version"]),
        dataset_key=str(raw["dataset_key"]),
        dataset_name=str(raw["dataset_name"]),
        publisher=str(raw["publisher"]),
        source_url=str(raw["source_url"]),
        license=None if raw.get("license") is None else str(raw["license"]),
        coverage=dict(coverage),
        coverage_complete=coverage_complete,
        update_cadence=None if raw.get("update_cadence") is None else str(raw["update_cadence"]),
        limitations=tuple(str(value) for value in raw["limitations"]),
        layer_key=str(raw["layer_key"]),
        layer_name=str(raw["layer_name"]),
        category=str(raw["category"]),
        metric_key=str(raw["metric_key"]),
        evidence_domain=str(raw["evidence_domain"]),
        evidence_class=str(raw["evidence_class"]),
        is_constraint=is_constraint,
        expected_for_residential=raw["expected_for_residential"],
        freshness_days=freshness,
        constraint_threshold=dict(threshold) if isinstance(threshold, Mapping) else None,
        unit=unit,
        value_field=value_field,
        aggregation=aggregation,
        source_key_fields=source_keys,
        retained_fields=retained,
        source_crs_fallback=(
            None if raw.get("source_crs_fallback") is None else str(raw["source_crs_fallback"])
        ),
        output_crs=str(raw["output_crs"]),
        allowed_geometry_types=geometries,
        source_contract=source_contract,
    )
