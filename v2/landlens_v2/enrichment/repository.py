from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from geoalchemy2 import Geography
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from landlens_v2.api.errors import ConflictError, NotFoundError, ValidationError
from landlens_v2.api.repository import WRITE_ROLES, require_workspace_access
from landlens_v2.api.schemas import (
    EnrichmentEvidenceRead,
    EnrichmentMetricRead,
    EnrichmentRequest,
    EnrichmentResponse,
    EnrichmentScoreRead,
    EnrichmentSummary,
    ScoreComponentRead,
)
from landlens_v2.db.advisory_lock import (
    acquire_analysis_layer_lock,
    acquire_parcel_inventory_locks,
)
from landlens_v2.db.models import (
    AnalysisJob,
    Evidence,
    MetricDefinition,
    Parcel,
    ParcelOwnership,
    ParcelSnapshot,
    ScoreComponent,
    ScoreProfile,
    ScoreResult,
    Site,
    SiteMetric,
    SiteParcel,
    SiteSnapshot,
    SourceArtifact,
    SourceDataset,
    SourceRecord,
    SpatialFeature,
    SpatialLayer,
)
from landlens_v2.enrichment.calculations import (
    constraint_output_unit,
    constraint_scalar_value,
    distance_meters_divisor,
    merge_partition_metric_values,
    metric_output_unit,
    normalized_aggregation,
    partition_aggregation_strategy,
)
from landlens_v2.enrichment.engine import (
    RESIDENTIAL_PROFILE_DEFINITION,
    ConstraintIntersection,
    EvidenceDomain,
    EvidenceLevel,
    Freshness,
    ResidentialSiteInput,
    screen_residential_site,
)
from landlens_v2.enrichment.layer_contracts import validate_layer_metric_contracts
from landlens_v2.enrichment.metric_definitions import validate_metric_definition_contract

ACRES_PER_SQUARE_METER = Decimal("0.00024710538146717")
ENRICHMENT_CODE_VERSION = "landlens-v2-enrichment-2026-08-12.2"
DEFAULT_EXPECTED_DOMAINS = (
    "parcel",
    "constraints",
    "access",
    "infrastructure",
    "jurisdiction",
    "market",
)
SITE_METRIC_METHODOLOGY = "Deterministic PostGIS assembly enrichment; see analysis job."


async def _metric_definition(
    session: AsyncSession, key: str, label: str, unit: str | None, version: str
) -> MetricDefinition:
    definition = await session.scalar(
        select(MetricDefinition).where(
            MetricDefinition.key == key, MetricDefinition.version == version
        )
    )
    if definition is not None:
        validate_metric_definition_contract(
            definition,
            key=key,
            label=label,
            unit=unit,
            methodology=SITE_METRIC_METHODOLOGY,
            version=version,
        )
    if definition is not None and definition.subject_level == "parcel":
        definition.subject_level = "both"
    if definition is None:
        definition = MetricDefinition(
            key=key,
            label=label,
            unit=unit,
            subject_level="site",
            methodology=SITE_METRIC_METHODOLOGY,
            version=version,
            active=True,
        )
        session.add(definition)
        await session.flush()
    return definition


def site_geometry_statement(site_id: uuid.UUID):
    return (
        select(
            func.ST_Multi(func.ST_UnaryUnion(func.ST_Collect(ParcelSnapshot.geometry))).label(
                "geometry"
            ),
            func.count(SiteParcel.parcel_id).label("parcel_count"),
            func.sum(ParcelSnapshot.appraisal_acres).label("appraisal_acres"),
            func.count(ParcelSnapshot.appraisal_acres).label("appraisal_count"),
        )
        .select_from(SiteParcel)
        .join(ParcelSnapshot, SiteParcel.included_snapshot_id == ParcelSnapshot.id)
        .where(SiteParcel.site_id == site_id)
        .group_by(SiteParcel.site_id)
    )


def site_ownership_statement(site_id: uuid.UUID):
    return (
        select(
            func.count(func.distinct(ParcelOwnership.party_id))
            .filter(ParcelOwnership.party_id.is_not(None))
            .label("party_count"),
            func.count(func.distinct(ParcelOwnership.reported_owner_text))
            .filter(ParcelOwnership.party_id.is_(None))
            .label("reported_owner_count"),
        )
        .select_from(SiteParcel)
        .join(
            ParcelOwnership, ParcelOwnership.parcel_snapshot_id == SiteParcel.included_snapshot_id
        )
        .where(SiteParcel.site_id == site_id)
    )


def site_nearest_distance_statement(layer_id: uuid.UUID, geometry: Any, unit: str = "miles"):
    site_point = func.ST_PointOnSurface(geometry)
    exact_distance = func.ST_Distance(
        func.cast(site_point, Geography(srid=4326)),
        func.cast(SpatialFeature.geometry, Geography(srid=4326)),
    )
    return (
        select(exact_distance / distance_meters_divisor(unit))
        .select_from(SpatialFeature)
        .where(SpatialFeature.layer_id == layer_id)
        .order_by(exact_distance)
        .limit(1)
    )


async def enrich_site(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    site_id: uuid.UUID,
    payload: EnrichmentRequest,
    identity: str,
) -> EnrichmentResponse:
    await require_workspace_access(session, workspace_id, identity, WRITE_ROLES)
    await acquire_analysis_layer_lock(session, shared=True)
    locked_site = await session.scalar(
        select(Site.id)
        .where(Site.id == site_id, Site.workspace_id == workspace_id)
        .with_for_update()
    )
    if locked_site is None:
        raise NotFoundError("Site not found")
    await _acquire_site_parcel_inventory_locks(session, site_id)
    try:
        return await _enrich_site(session, workspace_id, site_id, payload, identity)
    except (ConflictError, NotFoundError):
        raise
    except Exception as exc:
        await session.rollback()
        failed = AnalysisJob(
            workspace_id=workspace_id,
            site_id=site_id,
            requested_by=identity,
            status="failed",
            calculation_version=payload.calculation_version,
            score_profile_key=payload.score_profile_key,
            expected_site_version=payload.expected_site_version,
            started_at=datetime.now(UTC),
            finished_at=datetime.now(UTC),
            error={"type": type(exc).__name__, "message": str(exc)[:500]},
        )
        session.add(failed)
        await session.commit()
        raise


def stale_site_membership_statement(site_id: uuid.UUID):
    """Count pinned snapshots that differ from current, including retired/null parcels."""
    return (
        select(func.count())
        .select_from(SiteParcel)
        .join(Parcel, SiteParcel.parcel_id == Parcel.id)
        .where(
            SiteParcel.site_id == site_id,
            SiteParcel.included_snapshot_id.is_distinct_from(Parcel.current_snapshot_id),
        )
    )


