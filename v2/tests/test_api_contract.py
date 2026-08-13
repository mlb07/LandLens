from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from pydantic import ValidationError

from landlens_v2.api import main, repository
from landlens_v2.api.main import create_app
from landlens_v2.api.schemas import (
    EnrichmentRequest,
    ParcelDetail,
    ParcelIdentifierRead,
    ParcelSummary,
    ProvenanceSummary,
)


@pytest.fixture
def parcel_id() -> uuid.UUID:
    return uuid.UUID("8b303db2-48f1-4f8e-9ca1-369bf52b15ec")


@pytest.fixture
def detail(parcel_id: uuid.UUID) -> ParcelDetail:
    identifier = ParcelIdentifierRead(namespace="county:48157:account", identifier="R12345")
    return ParcelDetail(
        id=parcel_id,
        state_code="TX",
        county_fips="48157",
        status="active",
        primary_identifier=identifier,
        identifiers=[identifier],
        situs_address="100 TEST ROAD, RICHMOND, TX 77406",
        gis_acres=Decimal("125.125"),
        appraisal_acres=Decimal("125.00"),
        snapshot_id=uuid.UUID("eb218f39-63b5-44e5-8389-ea07eb2fd193"),
        effective_date=date(2025, 1, 1),
        geometry={
            "type": "MultiPolygon",
            "coordinates": [[[[-95.8, 29.6], [-95.7, 29.6], [-95.8, 29.6]]]],
        },
        attributes={"source_land_type": "AG"},
        reported_owners=["EXAMPLE LAND LLC"],
        provenance=ProvenanceSummary(
            source="2025 Certified Parcels",
            dataset_key="county-48157-parcels-2025-certified",
            dataset_name="2025 Certified Parcels",
            publisher="County appraisal district",
            source_url="https://example.gov/parcels",
            effective_date=date(2025, 1, 1),
            artifact_checksum_sha256="a" * 64,
            limitations="Screening use only.",
        ),
    )


@pytest.mark.asyncio
async def test_point_lookup_contract(monkeypatch: pytest.MonkeyPatch, detail: ParcelDetail) -> None:
    lookup = AsyncMock(return_value=detail)
    monkeypatch.setattr(repository, "parcel_at", lookup)
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/api/v2/parcels/at?lat=29.6&lng=-95.8")

    assert response.status_code == 200
    payload = response.json()
    assert payload["id"] == str(detail.id)
    assert payload["geometry"]["type"] == "MultiPolygon"
    assert payload["provenance"]["source_url"] == "https://example.gov/parcels"
    assert payload["reported_owners"] == []
    assert payload["attributes"] == {}
    lookup.assert_awaited_once()


