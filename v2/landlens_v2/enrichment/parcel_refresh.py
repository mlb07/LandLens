from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from datetime import UTC, datetime

from sqlalchemy import (
    Numeric,
    and_,
    case,
    cast,
    delete,
    false,
    func,
    literal,
    or_,
    select,
    text,
    true,
    update,
)
from sqlalchemy.dialects.postgresql import UUID, insert
from sqlalchemy.ext.asyncio import AsyncSession

from landlens_v2.db.advisory_lock import (
    acquire_analysis_layer_lock,
    acquire_parcel_inventory_lock,
    acquire_parcel_refresh_lock,
)
from landlens_v2.db.models import (
    Evidence,
    MetricDefinition,
    Parcel,
    ParcelInventoryRevision,
    ParcelMetric,
    ParcelMetricContribution,
    ParcelMetricRefreshJob,
    ParcelRelationship,
    ParcelSnapshot,
    SiteMetric,
    SourceArtifact,
    SourceDataset,
    SourceDatasetCoverageScope,
    SourceRecord,
    SpatialFeature,
    SpatialLayer,
    SpatialLayerArtifact,
)
from landlens_v2.db.session import get_session_factory
from landlens_v2.enrichment.calculations import (
    distance_meters_divisor,
    metric_output_unit,
    normalized_aggregation,
)
from landlens_v2.enrichment.layer_contracts import (
    validate_layer_metric_contracts as _validate_layer_metric_contracts,
)
from landlens_v2.enrichment.metric_definitions import validate_metric_definition_contract

REFRESH_VERSION = "parcel-screen-v2.1"
REFRESH_CODE_VERSION = "landlens-v2-parcel-refresh-2026-08-13.4"
PARCEL_METRIC_METHODOLOGY = "Set-based PostGIS intersection against configured spatial layer."


def _uuid_literal(value):
    """Bind UUID values with an explicit PostgreSQL type inside nested SELECTs."""

    return literal(value, type_=UUID(as_uuid=True))


def _normalized_scope(state_code: str, county_fips: str) -> tuple[str, str]:
    state = state_code.strip().upper()
    county = county_fips.strip()
    if len(state) != 2 or not state.isalpha():
        raise ValueError("state_code must contain exactly two letters")
    if len(county) != 5 or not county.isdigit():
        raise ValueError("county_fips must contain exactly five digits")
    return state, county


def _parcel_scope_condition(state_code: str, county_fips: str):
    state, county = _normalized_scope(state_code, county_fips)
    return and_(Parcel.state_code == state, Parcel.county_fips == county)


def _coverage_values(coverage: dict, plural: str, singular: str) -> list[str]:
    values = coverage.get(plural)
    if values is None:
        value = coverage.get(singular)
        values = [value] if value else []
    if isinstance(values, str):
        values = [values]
    return [str(value) for value in values or []]


def coverage_includes_scope(coverage: dict, state_code: str, county_fips: str) -> bool:
    """Whether a dataset's declared coverage can contribute to one county refresh."""
    state, county = _normalized_scope(state_code, county_fips)
    states = [value.upper() for value in _coverage_values(coverage, "state_codes", "state")]
    if not states:
        states = [value.upper() for value in _coverage_values(coverage, "states", "state_code")]
    counties = _coverage_values(coverage, "county_fips", "county_fips")
    if not counties:
        counties = _coverage_values(coverage, "counties", "county")
    return (not states or state in states) and (not counties or county in counties)


def layers_for_scope(
    layers: list[tuple[SpatialLayer, SourceDataset]], state_code: str, county_fips: str
) -> list[tuple[SpatialLayer, SourceDataset]]:
    return [
        (layer, dataset)
        for layer, dataset in layers
        if coverage_includes_scope(dataset.coverage or {}, state_code, county_fips)
    ]


def active_layers_for_scope_statement(state_code: str, county_fips: str):
    """Select only active, unexpired layers that can contribute to one county."""

    state, county = _normalized_scope(state_code, county_fips)
    scope_match = or_(
        and_(
            SourceDatasetCoverageScope.state_code == state,
            SourceDatasetCoverageScope.county_fips == county,
        ),
        and_(
            SourceDatasetCoverageScope.state_code == state,
            SourceDatasetCoverageScope.county_fips.is_(None),
        ),
        and_(
            SourceDatasetCoverageScope.state_code.is_(None),
            SourceDatasetCoverageScope.county_fips == county,
        ),
        and_(
            SourceDatasetCoverageScope.state_code.is_(None),
            SourceDatasetCoverageScope.county_fips.is_(None),
        ),
    )
    return (
        select(SpatialLayer, SourceDataset)
        .join(SourceDataset, SpatialLayer.dataset_id == SourceDataset.id)
        .join(
            SourceDatasetCoverageScope,
            SourceDatasetCoverageScope.dataset_id == SourceDataset.id,
        )
        .where(
            SpatialLayer.active.is_(True),
            SourceDataset.active.is_(True),
            or_(SpatialLayer.expires_at.is_(None), SpatialLayer.expires_at >= func.now()),
            scope_match,
        )
        .order_by(SpatialLayer.key)
    )


def _layer_inventory_condition(layer: SpatialLayer, scope_extent):
    """Return the release inventory needed for truthful metric evidence."""
    if (
        normalized_aggregation(layer.configuration) in {"distance_miles", "nearest_distance"}
        or layer.configuration.get("coverage_complete") is True
    ):
        return true()
    return SpatialFeature.geometry.op("&&")(scope_extent)


def parcel_inventory_statement(state_code: str, county_fips: str):
    """O(1) county release token advanced by successful canonical publication."""
    state, county = _normalized_scope(state_code, county_fips)
    return select(
        ParcelInventoryRevision.revision,
        ParcelInventoryRevision.last_ingestion_job_id,
        ParcelInventoryRevision.published_at,
    ).where(
        ParcelInventoryRevision.state_code == state,
        ParcelInventoryRevision.county_fips == county,
    )


