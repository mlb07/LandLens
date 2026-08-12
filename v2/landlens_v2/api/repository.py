from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from geoalchemy2 import Geography
from sqlalchemy import Select, and_, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from landlens_v2.api.errors import ConflictError, ForbiddenError, NotFoundError, ValidationError
from landlens_v2.api.schemas import (
    AddSiteParcel,
    CreateSite,
    CreateWorkspace,
    ParcelDetail,
    ParcelIdentifierRead,
    ParcelSummary,
    ProvenanceSummary,
    SiteParcelRead,
    SiteRead,
    UpdateSite,
    WorkspaceRead,
)
from landlens_v2.db.models import (
    Parcel,
    ParcelIdentifier,
    ParcelOwnership,
    ParcelSnapshot,
    Site,
    SiteParcel,
    SiteSnapshot,
    SourceArtifact,
    SourceDataset,
    SourceRecord,
    Workspace,
    WorkspaceMember,
)

READ_ROLES = frozenset({"owner", "admin", "member", "viewer"})
WRITE_ROLES = frozenset({"owner", "admin", "member"})
ADMIN_ROLES = frozenset({"owner", "admin"})


@dataclass
class ParcelRow:
    parcel: Parcel
    snapshot: ParcelSnapshot
    geometry: dict[str, Any] | None
    centroid: dict[str, Any] | None


def _parcel_base_query() -> Select[Any]:
    return (
        select(
            Parcel,
            ParcelSnapshot,
            func.ST_AsGeoJSON(ParcelSnapshot.geometry)
            .cast(type_=ParcelSnapshot.attributes.type)
            .label("geometry"),
            func.ST_AsGeoJSON(ParcelSnapshot.centroid)
            .cast(type_=ParcelSnapshot.attributes.type)
            .label("centroid"),
        )
        .join(ParcelSnapshot, Parcel.current_snapshot_id == ParcelSnapshot.id)
        .where(Parcel.status == "active")
    )


async def _identifiers(session: AsyncSession, parcel_id: uuid.UUID) -> list[ParcelIdentifier]:
    result = await session.scalars(
        select(ParcelIdentifier)
        .where(ParcelIdentifier.parcel_id == parcel_id)
        .order_by(ParcelIdentifier.valid_to.asc().nulls_first(), ParcelIdentifier.namespace)
    )
    return list(result)


def _identifier_read(value: ParcelIdentifier | None) -> ParcelIdentifierRead | None:
    if value is None:
        return None
    return ParcelIdentifierRead.model_validate(value)


def _summary(row: ParcelRow, identifiers: Sequence[ParcelIdentifier]) -> ParcelSummary:
    return ParcelSummary(
        id=row.parcel.id,
        state_code=row.parcel.state_code,
        county_fips=row.parcel.county_fips,
        status=row.parcel.status,
        primary_identifier=_identifier_read(identifiers[0] if identifiers else None),
        situs_address=row.snapshot.situs_address,
        gis_acres=row.snapshot.gis_acres,
        appraisal_acres=row.snapshot.appraisal_acres,
        centroid=row.centroid,
    )


async def may_access_owner_data(session: AsyncSession, identity: str) -> bool:
    """Authorize sensitive ownership data for active workspace contributors."""
    membership = await session.scalar(
        select(WorkspaceMember.workspace_id)
        .where(
            WorkspaceMember.user_subject == identity,
            WorkspaceMember.role.in_(WRITE_ROLES),
        )
        .limit(1)
    )
    return membership is not None


async def parcel_at(
    session: AsyncSession,
    latitude: float,
    longitude: float,
    *,
    include_owners: bool = False,
) -> ParcelDetail:
    point = func.ST_SetSRID(func.ST_MakePoint(longitude, latitude), 4326)
    result = await session.execute(
        _parcel_base_query()
        .where(func.ST_Covers(ParcelSnapshot.geometry, point))
        .order_by(func.ST_Area(ParcelSnapshot.geometry.cast(Geography(srid=4326))))
        .limit(1)
    )
    raw = result.first()
    if raw is None:
        raise NotFoundError("No canonical parcel contains that point")
    return await _parcel_detail(session, ParcelRow(*raw), include_owners=include_owners)


