from __future__ import annotations

import uuid
from decimal import Decimal

from fastapi import APIRouter, Depends, Query, Response, status
from fastapi.responses import Response as FastAPIResponse
from sqlalchemy.ext.asyncio import AsyncSession

from landlens_v2.api import repository
from landlens_v2.api.auth import OptionalIdentity, RequiredIdentity
from landlens_v2.api.errors import ValidationError
from landlens_v2.api.schemas import (
    AddSiteParcel,
    CreateSite,
    CreateWorkspace,
    EnrichmentRequest,
    EnrichmentResponse,
    ParcelDetail,
    ParcelScreenerResponse,
    ParcelSearchResponse,
    RefreshSiteParcels,
    SiteListResponse,
    SiteRead,
    UpdateSite,
    WorkspaceRead,
)
from landlens_v2.db.session import get_session
from landlens_v2.enrichment import repository as enrichment_repository

router = APIRouter()


def _redact_public_parcel(result: ParcelDetail) -> ParcelDetail:
    # Source-specific attributes are intentionally withheld because adapters may preserve
    # owner or mailing fields under unpredictable names. Normalized public facts remain present.
    return result.model_copy(update={"reported_owners": [], "attributes": {}})


async def _owner_data_access(session: AsyncSession, identity: str | None) -> bool:
    if identity is None:
        return False
    return await repository.may_access_owner_data(session, identity)


@router.get("/parcels/at", response_model=ParcelDetail)
async def parcel_at(
    identity: OptionalIdentity,
    lat: float = Query(ge=-90, le=90),
    lng: float = Query(ge=-180, le=180),
    session: AsyncSession = Depends(get_session),
) -> ParcelDetail:
    """Return the smallest current canonical parcel covering a WGS84 point."""
    owner_access = await _owner_data_access(session, identity)
    result = await repository.parcel_at(session, lat, lng, include_owners=owner_access)
    return result if owner_access else _redact_public_parcel(result)


@router.get("/parcels/search", response_model=ParcelSearchResponse)
async def parcel_search(
    identity: OptionalIdentity,
    q: str = Query(min_length=2, max_length=240),
    state_code: str | None = Query(default=None, min_length=2, max_length=2),
    county_fips: str | None = Query(default=None, pattern=r"^\d{5}$"),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
) -> ParcelSearchResponse:
    owner_access = await _owner_data_access(session, identity)
    items = await repository.search_parcels(
        session,
        query=q,
        state_code=state_code,
        county_fips=county_fips,
        limit=limit,
        offset=offset,
        include_owner_search=owner_access,
    )
    return ParcelSearchResponse(items=items, limit=limit, offset=offset)