async def parcel_refresh_manifest(
    session: AsyncSession,
    layers: list[tuple[SpatialLayer, SourceDataset]],
    state_code: str,
    county_fips: str,
) -> dict:
    state_code, county_fips = _normalized_scope(state_code, county_fips)
    inventory = (
        await session.execute(parcel_inventory_statement(state_code, county_fips))
    ).one_or_none()
    values = []
    for layer, dataset in layers:
        values.append(
            {
                "layer_key": layer.key,
                "metric_key": layer.metric_key,
                "updated_at": layer.updated_at.isoformat() if layer.updated_at else None,
                "effective_date": layer.effective_date.isoformat()
                if layer.effective_date
                else None,
                "expires_at": layer.expires_at.isoformat() if layer.expires_at else None,
                "configuration": layer.configuration,
                "dataset_key": dataset.key,
                "dataset_active": dataset.active,
                "coverage": dataset.coverage,
                "limitations": dataset.limitations,
                # Spatial ingestion advances updated_at in the same transaction
                # as every feature publication. This O(1) revision replaces a
                # request-time full feature/artifact rehash, which is not viable
                # for national nearest-distance layers.
                "publication_revision": layer.updated_at.isoformat() if layer.updated_at else None,
            }
        )
    return {
        "code_version": REFRESH_CODE_VERSION,
        "scope": {"state_code": state_code, "county_fips": county_fips},
        "parcel_inventory": {
            "release_revision": int(inventory.revision) if inventory else 0,
            "last_ingestion_job_id": (
                str(inventory.last_ingestion_job_id)
                if inventory and inventory.last_ingestion_job_id
                else None
            ),
            "published_at": (
                inventory.published_at.isoformat() if inventory and inventory.published_at else None
            ),
        },
        "layers": values,
    }


