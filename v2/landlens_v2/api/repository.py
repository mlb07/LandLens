from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from geoalchemy2 import Geography
from sqlalchemy import Select, String, and_, delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from landlens_v2.api.errors import ConflictError, ForbiddenError, NotFoundError, ValidationError
from landlens_v2.api.schemas import (
    AddSiteParcel,
    CreateSite,
    CreateWorkspace,
    ParcelDetail,
    ParcelIdentifierRead,
    ParcelScreenerItem,
    ParcelScreenerMetric,
    ParcelScreenerResponse,
    ParcelSummary,
    ProvenanceArtifact,
    ProvenanceSummary,
    SiteParcelRead,
    SiteRead,
    UpdateSite,
    WorkspaceRead,
)
from landlens_v2.db.advisory_lock import (
    acquire_analysis_layer_lock,
    acquire_parcel_inventory_lock,
)
from landlens_v2.db.models import (
    Evidence,
    MetricDefinition,
    Parcel,
    ParcelIdentifier,
    ParcelMetric,
    ParcelMetricContribution,
    ParcelMetricRefreshJob,
    ParcelOwnership,
    ParcelSnapshot,
    Site,
    SiteParcel,
    SiteSnapshot,
    SourceArtifact,
    SourceDataset,
    SourceRecord,
    SourceRecordArtifact,
    UploadedDocument,
    Workspace,
    WorkspaceMember,
)

READ_ROLES = frozenset({"owner", "admin", "member", "viewer"})
WRITE_ROLES = frozenset({"owner", "admin", "member"})
ADMIN_ROLES = frozenset({"owner", "admin"})
MAX_SITE_PARCELS = 500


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


async def _identifiers_for_parcels(
    session: AsyncSession, parcel_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, list[ParcelIdentifier]]:
    if not parcel_ids:
        return {}
    result = await session.scalars(
        select(ParcelIdentifier)
        .where(ParcelIdentifier.parcel_id.in_(parcel_ids))
        .order_by(
            ParcelIdentifier.parcel_id,
            ParcelIdentifier.valid_to.asc().nulls_first(),
            ParcelIdentifier.namespace,
            ParcelIdentifier.identifier,
        )
    )
    grouped: dict[uuid.UUID, list[ParcelIdentifier]] = {}
    for identifier in result:
        grouped.setdefault(identifier.parcel_id, []).append(identifier)
    return grouped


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


def _metric_contribution_provenance(
    contributions: list[tuple[ParcelMetricContribution, SourceRecord, SourceArtifact]],
    fallback_checksums: list[str],
) -> dict[str, Any]:
    """Describe only records linked to this metric; fallback is release-level zero evidence."""
    if not contributions:
        return {
            "source_record_ids": [],
            "source_artifact_ids": [],
            "artifact_checksums": fallback_checksums,
            "contributing_record_count": 0,
            "contributing_records_truncated": False,
        }
    artifacts = {artifact.id: artifact for _, _, artifact in contributions}
    records = {record.id: record for _, record, _ in contributions}
    total = contributions[0][0].total_contributors
    distinct_record_count = len(records)
    return {
        "source_record_ids": list(records),
        "source_artifact_ids": list(artifacts),
        "artifact_checksums": [artifact.checksum_sha256 for artifact in artifacts.values()],
        "contributing_record_count": total,
        "contributing_records_truncated": total > distinct_record_count,
    }


