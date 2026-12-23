from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4
from zipfile import ZipFile

import pytest

from landlens_v2.ingestion.source_contracts import SourceContractError, build_operator_assertion
from landlens_v2.ingestion.sources import SourceReadError, validate_complete_acquisition_artifact
from landlens_v2.ingestion.spatial_config import (
    SpatialLayerConfigurationError,
    load_spatial_layer_adapter,
)
from landlens_v2.ingestion.spatial_geometry import SpatialGeometryError, normalize_spatial_geometry
from landlens_v2.ingestion.spatial_pipeline import (
    SpatialLayerIngestionFailed,
    SpatialLayerIngestionPipeline,
    SpatialLayerIngestionRequest,
)
from landlens_v2.ingestion.spatial_repository import (
    SpatialFeatureWrite,
    SpatialFeatureWriteResult,
    SpatialLayerRepository,
    SqlAlchemySpatialLayerRepository,
    _exclude_retained_source_keys,
    validate_spatial_layer_identity,
    validate_spatial_layer_publication,
)

from .conftest import FIXTURES

ADAPTER = FIXTURES / "spatial_layer_adapter.json"
SOURCE = FIXTURES / "spatial_layer.geojson"
SHIPPED_SPATIAL_ADAPTERS = FIXTURES.parents[2] / "config" / "spatial_layers"


def strict_adapter(tmp_path, *, coverage_complete=False):
    raw = json.loads(ADAPTER.read_text())
    raw["coverage_complete"] = coverage_complete
    if coverage_complete:
        raw["coverage"] = {
            "country": "US",
            "state_codes": ["TX"],
            "county_fips": ["48157"],
        }
    raw["source_contract"] = {
        "manifest_required": True,
        "manifest_kinds": ["operator_asserted_official_download"],
        "source_urls": [raw["source_url"]],
        "required_fields": ["feature_id", "class_code"],
        "record_equalities": {},
        "expected_geometry_types": ["polygon"],
        "geography": {
            "country": "US",
            "state_code": "TX",
            "county_fips": "48157",
            "wgs84_bounds": [-96.13, 29.29, -95.49, 29.84],
            "tolerance_degrees": 0.02,
        },
    }
    config = tmp_path / "strict-spatial.json"
    config.write_text(json.dumps(raw))
    return load_spatial_layer_adapter(config)


def write_complete_manifest(
    path,
    feature_count,
    adapter=None,
    effective_date=None,
    *,
    coverage_reviewed=True,
):
    payload = {
        "artifact": {"sha256": hashlib.sha256(path.read_bytes()).hexdigest()},
        "arcgis": {
            "complete": True,
            "feature_count": feature_count,
            "expected_object_id_count": feature_count,
        },
    }
    if adapter is not None:
        payload.pop("arcgis")
        payload["landlens_source_assertion"] = build_operator_assertion(
            adapter_key=adapter.adapter_key,
            adapter_version=adapter.adapter_version,
            contract=adapter.source_contract,
            expected_feature_count=feature_count,
            asserted_by="test-reviewer",
            basis="Test fixture source and county envelope reviewed.",
            asserted_at=datetime(2026, 1, 1, tzinfo=UTC),
            effective_date=effective_date,
            coverage=adapter.coverage if coverage_reviewed else None,
            coverage_complete_reviewed=coverage_reviewed,
            coverage_basis=(
                "Entire declared layer coverage independently reviewed."
                if coverage_reviewed
                else None
            ),
        )
    path.with_suffix(f"{path.suffix}.manifest.json").write_text(json.dumps(payload))


def test_complete_manifest_binds_adjacent_zip_and_inner_observed_count(tmp_path):
    archive = tmp_path / "complete.zip"
    with ZipFile(archive, "w") as handle:
        handle.writestr("layer.geojson", SOURCE.read_text())
    write_complete_manifest(archive, 2)

    validate_complete_acquisition_artifact(archive, observed_count=2)