def parcel_refresh_fingerprint(manifest: dict) -> str:
    return hashlib.sha256(
        json.dumps(manifest, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()


def _parcel_metric_insert_statement(rows, value_column: str):
    """Build a bulk metric insert with a distinct database UUID for every row.

    SQLAlchemy evaluates Python-side defaults once for INSERT ... SELECT, which
    would broadcast one uuid.uuid4() value across the entire result set. Keep
    UUID creation inside PostgreSQL and disable implicit client defaults so this
    invariant holds for every parcel metric bulk materialization.
    """

    source = rows.subquery("parcel_metric_rows")
    columns = list(source.c)
    identified_rows = select(
        func.gen_random_uuid().label("id"),
        cast(columns[0], ParcelMetric.parcel_snapshot_id.type),
        cast(columns[1], ParcelMetric.metric_definition_id.type),
        cast(columns[2], getattr(ParcelMetric, value_column).type),
        cast(columns[3], ParcelMetric.calculation_version.type),
        cast(columns[4], ParcelMetric.evidence_id.type),
    )
    return insert(ParcelMetric).from_select(
        [
            "id",
            "parcel_snapshot_id",
            "metric_definition_id",
            value_column,
            "calculation_version",
            "evidence_id",
        ],
        identified_rows,
        include_defaults=False,
    )


def constraint_metric_rows_statement(
    layer_id,
    metric_definition_id,
    version: str,
    unit: str = "acres",
    coverage: dict | None = None,
    coverage_complete: bool = False,
    evidence_id=None,
    *,
    state_code: str,
    county_fips: str,
):
    intersection = func.ST_UnaryUnion(
        func.ST_Collect(func.ST_Intersection(ParcelSnapshot.geometry, SpatialFeature.geometry))
    )
    acres = func.coalesce(
        func.ST_Area(func.cast(intersection, Geography(srid=4326))) * 0.00024710538146717,
        0,
    )
    value = (
        func.least(acres / func.nullif(ParcelSnapshot.gis_acres, 0) * 100, 100)
        if unit == "percent"
        else acres
    )
    statement = (
        select(
            ParcelSnapshot.id.label("parcel_snapshot_id"),
            _uuid_literal(metric_definition_id).label("metric_definition_id"),
            value.label("numeric_value"),
            literal(version).label("calculation_version"),
            _uuid_literal(evidence_id).label("evidence_id"),
        )
        .select_from(Parcel)
        .join(ParcelSnapshot, Parcel.current_snapshot_id == ParcelSnapshot.id)
        .where(
            Parcel.status == "active",
            _parcel_scope_condition(state_code, county_fips),
            _parcel_coverage_condition(coverage or {}),
        )
    )
    feature_join = and_(
        SpatialFeature.layer_id == layer_id,
        func.ST_Intersects(ParcelSnapshot.geometry, SpatialFeature.geometry),
    )
    statement = (
        statement.outerjoin(SpatialFeature, feature_join)
        if coverage_complete
        else statement.join(SpatialFeature, feature_join)
    )
    return statement.group_by(ParcelSnapshot.id)


def _parcel_coverage_condition(coverage: dict):
    states = coverage.get("states") or coverage.get("state_codes")
    if states is None:
        state = coverage.get("state") or coverage.get("state_code")
        states = [state] if state else []
    counties = coverage.get("county_fips") or coverage.get("counties") or []
    if isinstance(states, str):
        states = [states]
    if isinstance(counties, str):
        counties = [counties]
    conditions = []
    if states:
        conditions.append(Parcel.state_code.in_([str(value).upper() for value in states]))
    if counties:
        conditions.append(Parcel.county_fips.in_([str(value) for value in counties]))
    return and_(*conditions) if conditions else true()


def nearest_metric_rows_statement(
    layer_id,
    metric_definition_id,
    version: str,
    coverage: dict | None = None,
    evidence_id=None,
    unit: str = "miles",
    *,
    state_code: str,
    county_fips: str,
):
    parcel_geography = func.cast(ParcelSnapshot.centroid, Geography(srid=4326))
    feature_geography = func.cast(SpatialFeature.geometry, Geography(srid=4326))
    shortlist = (
        select(
            SpatialFeature.geometry.label("geometry"),
            SpatialFeature.source_key.label("source_key"),
        )
        .where(SpatialFeature.layer_id == layer_id)
        .order_by(feature_geography.op("<->")(parcel_geography))
        .limit(32)
        .lateral("nearest_candidates")
    )
    exact_distance = func.ST_Distance(
        parcel_geography,
        func.cast(shortlist.c.geometry, Geography(srid=4326)),
    )
    nearest = (
        select(exact_distance.label("distance_meters"))
        .select_from(shortlist)
        .order_by(exact_distance, shortlist.c.source_key)
        .limit(1)
        .lateral("nearest_feature")
    )
    distance_value = nearest.c.distance_meters / distance_meters_divisor(unit)
    return (
        select(
            ParcelSnapshot.id,
            _uuid_literal(metric_definition_id),
            distance_value,
            literal(version),
            _uuid_literal(evidence_id),
        )
        .select_from(Parcel)
        .join(ParcelSnapshot, Parcel.current_snapshot_id == ParcelSnapshot.id)
        .join(nearest, true())
        .where(
            Parcel.status == "active",
            _parcel_scope_condition(state_code, county_fips),
            ParcelSnapshot.centroid.is_not(None),
            _parcel_coverage_condition(coverage or {}),
        )
    )


def metric_contribution_rows_statement(
    layer_id,
    metric_definition_id,
    version: str,
    aggregation: str,
    value_field: str | None = None,
    *,
    state_code: str,
    county_fips: str,
):
    """Return the bounded source records that actually produced each materialized value."""
    metric_base = (
        select(
            ParcelMetric.id.label("parcel_metric_id"),
            ParcelSnapshot.geometry.label("parcel_geometry"),
            ParcelSnapshot.centroid.label("parcel_centroid"),
        )
        .join(ParcelSnapshot, ParcelMetric.parcel_snapshot_id == ParcelSnapshot.id)
        .join(Parcel, ParcelSnapshot.parcel_id == Parcel.id)
        .where(
            ParcelMetric.metric_definition_id == metric_definition_id,
            ParcelMetric.calculation_version == version,
            _parcel_scope_condition(state_code, county_fips),
        )
        .subquery("materialized_metric")
    )
    if aggregation in {"distance_miles", "nearest_distance"}:
        parcel_geography = func.cast(metric_base.c.parcel_centroid, Geography(srid=4326))
        feature_geography = func.cast(SpatialFeature.geometry, Geography(srid=4326))
        shortlist = (
            select(
                SpatialFeature.source_record_id.label("source_record_id"),
                SpatialFeature.geometry.label("geometry"),
                SpatialFeature.source_key.label("source_key"),
            )
            .where(
                SpatialFeature.layer_id == layer_id,
                SpatialFeature.source_record_id.is_not(None),
            )
            .order_by(feature_geography.op("<->")(parcel_geography), SpatialFeature.source_key)
            .limit(32)
            .lateral("contribution_candidates")
        )
        distance = func.ST_Distance(
            parcel_geography, func.cast(shortlist.c.geometry, Geography(srid=4326))
        )
        contributing = (
            select(shortlist.c.source_record_id)
            .select_from(shortlist)
            .order_by(distance, shortlist.c.source_key)
            .limit(1)
            .lateral("contributing_feature")
        )
        return (
            select(
                metric_base.c.parcel_metric_id,
                contributing.c.source_record_id,
                literal(1).label("ordinal"),
                literal(1).label("total_contributors"),
            )
            .select_from(metric_base)
            .join(contributing, true())
            .where(metric_base.c.parcel_centroid.is_not(None))
        )

    if aggregation in {"first_text", "value"}:
        if not value_field:
            return select(
                metric_base.c.parcel_metric_id,
                SourceRecord.id.label("source_record_id"),
                literal(1).label("ordinal"),
                literal(1).label("total_contributors"),
            ).where(false())
        retained_value = SpatialFeature.attributes[value_field].astext
        contributing = (
            select(SpatialFeature.source_record_id.label("source_record_id"))
            .where(
                SpatialFeature.layer_id == layer_id,
                SpatialFeature.source_record_id.is_not(None),
                func.ST_Intersects(metric_base.c.parcel_geometry, SpatialFeature.geometry),
            )
            # Metric materialization uses MIN(value); this tie-break makes its
            # source deterministic without claiming every intersecting record.
            .order_by(retained_value.asc().nulls_last(), SpatialFeature.source_key)
            .limit(1)
            .lateral("contributing_feature")
        )
        return (
            select(
                metric_base.c.parcel_metric_id,
                contributing.c.source_record_id,
                literal(1).label("ordinal"),
                literal(1).label("total_contributors"),
            )
            .select_from(metric_base)
            .join(contributing, true())
        )

    distinct_records = (
        select(
            metric_base.c.parcel_metric_id,
            SpatialFeature.source_record_id,
            func.min(SpatialFeature.source_key).label("source_key"),
        )
        .select_from(metric_base)
        .join(
            SpatialFeature,
            and_(
                SpatialFeature.layer_id == layer_id,
                SpatialFeature.source_record_id.is_not(None),
                func.ST_Intersects(metric_base.c.parcel_geometry, SpatialFeature.geometry),
            ),
        )
        .group_by(metric_base.c.parcel_metric_id, SpatialFeature.source_record_id)
        .subquery("distinct_metric_contributors")
    )
    ranked = select(
        distinct_records.c.parcel_metric_id,
        distinct_records.c.source_record_id,
        func.row_number()
        .over(
            partition_by=distinct_records.c.parcel_metric_id,
            order_by=(distinct_records.c.source_key, distinct_records.c.source_record_id),
        )
        .label("ordinal"),
        func.count()
        .over(partition_by=distinct_records.c.parcel_metric_id)
        .label("total_contributors"),
    ).subquery("ranked_metric_contributors")
    return select(ranked).where(ranked.c.ordinal <= 100)


def derived_metric_contribution_rows_statement(
    layer_ids: list,
    metric_definition_id,
    version: str,
    *,
    state_code: str,
    county_fips: str,
):
    """Bound actual intersecting records behind a union-derived parcel metric."""
    metric_base = (
        select(
            ParcelMetric.id.label("parcel_metric_id"),
            ParcelSnapshot.geometry.label("parcel_geometry"),
        )
        .join(ParcelSnapshot, ParcelMetric.parcel_snapshot_id == ParcelSnapshot.id)
        .join(Parcel, ParcelSnapshot.parcel_id == Parcel.id)
        .where(
            ParcelMetric.metric_definition_id == metric_definition_id,
            ParcelMetric.calculation_version == version,
            _parcel_scope_condition(state_code, county_fips),
        )
        .subquery("derived_materialized_metric")
    )
    records = (
        select(
            metric_base.c.parcel_metric_id,
            SpatialFeature.source_record_id,
            func.min(SpatialFeature.source_key).label("source_key"),
        )
        .select_from(metric_base)
        .join(
            SpatialFeature,
            and_(
                SpatialFeature.layer_id.in_(layer_ids),
                SpatialFeature.source_record_id.is_not(None),
                func.ST_Intersects(metric_base.c.parcel_geometry, SpatialFeature.geometry),
            ),
        )
        .group_by(metric_base.c.parcel_metric_id, SpatialFeature.source_record_id)
        .subquery("distinct_derived_contributors")
    )
    ranked = select(
        records.c.parcel_metric_id,
        records.c.source_record_id,
        func.row_number()
        .over(
            partition_by=records.c.parcel_metric_id,
            order_by=(records.c.source_key, records.c.source_record_id),
        )
        .label("ordinal"),
        func.count().over(partition_by=records.c.parcel_metric_id).label("total_contributors"),
    ).subquery("ranked_derived_contributors")
    return select(ranked).where(ranked.c.ordinal <= 100)


from geoalchemy2 import Geography  # noqa: E402


async def refresh_parcel_metrics(
    session: AsyncSession,
    version: str = REFRESH_VERSION,
    *,
    state_code: str,
    county_fips: str,
) -> int:
    """Set-based, repeatable refresh for explicitly configured active spatial layers."""
    state_code, county_fips = _normalized_scope(state_code, county_fips)
    await acquire_analysis_layer_lock(session, shared=True)
    # Block release writers before fingerprinting the cross-dataset parcel
    # inventory. Table locks remain a defense for legacy/non-contract writers.
    await acquire_parcel_inventory_lock(
        session,
        state_code=state_code,
        county_fips=county_fips,
        shared=True,
    )
    await acquire_parcel_refresh_lock(
        session,
        calculation_version=version,
        state_code=state_code,
        county_fips=county_fips,
    )
    await session.execute(text("LOCK TABLE parcel, parcel_snapshot IN SHARE MODE"))
    # Centroid derivation is a canonical-data normalization step. Perform it
    # under the parcel-inventory barrier before capturing the input manifest so
    # the ORM's updated_at trigger cannot make this refresh invalidate itself.
    await _backfill_current_snapshot_centroids(session, state_code, county_fips)
    layers = (
        await session.execute(active_layers_for_scope_statement(state_code, county_fips))
    ).all()
    layer_keys = [layer.key for layer, _ in layers]
    job_started_at = datetime.now(UTC)
    input_manifest = await parcel_refresh_manifest(session, layers, state_code, county_fips)
    input_fingerprint = parcel_refresh_fingerprint(input_manifest)
    job = ParcelMetricRefreshJob(
        calculation_version=version,
        state_code=state_code,
        county_fips=county_fips,
        status="running",
        started_at=job_started_at,
        layer_keys=layer_keys,
        input_manifest=input_manifest,
        input_fingerprint=input_fingerprint,
    )
    session.add(job)
    await session.flush()
    try:
        count = await _execute_refresh(
            session, layers, version, state_code=state_code, county_fips=county_fips
        )
        final_manifest = await parcel_refresh_manifest(session, layers, state_code, county_fips)
        if parcel_refresh_fingerprint(final_manifest) != input_fingerprint:
            raise RuntimeError("Spatial inputs changed during parcel metric refresh; retry")
    except Exception as exc:
        await session.rollback()
        session.add(
            ParcelMetricRefreshJob(
                calculation_version=version,
                state_code=state_code,
                county_fips=county_fips,
                status="failed",
                started_at=job_started_at,
                finished_at=datetime.now(UTC),
                layer_keys=layer_keys,
                input_manifest=input_manifest,
                input_fingerprint=input_fingerprint,
                error={"type": type(exc).__name__, "message": str(exc)[:500]},
            )
        )
        await session.commit()
        raise
    job.status = "succeeded"
    job.metric_rows_written = count
    job.finished_at = datetime.now(UTC)
    await session.commit()
    return count


async def _backfill_current_snapshot_centroids(
    session: AsyncSession, state_code: str, county_fips: str
) -> None:
    await session.execute(
        update(ParcelSnapshot)
        .where(
            ParcelSnapshot.centroid.is_(None),
            ParcelSnapshot.id.in_(
                select(Parcel.current_snapshot_id).where(
                    _parcel_scope_condition(state_code, county_fips)
                )
            ),
        )
        .values(centroid=func.ST_PointOnSurface(ParcelSnapshot.geometry))
    )


async def _execute_refresh(
    session: AsyncSession,
    layers: list[tuple[SpatialLayer, SourceDataset]],
    version: str,
    *,
    state_code: str,
    county_fips: str,
) -> int:
    _validate_layer_metric_contracts(layers)
    await _ensure_refresh_definitions(session, layers, version)
    # The refresh is one transaction: remove the prior materialization for this
    # version, then rebuild it. A failed rebuild rolls this deletion back too.
    scoped_snapshots = (
        select(ParcelSnapshot.id)
        .join(Parcel, ParcelSnapshot.parcel_id == Parcel.id)
        .where(_parcel_scope_condition(state_code, county_fips))
    )
    await session.execute(
        delete(ParcelMetric).where(
            ParcelMetric.calculation_version == version,
            ParcelMetric.parcel_snapshot_id.in_(scoped_snapshots),
        )
    )
    count = 0
    evidence_by_layer: dict[str, Evidence] = {}
    for layer, dataset in layers:
        unit = metric_output_unit(
            layer.configuration, layer.metric_key, is_constraint=bool(layer.is_constraint)
        )
        definition = await _definition(session, layer.metric_key, layer.name, version, unit)
        evidence = await _layer_metric_evidence(
            session, layer, dataset, definition, version, state_code, county_fips
        )
        evidence_by_layer[layer.key] = evidence
        if layer.category != "constraint":
            await _refresh_context_layer(
                session,
                layer,
                dataset.coverage,
                definition,
                version,
                evidence.id,
                state_code,
                county_fips,
            )
            await _refresh_metric_contributions(
                session, layer, definition, version, state_code, county_fips
            )
            continue
        rows = constraint_metric_rows_statement(
            layer.id,
            definition.id,
            version,
            unit,
            dataset.coverage,
            layer.configuration.get("coverage_complete") is True,
            evidence.id,
            state_code=state_code,
            county_fips=county_fips,
        )
        statement = _parcel_metric_insert_statement(rows, "numeric_value")
        statement = statement.on_conflict_do_update(
            index_elements=[
                ParcelMetric.parcel_snapshot_id,
                ParcelMetric.metric_definition_id,
                ParcelMetric.calculation_version,
            ],
            set_={
                "numeric_value": statement.excluded.numeric_value,
                "evidence_id": statement.excluded.evidence_id,
                "updated_at": func.now(),
            },
        )
        result = await session.execute(statement)
        count += result.rowcount or 0
        await _refresh_metric_contributions(
            session, layer, definition, version, state_code, county_fips
        )
    await _refresh_derived_metrics(
        session, layers, version, evidence_by_layer, state_code, county_fips
    )
    await _delete_unreferenced_refresh_evidence(
        session,
        version=version,
        state_code=state_code,
        county_fips=county_fips,
        protected_evidence_ids={evidence.id for evidence in evidence_by_layer.values()},
    )
    return count


async def _delete_unreferenced_refresh_evidence(
    session: AsyncSession,
    *,
    version: str,
    state_code: str,
    county_fips: str,
    protected_evidence_ids: set | None = None,
) -> None:
    """Delete orphaned shared refresh evidence with a bounded SQL statement.

    Per-parcel proxy evidence is replaced set-wise by its own refresh step.
    Shared layer/derived evidence is the only evidence with subject_type
    ``metric``; selecting it by its persisted scope also catches fresh evidence
    that produced zero metric rows without expanding hundreds of thousands of
    UUID bind parameters in Python.
    """

    statement = delete(Evidence).where(
        Evidence.subject_type == "metric",
        Evidence.details["calculation_version"].astext == version,
        Evidence.details["scope"]["state_code"].astext == state_code,
        Evidence.details["scope"]["county_fips"].astext == county_fips,
        ~select(ParcelMetric.id).where(ParcelMetric.evidence_id == Evidence.id).exists(),
        ~select(SiteMetric.id).where(SiteMetric.evidence_id == Evidence.id).exists(),
        ~select(ParcelRelationship.predecessor_parcel_id)
        .where(ParcelRelationship.evidence_id == Evidence.id)
        .exists(),
    )
    # Current layer evidence can be referenced by a surviving derived
    # evidence trace in JSON (details.inputs[].evidence_id) even when a layer
    # produced no ParcelMetric row. Preserve this small, bounded per-layer set;
    # the next refresh can remove it after replacement.
    if protected_evidence_ids:
        statement = statement.where(Evidence.id.not_in(protected_evidence_ids))
    await session.execute(statement)


async def _layer_metric_evidence(
    session: AsyncSession,
    layer: SpatialLayer,
    dataset: SourceDataset,
    definition: MetricDefinition,
    version: str,
    state_code: str,
    county_fips: str,
) -> Evidence:
    # Release-level evidence is independent of whether a feature intersects
    # this county. Query the dataset artifact inventory directly rather than
    # collecting hundreds of thousands of parcel geometries and scanning the
    # whole feature table. This also gives complete-coverage zero values a
    # truthful checksum even when no feature contributes.
    artifacts = list(
        await session.scalars(
            select(SourceArtifact)
            .join(SpatialLayerArtifact, SpatialLayerArtifact.artifact_id == SourceArtifact.id)
            .where(SpatialLayerArtifact.layer_id == layer.id)
            .order_by(SourceArtifact.effective_date.desc().nulls_last(), SourceArtifact.id)
            .limit(100)
        )
    )
    # A single artifact can be cited directly. Mixed-release layers retain the
    # bounded checksum set without falsely naming one artifact as contributing
    # to every parcel row.
    first = artifacts[0] if len(artifacts) == 1 else None
    confidence = {
        "authoritative": 1,
        "confirmed": 1,
        "strong": 0.85,
        "context": 0.60,
        "user_provided": 0.85,
        "unknown": 0,
    }[layer.evidence_class]
    evidence = Evidence(
        subject_type="metric",
        subject_id=definition.id,
        fact_type=layer.metric_key,
        evidence_class=layer.evidence_class,
        source_artifact_id=first.id if first else None,
        observed_at=datetime.now(UTC),
        effective_date=layer.effective_date,
        confidence=confidence,
        limitation=dataset.limitations,
        details={
            "method": normalized_aggregation(layer.configuration),
            "calculation_version": version,
            "scope": {"state_code": state_code, "county_fips": county_fips},
            "layer_key": layer.key,
            "dataset_key": dataset.key,
            "source": dataset.name,
            "source_url": dataset.source_url,
            "coverage": dataset.coverage,
            "artifact_checksums": [artifact.checksum_sha256 for artifact in artifacts],
            "artifact_count_sampled": len(artifacts),
            "artifact_sample_limit": 100,
            "lineage_scope": "single_artifact" if first else "layer_artifact_set",
        },
    )
    session.add(evidence)
    await session.flush()
    return evidence


async def _refresh_metric_contributions(
    session: AsyncSession,
    layer: SpatialLayer,
    definition: MetricDefinition,
    version: str,
    state_code: str,
    county_fips: str,
) -> None:
    rows = metric_contribution_rows_statement(
        layer.id,
        definition.id,
        version,
        normalized_aggregation(layer.configuration),
        layer.configuration.get("value_field"),
        state_code=state_code,
        county_fips=county_fips,
    )
    await session.execute(
        insert(ParcelMetricContribution).from_select(
            [
                "parcel_metric_id",
                "source_record_id",
                "ordinal",
                "total_contributors",
            ],
            rows,
        )
    )


async def _derived_metric_evidence(
    session: AsyncSession,
    definition: MetricDefinition,
    layers: list[tuple[SpatialLayer, SourceDataset]],
    evidence_by_layer: dict[str, Evidence],
    version: str,
    method: str,
    state_code: str,
    county_fips: str,
) -> Evidence:
    artifact_checksums = sorted(
        {
            checksum
            for layer, _ in layers
            for checksum in evidence_by_layer[layer.key].details.get("artifact_checksums", [])
        }
    )
    evidence = Evidence(
        subject_type="metric",
        subject_id=definition.id,
        fact_type=definition.key,
        evidence_class="confirmed",
        observed_at=datetime.now(UTC),
        confidence=1,
        details={
            "method": method,
            "calculation_version": version,
            "scope": {"state_code": state_code, "county_fips": county_fips},
            "inputs": [
                {
                    "layer_key": layer.key,
                    "dataset_key": dataset.key,
                    "effective_date": layer.effective_date.isoformat()
                    if layer.effective_date
                    else None,
                    "evidence_id": str(evidence_by_layer[layer.key].id),
                }
                for layer, dataset in layers
            ][:100],
            "input_count": len(layers),
            "inputs_truncated": len(layers) > 100,
            "artifact_checksums": artifact_checksums[:100],
            "artifact_checksums_truncated": len(artifact_checksums) > 100,
        },
    )
    session.add(evidence)
    await session.flush()
    return evidence


async def _definition(
    session: AsyncSession, key: str, label: str, version: str, unit: str | None = "acres"
) -> MetricDefinition:
    # County refreshes may introduce the same immutable version concurrently.
    # Let PostgreSQL serialize the unique key and create-or-reuse atomically.
    await session.execute(
        insert(MetricDefinition)
        .values(
            key=key,
            label=label,
            unit=unit,
            subject_level="parcel",
            methodology=PARCEL_METRIC_METHODOLOGY,
            version=version,
            active=True,
        )
        .on_conflict_do_nothing(index_elements=["key", "version"])
    )
    value = await session.scalar(
        select(MetricDefinition).where(
            MetricDefinition.key == key,
            MetricDefinition.version == version,
        )
    )
    if value is not None:
        validate_metric_definition_contract(
            value,
            key=key,
            label=label,
            unit=unit,
            methodology=PARCEL_METRIC_METHODOLOGY,
            version=version,
        )
    if value is not None and value.subject_level == "site":
        value.subject_level = "both"
    if value is None:
        raise RuntimeError("metric definition create-or-reuse did not return a row")
    return value


async def _ensure_refresh_definitions(
    session: AsyncSession,
    layers: list[tuple[SpatialLayer, SourceDataset]],
    version: str,
) -> None:
    """Acquire shared definition rows in one deterministic global order.

    County refreshes use different scope locks and may begin a new version in
    parallel. Pre-creating every definition in metric-key order prevents two
    transactions with county-specific layer ordering from deadlocking on the
    shared ``(key, version)`` unique rows.
    """

    specs: dict[str, tuple[str, str | None]] = {}
    for layer, _dataset in layers:
        specs[layer.metric_key] = (
            layer.name,
            metric_output_unit(
                layer.configuration, layer.metric_key, is_constraint=bool(layer.is_constraint)
            ),
        )
    if any(
        layer.is_constraint and layer.configuration.get("coverage_complete") is True
        for layer, _ in layers
    ):
        specs["mapped_unconstrained_acres"] = ("Mapped unconstrained acres", "acres")
        specs["unique_constraint_percent"] = ("Unique mapped constraint percent", "percent")
    if any(layer.expected_for_residential for layer, _ in layers):
        specs["data_completeness"] = ("Evidence completeness", "ratio")
    specs["likely_unimproved_proxy"] = ("Likely unimproved proxy", "boolean")
    for key in sorted(specs):
        label, unit = specs[key]
        await _definition(session, key, label, version, unit)


async def _refresh_derived_metrics(
    session: AsyncSession,
    layers: list[tuple[SpatialLayer, SourceDataset]],
    version: str,
    evidence_by_layer: dict[str, Evidence],
    state_code: str,
    county_fips: str,
) -> None:
    """Populate bounded screening metrics without treating absent layers as zero."""
    all_constraint_layers = [item for item in layers if item[0].is_constraint]
    constraint_layers = [
        item
        for item in all_constraint_layers
        if item[0].configuration.get("coverage_complete") is True
    ]
    incomplete_constraint_layers = [
        item
        for item in all_constraint_layers
        if item[0].configuration.get("coverage_complete") is not True
    ]
    if constraint_layers:
        unique_def = await _definition(
            session,
            "unique_constraint_percent",
            "Unique mapped constraint percent",
            version,
            "percent",
        )
        unconstrained_def = await _definition(
            session, "mapped_unconstrained_acres", "Mapped unconstrained acres", version
        )
        unique_evidence = await _derived_metric_evidence(
            session,
            unique_def,
            constraint_layers,
            evidence_by_layer,
            version,
            "PostGIS unary union of applicable complete constraint intersections",
            state_code,
            county_fips,
        )
        unconstrained_evidence = await _derived_metric_evidence(
            session,
            unconstrained_def,
            constraint_layers,
            evidence_by_layer,
            version,
            "Gross GIS acres minus unique mapped constraint union acres",
            state_code,
            county_fips,
        )
        unique_geom = func.ST_UnaryUnion(
            func.ST_Collect(func.ST_Intersection(ParcelSnapshot.geometry, SpatialFeature.geometry))
        )
        acres = func.coalesce(
            func.ST_Area(func.cast(unique_geom, Geography(srid=4326))) * 0.00024710538146717,
            0,
        )
        base = (
            select(
                ParcelSnapshot.id.label("snapshot_id"),
                ParcelSnapshot.gis_acres,
                acres.label("acres"),
            )
            .select_from(Parcel)
            .join(ParcelSnapshot, Parcel.current_snapshot_id == ParcelSnapshot.id)
            .outerjoin(
                SpatialFeature,
                and_(
                    or_(
                        *[
                            and_(
                                SpatialFeature.layer_id == layer.id,
                                _parcel_coverage_condition(dataset.coverage),
                            )
                            for layer, dataset in constraint_layers
                        ]
                    ),
                    func.ST_Intersects(ParcelSnapshot.geometry, SpatialFeature.geometry),
                ),
            )
            .where(
                Parcel.status == "active",
                _parcel_scope_condition(state_code, county_fips),
                or_(
                    *[
                        _parcel_coverage_condition(dataset.coverage)
                        for _, dataset in constraint_layers
                    ]
                ),
                ~or_(
                    *[
                        _parcel_coverage_condition(dataset.coverage)
                        for _, dataset in incomplete_constraint_layers
                    ]
                )
                if incomplete_constraint_layers
                else true(),
            )
            .group_by(ParcelSnapshot.id)
        ).cte("constraint_union")
        for definition, value, evidence in (
            (
                unique_def,
                func.least(base.c.acres / base.c.gis_acres * 100, 100),
                unique_evidence,
            ),
            (
                unconstrained_def,
                func.greatest(base.c.gis_acres - base.c.acres, 0),
                unconstrained_evidence,
            ),
        ):
            statement = _parcel_metric_insert_statement(
                select(
                    base.c.snapshot_id,
                    _uuid_literal(definition.id),
                    value,
                    literal(version),
                    _uuid_literal(evidence.id),
                ).where(base.c.gis_acres.is_not(None), base.c.gis_acres > 0),
                "numeric_value",
            )
            await session.execute(
                statement.on_conflict_do_update(
                    index_elements=[
                        ParcelMetric.parcel_snapshot_id,
                        ParcelMetric.metric_definition_id,
                        ParcelMetric.calculation_version,
                    ],
                    set_={
                        "numeric_value": statement.excluded.numeric_value,
                        "evidence_id": statement.excluded.evidence_id,
                        "updated_at": func.now(),
                    },
                )
            )
            await session.execute(
                insert(ParcelMetricContribution).from_select(
                    [
                        "parcel_metric_id",
                        "source_record_id",
                        "ordinal",
                        "total_contributors",
                    ],
                    derived_metric_contribution_rows_statement(
                        [layer.id for layer, _ in constraint_layers],
                        definition.id,
                        version,
                        state_code=state_code,
                        county_fips=county_fips,
                    ),
                )
            )
    await _refresh_completeness(
        session, layers, version, evidence_by_layer, state_code, county_fips
    )
    await _refresh_unimproved_proxy(session, version, state_code, county_fips)


async def _refresh_context_layer(
    session: AsyncSession,
    layer: SpatialLayer,
    coverage: dict,
    definition: MetricDefinition,
    version: str,
    evidence_id,
    state_code: str,
    county_fips: str,
) -> None:
    aggregation = normalized_aggregation(layer.configuration)
    value_field = layer.configuration.get("value_field")
    if aggregation == "overlap_percent":
        rows = constraint_metric_rows_statement(
            layer.id,
            definition.id,
            version,
            "percent",
            coverage,
            layer.configuration.get("coverage_complete") is True,
            evidence_id,
            state_code=state_code,
            county_fips=county_fips,
        )
        value_column = "numeric_value"
    elif aggregation in {"distance_miles", "nearest_distance"}:
        rows = nearest_metric_rows_statement(
            layer.id,
            definition.id,
            version,
            coverage,
            evidence_id,
            metric_output_unit(layer.configuration, layer.metric_key, is_constraint=False)
            or "miles",
            state_code=state_code,
            county_fips=county_fips,
        )
        value_column = "numeric_value"
    elif aggregation in {"first_text", "value"}:
        if not isinstance(value_field, str) or not value_field:
            return
        value = func.min(SpatialFeature.attributes[value_field].astext)
        value_column = "text_value"
        join_condition = and_(
            SpatialFeature.layer_id == layer.id,
            func.ST_Intersects(ParcelSnapshot.geometry, SpatialFeature.geometry),
        )
    elif aggregation in {"any_intersection", "intersection"}:
        value = func.cast(func.count(SpatialFeature.id) > 0, Numeric)
        value_column = "numeric_value"
        join_condition = and_(
            SpatialFeature.layer_id == layer.id,
            func.ST_Intersects(ParcelSnapshot.geometry, SpatialFeature.geometry),
        )
    else:
        return
    if aggregation not in {"overlap_percent", "distance_miles", "nearest_distance"}:
        rows = (
            select(
                ParcelSnapshot.id,
                _uuid_literal(definition.id),
                value,
                literal(version),
                _uuid_literal(evidence_id),
            )
            .select_from(Parcel)
            .join(ParcelSnapshot, Parcel.current_snapshot_id == ParcelSnapshot.id)
            .where(
                Parcel.status == "active",
                _parcel_scope_condition(state_code, county_fips),
                _parcel_coverage_condition(coverage),
            )
        )
        if aggregation not in {"distance_miles", "nearest_distance"}:
            rows = (
                rows.outerjoin(SpatialFeature, join_condition)
                if aggregation in {"any_intersection", "intersection"}
                and layer.configuration.get("coverage_complete") is True
                else rows.join(SpatialFeature, join_condition)
            ).group_by(ParcelSnapshot.id)
    statement = _parcel_metric_insert_statement(rows, value_column)
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=[
                ParcelMetric.parcel_snapshot_id,
                ParcelMetric.metric_definition_id,
                ParcelMetric.calculation_version,
            ],
            set_={
                value_column: getattr(statement.excluded, value_column),
                "evidence_id": statement.excluded.evidence_id,
                "updated_at": func.now(),
            },
        )
    )


