from __future__ import annotations

import hashlib
import json
from datetime import UTC, date, datetime

import pytest

from landlens_v2.ingestion.adapters import load_county_adapter
from landlens_v2.ingestion.pipeline import IngestionPipeline, IngestionRequest
from landlens_v2.ingestion.source_contracts import (
    SourceContractError,
    build_operator_assertion,
    validate_feature_contract,
    validate_manifest_artifact,
    validate_source_manifest,
)
from landlens_v2.ingestion.source_manifest_cli import main as assert_source_main
from landlens_v2.ingestion.sources import describe_artifact
from landlens_v2.ingestion.spatial_config import load_spatial_layer_adapter
from landlens_v2.ingestion.spatial_pipeline import (
    SpatialLayerIngestionPipeline,
    SpatialLayerIngestionRequest,
)

from .conftest import FIXTURES, ROOT
from .test_spatial_layer import MemorySpatialRepository

FEMA_SFHA = ROOT / "config" / "spatial_layers" / "fema_nfhl_fort_bend_sfha.json"
FORT_BEND = ROOT / "config" / "county_adapters" / "fort_bend_tx.json"


@pytest.mark.parametrize("value", [None, "", "   "])
def test_fort_bend_certified_contract_rejects_blank_required_facts(value):
    adapter = load_county_adapter(FORT_BEND)
    properties = {field: "1" for field in adapter.source_contract.required_fields}
    properties["Total_Valu"] = value

    with pytest.raises(SourceContractError, match="blank required source-contract fields"):
        validate_feature_contract(
            adapter.source_contract,
            properties=properties,
            geometry_4326=None,
            geometry_type="Polygon",
            sequence=1,
        )


@pytest.mark.parametrize("value", ["NOT_AVAILABLE", "NaN", "Infinity"])
def test_fort_bend_certified_contract_rejects_invalid_required_numeric_facts(value):
    adapter = load_county_adapter(FORT_BEND)
    properties = {field: "1" for field in adapter.source_contract.required_fields}
    properties["Total_Valu"] = value

    with pytest.raises(SourceContractError, match="invalid numeric source-contract fields"):
        validate_feature_contract(
            adapter.source_contract,
            properties=properties,
            geometry_4326=None,
            geometry_type="Polygon",
            sequence=1,
        )


def test_fort_bend_certified_contract_rejects_negative_required_numeric_facts():
    adapter = load_county_adapter(FORT_BEND)
    properties = {field: "1" for field in adapter.source_contract.required_fields}
    properties["Land_Value"] = "-1"

    with pytest.raises(SourceContractError, match="negative source-contract fields"):
        validate_feature_contract(
            adapter.source_contract,
            properties=properties,
            geometry_4326=None,
            geometry_type="Polygon",
            sequence=1,
        )


def _fema_source(path, *, sfha="T", coordinates=None):
    geometry = coordinates or [
        [-95.79, 29.59],
        [-95.78, 29.59],
        [-95.78, 29.60],
        [-95.79, 29.59],
    ]
    path.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {
                            "FLD_AR_ID": "A-1",
                            "DFIRM_ID": "48157C",
                            "FLD_ZONE": "AE",
                            "ZONE_SUBTY": None,
                            "SFHA_TF": sfha,
                            "SOURCE_CIT": "TEST",
                        },
                        "geometry": {"type": "Polygon", "coordinates": [[*geometry]]},
                    }
                ],
            }
        )
    )