def site_parcel_scopes_statement(site_id: uuid.UUID):
    """Discover immutable member geographies while the parent site row is locked."""

    return (
        select(Parcel.state_code, Parcel.county_fips)
        .join(SiteParcel, SiteParcel.parcel_id == Parcel.id)
        .where(SiteParcel.site_id == site_id)
        .distinct()
        .order_by(Parcel.state_code, Parcel.county_fips)
    )


async def _acquire_site_parcel_inventory_locks(
    session: AsyncSession, site_id: uuid.UUID
) -> tuple[tuple[str, str], ...]:
    scopes = (await session.execute(site_parcel_scopes_statement(site_id))).all()
    return await acquire_parcel_inventory_locks(session, scopes=scopes, shared=True)


async def _enrich_site(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    site_id: uuid.UUID,
    payload: EnrichmentRequest,
    identity: str,
) -> EnrichmentResponse:
    site = await session.scalar(
        select(Site).where(Site.id == site_id, Site.workspace_id == workspace_id).with_for_update()
    )
    if site is None:
        raise NotFoundError("Site not found")
    if site.intended_use != "residential":
        raise ValidationError(
            "The residential-greenfield score profile only supports residential sites"
        )
    membership_count = await session.scalar(
        select(func.count()).select_from(SiteParcel).where(SiteParcel.site_id == site_id)
    )
    if (membership_count or 0) > 500:
        raise ValidationError("Synchronous enrichment supports at most 500 parcels")
    if site.version != payload.expected_site_version:
        raise ConflictError("Site changed since it was loaded")
    stale_membership_count = await session.scalar(stale_site_membership_statement(site_id))
    if stale_membership_count:
        raise ConflictError(
            "Site parcel snapshots are stale; refresh site parcels to current before enrichment"
        )
    input_manifest = await _analysis_input_manifest(
        session, site_id, payload.score_profile_key, payload.calculation_version
    )
    input_fingerprint = _manifest_fingerprint(input_manifest)
    existing = await session.scalar(
        select(AnalysisJob)
        .where(
            AnalysisJob.site_id == site_id,
            AnalysisJob.expected_site_version == payload.expected_site_version,
            AnalysisJob.calculation_version == payload.calculation_version,
            AnalysisJob.score_profile_key == payload.score_profile_key,
            AnalysisJob.input_fingerprint == input_fingerprint,
            AnalysisJob.status == "succeeded",
        )
        .order_by(AnalysisJob.finished_at.desc())
        .limit(1)
    )
    if existing is not None:
        return _job_response(existing, site.version, is_current_inputs=True)

    now = datetime.now(UTC)
    job = AnalysisJob(
        workspace_id=workspace_id,
        site_id=site_id,
        requested_by=identity,
        status="running",
        calculation_version=payload.calculation_version,
        score_profile_key=payload.score_profile_key,
        input_fingerprint=input_fingerprint,
        input_manifest=input_manifest,
        expected_site_version=payload.expected_site_version,
        started_at=now,
    )
    session.add(job)
    await session.flush()
    geometry_row = (await session.execute(site_geometry_statement(site_id))).first()
    if geometry_row is None or geometry_row.geometry is None:
        raise ValidationError("A site must contain at least one parcel before enrichment")
    geometry, parcel_count, appraisal_sum, appraisal_count = geometry_row
    party_count, owner_text_count = (await session.execute(site_ownership_statement(site_id))).one()

    gross_acres = await session.scalar(
        select(
            func.ST_Area(func.cast(geometry, Geography(srid=4326))) * float(ACRES_PER_SQUARE_METER)
        )
    )
    is_contiguous = await session.scalar(
        select(func.ST_NumGeometries(func.ST_Multi(geometry)) == 1)
    )
    snapshot_ids = list(
        await session.scalars(
            select(SiteParcel.included_snapshot_id)
            .where(SiteParcel.site_id == site_id)
            .order_by(SiteParcel.inclusion_order, SiteParcel.parcel_id)
        )
    )
    owner_count = (party_count or 0) + (owner_text_count or 0) or None
    site_snapshot = SiteSnapshot(
        site_id=site_id,
        combined_geometry=geometry,
        gross_acres=gross_acres,
        parcel_count=parcel_count,
        owner_count=owner_count,
        is_contiguous=is_contiguous,
        parcel_snapshot_ids=[str(value) for value in snapshot_ids],
        calculation_version=payload.calculation_version,
    )
    session.add(site_snapshot)
    await session.flush()

    site_geographies = set(
        await session.execute(
            select(Parcel.state_code, Parcel.county_fips)
            .join(SiteParcel, SiteParcel.parcel_id == Parcel.id)
            .where(SiteParcel.site_id == site_id)
            .distinct()
        )
    )

    candidate_layer_rows = (
        await session.execute(
            select(SpatialLayer, SourceDataset)
            .join(SourceDataset, SpatialLayer.dataset_id == SourceDataset.id)
            .where(
                SpatialLayer.active.is_(True),
                SourceDataset.active.is_(True),
                func.coalesce(SpatialLayer.expires_at >= now, True),
            )
            .order_by(SpatialLayer.key)
        )
    ).all()
    layer_rows = [
        (layer, dataset)
        for layer, dataset in candidate_layer_rows
        if _dataset_intersects_site(dataset.coverage, site_geographies)
    ]
    _validate_site_layer_contracts(layer_rows)
    sitewide_metric_keys = _metric_partition_coverage(layer_rows, site_geographies)
    complete_metric_keys = _complete_metric_coverage(layer_rows, site_geographies)
    intersections: list[ConstraintIntersection] = []
    evidence_domains: list[EvidenceDomain] = [
        EvidenceDomain("parcel", EvidenceLevel.CONFIRMED, Freshness.CURRENT)
    ]
    partition_evidence: dict[tuple[str, str], list[EvidenceDomain | None]] = {}
    metric_reads: list[EnrichmentMetricRead] = []
    evidence_reads: list[EnrichmentEvidenceRead] = []
    context: dict[str, Any] = {}
    site_metrics_by_key: dict[str, SiteMetric] = {}
    evidence_by_key: dict[str, Evidence] = {}
    manifest_by_layer = {item["key"]: item for item in (job.input_manifest or {}).get("layers", [])}

    for layer, dataset in layer_rows:
        metric_covers_site = layer.metric_key in sitewide_metric_keys
        layer_manifest = manifest_by_layer.get(layer.key, {})
        aggregation = normalized_aggregation(layer.configuration)
        contributing_query = (
            select(SourceRecord, SourceArtifact)
            .join(SpatialFeature, SpatialFeature.source_record_id == SourceRecord.id)
            .join(SourceArtifact, SourceRecord.artifact_id == SourceArtifact.id)
            .where(SpatialFeature.layer_id == layer.id)
        )
        if aggregation in {"distance_miles", "nearest_distance"}:
            contributing_query = contributing_query.order_by(
                func.ST_Distance(
                    func.cast(func.ST_PointOnSurface(geometry), Geography(srid=4326)),
                    func.cast(SpatialFeature.geometry, Geography(srid=4326)),
                )
            ).limit(1)
        else:
            contributing_query = contributing_query.where(
                func.ST_Intersects(SpatialFeature.geometry, geometry)
            ).order_by(SourceRecord.id)
        contributing_count = await session.scalar(
            select(func.count())
            .select_from(SpatialFeature)
            .where(
                SpatialFeature.layer_id == layer.id,
                func.ST_Intersects(SpatialFeature.geometry, geometry),
            )
        )
        contributing_rows = (await session.execute(contributing_query.limit(100))).all()
        if aggregation in {"distance_miles", "nearest_distance"}:
            contributing_count = len(contributing_rows)
        contributing_records = [
            {
                "source_record_id": str(record.id),
                "source_key": record.source_key,
                "source_artifact_id": str(artifact.id),
                "artifact_checksum_sha256": artifact.checksum_sha256,
            }
            for record, artifact in contributing_rows
        ]
        first_record = contributing_records[0] if contributing_records else None
        clipped = await session.scalar(
            select(
                func.ST_UnaryUnion(
                    func.ST_Collect(func.ST_Intersection(SpatialFeature.geometry, geometry))
                )
            ).where(
                SpatialFeature.layer_id == layer.id,
                func.ST_Intersects(SpatialFeature.geometry, geometry),
            )
        )
        feature_attributes: list[dict[str, Any]] = []
        if aggregation in {"value", "first_text"}:
            feature_attributes = list(
                await session.scalars(
                    select(SpatialFeature.attributes)
                    .where(
                        SpatialFeature.layer_id == layer.id,
                        func.ST_Intersects(SpatialFeature.geometry, geometry),
                    )
                    .order_by(SpatialFeature.source_key)
                    .limit(1)
                )
            )
        elif aggregation in {"count", "any_intersection", "intersection"}:
            # Aggregations need only existence/count, never an unbounded attribute payload.
            feature_attributes = (
                [{"feature_count": int(contributing_count or 0)}] if contributing_count else []
            )
        fresh = layer.expires_at is None or layer.expires_at >= now
        freshness = Freshness.CURRENT if fresh else Freshness.STALE
        level = _evidence_level(layer.evidence_class)
        evidence_domain = layer.configuration.get(
            "evidence_domain", _default_evidence_domain(layer.category)
        )
        partition_details = {
            "layer_key": layer.key,
            "dataset_key": dataset.key,
            "fresh": fresh,
            "layer_input": layer_manifest,
            "contributing_records": contributing_records,
            "contributing_record_count": int(contributing_count or 0),
            "contributing_records_truncated": (contributing_count or 0) > 100,
        }
        partition_confidence = (
            _evidence_confidence(level, freshness)
            if metric_covers_site
            and (first_record or layer.configuration.get("coverage_complete") is True)
            else Decimal(0)
        )
        evidence = evidence_by_key.get(layer.metric_key)
        if evidence is None:
            evidence = Evidence(
                subject_type="site_snapshot",
                subject_id=site_snapshot.id,
                fact_type=layer.metric_key,
                evidence_class=(
                    layer.evidence_class
                    if metric_covers_site
                    and (first_record or layer.configuration.get("coverage_complete") is True)
                    else "unknown"
                ),
                # This is an aggregate parent. Exact partition records/artifacts
                # live in the bounded partition manifest below.
                observed_at=now,
                effective_date=layer.effective_date,
                confidence=partition_confidence,
                limitation=dataset.limitations,
                details={
                    "aggregation_scope": "metric_key_partitions",
                    "partitions": [partition_details],
                    "contributing_records": contributing_records[:100],
                    "contributing_record_count": int(contributing_count or 0),
                    "contributing_records_truncated": (contributing_count or 0) > 100,
                },
            )
            session.add(evidence)
            evidence_by_key[layer.metric_key] = evidence
            await session.flush()
        else:
            _merge_partition_evidence(
                evidence,
                partition_details,
                contributing_records,
                int(contributing_count or 0),
                partition_confidence,
                layer.effective_date,
            )
        evidence_reads.append(
            EnrichmentEvidenceRead(
                fact_type=layer.metric_key,
                evidence_class=evidence.evidence_class,
                source=dataset.name,
                effective_date=layer.effective_date,
                observed_at=now,
                confidence=evidence.confidence,
                fresh=fresh,
                limitation=dataset.limitations,
                dataset_key=dataset.key,
                source_url=dataset.source_url,
                artifact_checksum_sha256=first_record["artifact_checksum_sha256"]
                if first_record
                else None,
                source_record_ids=[
                    uuid.UUID(item["source_record_id"]) for item in contributing_records
                ],
                contributing_record_count=int(contributing_count or 0),
                contributing_records_truncated=(contributing_count or 0) > 100,
            )
        )
        numeric_value: Decimal | None = None
        text_value: str | None = None
        json_value: dict[str, Any] | list[Any] | None = None
        unit = metric_output_unit(
            layer.configuration, layer.metric_key, is_constraint=bool(layer.is_constraint)
        )
        if layer.category == "constraint":
            acres = None
            if not metric_covers_site:
                json_value = {
                    "status": "missing_geography_partition",
                    "interpretation": "unknown_without_full_site_geographic_coverage",
                }
            elif clipped is not None:
                acres = await session.scalar(
                    select(
                        func.ST_Area(func.cast(clipped, Geography(srid=4326)))
                        * float(ACRES_PER_SQUARE_METER)
                    )
                )
                numeric_value = constraint_scalar_value(
                    acres,
                    gross_acres,
                    constraint_output_unit(layer.configuration, layer.metric_key),
                )
            elif (
                layer.configuration.get("coverage_complete") is True
                and layer.metric_key in complete_metric_keys
            ):
                acres = 0.0
                numeric_value = Decimal(0)
            else:
                json_value = {
                    "status": "no_intersection_observed",
                    "interpretation": "unknown_without_confirmed_dataset_coverage",
                }
            intersections.append(
                ConstraintIntersection(
                    key=layer.metric_key,
                    acres=float(acres) if acres is not None else None,
                    evidence=level,
                    freshness=freshness,
                    evidence_domain=evidence_domain,
                    reject_at_or_above_percent=layer.configuration.get(
                        "reject_at_or_above_percent"
                    ),
                )
            )
            partition_evidence.setdefault((layer.metric_key, evidence_domain), []).append(
                EvidenceDomain(evidence_domain, level, freshness) if acres is not None else None
            )
            unit = constraint_output_unit(layer.configuration, layer.metric_key)
        else:
            json_value = feature_attributes
            value_field = layer.configuration.get("value_field")
            context_value: Any = None
            if not metric_covers_site:
                json_value = {
                    "status": "missing_geography_partition",
                    "interpretation": "unknown_without_full_site_geographic_coverage",
                }
            elif aggregation in {"distance_miles", "nearest_distance"}:
                distance = await session.scalar(
                    site_nearest_distance_statement(layer.id, geometry, unit or "miles")
                )
                if distance is not None:
                    numeric_value = Decimal(str(distance))
                    context_value = float(distance)
            elif aggregation == "overlap_percent" and clipped is not None:
                overlap_acres = await session.scalar(
                    select(
                        func.ST_Area(func.cast(clipped, Geography(srid=4326)))
                        * float(ACRES_PER_SQUARE_METER)
                    )
                )
                context_value = min(float(overlap_acres) / float(gross_acres) * 100, 100)
                numeric_value = Decimal(str(context_value))
            elif aggregation == "count":
                if contributing_count:
                    numeric_value = Decimal(contributing_count)
                    context_value = int(contributing_count)
                elif (
                    layer.configuration.get("coverage_complete") is True
                    and layer.metric_key in complete_metric_keys
                ):
                    numeric_value = Decimal(0)
                    context_value = 0
            elif aggregation in {"any_intersection", "intersection"}:
                if feature_attributes:
                    context_value = True
                    numeric_value = Decimal(1)
                elif (
                    layer.configuration.get("coverage_complete") is True
                    and layer.metric_key in complete_metric_keys
                ):
                    context_value = False
                    numeric_value = Decimal(0)
            elif (
                aggregation in {"first_text", "value"}
                and isinstance(value_field, str)
                and feature_attributes
            ):
                candidate = feature_attributes[0].get(value_field)
                if candidate is not None:
                    if isinstance(candidate, int | float) and not isinstance(candidate, bool):
                        numeric_value = Decimal(str(candidate))
                    else:
                        text_value = str(candidate)
                    context_value = candidate
            if context_value is None and numeric_value is None and text_value is None:
                json_value = {
                    "status": "unknown_partition",
                    "interpretation": "no_confirmed_observation_for_partition",
                }
            partition_evidence.setdefault((layer.metric_key, evidence_domain), []).append(
                EvidenceDomain(evidence_domain, level, freshness)
                if context_value is not None
                else None
            )
        definition = await _metric_definition(
            session, layer.metric_key, layer.name, unit, payload.calculation_version
        )
        existing_metric = site_metrics_by_key.get(layer.metric_key)
        if existing_metric is not None:
            try:
                (
                    existing_metric.numeric_value,
                    existing_metric.text_value,
                    existing_metric.json_value,
                ) = merge_partition_metric_values(
                    partition_aggregation_strategy(
                        layer.configuration,
                        is_constraint=bool(layer.is_constraint),
                        metric_key=layer.metric_key,
                    ),
                    existing_metric.numeric_value,
                    existing_metric.text_value,
                    existing_metric.json_value,
                    numeric_value,
                    text_value,
                    json_value,
                )
            except ValueError as exc:
                raise ValidationError(f"Metric {layer.metric_key!r}: {exc}") from exc
            context[layer.metric_key] = _partition_context_value(
                aggregation,
                existing_metric.numeric_value,
                existing_metric.text_value,
                existing_metric.json_value,
            )
            for item in metric_reads:
                if item.key == layer.metric_key:
                    item.numeric_value = existing_metric.numeric_value
                    item.text_value = existing_metric.text_value
                    item.json_value = existing_metric.json_value
                    break
            continue
        site_metric = SiteMetric(
            site_snapshot_id=site_snapshot.id,
            metric_definition_id=definition.id,
            numeric_value=numeric_value,
            text_value=text_value,
            json_value=json_value,
            calculation_version=payload.calculation_version,
            evidence_id=evidence.id,
        )
        session.add(site_metric)
        site_metrics_by_key[layer.metric_key] = site_metric
        context[layer.metric_key] = _partition_context_value(
            aggregation, numeric_value, text_value, json_value
        )
        metric_reads.append(
            EnrichmentMetricRead(
                key=layer.metric_key,
                label=layer.name,
                unit=unit,
                numeric_value=numeric_value,
                text_value=text_value,
                json_value=json_value,
                calculation_version=payload.calculation_version,
            )
        )

    unique_acres: float | None = None
    applicable_constraint_layers = [
        layer
        for layer, _ in layer_rows
        if layer.is_constraint
        and layer.configuration.get("coverage_complete") is True
        and layer.metric_key in complete_metric_keys
    ]
    incomplete_constraint_layers = [
        layer
        for layer, _ in layer_rows
        if layer.is_constraint and layer.configuration.get("coverage_complete") is not True
    ]
    if applicable_constraint_layers and not incomplete_constraint_layers:
        unique_geometry = await session.scalar(
            select(
                func.ST_UnaryUnion(
                    func.ST_Collect(func.ST_Intersection(SpatialFeature.geometry, geometry))
                )
            )
            .select_from(SpatialFeature)
            .where(
                SpatialFeature.layer_id.in_([layer.id for layer in applicable_constraint_layers]),
                func.ST_Intersects(SpatialFeature.geometry, geometry),
            )
        )
        if unique_geometry is not None:
            unique_acres = await session.scalar(
                select(
                    func.ST_Area(func.cast(unique_geometry, Geography(srid=4326)))
                    * float(ACRES_PER_SQUARE_METER)
                )
            )
        else:
            unique_acres = 0.0

    evidence_domains.extend(_complete_partition_evidence_domains(partition_evidence))
    expected_domains = tuple(
        sorted(
            set(DEFAULT_EXPECTED_DOMAINS)
            | {
                layer.configuration.get("evidence_domain", _default_evidence_domain(layer.category))
                for layer, _ in layer_rows
                if layer.expected_for_residential
            }
        )
    )
    engine_input = ResidentialSiteInput(
        gross_gis_acres=float(gross_acres),
        appraisal_acres=float(appraisal_sum) if appraisal_count == parcel_count else None,
        parcel_count=parcel_count,
        owner_count=owner_count,
        is_contiguous=is_contiguous,
        constraint_layers=tuple(_aggregate_constraint_partitions(intersections)),
        mapped_unique_constraint_acres=unique_acres,
        expected_evidence_domains=expected_domains,
        evidence=tuple(_dedupe_domains(evidence_domains)),
        mapped_road_adjacency=_context_bool(context, "mapped_road_adjacency"),
        arterial_distance_miles=_context_number(context, "arterial_distance_miles"),
        water_service_area_context=_context_bool(context, "water_service_area_context"),
        sewer_service_area_context=_context_bool(context, "sewer_service_area_context"),
        jurisdiction_context_available=_context_bool(context, "jurisdiction_context_available"),
        district_boundary_count=_context_integer(context, "district_boundary_count"),
        population_growth_percent=_context_number(context, "population_growth_percent"),
        household_growth_percent=_context_number(context, "household_growth_percent"),
        housing_growth_percent=_context_number(context, "housing_growth_percent"),
        permit_growth_percent=_context_number(context, "permit_growth_percent"),
    )
    await session.flush()
    screened = screen_residential_site(engine_input)
    trace_summary = EnrichmentSummary(
        parcel_count=parcel_count,
        gross_gis_acres=Decimal(str(gross_acres)),
        appraisal_acres=Decimal(str(appraisal_sum)) if appraisal_count == parcel_count else None,
        ownership_count=owner_count,
        is_contiguous=is_contiguous,
        unique_constraint_acres=Decimal(str(unique_acres)) if unique_acres is not None else None,
        mapped_unconstrained_acres=Decimal(str(screened.mapped_unconstrained_acres))
        if screened.mapped_unconstrained_acres is not None
        else None,
        data_completeness=Decimal(str(screened.evidence_completeness_percent / 100)),
        is_full_site_analysis=len(snapshot_ids) == parcel_count,
    )
    summary_metrics = await _persist_summary_metrics(
        session, site_snapshot.id, payload.calculation_version, trace_summary
    )
    parcel_source_rows = (
        await session.execute(
            select(SourceRecord, SourceArtifact)
            .join(SourceArtifact, SourceRecord.artifact_id == SourceArtifact.id)
            .join(ParcelSnapshot, ParcelSnapshot.source_record_id == SourceRecord.id)
            .where(ParcelSnapshot.id.in_(snapshot_ids))
            .order_by(SourceRecord.id)
            .limit(100)
        )
    ).all()
    first_parcel_source = parcel_source_rows[0] if len(parcel_source_rows) == 1 else None
    gross_evidence = Evidence(
        subject_type="site_snapshot",
        subject_id=site_snapshot.id,
        fact_type="gross_gis_acres",
        evidence_class="confirmed",
        source_record_id=first_parcel_source[0].id if first_parcel_source else None,
        source_artifact_id=first_parcel_source[1].id if first_parcel_source else None,
        observed_at=now,
        confidence=1,
        details={
            "method": "PostGIS area of unary union of pinned parcel snapshot geometries",
            "parcel_snapshot_ids": [str(value) for value in snapshot_ids],
            "source_records": [
                {
                    "source_record_id": str(record.id),
                    "source_artifact_id": str(artifact.id),
                    "artifact_checksum_sha256": artifact.checksum_sha256,
                    "artifact_effective_date": _iso_value(artifact.effective_date),
                }
                for record, artifact in parcel_source_rows
            ],
            "source_records_truncated": len(snapshot_ids) > 100,
        },
    )
    session.add(gross_evidence)
    await session.flush()
    summary_metrics["gross_gis_acres"].evidence_id = gross_evidence.id
    evidence_by_key["gross_gis_acres"] = gross_evidence
    if "unique_constraint_acres" in summary_metrics:
        constraint_evidence = Evidence(
            subject_type="site_snapshot",
            subject_id=site_snapshot.id,
            fact_type="unique_constraint_acres",
            evidence_class="confirmed",
            observed_at=now,
            confidence=1,
            details={
                "method": "PostGIS unary union of applicable complete constraint partitions",
                "input_evidence_ids": [
                    str(evidence.id)
                    for key, evidence in evidence_by_key.items()
                    if key not in {"gross_gis_acres"}
                ][:100],
            },
        )
        session.add(constraint_evidence)
        await session.flush()
        summary_metrics["unique_constraint_acres"].evidence_id = constraint_evidence.id
        evidence_by_key["unique_constraint_acres"] = constraint_evidence
    site_metrics_by_key.update(summary_metrics)
    await session.flush()
    profile = await _score_profile(session, payload.score_profile_key, screened.profile_version)
    score_result = ScoreResult(
        site_snapshot_id=site_snapshot.id,
        score_profile_id=profile.id,
        overall_score=screened.attractiveness_score,
        confidence=screened.evidence_completeness_percent / 100,
        recommendation=screened.recommendation.value,
        red_flags=[{"message": item} for item in (*screened.fatal_flaws, *screened.red_flags)],
        missing_inputs=[{"question": item} for item in screened.open_questions],
        calculation_version=payload.calculation_version,
    )
    session.add(score_result)
    await session.flush()
    component_reads: list[ScoreComponentRead] = []
    for component in screened.components:
        references = _component_trace(
            component.key,
            engine_input,
            site_metrics_by_key,
            evidence_by_key,
            component.missing_inputs,
        )
        session.add(
            ScoreComponent(
                score_result_id=score_result.id,
                component_key=component.key,
                score=component.score,
                weight=component.weight,
                explanation=component.explanation,
                metric_references=references,
            )
        )
        component_reads.append(
            ScoreComponentRead(
                key=component.key,
                score=component.score,
                weight=component.weight,
                explanation=component.explanation,
                metric_references=references,
            )
        )

    site.current_snapshot_id = site_snapshot.id
    site.recommendation = screened.recommendation.value
    job.site_snapshot_id = site_snapshot.id
    job.status = "succeeded"
    job.finished_at = datetime.now(UTC)
    summary = trace_summary
    score_read = EnrichmentScoreRead(
        profile=payload.score_profile_key,
        profile_key=payload.score_profile_key,
        profile_version=screened.profile_version,
        overall_score=screened.attractiveness_score,
        confidence=screened.evidence_completeness_percent / 100,
        recommendation=screened.recommendation.value,
        components=component_reads,
        red_flags=[{"message": item} for item in (*screened.fatal_flaws, *screened.red_flags)],
        open_questions=[{"question": item} for item in screened.open_questions],
    )
    job.result_summary = {
        "summary": summary.model_dump(mode="json"),
        "metrics": [item.model_dump(mode="json") for item in metric_reads],
        "evidence": [item.model_dump(mode="json") for item in evidence_reads],
        "score": score_read.model_dump(mode="json"),
    }
    final_manifest = await _analysis_input_manifest(
        session, site_id, payload.score_profile_key, payload.calculation_version
    )
    if _manifest_fingerprint(final_manifest) != input_fingerprint:
        raise ConflictError("Spatial evidence changed during enrichment; retry the analysis")
    await session.commit()
    return _job_response(job, site.version, is_current_inputs=True)


