"""Configuration-backed county adapters.

County-specific knowledge belongs here rather than in the canonical parcel model.
The JSON format intentionally uses the standard library so deployment does not
depend on an additional configuration parser.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any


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

    def source_identifier(self, properties: Mapping[str, Any]) -> tuple[str, str]:
        """Return the normalized and verbatim source identifiers.

        The normalized identifier exists only inside the publisher namespace. It
        is never used as a LandLens canonical parcel UUID.
        """

        raw = self.first_value(properties, self.identifier_fields)
        if raw is None:
            raise ValueError("no configured source identifier field has a value")
        verbatim = str(raw).strip()
        normalized = normalize_source_identifier(verbatim)
        if not normalized:
            raise ValueError("source identifier is empty after normalization")
        return normalized, verbatim

    def attribute_join_identifier(self, properties: Mapping[str, Any]) -> str | None:
        raw = self.first_value(properties, self.attribute_join_fields)
        if raw is None:
            return None
        normalized = normalize_source_identifier(str(raw))
        return normalized or None

    def canonical_attributes(self, properties: Mapping[str, Any]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for canonical_name, aliases in self.field_aliases.items():
            result[canonical_name] = self.first_value(properties, aliases)

        result["appraisal_acres"] = parse_decimal(result.get("appraisal_acres"))
        for field in ("market_value", "appraised_value", "assessed_value"):
            result[field] = parse_decimal(result.get(field))
        return result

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
        return value
    text = str(value).strip().replace(",", "").replace("$", "")
    if not text:
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def load_county_adapter(path: str | Path) -> CountyAdapter:
    config_path = Path(path)
    try:
        raw = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise AdapterConfigurationError(f"cannot load adapter {config_path}: {exc}") from exc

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
    missing = sorted(required.difference(raw))
    if missing:
        raise AdapterConfigurationError(f"adapter is missing required keys: {', '.join(missing)}")
    county_fips = str(raw["county_fips"])
    if not re.fullmatch(r"\d{5}", county_fips):
        raise AdapterConfigurationError("county_fips must be a five-digit string")
    if not raw["identifier_fields"]:
        raise AdapterConfigurationError("identifier_fields must not be empty")
    acre_square_units = parse_decimal(raw["acre_square_units"])
    minimum_area = parse_decimal(raw["minimum_geometry_area_acres"])
    if acre_square_units is None or acre_square_units <= 0:
        raise AdapterConfigurationError("acre_square_units must be positive")
    if minimum_area is None or minimum_area < 0:
        raise AdapterConfigurationError("minimum_geometry_area_acres must not be negative")

    aliases = {
        str(name): tuple(str(alias) for alias in values)
        for name, values in dict(raw["field_aliases"]).items()
    }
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
            limitations=tuple(str(value) for value in raw.get("limitations", ())),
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
    )