async def may_access_owner_data(session: AsyncSession, identity: str) -> bool:
    """Ownership remains unavailable until parcel-specific authorization exists."""
    del session, identity
    return False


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
    lineage_rows = (
        await session.execute(
            select(SourceRecordArtifact, SourceArtifact)
            .join(SourceArtifact, SourceArtifact.id == SourceRecordArtifact.artifact_id)
            .where(SourceRecordArtifact.source_record_id == row.snapshot.source_record_id)
            .order_by(SourceRecordArtifact.role.desc(), SourceArtifact.id)
        )
    ).all()
    lineage = [
        ProvenanceArtifact(
            role=link.role,
            source_url=dataset.source_url,
            original_filename=linked_artifact.original_filename,
            effective_date=linked_artifact.effective_date,
            artifact_checksum_sha256=linked_artifact.checksum_sha256,
            contributed_fields=list(link.contributed_fields),
        )
        for link, linked_artifact in lineage_rows
    ]
    # Migration 006 backfills geometry lineage. This fallback keeps a partially
    # migrated read explicit instead of losing the legacy primary artifact.
    if not lineage:
        lineage = [
            ProvenanceArtifact(
                role="geometry",
                source_url=dataset.source_url,
                original_filename=artifact.original_filename,
                effective_date=artifact.effective_date,
                artifact_checksum_sha256=artifact.checksum_sha256,
                contributed_fields=["geometry", "gis_acres"],
            )
        ]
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
        land_value=row.snapshot.land_value,
        improvement_value=row.snapshot.improvement_value,
        appraised_value=row.snapshot.appraised_value,
        building_count=row.snapshot.building_count,
        agricultural_exemption=row.snapshot.agricultural_exemption,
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
            artifacts=lineage,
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
    # Kept in the signature for client compatibility, but deliberately ignored:
    # V2 has no parcel-specific entitlement model for ownership data yet.
    del include_owner_search
    search = query.strip()
    if len(search) < 2:
        raise ValidationError("Search text must contain at least two characters")
    if len(search) < 4 and state_code is None and county_fips is None:
        raise ValidationError("Short searches require a state or county filter")
    identifier = aliased(ParcelIdentifier)
    pattern = f"%{search}%"
    search_terms = [
        func.lower(identifier.identifier).like(pattern.lower()),
        func.lower(ParcelSnapshot.situs_address).like(pattern.lower()),
    ]
    statement = _parcel_base_query().outerjoin(identifier, identifier.parcel_id == Parcel.id)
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
    identifier_map = await _identifiers_for_parcels(session, [raw[0].id for raw in raw_rows])
    summaries: list[ParcelSummary] = []
    for raw in raw_rows:
        row = ParcelRow(*raw)
        summaries.append(_summary(row, identifier_map.get(row.parcel.id, [])))
    return summaries


