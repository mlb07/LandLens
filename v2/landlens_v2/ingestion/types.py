"""Transport-neutral records exchanged by ingestion components."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID


def utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class ArtifactMetadata:
    path: Path
    original_filename: str
    source_uri: str
    sha256: str
    byte_size: int
    effective_date: date
    role: str


@dataclass(frozen=True, slots=True)
class VectorFeature:
    sequence: int
    properties: Mapping[str, Any]
    geometry: Mapping[str, Any] | None
    source_crs: str | None
    source_layer: str | None = None


@dataclass(frozen=True, slots=True)
class NormalizedParcel:
    source_identifier: str
    source_identifier_verbatim: str
    source_sequence: int
    geometry_wkb_4326: bytes
    geometry_geojson_4326: Mapping[str, Any]
    gis_acres: Decimal
    appraisal_acres: Decimal | None
    situs_address: str | None
    legal_description: str | None
    land_use_code: str | None
    market_value: Decimal | None
    appraised_value: Decimal | None
    assessed_value: Decimal | None
    land_value: Decimal | None
    improvement_value: Decimal | None
    building_count: int | None
    agricultural_exemption: bool | None
    raw_attributes: Mapping[str, Any]
    attribute_contributed_fields: tuple[str, ...]
    geometry_was_repaired: bool
    source_crs: str


@dataclass(frozen=True, slots=True)
class PersistedParcel:
    parcel_id: UUID
    snapshot_id: UUID
    source_record_id: UUID
    created: bool
    snapshot_created: bool


@dataclass(slots=True)
class IngestionCounters:
    source_features: int = 0
    accepted: int = 0
    created_parcels: int = 0
    reused_parcels: int = 0
    created_snapshots: int = 0
    unchanged_snapshots: int = 0
    repaired_geometries: int = 0
    rejected: int = 0
    duplicate_source_identifiers: int = 0
    matched_attributes: int = 0
    unmatched_geometry_records: int = 0
    unmatched_attribute_records: int = 0
    total_gis_acres: Decimal = field(default_factory=lambda: Decimal("0"))
    total_appraisal_acres: Decimal = field(default_factory=lambda: Decimal("0"))


@dataclass(frozen=True, slots=True)
class Rejection:
    sequence: int
    source_identifier: str | None
    reason_code: str
    detail: str
