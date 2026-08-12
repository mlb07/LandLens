from __future__ import annotations

from pathlib import Path

from landlens_v2.api.schemas import UpdateSite
from landlens_v2.db.models import Base
from landlens_v2.db.session import Settings


def test_canonical_schema_has_required_entities() -> None:
    expected = {
        "workspace",
        "workspace_member",
        "source_dataset",
        "source_artifact",
        "ingestion_job",
        "source_record",
        "parcel",
        "parcel_identifier",
        "parcel_snapshot",
        "parcel_relationship",
        "party",
        "parcel_ownership",
        "site",
        "site_parcel",
        "site_snapshot",
        "evidence",
        "metric_definition",
        "parcel_metric",
        "site_metric",
        "score_profile",
        "score_result",
        "score_component",
        "uploaded_document",
        "document_fact",
    }
    assert set(Base.metadata.tables) == expected


def test_schema_is_national_not_county_specific() -> None:
    assert not any("fort_bend" in name for name in Base.metadata.tables)
    parcel_columns = Base.metadata.tables["parcel"].columns
    assert {"id", "country_code", "state_code", "county_fips", "current_snapshot_id"} <= set(
        parcel_columns.keys()
    )


def test_geometry_columns_are_wgs84_and_spatially_indexed() -> None:
    snapshot = Base.metadata.tables["parcel_snapshot"]
    assert snapshot.c.geometry.type.srid == 4326
    assert snapshot.c.geometry.type.geometry_type == "MULTIPOLYGON"
    assert any(
        index.dialect_options["postgresql"].get("using") == "gist"
        for index in snapshot.indexes
    )


def test_update_site_requires_optimistic_concurrency_token() -> None:
    assert UpdateSite(name="New name", expected_version=2).expected_version == 2


def test_cors_origins_are_configurable() -> None:
    settings = Settings(cors_origins="https://one.example, https://two.example")
    assert settings.cors_origins == ["https://one.example", "https://two.example"]


def test_sql_migration_bootstraps_postgis_and_all_metadata_tables() -> None:
    sql = (Path(__file__).parents[1] / "migrations" / "001_canonical_schema.sql").read_text()
    assert "CREATE EXTENSION IF NOT EXISTS postgis" in sql
    for table_name in Base.metadata.tables:
        assert f"CREATE TABLE {table_name}" in sql