def test_complete_manifest_rejects_boolean_feature_count(tmp_path):
    source = tmp_path / "complete.geojson"
    source.write_text(SOURCE.read_text())
    write_complete_manifest(source, 2)
    manifest_path = source.with_suffix(".geojson.manifest.json")
    manifest = json.loads(manifest_path.read_text())
    manifest["arcgis"]["feature_count"] = True
    manifest_path.write_text(json.dumps(manifest))

    with pytest.raises(SourceReadError, match="count"):
        validate_complete_acquisition_artifact(source, observed_count=2)


def test_large_spatial_reconciliation_uses_one_array_parameter():
    from sqlalchemy import delete
    from sqlalchemy.dialects import postgresql

    from landlens_v2.db.models import SpatialFeature

    retained = {f"feature-{index:05d}" for index in range(40_001)}
    statement = _exclude_retained_source_keys(delete(SpatialFeature), retained)
    compiled = statement.compile(dialect=postgresql.dialect())

    assert "!= all(" in str(compiled).lower()
    assert set(compiled.params) == {"retained_source_keys"}
    assert len(compiled.params["retained_source_keys"]) == 40_001


def test_empty_spatial_reconciliation_has_no_array_parameter():
    from sqlalchemy import delete
    from sqlalchemy.dialects import postgresql

    from landlens_v2.db.models import SpatialFeature

    compiled = _exclude_retained_source_keys(delete(SpatialFeature), set()).compile(
        dialect=postgresql.dialect()
    )

    assert "retained_source_keys" not in compiled.params


class MemorySpatialRepository(SpatialLayerRepository):
    def __init__(self):
        self.dataset_id = uuid4()
        self.layer_id = uuid4()
        self.artifacts = {}
        self.features = {}
        self.jobs = {}
        self.rollbacks = 0
        self.layer_exists = False
        self.layer_effective_date = None
        self.layer_configuration = None
        self._transaction_snapshot = None

    async def register_dataset(self, adapter):
        self.adapter = adapter
        return self.dataset_id

    async def register_artifact(self, dataset_id, artifact):
        self.artifacts.setdefault(artifact.sha256, uuid4())
        return self.artifacts[artifact.sha256]

    async def start_job(self, dataset_id, artifact_id, parameters):
        self._transaction_snapshot = (
            self.layer_exists,
            self.layer_effective_date,
            deepcopy(self.layer_configuration),
            deepcopy(self.features),
        )
        job_id = uuid4()
        self.jobs[job_id] = {"status": "running", "parameters": parameters}
        return job_id

    async def upsert_layer(self, dataset_id, adapter, effective_date, *, complete_snapshot):
        validate_spatial_layer_publication(
            layer_exists=self.layer_exists,
            current_effective_date=self.layer_effective_date,
            incoming_effective_date=effective_date,
            complete_snapshot=complete_snapshot,
        )
        self.layer_exists = True
        self.layer_effective_date = effective_date
        self.layer_configuration = adapter.layer_configuration()
        return self.layer_id

    async def upsert_feature(
        self,
        *,
        dataset_id,
        artifact_id,
        artifact_bundle_fingerprint,
        job_id,
        layer_id,
        feature,
    ):
        assert len(artifact_bundle_fingerprint) == 64
        fingerprint = (feature.geometry_wkb_4326, tuple(sorted(feature.attributes.items())))
        prior = self.features.get(feature.source_key)
        created = prior is None
        updated = prior is not None and prior != fingerprint
        self.features[feature.source_key] = fingerprint
        assert "owner_name" not in feature.attributes
        assert "mail_addr" not in feature.attributes
        return SpatialFeatureWriteResult(created=created, updated=updated)

    async def finish_job(self, job_id, *, status, seen, loaded, rejected, errors):
        self.jobs[job_id].update(
            status=status, seen=seen, loaded=loaded, rejected=rejected, errors=errors
        )
        self._transaction_snapshot = None

    async def remove_missing_features(self, *, layer_id, retained_source_keys):
        missing = set(self.features).difference(retained_source_keys)
        for source_key in missing:
            del self.features[source_key]
        return len(missing)

    async def rollback(self):
        self.rollbacks += 1
        if self._transaction_snapshot is not None:
            (
                self.layer_exists,
                self.layer_effective_date,
                self.layer_configuration,
                self.features,
            ) = self._transaction_snapshot
            self._transaction_snapshot = None

    async def record_failed_job(self, *, adapter, artifact, parameters, seen, rejected, errors):
        for job in reversed(self.jobs.values()):
            if job["status"] == "running":
                job.update(status="failed", seen=seen, loaded=0, rejected=rejected, errors=errors)
                return