async def _refresh_completeness(
    session: AsyncSession,
    layers: list[tuple[SpatialLayer, SourceDataset]],
    version: str,
    evidence_by_layer: dict[str, Evidence],
    state_code: str,
    county_fips: str,
) -> None:
    expected = [item for item in layers if item[0].expected_for_residential]
    if not expected:
        return
    definition = await _definition(
        session, "data_completeness", "Evidence completeness", version, "ratio"
    )
    evidence = await _derived_metric_evidence(
        session,
        definition,
        layers,
        evidence_by_layer,
        version,
        "Ratio of applicable expected layer metrics with materialized observations",
        state_code,
        county_fips,
    )
    applicable_terms = []
    observed_terms = []
    for layer, dataset in expected:
        coverage = _parcel_coverage_condition(dataset.coverage)
        observed = (
            select(ParcelMetric.id)
            .join(MetricDefinition, ParcelMetric.metric_definition_id == MetricDefinition.id)
            .where(
                ParcelMetric.parcel_snapshot_id == ParcelSnapshot.id,
                ParcelMetric.calculation_version == version,
                MetricDefinition.key == layer.metric_key,
                MetricDefinition.version == version,
                MetricDefinition.active.is_(True),
            )
            .exists()
        )
        applicable_terms.append(case((coverage, 1), else_=0))
        observed_terms.append(case((and_(coverage, observed), 1), else_=0))
    applicable_count = sum(applicable_terms, literal(0))
    observed_count = sum(observed_terms, literal(0))
    covered = cast(observed_count, Numeric) / func.nullif(applicable_count, 0)
    rows = (
        select(
            ParcelSnapshot.id,
            _uuid_literal(definition.id),
            covered,
            literal(version),
            _uuid_literal(evidence.id),
        )
        .select_from(Parcel)
        .join(ParcelSnapshot, Parcel.current_snapshot_id == ParcelSnapshot.id)
        .where(
            _parcel_scope_condition(state_code, county_fips),
            applicable_count > 0,
        )
    )
    statement = _parcel_metric_insert_statement(rows, "numeric_value")
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=[
                ParcelMetric.parcel_snapshot_id,
                ParcelMetric.metric_definition_id,
                ParcelMetric.calculation_version,
            ],
            set_={
                "numeric_value": statement.excluded.numeric_value,
                "evidence_id": statement.excluded.evidence_id,
                "updated_at": func.now(),
            },
        )
    )


