from __future__ import annotations

import pytest

from landlens_v2.db.advisory_lock import (
    PARCEL_DATASET_LOCK_PREFIX,
    PARCEL_INVENTORY_LOCK_NAMESPACE,
    acquire_parcel_ingestion_locks,
    acquire_parcel_inventory_lock,
    advisory_lock_key,
)


class RecordingSession:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, int]]] = []

    async def execute(self, statement, parameters):
        self.calls.append((str(statement), parameters))


@pytest.mark.asyncio
async def test_parcel_writer_takes_global_then_dataset_exclusive_locks() -> None:
    session = RecordingSession()

    await acquire_parcel_ingestion_locks(session, dataset_key="county-48157-parcels")

    assert [statement for statement, _ in session.calls] == [
        "SELECT pg_advisory_xact_lock(:lock_key)",
        "SELECT pg_advisory_xact_lock(:lock_key)",
    ]
    assert [parameters["lock_key"] for _, parameters in session.calls] == [
        advisory_lock_key(PARCEL_INVENTORY_LOCK_NAMESPACE),
        advisory_lock_key(f"{PARCEL_DATASET_LOCK_PREFIX}county-48157-parcels"),
    ]


@pytest.mark.asyncio
async def test_parcel_inventory_reader_shares_the_writer_barrier_key() -> None:
    session = RecordingSession()

    await acquire_parcel_inventory_lock(session, shared=True)

    assert session.calls == [
        (
            "SELECT pg_advisory_xact_lock_shared(:lock_key)",
            {"lock_key": advisory_lock_key(PARCEL_INVENTORY_LOCK_NAMESPACE)},
        )
    ]


@pytest.mark.asyncio
async def test_parcel_dataset_lock_rejects_empty_key() -> None:
    with pytest.raises(ValueError, match="dataset_key"):
        await acquire_parcel_ingestion_locks(RecordingSession(), dataset_key="  ")