async def latest_enrichment(
    session: AsyncSession, workspace_id: uuid.UUID, site_id: uuid.UUID, identity: str
) -> EnrichmentResponse:
    await require_workspace_access(
        session, workspace_id, identity, frozenset((*WRITE_ROLES, "viewer"))
    )
    await acquire_analysis_layer_lock(session, shared=True)
    site = await session.scalar(
        select(Site).where(Site.id == site_id, Site.workspace_id == workspace_id).with_for_update()
    )
    if site is None:
        raise NotFoundError("Site not found")
    await _acquire_site_parcel_inventory_locks(session, site_id)
    job = await session.scalar(
        select(AnalysisJob)
        .where(AnalysisJob.site_id == site_id, AnalysisJob.status == "succeeded")
        .order_by(AnalysisJob.finished_at.desc())
        .limit(1)
    )
    if job is None:
        raise NotFoundError("No completed enrichment exists for this site")
    current_manifest = await _analysis_input_manifest(
        session, site_id, job.score_profile_key or "residential-greenfield", job.calculation_version
    )
    is_current_inputs = _manifest_fingerprint(current_manifest) == job.input_fingerprint
    return _job_response(job, site.version, is_current_inputs=is_current_inputs)


def _job_response(
    job: AnalysisJob, site_version: int, *, is_current_inputs: bool
) -> EnrichmentResponse:
    result = job.result_summary or {}
    return EnrichmentResponse(
        job=job.id,
        job_id=job.id,
        status=job.status,
        site_snapshot_id=job.site_snapshot_id,
        site_version=job.expected_site_version,
        current_site_version=site_version,
        is_current_site_version=job.expected_site_version == site_version,
        is_current_inputs=is_current_inputs,
        calculation_version=job.calculation_version,
        input_fingerprint=job.input_fingerprint,
        input_manifest=job.input_manifest,
        summary=result.get("summary"),
        metrics=result.get("metrics", []),
        evidence=result.get("evidence", []),
        score=result.get("score"),
    )


