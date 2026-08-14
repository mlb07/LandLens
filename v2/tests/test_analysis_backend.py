from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, PropertyMock

import httpx
import pytest
from geoalchemy2.elements import WKBElement
from sqlalchemy import and_, delete, or_, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import JSONB

from landlens_v2.api import auth, repository
from landlens_v2.api.errors import ConflictError, ValidationError
from landlens_v2.api.main import create_app
from landlens_v2.api.schemas import CreateSite, EnrichmentRequest, EnrichmentResponse
from landlens_v2.db.models import (
    AnalysisJob,
    Base,
    Evidence,
    MetricDefinition,
    ParcelMetricContribution,
    ParcelMetricRefreshJob,
    Site,
    SiteSnapshot,
    SourceArtifact,
    SourceDataset,
    SourceRecord,
    SpatialLayer,
)
from landlens_v2.db.session import Settings
from landlens_v2.enrichment import parcel_refresh as parcel_refresh_module
from landlens_v2.enrichment import repository as enrichment_repository
from landlens_v2.enrichment.calculations import (
    constraint_output_unit,
    constraint_scalar_value,
    distance_meters_divisor,
    merge_partition_metric_values,
    metric_output_unit,
    partition_aggregation_strategy,
)
from landlens_v2.enrichment.engine import RESIDENTIAL_PROFILE_DEFINITION
from landlens_v2.enrichment.parcel_refresh import (
    PARCEL_METRIC_METHODOLOGY,
    _backfill_current_snapshot_centroids,
    _definition,
    _delete_unreferenced_refresh_evidence,
    _derived_metric_evidence,
    _execute_refresh,
    _layer_inventory_condition,
    _layer_metric_evidence,
    _refresh_context_layer,
    _refresh_unimproved_proxy,
    _validate_layer_metric_contracts,
    active_layers_for_scope_statement,
    constraint_metric_rows_statement,
    derived_metric_contribution_rows_statement,
    layers_for_scope,
    metric_contribution_rows_statement,
    nearest_metric_rows_statement,
    parcel_inventory_statement,
    parcel_refresh_manifest,
    refresh_parcel_metrics,
)
from landlens_v2.enrichment.parcel_refresh import build_parser as parcel_refresh_parser


def _layer(*, key: str, metric_key: str, category: str, coverage_complete: bool = True):
    layer = MagicMock(spec=SpatialLayer)
    layer.id = uuid.uuid4()
    layer.key = key
    layer.metric_key = metric_key
    layer.name = key
    layer.category = category
    layer.is_constraint = category == "constraint"
    layer.configuration = {
        "coverage_complete": coverage_complete,
        "aggregation": "intersection" if category != "constraint" else "overlap_percent",
    }
    dataset = MagicMock(spec=SourceDataset)
    dataset.coverage = {"state_code": "TX", "county_fips": ["48157"]}
    return layer, dataset


def test_refresh_layer_inventory_is_partitioned_by_declared_county_coverage() -> None:
    fort_bend = _layer(key="fort-bend", metric_key="floodplain_percent", category="constraint")
    harris = _layer(key="harris", metric_key="floodplain_percent", category="constraint")
    statewide = _layer(key="statewide", metric_key="arterial_distance", category="road")
    harris[1].coverage = {"state_codes": ["TX"], "county_fips": ["48201"]}
    statewide[1].coverage = {"state_codes": ["TX"]}

    selected = layers_for_scope([fort_bend, harris, statewide], "TX", "48157")

    assert [layer.key for layer, _ in selected] == ["fort-bend", "statewide"]


def test_refresh_cli_requires_explicit_state_and_county_scope() -> None:
    with pytest.raises(SystemExit):
        parcel_refresh_parser().parse_args([])
    args = parcel_refresh_parser().parse_args(["--state-code", "TX", "--county-fips", "48157"])
    assert (args.state_code, args.county_fips) == ("TX", "48157")


def test_metric_row_and_contribution_sql_are_hard_scoped_to_one_county() -> None:
    statements = [
        constraint_metric_rows_statement(
            uuid.uuid4(),
            uuid.uuid4(),
            "parcel-v1",
            state_code="TX",
            county_fips="48157",
        ),
        nearest_metric_rows_statement(
            uuid.uuid4(),
            uuid.uuid4(),
            "parcel-v1",
            state_code="TX",
            county_fips="48157",
        ),
        metric_contribution_rows_statement(
            uuid.uuid4(),
            uuid.uuid4(),
            "parcel-v1",
            "overlap_percent",
            state_code="TX",
            county_fips="48157",
        ),
        derived_metric_contribution_rows_statement(
            [uuid.uuid4()],
            uuid.uuid4(),
            "parcel-v1",
            state_code="TX",
            county_fips="48157",
        ),
    ]
    for statement in statements:
        sql = str(
            statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
        )
        assert "parcel.state_code = 'TX'" in sql
        assert "parcel.county_fips = '48157'" in sql


def test_nearest_layer_inventory_is_complete_beyond_county_envelope() -> None:
    nearest, _ = _layer(key="roads", metric_key="arterial_distance", category="road")
    nearest.configuration["aggregation"] = "nearest_distance"
    intersection, _ = _layer(
        key="floodway",
        metric_key="floodway_percent",
        category="constraint",
        coverage_complete=False,
    )
    extent = select(SpatialLayer.id).scalar_subquery()

    nearest_sql = str(
        select(SpatialLayer.id)
        .where(_layer_inventory_condition(nearest, extent))
        .compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    )
    intersection_sql = str(
        select(SpatialLayer.id)
        .where(_layer_inventory_condition(intersection, extent))
        .compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    )
    assert "spatial_feature.geometry &&" not in nearest_sql
    assert "WHERE true" in nearest_sql
    assert "spatial_feature.geometry &&" in intersection_sql

    nearest_manifest = {
        "scope": {"state_code": "TX", "county_fips": "48157"},
        "layers": [{"layer_key": "roads", "feature_hash_a": "before", "artifacts": []}],
    }
    changed_outside_envelope = {
        **nearest_manifest,
        "layers": [
            {
                "layer_key": "roads",
                "feature_hash_a": "after",
                "artifacts": [{"checksum_sha256": "a" * 64}],
            }
        ],
    }
    from landlens_v2.enrichment.parcel_refresh import parcel_refresh_fingerprint

    assert parcel_refresh_fingerprint(nearest_manifest) != parcel_refresh_fingerprint(
        changed_outside_envelope
    )


@pytest.mark.asyncio
async def test_refresh_manifest_uses_published_layer_revision_without_feature_scan() -> None:
    layer, dataset = _layer(key="roads", metric_key="arterial_distance", category="road")
    layer.configuration["aggregation"] = "nearest_distance"
    layer.updated_at = datetime(2026, 8, 13, tzinfo=UTC)
    layer.effective_date = date(2026, 8, 1)
    layer.expires_at = None
    dataset.key = "roads"
    dataset.active = True
    dataset.coverage = {"state": "TX", "county_fips": ["48157"]}
    dataset.limitations = "Screening only"
    inventory = MagicMock()
    inventory.revision = 7
    inventory.last_ingestion_job_id = uuid.UUID("00000000-0000-0000-0000-000000000007")
    inventory.published_at = datetime(2026, 8, 13, tzinfo=UTC)
    result = MagicMock()
    result.one_or_none.return_value = inventory
    session = AsyncMock()
    session.execute.return_value = result

    manifest = await parcel_refresh_manifest(session, [(layer, dataset)], "TX", "48157")

    assert session.execute.await_count == 1
    session.scalars.assert_not_awaited()
    assert manifest["parcel_inventory"]["release_revision"] == 7
    assert manifest["layers"][0]["publication_revision"] == "2026-08-13T00:00:00+00:00"
    assert "feature_count" not in manifest["layers"][0]


@pytest.mark.asyncio
async def test_refresh_orchestration_executes_constraint_and_context_layers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    constraint = _layer(key="floodway", metric_key="floodway_percent", category="constraint")
    context = _layer(key="roads", metric_key="mapped_road_adjacency", category="road")
    definition = MagicMock(spec=MetricDefinition)
    definition.id = uuid.uuid4()
    definition.subject_level = "parcel"
    monkeypatch.setattr(
        "landlens_v2.enrichment.parcel_refresh._definition",
        AsyncMock(return_value=definition),
    )
    refresh_context = AsyncMock()
    refresh_derived = AsyncMock()
    evidence = MagicMock()
    evidence.id = uuid.uuid4()
    monkeypatch.setattr(
        "landlens_v2.enrichment.parcel_refresh._layer_metric_evidence",
        AsyncMock(return_value=evidence),
    )
    monkeypatch.setattr(
        "landlens_v2.enrichment.parcel_refresh._refresh_context_layer", refresh_context
    )
    monkeypatch.setattr(
        "landlens_v2.enrichment.parcel_refresh._refresh_derived_metrics", refresh_derived
    )
    session = AsyncMock()
    executed = MagicMock()
    executed.rowcount = 4
    session.execute.return_value = executed

    count = await _execute_refresh(
        session,
        [constraint, context],
        "parcel-screen-test",
        state_code="TX",
        county_fips="48157",
    )

    assert count == 4
    refresh_context.assert_awaited_once_with(
        session,
        context[0],
        context[1].coverage,
        definition,
        "parcel-screen-test",
        evidence.id,
        "TX",
        "48157",
    )
    refresh_derived.assert_awaited_once_with(
        session,
        [constraint, context],
        "parcel-screen-test",
        {"floodway": evidence, "roads": evidence},
        "TX",
        "48157",
    )
    delete_sql = str(
        session.execute.await_args_list[0]
        .args[0]
        .compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    )
    assert "DELETE FROM parcel_metric" in delete_sql
    assert "parcel.state_code = 'TX'" in delete_sql
    assert "parcel.county_fips = '48157'" in delete_sql
    assert all(
        "UPDATE parcel_snapshot SET centroid" not in str(call.args[0])
        for call in session.execute.await_args_list
    )