def parcel_screener_statement(
    *,
    state_code: str | None,
    county_fips: str | None,
    min_acres: Decimal | None,
    max_acres: Decimal | None,
    min_unconstrained_acres: Decimal | None,
    max_constraint_percent: Decimal | None,
    min_completeness: Decimal | None,
    metric_filters: dict[str, tuple[str, Any]] | None = None,
    calculation_version: str = "parcel-screen-v2.1",
) -> Select[Any]:
    def core_metric(key: str, name: str):
        return (
            select(
                ParcelMetric.parcel_snapshot_id.label("snapshot_id"),
                ParcelMetric.numeric_value.label("numeric_value"),
                ParcelMetric.updated_at.label("updated_at"),
            )
            .join(
                MetricDefinition,
                ParcelMetric.metric_definition_id == MetricDefinition.id,
            )
            .where(
                MetricDefinition.key == key,
                MetricDefinition.subject_level.in_(("parcel", "both")),
                MetricDefinition.active.is_(True),
                MetricDefinition.version == calculation_version,
                ParcelMetric.calculation_version == calculation_version,
            )
            .subquery(name)
        )

    # Core evidence is optional until the corresponding authoritative layers
    # have been acquired and proved complete. Acreage/county screening must
    # still return canonical parcels, while any requested evidence filter
    # naturally excludes rows whose metric remains unknown.
    unconstrained = core_metric("mapped_unconstrained_acres", "unconstrained_metric")
    constraint_percent = core_metric("unique_constraint_percent", "constraint_metric")
    completeness = core_metric("data_completeness", "completeness_metric")
    statement = (
        select(
            Parcel,
            ParcelSnapshot,
            func.ST_AsGeoJSON(ParcelSnapshot.centroid)
            .cast(type_=ParcelSnapshot.attributes.type)
            .label("centroid"),
            unconstrained.c.numeric_value.label("mapped_unconstrained_acres"),
            constraint_percent.c.numeric_value.label("unique_constraint_percent"),
            completeness.c.numeric_value.label("data_completeness"),
            func.greatest(
                unconstrained.c.updated_at,
                constraint_percent.c.updated_at,
                completeness.c.updated_at,
            ).label("precomputed_at"),
        )
        .join(ParcelSnapshot, Parcel.current_snapshot_id == ParcelSnapshot.id)
        .outerjoin(unconstrained, unconstrained.c.snapshot_id == ParcelSnapshot.id)
        .outerjoin(constraint_percent, constraint_percent.c.snapshot_id == ParcelSnapshot.id)
        .outerjoin(completeness, completeness.c.snapshot_id == ParcelSnapshot.id)
        .where(Parcel.status == "active")
    )
    if state_code:
        statement = statement.where(Parcel.state_code == state_code.upper())
    if county_fips:
        statement = statement.where(Parcel.county_fips == county_fips)
    if min_acres is not None:
        statement = statement.where(ParcelSnapshot.gis_acres >= min_acres)
    if max_acres is not None:
        statement = statement.where(ParcelSnapshot.gis_acres <= max_acres)
    if min_unconstrained_acres is not None:
        statement = statement.where(unconstrained.c.numeric_value >= min_unconstrained_acres)
    if max_constraint_percent is not None:
        statement = statement.where(constraint_percent.c.numeric_value <= max_constraint_percent)
    if min_completeness is not None and min_completeness > 0:
        statement = statement.where(completeness.c.numeric_value >= min_completeness)
    for metric_key, (operator, value) in (metric_filters or {}).items():
        metric = aliased(ParcelMetric)
        definition = aliased(MetricDefinition)
        condition = (
            metric.numeric_value <= value if operator == "max" else metric.text_value == value
        )
        if operator == "bool":
            condition = metric.numeric_value == (1 if value else 0)
        statement = statement.where(
            select(metric.id)
            .join(definition, metric.metric_definition_id == definition.id)
            .where(
                metric.parcel_snapshot_id == ParcelSnapshot.id,
                definition.key == metric_key,
                definition.subject_level.in_(("parcel", "both")),
                definition.active.is_(True),
                metric.calculation_version == calculation_version,
                definition.version == calculation_version,
                condition,
            )
            .exists()
        )
    return statement


def screener_published_metrics_statement(
    snapshot_ids: list[uuid.UUID],
    published_keys: set[str],
    *,
    calculation_version: str,
) -> Select[Any]:
    """Hydrate only currently published parcel-level metric definitions."""

    return (
        select(ParcelMetric, MetricDefinition, Evidence)
        .join(MetricDefinition, ParcelMetric.metric_definition_id == MetricDefinition.id)
        .outerjoin(Evidence, ParcelMetric.evidence_id == Evidence.id)
        .where(
            ParcelMetric.parcel_snapshot_id.in_(snapshot_ids),
            ParcelMetric.calculation_version == calculation_version,
            MetricDefinition.key.in_(published_keys),
            MetricDefinition.version == calculation_version,
            MetricDefinition.active.is_(True),
            MetricDefinition.subject_level.in_(("parcel", "both")),
        )
    )