async def _score_profile(session: AsyncSession, key: str, version: str) -> ScoreProfile:
    profile = await session.scalar(
        select(ScoreProfile).where(ScoreProfile.name == key, ScoreProfile.version == version)
    )
    if profile is None:
        profile = ScoreProfile(
            name=key,
            intended_use="residential",
            geography_scope={},
            version=version,
            gates=RESIDENTIAL_PROFILE_DEFINITION["recommendation_gates"],
            curves=RESIDENTIAL_PROFILE_DEFINITION,
            active_from=datetime(2026, 1, 1, tzinfo=UTC).date(),
        )
        session.add(profile)
        await session.flush()
    elif not profile.gates and not profile.curves:
        referenced = await session.scalar(
            select(func.count())
            .select_from(ScoreResult)
            .where(ScoreResult.score_profile_id == profile.id)
        )
        if referenced:
            raise ValidationError(
                "Referenced placeholder score profile is immutable; create a new profile version"
            )
        profile.gates = RESIDENTIAL_PROFILE_DEFINITION["recommendation_gates"]
        profile.curves = RESIDENTIAL_PROFILE_DEFINITION
    elif (
        profile.curves != RESIDENTIAL_PROFILE_DEFINITION
        or profile.gates != RESIDENTIAL_PROFILE_DEFINITION["recommendation_gates"]
    ):
        raise ValidationError("Persisted score profile does not match the supported engine version")
    return profile


