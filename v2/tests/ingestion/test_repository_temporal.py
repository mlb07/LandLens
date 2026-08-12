from datetime import date
from uuid import uuid4

from landlens_v2.ingestion.repository import SnapshotInterval, plan_snapshot_insertion


def _interval(effective: str, valid_to: str | None = None) -> SnapshotInterval:
    return SnapshotInterval(
        snapshot_id=uuid4(),
        effective_date=date.fromisoformat(effective),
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
