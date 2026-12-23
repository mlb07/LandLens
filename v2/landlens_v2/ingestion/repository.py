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
from .dataset_contracts import (
    assign_source_dataset_metadata,
    validate_source_dataset_metadata,
)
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


@dataclass(frozen=True, slots=True)
class IdentifierInterval:
    """Canonical identifier ownership over a half-open temporal interval."""

    identifier_id: UUID
    parcel_id: UUID
    valid_from: date | None
    valid_to: date | None


@dataclass(frozen=True, slots=True)
class IdentifierResolutionPlan:
    """Safe canonical target for an incoming release's effective date."""

    identifier_id: UUID | None
    parcel_id: UUID | None
    extend_valid_from: bool
    terminal_valid_to: date | None


def plan_snapshot_insertion(
    effective_date: date,
    existing: list[SnapshotInterval],
    *,
    terminal_valid_to: date | None = None,
) -> SnapshotInsertionPlan:
    """Place a new snapshot into an inclusive/exclusive temporal sequence.

    ``effective_date`` is inclusive and ``valid_to`` is exclusive. Replacements
    published for the same effective date supersede the previously ingested
    evidence at that date. A late historical release is bounded by the next
    release and never becomes current.
    """

    later_dates = [item.effective_date for item in existing if item.effective_date > effective_date]
    if terminal_valid_to is not None:
        if terminal_valid_to <= effective_date:
            raise ValueError("snapshot effective date is outside the identifier validity interval")
        later_dates.append(terminal_valid_to)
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


def plan_identifier_resolution(
    effective_date: date,
    existing: list[IdentifierInterval],
) -> IdentifierResolutionPlan:
    """Resolve identifier history without silently reactivating retired land.

    Existing identifiers are selected by their half-open validity interval. An
    older backfill may extend the first known interval backwards when its
    canonical ownership is unambiguous. A release in a closed gap or on/after a
    terminal retirement boundary requires an explicit reactivation/rekey
    decision and is rejected here.
    """

    if not existing:
        return IdentifierResolutionPlan(None, None, False, None)

    matches = [
        item
        for item in existing
        if (item.valid_from is None or item.valid_from <= effective_date)
        and (item.valid_to is None or effective_date < item.valid_to)
    ]
    if len(matches) > 1:
        raise ValueError("overlapping canonical parcel identifier history is ambiguous")
    if len(matches) == 1:
        match = matches[0]
        return IdentifierResolutionPlan(
            match.identifier_id,
            match.parcel_id,
            False,
            match.valid_to,
        )

    dated_starts = [item.valid_from for item in existing if item.valid_from is not None]
    earliest_start = min(dated_starts) if dated_starts else None
    if earliest_start is not None and effective_date < earliest_start:
        earliest = [item for item in existing if item.valid_from == earliest_start]
        if len(earliest) == 1 and len({item.parcel_id for item in existing}) == 1:
            match = earliest[0]
            return IdentifierResolutionPlan(
                match.identifier_id,
                match.parcel_id,
                True,
                match.valid_to,
            )
        raise ValueError("canonical parcel identifier history before first use is ambiguous")

    raise ValueError(
        "parcel identifier is outside its recorded validity interval; explicit "
        "reactivation or rekey review is required"
    )


class IngestionRepository(ABC):
    """Transaction-scoped writes required by the ingestion engine."""

    async def acquire_write_lock(self, adapter: CountyAdapter) -> None:
        """Serialize a county release; in-memory repositories may remain no-ops."""

        return None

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
        attribute_artifact_id: UUID | None,
        source_bundle_fingerprint: str,
        job_id: UUID,
        effective_date: Any,
        parcel: NormalizedParcel,
    ) -> PersistedParcel: ...

    @abstractmethod
    async def retire_missing_parcels(
        self,
        *,
        adapter: CountyAdapter,
        dataset_id: UUID,
        effective_date: date,
        retained_source_identifiers: set[str],
    ) -> int: ...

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

    async def record_failed_job(
        self,
        *,
        adapter: CountyAdapter,
        artifact: ArtifactMetadata,
        code_version: str,
        parameters: Mapping[str, Any],
        seen: int,
        rejected: int,
        errors: list[Mapping[str, Any]],
    ) -> None:
        """Persist failure audit independently; in-memory repositories may no-op."""

        return None