@pytest.mark.asyncio
async def test_sql_spatial_source_record_binds_artifact_bundle_fingerprint():
    from landlens_v2.db.models import SourceRecord, SourceRecordArtifact

    class Session:
        def __init__(self):
            self.scalar_values = [None, None]
            self.added = []

        async def scalar(self, _statement):
            return self.scalar_values.pop(0)

        def add(self, value):
            self.added.append(value)

        async def flush(self):
            return None

    session = Session()
    repository = SqlAlchemySpatialLayerRepository(session)
    bundle_fingerprint = "d" * 64

    result = await repository.upsert_feature(
        dataset_id=uuid4(),
        artifact_id=uuid4(),
        artifact_bundle_fingerprint=bundle_fingerprint,
        job_id=uuid4(),
        layer_id=uuid4(),
        feature=SpatialFeatureWrite(
            source_key="feature-1",
            geometry_wkb_4326=b"\x01",
            attributes={"class_code": "A"},
            source_crs="EPSG:4326",
            geometry_type="MultiPolygon",
            repaired=False,
        ),
    )

    source_record = next(value for value in session.added if isinstance(value, SourceRecord))
    lineage = next(value for value in session.added if isinstance(value, SourceRecordArtifact))
    assert source_record.bundle_fingerprint == bundle_fingerprint
    assert lineage.source_record_id == source_record.id
    assert lineage.artifact_id == source_record.artifact_id
    assert lineage.role == "geometry"
    assert lineage.contributed_fields == ["geometry", "class_code"]
    assert result.created is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("incoming_date", "complete_snapshot", "message"),
    [
        (date(2025, 12, 31), False, "predates the current layer date"),
        (date(2025, 12, 31), True, "predates the current layer date"),
        (date(2026, 2, 1), False, "date-advancing partial"),
    ],
)
async def test_sql_layer_publication_rejects_stale_or_advancing_partial_dates(
    incoming_date, complete_snapshot, message
):
    adapter = load_spatial_layer_adapter(ADAPTER)
    dataset_id = uuid4()
    current = SimpleNamespace(
        id=uuid4(),
        dataset_id=dataset_id,
        category=adapter.category,
        metric_key=adapter.metric_key,
        is_constraint=adapter.is_constraint,
        expected_for_residential=adapter.expected_for_residential,
        evidence_class=adapter.evidence_class,
        configuration=adapter.layer_configuration(),
        effective_date=date(2026, 1, 1),
    )

    class Session:
        async def scalar(self, _statement):
            return current

        def add(self, _value):
            raise AssertionError("existing layer must not be replaced")

        async def flush(self):
            raise AssertionError("rejected layer must not be flushed")

    repository = SqlAlchemySpatialLayerRepository(Session())

    with pytest.raises(ValueError, match=message):
        await repository.upsert_layer(
            dataset_id,
            adapter,
            incoming_date,
            complete_snapshot=complete_snapshot,
        )

    assert current.effective_date == date(2026, 1, 1)