@pytest.mark.asyncio
async def test_centroid_backfill_statement_targets_only_current_null_centroids() -> None:
    session = AsyncMock()

    await _backfill_current_snapshot_centroids(session, "TX", "48157")
    sql = str(
        session.execute.await_args.args[0].compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
        )
    )
    assert "UPDATE parcel_snapshot SET centroid=ST_PointOnSurface" in sql
    assert "parcel_snapshot.centroid IS NULL" in sql
    assert "parcel.current_snapshot_id" in sql


@pytest.mark.asyncio
async def test_refresh_backfills_centroids_before_capturing_input_manifest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    session = AsyncMock()
    session.add = MagicMock()
    layer_rows = MagicMock()
    layer_rows.all.return_value = []
    session.execute.side_effect = [MagicMock(), layer_rows]

    async def lock_spatial(_session, *, shared):
        assert shared is True
        events.append("spatial_lock")

    async def lock_parcels(_session, *, state_code, county_fips, shared):
        assert shared is True
        assert (state_code, county_fips) == ("TX", "48157")
        events.append("parcel_lock")

    async def backfill(_session, state_code, county_fips):
        assert (state_code, county_fips) == ("TX", "48157")
        events.append("centroid_backfill")

    manifest = {"parcel_inventory": {}, "layers": []}

    async def capture_manifest(_session, _layers, state_code, county_fips):
        assert (state_code, county_fips) == ("TX", "48157")
        events.append("manifest")
        return manifest

    monkeypatch.setattr(
        "landlens_v2.enrichment.parcel_refresh.acquire_analysis_layer_lock",
        lock_spatial,
    )
    monkeypatch.setattr(
        "landlens_v2.enrichment.parcel_refresh.acquire_parcel_inventory_lock",
        lock_parcels,
    )
    monkeypatch.setattr(
        "landlens_v2.enrichment.parcel_refresh.acquire_parcel_refresh_lock",
        AsyncMock(),
    )
    monkeypatch.setattr(
        "landlens_v2.enrichment.parcel_refresh._backfill_current_snapshot_centroids",
        backfill,
    )
    monkeypatch.setattr(
        "landlens_v2.enrichment.parcel_refresh.parcel_refresh_manifest",
        capture_manifest,
    )
    monkeypatch.setattr(
        "landlens_v2.enrichment.parcel_refresh._execute_refresh",
        AsyncMock(return_value=0),
    )

    await refresh_parcel_metrics(
        session, "centroid-order-test", state_code="TX", county_fips="48157"
    )

    assert events == [
        "spatial_lock",
        "parcel_lock",
        "centroid_backfill",
        "manifest",
        "manifest",
    ]


@pytest.mark.asyncio
async def test_refresh_failure_audit_uses_primitives_captured_before_rollback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    layer, dataset = _layer(
        key="failure-layer",
        metric_key="failure_metric",
        category="constraint",
    )
    layer.key = "failure-layer"
    session = AsyncMock()
    session.add = MagicMock()
    layer_rows = MagicMock()
    layer_rows.all.return_value = [(layer, dataset)]
    session.execute.side_effect = [MagicMock(), layer_rows]

    async def expire_on_rollback():
        # Simulate expire_on_commit/rollback: touching ORM attributes after this
        # point would mask the original refresh error in a real AsyncSession.
        monkeypatch.setattr(
            type(layer),
            "key",
            PropertyMock(side_effect=RuntimeError("expired ORM attribute")),
            raising=False,
        )

    session.rollback.side_effect = expire_on_rollback
    monkeypatch.setattr(
        "landlens_v2.enrichment.parcel_refresh.acquire_analysis_layer_lock",
        AsyncMock(),
    )
    monkeypatch.setattr(
        "landlens_v2.enrichment.parcel_refresh.acquire_parcel_inventory_lock",
        AsyncMock(),
    )
    monkeypatch.setattr(
        "landlens_v2.enrichment.parcel_refresh.acquire_parcel_refresh_lock",
        AsyncMock(),
    )
    monkeypatch.setattr(
        "landlens_v2.enrichment.parcel_refresh._backfill_current_snapshot_centroids",
        AsyncMock(),
    )
    manifest = {"parcel_inventory": {}, "layers": []}
    monkeypatch.setattr(
        "landlens_v2.enrichment.parcel_refresh.parcel_refresh_manifest",
        AsyncMock(return_value=manifest),
    )
    original = RuntimeError("original refresh failure")
    monkeypatch.setattr(
        "landlens_v2.enrichment.parcel_refresh._execute_refresh",
        AsyncMock(side_effect=original),
    )

    with pytest.raises(RuntimeError, match="original refresh failure") as raised:
        await refresh_parcel_metrics(
            session, "failure-version", state_code="TX", county_fips="48157"
        )

    assert raised.value is original
    failed_job = session.add.call_args_list[-1].args[0]
    assert failed_job.status == "failed"
    assert failed_job.layer_keys == ["failure-layer"]
    assert failed_job.error == {
        "type": "RuntimeError",
        "message": "original refresh failure",
    }
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_parcel_metric_definition_rejects_unit_change_without_new_version() -> None:
    definition = MagicMock(spec=MetricDefinition)
    definition.key = "arterial_distance"
    definition.label = "Arterial distance"
    definition.unit = "miles"
    definition.methodology = PARCEL_METRIC_METHODOLOGY
    definition.version = "parcel-screen-v1"
    definition.subject_level = "parcel"
    session = AsyncMock()
    session.scalar.return_value = definition

    with pytest.raises(ValueError, match=r"conflicting immutable contract \(unit\).+new"):
        await _definition(
            session,
            "arterial_distance",
            "Arterial distance",
            "parcel-screen-v1",
            "feet",
        )

    assert definition.unit == "miles"
    session.flush.assert_not_awaited()


@pytest.mark.asyncio
async def test_new_parcel_metric_version_keeps_prior_county_version_published() -> None:
    session = AsyncMock()
    created = MagicMock(spec=MetricDefinition)
    created.key = "arterial_distance"
    created.label = "Arterial distance"
    created.unit = "miles"
    created.methodology = PARCEL_METRIC_METHODOLOGY
    created.version = "parcel-screen-v2.2"
    created.subject_level = "parcel"
    created.active = True
    session.scalar.return_value = created
    await _definition(
        session,
        "arterial_distance",
        "Arterial distance",
        "parcel-screen-v2.2",
        "miles",
    )

    sql = str(session.execute.await_args_list[0].args[0])
    assert "INSERT INTO metric_definition" in sql
    assert "ON CONFLICT" in sql
    assert "DO NOTHING" in sql
    assert created.active is True


@pytest.mark.asyncio
async def test_site_metric_definition_rejects_unit_change_without_new_version() -> None:
    definition = MagicMock(spec=MetricDefinition)
    definition.key = "arterial_distance"
    definition.label = "Arterial distance"
    definition.unit = "miles"
    definition.methodology = enrichment_repository.SITE_METRIC_METHODOLOGY
    definition.version = "residential-v1"
    definition.subject_level = "site"
    session = AsyncMock()
    session.scalar.return_value = definition

    with pytest.raises(ValueError, match=r"conflicting immutable contract \(unit\).+new"):
        await enrichment_repository._metric_definition(
            session,
            "arterial_distance",
            "Arterial distance",
            "feet",
            "residential-v1",
        )

    assert definition.unit == "miles"
    session.flush.assert_not_awaited()


def test_refresh_rejects_ambiguous_overlapping_metric_sources() -> None:
    national = _layer(key="national", metric_key="floodway_percent", category="constraint")
    national[1].coverage = {"state_code": "TX"}
    county = _layer(key="county", metric_key="floodway_percent", category="constraint")
    with pytest.raises(ValueError, match="overlapping coverage"):
        _validate_layer_metric_contracts([national, county])


def test_aggregation_group_does_not_bypass_overlap_rejection() -> None:
    national = _layer(key="national", metric_key="floodway_percent", category="constraint")
    county = _layer(key="county", metric_key="floodway_percent", category="constraint")
    national[0].configuration["aggregation_group"] = "floodway"
    county[0].configuration["aggregation_group"] = "floodway"
    with pytest.raises(ValueError, match="exactly one canonical source"):
        _validate_layer_metric_contracts([national, county])


