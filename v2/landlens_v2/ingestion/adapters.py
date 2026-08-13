"""Configuration-backed county adapters.

County-specific knowledge belongs here rather than in the canonical parcel model.
The JSON format intentionally uses the standard library so deployment does not
depend on an additional configuration parser.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from .acquisition import _validate_public_https_url, is_prohibited_ownership_field
from .source_contracts import SourceContract, load_source_contract


class AdapterConfigurationError(ValueError):
    """Raised when a county adapter is incomplete or internally inconsistent."""


@dataclass(frozen=True, slots=True)
class DatasetDefinition:
    key: str
    title: str
    publisher: str
    source_url: str
    license: str | None
    coverage_description: str
    update_cadence: str
    limitations: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CountyAdapter:
    adapter_key: str
    adapter_version: str
    county_name: str
    state_code: str
    county_fips: str
    dataset: DatasetDefinition
    identifier_namespace: str
    identifier_fields: tuple[str, ...]
    attribute_join_fields: tuple[str, ...]
    field_aliases: Mapping[str, tuple[str, ...]]
    source_crs_fallback: str | None
    area_crs: str
    output_crs: str
    acre_square_units: Decimal
    minimum_geometry_area_acres: Decimal
    source_contract: SourceContract | None = None

    @property
    def canonical_identity(self) -> dict[str, Any]:
        """Immutable rules that determine canonical parcel identity and geography."""

        return {
            "identity_contract_version": "1",
            "adapter_key": self.adapter_key,
            "country_code": "US",
            "state_code": self.state_code,
            "county_fips": self.county_fips,
            "identifier_namespace": self.identifier_namespace,
            "identifier_fields": list(self.identifier_fields),
            "attribute_join_fields": list(self.attribute_join_fields),
            "identifier_normalization": "strip-separators-uppercase-v1",
        }

    @property
    def canonical_identity_fingerprint(self) -> str:
        return hashlib.sha256(
            json.dumps(
                self.canonical_identity,
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()

    @property
    def interpretation_fingerprint(self) -> str:
        """Bind immutable source records to every rule that affects facts/geometry."""

        payload = {
            "interpretation_contract_version": "1",
            "adapter_key": self.adapter_key,
            "adapter_version": self.adapter_version,
            "field_aliases": {
                key: list(value) for key, value in sorted(self.field_aliases.items())
            },
            "source_crs_fallback": self.source_crs_fallback,
            "area_crs": self.area_crs,
            "output_crs": self.output_crs,
            "acre_square_units": str(self.acre_square_units),
            "minimum_geometry_area_acres": str(self.minimum_geometry_area_acres),
            "source_contract_fingerprint": (
                self.source_contract.fingerprint if self.source_contract else None
            ),
        }
        return hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()

    def source_identifier(self, properties: Mapping[str, Any]) -> tuple[str, str]:
        """Return the normalized and verbatim source identifiers.

        The normalized identifier exists only inside the publisher namespace. It
        is never used as a LandLens canonical parcel UUID.
        """

        raw = self._consistent_identifier_value(properties, self.identifier_fields)
        if raw is None:
            raise ValueError("no configured source identifier field has a value")
        verbatim = str(raw).strip()
        normalized = normalize_source_identifier(verbatim)
        if not normalized:
            raise ValueError("source identifier is empty after normalization")
        return normalized, verbatim

    def attribute_join_identifier(self, properties: Mapping[str, Any]) -> str | None:
        raw = self._consistent_identifier_value(properties, self.attribute_join_fields)
        if raw is None:
            return None
        normalized = normalize_source_identifier(str(raw))
        return normalized or None

    @staticmethod
    def _consistent_identifier_value(
        properties: Mapping[str, Any], fields: Sequence[str]
    ) -> Any | None:
        present = [
            (field, value)
            for field in fields
            if (value := properties.get(field)) is not None and str(value).strip() != ""
        ]
        normalized = {normalize_source_identifier(str(value)) for _field, value in present}
        normalized.discard("")
        if len(normalized) > 1:
            names = ", ".join(field for field, _value in present)
            raise ValueError(f"configured source identifier aliases disagree: {names}")
        return present[0][1] if present else None

    def canonical_attributes(self, properties: Mapping[str, Any]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for canonical_name, aliases in self.field_aliases.items():
            numeric_fact = canonical_name in {
                "appraisal_acres",
                "market_value",
                "appraised_value",
                "assessed_value",
                "land_value",
                "improvement_value",
            }
            if not numeric_fact:
                result[canonical_name] = self.first_value(properties, aliases)
                continue
            supplied = [
                (alias, value)
                for alias in aliases
                if (value := properties.get(alias)) is not None and str(value).strip() != ""
            ]
            parsed = []
            for alias, value in supplied:
                normalized = parse_decimal(value)
                if normalized is None:
                    continue
                if normalized < 0:
                    raise ValueError(
                        f"configured alias {alias} for {canonical_name} cannot be negative"
                    )
                parsed.append((alias, normalized))
            distinct = {value for _alias, value in parsed}
            if len(distinct) > 1:
                names = ", ".join(alias for alias, _value in parsed)
                raise ValueError(f"configured aliases for {canonical_name} disagree: {names}")
            result[canonical_name] = parsed[0][1] if parsed else None

        for field in (
            "market_value",
            "appraised_value",
            "assessed_value",
            "land_value",
            "improvement_value",
        ):
            result[field] = parse_decimal(result.get(field))
        result["building_count"] = parse_integer(result.get("building_count"))
        result["agricultural_exemption"] = parse_boolean(result.get("agricultural_exemption"))
        return result

    def safe_source_attributes(self, properties: Mapping[str, Any]) -> dict[str, Any]:
        approved = set(self.identifier_fields) | set(self.attribute_join_fields)
        for aliases in self.field_aliases.values():
            approved.update(aliases)
        return {
            str(key): value
            for key, value in properties.items()
            if key in approved and not is_prohibited_ownership_field(str(key))
        }

    def contributed_attribute_fields(
        self,
        merged_properties: Mapping[str, Any],
        attribute_properties: Mapping[str, Any],
    ) -> tuple[str, ...]:
        """Return only approved source aliases that actually supplied canonical facts."""

        contributed: set[str] = set()
        canonical_values = self.canonical_attributes(merged_properties)
        for canonical_name, aliases in self.field_aliases.items():
            # Invalid or empty source text does not become a persisted fact and
            # therefore must not be claimed as contributing provenance.
            if canonical_values.get(canonical_name) is None:
                continue
            for alias in aliases:
                value = merged_properties.get(alias)
                if value is None or str(value).strip() == "":
                    continue
                if alias in attribute_properties and attribute_properties.get(alias) == value:
                    contributed.add(alias)
                # canonical_attributes uses the first non-empty alias only.
                break
        return tuple(sorted(contributed))

    @staticmethod
    def first_value(properties: Mapping[str, Any], fields: Sequence[str]) -> Any | None:
        for field in fields:
            value = properties.get(field)
            if value is not None and str(value).strip() != "":
                return value
        return None


_IDENTIFIER_SEPARATOR = re.compile(r"[\s\-]+")


def normalize_source_identifier(value: str) -> str:
    """Normalize insignificant FBCAD formatting without losing leading zeroes."""

    return _IDENTIFIER_SEPARATOR.sub("", value.strip()).upper()


def parse_decimal(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    text = str(value).strip().replace(",", "").replace("$", "")
    if not text:
        return None
    try:
        parsed = Decimal(text)
    except InvalidOperation:
        return None
    return parsed if parsed.is_finite() else None


def parse_integer(value: Any) -> int | None:
    parsed = parse_decimal(value)
    if parsed is None or parsed != parsed.to_integral_value() or parsed < 0:
        return None
    return int(parsed)


def parse_boolean(value: Any) -> bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    normalized = str(value).strip().lower()
    if normalized in {"true", "t", "yes", "y", "1"}:
        return True
    if normalized in {"false", "f", "no", "n", "0"}:
        return False
    return None


def load_county_adapter(path: str | Path) -> CountyAdapter:
    config_path = Path(path)
    try:
        raw = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise AdapterConfigurationError(f"cannot load adapter {config_path}: {exc}") from exc
    if not isinstance(raw, Mapping):
        raise AdapterConfigurationError("county adapter must be a JSON object")

    required = {
        "adapter_key",
        "adapter_version",
        "county_name",
        "state_code",
        "county_fips",
        "publisher",
        "dataset_key",
        "dataset_title",
        "source_url",
        "coverage_description",
        "update_cadence",
        "identifier_namespace",
        "identifier_fields",
        "attribute_join_fields",
        "field_aliases",
        "area_crs",
        "output_crs",
        "acre_square_units",
        "minimum_geometry_area_acres",
    }
    optional = {"license", "limitations", "source_crs_fallback", "source_contract"}
    missing = sorted(required.difference(raw))
    if missing:
        raise AdapterConfigurationError(f"adapter is missing required keys: {', '.join(missing)}")
    unknown = sorted(set(raw).difference(required | optional))
    if unknown:
        raise AdapterConfigurationError("adapter contains unsupported keys: " + ", ".join(unknown))
    for key in (
        "adapter_key",
        "adapter_version",
        "county_name",
        "state_code",
        "publisher",
        "dataset_key",
        "dataset_title",
        "source_url",
        "coverage_description",
        "update_cadence",
        "identifier_namespace",
        "area_crs",
        "output_crs",
    ):
        if not isinstance(raw[key], str) or not raw[key].strip():
            raise AdapterConfigurationError(f"{key} must be a non-empty string")
    if not re.fullmatch(r"[A-Za-z]{2}", raw["state_code"]):
        raise AdapterConfigurationError("state_code must be a two-letter code")
    try:
        _validate_public_https_url(raw["source_url"], "source_url")
    except ValueError as exc:
        raise AdapterConfigurationError(str(exc)) from exc
    if not isinstance(raw["county_fips"], str):
        raise AdapterConfigurationError("county_fips must be a five-digit string")
    county_fips = raw["county_fips"]
    if not re.fullmatch(r"\d{5}", county_fips):
        raise AdapterConfigurationError("county_fips must be a five-digit string")
    for key in ("identifier_fields", "attribute_join_fields"):
        values = raw[key]
        if (
            not isinstance(values, list)
            or not values
            or any(not isinstance(value, str) or not value.strip() for value in values)
            or len(set(values)) != len(values)
        ):
            raise AdapterConfigurationError(f"{key} must be a non-empty unique string array")
    if not isinstance(raw["field_aliases"], Mapping):
        raise AdapterConfigurationError("field_aliases must be an object")
    allowed_canonical_fields = {
        "appraisal_acres",
        "situs_address",
        "legal_description",
        "land_use_code",
        "market_value",
        "appraised_value",
        "assessed_value",
        "land_value",
        "improvement_value",
        "building_count",
        "agricultural_exemption",
    }
    unknown_aliases = sorted(set(raw["field_aliases"]).difference(allowed_canonical_fields))
    if unknown_aliases:
        raise AdapterConfigurationError(
            "field_aliases contains unsupported canonical keys: " + ", ".join(unknown_aliases)
        )
    required_aliases = {
        "appraisal_acres",
        "situs_address",
        "legal_description",
        "land_use_code",
        "market_value",
        "appraised_value",
        "assessed_value",
        "land_value",
        "improvement_value",
    }
    missing_aliases = sorted(required_aliases.difference(raw["field_aliases"]))
    if missing_aliases:
        raise AdapterConfigurationError(
            "field_aliases is missing canonical keys: " + ", ".join(missing_aliases)
        )
    for name, values in raw["field_aliases"].items():
        if (
            not isinstance(values, list)
            or any(not isinstance(value, str) or not value.strip() for value in values)
            or len(set(values)) != len(values)
        ):
            raise AdapterConfigurationError(f"field_aliases.{name} must be a unique string array")
    acre_square_units = parse_decimal(raw["acre_square_units"])
    minimum_area = parse_decimal(raw["minimum_geometry_area_acres"])
    if acre_square_units is None or acre_square_units <= 0:
        raise AdapterConfigurationError("acre_square_units must be positive")
    if minimum_area is None or minimum_area < 0:
        raise AdapterConfigurationError("minimum_geometry_area_acres must not be negative")
    limitations = raw.get("limitations", [])
    if not isinstance(limitations, list) or any(
        not isinstance(value, str) for value in limitations
    ):
        raise AdapterConfigurationError("limitations must be a string array")
    if raw.get("license") is not None and not isinstance(raw["license"], str):
        raise AdapterConfigurationError("license must be a string or null")

    try:
        from pyproj import CRS

        area_crs = CRS.from_user_input(raw["area_crs"])
        output_crs = CRS.from_user_input(raw["output_crs"])
        if not area_crs.is_projected:
            raise AdapterConfigurationError("area_crs must be a projected CRS")
        if output_crs.to_epsg() != 4326 or str(raw["output_crs"]).upper() != "EPSG:4326":
            raise AdapterConfigurationError("output_crs must be exactly EPSG:4326")
        unit_factor = area_crs.axis_info[0].unit_conversion_factor
        expected_acre_units = Decimal("4046.8564224") / Decimal(str(unit_factor)) ** 2
        relative_error = abs(acre_square_units - expected_acre_units) / expected_acre_units
        if relative_error > Decimal("0.005"):
            raise AdapterConfigurationError(
                "acre_square_units is inconsistent with the configured projected area_crs"
            )
        if raw.get("source_crs_fallback") is not None:
            if not isinstance(raw["source_crs_fallback"], str):
                raise AdapterConfigurationError("source_crs_fallback must be a string or null")
            CRS.from_user_input(raw["source_crs_fallback"])
    except AdapterConfigurationError:
        raise
    except Exception as exc:
        raise AdapterConfigurationError(f"invalid CRS configuration: {exc}") from exc

    aliases = {
        str(name): tuple(str(alias) for alias in values)
        for name, values in dict(raw["field_aliases"]).items()
    }
    configured_fields = [
        *(str(value) for value in raw["identifier_fields"]),
        *(str(value) for value in raw["attribute_join_fields"]),
        *(alias for values in aliases.values() for alias in values),
    ]
    prohibited_fields = sorted(
        {field for field in configured_fields if is_prohibited_ownership_field(field)}
    )
    if prohibited_fields:
        raise AdapterConfigurationError(
            "ownership, taxpayer, and mailing fields are outside the approved county adapter "
            "scope: " + ", ".join(prohibited_fields)
        )
    source_contract = load_source_contract(raw.get("source_contract"))
    if source_contract is not None:
        if source_contract.geography.state_code != str(raw["state_code"]).upper():
            raise AdapterConfigurationError(
                "source_contract geography state does not match the county adapter"
            )
        if source_contract.geography.county_fips != county_fips:
            raise AdapterConfigurationError(
                "source_contract geography county does not match the county adapter"
            )
        if set(source_contract.expected_geometry_types) != {"polygon"}:
            raise AdapterConfigurationError(
                "county source_contract expected_geometry_types must be polygon"
            )
        if raw["source_url"].rstrip("/") not in set(source_contract.to_dict()["source_urls"]):
            raise AdapterConfigurationError(
                "source_contract source_urls must include county source_url"
            )
    return CountyAdapter(
        adapter_key=str(raw["adapter_key"]),
        adapter_version=str(raw["adapter_version"]),
        county_name=str(raw["county_name"]),
        state_code=str(raw["state_code"]).upper(),
        county_fips=county_fips,
        dataset=DatasetDefinition(
            key=str(raw["dataset_key"]),
            title=str(raw["dataset_title"]),
            publisher=str(raw["publisher"]),
            source_url=str(raw["source_url"]),
            license=None if raw.get("license") is None else str(raw["license"]),
            coverage_description=str(raw["coverage_description"]),
            update_cadence=str(raw["update_cadence"]),
            limitations=tuple(limitations),
        ),
        identifier_namespace=str(raw["identifier_namespace"]),
        identifier_fields=tuple(str(value) for value in raw["identifier_fields"]),
        attribute_join_fields=tuple(str(value) for value in raw["attribute_join_fields"]),
        field_aliases=aliases,
        source_crs_fallback=(
            None if raw.get("source_crs_fallback") is None else str(raw["source_crs_fallback"])
        ),
        area_crs=str(raw["area_crs"]),
        output_crs=str(raw["output_crs"]),
        acre_square_units=acre_square_units,
        minimum_geometry_area_acres=minimum_area,
        source_contract=source_contract,
    )