@pytest.mark.asyncio
async def test_sql_complete_layer_publication_can_advance_effective_date():
    adapter = load_spatial_layer_adapter(ADAPTER)
    dataset_id = uuid4()
    current = SimpleNamespace(
        id=uuid4(),
        dataset_id=dataset_id,
        category=adapter.category,
        metric_key=adapter.metric_key,
        is_constraint=adapter.is_constraint,
        expected_for_residential=adapter.expected_for_residential,
        evidence_class=adapter.evidence_class,
        configuration=adapter.layer_configuration(),
        effective_date=date(2026, 1, 1),
    )

    class Session:
        flushed = False

        async def scalar(self, _statement):
            return current

        def add(self, _value):
            raise AssertionError("existing layer must not be replaced")

        async def flush(self):
            self.flushed = True

    session = Session()
    repository = SqlAlchemySpatialLayerRepository(session)

    layer_id = await repository.upsert_layer(
        dataset_id,
        adapter,
        date(2026, 2, 1),
        complete_snapshot=True,
    )

    assert layer_id == current.id
    assert current.effective_date == date(2026, 2, 1)
    assert current.updated_at.tzinfo is not None
    assert session.flushed is True


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        (lambda layer: setattr(layer, "dataset_id", uuid4()), "dataset_id"),
        (lambda layer: setattr(layer, "metric_key", "different_metric"), "metric_key"),
        (
            lambda layer: layer.configuration.update({"source_key_fields": ["different_key"]}),
            "configuration.source_key_fields",
        ),
    ],
)
def test_spatial_layer_key_cannot_change_semantic_identity(mutation, message):
    adapter = load_spatial_layer_adapter(ADAPTER)
    dataset_id = uuid4()
    layer = SimpleNamespace(
        dataset_id=dataset_id,
        category=adapter.category,
        metric_key=adapter.metric_key,
        is_constraint=adapter.is_constraint,
        expected_for_residential=adapter.expected_for_residential,
        evidence_class=adapter.evidence_class,
        configuration=deepcopy(adapter.layer_configuration()),
    )
    mutation(layer)

    with pytest.raises(ValueError, match=message):
        validate_spatial_layer_identity(layer, dataset_id=dataset_id, adapter=adapter)


@pytest.mark.asyncio
async def test_sql_same_date_partial_rejects_cross_dataset_layer_key_reuse():
    adapter = load_spatial_layer_adapter(ADAPTER)
    original_dataset_id = uuid4()
    layer = SimpleNamespace(
        id=uuid4(),
        dataset_id=original_dataset_id,
        category=adapter.category,
        metric_key=adapter.metric_key,
        is_constraint=adapter.is_constraint,
        expected_for_residential=adapter.expected_for_residential,
        evidence_class=adapter.evidence_class,
        configuration=deepcopy(adapter.layer_configuration()),
        effective_date=date(2026, 1, 1),
    )

    class Session:
        flushed = False

        async def scalar(self, _statement):
            return layer

        def add(self, _value):
            raise AssertionError("existing layer must not be replaced")

        async def flush(self):
            self.flushed = True

    session = Session()

    with pytest.raises(ValueError, match="dataset_id"):
        await SqlAlchemySpatialLayerRepository(session).upsert_layer(
            uuid4(),
            adapter,
            date(2026, 1, 1),
            complete_snapshot=False,
        )

    assert layer.dataset_id == original_dataset_id
    assert session.flushed is False


@pytest.mark.asyncio
async def test_pipeline_repairs_filters_reconciles_and_reruns_idempotently(tmp_path):
    repository = MemorySpatialRepository()
    pipeline = SpatialLayerIngestionPipeline(load_spatial_layer_adapter(ADAPTER), repository)
    request = SpatialLayerIngestionRequest(
        path=SOURCE,
        effective_date=date(2026, 1, 1),
        maximum_rejection_rate=0,
    )

    first = await pipeline.run(request)
    second = await pipeline.run(request)
    output = tmp_path / "report.json"
    second.write_json(output)

    assert first.counts["created"] == 2
    assert first.counts["repaired_geometries"] == 1
    assert second.counts["created"] == 0
    assert second.counts["updated"] == 0
    assert second.counts["unchanged"] == 2
    assert len(repository.artifacts) == 1
    assert len(repository.features) == 2
    assert repository.layer_effective_date == date(2026, 1, 1)
    assert json.loads(output.read_text())["artifact_sha256"] == second.artifact_sha256
    assert repository.layer_configuration["evidence_domain"] == "physical_constraints"
    assert repository.layer_configuration["freshness_days"] == 365
    assert repository.layer_configuration["coverage_complete"] is False