def _evidence_level(value: str) -> EvidenceLevel:
    return {
        "authoritative": EvidenceLevel.CONFIRMED,
        "confirmed": EvidenceLevel.CONFIRMED,
        "strong": EvidenceLevel.STRONG,
        "context": EvidenceLevel.CONTEXT_ONLY,
        "user_provided": EvidenceLevel.STRONG,
    }.get(value, EvidenceLevel.UNKNOWN)


def _evidence_confidence(level: EvidenceLevel, freshness: Freshness) -> Decimal:
    base = {
        EvidenceLevel.CONFIRMED: Decimal("1"),
        EvidenceLevel.STRONG: Decimal("0.85"),
        EvidenceLevel.CONTEXT_ONLY: Decimal("0.60"),
        EvidenceLevel.UNKNOWN: Decimal("0"),
    }[level]
    return base * (Decimal("1") if freshness == Freshness.CURRENT else Decimal("0.60"))


def _dedupe_domains(domains: list[EvidenceDomain]) -> list[EvidenceDomain]:
    values: dict[str, EvidenceDomain] = {}
    for item in domains:
        previous = values.get(item.domain)
        if previous is None or _evidence_confidence(
            item.level, item.freshness
        ) > _evidence_confidence(previous.level, previous.freshness):
            values[item.domain] = item
    return list(values.values())


