from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from landlens_v2.ingestion.adapters import load_county_adapter
from landlens_v2.ingestion.repository import (
    IdentifierInterval,
    SnapshotInterval,
    SqlAlchemyIngestionRepository,
    _exclude_retained_identifiers,
    plan_identifier_resolution,
    plan_snapshot_insertion,
)
from landlens_v2.ingestion.types import NormalizedParcel

from .conftest import FIXTURES


def _interval(effective: str, valid_to: str | None = None) -> SnapshotInterval:
    return SnapshotInterval(
        snapshot_id=uuid4(),
        effective_date=date.fromisoformat(effective),
        valid_to=date.fromisoformat(valid_to) if valid_to else None,
    )


def _identifier(
    valid_from: str | None,
    valid_to: str | None,
    *,
    parcel_id=None,
) -> IdentifierInterval:
    return IdentifierInterval(
        identifier_id=uuid4(),
        parcel_id=parcel_id or uuid4(),
        valid_from=date.fromisoformat(valid_from) if valid_from else None,
        valid_to=date.fromisoformat(valid_to) if valid_to else None,
    )


def test_newer_release_closes_prior_current_and_becomes_current():
    prior = _interval("2024-01-01")

    plan = plan_snapshot_insertion(date(2025, 1, 1), [prior])

    assert plan.valid_to is None
    assert plan.close_snapshot_ids == (prior.snapshot_id,)
    assert plan.becomes_current is True


def test_out_of_order_release_is_bounded_without_replacing_current():
    oldest = _interval("2022-01-01", "2025-01-01")
    current = _interval("2025-01-01")

    plan = plan_snapshot_insertion(date(2024, 1, 1), [current, oldest])

    assert plan.valid_to == date(2025, 1, 1)
    assert plan.close_snapshot_ids == (oldest.snapshot_id,)
    assert plan.becomes_current is False


def test_release_older_than_every_snapshot_gets_next_boundary_only():
    historical = _interval("2024-01-01", "2025-01-01")
    current = _interval("2025-01-01")

    plan = plan_snapshot_insertion(date(2023, 1, 1), [historical, current])

    assert plan.valid_to == date(2024, 1, 1)
    assert plan.close_snapshot_ids == ()
    assert plan.becomes_current is False


def test_same_date_replacement_supersedes_prior_evidence():
    replaced = _interval("2024-01-01", "2025-01-01")
    current = _interval("2025-01-01")

    plan = plan_snapshot_insertion(date(2024, 1, 1), [replaced, current])

    assert plan.valid_to == date(2025, 1, 1)
    assert plan.close_snapshot_ids == (replaced.snapshot_id,)
    assert plan.becomes_current is False


def test_empty_timeline_makes_first_snapshot_current():
    plan = plan_snapshot_insertion(date(2025, 1, 1), [])

    assert plan.valid_to is None
    assert plan.close_snapshot_ids == ()
    assert plan.becomes_current is True


def test_retirement_boundary_bounds_replacement_and_prevents_it_becoming_current():
    retired_snapshot = _interval("2024-01-01", "2026-01-01")

    plan = plan_snapshot_insertion(
        date(2024, 1, 1),
        [retired_snapshot],
        terminal_valid_to=date(2026, 1, 1),
    )

    assert plan.valid_to == date(2026, 1, 1)
    assert plan.close_snapshot_ids == (retired_snapshot.snapshot_id,)
    assert plan.becomes_current is False


def test_snapshot_at_or_after_retirement_boundary_is_rejected():
    with pytest.raises(ValueError, match="outside the identifier validity interval"):
        plan_snapshot_insertion(
            date(2026, 1, 1),
            [],
            terminal_valid_to=date(2026, 1, 1),
        )


