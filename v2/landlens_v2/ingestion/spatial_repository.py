"""Persistence boundary for canonical spatial evidence layers."""

from __future__ import annotations

import hashlib
import json
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from uuid import UUID

from .dataset_contracts import (
    assign_source_dataset_metadata,
    validate_source_dataset_metadata,
)
from .spatial_config import SpatialLayerAdapter
from .types import ArtifactMetadata


@dataclass(frozen=True, slots=True)
class SpatialFeatureWrite:
    source_key: str
    geometry_wkb_4326: bytes
    attributes: Mapping[str, Any]
    source_crs: str
    geometry_type: str
    repaired: bool


@dataclass(frozen=True, slots=True)
class SpatialFeatureWriteResult:
    created: bool
    updated: bool


class SpatialLayerRepository(ABC):
    async def acquire_write_lock(self) -> None:
        """Acquire the analysis-layer writer lock; memory repositories are no-ops."""

        return None

    @abstractmethod
    async def register_dataset(self, adapter: SpatialLayerAdapter) -> UUID: ...
    @abstractmethod
    async def register_artifact(self, dataset_id: UUID, artifact: ArtifactMetadata) -> UUID: ...
    @abstractmethod
    async def start_job(
        self, dataset_id: UUID, artifact_id: UUID, parameters: Mapping[str, Any]
    ) -> UUID: ...
    @abstractmethod
    async def upsert_layer(
        self,
        dataset_id: UUID,
        adapter: SpatialLayerAdapter,
        effective_date: date,
        *,
        complete_snapshot: bool,
    ) -> UUID: ...
    @abstractmethod
    async def upsert_feature(
        self,
        *,
        dataset_id: UUID,
        artifact_id: UUID,
        artifact_bundle_fingerprint: str,
        job_id: UUID,
        layer_id: UUID,
        feature: SpatialFeatureWrite,
    ) -> SpatialFeatureWriteResult: ...
    @abstractmethod
    async def remove_missing_features(
        self, *, layer_id: UUID, retained_source_keys: set[str]
    ) -> int: ...
    @abstractmethod
    async def finish_job(
        self,
        job_id: UUID,
        *,
        status: str,
        seen: int,
        loaded: int,
        rejected: int,
        errors: list[Mapping[str, Any]],
    ) -> None: ...
    @abstractmethod
    async def rollback(self) -> None: ...

    async def record_failed_job(
        self,
        *,
        adapter: SpatialLayerAdapter,
        artifact: ArtifactMetadata,
        parameters: Mapping[str, Any],
        seen: int,
        rejected: int,
        errors: list[Mapping[str, Any]],
    ) -> None:
        return None