def test_site_enrichment_rejects_applicable_duplicate_metric_sources() -> None:
    first = _layer(key="first", metric_key="wetlands_percent", category="constraint")
    second = _layer(key="second", metric_key="wetlands_percent", category="constraint")
    with pytest.raises(ValidationError, match="overlapping coverage"):
        enrichment_repository._validate_site_layer_contracts([first, second])


def test_site_constraint_percent_uses_true_union_gross_acres() -> None:
    assert constraint_scalar_value(10, 80, "percent") == Decimal("12.500")
    assert constraint_scalar_value(10, 80, "acres") == Decimal("10")


def test_parcel_and_site_constraint_unit_contract_is_shared() -> None:
    assert constraint_output_unit({"unit": "percent"}, "wetlands_percent") == "percent"
    assert constraint_output_unit({}, "wetlands_percent") == "percent"
    assert constraint_output_unit({}, "wetlands_acres") == "acres"


def test_residential_profile_definition_is_complete_and_replayable() -> None:
    assert RESIDENTIAL_PROFILE_DEFINITION["profile_version"] == "residential-greenfield-v1"
    assert sum(RESIDENTIAL_PROFILE_DEFINITION["component_weights"].values()) == 1
    assert set(RESIDENTIAL_PROFILE_DEFINITION["component_formulas"]) == {
        "physical_constraints",
        "access",
        "infrastructure_context",
        "jurisdiction_context",
        "market_momentum",
    }
    assert RESIDENTIAL_PROFILE_DEFINITION["recommendation_gates"]


def test_component_trace_records_values_missingness_formula_and_lineage() -> None:
    engine_input = enrichment_repository.ResidentialSiteInput(
        gross_gis_acres=100,
        parcel_count=1,
        expected_evidence_domains=("parcel",),
        mapped_road_adjacency=True,
        arterial_distance_miles=None,
    )
    traces = enrichment_repository._component_trace(
        "access", engine_input, {}, {}, ("missing arterial",)
    )
    assert traces[0]["input_key"] == "mapped_road_adjacency"
    assert traces[0]["value"] is True
    assert traces[1]["status"] == "missing"
    assert traces[-1]["profile_version"] == "residential-greenfield-v1"
    assert traces[-1]["missing_inputs"] == ["missing arterial"]