def _complete_partition_evidence_domains(
    values: dict[tuple[str, str], list[EvidenceDomain | None]],
) -> list[EvidenceDomain]:
    """Credit a metric/domain only when every applicable partition is usable."""
    complete: list[EvidenceDomain] = []
    for partitions in values.values():
        if partitions and all(item is not None for item in partitions):
            observed = [item for item in partitions if item is not None]
            complete.append(
                min(
                    observed,
                    key=lambda item: _evidence_confidence(item.level, item.freshness),
                )
            )
    return complete


def _aggregate_constraint_partitions(
    intersections: list[ConstraintIntersection],
) -> list[ConstraintIntersection]:
    """Combine disjoint geographic partitions before gates and scoring."""
    grouped: dict[tuple[str, str | None, float | None], list[ConstraintIntersection]] = {}
    for item in intersections:
        grouped.setdefault(
            (item.key, item.evidence_domain, item.reject_at_or_above_percent), []
        ).append(item)
    values = []
    for (key, domain, threshold), parts in grouped.items():
        known = [part.acres for part in parts if part.acres is not None]
        acres = sum(known) if len(known) == len(parts) else None
        values.append(
            ConstraintIntersection(
                key=key,
                acres=acres,
                # A site-wide partitioned metric is only as authoritative as
                # its weakest applicable geography. Using the strongest
                # sibling here would let one confirmed county mask a context-
                # only county when the engine deduplicates evidence domains.
                evidence=min(
                    (part.evidence for part in parts), key=lambda value: _evidence_rank(value)
                ),
                freshness=Freshness.STALE
                if any(part.freshness == Freshness.STALE for part in parts)
                else Freshness.CURRENT,
                evidence_domain=domain,
                reject_at_or_above_percent=threshold,
            )
        )
    return values


