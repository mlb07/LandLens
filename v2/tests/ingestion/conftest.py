from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest

from landlens_v2.ingestion.repository import IngestionRepository
from landlens_v2.ingestion.types import PersistedParcel

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).parent / "fixtures"
ADAPTER = ROOT / "config" / "county_adapters" / "fort_bend_tx.json"


class MemoryRepository(IngestionRepository):
    def __init__(self) -> None:
        self.dataset_id = uuid4()
        self.artifacts: dict[str, object] = {}
        self.jobs: dict[object, dict] = {}
        self.parcels: dict[str, object] = {}
        self.snapshots: dict[tuple[object, ...], object] = {}
        self.snapshot_values: dict[tuple[object, ...], dict[str, object]] = {}
        self.rollbacks = 0
        self.retired: set[str] = set()
        self.parcel_lineage: dict[str, dict[str, object]] = {}
        self.source_record_lineage: dict[str, dict[str, object]] = {}
        self.source_records: dict[tuple[object, ...], object] = {}

    async def register_dataset(self, adapter):
        self.adapter = adapter
        return self.dataset_id

    async def register_artifact(self, dataset_id, artifact):
        self.artifacts.setdefault(artifact.sha256, uuid4())
        return self.artifacts[artifact.sha256]

    async def start_job(self, dataset_id, artifact_id, *, code_version, parameters):
        job_id = uuid4()
        self.jobs[job_id] = {"status": "running", "parameters": parameters}
        return job_id

    async def persist_parcel(
        self,
        *,
        adapter,
        dataset_id,
        artifact_id,
        attribute_artifact_id,
        source_bundle_fingerprint,
        job_id,
        effective_date,
        parcel,
    ):
        created = parcel.source_identifier not in self.parcels
        self.parcels.setdefault(parcel.source_identifier, uuid4())
        record_key = (parcel.source_identifier, artifact_id, source_bundle_fingerprint)
        source_record_id = self.source_records.setdefault(record_key, uuid4())
        # Artifact checksum identity makes an exact rerun resolve the same artifact ID.
        key = (
            parcel.source_identifier,
            artifact_id,
            source_bundle_fingerprint,
            effective_date,
        )
        snapshot_created = key not in self.snapshots
        self.snapshots.setdefault(key, uuid4())
        lineage = {
            "geometry_artifact_id": artifact_id,
            "attribute_artifact_id": (
                attribute_artifact_id if parcel.attribute_contributed_fields else None
            ),
            "attribute_contributed_fields": parcel.attribute_contributed_fields,
        }
        self.parcel_lineage[parcel.source_identifier] = lineage
        self.source_record_lineage[source_bundle_fingerprint] = lineage
        self.snapshot_values[key] = {
            "market_value": parcel.market_value,
            "appraised_value": parcel.appraised_value,
            "assessed_value": parcel.assessed_value,
        }
        return PersistedParcel(
            parcel_id=self.parcels[parcel.source_identifier],
            snapshot_id=self.snapshots[key],
            source_record_id=source_record_id,
            created=created,
            snapshot_created=snapshot_created,
        )

    async def retire_missing_parcels(
        self,
        *,
        adapter,
        dataset_id,
        effective_date,
        retained_source_identifiers,
    ):
        missing = set(self.parcels).difference(retained_source_identifiers)
        self.retired.update(missing)
        return len(missing)

    async def finish_job(
        self,
        job_id,
        *,
        status,
        records_seen,
        records_loaded,
        records_rejected,
        errors,
    ):
        self.jobs[job_id].update(
            status=status,
            records_seen=records_seen,
            records_loaded=records_loaded,
            records_rejected=records_rejected,
            errors=errors,
        )

    async def rollback(self):
        self.rollbacks += 1

    async def record_failed_job(
        self,
        *,
        adapter,
        artifact,
        code_version,
        parameters,
        seen,
        rejected,
        errors,
    ):
        for job in reversed(self.jobs.values()):
            if job["status"] == "running":
                job.update(status="failed", records_seen=seen, records_loaded=0, errors=errors)
                return


@pytest.fixture
def memory_repository():
    return MemoryRepository()