@pytest.mark.asyncio
async def test_create_site_client_id_retry_returns_existing_without_insert(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client_site_id = uuid.uuid4()
    existing = MagicMock(spec=Site)
    existing.id = uuid.uuid4()
    existing.workspace_id = uuid.uuid4()
    existing.client_site_id = client_site_id
    existing.name = "Assembly"
    existing.stage = "screening"
    existing.intended_use = "residential"
    existing.notes = None
    session = AsyncMock()
    session.scalar.side_effect = [None, existing]
    monkeypatch.setattr(repository, "require_workspace_access", AsyncMock())
    monkeypatch.setattr(repository, "_site_read", AsyncMock(return_value="existing"))

    result = await repository.create_site(
        session,
        existing.workspace_id,
        CreateSite(name="Assembly", client_site_id=client_site_id),
        "auth0|member",
    )

    assert result == "existing"
    session.add.assert_not_called()


@pytest.mark.asyncio
async def test_score_profile_persists_full_immutable_engine_definition() -> None:
    session = AsyncMock()
    session.add = MagicMock()
    session.scalar.return_value = None
    profile = await enrichment_repository._score_profile(
        session, "residential-greenfield", "residential-greenfield-v1"
    )
    assert profile.gates == RESIDENTIAL_PROFILE_DEFINITION["recommendation_gates"]
    assert profile.curves == RESIDENTIAL_PROFILE_DEFINITION
    assert profile.curves["component_weights"]["physical_constraints"] == 0.30


@pytest.mark.asyncio
async def test_referenced_placeholder_score_profile_is_never_mutated() -> None:
    profile = MagicMock()
    profile.id = uuid.uuid4()
    profile.gates = []
    profile.curves = {}
    session = AsyncMock()
    session.scalar.side_effect = [profile, 1]
    with pytest.raises(ValidationError, match="immutable"):
        await enrichment_repository._score_profile(
            session, "residential-greenfield", "residential-greenfield-v1"
        )
    assert profile.gates == []
    assert profile.curves == {}


def test_site_delete_statement_includes_polymorphic_evidence_subjects() -> None:
    snapshot_ids = select(SiteSnapshot.id).where(SiteSnapshot.site_id == uuid.uuid4())
    sql = str(
        delete(Evidence)
        .where(
            or_(
                Evidence.subject_type == "site",
                and_(
                    Evidence.subject_type == "site_snapshot", Evidence.subject_id.in_(snapshot_ids)
                ),
                Evidence.subject_type == "document",
            )
        )
        .compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    )
    assert "site_snapshot" in sql
    assert "document" in sql


def test_manifest_fingerprint_changes_with_artifact_checksum() -> None:
    first = {"parcel_snapshot_ids": ["a"], "layers": [{"artifacts": [{"checksum": "1"}]}]}
    second = {"parcel_snapshot_ids": ["a"], "layers": [{"artifacts": [{"checksum": "2"}]}]}
    assert enrichment_repository._manifest_fingerprint(
        first
    ) != enrichment_repository._manifest_fingerprint(second)


def test_manifest_temporal_values_are_jsonb_serializable() -> None:
    manifest = {
        "effective_date": enrichment_repository._iso_value(date(2026, 1, 2)),
        "updated_at": enrichment_repository._iso_value(datetime(2026, 1, 2, 3, 4, tzinfo=UTC)),
    }
    processor = JSONB().bind_processor(postgresql.dialect())
    assert processor is not None
    encoded = processor(manifest)
    assert "2026-01-02" in encoded
    assert "T03:04:00+00:00" in encoded


def test_historical_job_response_preserves_analyzed_version_and_staleness() -> None:
    job = MagicMock(spec=AnalysisJob)
    job.id = uuid.uuid4()
    job.status = "succeeded"
    job.site_snapshot_id = uuid.uuid4()
    job.expected_site_version = 2
    job.calculation_version = "residential-v2.1"
    job.input_fingerprint = "a" * 64
    job.input_manifest = {"parcel_snapshot_ids": ["one"]}
    job.result_summary = {}
    response = enrichment_repository._job_response(job, 3, is_current_inputs=False)
    assert response.site_version == 2
    assert response.current_site_version == 3
    assert response.is_current_site_version is False
    assert response.is_current_inputs is False


@pytest.mark.asyncio
async def test_residential_profile_rejects_non_residential_site_before_analysis() -> None:
    site = MagicMock(spec=Site)
    site.version = 1
    site.intended_use = "industrial"
    session = AsyncMock()
    session.scalar.return_value = site
    with pytest.raises(ValidationError, match="only supports residential"):
        await enrichment_repository._enrich_site(
            session,
            uuid.uuid4(),
            uuid.uuid4(),
            EnrichmentRequest(expected_site_version=1),
            "auth0|member",
        )
    session.execute.assert_not_awaited()


def test_assembly_geometry_sql_does_not_join_ownership() -> None:
    sql = str(
        enrichment_repository.site_geometry_statement(uuid.uuid4()).compile(
            dialect=postgresql.dialect()
        )
    )
    assert "ST_UnaryUnion" in sql
    assert "ST_Collect" in sql
    assert "ST_Area(CAST(site_assembly.geometry AS geography" in sql
    assert "ST_NumGeometries(site_assembly.geometry)" in sql
    assert "ST_GeogFromText" not in sql
    assert "parcel_ownership" not in sql
    assert "sum(parcel_snapshot.appraisal_acres)" in sql


def test_intersection_area_keeps_materialized_ewkb_out_of_geography_text_parser() -> None:
    geometry = WKBElement(
        "0106000020E610000001000000010300000001000000040000000000000000000000"
        "0000000000000000000000000000F03F0000000000000000000000000000F03F0000"
        "000000000000000000000000000000",
        extended=True,
    )
    sql = str(
        enrichment_repository.site_intersection_area_statement([uuid.uuid4()], geometry).compile(
            dialect=postgresql.dialect()
        )
    )
    assert "ST_GeomFromEWKB" in sql
    assert "CAST(site_intersection.geometry AS geography" in sql
    assert "ST_GeogFromText" not in sql


def test_ownership_aggregation_is_separate_and_distinct() -> None:
    sql = str(
        enrichment_repository.site_ownership_statement(uuid.uuid4()).compile(
            dialect=postgresql.dialect()
        )
    )
    assert "count(distinct(parcel_ownership.party_id))" in sql
    assert "count(distinct(parcel_ownership.reported_owner_text))" in sql


def test_site_nearest_distance_orders_by_exact_geographic_distance() -> None:
    sql = str(
        enrichment_repository.site_nearest_distance_statement(
            uuid.uuid4(), enrichment_repository.func.ST_GeomFromText("POINT(0 0)", 4326)
        ).compile(dialect=postgresql.dialect())
    )
    assert "ST_Distance" in sql
    assert "ORDER BY ST_Distance" in sql
    assert "geography" in sql.lower()
    assert "<->" not in sql


def test_declared_dataset_coverage_must_cover_whole_site() -> None:
    geography = {("TX", "48157"), ("TX", "48201")}
    assert enrichment_repository._dataset_covers_site({}, geography)
    assert enrichment_repository._dataset_covers_site({"state_code": "TX"}, geography)
    assert not enrichment_repository._dataset_covers_site({"county_fips": ["48157"]}, geography)
    assert not enrichment_repository._dataset_covers_site({"state_code": "CA"}, geography)


def test_disjoint_partitions_collectively_cover_cross_county_site() -> None:
    geography = {("TX", "48157"), ("TX", "48201")}
    fort_bend = _layer(key="fort_bend", metric_key="floodway_percent", category="constraint")
    harris = _layer(key="harris", metric_key="floodway_percent", category="constraint")
    fort_bend[1].coverage = {"state_code": "TX", "county_fips": ["48157"]}
    harris[1].coverage = {"state_code": "TX", "county_fips": ["48201"]}
    enrichment_repository._validate_site_layer_contracts([fort_bend, harris])
    assert enrichment_repository._complete_metric_coverage([fort_bend, harris], geography) == {
        "floodway_percent"
    }
    assert enrichment_repository._metric_partition_coverage([fort_bend, harris], geography) == {
        "floodway_percent"
    }


def test_missing_county_partition_withholds_sitewide_metric() -> None:
    geography = {("TX", "48157"), ("TX", "48201")}
    fort_bend = _layer(key="fort_bend", metric_key="floodway_percent", category="constraint")
    fort_bend[1].coverage = {"state_code": "TX", "county_fips": ["48157"]}

    assert enrichment_repository._metric_partition_coverage([fort_bend], geography) == set()


def test_disjoint_constraint_partitions_are_gated_as_one_metric() -> None:
    parts = [
        enrichment_repository.ConstraintIntersection(
            "floodway_percent",
            30,
            enrichment_repository.EvidenceLevel.CONFIRMED,
            evidence_domain="constraints",
            reject_at_or_above_percent=40,
        ),
        enrichment_repository.ConstraintIntersection(
            "floodway_percent",
            30,
            enrichment_repository.EvidenceLevel.CONFIRMED,
            evidence_domain="constraints",
            reject_at_or_above_percent=40,
        ),
    ]
    combined = enrichment_repository._aggregate_constraint_partitions(parts)
    assert len(combined) == 1
    assert combined[0].acres == 60


def test_disjoint_constraint_partitions_use_weakest_evidence_strength() -> None:
    parts = [
        enrichment_repository.ConstraintIntersection(
            "floodway_percent",
            20,
            enrichment_repository.EvidenceLevel.CONFIRMED,
            evidence_domain="constraints",
        ),
        enrichment_repository.ConstraintIntersection(
            "floodway_percent",
            10,
            enrichment_repository.EvidenceLevel.CONTEXT_ONLY,
            evidence_domain="constraints",
        ),
    ]

    combined = enrichment_repository._aggregate_constraint_partitions(parts)
    assert combined[0].evidence is enrichment_repository.EvidenceLevel.CONTEXT_ONLY
    screened = enrichment_repository.screen_residential_site(
        enrichment_repository.ResidentialSiteInput(
            gross_gis_acres=100,
            parcel_count=2,
            expected_evidence_domains=("constraints",),
            constraint_layers=tuple(combined),
        )
    )
    assert screened.evidence_completeness_percent == 60
    assert screened.confidence_label == "medium"


def test_disjoint_distance_partitions_use_nearest_canonical_value_and_context() -> None:
    numeric, text_value, json_value = merge_partition_metric_values(
        "min", Decimal("8.2"), None, None, Decimal("3.1"), None, None
    )
    assert (numeric, text_value, json_value) == (Decimal("3.1"), None, None)
    assert (
        enrichment_repository._partition_context_value(
            "nearest_distance", numeric, text_value, json_value
        )
        == 3.1
    )


def test_disjoint_boolean_partitions_use_or_for_metric_and_context() -> None:
    numeric, text_value, json_value = merge_partition_metric_values(
        "boolean_or", Decimal(0), None, None, Decimal(1), None, None
    )
    assert numeric == 1
    assert (
        enrichment_repository._partition_context_value(
            "intersection", numeric, text_value, json_value
        )
        is True
    )


def test_partitioned_text_requires_identical_canonical_value() -> None:
    assert merge_partition_metric_values(
        "identical", None, "District A", None, None, "District A", None
    ) == (None, "District A", None)
    with pytest.raises(ValueError, match="conflicting observations"):
        merge_partition_metric_values(
            "identical", None, "District A", None, None, "District B", None
        )


def test_partitioned_numeric_value_rejects_ambiguous_observations() -> None:
    assert (
        partition_aggregation_strategy(
            {"aggregation": "value"}, is_constraint=False, metric_key="population_growth"
        )
        == "identical"
    )
    with pytest.raises(ValueError, match="conflicting observations"):
        merge_partition_metric_values("identical", Decimal(4), None, None, Decimal(6), None, None)


@pytest.mark.parametrize(
    ("unit", "divisor"),
    [("meters", Decimal(1)), ("feet", Decimal("0.3048")), ("miles", Decimal("1609.344"))],
)
def test_distance_units_are_shared_by_site_and_parcel_calculations(
    unit: str, divisor: Decimal
) -> None:
    configuration = {"aggregation": "nearest_distance", "unit": unit}
    assert metric_output_unit(configuration, "arterial_distance", is_constraint=False) == unit
    assert distance_meters_divisor(unit) == divisor
    parcel_sql = str(
        nearest_metric_rows_statement(
            uuid.uuid4(),
            uuid.uuid4(),
            "parcel-v1",
            unit=unit,
            state_code="TX",
            county_fips="48157",
        ).compile(dialect=postgresql.dialect())
    )
    site_sql = str(
        enrichment_repository.site_nearest_distance_statement(
            uuid.uuid4(), enrichment_repository.func.ST_GeomFromText("POINT(0 0)", 4326), unit
        ).compile(dialect=postgresql.dialect())
    )
    assert "ST_Distance" in parcel_sql
    assert "ST_Distance" in site_sql


@pytest.mark.parametrize("strategy", ["min", "sum", "identical"])
def test_unknown_partition_withholds_partial_canonical_value(strategy: str) -> None:
    numeric, text_value, json_value = merge_partition_metric_values(
        strategy,
        Decimal("3.2") if strategy != "identical" else None,
        "District A" if strategy == "identical" else None,
        None,
        None,
        None,
        {"status": "unknown_partition"},
    )
    assert numeric is None
    assert text_value is None
    assert json_value["status"] == "unknown_partition"


def test_unknown_sibling_partition_does_not_credit_evidence_completeness() -> None:
    confirmed = enrichment_repository.EvidenceDomain(
        "access",
        enrichment_repository.EvidenceLevel.CONFIRMED,
        enrichment_repository.Freshness.CURRENT,
    )
    values = {
        ("arterial_distance_miles", "access"): [confirmed, None],
    }
    complete = enrichment_repository._complete_partition_evidence_domains(values)
    assert complete == []
    screened = enrichment_repository.screen_residential_site(
        enrichment_repository.ResidentialSiteInput(
            gross_gis_acres=10,
            parcel_count=2,
            expected_evidence_domains=("parcel", "access"),
            evidence=(
                enrichment_repository.EvidenceDomain(
                    "parcel",
                    enrichment_repository.EvidenceLevel.CONFIRMED,
                    enrichment_repository.Freshness.CURRENT,
                ),
                *complete,
            ),
        )
    )
    assert screened.evidence_completeness_percent == 50
    assert screened.confidence_label != "high"


def test_disjoint_same_key_layers_require_one_partition_semantic_contract() -> None:
    fort_bend = _layer(key="fort_bend_roads", metric_key="road_context", category="road")
    harris = _layer(key="harris_roads", metric_key="road_context", category="road")
    fort_bend[1].coverage = {"state_code": "TX", "county_fips": ["48157"]}
    harris[1].coverage = {"state_code": "TX", "county_fips": ["48201"]}
    fort_bend[0].configuration.update({"aggregation": "nearest_distance", "unit": "miles"})
    harris[0].configuration.update({"aggregation": "intersection", "unit": "boolean"})
    with pytest.raises(ValidationError, match="partition aggregation contract"):
        enrichment_repository._validate_site_layer_contracts([fort_bend, harris])


def test_disjoint_constraint_partitions_require_same_gate_and_evidence_domain() -> None:
    fort_bend = _layer(key="fort_bend", metric_key="floodway_percent", category="constraint")
    harris = _layer(key="harris", metric_key="floodway_percent", category="constraint")
    fort_bend[1].coverage = {"state_code": "TX", "county_fips": ["48157"]}
    harris[1].coverage = {"state_code": "TX", "county_fips": ["48201"]}
    fort_bend[0].configuration.update(
        {"evidence_domain": "constraints", "reject_at_or_above_percent": 40}
    )
    harris[0].configuration.update({"evidence_domain": "hazards", "reject_at_or_above_percent": 60})
    with pytest.raises(ValidationError, match="partition aggregation contract"):
        enrichment_repository._validate_site_layer_contracts([fort_bend, harris])


def test_analysis_manifest_includes_profile_and_calculation_identity() -> None:
    profile = {
        "key": "residential-greenfield",
        "version": RESIDENTIAL_PROFILE_DEFINITION["profile_version"],
        "definition": RESIDENTIAL_PROFILE_DEFINITION,
    }
    assert enrichment_repository._manifest_fingerprint(profile)
    assert RESIDENTIAL_PROFILE_DEFINITION["recommendation_gates"]


def test_parcel_inventory_manifest_reads_one_county_release_token() -> None:
    sql = str(parcel_inventory_statement("TX", "48157").compile(dialect=postgresql.dialect()))
    assert "FROM parcel_inventory_revision" in sql
    assert "parcel_inventory_revision.state_code" in sql
    assert "parcel_inventory_revision.county_fips" in sql
    assert "parcel_snapshot" not in sql
    assert "hashtextextended" not in sql


def test_active_spatial_layers_are_filtered_by_scope_in_the_database() -> None:
    compiled = active_layers_for_scope_statement("TX", "48157").compile(
        dialect=postgresql.dialect()
    )
    sql = str(compiled)
    assert "JOIN source_dataset_coverage_scope" in sql
    assert "source_dataset_coverage_scope.state_code" in sql
    assert "source_dataset_coverage_scope.county_fips" in sql
    where_sql = sql.split("WHERE", 1)[1]
    assert "source_dataset.coverage" not in where_sql
    assert "jsonb" not in where_sql.lower()
    assert "spatial_layer.active IS true" in sql
    assert "source_dataset.active IS true" in sql
    assert "TX" in compiled.params.values()
    assert "48157" in compiled.params.values()


def test_refresh_fingerprint_changes_when_current_parcel_snapshot_changes() -> None:
    from landlens_v2.enrichment.parcel_refresh import parcel_refresh_fingerprint

    base = {
        "code_version": "parcel-refresh-test",
        "layers": [],
        "parcel_inventory": {
            "release_revision": 100,
        },
    }
    changed = {
        **base,
        "parcel_inventory": {
            **base["parcel_inventory"],
            "release_revision": 101,
        },
    }
    assert parcel_refresh_fingerprint(base) != parcel_refresh_fingerprint(changed)


def test_set_based_parcel_refresh_sql_compiles() -> None:
    evidence_id = uuid.uuid4()
    sql = str(
        constraint_metric_rows_statement(
            uuid.uuid4(),
            uuid.uuid4(),
            "parcel-v1",
            evidence_id=evidence_id,
            state_code="TX",
            county_fips="48157",
        ).compile(dialect=postgresql.dialect())
    )
    assert "ST_Intersection" in sql
    assert "ST_UnaryUnion" in sql
    assert "GROUP BY parcel_snapshot.id" in sql
    assert "JOIN spatial_feature" in sql
    assert "coalesce" in sql.lower()
    assert "evidence_id" in sql

    percent_sql = str(
        constraint_metric_rows_statement(
            uuid.uuid4(),
            uuid.uuid4(),
            "parcel-v1",
            "percent",
            state_code="TX",
            county_fips="48157",
        ).compile(dialect=postgresql.dialect())
    )
    assert "nullif(parcel_snapshot.gis_acres" in percent_sql
    assert "least" in percent_sql

    nearest_sql = str(
        nearest_metric_rows_statement(
            uuid.uuid4(),
            uuid.uuid4(),
            "parcel-v1",
            state_code="TX",
            county_fips="48157",
        ).compile(dialect=postgresql.dialect())
    )
    assert "LATERAL" in nearest_sql
    assert "ORDER BY ST_Distance" in nearest_sql
    assert "geography" in nearest_sql.lower()
    assert "<->" in nearest_sql
    assert "nearest_candidates" in nearest_sql
    assert "LIMIT" in nearest_sql


def test_intersection_contributions_are_bounded_and_record_specific() -> None:
    sql = str(
        metric_contribution_rows_statement(
            uuid.uuid4(),
            uuid.uuid4(),
            "parcel-v1",
            "overlap_percent",
            state_code="TX",
            county_fips="48157",
        ).compile(dialect=postgresql.dialect())
    )
    assert "spatial_feature.source_record_id" in sql
    assert "row_number() OVER" in sql
    assert "count(*) OVER" in sql
    assert "ranked_metric_contributors.ordinal" in sql
    assert "ST_Intersects" in sql


@pytest.mark.asyncio
async def test_refresh_evidence_cleanup_deletes_only_unreferenced_prior_ids() -> None:
    session = AsyncMock()
    protected = uuid.uuid4()

    await _delete_unreferenced_refresh_evidence(
        session,
        version="parcel-v1",
        state_code="TX",
        county_fips="48157",
        protected_evidence_ids={protected},
    )

    statement = session.execute.await_args.args[0]
    compiled = statement.compile(dialect=postgresql.dialect())
    sql = str(compiled)
    assert "DELETE FROM evidence" in sql
    assert "evidence.subject_type" in sql
    scalar_params = {value for value in compiled.params.values() if isinstance(value, str)}
    assert {"calculation_version", "state_code", "county_fips"} <= scalar_params
    assert "parcel_metric.evidence_id = evidence.id" in sql
    assert "site_metric.evidence_id = evidence.id" in sql
    assert "parcel_relationship.evidence_id = evidence.id" in sql
    assert "evidence.id NOT IN" in sql
    assert [protected] in compiled.params.values()
    assert len(compiled.params) < 20


def test_nearest_contribution_uses_same_knn_shortlist_and_exact_distance() -> None:
    sql = str(
        metric_contribution_rows_statement(
            uuid.uuid4(),
            uuid.uuid4(),
            "parcel-v1",
            "nearest_distance",
            state_code="TX",
            county_fips="48157",
        ).compile(dialect=postgresql.dialect())
    )
    assert "contribution_candidates" in sql
    assert "spatial_feature.source_record_id" in sql
    assert "<->" in sql
    assert "ORDER BY ST_Distance" in sql
    assert "contributing_feature.source_record_id" in sql


def test_derived_constraint_union_has_bounded_contributing_lineage() -> None:
    sql = str(
        derived_metric_contribution_rows_statement(
            [uuid.uuid4(), uuid.uuid4()],
            uuid.uuid4(),
            "parcel-v1",
            state_code="TX",
            county_fips="48157",
        ).compile(dialect=postgresql.dialect())
    )
    assert "spatial_feature.layer_id IN" in sql
    assert "spatial_feature.source_record_id" in sql
    assert "ST_Intersects" in sql
    assert "row_number() OVER" in sql
    assert "ranked_derived_contributors.ordinal" in sql


@pytest.mark.asyncio
async def test_nearest_context_refresh_executes_prepared_rows_without_unbound_value() -> None:
    layer, _ = _layer(key="arterial", metric_key="arterial_distance_miles", category="road")
    layer.configuration["aggregation"] = "nearest_distance"
    definition = MagicMock(spec=MetricDefinition)
    definition.id = uuid.uuid4()
    session = AsyncMock()

    await _refresh_context_layer(
        session,
        layer,
        {"state_code": "TX"},
        definition,
        "parcel-screen-v2.1",
        uuid.uuid4(),
        "TX",
        "48157",
    )

    statement = session.execute.await_args.args[0]
    sql = str(statement.compile(dialect=postgresql.dialect()))
    assert "nearest_candidates" in sql
    assert "ST_Distance" in sql


def test_screener_provenance_uses_actual_mixed_artifact_contributors() -> None:
    contribution_one = MagicMock(spec=ParcelMetricContribution)
    contribution_one.total_contributors = 3
    contribution_two = MagicMock(spec=ParcelMetricContribution)
    contribution_two.total_contributors = 3
    record_one = MagicMock(spec=SourceRecord)
    record_one.id = uuid.uuid4()
    record_two = MagicMock(spec=SourceRecord)
    record_two.id = uuid.uuid4()
    artifact_one = MagicMock(spec=SourceArtifact)
    artifact_one.id = uuid.uuid4()
    artifact_one.checksum_sha256 = "a" * 64
    artifact_two = MagicMock(spec=SourceArtifact)
    artifact_two.id = uuid.uuid4()
    artifact_two.checksum_sha256 = "b" * 64

    result = repository._metric_contribution_provenance(
        [
            (contribution_one, record_one, artifact_one),
            (contribution_two, record_two, artifact_two),
        ],
        ["not-the-contributing-release"],
    )

    assert result["source_record_ids"] == [record_one.id, record_two.id]
    assert result["source_artifact_ids"] == [artifact_one.id, artifact_two.id]
    assert result["artifact_checksums"] == ["a" * 64, "b" * 64]
    assert result["contributing_record_count"] == 3
    assert result["contributing_records_truncated"] is True


def test_screener_nearest_provenance_cites_only_selected_record() -> None:
    contribution = MagicMock(spec=ParcelMetricContribution)
    contribution.total_contributors = 1
    record = MagicMock(spec=SourceRecord)
    record.id = uuid.uuid4()
    artifact = MagicMock(spec=SourceArtifact)
    artifact.id = uuid.uuid4()
    artifact.checksum_sha256 = "c" * 64

    result = repository._metric_contribution_provenance(
        [(contribution, record, artifact)], ["wrong-release"]
    )

    assert result["source_record_ids"] == [record.id]
    assert result["source_artifact_ids"] == [artifact.id]
    assert result["artifact_checksums"] == ["c" * 64]
    assert result["contributing_record_count"] == 1
    assert result["contributing_records_truncated"] is False


def test_screener_provenance_expands_artifact_bundle_without_duplicate_record_ids() -> None:
    contribution = MagicMock(spec=ParcelMetricContribution)
    contribution.total_contributors = 1
    record = MagicMock(spec=SourceRecord)
    record.id = uuid.uuid4()
    geometry_artifact = MagicMock(spec=SourceArtifact)
    geometry_artifact.id = uuid.uuid4()
    geometry_artifact.checksum_sha256 = "g" * 64
    attribute_artifact = MagicMock(spec=SourceArtifact)
    attribute_artifact.id = uuid.uuid4()
    attribute_artifact.checksum_sha256 = "a" * 64

    result = repository._metric_contribution_provenance(
        [
            (contribution, record, geometry_artifact),
            (contribution, record, attribute_artifact),
        ],
        [],
    )

    assert result["source_record_ids"] == [record.id]
    assert result["source_artifact_ids"] == [geometry_artifact.id, attribute_artifact.id]
    assert result["artifact_checksums"] == ["g" * 64, "a" * 64]
    assert result["contributing_record_count"] == 1
    assert result["contributing_records_truncated"] is False


@pytest.mark.asyncio
async def test_unimproved_proxy_persists_snapshot_evidence_and_contribution() -> None:
    definition = MagicMock(spec=MetricDefinition)
    definition.id = uuid.uuid4()
    session = AsyncMock()
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(
            "landlens_v2.enrichment.parcel_refresh._definition",
            AsyncMock(return_value=definition),
        )
        await _refresh_unimproved_proxy(session, "parcel-screen-test", "TX", "48157")

    sql = "\n".join(
        str(call.args[0].compile(dialect=postgresql.dialect()))
        for call in session.execute.await_args_list
    )
    assert "jsonb_build_object" in sql
    assert "parcel_snapshot.source_record_id" in sql
    assert "INSERT INTO evidence" in sql
    assert "INSERT INTO parcel_metric_contribution" in sql
    assert "evidence_id" in sql
    parcel_metric_insert = next(
        str(call.args[0].compile(dialect=postgresql.dialect()))
        for call in session.execute.await_args_list
        if "INSERT INTO parcel_metric (" in str(call.args[0].compile(dialect=postgresql.dialect()))
    )
    assert "INSERT INTO parcel_metric (id, parcel_snapshot_id" in parcel_metric_insert
    assert "SELECT gen_random_uuid() AS id" in parcel_metric_insert
    evidence_insert = next(
        str(call.args[0].compile(dialect=postgresql.dialect()))
        for call in session.execute.await_args_list
        if "INSERT INTO evidence (" in str(call.args[0].compile(dialect=postgresql.dialect()))
    )
    assert "INSERT INTO evidence (id, subject_type" in evidence_insert
    assert "SELECT gen_random_uuid() AS gen_random_uuid_1" in evidence_insert


def test_bulk_uuid_primary_key_insert_selects_are_centralized_on_database_ids() -> None:
    source = Path(parcel_refresh_module.__file__).read_text()
    # ParcelMetric is the only UUID-PK target with several bulk call sites; all
    # of them must route through the single per-row database UUID builder.
    assert source.count("insert(ParcelMetric).from_select(") == 1
    assert 'func.gen_random_uuid().label("id")' in source
    assert "literal(uuid.uuid4())" not in source


@pytest.mark.asyncio
async def test_layer_metric_evidence_carries_source_checksum_and_method() -> None:
    layer, dataset = _layer(key="floodway", metric_key="floodway_percent", category="constraint")
    layer.evidence_class = "authoritative"
    layer.effective_date = date(2026, 1, 1)
    dataset.key = "fema_nfhl"
    dataset.name = "FEMA NFHL"
    dataset.source_url = "https://example.gov/fema"
    dataset.limitations = "Screening only"
    artifact = MagicMock(spec=SourceArtifact)
    artifact.id = uuid.uuid4()
    artifact.checksum_sha256 = "a" * 64
    artifacts = MagicMock()
    artifacts.__iter__.return_value = iter([artifact])
    session = AsyncMock()
    session.add = MagicMock()
    session.scalars.return_value = artifacts
    definition = MagicMock(spec=MetricDefinition)
    definition.id = uuid.uuid4()

    evidence = await _layer_metric_evidence(
        session, layer, dataset, definition, "parcel-screen-v2.1", "TX", "48157"
    )

    assert evidence.source_artifact_id == artifact.id
    assert evidence.details["dataset_key"] == "fema_nfhl"
    assert evidence.details["artifact_checksums"] == ["a" * 64]
    assert evidence.details["method"] == "overlap_percent"
    evidence_sql = str(session.scalars.await_args.args[0].compile(dialect=postgresql.dialect()))
    assert "spatial_feature.geometry &&" not in evidence_sql
    assert "JOIN spatial_layer_artifact" in evidence_sql
    assert "spatial_layer_artifact.layer_id" in evidence_sql
    assert "JOIN spatial_feature" not in evidence_sql


@pytest.mark.asyncio
async def test_nearest_layer_evidence_cites_complete_layer_artifact_inventory() -> None:
    layer, dataset = _layer(key="roads", metric_key="arterial_distance", category="road")
    layer.configuration["aggregation"] = "nearest_distance"
    layer.evidence_class = "confirmed"
    layer.effective_date = date(2026, 1, 1)
    dataset.key = "roads"
    dataset.name = "Road centerlines"
    dataset.source_url = "https://example.gov/roads"
    dataset.limitations = "Screening only"
    artifact = MagicMock(spec=SourceArtifact)
    artifact.id = uuid.uuid4()
    artifact.checksum_sha256 = "b" * 64
    session = AsyncMock()
    session.add = MagicMock()
    session.scalars.return_value = [artifact]
    definition = MagicMock(spec=MetricDefinition)
    definition.id = uuid.uuid4()

    evidence = await _layer_metric_evidence(
        session, layer, dataset, definition, "parcel-screen-v2.1", "TX", "48157"
    )

    evidence_sql = str(session.scalars.await_args.args[0].compile(dialect=postgresql.dialect()))
    assert "spatial_feature.geometry &&" not in evidence_sql
    assert "JOIN spatial_layer_artifact" in evidence_sql
    assert evidence.details["artifact_checksums"] == ["b" * 64]


@pytest.mark.asyncio
async def test_derived_constraint_evidence_excludes_context_layers() -> None:
    constraint = _layer(key="floodway", metric_key="floodway_percent", category="constraint")
    context = _layer(key="roads", metric_key="arterial_distance_miles", category="road")
    definition = MagicMock(spec=MetricDefinition)
    definition.id = uuid.uuid4()
    definition.key = "unique_constraint_percent"
    constraint_evidence = MagicMock(spec=Evidence)
    constraint_evidence.id = uuid.uuid4()
    constraint_evidence.details = {"artifact_checksums": ["a" * 64]}
    context_evidence = MagicMock(spec=Evidence)
    context_evidence.id = uuid.uuid4()
    context_evidence.details = {"artifact_checksums": ["b" * 64]}
    constraint[0].effective_date = date(2026, 1, 1)
    context[0].effective_date = date(2026, 1, 1)
    constraint[1].key = "fema"
    context[1].key = "roads"
    session = AsyncMock()
    session.add = MagicMock()

    evidence = await _derived_metric_evidence(
        session,
        definition,
        [constraint],
        {"floodway": constraint_evidence, "roads": context_evidence},
        "parcel-screen-v2.1",
        "constraint union",
        "TX",
        "48157",
    )

    assert [item["layer_key"] for item in evidence.details["inputs"]] == ["floodway"]
    assert evidence.details["artifact_checksums"] == ["a" * 64]


@pytest.mark.asyncio
async def test_layer_evidence_does_not_claim_one_artifact_for_mixed_release() -> None:
    layer, dataset = _layer(key="floodway", metric_key="floodway_percent", category="constraint")
    layer.evidence_class = "authoritative"
    layer.effective_date = date(2026, 1, 1)
    dataset.key = "fema_nfhl"
    dataset.name = "FEMA NFHL"
    dataset.source_url = "https://example.gov/fema"
    dataset.limitations = "Screening only"
    artifacts = []
    for checksum in ("a" * 64, "b" * 64):
        artifact = MagicMock(spec=SourceArtifact)
        artifact.id = uuid.uuid4()
        artifact.checksum_sha256 = checksum
        artifacts.append(artifact)
    session = AsyncMock()
    session.add = MagicMock()
    session.scalars.return_value = artifacts
    definition = MagicMock(spec=MetricDefinition)
    definition.id = uuid.uuid4()

    evidence = await _layer_metric_evidence(
        session, layer, dataset, definition, "parcel-screen-v2.1", "TX", "48157"
    )

    assert evidence.source_artifact_id is None
    assert evidence.details["lineage_scope"] == "layer_artifact_set"


@pytest.mark.asyncio
async def test_enrichment_rejects_stale_pinned_parcel_snapshot() -> None:
    site = MagicMock(spec=Site)
    site.id = uuid.uuid4()
    site.version = 4
    site.intended_use = "residential"
    session = AsyncMock()
    session.scalar.side_effect = [site, 1, 1]

    with pytest.raises(ConflictError, match="snapshots are stale"):
        await enrichment_repository._enrich_site(
            session,
            uuid.uuid4(),
            site.id,
            EnrichmentRequest(expected_site_version=4),
            "analyst@example.com",
        )


def test_stale_membership_guard_includes_retired_parcel_with_null_current_snapshot() -> None:
    sql = str(
        enrichment_repository.stale_site_membership_statement(uuid.uuid4()).compile(
            dialect=postgresql.dialect()
        )
    )
    assert "included_snapshot_id IS DISTINCT FROM parcel.current_snapshot_id" in sql


def test_cross_partition_evidence_keeps_one_traceable_parent() -> None:
    evidence = Evidence(
        id=uuid.uuid4(),
        subject_type="site_snapshot",
        subject_id=uuid.uuid4(),
        fact_type="floodway_percent",
        evidence_class="authoritative",
        observed_at=datetime.now(UTC),
        effective_date=date(2026, 2, 1),
        confidence=Decimal(1),
        details={
            "aggregation_scope": "metric_key_partitions",
            "partitions": [{"layer_key": "county-a"}],
            "contributing_records": [{"source_record_id": "record-a"}],
            "contributing_record_count": 1,
            "contributing_records_truncated": False,
        },
    )

    enrichment_repository._merge_partition_evidence(
        evidence,
        {"layer_key": "county-b"},
        [{"source_record_id": "record-b"}],
        1,
        Decimal(1),
        date(2026, 1, 1),
    )

    assert evidence.details["partitions"] == [
        {"layer_key": "county-a"},
        {"layer_key": "county-b"},
    ]
    assert evidence.details["contributing_records"] == [
        {"source_record_id": "record-a"},
        {"source_record_id": "record-b"},
    ]
    assert evidence.details["contributing_record_count"] == 2
    assert evidence.effective_date == date(2026, 1, 1)
    metric = MagicMock()
    metric.id = uuid.uuid4()
    metric.evidence_id = evidence.id
    metric.calculation_version = "residential-v2.1"
    trace = enrichment_repository._component_trace(
        "physical_constraints",
        MagicMock(gross_gis_acres=10, mapped_unique_constraint_acres=2),
        {"unique_constraint_acres": metric},
        {"unique_constraint_acres": evidence},
        (),
    )
    constraint_trace = next(
        item for item in trace if item.get("input_key") == "unique_constraint_acres"
    )
    assert constraint_trace["evidence_id"] == str(evidence.id)
    assert len(constraint_trace["evidence_details"]["partitions"]) == 2


def test_site_refresh_route_and_freshness_fields_are_in_openapi() -> None:
    schema = create_app().openapi()
    path = "/api/v2/workspaces/{workspace_id}/sites/{site_id}/parcels/refresh-current"
    assert path in schema["paths"]
    properties = schema["components"]["schemas"]["SiteRead"]["properties"]
    assert "has_stale_parcel_snapshots" in properties
    assert "stale_parcel_ids" in properties


def test_screener_openapi_exposes_record_and_artifact_lineage() -> None:
    properties = create_app().openapi()["components"]["schemas"]["ParcelScreenerMetric"][
        "properties"
    ]
    assert {
        "source_record_ids",
        "source_artifact_ids",
        "artifact_checksums",
        "contributing_record_count",
        "contributing_records_truncated",
    } <= properties.keys()


def test_screener_sql_pins_one_calculation_version() -> None:
    sql = str(
        repository.parcel_screener_statement(
            state_code="TX",
            county_fips=None,
            min_acres=None,
            max_acres=None,
            min_unconstrained_acres=None,
            max_constraint_percent=None,
            min_completeness=None,
            calculation_version="parcel-screen-v9",
        ).compile(dialect=postgresql.dialect())
    )
    assert sql.count("calculation_version") >= 3
    assert sql.count("metric_definition") >= 3
    assert sql.count("LEFT OUTER JOIN") >= 3


def test_screener_keeps_core_evidence_unknown_until_it_is_materialized() -> None:
    sql = str(
        repository.parcel_screener_statement(
            state_code="TX",
            county_fips="48157",
            min_acres=Decimal("50"),
            max_acres=Decimal("500"),
            min_unconstrained_acres=None,
            max_constraint_percent=None,
            min_completeness=None,
            calculation_version="parcel-screen-v2.1",
        ).compile(dialect=postgresql.dialect())
    )
    assert "LEFT OUTER JOIN" in sql
    assert "parcel_snapshot.gis_acres >=" in sql
    assert "unconstrained_metric.numeric_value >=" not in sql

    zero_completeness_sql = str(
        repository.parcel_screener_statement(
            state_code="TX",
            county_fips="48157",
            min_acres=None,
            max_acres=None,
            min_unconstrained_acres=None,
            max_constraint_percent=None,
            min_completeness=Decimal("0"),
            calculation_version="parcel-screen-v2.1",
        ).compile(dialect=postgresql.dialect())
    )
    assert "completeness_metric.numeric_value >=" not in zero_completeness_sql


def test_screener_availability_requires_materialized_current_metrics() -> None:
    sql = str(
        repository.screener_metric_availability_statement(
            {"floodway_percent"},
            calculation_version="parcel-screen-v2.1",
            state_code="TX",
            county_fips="48157",
        ).compile(dialect=postgresql.dialect())
    )
    assert "JOIN parcel_metric" in sql
    assert "parcel.current_snapshot_id = parcel_snapshot.id" in sql
    assert "parcel.state_code" in sql


def test_screener_metric_hydration_excludes_retired_or_site_only_definitions() -> None:
    sql = str(
        repository.screener_published_metrics_statement(
            [uuid.uuid4()],
            {"mapped_unconstrained_acres"},
            calculation_version="parcel-screen-v2.1",
        ).compile(dialect=postgresql.dialect())
    )
    assert "metric_definition.active IS true" in sql
    assert "metric_definition.subject_level IN" in sql


@pytest.mark.asyncio
async def test_screener_requires_county_before_any_database_work() -> None:
    session = AsyncMock()
    with pytest.raises(ValidationError, match="County is required"):
        await repository.screen_parcels(
            session,
            state_code="TX",
            county_fips=None,
            min_acres=None,
            max_acres=None,
            min_unconstrained_acres=None,
            max_constraint_percent=None,
            min_completeness=None,
            metric_filters=None,
            calculation_version="parcel-screen-v2.1",
            limit=1,
            offset=0,
        )
    session.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_screener_requires_state_before_any_database_work() -> None:
    session = AsyncMock()
    with pytest.raises(ValidationError, match="State is required"):
        await repository.screen_parcels(
            session,
            state_code=None,
            county_fips="48157",
            min_acres=None,
            max_acres=None,
            min_unconstrained_acres=None,
            max_constraint_percent=None,
            min_completeness=None,
            metric_filters=None,
            calculation_version="parcel-screen-v2.1",
            limit=1,
            offset=0,
        )
    session.scalar.assert_not_awaited()


def test_site_memberships_preserve_assembly_order() -> None:
    sql = str(repository.site_parcels_statement(uuid.uuid4()).compile(dialect=postgresql.dialect()))
    assert "ORDER BY site_parcel.inclusion_order, site_parcel.parcel_id" in sql
    assert "DISTINCT ON" not in sql


def test_vector_tile_sql_is_bounded_and_uses_postgis_mvt() -> None:
    sql = str(
        repository.parcel_tile_statement(
            z=12, x=1000, y=1500, state_code="TX", county_fips="48157"
        ).compile(dialect=postgresql.dialect())
    )
    assert "ST_TileEnvelope" in sql
    assert "ST_AsMVTGeom" in sql
    assert "ST_AsMVT" in sql
    assert "ST_SimplifyPreserveTopology" in sql
    assert "LIMIT" in sql
    assert "CAST(parcel.id AS VARCHAR)" in sql
    assert "parcel_snapshot.geometry && ST_Transform(bounds.geometry" in sql
    assert "ST_Intersects(parcel_snapshot.geometry, ST_Transform(bounds.geometry" in sql


@pytest.mark.asyncio
async def test_vector_tile_api_content_type(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(repository, "parcel_tile", AsyncMock(return_value=b"mvt"))
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/api/v2/tiles/parcels/12/1000/1500.mvt")
    assert response.status_code == 200
    assert response.content == b"mvt"
    assert response.headers["content-type"] == "application/vnd.mapbox-vector-tile"


@pytest.mark.asyncio
async def test_vector_tile_zoom_is_guarded() -> None:
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/api/v2/tiles/parcels/5/1/1.mvt")
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_screener_rejects_filter_without_precomputed_metric(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scalar_result = MagicMock()
    scalar_result.__iter__.return_value = iter([])
    session = AsyncMock()
    active_layers = MagicMock()
    active_layers.all.return_value = []
    session.execute.return_value = active_layers
    from landlens_v2.enrichment.parcel_refresh import parcel_refresh_fingerprint

    manifest = {
        "code_version": "landlens-v2-parcel-refresh-2026-08-13.4",
        "scope": {"state_code": "TX", "county_fips": "48157"},
        "parcel_inventory": {
            "release_revision": 0,
            "last_ingestion_job_id": None,
            "published_at": None,
        },
        "layers": [],
    }
    monkeypatch.setattr(
        "landlens_v2.enrichment.parcel_refresh.parcel_refresh_manifest",
        AsyncMock(return_value=manifest),
    )
    refresh_job = MagicMock(spec=ParcelMetricRefreshJob)
    refresh_job.input_manifest = manifest
    refresh_job.input_fingerprint = parcel_refresh_fingerprint(manifest)
    session.scalar.return_value = refresh_job
    session.scalars.return_value = scalar_result
    with pytest.raises(Exception, match="lack active precomputed metrics"):
        await repository.screen_parcels(
            session,
            state_code="TX",
            county_fips="48157",
            min_acres=None,
            max_acres=None,
            min_unconstrained_acres=None,
            max_constraint_percent=None,
            min_completeness=None,
            metric_filters={"floodway_percent": ("max", Decimal("5"))},
            calculation_version="parcel-screen-v2.1",
            limit=50,
            offset=0,
        )


@pytest.mark.asyncio
async def test_screener_rejects_refresh_after_current_snapshot_inventory_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from landlens_v2.enrichment.parcel_refresh import parcel_refresh_fingerprint

    previous = {
        "code_version": "parcel-refresh-test",
        "scope": {"state_code": "TX", "county_fips": "48157"},
        "layers": [],
        "parcel_inventory": {
            "release_revision": 100,
        },
    }
    current = {
        **previous,
        "parcel_inventory": {
            **previous["parcel_inventory"],
            "release_revision": 101,
        },
    }
    active_layers = MagicMock()
    active_layers.all.return_value = []
    session = AsyncMock()
    session.execute.return_value = active_layers
    refresh_job = MagicMock(spec=ParcelMetricRefreshJob)
    refresh_job.input_manifest = previous
    refresh_job.input_fingerprint = parcel_refresh_fingerprint(previous)
    session.scalar.return_value = refresh_job
    monkeypatch.setattr(
        "landlens_v2.enrichment.parcel_refresh.parcel_refresh_manifest",
        AsyncMock(return_value=current),
    )

    with pytest.raises(ValidationError, match="metrics are stale"):
        await repository.screen_parcels(
            session,
            state_code="TX",
            county_fips="48157",
            min_acres=None,
            max_acres=None,
            min_unconstrained_acres=None,
            max_constraint_percent=None,
            min_completeness=None,
            metric_filters=None,
            calculation_version="parcel-screen-v2.1",
            limit=50,
            offset=0,
        )
    latest_job_sql = str(
        session.scalar.await_args_list[0]
        .args[0]
        .compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    )
    assert "parcel_metric_refresh_job.input_manifest" in latest_job_sql
    assert "county_fips" in latest_job_sql
    assert "48157" in latest_job_sql


@pytest.mark.asyncio
async def test_enrichment_holds_spatial_then_parcel_inventory_barriers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    async def spatial_lock(_session, *, shared):
        assert shared is True
        calls.append("spatial")

    async def parcel_locks(_session, site_id):
        assert isinstance(site_id, uuid.UUID)
        calls.append("parcel")
        return (("TX", "48157"), ("TX", "48201"))

    monkeypatch.setattr(enrichment_repository, "require_workspace_access", AsyncMock())
    monkeypatch.setattr(enrichment_repository, "acquire_analysis_layer_lock", spatial_lock)
    monkeypatch.setattr(
        enrichment_repository,
        "_acquire_site_parcel_inventory_locks",
        parcel_locks,
    )
    monkeypatch.setattr(
        enrichment_repository,
        "_enrich_site",
        AsyncMock(return_value=MagicMock(spec=EnrichmentResponse)),
    )
    await enrichment_repository.enrich_site(
        AsyncMock(),
        uuid.uuid4(),
        uuid.uuid4(),
        EnrichmentRequest(expected_site_version=1),
        "analyst@example.com",
    )
    assert calls == ["spatial", "parcel"]


def test_site_scope_discovery_is_distinct_and_deterministically_ordered() -> None:
    sql = str(
        enrichment_repository.site_parcel_scopes_statement(uuid.uuid4()).compile(
            dialect=postgresql.dialect()
        )
    )
    assert "JOIN site_parcel" in sql
    assert "SELECT DISTINCT parcel.state_code, parcel.county_fips" in sql
    assert "ORDER BY parcel.state_code, parcel.county_fips" in sql


@pytest.mark.asyncio
async def test_latest_enrichment_locks_member_scopes_before_manifest_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    site = MagicMock(spec=Site)
    site.version = 3
    job = MagicMock(spec=AnalysisJob)
    job.score_profile_key = "residential-greenfield"
    job.calculation_version = "residential-v2.1"
    job.input_fingerprint = "stable"
    session = AsyncMock()
    session.scalar.side_effect = [site, job]

    async def spatial_lock(_session, *, shared):
        assert shared is True
        events.append("spatial")

    async def parcel_locks(_session, site_id):
        assert isinstance(site_id, uuid.UUID)
        events.append("parcel")
        return (("TX", "48157"), ("TX", "48201"))

    async def manifest(_session, _site_id, _profile, _version):
        events.append("manifest")
        return {"stable": True}

    expected = MagicMock(spec=EnrichmentResponse)
    monkeypatch.setattr(enrichment_repository, "require_workspace_access", AsyncMock())
    monkeypatch.setattr(enrichment_repository, "acquire_analysis_layer_lock", spatial_lock)
    monkeypatch.setattr(
        enrichment_repository,
        "_acquire_site_parcel_inventory_locks",
        parcel_locks,
    )
    monkeypatch.setattr(enrichment_repository, "_analysis_input_manifest", manifest)
    monkeypatch.setattr(enrichment_repository, "_manifest_fingerprint", lambda _value: "stable")
    monkeypatch.setattr(
        enrichment_repository,
        "_job_response",
        MagicMock(return_value=expected),
    )

    result = await enrichment_repository.latest_enrichment(
        session,
        uuid.uuid4(),
        uuid.uuid4(),
        "viewer@example.com",
    )

    assert result is expected
    assert events == ["spatial", "parcel", "manifest"]


@pytest.mark.asyncio
async def test_enrichment_routes_require_authentication() -> None:
    transport = httpx.ASGITransport(app=create_app())
    workspace, site = uuid.uuid4(), uuid.uuid4()
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            f"/api/v2/workspaces/{workspace}/sites/{site}/enrich",
            json={"expected_site_version": 1},
        )
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_enrichment_api_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        auth,
        "get_settings",
        lambda: Settings(trusted_identity_header="x-trusted-subject"),
    )
    job = uuid.uuid4()
    snapshot = uuid.uuid4()
    response_value = EnrichmentResponse(
        job=job,
        job_id=job,
        status="succeeded",
        site_snapshot_id=snapshot,
        site_version=2,
        current_site_version=2,
        is_current_site_version=True,
        is_current_inputs=True,
        calculation_version="residential-v2.1",
        summary={
            "parcel_count": 2,
            "gross_gis_acres": "100",
            "data_completeness": "0.75",
            "is_full_site_analysis": True,
        },
    )
    monkeypatch.setattr(
        enrichment_repository, "enrich_site", AsyncMock(return_value=response_value)
    )
    workspace, site = uuid.uuid4(), uuid.uuid4()
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            f"/api/v2/workspaces/{workspace}/sites/{site}/enrich",
            headers={"x-trusted-subject": "auth0|user"},
            json={"expected_site_version": 2, "score_profile_key": "residential-greenfield"},
        )
    assert response.status_code == 201
    assert response.json()["job"] == str(job)
    assert response.json()["job_id"] == str(job)
    assert response.json()["summary"]["is_full_site_analysis"] is True


def test_openapi_exposes_analysis_and_tile_contracts() -> None:
    paths = create_app().openapi()["paths"]
    assert "/api/v2/parcels/screener" in paths
    assert "/api/v2/tiles/parcels/{z}/{x}/{y}.mvt" in paths
    assert "/api/v2/workspaces/{workspace_id}/sites/{site_id}/enrich" in paths
    assert "/api/v2/workspaces/{workspace_id}/sites/{site_id}/enrichment/latest" in paths


def test_analysis_models_and_migration_exist() -> None:
    assert {"spatial_layer", "spatial_feature", "analysis_job"} <= set(Base.metadata.tables)