@pytest.mark.asyncio
async def test_point_lookup_rejects_invalid_coordinates() -> None:
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/api/v2/parcels/at?lat=91&lng=-95.8")
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_parcel_detail_exposes_geometry_and_attribute_artifact_lineage(parcel_id) -> None:
    source_record_id = uuid.uuid4()
    geometry_artifact = SimpleNamespace(
        id=uuid.uuid4(),
        storage_uri="s3://private-landlens-bucket/geometry.gpkg",
        original_filename="geometry.gpkg",
        effective_date=date(2025, 1, 1),
        checksum_sha256="a" * 64,
    )
    attribute_artifact = SimpleNamespace(
        id=uuid.uuid4(),
        storage_uri="/data/private/attributes.csv",
        original_filename="attributes.csv",
        effective_date=date(2025, 1, 1),
        checksum_sha256="b" * 64,
    )
    dataset = SimpleNamespace(
        key="county-parcels",
        name="County parcels",
        publisher="County CAD",
        source_url="https://example.gov/dataset",
        limitations="Screening only",
    )
    links = [
        (
            SimpleNamespace(role="geometry", contributed_fields=["geometry", "gis_acres"]),
            geometry_artifact,
        ),
        (
            SimpleNamespace(role="attributes", contributed_fields=["TotalValue"]),
            attribute_artifact,
        ),
    ]

    class Result:
        def __init__(self, *, one=None, all_rows=None):
            self._one = one
            self._all = all_rows

        def one(self):
            return self._one

        def all(self):
            return self._all

    class Session:
        def __init__(self):
            self.execute_count = 0

        async def scalars(self, _statement):
            return []

        async def execute(self, _statement):
            self.execute_count += 1
            if self.execute_count == 1:
                return Result(one=(dataset, geometry_artifact))
            return Result(all_rows=links)

    snapshot = SimpleNamespace(
        id=uuid.uuid4(),
        source_record_id=source_record_id,
        situs_address="100 TEST RD",
        gis_acres=Decimal("10"),
        appraisal_acres=Decimal("9.8"),
        effective_date=date(2025, 1, 1),
        legal_description=None,
        land_use_code=None,
        land_use_description=None,
        assessed_value=None,
        market_value=Decimal("900000"),
        land_value=None,
        improvement_value=None,
        appraised_value=None,
        building_count=None,
        agricultural_exemption=None,
        attributes={},
    )
    row = repository.ParcelRow(
        parcel=SimpleNamespace(id=parcel_id, state_code="TX", county_fips="48157", status="active"),
        snapshot=snapshot,
        geometry={"type": "MultiPolygon", "coordinates": []},
        centroid=None,
    )

    detail = await repository._parcel_detail(Session(), row, include_owners=False)

    assert [item.role for item in detail.provenance.artifacts] == ["geometry", "attributes"]
    assert detail.provenance.artifacts[1].artifact_checksum_sha256 == "b" * 64
    assert detail.provenance.artifacts[1].contributed_fields == ["TotalValue"]
    payload = detail.model_dump(mode="json")
    assert all(
        item["source_url"] == "https://example.gov/dataset"
        for item in payload["provenance"]["artifacts"]
    )
    assert "s3://private-landlens-bucket" not in str(payload)
    assert "/data/private" not in str(payload)


@pytest.mark.asyncio
async def test_search_contract(
    monkeypatch: pytest.MonkeyPatch, parcel_id: uuid.UUID, detail: ParcelDetail
) -> None:
    item = ParcelSummary(**detail.model_dump())
    search = AsyncMock(return_value=[item])
    monkeypatch.setattr(repository, "search_parcels", search)
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get(
            "/api/v2/parcels/search",
            params={"q": "R12345", "state_code": "tx", "county_fips": "48157"},
        )
    assert response.status_code == 200
    assert response.json()["items"][0]["id"] == str(parcel_id)
    assert response.json()["limit"] == 20


def test_openapi_exposes_canonical_and_multi_parcel_routes() -> None:
    paths = create_app().openapi()["paths"]
    assert "/api/v2/parcels/at" in paths
    assert "/api/v2/parcels/search" in paths
    assert "/api/v2/workspaces/{workspace_id}/sites/{site_id}/parcels/{parcel_id}" in paths
    assert set(paths["/api/v2/workspaces/{workspace_id}/sites/{site_id}"]) == {
        "get",
        "patch",
        "delete",
    }


def test_enrichment_versions_are_server_supported_literals() -> None:
    with pytest.raises(ValidationError):
        EnrichmentRequest(expected_site_version=1, calculation_version="invented")
    with pytest.raises(ValidationError):
        EnrichmentRequest(expected_site_version=1, score_profile_key="invented")


@pytest.mark.asyncio
async def test_health_returns_503_when_database_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory = MagicMock(side_effect=RuntimeError("database unavailable"))
    monkeypatch.setattr(main, "get_session_factory", lambda: factory)
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/health")
        live = await client.get("/live")
    assert response.status_code == 503
    assert response.json()["database"] == "unavailable"
    assert live.status_code == 200