def _arcgis_manifest(
    path, adapter, *, layer_url=None, source_url=None, where=None, checksum=None, day=None
):
    contract = adapter.source_contract
    path.with_suffix(f"{path.suffix}.manifest.json").write_text(
        json.dumps(
            {
                "artifact": {"sha256": checksum or hashlib.sha256(path.read_bytes()).hexdigest()},
                "acquisition": {
                    "layer_url": layer_url or contract.arcgis_layer_url,
                    "source_url": source_url or contract.source_urls[0],
                    "effective_date": (day or date(2026, 1, 1)).isoformat(),
                    "where": where or contract.arcgis_where,
                    "out_fields": list(contract.required_fields),
                    "output_crs": "EPSG:4326",
                    "expected_geometry_types": list(contract.expected_geometry_types),
                },
                "arcgis": {
                    "complete": True,
                    "feature_count": 1,
                    "expected_object_id_count": 1,
                    "initial_object_id_count": 1,
                    "final_object_id_count": 1,
                    "initial_inventory_sha256": "a" * 64,
                    "final_inventory_sha256": "a" * 64,
                    "initial_edit_timestamp": None,
                    "final_edit_timestamp": None,
                },
            }
        )
    )


@pytest.mark.asyncio
async def test_shipped_fema_contract_accepts_exact_manifest_and_records(tmp_path):
    adapter = load_spatial_layer_adapter(FEMA_SFHA)
    source = tmp_path / "sfha.geojson"
    _fema_source(source)
    _arcgis_manifest(source, adapter)
    repository = MemorySpatialRepository()

    report = await SpatialLayerIngestionPipeline(adapter, repository).run(
        SpatialLayerIngestionRequest(path=source, effective_date=date(2026, 1, 1))
    )

    assert report.counts["accepted"] == 1
    assert set(repository.features) == {"A-1"}


def test_assert_source_augments_arcgis_manifest_with_independent_coverage_review(
    tmp_path, monkeypatch
):
    adapter = load_spatial_layer_adapter(FEMA_SFHA)
    source = tmp_path / "sfha.geojson"
    _fema_source(source)
    _arcgis_manifest(source, adapter)
    original = json.loads(source.with_suffix(".geojson.manifest.json").read_text())
    monkeypatch.setattr(
        "sys.argv",
        [
            "landlens-assert-source",
            "--adapter",
            str(FEMA_SFHA),
            "--adapter-type",
            "spatial",
            "--artifact",
            str(source),
            "--effective-date",
            "2026-01-01",
            "--expected-feature-count",
            "1",
            "--asserted-by",
            "test-reviewer",
            "--basis",
            "Official ArcGIS release and predicate reviewed.",
            "--coverage-complete-reviewed",
            "--coverage-basis",
            "Full declared Fort Bend layer coverage independently reviewed.",
        ],
    )

    assert_source_main()

    augmented = json.loads(source.with_suffix(".geojson.manifest.json").read_text())
    assert augmented["acquisition"] == original["acquisition"]
    assert augmented["arcgis"] == original["arcgis"]
    coverage = augmented["landlens_source_assertion"]["coverage_verification"]
    assert coverage["complete"] is True
    assert coverage["independently_verified"] is True
    assert coverage["coverage"] == adapter.coverage
    validated = validate_source_manifest(
        source,
        adapter_key=adapter.adapter_key,
        adapter_version=adapter.adapter_version,
        contract=adapter.source_contract,
        source_uri=adapter.source_url,
        coverage=adapter.coverage,
        coverage_complete=True,
        effective_date=date(2026, 1, 1),
    )
    assert validated.expected_feature_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("manifest_change", "message"),
    [
        ({"where": "DFIRM_ID='48157C'"}, "where predicate"),
        (
            {"layer_url": "https://hazards.fema.gov/arcgis/rest/services/public/NFHL/MapServer/27"},
            "layer URL",
        ),
        ({"checksum": "0" * 64}, "checksum"),
        ({"day": date(2025, 1, 1)}, "effective date"),
        (
            {
                "source_url": "https://hazards.fema.gov/arcgis/rest/services/public/NFHL/MapServer/27"
            },
            "source URL",
        ),
    ],
)
async def test_shipped_fema_contract_rejects_wrong_manifest_before_writes(
    tmp_path, manifest_change, message
):
    adapter = load_spatial_layer_adapter(FEMA_SFHA)
    source = tmp_path / "sfha.geojson"
    _fema_source(source)
    _arcgis_manifest(source, adapter, **manifest_change)
    repository = MemorySpatialRepository()

    with pytest.raises(SourceContractError, match=message):
        await SpatialLayerIngestionPipeline(adapter, repository).run(
            SpatialLayerIngestionRequest(path=source, effective_date=date(2026, 1, 1))
        )

    assert not repository.features
    assert not repository.jobs


