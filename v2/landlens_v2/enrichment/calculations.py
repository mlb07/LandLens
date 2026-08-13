"""Shared calculation semantics for parcel and assembled-site spatial metrics."""

from __future__ import annotations

from decimal import Decimal
from typing import Any


def constraint_output_unit(configuration: dict[str, Any], metric_key: str) -> str:
    configured = configuration.get("unit")
    if configured in {"acres", "percent"}:
        return str(configured)
    return "percent" if metric_key.endswith("_percent") else "acres"


def constraint_scalar_value(
    acres: float | Decimal, gross_acres: float | Decimal, unit: str
) -> Decimal:
    acres_value = Decimal(str(acres))
    if unit != "percent":
        return acres_value
    gross_value = Decimal(str(gross_acres))
    if gross_value <= 0:
        raise ValueError("Cannot calculate constraint percent for zero gross acreage")
    return min(acres_value / gross_value * Decimal(100), Decimal(100))


def normalized_aggregation(configuration: dict[str, Any]) -> str:
    return str(configuration.get("aggregation") or "overlap_percent")


def metric_output_unit(
    configuration: dict[str, Any], metric_key: str, *, is_constraint: bool
) -> str | None:
    if is_constraint:
        return constraint_output_unit(configuration, metric_key)
    aggregation = normalized_aggregation(configuration)
    configured = configuration.get("unit")
    if aggregation in {"distance_miles", "nearest_distance"}:
        unit = configured or "miles"
        if unit not in {"miles", "feet", "meters"}:
            raise ValueError("nearest-distance unit must be miles, feet, or meters")
        return str(unit)
    if aggregation in {"any_intersection", "intersection"}:
        return "boolean"
    if aggregation == "count":
        return "count"
    return str(configured) if configured is not None else None


def distance_meters_divisor(unit: str) -> Decimal:
    try:
        return {
            "meters": Decimal(1),
            "feet": Decimal("0.3048"),
            "miles": Decimal("1609.344"),
        }[unit]
    except KeyError as exc:
        raise ValueError("distance unit must be miles, feet, or meters") from exc


def partition_aggregation_strategy(
    configuration: dict[str, Any], *, is_constraint: bool, metric_key: str = ""
) -> str:
    """Return the only supported canonical merge for disjoint source partitions."""
    if is_constraint:
        return (
            "bounded_sum"
            if constraint_output_unit(configuration, metric_key) == "percent"
            else "sum"
        )
    aggregation = normalized_aggregation(configuration)
    strategies = {
        "distance_miles": "min",
        "nearest_distance": "min",
        "any_intersection": "boolean_or",
        "intersection": "boolean_or",
        "count": "sum",
        "overlap_percent": "bounded_sum",
        # Partitioned retained values have no defensible arithmetic default.
        # They are accepted only when every observed partition agrees exactly.
        "first_text": "identical",
        "value": "identical",
    }
    try:
        return strategies[aggregation]
    except KeyError as exc:
        raise ValueError(f"Unsupported partition aggregation {aggregation!r}") from exc


def merge_partition_metric_values(
    strategy: str,
    current_numeric: Decimal | None,
    current_text: str | None,
    current_json: Any | None,
    incoming_numeric: Decimal | None,
    incoming_text: str | None,
    incoming_json: Any | None,
) -> tuple[Decimal | None, str | None, Any | None]:
    """Merge two disjoint-partition observations without changing metric meaning."""
    unknown_values = [
        value
        for value in (current_json, incoming_json)
        if isinstance(value, dict) and value.get("status") == "unknown_partition"
    ]
    if unknown_values:
        return (
            None,
            None,
            {
                "status": "unknown_partition",
                "interpretation": "canonical_value_withheld_until_all_partitions_are_observed",
                "unknown_partition_count": len(unknown_values),
            },
        )
    if strategy in {"min", "sum", "bounded_sum", "boolean_or"}:
        values = [value for value in (current_numeric, incoming_numeric) if value is not None]
        if not values:
            return None, current_text or incoming_text, current_json or incoming_json
        if strategy == "min":
            numeric = min(values)
        elif strategy == "boolean_or":
            numeric = Decimal(1) if any(value != 0 for value in values) else Decimal(0)
        else:
            numeric = sum(values, Decimal(0))
            if strategy == "bounded_sum":
                numeric = min(numeric, Decimal(100))
        return numeric, None, None

    if strategy != "identical":
        raise ValueError(f"Unsupported partition merge strategy {strategy!r}")

    def observed(numeric: Decimal | None, text: str | None, json_value: Any | None):
        if numeric is not None:
            return ("numeric", numeric)
        if text is not None:
            return ("text", text)
        if json_value not in (None, [], {}):
            return ("json", json_value)
        return None

    current = observed(current_numeric, current_text, current_json)
    incoming = observed(incoming_numeric, incoming_text, incoming_json)
    if current is not None and incoming is not None and current != incoming:
        raise ValueError(
            "Partitioned value metric has conflicting observations; configure one canonical "
            "source or publish identical values"
        )
    chosen = current or incoming
    if chosen is None:
        return None, None, current_json if current_json is not None else incoming_json
    kind, value = chosen
    if kind == "numeric":
        return value, None, None
    if kind == "text":
        return None, value, None
    return None, None, value