async def screen_parcels(
    session: AsyncSession,
    *,
    state_code: str | None,
    county_fips: str | None,
    min_acres: Decimal | None,
    max_acres: Decimal | None,
    min_unconstrained_acres: Decimal | None,
    max_constraint_percent: Decimal | None,
    min_completeness: Decimal | None,
    metric_filters: dict[str, tuple[str, Any]] | None,
    calculation_version: str,
    limit: int,
    offset: int,
) -> ParcelScreenerResponse:
    from landlens_v2.enrichment.parcel_refresh import (
        active_layers_for_scope_statement,
        parcel_refresh_fingerprint,
        parcel_refresh_manifest,
    )

    if county_fips is None:
        raise ValidationError("County is required for parcel screening")
    if state_code is None:
        raise ValidationError("State is required for parcel screening")

    await acquire_analysis_layer_lock(session, shared=True)
    await acquire_parcel_inventory_lock(
        session,
        state_code=state_code,
        county_fips=county_fips,
        shared=True,
    )

    latest_refresh_statement = (
        select(ParcelMetricRefreshJob)
        .where(
            ParcelMetricRefreshJob.calculation_version == calculation_version,
            ParcelMetricRefreshJob.status == "succeeded",
            ParcelMetricRefreshJob.county_fips == county_fips,
            ParcelMetricRefreshJob.state_code == state_code.upper(),
        )
        .order_by(ParcelMetricRefreshJob.finished_at.desc())
        .limit(1)
    )
    latest_refresh = await session.scalar(latest_refresh_statement)
    latest_scope = (latest_refresh.input_manifest or {}).get("scope", {}) if latest_refresh else {}
    scope_state = latest_scope.get("state_code")
    if not isinstance(scope_state, str) or len(scope_state) != 2:
        raise ValidationError("Parcel screener metrics are stale; refresh materialized metrics")

    active_layers = (
        await session.execute(active_layers_for_scope_statement(scope_state, county_fips))
    ).all()
    current_refresh_fingerprint = parcel_refresh_fingerprint(
        await parcel_refresh_manifest(session, active_layers, scope_state, county_fips)
    )
    if latest_refresh.input_fingerprint != current_refresh_fingerprint:
        raise ValidationError("Parcel screener metrics are stale; refresh materialized metrics")
    requested_keys = set(metric_filters or {})
    if requested_keys:
        supported = set(
            await session.scalars(
                screener_metric_availability_statement(
                    requested_keys,
                    calculation_version=calculation_version,
                    state_code=state_code,
                    county_fips=county_fips,
                )
            )
        )
        missing = sorted(requested_keys - supported)
        if missing:
            raise ValidationError(
                "Requested filters lack active precomputed metrics: " + ", ".join(missing)
            )
    base = parcel_screener_statement(
        state_code=state_code,
        county_fips=county_fips,
        min_acres=min_acres,
        max_acres=max_acres,
        min_unconstrained_acres=min_unconstrained_acres,
        max_constraint_percent=max_constraint_percent,
        min_completeness=min_completeness,
        metric_filters=metric_filters,
        calculation_version=calculation_version,
    )
    total = await session.scalar(select(func.count()).select_from(base.order_by(None).subquery()))
    rows = (
        await session.execute(
            base.order_by(
                func.coalesce(base.selected_columns.mapped_unconstrained_acres, 0).desc(),
                Parcel.id,
            )
            .limit(limit)
            .offset(offset)
        )
    ).all()
    snapshot_ids = [snapshot.id for _, snapshot, *_ in rows]
    published_keys = requested_keys | {
        "mapped_unconstrained_acres",
        "unique_constraint_percent",
        "data_completeness",
    }
    published_rows = (
        (
            await session.execute(
                screener_published_metrics_statement(
                    snapshot_ids,
                    published_keys,
                    calculation_version=calculation_version,
                )
            )
        ).all()
        if snapshot_ids
        else []
    )
    contribution_rows = (
        (
            await session.execute(
                select(ParcelMetricContribution, SourceRecord, SourceArtifact)
                .join(
                    SourceRecord,
                    ParcelMetricContribution.source_record_id == SourceRecord.id,
                )
                .join(
                    SourceRecordArtifact,
                    SourceRecordArtifact.source_record_id == SourceRecord.id,
                )
                .join(SourceArtifact, SourceRecordArtifact.artifact_id == SourceArtifact.id)
                .where(
                    ParcelMetricContribution.parcel_metric_id.in_(
                        [metric.id for metric, _, _ in published_rows]
                    )
                )
                .order_by(
                    ParcelMetricContribution.parcel_metric_id,
                    ParcelMetricContribution.ordinal,
                )
            )
        ).all()
        if published_rows
        else []
    )
    contributions_by_metric: dict[
        uuid.UUID, list[tuple[ParcelMetricContribution, SourceRecord, SourceArtifact]]
    ] = {}
    for contribution, source_record, artifact in contribution_rows:
        contributions_by_metric.setdefault(contribution.parcel_metric_id, []).append(
            (contribution, source_record, artifact)
        )
    metrics_by_snapshot: dict[uuid.UUID, list[ParcelScreenerMetric]] = {}
    for metric, definition, evidence in published_rows:
        evidence_details = evidence.details if evidence else {}
        contributions = contributions_by_metric.get(metric.id, [])
        provenance = _metric_contribution_provenance(
            contributions, evidence_details.get("artifact_checksums", [])
        )
        metrics_by_snapshot.setdefault(metric.parcel_snapshot_id, []).append(
            ParcelScreenerMetric(
                key=definition.key,
                label=definition.label,
                unit=definition.unit,
                numeric_value=metric.numeric_value,
                text_value=metric.text_value,
                json_value=metric.json_value,
                calculation_version=metric.calculation_version,
                computed_at=metric.updated_at,
                evidence_id=metric.evidence_id,
                effective_date=evidence.effective_date if evidence else None,
                freshness="current" if evidence else "unknown",
                limitation=evidence.limitation if evidence else None,
                source=evidence_details.get("source"),
                dataset_key=evidence_details.get("dataset_key"),
                source_url=evidence_details.get("source_url"),
                artifact_checksums=provenance["artifact_checksums"],
                source_artifact_ids=provenance["source_artifact_ids"],
                method=evidence_details.get("method"),
                source_record_ids=provenance["source_record_ids"],
                contributing_record_count=provenance["contributing_record_count"],
                contributing_records_truncated=provenance["contributing_records_truncated"],
            )
        )
    items: list[ParcelScreenerItem] = []
    identifier_map = await _identifiers_for_parcels(session, [parcel.id for parcel, *_ in rows])
    for parcel, snapshot, centroid, unconstrained, constraint, completeness, precomputed in rows:
        identifiers = identifier_map.get(parcel.id, [])
        summary = _summary(ParcelRow(parcel, snapshot, None, centroid), identifiers)
        items.append(
            ParcelScreenerItem(
                parcel=summary,
                mapped_unconstrained_acres=unconstrained,
                unique_constraint_percent=constraint,
                data_completeness=completeness,
                precomputed_at=precomputed,
                metrics=metrics_by_snapshot.get(snapshot.id, []),
            )
        )
    return ParcelScreenerResponse(items=items, limit=limit, offset=offset, total=total or 0)