def test_historical_identifier_is_reused_for_pre_retirement_backfill():
    parcel_id = uuid4()
    closed = _identifier("2025-01-01", "2026-01-01", parcel_id=parcel_id)

    plan = plan_identifier_resolution(date(2024, 1, 1), [closed])

    assert plan.identifier_id == closed.identifier_id
    assert plan.parcel_id == parcel_id
    assert plan.extend_valid_from is True
    assert plan.terminal_valid_to == date(2026, 1, 1)


def test_identifier_backfill_inside_closed_interval_reuses_retired_canonical():
    closed = _identifier("2024-01-01", "2026-01-01")

    plan = plan_identifier_resolution(date(2025, 1, 1), [closed])

    assert plan.identifier_id == closed.identifier_id
    assert plan.extend_valid_from is False
    assert plan.terminal_valid_to == date(2026, 1, 1)


@pytest.mark.parametrize("effective_date", [date(2026, 1, 1), date(2027, 1, 1)])
def test_identifier_cannot_silently_reactivate_at_or_after_retirement(effective_date):
    closed = _identifier("2024-01-01", "2026-01-01")

    with pytest.raises(ValueError, match="explicit reactivation or rekey"):
        plan_identifier_resolution(effective_date, [closed])


def test_identifier_gap_requires_explicit_review():
    parcel_id = uuid4()
    history = [
        _identifier("2020-01-01", "2022-01-01", parcel_id=parcel_id),
        _identifier("2024-01-01", "2026-01-01", parcel_id=parcel_id),
    ]

    with pytest.raises(ValueError, match="explicit reactivation or rekey"):
        plan_identifier_resolution(date(2023, 1, 1), history)


def test_ambiguous_identifier_history_before_first_use_is_rejected():
    history = [
        _identifier("2024-01-01", "2025-01-01"),
        _identifier("2026-01-01", None),
    ]

    with pytest.raises(ValueError, match="before first use is ambiguous"):
        plan_identifier_resolution(date(2023, 1, 1), history)


def test_large_parcel_reconciliation_uses_one_array_parameter():
    from landlens_v2.db.models import ParcelIdentifier

    retained = {f"parcel-{index:05d}" for index in range(40_001)}
    statement = _exclude_retained_identifiers(select(ParcelIdentifier.id), retained)
    compiled = statement.compile(dialect=postgresql.dialect())

    assert "!= all(" in str(compiled).lower()
    assert set(compiled.params) == {"retained_source_identifiers"}
    assert len(compiled.params["retained_source_identifiers"]) == 40_001


def test_empty_parcel_reconciliation_has_no_array_parameter():
    from landlens_v2.db.models import ParcelIdentifier

    compiled = _exclude_retained_identifiers(select(ParcelIdentifier.id), set()).compile(
        dialect=postgresql.dialect()
    )

    assert "retained_source_identifiers" not in compiled.params


class _ScalarRows:
    def __init__(self, values):
        self.values = list(values)

    def all(self):
        return self.values

    def __iter__(self):
        return iter(self.values)


class _QueryResult:
    def __init__(self, value):
        self.value = value

    def scalar_one_or_none(self):
        return self.value

    def scalar_one(self):
        return self.value

    def scalars(self):
        values = self.value if isinstance(self.value, list) else [self.value]
        return _ScalarRows(values)


class _HistoricalBackfillSession:
    def __init__(self, execute_values, lineage):
        self.execute_values = list(execute_values)
        self.lineage = lineage
        self.added = []
        self.statements = []

    async def execute(self, statement):
        self.statements.append(statement)
        return _QueryResult(self.execute_values.pop(0))

    async def scalars(self, _statement):
        return _ScalarRows(self.lineage)

    def add(self, value):
        self.added.append(value)

    def add_all(self, values):
        self.added.extend(values)

    async def flush(self):
        for value in self.added:
            if hasattr(value, "id") and value.id is None:
                value.id = uuid4()


