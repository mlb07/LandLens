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
        "source_dataset_coverage_scope",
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
        "spatial_layer_artifact",
        "analysis_job",
        "parcel_metric_refresh_job",
        "parcel_inventory_revision",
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
    refresh_columns = Base.metadata.tables["parcel_metric_refresh_job"].columns
    assert {"state_code", "county_fips"} <= set(refresh_columns.keys())


def test_parcel_refresh_scope_has_first_class_indexed_columns() -> None:
    table = Base.metadata.tables["parcel_metric_refresh_job"]
    index = next(
        value for value in table.indexes if value.name == "ix_parcel_metric_refresh_scope_latest"
    )
    assert [column.name for column in index.columns] == [
        "calculation_version",
        "state_code",
        "county_fips",
        "status",
        "finished_at",
    ]
    migration = (
        Path(__file__).parents[1] / "migrations" / "009_parcel_refresh_scope.sql"
    ).read_text()
    assert "input_manifest #>> '{scope,state_code}'" in migration
    assert "ix_parcel_metric_refresh_scope_latest" in migration


def test_county_parcel_inventory_has_constant_time_release_token() -> None:
    table = Base.metadata.tables["parcel_inventory_revision"]
    assert [column.name for column in table.primary_key.columns] == ["state_code", "county_fips"]
    assert {"revision", "last_ingestion_job_id", "published_at"} <= set(table.columns.keys())
    migration = (
        Path(__file__).parents[1] / "migrations" / "010_parcel_inventory_revision.sql"
    ).read_text()
    assert "AFTER INSERT OR UPDATE ON ingestion_job" in migration
    assert "NEW.status <> 'succeeded'" in migration
    assert "parcel_inventory_revision.revision + 1" in migration
    assert "adapter_identity ->> 'county_fips'" in migration


def test_parcel_inventory_publication_timestamp_uses_job_completion_time() -> None:
    migration = (
        Path(__file__).parents[1] / "migrations" / "014_parcel_inventory_publication_timestamp.sql"
    ).read_text()
    assert "coalesce(NEW.finished_at, clock_timestamp())" in migration
    assert "SET published_at = job.finished_at" in migration
    assert "job.id = revision.last_ingestion_job_id" in migration
    assert "revision.published_at IS DISTINCT FROM job.finished_at" in migration


def test_dataset_coverage_scope_is_normalized_and_indexed() -> None:
    table = Base.metadata.tables["source_dataset_coverage_scope"]
    assert {"dataset_id", "state_code", "county_fips"} <= set(table.columns.keys())
    index = next(
        value for value in table.indexes if value.name == "ix_source_dataset_coverage_scope_lookup"
    )
    assert [column.name for column in index.columns] == [
        "state_code",
        "county_fips",
        "dataset_id",
    ]
    unique = next(
        value for value in table.constraints if value.name == "uq_source_dataset_coverage_scope"
    )
    assert unique.dialect_options["postgresql"]["nulls_not_distinct"] is True
    migration = (
        Path(__file__).parents[1] / "migrations" / "012_source_dataset_coverage_scope.sql"
    ).read_text()
    assert "CREATE INDEX ix_source_dataset_coverage_scope_lookup" in migration
    assert "AFTER INSERT ON source_dataset" in migration
    assert "AFTER UPDATE OF coverage ON source_dataset" in migration
    assert "SELECT sync_source_dataset_coverage_scope(id, coverage)" in migration


def test_active_spatial_layer_catalog_has_dataset_expiry_index() -> None:
    table = Base.metadata.tables["spatial_layer"]
    index = next(
        value for value in table.indexes if value.name == "ix_spatial_layer_active_dataset_expiry"
    )
    assert [column.name for column in index.columns] == ["dataset_id", "expires_at"]
    assert str(index.dialect_options["postgresql"]["where"]) == "active IS TRUE"
    migration = (
        Path(__file__).parents[1] / "migrations" / "013_spatial_layer_active_scope_index.sql"
    ).read_text()
    assert "ON spatial_layer(dataset_id, expires_at)" in migration
    assert "WHERE active IS TRUE" in migration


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
    migrations = root / "migrations"
    migration = "\n".join(
        path.read_text()
        for path in (
            migrations / "007_source_dataset_adapter_identity.sql",
            migrations / "008_fort_bend_property_number_identity.sql",
        )
    )
    for name in ("fort_bend_tx.json", "harris_tx.json"):
        adapter = load_county_adapter(root / "config" / "county_adapters" / name)
        assert adapter.dataset.key in migration
        assert adapter.canonical_identity_fingerprint in migration


def test_fort_bend_identity_upgrade_preserves_published_history_and_fails_closed() -> None:
    root = Path(__file__).parents[1]
    migration_007 = (root / "migrations" / "007_source_dataset_adapter_identity.sql").read_text()
    migration_008 = (root / "migrations" / "008_fort_bend_property_number_identity.sql").read_text()

    # Migration 007 remains the published 1.0 contract rather than being
    # silently rewritten after deployment.
    assert "b931748c883ccfc209040830be6992acf0ccc455d4b97cea275b2aee80574f72" in migration_007
    assert "Property_N" not in migration_007

    # Migration 008 only upgrades that exact predecessor when no parcel
    # identifier history exists. Populated datasets retain the old fingerprint,
    # causing the repository's immutable-identity check to reject new ingestion.
    assert "dataset.adapter_identity_fingerprint = 'b931748c" in migration_008
    assert "NOT EXISTS" in migration_008
    assert "identifier.source_dataset_id = dataset.id" in migration_008
    assert "Property_N" in migration_008
    assert "CADReferenceNumber" not in migration_008
    assert '"UID"' not in migration_008
