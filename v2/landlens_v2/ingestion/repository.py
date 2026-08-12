"""Persistence boundary and SQLAlchemy implementation for canonical parcels."""

from __future__ import annotations

import hashlib
import json
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from uuid import UUID

from .adapters import CountyAdapter
from .types import ArtifactMetadata, NormalizedParcel, PersistedParcel


@dataclass(frozen=True, slots=True)
class SnapshotInterval:
    """Minimal persisted state needed to place a snapshot in the timeline."""

    snapshot_id: UUID
    effective_date: date
    valid_to: date | None


@dataclass(frozen=True, slots=True)
class SnapshotInsertionPlan:
    """Half-open validity interval changes for a newly inserted snapshot."""

    valid_to: date | None
    close_snapshot_ids: tuple[UUID, ...]
    becomes_current: bool


def plan_snapshot_insertion(
    effective_date: date, existing: list[SnapshotInterval]
) -> SnapshotInsertionPlan:
    """Place a new snapshot into an inclusive/exclusive temporal sequence.

    ``effective_date`` is inclusive and ``valid_to`` is exclusive. Replacements
    published for the same effective date supersede the previously ingested
    evidence at that date. A late historical release is bounded by the next
    release and never becomes current.
    """

    later_dates = [item.effective_date for item in existing if item.effective_date > effective_date]
    next_date = min(later_dates) if later_dates else None
    close_ids = tuple(
        item.snapshot_id
        for item in existing
        if item.effective_date <= effective_date
        and (item.valid_to is None or item.valid_to > effective_date)
    )
    return SnapshotInsertionPlan(
        valid_to=next_date,
        close_snapshot_ids=close_ids,
        becomes_current=next_date is None,
    )


class IngestionRepository(ABC):
    """Transaction-scoped writes required by the ingestion engine."""

    @abstractmethod
    async def register_dataset(self, adapter: CountyAdapter) -> UUID: ...

    @abstractmethod
    async def register_artifact(self, dataset_id: UUID, artifact: ArtifactMetadata) -> UUID: ...

    @abstractmethod
    async def start_job(
        self,
        dataset_id: UUID,
        artifact_id: UUID,
        *,
        code_version: str,
        parameters: Mapping[str, Any],
    ) -> UUID: ...

    @abstractmethod
    async def persist_parcel(
        self,
        *,
        adapter: CountyAdapter,
        dataset_id: UUID,
        artifact_id: UUID,
        job_id: UUID,
        effective_date: Any,
        parcel: NormalizedParcel,
    ) -> PersistedParcel: ...

    @abstractmethod
    async def finish_job(
        self,
        job_id: UUID,
        *,
        status: str,
        records_seen: int,
        records_loaded: int,
        records_rejected: int,
        errors: list[Mapping[str, Any]],
    ) -> None: ...

    @abstractmethod
    async def rollback(self) -> None: ...


