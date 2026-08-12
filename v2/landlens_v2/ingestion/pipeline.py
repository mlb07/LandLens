"""Idempotent county parcel ingestion orchestration."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

from .adapters import CountyAdapter
from .geometry import GeometryNormalizationError, normalize_geometry
from .repository import IngestionRepository
from .sources import (
    ATTRIBUTE_SUFFIXES,
    VECTOR_SUFFIXES,
    describe_artifact,
    json_safe_mapping,
    prepare_source,
    read_attribute_records,
    read_vector_features,
)
from .types import IngestionCounters, NormalizedParcel, Rejection

INGESTION_CODE_VERSION = "fort-bend-parcel-ingestion/1.0.0"


@dataclass(frozen=True, slots=True)
class IngestionRequest:
    geometry_path: Path
    effective_date: date
    geometry_source_uri: str | None = None
    attributes_path: Path | None = None
    attributes_source_uri: str | None = None
    geometry_member: str | None = None
    attributes_member: str | None = None
    geometry_layer: str | None = None
    attributes_layer: str | None = None
    maximum_rejection_rate: Decimal = Decimal("1")

    def __post_init__(self) -> None:
        if not Decimal("0") <= self.maximum_rejection_rate <= Decimal("1"):
            raise ValueError("maximum_rejection_rate must be between 0 and 1")


@dataclass(frozen=True, slots=True)
class ReconciliationReport:
    report_version: str
    adapter_key: str
    adapter_version: str
    county_fips: str
    effective_date: date
    started_at: datetime
    finished_at: datetime
    status: str
    dataset_id: UUID
    ingestion_job_id: UUID
    artifacts: tuple[Mapping[str, Any], ...]
    counts: Mapping[str, int]
    acreage: Mapping[str, str | None]
    join_failures: Mapping[str, int]
    rejections: tuple[Rejection, ...]
    limitations: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return _json_compatible(asdict(self))

    def write_json(self, path: str | Path) -> None:
        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        # Write atomically so report consumers never observe partial JSON.
        temporary = output.with_name(f".{output.name}.tmp")
        temporary.write_text(
            json.dumps(self.to_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        temporary.replace(output)


class IngestionPipeline:
    def __init__(self, adapter: CountyAdapter, repository: IngestionRepository) -> None:
        self.adapter = adapter
        self.repository = repository

    async def run(self, request: IngestionRequest) -> ReconciliationReport:
        started_at = datetime.now(UTC)
        geometry_artifact = describe_artifact(
            request.geometry_path,
            effective_date=request.effective_date,
            role="parcel_geometry",
            source_uri=request.geometry_source_uri,
        )
        attribute_artifact = (
            describe_artifact(
                request.attributes_path,
                effective_date=request.effective_date,
                role="parcel_attributes",
                source_uri=request.attributes_source_uri,
            )
            if request.attributes_path is not None
            else None
        )
        dataset_id = await self.repository.register_dataset(self.adapter)
        geometry_artifact_id = await self.repository.register_artifact(
            dataset_id, geometry_artifact
        )
        attribute_artifact_id = (
            await self.repository.register_artifact(dataset_id, attribute_artifact)
            if attribute_artifact is not None
            else None
        )
        parameters = {
            "adapter_key": self.adapter.adapter_key,
            "adapter_version": self.adapter.adapter_version,
            "effective_date": request.effective_date.isoformat(),
            "geometry_artifact_sha256": geometry_artifact.sha256,
            "attributes_artifact_sha256": attribute_artifact.sha256
            if attribute_artifact
            else None,
            "attributes_artifact_id": str(attribute_artifact_id)
            if attribute_artifact_id
            else None,
            "geometry_layer": request.geometry_layer,
            "attributes_layer": request.attributes_layer,
        }
        job_id = await self.repository.start_job(
            dataset_id,
            geometry_artifact_id,
            code_version=INGESTION_CODE_VERSION,
            parameters=parameters,
        )
        counters = IngestionCounters()
        rejections: list[Rejection] = []
        status = "failed"
        try:
            attribute_records: dict[str, Mapping[str, Any]] = {}
            if attribute_artifact is not None:
                with prepare_source(
                    attribute_artifact,
                    allowed_suffixes=ATTRIBUTE_SUFFIXES,
                    member=request.attributes_member,
                ) as prepared_attributes:
                    attribute_records = self._read_attributes(
                        prepared_attributes.data_path,
                        layer=request.attributes_layer,
                        rejections=rejections,
                    )

            seen_source_ids: set[str] = set()
            with prepare_source(
                geometry_artifact,
                allowed_suffixes=VECTOR_SUFFIXES,
                member=request.geometry_member,
            ) as prepared_geometry:
                for feature in read_vector_features(
                    prepared_geometry.data_path, layer=request.geometry_layer
                ):
                    counters.source_features += 1
                    source_identifier: str | None = None
                    try:
                        source_identifier, verbatim_identifier = self.adapter.source_identifier(
                            feature.properties
                        )
                        if source_identifier in seen_source_ids:
                            counters.duplicate_source_identifiers += 1
                            raise ParcelRejectionError(
                                "duplicate_source_identifier",
                                "source identifier occurs more than once in geometry input",
                            )
                        seen_source_ids.add(source_identifier)
                        properties = dict(feature.properties)
                        if attribute_records:
                            joined = attribute_records.pop(source_identifier, None)
                            if joined is None:
                                counters.unmatched_geometry_records += 1
                            else:
                                counters.matched_attributes += 1
                                properties.update(joined)
                        normalized = self._normalize_parcel(
                            sequence=feature.sequence,
                            source_identifier=source_identifier,
                            verbatim_identifier=verbatim_identifier,
                            properties=properties,
                            geometry=feature.geometry,
                            source_crs=feature.source_crs,
                        )
                        persisted = await self.repository.persist_parcel(
                            adapter=self.adapter,
                            dataset_id=dataset_id,
                            artifact_id=geometry_artifact_id,
                            job_id=job_id,
                            effective_date=request.effective_date,
                            parcel=normalized,
                        )
                        counters.accepted += 1
                        counters.created_parcels += int(persisted.created)
                        counters.reused_parcels += int(not persisted.created)
                        counters.created_snapshots += int(persisted.snapshot_created)
                        counters.unchanged_snapshots += int(not persisted.snapshot_created)
                        counters.repaired_geometries += int(normalized.geometry_was_repaired)
                        counters.total_gis_acres += normalized.gis_acres
                        if normalized.appraisal_acres is not None:
                            counters.total_appraisal_acres += normalized.appraisal_acres
                    except (ValueError, GeometryNormalizationError, ParcelRejectionError) as exc:
                        counters.rejected += 1
                        code = (
                            exc.code
                            if isinstance(exc, ParcelRejectionError)
                            else _error_code(exc)
                        )
                        rejections.append(
                            Rejection(
                                sequence=feature.sequence,
                                source_identifier=source_identifier,
                                reason_code=code,
                                detail=str(exc),
                            )
                        )
            counters.unmatched_attribute_records = len(attribute_records)
            rejection_rate = Decimal(counters.rejected) / Decimal(max(counters.source_features, 1))
            if rejection_rate > request.maximum_rejection_rate:
                raise RejectionThresholdExceeded(
                    f"rejection rate {rejection_rate:.4f} exceeded threshold "
                    f"{request.maximum_rejection_rate:.4f}"
                )
            status = "succeeded"
            await self.repository.finish_job(
                job_id,
                status=status,
                records_seen=counters.source_features,
                records_loaded=counters.accepted,
                records_rejected=counters.rejected,
                errors=[asdict(value) for value in rejections],
            )
        except Exception as exc:
            await self.repository.rollback()
            rejections.append(
                Rejection(
                    sequence=0,
                    source_identifier=None,
                    reason_code="job_failed",
                    detail=str(exc),
                )
            )
            await self.repository.finish_job(
                job_id,
                status="failed",
                records_seen=counters.source_features,
                records_loaded=0,
                records_rejected=counters.rejected,
                errors=[asdict(value) for value in rejections],
            )
            raise

        artifacts = [_artifact_report(geometry_artifact, geometry_artifact_id)]
        if attribute_artifact is not None and attribute_artifact_id is not None:
            artifacts.append(_artifact_report(attribute_artifact, attribute_artifact_id))
        appraisal_total = counters.total_appraisal_acres
        acreage_difference = counters.total_gis_acres - appraisal_total
        return ReconciliationReport(
            report_version="1.0",
            adapter_key=self.adapter.adapter_key,
            adapter_version=self.adapter.adapter_version,
            county_fips=self.adapter.county_fips,
            effective_date=request.effective_date,
            started_at=started_at,
            finished_at=datetime.now(UTC),
            status=status,
            dataset_id=dataset_id,
            ingestion_job_id=job_id,
            artifacts=tuple(artifacts),
            counts={
                "source_features": counters.source_features,
                "accepted": counters.accepted,
                "rejected": counters.rejected,
                "created_parcels": counters.created_parcels,
                "reused_parcels": counters.reused_parcels,
                "created_snapshots": counters.created_snapshots,
                "unchanged_snapshots": counters.unchanged_snapshots,
                "repaired_geometries": counters.repaired_geometries,
                "duplicate_source_identifiers": counters.duplicate_source_identifiers,
            },
            acreage={
                "gis_total": str(counters.total_gis_acres),
                "appraisal_total": str(appraisal_total) if appraisal_total else None,
                "gis_minus_appraisal": str(acreage_difference) if appraisal_total else None,
            },
            join_failures={
                "matched": counters.matched_attributes,
                "geometry_without_attributes": counters.unmatched_geometry_records,
                "attributes_without_geometry": counters.unmatched_attribute_records,
            },
            rejections=tuple(rejections),
            limitations=self.adapter.dataset.limitations,
        )

    def _read_attributes(
        self,
        path: Path,
        *,
        layer: str | None,
        rejections: list[Rejection],
    ) -> dict[str, Mapping[str, Any]]:
        records: dict[str, Mapping[str, Any]] = {}
        for sequence, properties in enumerate(read_attribute_records(path, layer=layer), start=1):
            source_identifier = self.adapter.attribute_join_identifier(properties)
            if source_identifier is None:
                rejections.append(
                    Rejection(
                        sequence=sequence,
                        source_identifier=None,
                        reason_code="attribute_missing_join_identifier",
                        detail="attribute record has no configured join identifier",
                    )
                )
                continue
            if source_identifier in records:
                raise ValueError(
                    f"duplicate attribute join identifier {source_identifier!r}; join is ambiguous"
                )
            records[source_identifier] = json_safe_mapping(properties)
        return records

    def _normalize_parcel(
        self,
        *,
        sequence: int,
        source_identifier: str,
        verbatim_identifier: str,
        properties: Mapping[str, Any],
        geometry: Mapping[str, Any] | None,
        source_crs: str | None,
    ) -> NormalizedParcel:
        normalized_geometry = normalize_geometry(
            geometry, source_crs=source_crs, adapter=self.adapter
        )
        attributes = self.adapter.canonical_attributes(properties)
        return NormalizedParcel(
            source_identifier=source_identifier,
            source_identifier_verbatim=verbatim_identifier,
            source_sequence=sequence,
            geometry_wkb_4326=normalized_geometry.wkb_4326,
            geometry_geojson_4326=normalized_geometry.geojson_4326,
            gis_acres=normalized_geometry.gis_acres,
            appraisal_acres=attributes["appraisal_acres"],
            situs_address=_optional_text(attributes["situs_address"]),
            legal_description=_optional_text(attributes["legal_description"]),
            land_use_code=_optional_text(attributes["land_use_code"]),
            market_value=attributes["market_value"],
            appraised_value=attributes["appraised_value"],
            assessed_value=attributes["assessed_value"],
            raw_attributes=json_safe_mapping(properties),
            geometry_was_repaired=normalized_geometry.repaired,
            source_crs=normalized_geometry.source_crs,
        )


class ParcelRejectionError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class RejectionThresholdExceeded(RuntimeError):
    pass


def _optional_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _error_code(exc: Exception) -> str:
    if isinstance(exc, GeometryNormalizationError):
        return "invalid_geometry"
    if "identifier" in str(exc).lower():
        return "missing_source_identifier"
    return "invalid_record"


def _artifact_report(artifact: Any, artifact_id: UUID) -> dict[str, Any]:
    return {
        "artifact_id": str(artifact_id),
        "role": artifact.role,
        "filename": artifact.original_filename,
        "source_uri": artifact.source_uri,
        "sha256": artifact.sha256,
        "byte_size": artifact.byte_size,
    }


def _json_compatible(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _json_compatible(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_json_compatible(item) for item in value]
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, (UUID, Decimal)):
        return str(value)
    return value