def screener_metric_availability_statement(
    metric_keys: set[str],
    *,
    calculation_version: str,
    state_code: str | None,
    county_fips: str | None,
) -> Select[Any]:
    """Return metric keys actually materialized for current parcels in scope."""
    statement = (
        select(MetricDefinition.key)
        .select_from(MetricDefinition)
        .join(ParcelMetric, ParcelMetric.metric_definition_id == MetricDefinition.id)
        .join(ParcelSnapshot, ParcelMetric.parcel_snapshot_id == ParcelSnapshot.id)
        .join(
            Parcel,
            and_(
                Parcel.id == ParcelSnapshot.parcel_id,
                Parcel.current_snapshot_id == ParcelSnapshot.id,
            ),
        )
        .where(
            MetricDefinition.key.in_(metric_keys),
            MetricDefinition.active.is_(True),
            MetricDefinition.subject_level.in_(("parcel", "both")),
            MetricDefinition.version == calculation_version,
            ParcelMetric.calculation_version == calculation_version,
            Parcel.status == "active",
        )
        .distinct()
    )
    if state_code:
        statement = statement.where(Parcel.state_code == state_code.upper())
    if county_fips:
        statement = statement.where(Parcel.county_fips == county_fips)
    return statement


def parcel_tile_statement(
    *, z: int, x: int, y: int, state_code: str | None, county_fips: str | None
) -> Select[Any]:
    bounds = select(func.ST_TileEnvelope(z, x, y).label("geometry")).cte("bounds")
    bounds_4326 = func.ST_Transform(bounds.c.geometry, 4326)
    tolerance_meters = 20 if z <= 10 else 5 if z <= 12 else 0
    rendered_geometry = func.ST_Transform(ParcelSnapshot.geometry, 3857)
    if tolerance_meters:
        rendered_geometry = func.ST_SimplifyPreserveTopology(rendered_geometry, tolerance_meters)
    tile_geometry = func.ST_AsMVTGeom(
        rendered_geometry,
        bounds.c.geometry,
        4096,
        64,
        True,
    )
    features = (
        select(
            func.cast(Parcel.id, String).label("parcel_id"),
            Parcel.state_code,
            Parcel.county_fips,
            ParcelSnapshot.gis_acres,
            tile_geometry.label("geometry"),
        )
        .select_from(Parcel)
        .join(ParcelSnapshot, Parcel.current_snapshot_id == ParcelSnapshot.id)
        .join(
            bounds,
            ParcelSnapshot.geometry.op("&&")(bounds_4326)
            & func.ST_Intersects(ParcelSnapshot.geometry, bounds_4326),
        )
        .where(Parcel.status == "active")
    )
    if state_code:
        features = features.where(Parcel.state_code == state_code.upper())
    if county_fips:
        features = features.where(Parcel.county_fips == county_fips)
    feature_rows = features.order_by(Parcel.id).limit(10_000).cte("features")
    return select(func.ST_AsMVT(feature_rows.table_valued(), "parcels", 4096, "geometry"))


