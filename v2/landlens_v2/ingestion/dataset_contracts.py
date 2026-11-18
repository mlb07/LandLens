"""Immutable source-dataset metadata shared by parcel and spatial ingestion."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

IMMUTABLE_SOURCE_DATASET_FIELDS = (
    "name",
    "publisher",
    "source_url",
    "license_name",
    "coverage",
    "update_cadence",
    "limitations",
)


def assign_source_dataset_metadata(dataset: Any, expected: Mapping[str, Any]) -> None:
    """Populate metadata once when a source-dataset key is first registered."""

    for field in IMMUTABLE_SOURCE_DATASET_FIELDS:
        setattr(dataset, field, expected[field])


def validate_source_dataset_metadata(
    dataset: Any,
    expected: Mapping[str, Any],
    *,
    dataset_key: str,
) -> None:
    """Fail closed instead of relabelling prior artifacts/layers under a reused key."""

    mismatches = [
        field
        for field in IMMUTABLE_SOURCE_DATASET_FIELDS
        if getattr(dataset, field) != expected[field]
    ]
    if mismatches:
        raise ValueError(
            f"source dataset {dataset_key!r} has conflicting immutable metadata: "
            + ", ".join(mismatches)
            + "; use a new dataset key or an explicit reviewed migration"
        )