@router.get("/parcels/screener", response_model=ParcelScreenerResponse)
async def parcel_screener(
    state_code: str | None = Query(default=None, min_length=2, max_length=2),
    county_fips: str | None = Query(default=None, pattern=r"^\d{5}$"),
    min_acres: Decimal | None = Query(default=None, ge=0),
    max_acres: Decimal | None = Query(default=None, ge=0),
    min_unconstrained_acres: Decimal | None = Query(default=None, ge=0),
    max_constraint_percent: Decimal | None = Query(default=None, ge=0, le=100),
    min_completeness: Decimal | None = Query(default=None, ge=0, le=1),
    max_floodway_pct: Decimal | None = Query(default=None, ge=0, le=100),
    max_floodplain_pct: Decimal | None = Query(default=None, ge=0, le=100),
    max_wetlands_pct: Decimal | None = Query(default=None, ge=0, le=100),
    max_high_slope_pct: Decimal | None = Query(default=None, ge=0, le=100),
    max_arterial_distance_miles: Decimal | None = Query(default=None, ge=0),
    school_district: str | None = Query(default=None, min_length=1, max_length=240),
    mud_status: str | None = Query(default=None, min_length=1, max_length=120),
    ccn_status: str | None = Query(default=None, min_length=1, max_length=120),
    likely_unimproved: bool | None = Query(default=None),
    calculation_version: str = Query(default="parcel-screen-v2.1", min_length=1, max_length=120),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0, le=100_000),
    session: AsyncSession = Depends(get_session),
) -> ParcelScreenerResponse:
    if min_acres is not None and max_acres is not None and min_acres > max_acres:
        raise ValidationError("min_acres cannot exceed max_acres")
    metric_filters: dict[str, tuple[str, object]] = {}
    for key, value in (
        ("floodway_percent", max_floodway_pct),
        ("floodplain_percent", max_floodplain_pct),
        ("wetlands_percent", max_wetlands_pct),
        ("high_slope_percent", max_high_slope_pct),
        ("arterial_distance_miles", max_arterial_distance_miles),
    ):
        if value is not None:
            metric_filters[key] = ("max", value)
    for key, value in (
        ("school_district", school_district),
        ("mud_status", mud_status),
        ("ccn_status", ccn_status),
    ):
        if value is not None:
            metric_filters[key] = ("text", value)
    if likely_unimproved is not None:
        metric_filters["likely_unimproved_proxy"] = ("bool", likely_unimproved)
    return await repository.screen_parcels(
        session,
        state_code=state_code,
        county_fips=county_fips,
        min_acres=min_acres,
        max_acres=max_acres,
        min_unconstrained_acres=min_unconstrained_acres,
        max_constraint_percent=max_constraint_percent,
        min_completeness=min_completeness,
        metric_filters=metric_filters,
        calculation_version=calculation_version,
        limit=limit,
        offset=offset,
    )


@router.get("/tiles/parcels/{z}/{x}/{y}.mvt", response_class=FastAPIResponse)
async def parcel_vector_tile(
    z: int,
    x: int,
    y: int,
    state_code: str | None = Query(default=None, min_length=2, max_length=2),
    county_fips: str | None = Query(default=None, pattern=r"^\d{5}$"),
    session: AsyncSession = Depends(get_session),
) -> FastAPIResponse:
    if z < 8 or z > 18:
        raise ValidationError("Parcel tiles are available only at zoom levels 8 through 18")
    maximum = (1 << z) - 1
    if x < 0 or y < 0 or x > maximum or y > maximum:
        raise ValidationError("Tile coordinates are outside the requested zoom level")
    tile = await repository.parcel_tile(
        session,
        z=z,
        x=x,
        y=y,
        state_code=state_code,
        county_fips=county_fips,
    )
    return FastAPIResponse(
        content=tile,
        media_type="application/vnd.mapbox-vector-tile",
        headers={"Cache-Control": "public, max-age=300"},
    )


@router.get("/parcels/{parcel_id}", response_model=ParcelDetail)
async def parcel_detail(
    parcel_id: uuid.UUID,
    identity: OptionalIdentity,
    session: AsyncSession = Depends(get_session),
) -> ParcelDetail:
    owner_access = await _owner_data_access(session, identity)
    result = await repository.get_parcel(session, parcel_id, include_owners=owner_access)
    return result if owner_access else _redact_public_parcel(result)


@router.post("/workspaces", response_model=WorkspaceRead, status_code=status.HTTP_201_CREATED)
async def workspace_create(
    payload: CreateWorkspace,
    identity: RequiredIdentity,
    session: AsyncSession = Depends(get_session),
) -> WorkspaceRead:
    return await repository.create_workspace(session, payload, identity)


@router.post(
    "/workspaces/{workspace_id}/sites",
    response_model=SiteRead,
    status_code=status.HTTP_201_CREATED,
)
async def site_create(
    workspace_id: uuid.UUID,
    payload: CreateSite,
    identity: RequiredIdentity,
    session: AsyncSession = Depends(get_session),
) -> SiteRead:
    return await repository.create_site(session, workspace_id, payload, identity)


@router.get("/workspaces/{workspace_id}/sites", response_model=SiteListResponse)
async def site_list(
    workspace_id: uuid.UUID,
    identity: RequiredIdentity,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
) -> SiteListResponse:
    items = await repository.list_sites(session, workspace_id, limit, offset, identity)
    return SiteListResponse(items=items, limit=limit, offset=offset)