async def get_parcel(
    session: AsyncSession, parcel_id: uuid.UUID, *, include_owners: bool = False
) -> ParcelDetail:
    result = await session.execute(_parcel_base_query().where(Parcel.id == parcel_id))
    raw = result.first()
    if raw is None:
        raise NotFoundError("Parcel not found")
    return await _parcel_detail(session, ParcelRow(*raw), include_owners=include_owners)


async def _parcel_detail(
    session: AsyncSession, row: ParcelRow, *, include_owners: bool
) -> ParcelDetail:
    identifiers = await _identifiers(session, row.parcel.id)
    owner_names: list[str] = []
    if include_owners:
        owner_names = list(
            await session.scalars(
                select(ParcelOwnership.reported_owner_text)
                .where(ParcelOwnership.parcel_snapshot_id == row.snapshot.id)
                .order_by(ParcelOwnership.reported_owner_text)
            )
        )
    provenance = (
        await session.execute(
            select(SourceDataset, SourceArtifact)
            .join(SourceRecord, SourceRecord.dataset_id == SourceDataset.id)
            .join(SourceArtifact, SourceRecord.artifact_id == SourceArtifact.id)
            .where(SourceRecord.id == row.snapshot.source_record_id)
        )
    ).one()
    dataset, artifact = provenance
    if row.geometry is None:
        raise NotFoundError("Parcel has no current boundary")
    return ParcelDetail(
        **_summary(row, identifiers).model_dump(),
        identifiers=[ParcelIdentifierRead.model_validate(item) for item in identifiers],
        snapshot_id=row.snapshot.id,
        effective_date=row.snapshot.effective_date,
        geometry=row.geometry,
        legal_description=row.snapshot.legal_description,
        land_use_code=row.snapshot.land_use_code,
        land_use_description=row.snapshot.land_use_description,
        assessed_value=row.snapshot.assessed_value,
        market_value=row.snapshot.market_value,
        attributes=row.snapshot.attributes,
        reported_owners=owner_names,
        provenance=ProvenanceSummary(
            source=dataset.name,
            dataset_key=dataset.key,
            dataset_name=dataset.name,
            publisher=dataset.publisher,
            source_url=dataset.source_url,
            effective_date=artifact.effective_date,
            artifact_checksum_sha256=artifact.checksum_sha256,
            limitations=dataset.limitations,
        ),
    )


async def search_parcels(
    session: AsyncSession,
    *,
    query: str,
    state_code: str | None,
    county_fips: str | None,
    limit: int,
    offset: int,
    include_owner_search: bool = False,
) -> list[ParcelSummary]:
    search = query.strip()
    if len(search) < 2:
        raise ValidationError("Search text must contain at least two characters")
    identifier = aliased(ParcelIdentifier)
    pattern = f"%{search}%"
    search_terms = [
        identifier.identifier.ilike(pattern),
        ParcelSnapshot.situs_address.ilike(pattern),
    ]
    statement = _parcel_base_query().outerjoin(identifier, identifier.parcel_id == Parcel.id)
    if include_owner_search:
        owner = aliased(ParcelOwnership)
        statement = statement.outerjoin(owner, owner.parcel_snapshot_id == ParcelSnapshot.id)
        search_terms.append(owner.reported_owner_text.ilike(pattern))
    statement = statement.where(or_(*search_terms))
    if state_code:
        statement = statement.where(Parcel.state_code == state_code.upper())
    if county_fips:
        statement = statement.where(Parcel.county_fips == county_fips)
    statement = (
        statement.distinct()
        .order_by(ParcelSnapshot.situs_address.asc().nulls_last())
        .limit(limit)
        .offset(offset)
    )
    raw_rows = (await session.execute(statement)).all()
    summaries: list[ParcelSummary] = []
    for raw in raw_rows:
        row = ParcelRow(*raw)
        summaries.append(_summary(row, await _identifiers(session, row.parcel.id)))
    return summaries


