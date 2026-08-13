from __future__ import annotations

from pathlib import Path

from landlens_v2.api.schemas import UpdateSite
from landlens_v2.db.models import Base
from landlens_v2.db.session import Settings
from landlens_v2.ingestion.adapters import load_county_adapter


def test_canonical_schema_has_required_entities() -> None:
    expected = {
        "workspace",
        "workspace_member",
        "source_dataset",
        "source_artifact",
        "ingestion_job",
        "source_record",
        "source_record_artifact",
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
        "parcel_metric_contribution",
        "site_metric",
        "score_profile",
        "score_result",
        "score_component",
        "uploaded_document",
        "document_fact",
        "spatial_layer",
        "spatial_feature",
        "analysis_job",
        "parcel_metric_refresh_job",
    }
    assert set(Base.metadata.tables) == expected


def test_schema_is_national_not_county_specific() -> None:
    assert not any("fort_bend" in name for name in Base.metadata.tables)
    parcel_columns = Base.metadata.tables["parcel"].columns
    assert {"id", "country_code", "state_code", "county_fips", "current_snapshot_id"} <= set(
        parcel_columns.keys()
    )
    dataset_columns = Base.metadata.tables["source_dataset"].columns
    assert {"adapter_identity", "adapter_identity_fingerprint"} <= set(dataset_columns.keys())


def test_geometry_columns_are_wgs84_and_spatially_indexed() -> None:
    snapshot = Base.metadata.tables["parcel_snapshot"]
    assert snapshot.c.geometry.type.srid == 4326
    assert snapshot.c.geometry.type.geometry_type == "MULTIPOLYGON"
    assert any(
        index.dialect_options["postgresql"].get("using") == "gist" for index in snapshot.indexes
    )


def test_update_site_requires_optimistic_concurrency_token() -> None:
    assert UpdateSite(name="New name", expected_version=2).expected_version == 2


def test_cors_origins_are_configurable() -> None:
    settings = Settings(cors_origins="https://one.example, https://two.example")
    assert settings.cors_origins == ["https://one.example", "https://two.example"]


def test_sql_migration_bootstraps_postgis_and_all_metadata_tables() -> None:
    migrations = Path(__file__).parents[1] / "migrations"
    sql = "\n".join(path.read_text() for path in sorted(migrations.glob("*.sql")))
    assert "CREATE EXTENSION IF NOT EXISTS postgis" in sql
    for table_name in Base.metadata.tables:
        assert f"CREATE TABLE {table_name}" in sql


def test_adapter_identity_migration_matches_shipped_county_contracts() -> None:
    root = Path(__file__).parents[1]
    migration = (root / "migrations" / "007_source_dataset_adapter_identity.sql").read_text()
    for name in ("fort_bend_tx.json", "harris_tx.json"):
        adapter = load_county_adapter(root / "config" / "county_adapters" / name)
        assert adapter.dataset.key in migration
        assert adapter.canonical_identity_fingerprint in migration