def test_config_rejects_sensitive_fields_and_invalid_threshold(tmp_path):
    raw = json.loads(ADAPTER.read_text())
    raw["retained_fields"].append("owner_name")
    path = tmp_path / "sensitive.json"
    path.write_text(json.dumps(raw))
    with pytest.raises(SpatialLayerConfigurationError, match="owner and mailing"):
        load_spatial_layer_adapter(path)

    raw = json.loads(ADAPTER.read_text())
    raw["constraint_threshold"] = None
    path = tmp_path / "threshold.json"
    path.write_text(json.dumps(raw))
    with pytest.raises(SpatialLayerConfigurationError, match="require constraint_threshold"):
        load_spatial_layer_adapter(path)


def test_every_shipped_spatial_adapter_satisfies_runtime_contract():
    paths = sorted(
        path
        for path in SHIPPED_SPATIAL_ADAPTERS.glob("*.json")
        if path.name != "adapter.schema.json"
    )

    assert {path.stem for path in paths} == {
        "fema_nfhl_fort_bend_floodway",
        "fema_nfhl_fort_bend_sfha",
        "usfws_nwi_fort_bend_wetlands",
    }
    adapters = [load_spatial_layer_adapter(path) for path in paths]
    assert all(
        adapter.coverage == {"country": "US", "state_codes": ["TX"], "county_fips": ["48157"]}
        for adapter in adapters
    )
    assert all(adapter.coverage_complete is False for adapter in adapters)
    assert {adapter.metric_key for adapter in adapters} == {
        "floodplain_percent",
        "floodway_percent",
        "wetlands_percent",
    }


@pytest.mark.parametrize(
    "coverage",
    [
        {
            "country": "US",
            "state_codes": ["TX"],
            "county_fips": ["48157", "48201"],
        },
        {
            "country": "US",
            "state_codes": ["TX", "LA"],
            "county_fips": ["48157"],
        },
        {
            "country": "US",
            "state": "LA",
            "state_codes": ["TX"],
            "county_fips": ["48157"],
        },
        {"country": "US", "state_codes": ["TX"]},
    ],
)
def test_complete_coverage_cannot_exceed_single_contract_geography(tmp_path, coverage):
    raw = json.loads(ADAPTER.read_text())
    raw["coverage"] = coverage
    raw["coverage_complete"] = True
    raw["source_contract"] = {
        "manifest_required": True,
        "manifest_kinds": ["operator_asserted_official_download"],
        "source_urls": [raw["source_url"]],
        "required_fields": ["feature_id", "class_code"],
        "record_equalities": {},
        "expected_geometry_types": ["polygon"],
        "geography": {
            "country": "US",
            "state_code": "TX",
            "county_fips": "48157",
            "wgs84_bounds": [-96.13, 29.29, -95.49, 29.84],
            "tolerance_degrees": 0.02,
        },
    }
    path = tmp_path / "unsafe-complete-scope.json"
    path.write_text(json.dumps(raw))

    with pytest.raises(
        SpatialLayerConfigurationError,
        match="scope must equal.*single state/county geography",
    ):
        load_spatial_layer_adapter(path)