def _evidence_rank(value: EvidenceLevel) -> int:
    return {
        EvidenceLevel.UNKNOWN: 0,
        EvidenceLevel.CONTEXT_ONLY: 1,
        EvidenceLevel.STRONG: 2,
        EvidenceLevel.CONFIRMED: 3,
    }[value]


def _merge_partition_evidence(
    evidence: Evidence,
    partition_details: dict[str, Any],
    contributing_records: list[dict[str, Any]],
    contributing_count: int,
    confidence: Decimal,
    effective_date: date | None,
) -> None:
    """Extend one canonical metric Evidence without disconnected/self-referential rows."""
    details = dict(evidence.details or {})
    partitions = list(details.get("partitions", []))
    partitions.append(partition_details)
    combined_records = list(details.get("contributing_records", []))
    combined_records.extend(contributing_records)
    combined_count = int(details.get("contributing_record_count", 0)) + contributing_count
    details.update(
        {
            "partitions": partitions,
            "contributing_records": combined_records[:100],
            "contributing_record_count": combined_count,
            "contributing_records_truncated": combined_count > 100,
        }
    )
    evidence.details = details
    evidence.confidence = min(evidence.confidence, confidence)
    if confidence == 0:
        evidence.evidence_class = "unknown"
    if effective_date and (
        evidence.effective_date is None or effective_date < evidence.effective_date
    ):
        evidence.effective_date = effective_date


def _first_value(context: dict[str, Any], key: str) -> Any:
    return context.get(key)


def _partition_context_value(
    aggregation: str,
    numeric_value: Decimal | None,
    text_value: str | None,
    json_value: Any | None,
) -> Any:
    """Translate the persisted canonical metric value into the scoring input value."""
    if aggregation in {"any_intersection", "intersection"}:
        return numeric_value is not None and numeric_value != 0
    if aggregation == "count":
        return int(numeric_value) if numeric_value is not None else None
    if numeric_value is not None:
        return float(numeric_value)
    if text_value is not None:
        return text_value
    return json_value if json_value not in ([], {}) else None


def _context_bool(context: dict[str, Any], key: str) -> bool | None:
    value = _first_value(context, key)
    return value if isinstance(value, bool) else None


def _context_number(context: dict[str, Any], key: str) -> float | None:
    value = _first_value(context, key)
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def _context_integer(context: dict[str, Any], key: str) -> int | None:
    value = _first_value(context, key)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


_COMPONENT_INPUT_KEYS = {
    "physical_constraints": ("gross_gis_acres", "unique_constraint_acres"),
    "access": ("mapped_road_adjacency", "arterial_distance_miles"),
    "infrastructure_context": (
        "water_service_area_context",
        "sewer_service_area_context",
    ),
    "jurisdiction_context": (
        "jurisdiction_context_available",
        "district_boundary_count",
    ),
    "market_momentum": (
        "population_growth_percent",
        "household_growth_percent",
        "housing_growth_percent",
        "permit_growth_percent",
    ),
}


def _component_trace(
    component_key: str,
    engine_input: ResidentialSiteInput,
    metrics_by_key: dict[str, SiteMetric],
    evidence_by_key: dict[str, Evidence],
    missing_inputs: tuple[str, ...],
) -> list[dict[str, Any]]:
    """Create a persisted, replay-oriented trace for one score component."""
    traces: list[dict[str, Any]] = []
    for input_key in _COMPONENT_INPUT_KEYS[component_key]:
        engine_key = (
            "mapped_unique_constraint_acres"
            if input_key == "unique_constraint_acres"
            else input_key
        )
        value = getattr(engine_input, engine_key)
        metric = metrics_by_key.get(input_key)
        evidence = evidence_by_key.get(input_key)
        traces.append(
            {
                "input_key": input_key,
                "value": value,
                "status": "missing" if value is None else "observed",
                "site_metric_id": str(metric.id) if metric is not None else None,
                "evidence_id": str(metric.evidence_id)
                if metric is not None and metric.evidence_id is not None
                else None,
                "calculation_version": metric.calculation_version if metric is not None else None,
                "evidence_effective_date": _iso_value(evidence.effective_date)
                if evidence is not None
                else None,
                "evidence_observed_at": _iso_value(evidence.observed_at)
                if evidence is not None
                else None,
                "evidence_details": evidence.details if evidence is not None else None,
            }
        )
    traces.append(
        {
            "profile_version": RESIDENTIAL_PROFILE_DEFINITION["profile_version"],
            "component_formula": RESIDENTIAL_PROFILE_DEFINITION["component_formulas"][
                component_key
            ],
            "missing_inputs": list(missing_inputs),
        }
    )
    return traces


def _default_evidence_domain(category: str) -> str:
    return {
        "constraint": "constraints",
        "road": "access",
        "district": "jurisdiction",
        "demographic": "market",
    }[category]


def _dataset_covers_site(coverage: dict[str, Any], site_geographies: set[tuple[str, str]]) -> bool:
    """Honor declared geographic coverage without inventing coverage for another geography."""
    if not coverage:
        return True
    declared_states = coverage.get("states") or coverage.get("state_codes")
    if declared_states is None:
        single_state = coverage.get("state") or coverage.get("state_code")
        declared_states = [single_state] if single_state else None
    declared_counties = coverage.get("county_fips") or coverage.get("counties")
    if isinstance(declared_states, str):
        declared_states = [declared_states]
    if isinstance(declared_counties, str):
        declared_counties = [declared_counties]
    state_set = {str(value).upper() for value in declared_states or []}
    county_set = {str(value) for value in declared_counties or []}
    return all(
        (not state_set or state.upper() in state_set) and (not county_set or county in county_set)
        for state, county in site_geographies
    )


def _dataset_intersects_site(
    coverage: dict[str, Any], site_geographies: set[tuple[str, str]]
) -> bool:
    return any(_dataset_covers_site(coverage, {geography}) for geography in site_geographies)


def _complete_metric_coverage(
    layers: list[tuple[SpatialLayer, SourceDataset]],
    site_geographies: set[tuple[str, str]],
) -> set[str]:
    """Metric keys whose complete partitions collectively cover the whole site."""
    covered: dict[str, set[tuple[str, str]]] = {}
    for layer, dataset in layers:
        if layer.configuration.get("coverage_complete") is not True:
            continue
        covered.setdefault(layer.metric_key, set()).update(
            geography
            for geography in site_geographies
            if _dataset_covers_site(dataset.coverage, {geography})
        )
    return {key for key, geographies in covered.items() if geographies == site_geographies}


