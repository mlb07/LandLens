"""Immutable metric-definition identity shared by parcel and site enrichment."""

from __future__ import annotations

from landlens_v2.db.models import MetricDefinition


def validate_metric_definition_contract(
    definition: MetricDefinition,
    *,
    key: str,
    label: str,
    unit: str | None,
    methodology: str,
    version: str,
) -> None:
    """Fail closed when a versioned metric's meaning is being changed in place."""

    expected = {
        "key": key,
        "label": label,
        "unit": unit,
        "methodology": methodology,
        "version": version,
    }
    mismatches = [
        name
        for name, expected_value in expected.items()
        if getattr(definition, name) != expected_value
    ]
    if mismatches:
        raise ValueError(
            f"metric definition {key!r} version {version!r} has a conflicting immutable "
            f"contract ({', '.join(mismatches)}); use a new calculation version"
        )