def test_complete_coverage_accepts_exact_single_contract_geography(tmp_path):
    adapter = strict_adapter(tmp_path, coverage_complete=True)

    assert adapter.coverage_complete is True


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"output_crs": "EPSG:3857"}, "output_crs must be EPSG:4326"),
        (
            {"source_url": "https://user:secret@example.gov/data"},
            "embedded credentials",
        ),
        ({"value_field": "not_retained"}, "value_field must appear"),
        ({"aggregation": "invented"}, "aggregation is not supported"),
        ({"coverage": {"country": "CA"}}, "coverage.country must be US"),
        (
            {"coverage": {"country": "US", "unvalidated_scope": True}},
            "unsupported keys",
        ),
        ({"coverage_complete": "yes"}, "coverage_complete must be boolean"),
        ({"coverage_complete": True}, "requires a strict manifest-bound source_contract"),
        ({"is_constraint": "false"}, "is_constraint must be boolean"),
        (
            {"category": "road", "is_constraint": True},
            "if and only if",
        ),
        ({"aggregation": "value", "value_field": None}, "requires value_field"),
        ({"aggregation": "nearest_distance"}, "constraint layers require overlap_percent"),
        ({"unit": "acres"}, "constraint overlap unit must be percent"),
        (
            {
                "constraint_threshold": {
                    "operator": "contains",
                    "reject_at_or_above_percent": 20,
                }
            },
            "operator must be intersects",
        ),
        (
            {
                "constraint_threshold": {
                    "operator": "intersects",
                    "reject_at_or_above_percent": 101,
                }
            },
            "between 0 and 100",
        ),
        ({"unexpected_typo": True}, "unsupported keys"),
    ],
)
def test_config_enforces_storage_and_metric_contract(tmp_path, change, message):
    raw = {**json.loads(ADAPTER.read_text()), **change}
    path = tmp_path / "invalid-contract.json"
    path.write_text(json.dumps(raw))

    with pytest.raises(ValueError, match=message):
        load_spatial_layer_adapter(path)


def test_invalid_crs_and_disallowed_geometry_are_rejected():
    adapter = load_spatial_layer_adapter(ADAPTER)
    point = {"type": "Point", "coordinates": [-95.8, 29.6]}
    with pytest.raises(SpatialGeometryError, match="not allowed"):
        normalize_spatial_geometry(point, source_crs="EPSG:4326", adapter=adapter)
    polygon = {
        "type": "Polygon",
        "coordinates": [[[-95.8, 29.6], [-95.7, 29.6], [-95.7, 29.7], [-95.8, 29.6]]],
    }
    with pytest.raises(SpatialGeometryError, match="transformation failed"):
        normalize_spatial_geometry(polygon, source_crs="EPSG:NOT_REAL", adapter=adapter)


@pytest.mark.asyncio
async def test_invalid_geometry_exceeding_threshold_fails_job(tmp_path):
    source = tmp_path / "invalid.geojson"
    source.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"feature_id": "bad", "class_code": "X"},
                        "geometry": None,
                    }
                ],
            }
        )
    )
    repository = MemorySpatialRepository()
    pipeline = SpatialLayerIngestionPipeline(load_spatial_layer_adapter(ADAPTER), repository)

    with pytest.raises(SpatialLayerIngestionFailed, match="rejection rate") as error:
        await pipeline.run(
            SpatialLayerIngestionRequest(path=source, effective_date=date(2026, 1, 1))
        )

    assert repository.rollbacks == 1
    assert next(reversed(repository.jobs.values()))["status"] == "failed"
    assert error.value.report.status == "failed"


@pytest.mark.asyncio
async def test_complete_new_snapshot_removes_missing_features(tmp_path):
    repository = MemorySpatialRepository()
    pipeline = SpatialLayerIngestionPipeline(load_spatial_layer_adapter(ADAPTER), repository)
    await pipeline.run(SpatialLayerIngestionRequest(path=SOURCE, effective_date=date(2026, 1, 1)))
    one = json.loads(SOURCE.read_text())
    one["features"] = one["features"][:1]
    new_source = tmp_path / "new.geojson"
    new_source.write_text(json.dumps(one))
    adapter = strict_adapter(tmp_path)
    write_complete_manifest(new_source, 1, adapter, date(2026, 2, 1))

    report = await SpatialLayerIngestionPipeline(adapter, repository).run(
        SpatialLayerIngestionRequest(
            path=new_source,
            effective_date=date(2026, 2, 1),
            complete_snapshot=True,
        )
    )

    assert report.counts["removed"] == 1
    assert set(repository.features) == {"C-1"}
    assert repository.layer_effective_date == date(2026, 2, 1)


