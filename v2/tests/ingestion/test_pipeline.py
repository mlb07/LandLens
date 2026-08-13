import asyncio
import hashlib
import json
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from landlens_v2.ingestion.adapters import load_county_adapter
from landlens_v2.ingestion.pipeline import (
    INGESTION_CODE_VERSION,
    IngestionPipeline,
    IngestionRequest,
    _merge_attribute_corrections,
    _source_bundle_fingerprint,
)
from landlens_v2.ingestion.source_contracts import SourceContractError, build_operator_assertion

from .conftest import FIXTURES, MemoryRepository

ADAPTER = FIXTURES / "fort_bend_adapter.json"


def strict_adapter(tmp_path):
    raw = json.loads(ADAPTER.read_text())
    raw["source_contract"] = {
        "manifest_required": True,
        "manifest_kinds": ["operator_asserted_official_download"],
        "source_urls": [raw["source_url"]],
        "required_fields": [],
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
    config = tmp_path / "strict-county.json"
    config.write_text(json.dumps(raw))
    return load_county_adapter(config)


def test_bundle_identity_changes_when_interpretation_changes():
    adapter = load_county_adapter(ADAPTER)
    current = _source_bundle_fingerprint(
        "a" * 64,
        None,
        interpretation_fingerprint=adapter.interpretation_fingerprint,
        code_version=INGESTION_CODE_VERSION,
    )
    changed_parser = _source_bundle_fingerprint(
        "a" * 64,
        None,
        interpretation_fingerprint="b" * 64,
        code_version=INGESTION_CODE_VERSION,
    )

    assert current != "a" * 64
    assert current != changed_parser


@pytest.mark.asyncio
async def test_strict_release_coalesces_identical_split_geometry_rows(memory_repository, tmp_path):
    release = json.loads((FIXTURES / "fort_bend_parcels.geojson").read_text())
    split = json.loads(json.dumps(release["features"][0]))
    split["geometry"]["coordinates"][0] = [
        [-95.7950, 29.5900],
        [-95.7910, 29.5900],
        [-95.7910, 29.5940],
        [-95.7950, 29.5940],
        [-95.7950, 29.5900],
    ]
    release["features"].append(split)
    source = tmp_path / "split-parcel.geojson"
    source.write_text(json.dumps(release))
    adapter = strict_adapter(tmp_path)
    write_complete_manifest(source, 3, adapter, date(2026, 1, 1))

    report = await IngestionPipeline(adapter, memory_repository).run(
        IngestionRequest(
            geometry_path=source,
            effective_date=date(2026, 1, 1),
            complete_snapshot=True,
            maximum_rejection_rate=Decimal("0"),
        )
    )

    assert report.counts["source_features"] == 3
    assert report.counts["accepted"] == 2
    assert report.counts["duplicate_source_identifiers"] == 1
    assert report.counts["rejected"] == 0


@pytest.mark.asyncio
async def test_strict_release_rejects_split_rows_with_conflicting_attributes(
    memory_repository, tmp_path
):
    release = json.loads((FIXTURES / "fort_bend_parcels.geojson").read_text())
    conflicting = json.loads(json.dumps(release["features"][0]))
    conflicting["properties"]["TotalValue"] = "999999"
    release["features"].append(conflicting)
    source = tmp_path / "conflicting-split-parcel.geojson"
    source.write_text(json.dumps(release))
    adapter = strict_adapter(tmp_path)
    write_complete_manifest(source, 3, adapter, date(2026, 1, 1))

    with pytest.raises(SourceContractError, match="conflicting approved attributes"):
        await IngestionPipeline(adapter, memory_repository).run(
            IngestionRequest(
                geometry_path=source,
                effective_date=date(2026, 1, 1),
                complete_snapshot=True,
            )
        )


def write_complete_manifest(
    path,
    feature_count,
    adapter,
    effective_date,
    *,
    coverage_reviewed=True,
):
    coverage = {
        "country": "US",
        "state_codes": [adapter.state_code],
        "county_fips": [adapter.county_fips],
    }
    assertion = build_operator_assertion(
        adapter_key=adapter.adapter_key,
        adapter_version=adapter.adapter_version,
        contract=adapter.source_contract,
        expected_feature_count=feature_count,
        asserted_by="test-reviewer",
        basis="Test fixture source and county envelope reviewed.",
        asserted_at=datetime(2026, 1, 1, tzinfo=UTC),
        effective_date=effective_date,
        coverage=coverage if coverage_reviewed else None,
        coverage_complete_reviewed=coverage_reviewed,
        coverage_basis=(
            "Entire declared county release coverage independently reviewed."
            if coverage_reviewed
            else None
        ),
    )
    path.with_suffix(f"{path.suffix}.manifest.json").write_text(
        json.dumps(
            {
                "artifact": {"sha256": hashlib.sha256(path.read_bytes()).hexdigest()},
                "landlens_source_assertion": assertion,
            }
        )
    )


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
    joined_lineage = memory_repository.parcel_lineage["0010020000001"]
    geometry_id = memory_repository.artifacts[report.artifacts[0]["sha256"]]
    attributes_id = memory_repository.artifacts[report.artifacts[1]["sha256"]]
    assert joined_lineage["geometry_artifact_id"] == geometry_id
    assert joined_lineage["attribute_artifact_id"] == attributes_id
    assert set(joined_lineage["attribute_contributed_fields"]) == {
        "APPRAISED_VALUE",
        "ASSESSED_VALUE",
        "LandSizeAC",
        "Legal",
        "Situs",
        "TotalValue",
    }
    unmatched_lineage = memory_repository.parcel_lineage["00000002"]
    assert unmatched_lineage["attribute_artifact_id"] is None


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


@pytest.mark.asyncio
async def test_concurrent_double_start_is_serialized_for_one_dataset():
    class SerializingMemoryRepository(MemoryRepository):
        def __init__(self):
            super().__init__()
            self.release_lock = asyncio.Lock()
            self.lock_attempts = 0
            self.active_releases = 0
            self.maximum_active_releases = 0

        async def acquire_write_lock(self, adapter):
            self.lock_attempts += 1
            await self.release_lock.acquire()
            self.active_releases += 1
            self.maximum_active_releases = max(self.maximum_active_releases, self.active_releases)

        async def persist_parcel(self, **values):
            # Give the second task a scheduling point at which to contend for
            # the transaction-scoped release lock.
            await asyncio.sleep(0.01)
            return await super().persist_parcel(**values)

        async def finish_job(self, job_id, **values):
            try:
                await super().finish_job(job_id, **values)
            finally:
                self.active_releases -= 1
                self.release_lock.release()

        async def rollback(self):
            await super().rollback()
            if self.release_lock.locked():
                self.active_releases -= 1
                self.release_lock.release()

    repository = SerializingMemoryRepository()
    adapter = load_county_adapter(ADAPTER)
    request = IngestionRequest(
        geometry_path=FIXTURES / "fort_bend_parcels.geojson",
        effective_date=date(2025, 1, 1),
    )

    first, second = await asyncio.gather(
        IngestionPipeline(adapter, repository).run(request),
        IngestionPipeline(adapter, repository).run(request),
    )

    assert first.status == second.status == "succeeded"
    assert repository.lock_attempts == 2
    assert repository.maximum_active_releases == 1
    assert len(repository.parcels) == 2


@pytest.mark.asyncio
async def test_changed_attribute_artifact_creates_truthful_replacement_snapshot(
    memory_repository, tmp_path
):
    pipeline = IngestionPipeline(load_county_adapter(ADAPTER), memory_repository)
    first_attributes = FIXTURES / "fort_bend_attributes.csv"
    first = await pipeline.run(
        IngestionRequest(
            geometry_path=FIXTURES / "fort_bend_parcels.geojson",
            attributes_path=first_attributes,
            effective_date=date(2025, 1, 1),
        )
    )
    changed_attributes = tmp_path / "changed-attributes.csv"
    changed_attributes.write_text(first_attributes.read_text().replace('"800,000"', '"900,000"'))
    second = await pipeline.run(
        IngestionRequest(
            geometry_path=FIXTURES / "fort_bend_parcels.geojson",
            attributes_path=changed_attributes,
            effective_date=date(2025, 1, 1),
        )
    )

    assert first.counts["created_snapshots"] == 2
    assert second.counts["created_snapshots"] == 1
    assert second.counts["unchanged_snapshots"] == 1
    first_attributes_id = memory_repository.artifacts[first.artifacts[1]["sha256"]]
    second_attributes_id = memory_repository.artifacts[second.artifacts[1]["sha256"]]
    joined_lineages = [
        value
        for value in memory_repository.source_record_lineage.values()
        if value["attribute_artifact_id"] is not None
    ]
    assert {value["attribute_artifact_id"] for value in joined_lineages} == {
        first_attributes_id,
        second_attributes_id,
    }
    assert all(
        "PropertyNumber" not in value["attribute_contributed_fields"] for value in joined_lineages
    )
    assert all("TotalValue" in value["attribute_contributed_fields"] for value in joined_lineages)
    latest_bundle = next(
        fingerprint
        for fingerprint, value in memory_repository.source_record_lineage.items()
        if value["attribute_artifact_id"] == second_attributes_id
    )
    latest_key = next(
        key
        for key in memory_repository.snapshot_values
        if key[0] == "0010020000001" and key[2] == latest_bundle
    )
    assert memory_repository.snapshot_values[latest_key]["market_value"] == Decimal("900000")


@pytest.mark.asyncio
async def test_blank_joined_attributes_never_erase_geometry_facts_or_change_bundle(
    memory_repository, tmp_path
):
    pipeline = IngestionPipeline(load_county_adapter(ADAPTER), memory_repository)
    request = IngestionRequest(
        geometry_path=FIXTURES / "fort_bend_parcels.geojson",
        effective_date=date(2025, 1, 1),
    )
    first = await pipeline.run(request)
    blank_attributes = tmp_path / "blank-attributes.csv"
    blank_attributes.write_text(
        "PropertyNumber,Situs,Legal,LandSizeAC,TotalValue\n0010020000001,   ,,,\n"
    )

    second = await pipeline.run(
        IngestionRequest(
            geometry_path=request.geometry_path,
            attributes_path=blank_attributes,
            effective_date=request.effective_date,
        )
    )

    assert first.counts["created_snapshots"] == 2
    assert second.counts["created_snapshots"] == 0
    assert second.counts["unchanged_snapshots"] == 2
    matching = [
        values
        for (identifier, _artifact, _bundle, _effective_date), values in (
            memory_repository.snapshot_values.items()
        )
        if identifier == "0010020000001"
    ]
    assert len(matching) == 1
    assert matching[0]["market_value"] == Decimal("750000")


@pytest.mark.asyncio
async def test_invalid_joined_value_never_erases_geometry_fact_or_changes_bundle(
    memory_repository, tmp_path
):
    pipeline = IngestionPipeline(load_county_adapter(ADAPTER), memory_repository)
    geometry = FIXTURES / "fort_bend_parcels.geojson"
    first = await pipeline.run(
        IngestionRequest(geometry_path=geometry, effective_date=date(2025, 1, 1))
    )
    invalid_attributes = tmp_path / "invalid-attributes.csv"
    invalid_attributes.write_text("PropertyNumber,TotalValue\n0010020000001,NOT_AVAILABLE\n")

    second = await pipeline.run(
        IngestionRequest(
            geometry_path=geometry,
            attributes_path=invalid_attributes,
            effective_date=date(2025, 1, 1),
        )
    )

    assert first.counts["created_snapshots"] == 2
    assert second.counts["created_snapshots"] == 0
    matching = [
        values
        for (identifier, _artifact, _bundle, _effective_date), values in (
            memory_repository.snapshot_values.items()
        )
        if identifier == "0010020000001"
    ]
    assert len(matching) == 1
    assert matching[0]["market_value"] == Decimal("750000")


@pytest.mark.asyncio
async def test_valid_lower_priority_joined_alias_replaces_all_geometry_aliases(
    memory_repository, tmp_path
):
    pipeline = IngestionPipeline(load_county_adapter(ADAPTER), memory_repository)
    geometry = FIXTURES / "fort_bend_parcels.geojson"
    await pipeline.run(IngestionRequest(geometry_path=geometry, effective_date=date(2025, 1, 1)))
    attributes = tmp_path / "canonical-correction.csv"
    attributes.write_text(
        "PropertyNumber,TotalValue,MARKET_VALUE\n0010020000001,NOT_AVAILABLE,900000\n"
    )

    corrected = await pipeline.run(
        IngestionRequest(
            geometry_path=geometry,
            attributes_path=attributes,
            effective_date=date(2025, 1, 1),
        )
    )

    assert corrected.counts["created_snapshots"] == 1
    attribute_id = memory_repository.artifacts[corrected.artifacts[1]["sha256"]]
    lineage = next(
        value
        for value in memory_repository.source_record_lineage.values()
        if value["attribute_artifact_id"] == attribute_id
    )
    assert lineage["attribute_contributed_fields"] == ("MARKET_VALUE",)
    bundle = next(
        fingerprint
        for fingerprint, value in memory_repository.source_record_lineage.items()
        if value["attribute_artifact_id"] == attribute_id
    )
    snapshot = next(
        values
        for (identifier, _artifact, fingerprint, _effective_date), values in (
            memory_repository.snapshot_values.items()
        )
        if identifier == "0010020000001" and fingerprint == bundle
    )
    assert snapshot["market_value"] == Decimal("900000")


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", ["NaN", "Infinity", "-Infinity", "-999"])
async def test_invalid_joined_numeric_correction_preserves_geometry_fact_without_lineage(
    memory_repository, tmp_path, invalid
):
    pipeline = IngestionPipeline(load_county_adapter(ADAPTER), memory_repository)
    geometry = FIXTURES / "fort_bend_parcels.geojson"
    first = await pipeline.run(
        IngestionRequest(geometry_path=geometry, effective_date=date(2025, 1, 1))
    )
    attributes = tmp_path / "invalid-correction.csv"
    attributes.write_text(f"PropertyNumber,TotalValue\n0010020000001,{invalid}\n")

    second = await pipeline.run(
        IngestionRequest(
            geometry_path=geometry,
            attributes_path=attributes,
            effective_date=date(2025, 1, 1),
        )
    )

    assert first.counts["created_snapshots"] == 2
    assert second.counts["created_snapshots"] == 0
    matching = [
        values
        for (identifier, _artifact, _bundle, _effective_date), values in (
            memory_repository.snapshot_values.items()
        )
        if identifier == "0010020000001"
    ]
    assert len(matching) == 1
    assert matching[0]["market_value"] == Decimal("750000")


def test_conflicting_valid_joined_aliases_fail_instead_of_hiding_correction():
    adapter = load_county_adapter(ADAPTER)
    with pytest.raises(ValueError, match="aliases for market_value disagree"):
        _merge_attribute_corrections(
            adapter,
            {"TotalValue": "750000"},
            {"TotalValue": "900000", "MARKET_VALUE": "800000"},
        )


@pytest.mark.asyncio
async def test_complete_snapshot_soft_retires_missing_parcels(memory_repository, tmp_path):
    pipeline = IngestionPipeline(load_county_adapter(ADAPTER), memory_repository)
    await pipeline.run(
        IngestionRequest(
            geometry_path=FIXTURES / "fort_bend_parcels.geojson",
            effective_date=date(2025, 1, 1),
        )
    )
    release = json.loads((FIXTURES / "fort_bend_parcels.geojson").read_text())
    release["features"] = release["features"][:1]
    replacement = tmp_path / "complete-parcels.geojson"
    replacement.write_text(json.dumps(release))
    adapter = strict_adapter(tmp_path)
    write_complete_manifest(replacement, 1, adapter, date(2026, 1, 1))

    report = await IngestionPipeline(adapter, memory_repository).run(
        IngestionRequest(
            geometry_path=replacement,
            effective_date=date(2026, 1, 1),
            complete_snapshot=True,
        )
    )

    assert report.counts["retired_parcels"] == 1
    assert len(memory_repository.retired) == 1


@pytest.mark.asyncio
async def test_subset_inventory_without_coverage_review_cannot_retire_parcels(
    memory_repository, tmp_path
):
    await IngestionPipeline(load_county_adapter(ADAPTER), memory_repository).run(
        IngestionRequest(
            geometry_path=FIXTURES / "fort_bend_parcels.geojson",
            effective_date=date(2025, 1, 1),
        )
    )
    prior_parcels = dict(memory_repository.parcels)
    prior_jobs = len(memory_repository.jobs)
    release = json.loads((FIXTURES / "fort_bend_parcels.geojson").read_text())
    release["features"] = release["features"][:1]
    subset = tmp_path / "complete-subset-without-coverage.geojson"
    subset.write_text(json.dumps(release))
    adapter = strict_adapter(tmp_path)
    write_complete_manifest(
        subset,
        1,
        adapter,
        date(2026, 1, 1),
        coverage_reviewed=False,
    )

    with pytest.raises(
        SourceContractError,
        match="manifest-bound independent coverage assertion",
    ):
        await IngestionPipeline(adapter, memory_repository).run(
            IngestionRequest(
                geometry_path=subset,
                effective_date=date(2026, 1, 1),
                complete_snapshot=True,
            )
        )

    assert memory_repository.parcels == prior_parcels
    assert not memory_repository.retired
    assert len(memory_repository.jobs) == prior_jobs


@pytest.mark.asyncio
async def test_partial_snapshot_does_not_retire_omitted_parcels(memory_repository, tmp_path):
    pipeline = IngestionPipeline(load_county_adapter(ADAPTER), memory_repository)
    await pipeline.run(
        IngestionRequest(
            geometry_path=FIXTURES / "fort_bend_parcels.geojson",
            effective_date=date(2025, 1, 1),
        )
    )
    release = json.loads((FIXTURES / "fort_bend_parcels.geojson").read_text())
    release["features"] = release["features"][:1]
    partial = tmp_path / "partial-parcels.geojson"
    partial.write_text(json.dumps(release))

    report = await pipeline.run(
        IngestionRequest(geometry_path=partial, effective_date=date(2026, 1, 1))
    )

    assert report.counts["retired_parcels"] == 0
    assert not memory_repository.retired


@pytest.mark.asyncio
async def test_complete_snapshot_with_rejection_cannot_retire(memory_repository, tmp_path):
    pipeline = IngestionPipeline(load_county_adapter(ADAPTER), memory_repository)
    await pipeline.run(
        IngestionRequest(
            geometry_path=FIXTURES / "fort_bend_parcels.geojson",
            effective_date=date(2025, 1, 1),
        )
    )
    release = json.loads((FIXTURES / "fort_bend_parcels.geojson").read_text())
    release["features"][1]["geometry"] = None
    invalid = tmp_path / "invalid-complete-parcels.geojson"
    invalid.write_text(json.dumps(release))
    adapter = strict_adapter(tmp_path)
    write_complete_manifest(invalid, 2, adapter, date(2026, 1, 1))

    with pytest.raises(ValueError, match="geometry is null"):
        await IngestionPipeline(adapter, memory_repository).run(
            IngestionRequest(
                geometry_path=invalid,
                effective_date=date(2026, 1, 1),
                maximum_rejection_rate=Decimal("0.5"),
                complete_snapshot=True,
            )
        )

    assert not memory_repository.retired


@pytest.mark.asyncio
async def test_complete_snapshot_requires_matching_nonempty_manifest(memory_repository, tmp_path):
    pipeline = IngestionPipeline(strict_adapter(tmp_path), memory_repository)
    empty = tmp_path / "empty.geojson"
    empty.write_text(json.dumps({"type": "FeatureCollection", "features": []}))

    with pytest.raises(RuntimeError, match="manifest"):
        await pipeline.run(
            IngestionRequest(
                geometry_path=empty,
                effective_date=date(2026, 1, 1),
                complete_snapshot=True,
            )
        )

    assert not memory_repository.retired
