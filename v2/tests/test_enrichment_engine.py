from __future__ import annotations

import pytest

from landlens_v2.enrichment import (
    PROFILE_VERSION,
    ConstraintIntersection,
    EvidenceDomain,
    EvidenceLevel,
    Freshness,
    Recommendation,
    ResidentialSiteInput,
    screen_residential_site,
)
from landlens_v2.enrichment.engine import RESIDENTIAL_PROFILE_DEFINITION

EXPECTED_DOMAINS = ("flood", "wetlands", "access", "utilities", "jurisdiction", "market")


def complete_site(**overrides: object) -> ResidentialSiteInput:
    values: dict[str, object] = {
        "gross_gis_acres": 100.0,
        "appraisal_acres": 99.0,
        "parcel_count": 2,
        "owner_count": 1,
        "is_contiguous": True,
        "expected_evidence_domains": EXPECTED_DOMAINS,
        "constraint_layers": (
            ConstraintIntersection(
                "floodway",
                2.0,
                EvidenceLevel.CONFIRMED,
                Freshness.CURRENT,
                evidence_domain="flood",
            ),
            ConstraintIntersection(
                "wetlands",
                3.0,
                EvidenceLevel.CONFIRMED,
                Freshness.CURRENT,
                evidence_domain="wetlands",
            ),
        ),
        "mapped_unique_constraint_acres": 5.0,
        "evidence": tuple(
            EvidenceDomain(domain, EvidenceLevel.CONFIRMED, Freshness.CURRENT)
            for domain in ("access", "utilities", "jurisdiction", "market")
        ),
        "mapped_road_adjacency": True,
        "arterial_distance_miles": 1.0,
        "water_service_area_context": True,
        "sewer_service_area_context": True,
        "jurisdiction_context_available": True,
        "district_boundary_count": 0,
        "population_growth_percent": 10.0,
        "housing_growth_percent": 12.0,
    }
    values.update(overrides)
    return ResidentialSiteInput(**values)  # type: ignore[arg-type]


def component(result: object, key: str):
    return next(item for item in result.components if item.key == key)


def test_complete_high_quality_site_advances_with_five_components() -> None:
    result = screen_residential_site(complete_site())

    assert result.profile_version == PROFILE_VERSION
    assert result.mapped_unconstrained_acres == 95.0
    assert result.evidence_completeness_percent == 100.0
    assert result.confidence_label == "high"
    assert len(result.components) == 5
    assert all(item.score is not None for item in result.components)
    assert result.attractiveness_score == pytest.approx(95.7)
    assert result.recommendation is Recommendation.ADVANCE
    assert any("legal access" in question.lower() for question in result.open_questions)
    assert any("capacity" in question.lower() for question in result.open_questions)


def test_persisted_profile_weights_replay_the_engine_overall_score() -> None:
    result = screen_residential_site(complete_site())
    weights = RESIDENTIAL_PROFILE_DEFINITION["component_weights"]
    replayed = round(
        sum(component.score * weights[component.key] for component in result.components),
        1,
    )
    assert replayed == result.attractiveness_score


def test_unique_constraints_are_not_double_counted_and_floor_at_zero() -> None:
    result = screen_residential_site(
        complete_site(
            gross_gis_acres=50.0,
            mapped_unique_constraint_acres=60.0,
            constraint_layers=(
                ConstraintIntersection("flood", 40, EvidenceLevel.CONFIRMED),
                ConstraintIntersection("wetlands", 40, EvidenceLevel.CONFIRMED),
            ),
        )
    )

    assert result.mapped_unconstrained_acres == 0.0
    assert component(result, "physical_constraints").score == 0.0
    assert any("exceeds gross" in flag.lower() for flag in result.red_flags)
    assert result.recommendation is Recommendation.HOLD


def test_missing_values_are_unknown_not_zero_and_prevent_overall_score() -> None:
    site = ResidentialSiteInput(
        gross_gis_acres=100,
        parcel_count=1,
        expected_evidence_domains=("access", "utilities"),
    )

    result = screen_residential_site(site)

    assert result.mapped_unconstrained_acres is None
    assert result.attractiveness_score is None
    assert result.evidence_completeness_percent == 0
    assert all(item.score is None for item in result.components)
    assert result.recommendation is Recommendation.HOLD
    assert any("expected access" in question.lower() for question in result.open_questions)


def test_completeness_uses_only_explicit_expected_domains_and_freshness() -> None:
    site = ResidentialSiteInput(
        gross_gis_acres=10,
        parcel_count=1,
        expected_evidence_domains=("flood", "market"),
        evidence=(
            EvidenceDomain("flood", EvidenceLevel.CONFIRMED, Freshness.CURRENT),
            EvidenceDomain("market", EvidenceLevel.STRONG, Freshness.STALE),
            EvidenceDomain("extra", EvidenceLevel.CONFIRMED, Freshness.CURRENT),
        ),
    )

    result = screen_residential_site(site)

    # (1.0 + 0.85 * 0.60) / 2
    assert result.evidence_completeness_percent == 75.5
    assert result.confidence_label == "medium"