@pytest.mark.asyncio
async def test_subset_inventory_without_coverage_review_cannot_remove_features(tmp_path):
    repository = MemorySpatialRepository()
    await SpatialLayerIngestionPipeline(load_spatial_layer_adapter(ADAPTER), repository).run(
        SpatialLayerIngestionRequest(path=SOURCE, effective_date=date(2026, 1, 1))
    )
    prior_features = deepcopy(repository.features)
    prior_jobs = len(repository.jobs)
    subset_payload = json.loads(SOURCE.read_text())
    subset_payload["features"] = subset_payload["features"][:1]
    subset = tmp_path / "complete-layer-subset-without-coverage.geojson"
    subset.write_text(json.dumps(subset_payload))
    adapter = strict_adapter(tmp_path)
    write_complete_manifest(
        subset,
        1,
        adapter,
        date(2026, 2, 1),
        coverage_reviewed=False,
    )

    with pytest.raises(
        SourceContractError,
        match="manifest-bound independent coverage assertion",
    ):
        await SpatialLayerIngestionPipeline(adapter, repository).run(
            SpatialLayerIngestionRequest(
                path=subset,
                effective_date=date(2026, 2, 1),
                complete_snapshot=True,
            )
        )

    assert repository.features == prior_features
    assert repository.layer_effective_date == date(2026, 1, 1)
    assert len(repository.jobs) == prior_jobs


@pytest.mark.asyncio
async def test_same_date_partial_snapshot_retains_features_missing_from_artifact(tmp_path):
    repository = MemorySpatialRepository()
    pipeline = SpatialLayerIngestionPipeline(load_spatial_layer_adapter(ADAPTER), repository)
    await pipeline.run(SpatialLayerIngestionRequest(path=SOURCE, effective_date=date(2026, 1, 1)))
    one = json.loads(SOURCE.read_text())
    one["features"] = one["features"][:1]
    partial = tmp_path / "partial.geojson"
    partial.write_text(json.dumps(one))

    report = await pipeline.run(
        SpatialLayerIngestionRequest(path=partial, effective_date=date(2026, 1, 1))
    )

    assert report.counts["removed"] == 0
    assert set(repository.features) == {"C-1", "C-2"}
    assert repository.layer_effective_date == date(2026, 1, 1)


@pytest.mark.asyncio
async def test_advancing_partial_snapshot_cannot_relabel_retained_features(tmp_path):
    repository = MemorySpatialRepository()
    pipeline = SpatialLayerIngestionPipeline(load_spatial_layer_adapter(ADAPTER), repository)
    await pipeline.run(SpatialLayerIngestionRequest(path=SOURCE, effective_date=date(2026, 1, 1)))
    prior_features = deepcopy(repository.features)
    one = json.loads(SOURCE.read_text())
    one["features"] = one["features"][:1]
    partial = tmp_path / "advancing-partial.geojson"
    partial.write_text(json.dumps(one))

    with pytest.raises(SpatialLayerIngestionFailed, match="date-advancing partial"):
        await pipeline.run(
            SpatialLayerIngestionRequest(path=partial, effective_date=date(2026, 2, 1))
        )

    assert repository.features == prior_features
    assert repository.layer_effective_date == date(2026, 1, 1)