class SqlAlchemySpatialLayerRepository(SpatialLayerRepository):
    def __init__(self, session: Any) -> None:
        self.session = session

    async def acquire_write_lock(self) -> None:
        from landlens_v2.db.advisory_lock import acquire_analysis_layer_lock

        await acquire_analysis_layer_lock(self.session, shared=False)

    async def register_dataset(self, adapter: SpatialLayerAdapter) -> UUID:
        from sqlalchemy import select

        from landlens_v2.db.models import SourceDataset

        dataset = await self.session.scalar(
            select(SourceDataset).where(SourceDataset.key == adapter.dataset_key).with_for_update()
        )
        expected_metadata = {
            "name": adapter.dataset_name,
            "publisher": adapter.publisher,
            "source_url": adapter.source_url,
            "license_name": adapter.license,
            "coverage": dict(adapter.coverage),
            "update_cadence": adapter.update_cadence,
            "limitations": "\n".join(adapter.limitations),
        }
        if dataset is None:
            dataset = SourceDataset(
                key=adapter.dataset_key,
                adapter_identity=adapter.dataset_identity,
                adapter_identity_fingerprint=adapter.dataset_identity_fingerprint,
            )
            self.session.add(dataset)
            assign_source_dataset_metadata(dataset, expected_metadata)
        elif dataset.adapter_identity_fingerprint is None:
            raise ValueError(
                f"source dataset {adapter.dataset_key!r} has no persisted immutable adapter "
                "identity; apply an explicit reviewed identity migration before spatial ingestion"
            )
        elif (
            dataset.adapter_identity_fingerprint != adapter.dataset_identity_fingerprint
            or dataset.adapter_identity != adapter.dataset_identity
        ):
            raise ValueError(
                f"source dataset {adapter.dataset_key!r} has a conflicting immutable spatial "
                "dataset identity; use a new dataset key or an explicit reviewed migration"
            )
        else:
            validate_source_dataset_metadata(
                dataset,
                expected_metadata,
                dataset_key=adapter.dataset_key,
            )
        dataset.active = True
        await self.session.flush()
        return dataset.id

    async def register_artifact(self, dataset_id: UUID, artifact: ArtifactMetadata) -> UUID:
        from sqlalchemy import select

        from landlens_v2.db.models import SourceArtifact

        record = await self.session.scalar(
            select(SourceArtifact).where(
                SourceArtifact.dataset_id == dataset_id,
                SourceArtifact.checksum_sha256 == artifact.sha256,
            )
        )
        if record is None:
            record = SourceArtifact(
                dataset_id=dataset_id,
                original_filename=artifact.original_filename,
                storage_uri=artifact.source_uri,
                downloaded_at=datetime.now(UTC),
                effective_date=artifact.effective_date,
                checksum_sha256=artifact.sha256,
                byte_size=artifact.byte_size,
                media_type=_media_type(artifact.path.suffix.lower()),
                metadata_json={"role": artifact.role},
            )
            self.session.add(record)
            await self.session.flush()
        else:
            expected = {
                "effective_date": artifact.effective_date,
                "storage_uri": artifact.source_uri,
                "original_filename": artifact.original_filename,
                "byte_size": artifact.byte_size,
                "media_type": _media_type(artifact.path.suffix.lower()),
            }
            mismatches = [
                name for name, value in expected.items() if getattr(record, name) != value
            ]
            if mismatches:
                raise ValueError(
                    "existing checksum-bound spatial artifact has conflicting immutable metadata: "
                    + ", ".join(mismatches)
                )
        return record.id

    async def start_job(
        self, dataset_id: UUID, artifact_id: UUID, parameters: Mapping[str, Any]
    ) -> UUID:
        from landlens_v2.db.models import IngestionJob

        job = IngestionJob(
            dataset_id=dataset_id,
            artifact_id=artifact_id,
            code_version="spatial-layer-ingestion/1.0.0",
            status="running",
            started_at=datetime.now(UTC),
            parameters=dict(parameters),
        )
        self.session.add(job)
        await self.session.flush()
        return job.id

    async def upsert_layer(
        self,
        dataset_id: UUID,
        adapter: SpatialLayerAdapter,
        effective_date: date,
        *,
        complete_snapshot: bool,
    ) -> UUID:
        from sqlalchemy import select

        from landlens_v2.db.models import SpatialLayer

        layer = await self.session.scalar(
            select(SpatialLayer).where(SpatialLayer.key == adapter.layer_key).with_for_update()
        )
        if layer is not None:
            validate_spatial_layer_identity(
                layer,
                dataset_id=dataset_id,
                adapter=adapter,
            )
        validate_spatial_layer_publication(
            layer_exists=layer is not None,
            current_effective_date=layer.effective_date if layer is not None else None,
            incoming_effective_date=effective_date,
            complete_snapshot=complete_snapshot,
        )
        if layer is None:
            layer = SpatialLayer(key=adapter.layer_key)
            self.session.add(layer)
        layer.dataset_id = dataset_id
        layer.name = adapter.layer_name
        layer.category = adapter.category
        layer.metric_key = adapter.metric_key
        layer.is_constraint = adapter.is_constraint
        layer.expected_for_residential = adapter.expected_for_residential
        layer.evidence_class = adapter.evidence_class
        layer.effective_date = effective_date
        layer.expires_at = (
            datetime.combine(effective_date, time.min, tzinfo=UTC)
            + timedelta(days=adapter.freshness_days)
            if adapter.freshness_days is not None
            else None
        )
        layer.configuration = adapter.layer_configuration()
        layer.active = True
        # This is the transactionally published content revision used by
        # request-time screener freshness checks. Force it to advance even for
        # same-date corrections whose other layer metadata is unchanged. A
        # failed ingestion rolls the revision back with the feature writes.
        layer.updated_at = datetime.now(UTC)
        await self.session.flush()
        return layer.id

    async def upsert_feature(
        self,
        *,
        dataset_id: UUID,
        artifact_id: UUID,
        artifact_bundle_fingerprint: str,
        job_id: UUID,
        layer_id: UUID,
        feature: SpatialFeatureWrite,
    ) -> SpatialFeatureWriteResult:
        from geoalchemy2.elements import WKBElement
        from sqlalchemy import select

        from landlens_v2.db.models import SourceRecord, SourceRecordArtifact, SpatialFeature

        source_record = await self.session.scalar(
            select(SourceRecord).where(
                SourceRecord.dataset_id == dataset_id,
                SourceRecord.artifact_id == artifact_id,
                SourceRecord.source_key == feature.source_key,
                SourceRecord.bundle_fingerprint == artifact_bundle_fingerprint,
            )
        )
        fingerprint = _feature_fingerprint(feature)
        source_attributes = {
            **dict(feature.attributes),
            "_landlens": {
                "source_crs": feature.source_crs,
                "geometry_type": feature.geometry_type,
                "geometry_repaired": feature.repaired,
                "content_fingerprint": fingerprint,
            },
        }
        if source_record is None:
            source_record = SourceRecord(
                dataset_id=dataset_id,
                artifact_id=artifact_id,
                ingestion_job_id=job_id,
                source_key=feature.source_key,
                bundle_fingerprint=artifact_bundle_fingerprint,
                raw_attributes=source_attributes,
                source_geometry=WKBElement(feature.geometry_wkb_4326, srid=4326),
            )
            self.session.add(source_record)
            await self.session.flush()
            self.session.add(
                SourceRecordArtifact(
                    source_record_id=source_record.id,
                    artifact_id=artifact_id,
                    role="geometry",
                    contributed_fields=["geometry", *sorted(feature.attributes)],
                )
            )
            await self.session.flush()
        else:
            lineage = await self.session.scalar(
                select(SourceRecordArtifact).where(
                    SourceRecordArtifact.source_record_id == source_record.id,
                    SourceRecordArtifact.role == "geometry",
                )
            )
            expected_fields = ["geometry", *sorted(feature.attributes)]
            if lineage is None:
                self.session.add(
                    SourceRecordArtifact(
                        source_record_id=source_record.id,
                        artifact_id=artifact_id,
                        role="geometry",
                        contributed_fields=expected_fields,
                    )
                )
                await self.session.flush()
            elif (
                lineage.artifact_id != artifact_id or lineage.contributed_fields != expected_fields
            ):
                raise ValueError("immutable spatial source record has conflicting artifact lineage")
        current = await self.session.scalar(
            select(SpatialFeature)
            .where(
                SpatialFeature.layer_id == layer_id,
                SpatialFeature.source_key == feature.source_key,
            )
            .with_for_update()
        )
        created = current is None
        updated = False
        if current is None:
            current = SpatialFeature(layer_id=layer_id, source_key=feature.source_key)
            self.session.add(current)
        else:
            updated = (
                current.attributes.get("_landlens_content_fingerprint") != fingerprint
                or current.source_record_id != source_record.id
            )
        if created or updated:
            current.source_record_id = source_record.id
            current.geometry = WKBElement(feature.geometry_wkb_4326, srid=4326)
            current.attributes = {
                **dict(feature.attributes),
                "_landlens_content_fingerprint": fingerprint,
            }
            await self.session.flush()
        return SpatialFeatureWriteResult(created=created, updated=updated)

    async def remove_missing_features(
        self, *, layer_id: UUID, retained_source_keys: set[str]
    ) -> int:
        from sqlalchemy import delete

        from landlens_v2.db.models import SpatialFeature

        statement = delete(SpatialFeature).where(SpatialFeature.layer_id == layer_id)
        statement = _exclude_retained_source_keys(statement, retained_source_keys)
        result = await self.session.execute(statement)
        return int(result.rowcount or 0)

    async def finish_job(
        self,
        job_id: UUID,
        *,
        status: str,
        seen: int,
        loaded: int,
        rejected: int,
        errors: list[Mapping[str, Any]],
    ) -> None:
        from sqlalchemy import delete, select
        from sqlalchemy.dialects.postgresql import insert

        from landlens_v2.db.models import (
            IngestionJob,
            SourceRecord,
            SpatialFeature,
            SpatialLayer,
            SpatialLayerArtifact,
        )

        job = await self.session.scalar(select(IngestionJob).where(IngestionJob.id == job_id))
        job.status = status
        job.finished_at = datetime.now(UTC)
        job.records_seen = seen
        job.records_loaded = loaded
        job.records_rejected = rejected
        job.errors = [dict(value) for value in errors]
        layer_key = (job.parameters or {}).get("layer_key")
        if status == "succeeded" and isinstance(layer_key, str):
            layer_id = await self.session.scalar(
                select(SpatialLayer.id).where(SpatialLayer.key == layer_key)
            )
            if layer_id is not None:
                await self.session.execute(
                    delete(SpatialLayerArtifact).where(SpatialLayerArtifact.layer_id == layer_id)
                )
                current_artifacts = (
                    select(
                        SpatialFeature.layer_id.label("layer_id"),
                        SourceRecord.artifact_id.label("artifact_id"),
                    )
                    .join(SourceRecord, SpatialFeature.source_record_id == SourceRecord.id)
                    .where(SpatialFeature.layer_id == layer_id)
                    .distinct()
                )
                await self.session.execute(
                    insert(SpatialLayerArtifact).from_select(
                        ["layer_id", "artifact_id"], current_artifacts
                    )
                )
        await self.session.commit()

    async def rollback(self) -> None:
        await self.session.rollback()

    async def record_failed_job(
        self,
        *,
        adapter: SpatialLayerAdapter,
        artifact: ArtifactMetadata,
        parameters: Mapping[str, Any],
        seen: int,
        rejected: int,
        errors: list[Mapping[str, Any]],
    ) -> None:
        from sqlalchemy import select

        from landlens_v2.db.models import IngestionJob, SourceArtifact, SourceDataset

        dataset = await self.session.scalar(
            select(SourceDataset).where(SourceDataset.key == adapter.dataset_key)
        )
        if dataset is None:
            return
        artifact_record = await self.session.scalar(
            select(SourceArtifact).where(
                SourceArtifact.dataset_id == dataset.id,
                SourceArtifact.checksum_sha256 == artifact.sha256,
            )
        )
        job = IngestionJob(
            dataset_id=dataset.id,
            artifact_id=artifact_record.id if artifact_record is not None else None,
            code_version="spatial-layer-ingestion/1.0.0",
            status="failed",
            started_at=datetime.now(UTC),
            finished_at=datetime.now(UTC),
            parameters=dict(parameters),
            records_seen=seen,
            records_loaded=0,
            records_rejected=rejected,
            errors=[dict(value) for value in errors],
        )
        self.session.add(job)
        await self.session.commit()