@router.get("/workspaces/{workspace_id}/sites/{site_id}", response_model=SiteRead)
async def site_get(
    workspace_id: uuid.UUID,
    site_id: uuid.UUID,
    identity: RequiredIdentity,
    session: AsyncSession = Depends(get_session),
) -> SiteRead:
    return await repository.get_site(session, workspace_id, site_id, identity)


@router.patch("/workspaces/{workspace_id}/sites/{site_id}", response_model=SiteRead)
async def site_update(
    workspace_id: uuid.UUID,
    site_id: uuid.UUID,
    payload: UpdateSite,
    identity: RequiredIdentity,
    session: AsyncSession = Depends(get_session),
) -> SiteRead:
    return await repository.update_site(session, workspace_id, site_id, payload, identity)


@router.delete(
    "/workspaces/{workspace_id}/sites/{site_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def site_delete(
    workspace_id: uuid.UUID,
    site_id: uuid.UUID,
    identity: RequiredIdentity,
    expected_client_site_id: uuid.UUID = Query(),
    session: AsyncSession = Depends(get_session),
) -> Response:
    await repository.delete_site(session, workspace_id, site_id, expected_client_site_id, identity)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.put(
    "/workspaces/{workspace_id}/sites/{site_id}/parcels/{parcel_id}",
    response_model=SiteRead,
)
async def site_parcel_add(
    workspace_id: uuid.UUID,
    site_id: uuid.UUID,
    parcel_id: uuid.UUID,
    payload: AddSiteParcel,
    identity: RequiredIdentity,
    session: AsyncSession = Depends(get_session),
) -> SiteRead:
    return await repository.add_site_parcel(
        session, workspace_id, site_id, parcel_id, payload, identity
    )


@router.delete(
    "/workspaces/{workspace_id}/sites/{site_id}/parcels/{parcel_id}",
    response_model=SiteRead,
)
async def site_parcel_remove(
    workspace_id: uuid.UUID,
    site_id: uuid.UUID,
    parcel_id: uuid.UUID,
    identity: RequiredIdentity,
    expected_site_version: int = Query(gt=0),
    session: AsyncSession = Depends(get_session),
) -> SiteRead:
    return await repository.remove_site_parcel(
        session, workspace_id, site_id, parcel_id, expected_site_version, identity
    )


@router.post(
    "/workspaces/{workspace_id}/sites/{site_id}/parcels/refresh-current",
    response_model=SiteRead,
)
async def site_parcels_refresh_current(
    workspace_id: uuid.UUID,
    site_id: uuid.UUID,
    payload: RefreshSiteParcels,
    identity: RequiredIdentity,
    session: AsyncSession = Depends(get_session),
) -> SiteRead:
    return await repository.refresh_site_parcels(
        session, workspace_id, site_id, payload.expected_site_version, identity
    )


@router.post(
    "/workspaces/{workspace_id}/sites/{site_id}/enrich",
    response_model=EnrichmentResponse,
    status_code=status.HTTP_201_CREATED,
)
async def site_enrich(
    workspace_id: uuid.UUID,
    site_id: uuid.UUID,
    payload: EnrichmentRequest,
    identity: RequiredIdentity,
    session: AsyncSession = Depends(get_session),
) -> EnrichmentResponse:
    return await enrichment_repository.enrich_site(
        session, workspace_id, site_id, payload, identity
    )


@router.get(
    "/workspaces/{workspace_id}/sites/{site_id}/enrichment/latest",
    response_model=EnrichmentResponse,
)
@router.get(
    "/workspaces/{workspace_id}/sites/{site_id}/enrich",
    response_model=EnrichmentResponse,
    include_in_schema=False,
)
async def site_latest_enrichment(
    workspace_id: uuid.UUID,
    site_id: uuid.UUID,
    identity: RequiredIdentity,
    session: AsyncSession = Depends(get_session),
) -> EnrichmentResponse:
    return await enrichment_repository.latest_enrichment(session, workspace_id, site_id, identity)
