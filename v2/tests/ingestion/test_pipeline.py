import json
from datetime import date

import pytest

from landlens_v2.ingestion.adapters import load_county_adapter
from landlens_v2.ingestion.pipeline import IngestionPipeline, IngestionRequest

from .conftest import ADAPTER, FIXTURES


@pytest.mark.asyncio
async def test_pipeline_joins_attributes_and_emits_reconciliation(memory_repository, tmp_path):
    pipeline = IngestionPipeline(load_county_adapter(ADAPTER), memory_repository)

    report = await pipeline.run(
        IngestionRequest(
            geometry_path=FIXTURES / "fort_bend_parcels.geojson",
            attributes_path=FIXTURES / "fort_bend_attributes.csv",
            effective_date=date(2025, 1, 1),
        )
    )
    output = tmp_path / "reconciliation.json"
    report.write_json(output)
    payload = json.loads(output.read_text())

    assert report.status == "succeeded"
    assert report.counts["source_features"] == 2
    assert report.counts["accepted"] == 2
    assert report.counts["created_parcels"] == 2
    assert report.join_failures == {
        "matched": 1,
        "geometry_without_attributes": 1,
        "attributes_without_geometry": 1,
    }
    assert len(report.artifacts) == 2
    assert all(len(artifact["sha256"]) == 64 for artifact in report.artifacts)
    assert payload["county_fips"] == "48157"
    assert float(report.acreage["gis_total"]) > 0


@pytest.mark.asyncio
async def test_exact_rerun_reuses_canonical_parcels_and_snapshots(memory_repository):
    pipeline = IngestionPipeline(load_county_adapter(ADAPTER), memory_repository)
    request = IngestionRequest(
        geometry_path=FIXTURES / "fort_bend_parcels.geojson",
        effective_date=date(2025, 1, 1),
    )

    first = await pipeline.run(request)
    second = await pipeline.run(request)

    assert first.counts["created_parcels"] == 2
    assert second.counts["created_parcels"] == 0
    assert second.counts["reused_parcels"] == 2
    assert second.counts["created_snapshots"] == 0
    assert second.counts["unchanged_snapshots"] == 2
    assert len(memory_repository.parcels) == 2
    assert len(memory_repository.snapshots) == 2