def _normalized_parcel(identifier="A"):
    return NormalizedParcel(
        source_identifier=identifier,
        source_identifier_verbatim=identifier,
        source_sequence=1,
        geometry_wkb_4326=b"\x01",
        geometry_geojson_4326={"type": "MultiPolygon", "coordinates": []},
        gis_acres=Decimal("1"),
        appraisal_acres=None,
        situs_address=None,
        legal_description=None,
        land_use_code=None,
        market_value=None,
        appraised_value=None,
        assessed_value=None,
        land_value=None,
        improvement_value=None,
        building_count=None,
        agricultural_exemption=None,
        raw_attributes={},
        attribute_contributed_fields=(),
        geometry_was_repaired=False,
        source_crs="EPSG:4326",
    )


@pytest.mark.asyncio
async def test_sql_historical_backfill_reuses_closed_identifier_without_resurrection():
    from landlens_v2.db.models import ParcelSnapshot

    dataset_id = uuid4()
    artifact_id = uuid4()
    source_record = SimpleNamespace(id=uuid4())
    lineage = SimpleNamespace(
        role="geometry",
        artifact_id=artifact_id,
        contributed_fields=["geometry", "gis_acres"],
    )
    parcel_id = uuid4()
    identifier = SimpleNamespace(
        id=uuid4(),
        parcel_id=parcel_id,
        valid_from=date(2025, 1, 1),
        valid_to=date(2026, 1, 1),
    )
    canonical = SimpleNamespace(
        id=parcel_id,
        status="retired",
        current_snapshot_id=None,
    )
    newer_snapshot = SimpleNamespace(
        id=uuid4(),
        effective_date=date(2025, 1, 1),
        valid_to=date(2026, 1, 1),
    )
    session = _HistoricalBackfillSession(
        [
            source_record,
            [identifier],
            canonical,
            None,
            [newer_snapshot],
        ],
        [lineage],
    )
    repository = SqlAlchemyIngestionRepository(session)

    result = await repository.persist_parcel(
        adapter=load_county_adapter(FIXTURES / "fort_bend_adapter.json"),
        dataset_id=dataset_id,
        artifact_id=artifact_id,
        attribute_artifact_id=None,
        source_bundle_fingerprint="f" * 64,
        job_id=uuid4(),
        effective_date=date(2024, 1, 1),
        parcel=_normalized_parcel(),
    )

    inserted = next(value for value in session.added if isinstance(value, ParcelSnapshot))
    assert result.parcel_id == parcel_id
    assert result.created is False
    assert identifier.valid_from == date(2024, 1, 1)
    assert inserted.valid_to == date(2025, 1, 1)
    assert canonical.status == "retired"
    assert canonical.current_snapshot_id is None
    identifier_sql = str(session.statements[1])
    assert "valid_to IS NULL" not in identifier_sql
    assert "FOR UPDATE" in identifier_sql


@pytest.mark.asyncio
async def test_sql_post_retirement_reappearance_requires_explicit_review():
    dataset_id = uuid4()
    artifact_id = uuid4()
    source_record = SimpleNamespace(id=uuid4())
    lineage = SimpleNamespace(
        role="geometry",
        artifact_id=artifact_id,
        contributed_fields=["geometry", "gis_acres"],
    )
    identifier = SimpleNamespace(
        id=uuid4(),
        parcel_id=uuid4(),
        valid_from=date(2024, 1, 1),
        valid_to=date(2026, 1, 1),
    )
    session = _HistoricalBackfillSession(
        [source_record, [identifier]],
        [lineage],
    )

    with pytest.raises(ValueError, match="explicit reactivation or rekey"):
        await SqlAlchemyIngestionRepository(session).persist_parcel(
            adapter=load_county_adapter(FIXTURES / "fort_bend_adapter.json"),
            dataset_id=dataset_id,
            artifact_id=artifact_id,
            attribute_artifact_id=None,
            source_bundle_fingerprint="f" * 64,
            job_id=uuid4(),
            effective_date=date(2027, 1, 1),
            parcel=_normalized_parcel(),
        )

    assert not session.added