class SqlAlchemyIngestionRepository(IngestionRepository):
    """Canonical PostgreSQL/PostGIS implementation using an AsyncSession."""

    def __init__(self, session: Any) -> None:
        self.session = session

    async def acquire_write_lock(self, adapter: CountyAdapter) -> None:
        from landlens_v2.db.advisory_lock import acquire_parcel_ingestion_locks

        await acquire_parcel_ingestion_locks(
            self.session,
            dataset_key=adapter.dataset.key,
            state_code=adapter.state_code,
            county_fips=adapter.county_fips,
        )

    async def register_dataset(self, adapter: CountyAdapter) -> UUID:
        from sqlalchemy import select

        from landlens_v2.db.models import Parcel, ParcelIdentifier, SourceDataset

        result = await self.session.execute(
            select(SourceDataset).where(SourceDataset.key == adapter.dataset.key).with_for_update()
        )
        dataset = result.scalar_one_or_none()
        expected_metadata = {
            "name": adapter.dataset.title,
            "publisher": adapter.dataset.publisher,
            "source_url": adapter.dataset.source_url,
            "license_name": adapter.dataset.license,
            "coverage": {
                "country": "US",
                "state": adapter.state_code,
                "county_fips": adapter.county_fips,
                "description": adapter.dataset.coverage_description,
            },
            "update_cadence": adapter.dataset.update_cadence,
            "limitations": "\n".join(adapter.dataset.limitations),
        }
        if dataset is None:
            dataset = SourceDataset(
                key=adapter.dataset.key,
                adapter_identity=adapter.canonical_identity,
                adapter_identity_fingerprint=adapter.canonical_identity_fingerprint,
            )
            self.session.add(dataset)
            assign_source_dataset_metadata(dataset, expected_metadata)
        elif dataset.adapter_identity_fingerprint is None:
            # Migration 007 intentionally leaves existing datasets NULL. Bind
            # them on the first serialized post-migration county publication,
            # after proving the proposed namespace/geography agrees with any
            # canonical identifiers already attributed to this dataset.
            legacy_rows = (
                await self.session.execute(
                    select(
                        ParcelIdentifier.namespace,
                        Parcel.state_code,
                        Parcel.county_fips,
                    )
                    .join(Parcel, ParcelIdentifier.parcel_id == Parcel.id)
                    .where(ParcelIdentifier.source_dataset_id == dataset.id)
                    .distinct()
                )
            ).all()
            if legacy_rows:
                raise ValueError(
                    f"source dataset {adapter.dataset.key!r} has canonical parcel history but "
                    "no persisted full adapter identity; apply an explicit reviewed identity "
                    "migration before further ingestion"
                )
            validate_source_dataset_metadata(
                dataset,
                expected_metadata,
                dataset_key=adapter.dataset.key,
            )
            dataset.adapter_identity = adapter.canonical_identity
            dataset.adapter_identity_fingerprint = adapter.canonical_identity_fingerprint
        elif (
            dataset.adapter_identity_fingerprint != adapter.canonical_identity_fingerprint
            or dataset.adapter_identity != adapter.canonical_identity
        ):
            raise ValueError(
                f"source dataset {adapter.dataset.key!r} has a conflicting immutable county "
                "adapter identity; use a new dataset key or an explicit migration"
            )
        else:
            validate_source_dataset_metadata(
                dataset,
                expected_metadata,
                dataset_key=adapter.dataset.key,
            )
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
                    "existing checksum-bound source artifact has conflicting immutable metadata: "
                    + ", ".join(mismatches)
                )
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
        return job.id

    async def persist_parcel(
        self,
        *,
        adapter: CountyAdapter,
        dataset_id: UUID,
        artifact_id: UUID,
        attribute_artifact_id: UUID | None,
        source_bundle_fingerprint: str,
        job_id: UUID,
        effective_date: Any,
        parcel: NormalizedParcel,
    ) -> PersistedParcel:
        from geoalchemy2.elements import WKBElement
        from sqlalchemy import func, select

        from landlens_v2.db.models import (
            Parcel,
            ParcelIdentifier,
            ParcelSnapshot,
            SourceRecord,
            SourceRecordArtifact,
        )

        source_result = await self.session.execute(
            select(SourceRecord).where(
                SourceRecord.dataset_id == dataset_id,
                SourceRecord.artifact_id == artifact_id,
                SourceRecord.source_key == parcel.source_identifier,
                SourceRecord.bundle_fingerprint == source_bundle_fingerprint,
            )
        )
        source_record = source_result.scalar_one_or_none()
        if source_record is None:
            source_record = SourceRecord(
                dataset_id=dataset_id,
                artifact_id=artifact_id,
                ingestion_job_id=job_id,
                source_key=parcel.source_identifier,
                bundle_fingerprint=source_bundle_fingerprint,
                raw_attributes=dict(parcel.raw_attributes),
                source_geometry=WKBElement(parcel.geometry_wkb_4326, srid=4326),
            )
            self.session.add(source_record)
            await self.session.flush()
        # On an exact artifact rerun, retain the job that first materialized the
        # immutable source record. The new job still records the rerun and its
        # counts; rewriting ingestion_job_id would erase first-load provenance.
        expected_lineage = {
            ("geometry", artifact_id): ["geometry", "gis_acres"],
        }
        if attribute_artifact_id is not None and parcel.attribute_contributed_fields:
            expected_lineage[("attributes", attribute_artifact_id)] = list(
                parcel.attribute_contributed_fields
            )
        existing_lineage = list(
            await self.session.scalars(
                select(SourceRecordArtifact).where(
                    SourceRecordArtifact.source_record_id == source_record.id
                )
            )
        )
        if not existing_lineage:
            self.session.add_all(
                [
                    SourceRecordArtifact(
                        source_record_id=source_record.id,
                        artifact_id=lineage_artifact_id,
                        role=role,
                        contributed_fields=fields,
                    )
                    for (role, lineage_artifact_id), fields in expected_lineage.items()
                ]
            )
        else:
            actual_lineage = {
                (link.role, link.artifact_id): list(link.contributed_fields)
                for link in existing_lineage
            }
            if actual_lineage != expected_lineage:
                raise ValueError("immutable source record has conflicting artifact-bundle lineage")
        await self.session.flush()

        identifier_result = await self.session.execute(
            select(ParcelIdentifier)
            .where(
                ParcelIdentifier.namespace == adapter.identifier_namespace,
                ParcelIdentifier.identifier == parcel.source_identifier,
            )
            .with_for_update()
        )
        identifiers = list(identifier_result.scalars().all())
        identifier_plan = plan_identifier_resolution(
            effective_date,
            [
                IdentifierInterval(
                    identifier_id=item.id,
                    parcel_id=item.parcel_id,
                    valid_from=item.valid_from,
                    valid_to=item.valid_to,
                )
                for item in identifiers
            ],
        )
        identifier = next(
            (item for item in identifiers if item.id == identifier_plan.identifier_id),
            None,
        )
        created = identifier_plan.identifier_id is None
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
            if identifier_plan.extend_valid_from:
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
                terminal_valid_to=identifier.valid_to,
            )
            close_ids = set(temporal_plan.close_snapshot_ids)
            for existing_snapshot in existing_snapshots:
                if existing_snapshot.id in close_ids:
                    existing_snapshot.valid_to = effective_date
            geometry_value = WKBElement(parcel.geometry_wkb_4326, srid=4326)
            snapshot = ParcelSnapshot(
                parcel_id=canonical.id,
                source_record_id=source_record.id,
                effective_date=effective_date,
                valid_to=temporal_plan.valid_to,
                geometry=geometry_value,
                # Point-on-surface is deterministic and always remains inside a
                # valid parcel polygon, unlike a geometric centroid for some
                # concave or multipart shapes. It powers screener/map results
                # without changing the authoritative source boundary.
                centroid=func.ST_PointOnSurface(geometry_value),
                gis_acres=parcel.gis_acres,
                appraisal_acres=parcel.appraisal_acres,
                situs_address=parcel.situs_address,
                legal_description=parcel.legal_description,
                land_use_code=parcel.land_use_code,
                assessed_value=parcel.assessed_value,
                market_value=parcel.market_value,
                land_value=parcel.land_value,
                improvement_value=parcel.improvement_value,
                appraised_value=parcel.appraised_value,
                building_count=parcel.building_count,
                agricultural_exemption=parcel.agricultural_exemption,
                attributes={
                    "source_identifier_verbatim": parcel.source_identifier_verbatim,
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

    async def retire_missing_parcels(
        self,
        *,
        adapter: CountyAdapter,
        dataset_id: UUID,
        effective_date: date,
        retained_source_identifiers: set[str],
    ) -> int:
        """Soft-retire parcels omitted from an explicitly complete source snapshot.

        Identifier and snapshot intervals are half-open. Historical backfills do
        not retire a parcel whose current snapshot is newer than the backfill.
        Split/merge semantics remain a separate reviewed relationship workflow.
        """
        from sqlalchemy import select

        from landlens_v2.db.models import Parcel, ParcelIdentifier, ParcelSnapshot

        statement = (
            select(ParcelIdentifier, Parcel, ParcelSnapshot)
            .join(Parcel, ParcelIdentifier.parcel_id == Parcel.id)
            .join(ParcelSnapshot, Parcel.current_snapshot_id == ParcelSnapshot.id)
            .where(
                ParcelIdentifier.namespace == adapter.identifier_namespace,
                ParcelIdentifier.source_dataset_id == dataset_id,
                ParcelIdentifier.valid_to.is_(None),
                Parcel.status == "active",
                ParcelSnapshot.effective_date <= effective_date,
            )
            .with_for_update()
        )
        statement = _exclude_retained_identifiers(statement, retained_source_identifiers)
        rows = (await self.session.execute(statement)).all()
        retired_at = datetime.combine(effective_date, datetime.min.time()).astimezone()
        for identifier, parcel, snapshot in rows:
            identifier.valid_to = effective_date
            if snapshot.valid_to is None or snapshot.valid_to > effective_date:
                snapshot.valid_to = effective_date
            parcel.status = "retired"
            parcel.retired_at = retired_at
            parcel.current_snapshot_id = None
        await self.session.flush()
        return len(rows)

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

    async def record_failed_job(
        self,
        *,
        adapter: CountyAdapter,
        artifact: ArtifactMetadata,
        code_version: str,
        parameters: Mapping[str, Any],
        seen: int,
        rejected: int,
        errors: list[Mapping[str, Any]],
    ) -> None:
        """Write a failed-job audit without republishing candidate dataset metadata."""

        from sqlalchemy import select

        from landlens_v2.db.models import IngestionJob, SourceArtifact, SourceDataset

        dataset = await self.session.scalar(
            select(SourceDataset).where(SourceDataset.key == adapter.dataset.key)
        )
        if dataset is None:
            # A failure before this dataset ever published has no safe FK target;
            # application logs and the reconciliation report retain its audit.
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
            code_version=code_version,
            status="failed",
            started_at=datetime.now().astimezone(),
            finished_at=datetime.now().astimezone(),
            parameters=dict(parameters),
            records_seen=seen,
            records_loaded=0,
            records_rejected=rejected,
            errors=[dict(value) for value in errors],
        )
        self.session.add(job)
        await self.session.commit()


def _exclude_retained_identifiers(statement: Any, retained: set[str]):
    if not retained:
        return statement
    from sqlalchemy import String, bindparam, func
    from sqlalchemy.dialects.postgresql import ARRAY

    from landlens_v2.db.models import ParcelIdentifier

    retained_parameter = bindparam(
        "retained_source_identifiers",
        value=sorted(retained),
        type_=ARRAY(String()),
    )
    return statement.where(ParcelIdentifier.identifier != func.all_(retained_parameter))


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
        "land_value": str(parcel.land_value),
        "improvement_value": str(parcel.improvement_value),
        "appraised_value": str(parcel.appraised_value),
        "building_count": parcel.building_count,
        "agricultural_exemption": parcel.agricultural_exemption,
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
