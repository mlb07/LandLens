"""Pure, deterministic residential site screening.

The engine deliberately knows nothing about databases or HTTP.  Its inputs are
metrics that have already been calculated for a site assembly, and its outputs
are suitable for persistence or presentation by another layer.

Missing values are represented by ``None`` and are never coerced to zero.  The
score describes relative attractiveness; confidence describes evidence
completeness.  Those are intentionally separate concepts.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import StrEnum
from typing import Final


class EvidenceLevel(StrEnum):
    """Strength of evidence supporting an observed fact."""

    CONFIRMED = "confirmed"
    STRONG = "strong_evidence"
    CONTEXT_ONLY = "context_only"
    UNKNOWN = "unknown"


class Freshness(StrEnum):
    """Whether an observation is current for its publisher/source."""

    CURRENT = "current"
    STALE = "stale"
    UNKNOWN = "unknown"


class Recommendation(StrEnum):
    ADVANCE = "advance"
    HOLD = "hold"
    REJECT = "reject"


@dataclass(frozen=True, slots=True)
class EvidenceDomain:
    """Evidence available for one explicitly expected screening domain."""

    domain: str
    level: EvidenceLevel
    freshness: Freshness = Freshness.UNKNOWN

    def __post_init__(self) -> None:
        _require_key(self.domain, "evidence domain")


@dataclass(frozen=True, slots=True)
class ConstraintIntersection:
    """A configured mapped constraint intersecting the assembled site.

    ``reject_at_or_above_percent`` makes a layer an explicit fatal-flaw gate.
    The engine has no hidden layer-name rules: thresholds must be configured by
    the caller and are evaluated only when acres are known.
    """

    key: str
    acres: float | None
    evidence: EvidenceLevel
    freshness: Freshness = Freshness.UNKNOWN
    evidence_domain: str | None = None
    reject_at_or_above_percent: float | None = None

    def __post_init__(self) -> None:
        _require_key(self.key, "constraint key")
        if self.evidence_domain is not None:
            _require_key(self.evidence_domain, "constraint evidence domain")
        _require_optional_nonnegative(self.acres, f"constraint {self.key!r} acres")
        threshold = self.reject_at_or_above_percent
        if threshold is not None and (not math.isfinite(threshold) or not 0 <= threshold <= 100):
            raise ValueError("constraint rejection percentage must be between 0 and 100")


@dataclass(frozen=True, slots=True)
class ResidentialSiteInput:
    """Calculated site-assembly facts consumed by the residential profile."""

    gross_gis_acres: float
    parcel_count: int
    expected_evidence_domains: tuple[str, ...]
    appraisal_acres: float | None = None
    owner_count: int | None = None
    is_contiguous: bool | None = None
    constraint_layers: tuple[ConstraintIntersection, ...] = ()
    mapped_unique_constraint_acres: float | None = None
    evidence: tuple[EvidenceDomain, ...] = ()

    # Access context.  Adjacency is a mapped observation, never proof of legal access.
    mapped_road_adjacency: bool | None = None
    arterial_distance_miles: float | None = None

    # Utility service-area context.  Neither field represents line location or capacity.
    water_service_area_context: bool | None = None
    sewer_service_area_context: bool | None = None

    # Jurisdiction/district context.
    jurisdiction_context_available: bool | None = None
    district_boundary_count: int | None = None

    # Growth observations, expressed as percentages over a caller-defined period.
    population_growth_percent: float | None = None
    household_growth_percent: float | None = None
    housing_growth_percent: float | None = None
    permit_growth_percent: float | None = None

    def __post_init__(self) -> None:
        _require_positive(self.gross_gis_acres, "gross_gis_acres")
        if isinstance(self.parcel_count, bool) or self.parcel_count < 1:
            raise ValueError("parcel_count must be at least 1")
        if not self.expected_evidence_domains:
            raise ValueError("expected_evidence_domains must explicitly list at least one domain")
        normalized_domains = tuple(_normalize_key(item) for item in self.expected_evidence_domains)
        if any(not item for item in normalized_domains):
            raise ValueError("expected evidence domains must not be blank")
        if len(set(normalized_domains)) != len(normalized_domains):
            raise ValueError("expected evidence domains must be unique")
        _require_optional_nonnegative(self.appraisal_acres, "appraisal_acres")
        _require_optional_nonnegative(
            self.mapped_unique_constraint_acres, "mapped_unique_constraint_acres"
        )
        _require_optional_nonnegative(self.arterial_distance_miles, "arterial_distance_miles")
        if self.owner_count is not None and (
            isinstance(self.owner_count, bool) or self.owner_count < 1
        ):
            raise ValueError("owner_count must be at least 1 when provided")
        if self.district_boundary_count is not None and (
            isinstance(self.district_boundary_count, bool) or self.district_boundary_count < 0
        ):
            raise ValueError("district_boundary_count cannot be negative")
        for name, value in (
            ("population_growth_percent", self.population_growth_percent),
            ("household_growth_percent", self.household_growth_percent),
            ("housing_growth_percent", self.housing_growth_percent),
            ("permit_growth_percent", self.permit_growth_percent),
        ):
            if value is not None and not math.isfinite(value):
                raise ValueError(f"{name} must be finite when provided")


@dataclass(frozen=True, slots=True)
class ScoreComponent:
    key: str
    weight: float
    score: float | None
    explanation: str
    missing_inputs: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ResidentialScreeningResult:
    profile_version: str
    mapped_unconstrained_acres: float | None
    evidence_completeness_percent: float
    confidence_label: str
    attractiveness_score: float | None
    components: tuple[ScoreComponent, ...]
    recommendation: Recommendation
    fatal_flaws: tuple[str, ...]
    red_flags: tuple[str, ...]
    open_questions: tuple[str, ...]


PROFILE_VERSION: Final = "residential-greenfield-v1"
CALCULATION_VERSION: Final = "residential-v2.1"
_COMPONENT_WEIGHTS: Final = {
    "physical_constraints": 0.30,
    "access": 0.20,
    "infrastructure_context": 0.15,
    "jurisdiction_context": 0.15,
    "market_momentum": 0.20,
}
_EVIDENCE_WEIGHTS: Final = {
    EvidenceLevel.CONFIRMED: 1.0,
    EvidenceLevel.STRONG: 0.85,
    EvidenceLevel.CONTEXT_ONLY: 0.60,
    EvidenceLevel.UNKNOWN: 0.0,
}
_FRESHNESS_WEIGHTS: Final = {
    Freshness.CURRENT: 1.0,
    Freshness.STALE: 0.60,
    Freshness.UNKNOWN: 0.75,
}
GROWTH_SCORE_ANCHORS: Final = (
    (-5.0, 20.0),
    (0.0, 50.0),
    (5.0, 75.0),
    (10.0, 90.0),
    (20.0, 100.0),
)
RESIDENTIAL_PROFILE_DEFINITION: Final = {
    "calculation_version": CALCULATION_VERSION,
    "profile_version": PROFILE_VERSION,
    "formula": "weighted_mean_of_all_five_components",
    "component_weights": _COMPONENT_WEIGHTS,
    "recommendation_gates": [
        {"key": "fatal_flaw", "result": "reject"},
        {"key": "red_flag", "result": "hold"},
        {"key": "missing_component", "result": "hold"},
        {"key": "evidence_completeness_percent", "operator": "<", "value": 75, "result": "hold"},
        {"key": "attractiveness_score", "operator": "<", "value": 70, "result": "hold"},
    ],
    "component_formulas": {
        "physical_constraints": "clamp(100 - constrained_percent * 1.25)",
        "access": {
            "adjacent_points": 70,
            "not_adjacent_points": 20,
            "distance": "max(0, 30 - miles * 3)",
        },
        "infrastructure_context": {"mapped_true": 50, "mapped_false": 10, "inputs": 2},
        "jurisdiction_context": {"district_count_scores": {"0": 100, "1": 85, "2": 65, "3+": 40}},
        "market_momentum": {
            "minimum_observations": 2,
            "growth_score_anchors": [list(anchor) for anchor in GROWTH_SCORE_ANCHORS],
        },
    },
    "evidence_weights": {key.value: value for key, value in _EVIDENCE_WEIGHTS.items()},
    "freshness_weights": {key.value: value for key, value in _FRESHNESS_WEIGHTS.items()},
    "confidence_thresholds": {"high_min": 80, "medium_min": 50},
}


def screen_residential_site(site: ResidentialSiteInput) -> ResidentialScreeningResult:
    """Apply the versioned residential-greenfield profile to a site assembly."""

    unconstrained = _mapped_unconstrained(site)
    completeness = _evidence_completeness(site)
    components = (
        _physical_component(site),
        _access_component(site),
        _infrastructure_component(site),
        _jurisdiction_component(site),
        _market_component(site),
    )

    attractiveness: float | None = None
    if all(component.score is not None for component in components):
        attractiveness = round(
            sum(
                component.score * component.weight
                for component in components
                if component.score is not None
            ),
            1,
        )

    fatal_flaws: list[str] = []
    red_flags: list[str] = []
    questions: list[str] = []

    if site.is_contiguous is False:
        fatal_flaws.append("The selected parcels do not form one contiguous site assembly.")
    elif site.is_contiguous is None and site.parcel_count > 1:
        questions.append("Confirm that every selected parcel forms a contiguous site assembly.")

    for layer in site.constraint_layers:
        if layer.acres is None:
            questions.append(f"Determine the mapped intersection acreage for {layer.key}.")
            continue
        percent = layer.acres / site.gross_gis_acres * 100
        if (
            layer.reject_at_or_above_percent is not None
            and percent >= layer.reject_at_or_above_percent
        ):
            fatal_flaws.append(
                f"{layer.key} affects {percent:.1f}% of gross GIS acreage, meeting the "
                f"configured {layer.reject_at_or_above_percent:.1f}% rejection threshold."
            )

    if (
        site.mapped_unique_constraint_acres is not None
        and site.mapped_unique_constraint_acres > site.gross_gis_acres
    ):
        red_flags.append(
            "Mapped unique constraint acreage exceeds gross GIS acreage; verify geometry and "
            "overlay calculations."
        )
    if site.appraisal_acres is not None:
        variance = abs(site.gross_gis_acres - site.appraisal_acres) / site.gross_gis_acres * 100
        if variance > 5:
            red_flags.append(
                f"GIS and appraisal acreage differ by {variance:.1f}%; reconcile source acreage."
            )
    if site.owner_count is None:
        questions.append("Determine ownership fragmentation for the assembled parcels.")
    elif site.owner_count > 1:
        red_flags.append(
            f"The assembly has {site.owner_count} reported ownership groups; "
            "review assemblage risk."
        )

    # These statements are intentionally unconditional. Mapped road/service-area
    # context cannot establish the legal or engineering conclusions.
    questions.append("Verify legal access, frontage rights, and permitted ingress/egress.")
    questions.append(
        "Obtain provider confirmation of water and sewer line location, service availability, "
        "and capacity."
    )

    observed_domains = _observed_domain_strengths(site)
    for domain in site.expected_evidence_domains:
        if observed_domains.get(_normalize_key(domain), 0.0) == 0:
            questions.append(f"Obtain usable evidence for the expected {domain} domain.")

    for component in components:
        questions.extend(component.missing_inputs)

    if fatal_flaws:
        recommendation = Recommendation.REJECT
    elif red_flags or attractiveness is None or completeness < 75 or attractiveness < 70:
        recommendation = Recommendation.HOLD
    else:
        recommendation = Recommendation.ADVANCE

    return ResidentialScreeningResult(
        profile_version=PROFILE_VERSION,
        mapped_unconstrained_acres=unconstrained,
        evidence_completeness_percent=completeness,
        confidence_label=_confidence_label(completeness),
        attractiveness_score=attractiveness,
        components=components,
        recommendation=recommendation,
        fatal_flaws=tuple(_dedupe(fatal_flaws)),
        red_flags=tuple(_dedupe(red_flags)),
        open_questions=tuple(_dedupe(questions)),
    )


def _mapped_unconstrained(site: ResidentialSiteInput) -> float | None:
    if site.mapped_unique_constraint_acres is None:
        return None
    return round(max(site.gross_gis_acres - site.mapped_unique_constraint_acres, 0.0), 3)


def _physical_component(site: ResidentialSiteInput) -> ScoreComponent:
    key = "physical_constraints"
    unique = site.mapped_unique_constraint_acres
    if unique is None:
        return _missing_component(key, "Calculate unique mapped constraint acreage.")
    constrained_percent = min(unique / site.gross_gis_acres * 100, 100)
    score = _clamp(100 - constrained_percent * 1.25)
    return ScoreComponent(
        key,
        _COMPONENT_WEIGHTS[key],
        score,
        f"Unique mapped constraints affect {constrained_percent:.1f}% of gross GIS acreage.",
    )


def _access_component(site: ResidentialSiteInput) -> ScoreComponent:
    key = "access"
    missing: list[str] = []
    if site.mapped_road_adjacency is None:
        missing.append("Determine mapped public-road adjacency.")
    if site.arterial_distance_miles is None:
        missing.append("Determine mapped distance to the nearest arterial road.")
    if missing:
        return _missing_component(key, *missing)
    adjacency_points = 70 if site.mapped_road_adjacency else 20
    distance_points = max(0.0, 30 - site.arterial_distance_miles * 3)
    return ScoreComponent(
        key,
        _COMPONENT_WEIGHTS[key],
        _clamp(adjacency_points + distance_points),
        "Score uses mapped road adjacency and arterial distance only; legal access is unverified.",
    )


def _infrastructure_component(site: ResidentialSiteInput) -> ScoreComponent:
    key = "infrastructure_context"
    missing: list[str] = []
    if site.water_service_area_context is None:
        missing.append("Establish mapped water service-area context.")
    if site.sewer_service_area_context is None:
        missing.append("Establish mapped sewer service-area context.")
    if missing:
        return _missing_component(key, *missing)
    score = (50 if site.water_service_area_context else 10) + (
        50 if site.sewer_service_area_context else 10
    )
    return ScoreComponent(
        key,
        _COMPONENT_WEIGHTS[key],
        float(score),
        "Score reflects mapped service-area context only; line location and capacity are "
        "unverified.",
    )


def _jurisdiction_component(site: ResidentialSiteInput) -> ScoreComponent:
    key = "jurisdiction_context"
    missing: list[str] = []
    if site.jurisdiction_context_available is not True:
        missing.append("Establish current jurisdiction and development-authority context.")
    if site.district_boundary_count is None:
        missing.append("Determine intersecting district-boundary count.")
    if missing:
        return _missing_component(key, *missing)
    count = site.district_boundary_count
    score = 100 if count == 0 else 85 if count == 1 else 65 if count == 2 else 40
    return ScoreComponent(
        key,
        _COMPONENT_WEIGHTS[key],
        float(score),
        f"The site intersects {count} configured district boundaries.",
    )


def _market_component(site: ResidentialSiteInput) -> ScoreComponent:
    key = "market_momentum"
    observations = {
        "population": site.population_growth_percent,
        "household": site.household_growth_percent,
        "housing": site.housing_growth_percent,
        "permit": site.permit_growth_percent,
    }
    known = {name: value for name, value in observations.items() if value is not None}
    if len(known) < 2:
        return _missing_component(
            key, "Provide at least two current demographic or residential-permit growth measures."
        )
    scores = [_growth_score(value) for value in known.values()]
    return ScoreComponent(
        key,
        _COMPONENT_WEIGHTS[key],
        round(sum(scores) / len(scores), 1),
        f"Score uses {len(known)} available growth measures: {', '.join(known)}.",
    )


def _growth_score(value: float) -> float:
    # Piecewise linear, monotonic, and deliberately bounded so extreme values do
    # not overwhelm the other professional components.
    anchors = GROWTH_SCORE_ANCHORS
    if value <= anchors[0][0]:
        return anchors[0][1]
    if value >= anchors[-1][0]:
        return anchors[-1][1]
    for (left_x, left_y), (right_x, right_y) in zip(anchors, anchors[1:], strict=True):
        if value <= right_x:
            position = (value - left_x) / (right_x - left_x)
            return left_y + position * (right_y - left_y)
    raise AssertionError("unreachable growth score interval")


def _evidence_completeness(site: ResidentialSiteInput) -> float:
    strengths = _observed_domain_strengths(site)
    expected = [_normalize_key(domain) for domain in site.expected_evidence_domains]
    return round(sum(strengths.get(domain, 0.0) for domain in expected) / len(expected) * 100, 1)


def _observed_domain_strengths(site: ResidentialSiteInput) -> dict[str, float]:
    strengths: dict[str, float] = {}
    observations = list(site.evidence)
    observations.extend(
        EvidenceDomain(
            layer.evidence_domain or layer.key,
            layer.evidence,
            layer.freshness,
        )
        for layer in site.constraint_layers
        if layer.acres is not None
    )
    for observation in observations:
        key = _normalize_key(observation.domain)
        strength = _EVIDENCE_WEIGHTS[observation.level] * _FRESHNESS_WEIGHTS[observation.freshness]
        strengths[key] = max(strengths.get(key, 0.0), strength)
    return strengths


def _missing_component(key: str, *missing: str) -> ScoreComponent:
    return ScoreComponent(
        key,
        _COMPONENT_WEIGHTS[key],
        None,
        "Insufficient inputs; this component is not scored.",
        tuple(missing),
    )


def _confidence_label(completeness: float) -> str:
    if completeness >= 80:
        return "high"
    if completeness >= 50:
        return "medium"
    return "low"


def _clamp(value: float) -> float:
    return round(min(max(value, 0.0), 100.0), 1)


def _normalize_key(value: str) -> str:
    return value.strip().casefold()


def _require_key(value: str, label: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must not be blank")


def _require_positive(value: float, label: str) -> None:
    if isinstance(value, bool) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"{label} must be a finite value greater than zero")


def _require_optional_nonnegative(value: float | None, label: str) -> None:
    if value is not None and (isinstance(value, bool) or not math.isfinite(value) or value < 0):
        raise ValueError(f"{label} must be a finite non-negative value when provided")


def _dedupe(values: list[str]) -> list[str]:
    return list(dict.fromkeys(values))
