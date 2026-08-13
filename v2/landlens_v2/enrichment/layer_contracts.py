"""Deterministic contracts for canonical metrics backed by spatial layers."""

from __future__ import annotations

from typing import Any

from landlens_v2.enrichment.calculations import partition_aggregation_strategy


def validate_layer_metric_contracts(layers: list[tuple[Any, Any]]) -> None:
    """Reject overlapping same-key publishers until real aggregation exists.

    ParcelMetric and SiteMetric intentionally store one canonical value for a
    metric key/version. Accepting multiple applicable publishers would make the
    result depend on iteration order, even if configs happened to share an
    ``aggregation_group`` label. That label is not an aggregation engine.
    """
    by_key: dict[str, list[tuple[Any, Any]]] = {}
    for item in layers:
        by_key.setdefault(item[0].metric_key, []).append(item)
    for metric_key, candidates in by_key.items():
        for index, (_, left_dataset) in enumerate(candidates):
            for _, right_dataset in candidates[index + 1 :]:
                if coverage_overlaps(left_dataset.coverage, right_dataset.coverage):
                    raise ValueError(
                        f"Active layers for metric {metric_key!r} have overlapping coverage; "
                        "configure exactly one canonical source for each geography"
                    )
        if len(candidates) > 1:
            contracts = {
                (
                    partition_aggregation_strategy(
                        layer.configuration,
                        is_constraint=bool(layer.is_constraint),
                        metric_key=metric_key,
                    ),
                    layer.configuration.get("value_field"),
                    layer.configuration.get("unit"),
                    layer.configuration.get("evidence_domain"),
                    layer.configuration.get("reject_at_or_above_percent"),
                    layer.category,
                    bool(layer.expected_for_residential),
                    bool(layer.is_constraint),
                )
                for layer, _ in candidates
            }
            if len(contracts) != 1:
                raise ValueError(
                    f"Disjoint layers for metric {metric_key!r} do not share one canonical "
                    "partition aggregation contract"
                )


def coverage_overlaps(left: dict[str, Any], right: dict[str, Any]) -> bool:
    def values(
        coverage: dict[str, Any], plural: tuple[str, ...], singular: tuple[str, ...]
    ) -> set[str]:
        raw = next((coverage.get(key) for key in plural if coverage.get(key)), None)
        if raw is None:
            raw = next((coverage.get(key) for key in singular if coverage.get(key)), None)
        if raw is None:
            return set()
        if isinstance(raw, str):
            raw = [raw]
        return {str(item).upper() for item in raw}

    left_states = values(left, ("states", "state_codes"), ("state", "state_code"))
    right_states = values(right, ("states", "state_codes"), ("state", "state_code"))
    left_counties = values(left, ("county_fips", "counties"), ())
    right_counties = values(right, ("county_fips", "counties"), ())
    states_overlap = not left_states or not right_states or bool(left_states & right_states)
    counties_overlap = (
        not left_counties or not right_counties or bool(left_counties & right_counties)
    )
    return states_overlap and counties_overlap