def _feature_fingerprint(feature: SpatialFeatureWrite) -> str:
    payload = {
        "geometry": feature.geometry_wkb_4326.hex(),
        "attributes": dict(feature.attributes),
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _exclude_retained_source_keys(statement: Any, retained: set[str]):
    if not retained:
        return statement
    from sqlalchemy import String, bindparam, func
    from sqlalchemy.dialects.postgresql import ARRAY

    from landlens_v2.db.models import SpatialFeature

    retained_parameter = bindparam(
        "retained_source_keys",
        value=sorted(retained),
        type_=ARRAY(String()),
    )
    return statement.where(SpatialFeature.source_key != func.all_(retained_parameter))


def validate_spatial_layer_publication(
    *,
    layer_exists: bool,
    current_effective_date: date | None,
    incoming_effective_date: date,
    complete_snapshot: bool,
) -> None:
    """Reject publications that would overstate a spatial layer's currency.

    A partial first load is truthful because every published feature has the
    declared date. Once a layer exists, only a verified complete snapshot may
    advance its layer-wide date: an advancing partial artifact would otherwise
    relabel retained older rows. Same-date partial corrections remain allowed,
    while older artifacts can never replace the current layer.
    """

    if not layer_exists:
        return
    if current_effective_date is None:
        if not complete_snapshot:
            raise ValueError(
                "existing spatial layer has no effective date; a verified complete snapshot "
                "is required before partial corrections"
            )
        return
    if incoming_effective_date < current_effective_date:
        raise ValueError(
            f"spatial layer effective_date {incoming_effective_date.isoformat()} predates "
            f"the current layer date {current_effective_date.isoformat()}"
        )
    if incoming_effective_date > current_effective_date and not complete_snapshot:
        raise ValueError(
            "date-advancing partial spatial publication is unsafe; retained features would "
            "be mislabeled as current, so publish a verified complete snapshot instead"
        )


def validate_spatial_layer_identity(
    layer: Any,
    *,
    dataset_id: UUID,
    adapter: SpatialLayerAdapter,
) -> None:
    """Prevent a stable layer key from changing the meaning of retained features."""

    expected_configuration = adapter.layer_configuration()
    immutable_configuration_keys = tuple(
        key for key in expected_configuration if key != "adapter_version"
    )
    mismatches = []
    for name, expected in {
        "dataset_id": dataset_id,
        "category": adapter.category,
        "metric_key": adapter.metric_key,
        "is_constraint": adapter.is_constraint,
        "expected_for_residential": adapter.expected_for_residential,
        "evidence_class": adapter.evidence_class,
    }.items():
        if getattr(layer, name) != expected:
            mismatches.append(name)
    existing_configuration = layer.configuration or {}
    for key in immutable_configuration_keys:
        if existing_configuration.get(key) != expected_configuration.get(key):
            mismatches.append(f"configuration.{key}")
    if mismatches:
        raise ValueError(
            f"spatial layer {adapter.layer_key!r} has a conflicting immutable semantic "
            f"identity ({', '.join(mismatches)}); use a new layer key or explicit migration"
        )


def _media_type(suffix: str) -> str:
    return {
        ".geojson": "application/geo+json",
        ".json": "application/json",
        ".gpkg": "application/geopackage+sqlite3",
        ".shp": "application/vnd.shp",
        ".zip": "application/zip",
    }.get(suffix, "application/octet-stream")