async def parcel_tile(
    session: AsyncSession,
    *,
    z: int,
    x: int,
    y: int,
    state_code: str | None,
    county_fips: str | None,
) -> bytes:
    value = await session.scalar(
        parcel_tile_statement(z=z, x=x, y=y, state_code=state_code, county_fips=county_fips)
    )
    return bytes(value or b"")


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
    if payload.client_site_id is not None:
        values = payload.model_dump()
        created_id = await session.scalar(
            pg_insert(Site)
            .values(workspace_id=workspace_id, **values)
            .on_conflict_do_nothing(index_elements=[Site.workspace_id, Site.client_site_id])
            .returning(Site.id)
        )
        if created_id is None:
            existing = await session.scalar(
                select(Site).where(
                    Site.workspace_id == workspace_id,
                    Site.client_site_id == payload.client_site_id,
                )
            )
            if existing is None:
                raise ConflictError("Concurrent site creation did not resolve; retry")
            comparable = payload.model_dump(exclude={"client_site_id"})
            if any(getattr(existing, key) != value for key, value in comparable.items()):
                raise ConflictError("client_site_id is already bound to a different site payload")
            return await _site_read(session, existing)
        await session.commit()
        return await get_site(session, workspace_id, created_id, identity)
    site = Site(workspace_id=workspace_id, **payload.model_dump())
    session.add(site)
    await session.commit()
    await session.refresh(site)
    return await get_site(session, workspace_id, site.id, identity)


def site_parcels_statement(site_id: uuid.UUID) -> Select[Any]:
    return (
        select(SiteParcel, ParcelSnapshot)
        .join(ParcelSnapshot, SiteParcel.included_snapshot_id == ParcelSnapshot.id)
        .where(SiteParcel.site_id == site_id)
        .order_by(
            SiteParcel.inclusion_order,
            SiteParcel.parcel_id,
        )
    )


async def _site_parcels(session: AsyncSession, site_id: uuid.UUID) -> list[SiteParcelRead]:
    rows = (await session.execute(site_parcels_statement(site_id))).all()
    identifiers = await _identifiers_for_parcels(
        session, [membership.parcel_id for membership, _ in rows]
    )
    items: list[SiteParcelRead] = []
    for membership, snapshot in rows:
        parcel_identifiers = identifiers.get(membership.parcel_id, [])
        items.append(
            SiteParcelRead(
                parcel_id=membership.parcel_id,
                included_snapshot_id=membership.included_snapshot_id,
                inclusion_order=membership.inclusion_order,
                user_note=membership.user_note,
                identifier=_identifier_read(parcel_identifiers[0] if parcel_identifiers else None),
                gis_acres=snapshot.gis_acres,
            )
        )
    return items