@pytest.mark.asyncio
async def test_shipped_fema_contract_rejects_wrong_predicate_record_before_writes(tmp_path):
    adapter = load_spatial_layer_adapter(FEMA_SFHA)
    source = tmp_path / "unfiltered.geojson"
    _fema_source(source, sfha="F")
    _arcgis_manifest(source, adapter)
    repository = MemorySpatialRepository()

    with pytest.raises(SourceContractError, match="violates source predicate"):
        await SpatialLayerIngestionPipeline(adapter, repository).run(
            SpatialLayerIngestionRequest(path=source, effective_date=date(2026, 1, 1))
        )

    assert not repository.features


def test_checksum_bound_artifact_replacement_after_preflight_is_rejected(tmp_path):
    adapter = load_spatial_layer_adapter(FEMA_SFHA)
    source = tmp_path / "sfha.geojson"
    _fema_source(source)
    _arcgis_manifest(source, adapter)
    manifest = validate_source_manifest(
        source,
        adapter_key=adapter.adapter_key,
        adapter_version=adapter.adapter_version,
        contract=adapter.source_contract,
        source_uri=adapter.source_url,
        coverage=adapter.coverage,
        coverage_complete=False,
        effective_date=date(2026, 1, 1),
    )
    described = describe_artifact(
        source,
        effective_date=date(2026, 1, 1),
        role="test",
        source_uri=adapter.source_url,
    )
    source.write_text(source.read_text() + " ")

    with pytest.raises(SourceContractError, match="changed after"):
        validate_manifest_artifact(manifest, source, described.sha256)


@pytest.mark.asyncio
async def test_shipped_fema_contract_rejects_geometry_outside_county_before_writes(tmp_path):
    adapter = load_spatial_layer_adapter(FEMA_SFHA)
    source = tmp_path / "wrong-county.geojson"
    _fema_source(
        source,
        coordinates=[
            [-96.80, 32.70],
            [-96.79, 32.70],
            [-96.79, 32.71],
            [-96.80, 32.70],
        ],
    )
    _arcgis_manifest(source, adapter)
    repository = MemorySpatialRepository()

    with pytest.raises(SourceContractError, match="outside the declared 48157"):
        await SpatialLayerIngestionPipeline(adapter, repository).run(
            SpatialLayerIngestionRequest(path=source, effective_date=date(2026, 1, 1))
        )

    assert not repository.features


@pytest.mark.asyncio
async def test_shipped_county_contract_binds_checksum_date_and_geography_before_writes(
    tmp_path, memory_repository
):
    adapter = load_county_adapter(FORT_BEND)
    source = tmp_path / "parcels.geojson"
    source.write_bytes((FIXTURES / "fort_bend_parcels.geojson").read_bytes())
    assertion = build_operator_assertion(
        adapter_key=adapter.adapter_key,
        adapter_version=adapter.adapter_version,
        contract=adapter.source_contract,
        expected_feature_count=2,
        asserted_by="test-reviewer",
        basis="Official download and Fort Bend envelope reviewed.",
        asserted_at=datetime(2026, 1, 1, tzinfo=UTC),
        effective_date=date(2025, 1, 1),
    )
    source.with_suffix(".geojson.manifest.json").write_text(
        json.dumps(
            {
                "artifact": {"sha256": hashlib.sha256(source.read_bytes()).hexdigest()},
                "landlens_source_assertion": assertion,
            }
        )
    )

    with pytest.raises(SourceContractError, match="effective date"):
        await IngestionPipeline(adapter, memory_repository).run(
            IngestionRequest(geometry_path=source, effective_date=date(2026, 1, 1))
        )

    assert not memory_repository.parcels