async def create_workspace(
    session: AsyncSession, payload: CreateWorkspace, identity: str
) -> WorkspaceRead:
    workspace = Workspace(**payload.model_dump())
    session.add(workspace)
    await session.flush()
    session.add(WorkspaceMember(workspace_id=workspace.id, user_subject=identity, role="owner"))
    await session.commit()
    await session.refresh(workspace)
    return WorkspaceRead.model_validate(workspace)


async def require_workspace_access(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    identity: str,
    allowed_roles: frozenset[str],
) -> WorkspaceMember:
    membership = await session.get(WorkspaceMember, (workspace_id, identity))
    if membership is None:
        # Avoid revealing whether a workspace exists to an authenticated non-member.
        raise NotFoundError("Workspace not found")
    if membership.role not in allowed_roles:
        raise ForbiddenError("Workspace role does not permit this action")
    return membership


async def create_site(
    session: AsyncSession, workspace_id: uuid.UUID, payload: CreateSite, identity: str
) -> SiteRead:
    await require_workspace_access(session, workspace_id, identity, WRITE_ROLES)
    site = Site(workspace_id=workspace_id, **payload.model_dump())
    session.add(site)
    await session.commit()
    await session.refresh(site)
    return await get_site(session, workspace_id, site.id, identity)


async def _site_parcels(session: AsyncSession, site_id: uuid.UUID) -> list[SiteParcelRead]:
    result = await session.execute(
        select(SiteParcel, ParcelSnapshot, ParcelIdentifier)
        .join(ParcelSnapshot, SiteParcel.included_snapshot_id == ParcelSnapshot.id)
        .outerjoin(
            ParcelIdentifier,
            and_(
                ParcelIdentifier.parcel_id == SiteParcel.parcel_id,
                ParcelIdentifier.valid_to.is_(None),
            ),
        )
        .where(SiteParcel.site_id == site_id)
        .distinct(SiteParcel.site_id, SiteParcel.parcel_id)
        .order_by(
            SiteParcel.site_id,
            SiteParcel.parcel_id,
            SiteParcel.inclusion_order,
            ParcelIdentifier.namespace,
        )
    )
    return [
        SiteParcelRead(
            parcel_id=membership.parcel_id,
            included_snapshot_id=membership.included_snapshot_id,
            inclusion_order=membership.inclusion_order,
            user_note=membership.user_note,
            identifier=_identifier_read(identifier),
            gis_acres=snapshot.gis_acres,
        )
        for membership, snapshot, identifier in result
    ]


async def _site_read(session: AsyncSession, site: Site) -> SiteRead:
    parcels = await _site_parcels(session, site.id)
    snapshot = (
        await session.get(SiteSnapshot, site.current_snapshot_id)
        if site.current_snapshot_id
        else None
    )
    return SiteRead(
        **{
            column: getattr(site, column)
            for column in (
                "id",
                "workspace_id",
                "name",
                "stage",
                "intended_use",
                "recommendation",
                "notes",
                "version",
                "current_snapshot_id",
                "created_at",
                "updated_at",
            )
        },
        parcel_count=snapshot.parcel_count if snapshot else len(parcels),
        gross_acres=snapshot.gross_acres
        if snapshot
        else sum((p.gis_acres or Decimal(0) for p in parcels), Decimal(0)),
        is_contiguous=snapshot.is_contiguous if snapshot else None,
        parcels=parcels,
    )


async def get_site(
    session: AsyncSession, workspace_id: uuid.UUID, site_id: uuid.UUID, identity: str
) -> SiteRead:
    await require_workspace_access(session, workspace_id, identity, READ_ROLES)
    site = await session.scalar(
        select(Site).where(Site.id == site_id, Site.workspace_id == workspace_id)
    )
    if site is None:
        raise NotFoundError("Site not found")
    return await _site_read(session, site)


async def list_sites(
    session: AsyncSession, workspace_id: uuid.UUID, limit: int, offset: int, identity: str
) -> list[SiteRead]:
    await require_workspace_access(session, workspace_id, identity, READ_ROLES)
    sites = list(
        await session.scalars(
            select(Site)
            .where(Site.workspace_id == workspace_id)
            .order_by(Site.updated_at.desc())
            .limit(limit)
            .offset(offset)
        )
    )
    return [await _site_read(session, site) for site in sites]