def _metric_partition_coverage(
    layers: list[tuple[SpatialLayer, SourceDataset]],
    site_geographies: set[tuple[str, str]],
) -> set[str]:
    """Metric keys whose configured partitions collectively cover every site geography.

    This is distinct from ``coverage_complete``: a layer can report a positive
    observation without proving authoritative absence, but a value is never
    presented as site-wide when an entire county/state partition is missing.
    """
    covered: dict[str, set[tuple[str, str]]] = {}
    for layer, dataset in layers:
        covered.setdefault(layer.metric_key, set()).update(
            geography
            for geography in site_geographies
            if _dataset_covers_site(dataset.coverage, {geography})
        )
    return {key for key, geographies in covered.items() if geographies == site_geographies}


def _validate_site_layer_contracts(
    layers: list[tuple[SpatialLayer, SourceDataset]],
) -> None:
    try:
        validate_layer_metric_contracts(layers)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc


async def _analysis_input_manifest(
    session: AsyncSession,
    site_id: uuid.UUID,
    score_profile_key: str = "residential-greenfield",
    calculation_version: str = "residential-v2.1",
) -> dict[str, Any]:
    membership_rows = (
        await session.execute(
            select(
                SiteParcel.parcel_id,
                SiteParcel.included_snapshot_id,
                Parcel.current_snapshot_id,
            )
            .join(Parcel, SiteParcel.parcel_id == Parcel.id)
            .where(SiteParcel.site_id == site_id)
            .order_by(SiteParcel.parcel_id)
        )
    ).all()
    snapshot_ids = sorted(str(row.included_snapshot_id) for row in membership_rows)
    site_geographies = set(
        await session.execute(
            select(Parcel.state_code, Parcel.county_fips)
            .join(SiteParcel, SiteParcel.parcel_id == Parcel.id)
            .where(SiteParcel.site_id == site_id)
            .distinct()
        )
    )
    layer_rows = (
        await session.execute(
            select(SpatialLayer, SourceDataset)
            .join(SourceDataset, SpatialLayer.dataset_id == SourceDataset.id)
            .where(
                SpatialLayer.active.is_(True),
                SourceDataset.active.is_(True),
                func.coalesce(SpatialLayer.expires_at >= func.now(), True),
            )
            .order_by(SpatialLayer.key)
        )
    ).all()
    layers: list[dict[str, Any]] = []
    for layer, dataset in layer_rows:
        if not _dataset_intersects_site(dataset.coverage, site_geographies):
            continue
        artifact_rows = (
            (
                await session.execute(
                    select(SourceArtifact)
                    .join(SourceRecord, SourceRecord.artifact_id == SourceArtifact.id)
                    .join(SpatialFeature, SpatialFeature.source_record_id == SourceRecord.id)
                    .where(SpatialFeature.layer_id == layer.id)
                    .distinct()
                    .order_by(SourceArtifact.id)
                )
            )
            .scalars()
            .all()
        )
        artifacts = [
            {
                "source_artifact_id": str(artifact.id),
                "artifact_checksum_sha256": artifact.checksum_sha256,
                "artifact_effective_date": _iso_value(artifact.effective_date),
                "original_filename": artifact.original_filename,
            }
            for artifact in artifact_rows
        ]
        layers.append(
            {
                "key": layer.key,
                "dataset_id": str(dataset.id),
                "dataset_key": dataset.key,
                "dataset_name": dataset.name,
                "publisher": dataset.publisher,
                "source_url": dataset.source_url,
                "coverage": dataset.coverage,
                "limitations": dataset.limitations,
                "license_name": dataset.license_name,
                "license_url": dataset.license_url,
                "effective_date": _iso_value(layer.effective_date),
                "expires_at": _iso_value(layer.expires_at),
                "updated_at": _iso_value(layer.updated_at),
                "configuration": layer.configuration,
                "artifacts": artifacts,
            }
        )
    profile_payload = {
        "key": score_profile_key,
        "version": RESIDENTIAL_PROFILE_DEFINITION["profile_version"],
        "definition": RESIDENTIAL_PROFILE_DEFINITION,
    }
    return {
        "parcel_snapshot_ids": snapshot_ids,
        "parcel_snapshot_bindings": [
            {
                "parcel_id": str(row.parcel_id),
                "included_snapshot_id": str(row.included_snapshot_id),
                "current_snapshot_id": str(row.current_snapshot_id)
                if row.current_snapshot_id
                else None,
                "is_current": row.included_snapshot_id == row.current_snapshot_id,
            }
            for row in membership_rows
        ],
        "layers": layers,
        "score_profile": profile_payload,
        "score_profile_hash": _manifest_fingerprint(profile_payload),
        "calculation_version": calculation_version,
        "calculation_code_version": ENRICHMENT_CODE_VERSION,
    }


def _iso_value(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def _manifest_fingerprint(manifest: dict[str, Any]) -> str:
    payload = json.dumps(
        manifest,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(payload.encode()).hexdigest()


async def _persist_summary_metrics(
    session: AsyncSession,
    snapshot_id: uuid.UUID,
    version: str,
    summary: EnrichmentSummary,
) -> dict[str, SiteMetric]:
    values = (
        ("gross_gis_acres", "Gross GIS acres", "acres", summary.gross_gis_acres),
        ("appraisal_acres", "Appraisal acres", "acres", summary.appraisal_acres),
        ("parcel_count", "Parcel count", "count", Decimal(summary.parcel_count)),
        ("ownership_count", "Ownership count", "count", summary.ownership_count),
        ("is_contiguous", "Contiguous assembly", None, summary.is_contiguous),
        (
            "unique_constraint_acres",
            "Unique mapped constraint acres",
            "acres",
            summary.unique_constraint_acres,
        ),
        (
            "mapped_unconstrained_acres",
            "Mapped unconstrained acres",
            "acres",
            summary.mapped_unconstrained_acres,
        ),
        ("data_completeness", "Evidence completeness", "ratio", summary.data_completeness),
    )
    persisted: dict[str, SiteMetric] = {}
    for key, label, unit, value in values:
        if value is None:
            continue
        definition = await _metric_definition(session, key, label, unit, version)
        numeric_value = Decimal(int(value)) if isinstance(value, bool) else Decimal(value)
        metric = SiteMetric(
            site_snapshot_id=snapshot_id,
            metric_definition_id=definition.id,
            numeric_value=numeric_value,
            calculation_version=version,
        )
        session.add(metric)
        persisted[key] = metric
    return persisted
