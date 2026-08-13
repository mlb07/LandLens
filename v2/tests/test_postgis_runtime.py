"""Minimal real-PostGIS smoke coverage for CI.

These tests are skipped during the fast local unit suite unless
``LANDLENS_TEST_DATABASE_URL`` points at a migrated disposable database.  The
quality workflow supplies one so ORM/schema drift and core spatial semantics
are exercised by PostgreSQL rather than only by SQL compilation.
"""

from __future__ import annotations

import os

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.inspection import inspect

DATABASE_URL = os.getenv("LANDLENS_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not DATABASE_URL, reason="real PostGIS test database is not configured"
)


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
