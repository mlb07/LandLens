"""Minimal real-PostGIS smoke coverage for CI.

These tests are skipped during the fast local unit suite unless
``LANDLENS_TEST_DATABASE_URL`` points at a migrated disposable database.  The
quality workflow supplies one so ORM/schema drift and core spatial semantics
are exercised by PostgreSQL rather than only by SQL compilation.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.inspection import inspect

DATABASE_URL = os.getenv("LANDLENS_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not DATABASE_URL, reason="real PostGIS test database is not configured"
)


async def _advisory_lock_counts(connection, backend_pid: int) -> tuple[int, int]:
    rows = (
        await connection.execute(
            text(
                """
                SELECT granted, count(*)
                FROM pg_locks
                WHERE pid = :backend_pid AND locktype = 'advisory'
                GROUP BY granted
                """
            ),
            {"backend_pid": backend_pid},
        )
    ).all()
    counts = {bool(granted): int(count) for granted, count in rows}
    return counts.get(True, 0), counts.get(False, 0)


async def _wait_for_advisory_wait(connection, backend_pid: int) -> tuple[int, int]:
    for _ in range(100):
        counts = await _advisory_lock_counts(connection, backend_pid)
        if counts[1]:
            return counts
        await asyncio.sleep(0.01)
    raise AssertionError("backend did not enter an advisory-lock wait")


@pytest.mark.asyncio
async def test_migrated_schema_matches_orm_and_postgis_calculates_union_area() -> None:
    assert DATABASE_URL is not None
    engine = create_async_engine(DATABASE_URL)
    try:
        async with engine.connect() as connection:
            from landlens_v2.db.models import Base

            def inspect_schema(sync_connection):
                inspector = inspect(sync_connection)
                actual_tables = set(inspector.get_table_names(schema="public"))
                assert set(Base.metadata.tables).issubset(actual_tables)
                for table in Base.metadata.sorted_tables:
                    actual_columns = {
                        column["name"]
                        for column in inspector.get_columns(table.name, schema="public")
                    }
                    assert set(table.columns.keys()).issubset(actual_columns), table.name

            await connection.run_sync(inspect_schema)

            result = (
                await connection.execute(
                    text(
                        """
                        WITH shapes AS (
                          SELECT ST_MakeEnvelope(-95.8, 29.6, -95.79, 29.61, 4326) AS geom
                          UNION ALL
                          SELECT ST_MakeEnvelope(-95.795, 29.6, -95.785, 29.61, 4326)
                        )
                        SELECT
                          ST_IsValid(ST_UnaryUnion(ST_Collect(geom))) AS valid,
                          ST_Area(ST_UnaryUnion(ST_Collect(geom))::geography) AS union_area,
                          SUM(ST_Area(geom::geography)) AS summed_area
                        FROM shapes
                        """
                    )
                )
            ).one()
            assert result.valid is True
            assert 0 < result.union_area < result.summed_area
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_county_release_token_and_spatial_layer_scope_are_database_native() -> None:
    assert DATABASE_URL is not None
    engine = create_async_engine(DATABASE_URL)
    connection = await engine.connect()
    transaction = await connection.begin()
    try:
        from landlens_v2.db.models import (
            IngestionJob,
            ParcelInventoryRevision,
            SourceDataset,
            SpatialLayer,
        )
        from landlens_v2.enrichment.parcel_refresh import active_layers_for_scope_statement

        session = AsyncSession(bind=connection, expire_on_commit=False)
        suffix = uuid.uuid4().hex
        county_dataset = SourceDataset(
            key=f"runtime-county-{suffix}",
            name="Runtime county",
            publisher="Runtime test",
            source_url="https://example.test/county",
            coverage={"state": "QZ", "county_fips": "99991"},
            adapter_identity={
                "identity_contract_version": "1",
                "state_code": "QZ",
                "county_fips": "99991",
            },
            adapter_identity_fingerprint="a" * 64,
            active=True,
        )
        session.add(county_dataset)
        await session.flush()
        job = IngestionJob(
            dataset_id=county_dataset.id,
            code_version="runtime-release-token-test",
            status="running",
            started_at=datetime.now(UTC),
        )
        session.add(job)
        await session.flush()
        job.status = "succeeded"
        job.finished_at = datetime.now(UTC)
        await session.flush()
        revision = await session.scalar(
            select(ParcelInventoryRevision).where(
                ParcelInventoryRevision.state_code == "QZ",
                ParcelInventoryRevision.county_fips == "99991",
            )
        )
        assert revision is not None
        assert revision.revision == 1
        assert revision.last_ingestion_job_id == job.id

        coverage_by_key = {
            "county": {"state_code": "qz", "county_fips": ["99991"]},
            "county-only": {"county_fips": ["99991"]},
            "global": {"country": "US"},
            "other": {"state_codes": ["QZ"], "county_fips": ["99992"]},
            "other-state": {"states": ["XY"], "county_fips": ["99991"]},
            "statewide": {"states": ["QZ"]},
        }
        for name, coverage in coverage_by_key.items():
            dataset = SourceDataset(
                key=f"runtime-spatial-{name}-{suffix}",
                name=f"Runtime spatial {name}",
                publisher="Runtime test",
                source_url=f"https://example.test/spatial/{name}",
                coverage=coverage,
                active=True,
            )
            session.add(dataset)
            await session.flush()
            session.add(
                SpatialLayer(
                    dataset_id=dataset.id,
                    key=f"runtime-layer-{name}-{suffix}",
                    name=f"Runtime layer {name}",
                    category="road",
                    metric_key=f"runtime_metric_{name}_{suffix}",
                    is_constraint=False,
                    expected_for_residential=False,
                    evidence_class="context",
                    effective_date=date.today(),
                    configuration={},
                    active=True,
                )
            )
        await session.flush()

        rows = (await session.execute(active_layers_for_scope_statement("QZ", "99991"))).all()
        selected = {layer.key for layer, _dataset in rows if suffix in layer.key}
        assert selected == {
            f"runtime-layer-county-{suffix}",
            f"runtime-layer-county-only-{suffix}",
            f"runtime-layer-global-{suffix}",
            f"runtime-layer-statewide-{suffix}",
        }
        # Make an unqualified key-index walk materially more expensive than the
        # partial active-dataset lookup so the full production query proves both
        # catalog indexes are usable by PostgreSQL's planner.
        await session.execute(
            text(
                """
                INSERT INTO spatial_layer (
                  dataset_id, key, name, category, metric_key, is_constraint,
                  expected_for_residential, evidence_class, configuration, active
                )
                SELECT
                  :dataset_id,
                  :key_prefix || value::text,
                  'Runtime inactive layer',
                  'road',
                  :metric_prefix || value::text,
                  false,
                  false,
                  'context',
                  '{}'::jsonb,
                  false
                FROM generate_series(1, 2000) AS value
                """
            ),
            {
                "dataset_id": county_dataset.id,
                "key_prefix": f"runtime-inactive-layer-{suffix}-",
                "metric_prefix": f"runtime_inactive_metric_{suffix}_",
            },
        )
        await session.execute(text("SET LOCAL enable_seqscan = off"))
        production_query = active_layers_for_scope_statement("QZ", "99991")
        production_sql = str(
            production_query.compile(
                dialect=connection.dialect,
                compile_kwargs={"literal_binds": True},
            )
        )
        plan_rows = await session.execute(text(f"EXPLAIN {production_sql}"))
        plan = "\n".join(row[0] for row in plan_rows)
        assert "ix_source_dataset_coverage_scope_lookup" in plan
        assert "ix_spatial_layer_active_dataset_expiry" in plan
        await session.close()
    finally:
        await transaction.rollback()
        await connection.close()
        await engine.dispose()


@pytest.mark.asyncio
async def test_parcel_inventory_writers_do_not_block_other_counties() -> None:
    assert DATABASE_URL is not None
    from landlens_v2.db.advisory_lock import acquire_parcel_inventory_lock

    engine = create_async_engine(DATABASE_URL)
    writer = await engine.connect()
    reader = await engine.connect()
    writer_tx = await writer.begin()
    reader_tx = await reader.begin()
    try:
        await acquire_parcel_inventory_lock(
            writer, state_code="TX", county_fips="48157", shared=False
        )
        await asyncio.wait_for(
            acquire_parcel_inventory_lock(
                reader, state_code="TX", county_fips="48201", shared=True
            ),
            timeout=1,
        )
    finally:
        await reader_tx.rollback()
        await writer_tx.rollback()
        await reader.close()
        await writer.close()
        await engine.dispose()


@pytest.mark.asyncio
async def test_parcel_inventory_reader_blocks_behind_same_county_writer() -> None:
    assert DATABASE_URL is not None
    from landlens_v2.db.advisory_lock import acquire_parcel_inventory_lock

    engine = create_async_engine(DATABASE_URL)
    writer = await engine.connect()
    reader = await engine.connect()
    observer = await engine.connect()
    writer_tx = await writer.begin()
    reader_tx = await reader.begin()
    reader_pid = int(await reader.scalar(text("SELECT pg_backend_pid()")))
    blocked = None
    try:
        await acquire_parcel_inventory_lock(
            writer, state_code="TX", county_fips="48157", shared=False
        )
        blocked = asyncio.create_task(
            acquire_parcel_inventory_lock(reader, state_code="tx", county_fips="48157", shared=True)
        )
        granted, waiting = await _wait_for_advisory_wait(observer, reader_pid)
        assert (granted, waiting) == (0, 1)
        assert not blocked.done()
        await writer_tx.rollback()
        await asyncio.wait_for(blocked, timeout=1)
        blocked = None
    finally:
        if blocked is not None and not blocked.done():
            blocked.cancel()
        if reader_tx.is_active:
            await reader_tx.rollback()
        if writer_tx.is_active:
            await writer_tx.rollback()
        await observer.close()
        await reader.close()
        await writer.close()
        await engine.dispose()


@pytest.mark.asyncio
async def test_multi_county_reader_holds_all_sorted_scope_locks_consistently() -> None:
    assert DATABASE_URL is not None
    from landlens_v2.db.advisory_lock import (
        acquire_parcel_inventory_lock,
        acquire_parcel_inventory_locks,
        advisory_lock_key,
        parcel_inventory_scope_namespace,
    )

    engine = create_async_engine(DATABASE_URL)
    writer = await engine.connect()
    reader = await engine.connect()
    observer = await engine.connect()
    challenger = await engine.connect()
    writer_tx = await writer.begin()
    reader_tx = await reader.begin()
    challenger_tx = await challenger.begin()
    reader_pid = int(await reader.scalar(text("SELECT pg_backend_pid()")))
    blocked = None
    try:
        await acquire_parcel_inventory_lock(
            writer, state_code="TX", county_fips="48201", shared=False
        )
        blocked = asyncio.create_task(
            acquire_parcel_inventory_locks(
                reader,
                scopes=[("TX", "48201"), ("tx", "48157")],
                shared=True,
            )
        )
        granted, waiting = await _wait_for_advisory_wait(observer, reader_pid)
        # Sorted acquisition takes 48157 before waiting on the writer-held 48201.
        assert (granted, waiting) == (1, 1)
        await writer_tx.rollback()
        assert await asyncio.wait_for(blocked, timeout=1) == (
            ("TX", "48157"),
            ("TX", "48201"),
        )
        blocked = None

        for county_fips in ("48157", "48201"):
            namespace = parcel_inventory_scope_namespace("TX", county_fips)
            acquired = await challenger.scalar(
                text("SELECT pg_try_advisory_xact_lock(:lock_key)"),
                {"lock_key": advisory_lock_key(namespace)},
            )
            assert acquired is False
    finally:
        if blocked is not None and not blocked.done():
            blocked.cancel()
        if challenger_tx.is_active:
            await challenger_tx.rollback()
        if reader_tx.is_active:
            await reader_tx.rollback()
        if writer_tx.is_active:
            await writer_tx.rollback()
        await challenger.close()
        await observer.close()
        await reader.close()
        await writer.close()
        await engine.dispose()