@pytest.mark.asyncio
async def test_shipped_county_contract_rejects_wrong_county_geometry_before_writes(
    tmp_path, memory_repository
):
    adapter = load_county_adapter(FORT_BEND)
    payload = json.loads((FIXTURES / "fort_bend_parcels.geojson").read_text())
    payload["features"] = payload["features"][:1]
    payload["features"][0]["properties"].update(
        {
            "Property_N": "0010020000001",
            "Land_Size1": 0.1972,
            "Total_Valu": 208500,
            "Land_Value": 29900,
            "Improvemen": 178600,
        }
    )
    payload["features"][0]["geometry"]["coordinates"] = [
        [[-96.80, 32.70], [-96.79, 32.70], [-96.79, 32.71], [-96.80, 32.70]]
    ]
    source = tmp_path / "wrong-county.geojson"
    source.write_text(json.dumps(payload))
    assertion = build_operator_assertion(
        adapter_key=adapter.adapter_key,
        adapter_version=adapter.adapter_version,
        contract=adapter.source_contract,
        expected_feature_count=1,
        asserted_by="test-reviewer",
        basis="Official download and Fort Bend envelope reviewed.",
        asserted_at=datetime(2026, 1, 1, tzinfo=UTC),
        effective_date=date(2026, 1, 1),
    )
    source.with_suffix(".geojson.manifest.json").write_text(
        json.dumps(
            {
                "artifact": {"sha256": hashlib.sha256(source.read_bytes()).hexdigest()},
                "landlens_source_assertion": assertion,
            }
        )
    )

    with pytest.raises(SourceContractError, match="outside the declared 48157"):
        await IngestionPipeline(adapter, memory_repository).run(
            IngestionRequest(geometry_path=source, effective_date=date(2026, 1, 1))
        )

    assert not memory_repository.parcels


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "missing_field",
    ["Property_N", "Land_Size1", "Total_Valu", "Land_Value", "Improvemen"],
)
async def test_fort_bend_certified_contract_rejects_each_missing_fact_before_writes(
    tmp_path, memory_repository, missing_field
):
    adapter = load_county_adapter(FORT_BEND)
    properties = {
        "PropertyNumber": "5910-04-022-0700-907",
        "Property_N": "5910-04-022-0700-907",
        "Land_Size1": 0.1972,
        "Total_Valu": 208500,
        "Land_Value": 29900,
        "Improvemen": 178600,
    }
    properties.pop(missing_field)
    source = tmp_path / f"missing-{missing_field}.geojson"
    source.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": properties,
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [
                                [
                                    [-95.79, 29.59],
                                    [-95.78, 29.59],
                                    [-95.78, 29.60],
                                    [-95.79, 29.59],
                                ]
                            ],
                        },
                    }
                ],
            }
        )
    )
    assertion = build_operator_assertion(
        adapter_key=adapter.adapter_key,
        adapter_version=adapter.adapter_version,
        contract=adapter.source_contract,
        expected_feature_count=1,
        asserted_by="test-reviewer",
        basis="Official certified release and Fort Bend envelope reviewed.",
        asserted_at=datetime(2026, 7, 9, tzinfo=UTC),
        effective_date=date(2026, 7, 9),
    )
    source.with_suffix(".geojson.manifest.json").write_text(
        json.dumps(
            {
                "artifact": {"sha256": hashlib.sha256(source.read_bytes()).hexdigest()},
                "landlens_source_assertion": assertion,
            }
        )
    )

    with pytest.raises(
        SourceContractError, match=rf"missing source-contract fields: {missing_field}"
    ):
        await IngestionPipeline(adapter, memory_repository).run(
            IngestionRequest(geometry_path=source, effective_date=date(2026, 7, 9))
        )

    assert not memory_repository.parcels