def test_confidence_does_not_change_attractiveness() -> None:
    complete = screen_residential_site(complete_site())
    weak = screen_residential_site(
        complete_site(
            evidence=tuple(
                EvidenceDomain(domain, EvidenceLevel.CONTEXT_ONLY, Freshness.STALE)
                for domain in ("access", "utilities", "jurisdiction", "market")
            ),
            constraint_layers=tuple(
                ConstraintIntersection(
                    layer.key,
                    layer.acres,
                    EvidenceLevel.CONTEXT_ONLY,
                    Freshness.STALE,
                    evidence_domain=layer.evidence_domain,
                )
                for layer in complete_site().constraint_layers
            ),
        )
    )

    assert weak.evidence_completeness_percent < complete.evidence_completeness_percent
    assert weak.attractiveness_score == complete.attractiveness_score
    assert weak.recommendation is Recommendation.HOLD


def test_constraint_evidence_can_satisfy_its_named_expected_domain() -> None:
    result = screen_residential_site(
        ResidentialSiteInput(
            gross_gis_acres=20,
            parcel_count=1,
            expected_evidence_domains=("flood",),
            constraint_layers=(
                ConstraintIntersection(
                    "floodway",
                    0,
                    EvidenceLevel.CONFIRMED,
                    Freshness.CURRENT,
                    evidence_domain="flood",
                ),
            ),
        )
    )

    assert result.evidence_completeness_percent == 100
    assert not any("expected flood" in item.lower() for item in result.open_questions)


def test_constraint_with_missing_acres_does_not_count_as_complete_evidence() -> None:
    result = screen_residential_site(
        ResidentialSiteInput(
            gross_gis_acres=20,
            parcel_count=1,
            expected_evidence_domains=("flood",),
            constraint_layers=(
                ConstraintIntersection(
                    "floodway",
                    None,
                    EvidenceLevel.CONFIRMED,
                    Freshness.CURRENT,
                    evidence_domain="flood",
                ),
            ),
        )
    )

    assert result.evidence_completeness_percent == 0
    assert any("intersection acreage" in item.lower() for item in result.open_questions)


def test_configured_constraint_threshold_is_an_explicit_fatal_gate() -> None:
    floodway = ConstraintIntersection(
        "floodway",
        12,
        EvidenceLevel.CONFIRMED,
        Freshness.CURRENT,
        reject_at_or_above_percent=10,
    )
    result = screen_residential_site(
        complete_site(constraint_layers=(floodway,), mapped_unique_constraint_acres=12)
    )

    assert result.recommendation is Recommendation.REJECT
    assert result.fatal_flaws == (
        "floodway affects 12.0% of gross GIS acreage, meeting the configured 10.0% "
        "rejection threshold.",
    )


def test_noncontiguous_multi_parcel_assembly_rejects() -> None:
    result = screen_residential_site(complete_site(is_contiguous=False))

    assert result.recommendation is Recommendation.REJECT
    assert "do not form one contiguous" in result.fatal_flaws[0]


def test_utility_and_access_language_never_asserts_capacity_or_legal_access() -> None:
    result = screen_residential_site(
        complete_site(
            mapped_road_adjacency=True,
            water_service_area_context=True,
            sewer_service_area_context=True,
        )
    )

    assert "legal access is unverified" in component(result, "access").explanation
    assert "capacity are unverified" in component(result, "infrastructure_context").explanation
    assert any("verify legal access" in item.lower() for item in result.open_questions)
    assert any("provider confirmation" in item.lower() for item in result.open_questions)


def test_market_component_requires_two_observations_without_treating_missing_as_zero() -> None:
    one_metric = screen_residential_site(
        complete_site(housing_growth_percent=None, population_growth_percent=10)
    )
    two_metrics = screen_residential_site(
        complete_site(housing_growth_percent=-5, population_growth_percent=10)
    )

    assert component(one_metric, "market_momentum").score is None
    assert one_metric.attractiveness_score is None
    assert component(two_metrics, "market_momentum").score == 55.0


def test_owner_fragmentation_and_acreage_variance_are_reviewable_red_flags() -> None:
    result = screen_residential_site(
        complete_site(owner_count=4, appraisal_acres=80, gross_gis_acres=100)
    )

    assert len(result.red_flags) == 2
    assert result.recommendation is Recommendation.HOLD


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"gross_gis_acres": 0}, "gross_gis_acres"),
        ({"parcel_count": 0}, "parcel_count"),
        ({"expected_evidence_domains": ()}, "expected_evidence_domains"),
        ({"mapped_unique_constraint_acres": -1}, "mapped_unique_constraint_acres"),
    ],
)
def test_invalid_inputs_fail_fast(kwargs: dict[str, object], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        complete_site(**kwargs)


def test_screening_is_deterministic() -> None:
    site = complete_site()

    assert screen_residential_site(site) == screen_residential_site(site)