async def update_site(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    site_id: uuid.UUID,
    payload: UpdateSite,
    identity: str,
) -> SiteRead:
    await require_workspace_access(session, workspace_id, identity, WRITE_ROLES)
    values = payload.model_dump(exclude={"expected_version"}, exclude_unset=True)
    result = await session.execute(
        update(Site)
        .where(
            Site.id == site_id,
            Site.workspace_id == workspace_id,
            Site.version == payload.expected_version,
        )
        .values(**values, version=Site.version + 1, updated_at=func.now())
        .returning(Site.id)
    )
    if result.scalar_one_or_none() is None:
        exists = await session.scalar(
            select(Site.id).where(Site.id == site_id, Site.workspace_id == workspace_id)
        )
        if exists is None:
            raise NotFoundError("Site not found")
        raise ConflictError("Site changed since it was loaded")
    await session.commit()
    return await get_site(session, workspace_id, site_id, identity)


async def delete_site(
    session: AsyncSession, workspace_id: uuid.UUID, site_id: uuid.UUID, identity: str
) -> None:
    await require_workspace_access(session, workspace_id, identity, ADMIN_ROLES)
    result = await session.execute(
        delete(Site).where(Site.id == site_id, Site.workspace_id == workspace_id)
    )
    if result.rowcount == 0:
        raise NotFoundError("Site not found")
    await session.commit()


async def _require_site_version(
    session: AsyncSession, workspace_id: uuid.UUID, site_id: uuid.UUID, expected: int
) -> Site:
    site = await session.scalar(
        select(Site).where(Site.id == site_id, Site.workspace_id == workspace_id).with_for_update()
    )
    if site is None:
        raise NotFoundError("Site not found")
    if site.version != expected:
        raise ConflictError("Site changed since it was loaded")
    return site


async def add_site_parcel(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    site_id: uuid.UUID,
    parcel_id: uuid.UUID,
    payload: AddSiteParcel,
    identity: str,
) -> SiteRead:
    await require_workspace_access(session, workspace_id, identity, WRITE_ROLES)
    site = await _require_site_version(
        session, workspace_id, site_id, payload.expected_site_version
    )
    parcel = await session.get(Parcel, parcel_id)
    if parcel is None:
        raise NotFoundError("Parcel not found")
    snapshot_id = payload.included_snapshot_id or parcel.current_snapshot_id
    if snapshot_id is None:
        raise ValidationError("Parcel has no current snapshot")
    snapshot = await session.scalar(
        select(ParcelSnapshot).where(
            ParcelSnapshot.id == snapshot_id, ParcelSnapshot.parcel_id == parcel_id
        )
    )
    if snapshot is None:
        raise ValidationError("Snapshot does not belong to parcel")
    if await session.get(SiteParcel, (site_id, parcel_id)) is not None:
        raise ConflictError("Parcel is already part of this site")
    session.add(
        SiteParcel(
            site_id=site_id,
            parcel_id=parcel_id,
            included_snapshot_id=snapshot_id,
            inclusion_order=payload.inclusion_order,
            user_note=payload.user_note,
        )
    )
    site.version += 1
    await session.commit()
    return await get_site(session, workspace_id, site_id, identity)


async def remove_site_parcel(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    site_id: uuid.UUID,
    parcel_id: uuid.UUID,
    expected_site_version: int,
    identity: str,
) -> SiteRead:
    await require_workspace_access(session, workspace_id, identity, WRITE_ROLES)
    site = await _require_site_version(session, workspace_id, site_id, expected_site_version)
    result = await session.execute(
        delete(SiteParcel).where(SiteParcel.site_id == site_id, SiteParcel.parcel_id == parcel_id)
    )
    if result.rowcount == 0:
        raise NotFoundError("Parcel is not part of this site")
    site.version += 1
    await session.commit()
    return await get_site(session, workspace_id, site_id, identity)