async def _site_read(session: AsyncSession, site: Site) -> SiteRead:
    parcels = await _site_parcels(session, site.id)
    stale_parcel_ids = list(
        await session.scalars(
            select(SiteParcel.parcel_id)
            .join(Parcel, SiteParcel.parcel_id == Parcel.id)
            .where(
                SiteParcel.site_id == site.id,
                SiteParcel.included_snapshot_id.is_distinct_from(Parcel.current_snapshot_id),
            )
            .order_by(SiteParcel.parcel_id)
        )
    )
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
                "client_site_id",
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
        has_stale_parcel_snapshots=bool(stale_parcel_ids),
        stale_parcel_ids=stale_parcel_ids,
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
    if "intended_use" in values:
        values.update(current_snapshot_id=None, recommendation=None)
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
    session: AsyncSession,
    workspace_id: uuid.UUID,
    site_id: uuid.UUID,
    expected_client_site_id: uuid.UUID,
    identity: str,
) -> None:
    await require_workspace_access(session, workspace_id, identity, ADMIN_ROLES)
    site = await session.scalar(
        select(Site).where(Site.id == site_id, Site.workspace_id == workspace_id).with_for_update()
    )
    if site is None:
        # Authorized, workspace-scoped idempotency. Resolve the target before
        # touching polymorphic Evidence rows so a workspace A administrator
        # cannot submit a workspace B site UUID and delete its evidence.
        return
    if site.client_site_id != expected_client_site_id:
        raise ConflictError("Canonical site identity does not match the expected client_site_id")
    snapshot_ids = select(SiteSnapshot.id).where(SiteSnapshot.site_id == site_id)
    document_ids = select(UploadedDocument.id).where(UploadedDocument.site_id == site_id)
    await session.execute(
        delete(Evidence).where(
            or_(
                and_(Evidence.subject_type == "site", Evidence.subject_id == site_id),
                and_(
                    Evidence.subject_type == "site_snapshot",
                    Evidence.subject_id.in_(snapshot_ids),
                ),
                and_(
                    Evidence.subject_type == "document",
                    Evidence.subject_id.in_(document_ids),
                ),
            )
        )
    )
    await session.execute(delete(Site).where(Site.id == site_id, Site.workspace_id == workspace_id))
    # DELETE is intentionally idempotent after workspace authorization. This
    # lets a browser safely finish a local/D1 deletion saga after a response
    # is lost or another retry already removed the canonical site, without
    # weakening the non-member workspace-enumeration boundary above.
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
    membership_count = await session.scalar(
        select(func.count()).select_from(SiteParcel).where(SiteParcel.site_id == site_id)
    )
    if (membership_count or 0) >= MAX_SITE_PARCELS:
        raise ValidationError(f"A site may contain at most {MAX_SITE_PARCELS} parcels")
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
    site.current_snapshot_id = None
    site.recommendation = None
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
    site.current_snapshot_id = None
    site.recommendation = None
    await session.commit()
    return await get_site(session, workspace_id, site_id, identity)


async def refresh_site_parcels(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    site_id: uuid.UUID,
    expected_site_version: int,
    identity: str,
) -> SiteRead:
    """Optimistically repin every membership to its canonical current snapshot."""
    await require_workspace_access(session, workspace_id, identity, WRITE_ROLES)
    site = await _require_site_version(session, workspace_id, site_id, expected_site_version)
    stale_count = await session.scalar(
        select(func.count())
        .select_from(SiteParcel)
        .join(Parcel, SiteParcel.parcel_id == Parcel.id)
        .where(
            SiteParcel.site_id == site_id,
            Parcel.current_snapshot_id.is_not(None),
            SiteParcel.included_snapshot_id.is_distinct_from(Parcel.current_snapshot_id),
        )
    )
    if stale_count:
        await session.execute(
            update(SiteParcel)
            .where(
                SiteParcel.site_id == site_id,
                SiteParcel.parcel_id == Parcel.id,
                Parcel.current_snapshot_id.is_not(None),
            )
            .values(included_snapshot_id=Parcel.current_snapshot_id, updated_at=func.now())
        )
        site.version += 1
        site.current_snapshot_id = None
        site.recommendation = None
    await session.commit()
    return await get_site(session, workspace_id, site_id, identity)