class SqlAlchemyIngestionRepository(IngestionRepository):
    """Canonical PostgreSQL/PostGIS implementation using an AsyncSession."""

    def __init__(self, session: Any) -> None:
        self.session = session

    async def register_dataset(self, adapter: CountyAdapter) -> UUID:
        from sqlalchemy import select

        from landlens_v2.db.models import SourceDataset

        result = await self.session.execute(
            select(SourceDataset).where(SourceDataset.key == adapter.dataset.key)
        )
        dataset = result.scalar_one_or_none()
        if dataset is None:
            dataset = SourceDataset(key=adapter.dataset.key)
            self.session.add(dataset)
        dataset.name = adapter.dataset.title
        dataset.publisher = adapter.dataset.publisher
        dataset.source_url = adapter.dataset.source_url
        dataset.license_name = adapter.dataset.license
        dataset.coverage = {
            "country": "US",
            "state": adapter.state_code,
            "county_fips": adapter.county_fips,
            "description": adapter.dataset.coverage_description,
        }
        dataset.update_cadence = adapter.dataset.update_cadence
        dataset.limitations = "\n".join(adapter.dataset.limitations)
        dataset.active = True
        await self.session.flush()
        return dataset.id

    async def register_artifact(self, dataset_id: UUID, artifact: ArtifactMetadata) -> UUID:
        from sqlalchemy import select

        from landlens_v2.db.models import SourceArtifact

        result = await self.session.execute(
            select(SourceArtifact).where(
                SourceArtifact.dataset_id == dataset_id,
                SourceArtifact.checksum_sha256 == artifact.sha256,
            )
        )
        record = result.scalar_one_or_none()
        if record is None:
            record = SourceArtifact(
                dataset_id=dataset_id,
                original_filename=artifact.original_filename,
                storage_uri=artifact.source_uri,
                downloaded_at=datetime.now().astimezone(),
                effective_date=artifact.effective_date,
                checksum_sha256=artifact.sha256,
                byte_size=artifact.byte_size,
                media_type=_media_type(artifact.path.suffix.lower()),
                metadata_json={"role": artifact.role},
            )
            self.session.add(record)
            await self.session.flush()
        return record.id

    async def start_job(
        self,
        dataset_id: UUID,
        artifact_id: UUID,
        *,
        code_version: str,
        parameters: Mapping[str, Any],
    ) -> UUID:
        from landlens_v2.db.models import IngestionJob

        job = IngestionJob(
            dataset_id=dataset_id,
            artifact_id=artifact_id,
            code_version=code_version,
            status="running",
            started_at=datetime.now().astimezone(),
            parameters=dict(parameters),
        )
        self.session.add(job)
        await self.session.flush()
        # Persist the running job before parcel writes so an unexpected rollback
        # still leaves an auditable job that can be marked failed.
        await self.session.commit()
        return job.id

    async def persist_parcel(
        self,
        *,
        adapter: CountyAdapter,
        dataset_id: UUID,
        artifact_id: UUID,
        job_id: UUID,
        effective_date: Any,
        parcel: NormalizedParcel,
    ) -> PersistedParcel:
        from geoalchemy2.elements import WKBElement
        from sqlalchemy import select

        from landlens_v2.db.models import (
            Parcel,
            ParcelIdentifier,
            ParcelSnapshot,
            SourceRecord,
        )

        source_result = await self.session.execute(
            select(SourceRecord).where(
                SourceRecord.dataset_id == dataset_id,
                SourceRecord.artifact_id == artifact_id,
                SourceRecord.source_key == parcel.source_identifier,
            )
        )
        source_record = source_result.scalar_one_or_none()
        if source_record is None:
            source_record = SourceRecord(
                dataset_id=dataset_id,
                artifact_id=artifact_id,
                ingestion_job_id=job_id,
                source_key=parcel.source_identifier,
                raw_attributes=dict(parcel.raw_attributes),
                source_geometry=WKBElement(parcel.geometry_wkb_4326, srid=4326),
            )
            self.session.add(source_record)
            await self.session.flush()
        # On an exact artifact rerun, retain the job that first materialized the
        # immutable source record. The new job still records the rerun and its
        # counts; rewriting ingestion_job_id would erase first-load provenance.

        identifier_result = await self.session.execute(
            select(ParcelIdentifier).where(
                ParcelIdentifier.namespace == adapter.identifier_namespace,
                ParcelIdentifier.identifier == parcel.source_identifier,
                ParcelIdentifier.valid_to.is_(None),
            )
        )
        identifier = identifier_result.scalar_one_or_none()
        created = identifier is None
        if identifier is None:
            canonical = Parcel(
                state_code=adapter.state_code,
                county_fips=adapter.county_fips,
                status="active",
            )
            self.session.add(canonical)
            await self.session.flush()
            identifier = ParcelIdentifier(
                parcel_id=canonical.id,
                namespace=adapter.identifier_namespace,
                identifier=parcel.source_identifier,
                valid_from=effective_date,
                source_dataset_id=dataset_id,
            )
            self.session.add(identifier)
            await self.session.flush()
        else:
            canonical_result = await self.session.execute(
                select(Parcel).where(Parcel.id == identifier.parcel_id).with_for_update()
            )
            canonical = canonical_result.scalar_one()
            if identifier.valid_from is None or effective_date < identifier.valid_from:
                identifier.valid_from = effective_date

        snapshot_result = await self.session.execute(
            select(ParcelSnapshot).where(
                ParcelSnapshot.parcel_id == canonical.id,
                ParcelSnapshot.source_record_id == source_record.id,
                ParcelSnapshot.effective_date == effective_date,
            )
        )
        snapshot = snapshot_result.scalar_one_or_none()
        snapshot_created = snapshot is None
        if snapshot is None:
            intervals_result = await self.session.execute(
                select(ParcelSnapshot).where(ParcelSnapshot.parcel_id == canonical.id)
            )
            existing_snapshots = list(intervals_result.scalars().all())
            temporal_plan = plan_snapshot_insertion(
                effective_date,
                [
                    SnapshotInterval(
                        snapshot_id=item.id,
                        effective_date=item.effective_date,
                        valid_to=item.valid_to,
                    )
                    for item in existing_snapshots
                ],
            )
            close_ids = set(temporal_plan.close_snapshot_ids)
            for existing_snapshot in existing_snapshots:
                if existing_snapshot.id in close_ids:
                    existing_snapshot.valid_to = effective_date
            snapshot = ParcelSnapshot(
                parcel_id=canonical.id,
                source_record_id=source_record.id,
                effective_date=effective_date,
                valid_to=temporal_plan.valid_to,
                geometry=WKBElement(parcel.geometry_wkb_4326, srid=4326),
                gis_acres=parcel.gis_acres,
                appraisal_acres=parcel.appraisal_acres,
                situs_address=parcel.situs_address,
                legal_description=parcel.legal_description,
                land_use_code=parcel.land_use_code,
                assessed_value=parcel.assessed_value,
                market_value=parcel.market_value,
                attributes={
                    "source_identifier_verbatim": parcel.source_identifier_verbatim,
                    "appraised_value": str(parcel.appraised_value)
                    if parcel.appraised_value is not None
                    else None,
                    "geometry_was_repaired": parcel.geometry_was_repaired,
                    "source_crs": parcel.source_crs,
                    "content_fingerprint": _parcel_fingerprint(parcel),
                },
            )
            self.session.add(snapshot)
            await self.session.flush()
            if temporal_plan.becomes_current:
                canonical.current_snapshot_id = snapshot.id
        return PersistedParcel(
            parcel_id=canonical.id,
            snapshot_id=snapshot.id,
            source_record_id=source_record.id,
            created=created,
            snapshot_created=snapshot_created,
        )

    async def finish_job(
        self,
        job_id: UUID,
        *,
        status: str,
        records_seen: int,
        records_loaded: int,
        records_rejected: int,
        errors: list[Mapping[str, Any]],
    ) -> None:
        from sqlalchemy import select

        from landlens_v2.db.models import IngestionJob

        result = await self.session.execute(select(IngestionJob).where(IngestionJob.id == job_id))
        job = result.scalar_one()
        job.status = status
        job.finished_at = datetime.now().astimezone()
        job.records_seen = records_seen
        job.records_loaded = records_loaded
        job.records_rejected = records_rejected
        job.errors = [dict(value) for value in errors]
        await self.session.commit()

    async def rollback(self) -> None:
        await self.session.rollback()


def _parcel_fingerprint(parcel: NormalizedParcel) -> str:
    payload = {
        "identifier": parcel.source_identifier,
        "geometry": parcel.geometry_wkb_4326.hex(),
        "appraisal_acres": str(parcel.appraisal_acres),
        "situs_address": parcel.situs_address,
        "legal_description": parcel.legal_description,
        "land_use_code": parcel.land_use_code,
        "market_value": str(parcel.market_value),
        "assessed_value": str(parcel.assessed_value),
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _media_type(suffix: str) -> str:
    return {
        ".zip": "application/zip",
        ".gpkg": "application/geopackage+sqlite3",
        ".shp": "application/vnd.shp",
        ".geojson": "application/geo+json",
        ".json": "application/json",
        ".csv": "text/csv",
    }.get(suffix, "application/octet-stream")
