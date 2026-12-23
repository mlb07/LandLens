from __future__ import annotations

import pytest

from landlens_v2.db.advisory_lock import (
    PARCEL_DATASET_LOCK_PREFIX,
    PARCEL_INVENTORY_SCOPE_LOCK_PREFIX,
    acquire_parcel_ingestion_locks,
    acquire_parcel_inventory_lock,
    acquire_parcel_inventory_locks,
    advisory_lock_key,
    parcel_inventory_scope_namespace,
)


class RecordingSession:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, int]]] = []

    async def execute(self, statement, parameters):
        self.calls.append((str(statement), parameters))


@pytest.mark.asyncio
async def test_parcel_writer_takes_county_then_dataset_exclusive_locks() -> None:
    session = RecordingSession()

    await acquire_parcel_ingestion_locks(
        session,
        dataset_key="county-48157-parcels",
        state_code="tx",
        county_fips="48157",
    )

    assert [statement for statement, _ in session.calls] == [
        "SELECT pg_advisory_xact_lock(:lock_key)",
        "SELECT pg_advisory_xact_lock(:lock_key)",
    ]
    assert [parameters["lock_key"] for _, parameters in session.calls] == [
        advisory_lock_key(f"{PARCEL_INVENTORY_SCOPE_LOCK_PREFIX}TX:48157"),
        advisory_lock_key(f"{PARCEL_DATASET_LOCK_PREFIX}county-48157-parcels"),
    ]


@pytest.mark.asyncio
async def test_parcel_inventory_reader_shares_the_writer_barrier_key() -> None:
    session = RecordingSession()

    await acquire_parcel_inventory_lock(session, state_code="tx", county_fips="48157", shared=True)

    assert session.calls == [
        (
            "SELECT pg_advisory_xact_lock_shared(:lock_key)",
            {"lock_key": advisory_lock_key(parcel_inventory_scope_namespace("TX", "48157"))},
        )
    ]


@pytest.mark.asyncio
async def test_multi_county_reader_deduplicates_and_locks_in_scope_order() -> None:
    session = RecordingSession()

    normalized = await acquire_parcel_inventory_locks(
        session,
        scopes=[("tx", "48201"), ("TX", "48157"), ("TX", "48201")],
        shared=True,
    )

    assert normalized == (("TX", "48157"), ("TX", "48201"))
    assert [parameters["lock_key"] for _, parameters in session.calls] == [
        advisory_lock_key(parcel_inventory_scope_namespace("TX", "48157")),
        advisory_lock_key(parcel_inventory_scope_namespace("TX", "48201")),
    ]


@pytest.mark.asyncio
async def test_parcel_dataset_lock_rejects_empty_key() -> None:
    with pytest.raises(ValueError, match="dataset_key"):
        await acquire_parcel_ingestion_locks(
            RecordingSession(),
            dataset_key="  ",
            state_code="TX",
            county_fips="48157",
        )


@pytest.mark.parametrize(
    ("state_code", "county_fips"),
    [("T", "48157"), ("T1", "48157"), ("TX", "4815"), ("TX", "48A57")],
)
def test_parcel_scope_rejects_malformed_geography(state_code: str, county_fips: str) -> None:
    with pytest.raises(ValueError):
        parcel_inventory_scope_namespace(state_code, county_fips)