@pytest.mark.asyncio
async def test_out_of_order_complete_snapshot_cannot_regress_current_layer(tmp_path):
    repository = MemorySpatialRepository()
    adapter = strict_adapter(tmp_path)
    current = tmp_path / "current.geojson"
    current.write_text(SOURCE.read_text())
    write_complete_manifest(current, 2, adapter, date(2026, 2, 1))
    pipeline = SpatialLayerIngestionPipeline(adapter, repository)
    await pipeline.run(
        SpatialLayerIngestionRequest(
            path=current,
            effective_date=date(2026, 2, 1),
            complete_snapshot=True,
        )
    )
    prior_features = deepcopy(repository.features)
    stale_payload = json.loads(SOURCE.read_text())
    stale_payload["features"][0]["properties"]["class_code"] = "STALE"
    stale = tmp_path / "stale.geojson"
    stale.write_text(json.dumps(stale_payload))
    write_complete_manifest(stale, 2, adapter, date(2026, 1, 1))

    with pytest.raises(SpatialLayerIngestionFailed, match="predates the current layer date"):
        await pipeline.run(
            SpatialLayerIngestionRequest(
                path=stale,
                effective_date=date(2026, 1, 1),
                complete_snapshot=True,
            )
        )

    assert repository.features == prior_features
    assert repository.layer_effective_date == date(2026, 2, 1)


@pytest.mark.asyncio
async def test_complete_snapshot_with_rejection_cannot_remove_prior_feature(tmp_path):
    repository = MemorySpatialRepository()
    pipeline = SpatialLayerIngestionPipeline(load_spatial_layer_adapter(ADAPTER), repository)
    await pipeline.run(SpatialLayerIngestionRequest(path=SOURCE, effective_date=date(2026, 1, 1)))
    replacement = json.loads(SOURCE.read_text())
    replacement["features"] = [
        replacement["features"][0],
        {
            "type": "Feature",
            "properties": {"feature_id": "C-2", "class_code": "bad"},
            "geometry": None,
        },
    ]
    invalid = tmp_path / "invalid-complete.geojson"
    invalid.write_text(json.dumps(replacement))
    adapter = strict_adapter(tmp_path)
    write_complete_manifest(invalid, 2, adapter, date(2026, 2, 1))

    with pytest.raises(ValueError, match="geometry is null"):
        await SpatialLayerIngestionPipeline(adapter, repository).run(
            SpatialLayerIngestionRequest(
                path=invalid,
                effective_date=date(2026, 2, 1),
                maximum_rejection_rate=Decimal("0.5"),
                complete_snapshot=True,
            )
        )

    assert set(repository.features) == {"C-1", "C-2"}


@pytest.mark.asyncio
async def test_complete_spatial_snapshot_requires_matching_nonempty_manifest(tmp_path):
    repository = MemorySpatialRepository()
    pipeline = SpatialLayerIngestionPipeline(strict_adapter(tmp_path), repository)
    empty = tmp_path / "empty.geojson"
    empty.write_text(json.dumps({"type": "FeatureCollection", "features": []}))

    with pytest.raises(RuntimeError, match="manifest"):
        await pipeline.run(
            SpatialLayerIngestionRequest(
                path=empty,
                effective_date=date(2026, 1, 1),
                complete_snapshot=True,
            )
        )

    assert not repository.features


@pytest.mark.asyncio
async def test_spatial_pipeline_inherits_safe_archive_handling(tmp_path):
    archive = tmp_path / "hostile.zip"
    with ZipFile(archive, "w") as handle:
        handle.writestr("../escape.geojson", SOURCE.read_text())
    pipeline = SpatialLayerIngestionPipeline(
        load_spatial_layer_adapter(ADAPTER), MemorySpatialRepository()
    )

    with pytest.raises(SpatialLayerIngestionFailed, match="unsafe ZIP") as error:
        await pipeline.run(
            SpatialLayerIngestionRequest(path=archive, effective_date=date(2026, 1, 1))
        )
    assert isinstance(error.value.__cause__, SourceReadError)
    assert error.value.report.status == "failed"
    assert "unsafe ZIP" in error.value.report.rejections[-1]["reason"]