async def _refresh_unimproved_proxy(
    session: AsyncSession, version: str, state_code: str, county_fips: str
) -> None:
    definition = await _definition(
        session, "likely_unimproved_proxy", "Likely unimproved proxy", version, "boolean"
    )
    value = case(
        (
            (func.coalesce(ParcelSnapshot.improvement_value, 0) == 0)
            & (func.coalesce(ParcelSnapshot.building_count, 0) == 0),
            1,
        ),
        else_=0,
    )
    scoped_snapshot_ids = (
        select(ParcelSnapshot.id)
        .join(Parcel, ParcelSnapshot.parcel_id == Parcel.id)
        .where(_parcel_scope_condition(state_code, county_fips))
    )
    await session.execute(
        delete(Evidence).where(
            Evidence.subject_type == "parcel_snapshot",
            Evidence.subject_id.in_(scoped_snapshot_ids),
            Evidence.fact_type == "likely_unimproved_proxy",
            Evidence.details["calculation_version"].astext == version,
        )
    )
    evidence_rows = (
        select(
            func.gen_random_uuid(),
            literal("parcel_snapshot"),
            ParcelSnapshot.id,
            literal("likely_unimproved_proxy"),
            literal("confirmed"),
            ParcelSnapshot.source_record_id,
            func.now(),
            ParcelSnapshot.effective_date,
            literal(1),
            func.jsonb_build_object(
                "method",
                "source_reported_improvement_value_and_building_count_proxy",
                "calculation_version",
                version,
                "scope",
                func.jsonb_build_object("state_code", state_code, "county_fips", county_fips),
                "input_fields",
                func.jsonb_build_array("improvement_value", "building_count"),
            ),
        )
        .select_from(Parcel)
        .join(ParcelSnapshot, Parcel.current_snapshot_id == ParcelSnapshot.id)
        .where(
            _parcel_scope_condition(state_code, county_fips),
            (ParcelSnapshot.improvement_value.is_not(None))
            | (ParcelSnapshot.building_count.is_not(None)),
        )
    )
    await session.execute(
        insert(Evidence).from_select(
            [
                "id",
                "subject_type",
                "subject_id",
                "fact_type",
                "evidence_class",
                "source_record_id",
                "observed_at",
                "effective_date",
                "confidence",
                "details",
            ],
            evidence_rows,
            include_defaults=False,
        )
    )
    rows = (
        select(
            ParcelSnapshot.id,
            _uuid_literal(definition.id),
            value,
            literal(version),
            Evidence.id,
        )
        .select_from(Parcel)
        .join(ParcelSnapshot, Parcel.current_snapshot_id == ParcelSnapshot.id)
        .join(
            Evidence,
            and_(
                Evidence.subject_type == "parcel_snapshot",
                Evidence.subject_id == ParcelSnapshot.id,
                Evidence.fact_type == "likely_unimproved_proxy",
                Evidence.details["calculation_version"].astext == version,
                Evidence.details["scope"]["state_code"].astext == state_code,
                Evidence.details["scope"]["county_fips"].astext == county_fips,
            ),
        )
        .where(
            _parcel_scope_condition(state_code, county_fips),
            (ParcelSnapshot.improvement_value.is_not(None))
            | (ParcelSnapshot.building_count.is_not(None)),
        )
    )
    statement = _parcel_metric_insert_statement(rows, "numeric_value")
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=[
                ParcelMetric.parcel_snapshot_id,
                ParcelMetric.metric_definition_id,
                ParcelMetric.calculation_version,
            ],
            set_={
                "numeric_value": statement.excluded.numeric_value,
                "evidence_id": statement.excluded.evidence_id,
                "updated_at": func.now(),
            },
        )
    )
    contribution_rows = (
        select(
            ParcelMetric.id,
            ParcelSnapshot.source_record_id,
            literal(1),
            literal(1),
        )
        .join(ParcelSnapshot, ParcelMetric.parcel_snapshot_id == ParcelSnapshot.id)
        .join(Parcel, ParcelSnapshot.parcel_id == Parcel.id)
        .where(
            ParcelMetric.metric_definition_id == definition.id,
            ParcelMetric.calculation_version == version,
            _parcel_scope_condition(state_code, county_fips),
        )
    )
    await session.execute(
        insert(ParcelMetricContribution).from_select(
            ["parcel_metric_id", "source_record_id", "ordinal", "total_contributors"],
            contribution_rows,
        )
    )


async def _run(version: str, state_code: str, county_fips: str) -> None:
    async with get_session_factory()() as session:
        count = await refresh_parcel_metrics(
            session, version, state_code=state_code, county_fips=county_fips
        )
    print(
        f"Refreshed {count} parcel-layer metric rows for "
        f"{state_code.upper()}/{county_fips} at {datetime.now(UTC).isoformat()}."
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Refresh precomputed V2 parcel screening metrics")
    parser.add_argument("--version", default=REFRESH_VERSION)
    parser.add_argument("--state-code", required=True)
    parser.add_argument("--county-fips", required=True)
    return parser


def main() -> None:
    args = build_parser().parse_args()
    asyncio.run(_run(args.version, args.state_code, args.county_fips))
