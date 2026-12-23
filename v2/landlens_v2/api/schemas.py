from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ApiModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class HealthResponse(ApiModel):
    status: Literal["ok", "degraded"]
    database: Literal["available", "unavailable"]
    version: str


class ProvenanceArtifact(ApiModel):
    role: Literal["geometry", "attributes"]
    source_url: str
    original_filename: str | None = None
    effective_date: date | None = None
    artifact_checksum_sha256: str
    contributed_fields: list[str] = Field(default_factory=list)


class ProvenanceSummary(ApiModel):
    source: str
    dataset_key: str
    dataset_name: str
    publisher: str
    source_url: str
    effective_date: date | None = None
    artifact_checksum_sha256: str
    artifacts: list[ProvenanceArtifact] = Field(default_factory=list)
    limitations: str | None = None


class ParcelIdentifierRead(ApiModel):
    namespace: str
    identifier: str
    valid_from: date | None = None
    valid_to: date | None = None


class ParcelSummary(ApiModel):
    id: uuid.UUID
    state_code: str
    county_fips: str
    status: str
    primary_identifier: ParcelIdentifierRead | None = None
    situs_address: str | None = None
    gis_acres: Decimal | None = None
    appraisal_acres: Decimal | None = None
    centroid: dict[str, Any] | None = None


class ParcelDetail(ParcelSummary):
    identifiers: list[ParcelIdentifierRead] = Field(default_factory=list)
    snapshot_id: uuid.UUID
    effective_date: date
    geometry: dict[str, Any]
    legal_description: str | None = None
    land_use_code: str | None = None
    land_use_description: str | None = None
    assessed_value: Decimal | None = None
    market_value: Decimal | None = None
    land_value: Decimal | None = None
    improvement_value: Decimal | None = None
    appraised_value: Decimal | None = None
    building_count: int | None = None
    agricultural_exemption: bool | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)
    reported_owners: list[str] = Field(default_factory=list)
    provenance: ProvenanceSummary


class ParcelSearchResponse(ApiModel):
    items: list[ParcelSummary]
    limit: int
    offset: int


class CreateWorkspace(ApiModel):
    name: str = Field(min_length=1, max_length=200)
    slug: str = Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=100)


class WorkspaceRead(ApiModel):
    id: uuid.UUID
    name: str
    slug: str
    created_at: datetime
    updated_at: datetime


SiteStage = Literal["screening", "diligence", "offer", "contract", "closed", "archived"]
Recommendation = Literal["advance", "hold", "reject"]


class CreateSite(ApiModel):
    client_site_id: uuid.UUID | None = None
    name: str = Field(min_length=1, max_length=240)
    stage: SiteStage = "screening"
    intended_use: str = Field(default="residential", min_length=1, max_length=120)
    notes: str | None = None


class UpdateSite(ApiModel):
    name: str | None = Field(default=None, min_length=1, max_length=240)
    stage: SiteStage | None = None
    intended_use: str | None = Field(default=None, min_length=1, max_length=120)
    recommendation: Recommendation | None = None
    notes: str | None = None
    expected_version: int = Field(gt=0)

    @model_validator(mode="after")
    def require_change(self) -> UpdateSite:
        fields = self.model_fields_set - {"expected_version"}
        if not fields:
            raise ValueError("at least one site field must be supplied")
        return self


class SiteParcelRead(ApiModel):
    parcel_id: uuid.UUID
    included_snapshot_id: uuid.UUID
    inclusion_order: int
    user_note: str | None = None
    identifier: ParcelIdentifierRead | None = None
    gis_acres: Decimal | None = None


class SiteRead(ApiModel):
    id: uuid.UUID
    workspace_id: uuid.UUID
    client_site_id: uuid.UUID | None = None
    name: str
    stage: str
    intended_use: str
    recommendation: str | None = None
    notes: str | None = None
    version: int
    current_snapshot_id: uuid.UUID | None = None
    parcel_count: int = 0
    gross_acres: Decimal = Decimal("0")
    is_contiguous: bool | None = None
    has_stale_parcel_snapshots: bool = False
    stale_parcel_ids: list[uuid.UUID] = Field(default_factory=list)
    parcels: list[SiteParcelRead] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class AddSiteParcel(ApiModel):
    included_snapshot_id: uuid.UUID | None = None
    inclusion_order: int = Field(default=0, ge=0)
    user_note: str | None = None
    expected_site_version: int = Field(gt=0)


class RefreshSiteParcels(ApiModel):
    expected_site_version: int = Field(gt=0)


class SiteListResponse(ApiModel):
    items: list[SiteRead]
    limit: int
    offset: int


class EnrichmentRequest(ApiModel):
    expected_site_version: int = Field(gt=0)
    calculation_version: Literal["residential-v2.1"] = "residential-v2.1"
    score_profile_key: Literal["residential-greenfield"] = "residential-greenfield"


class EnrichmentMetricRead(ApiModel):
    key: str
    label: str
    unit: str | None = None
    numeric_value: Decimal | None = None
    text_value: str | None = None
    json_value: dict[str, Any] | list[Any] | None = None
    calculation_version: str


class EnrichmentEvidenceRead(ApiModel):
    fact_type: str
    evidence_class: str
    source: str | None = None
    effective_date: date | None = None
    observed_at: datetime
    confidence: Decimal = Field(ge=0, le=1)
    fresh: bool | None = None
    limitation: str | None = None
    dataset_key: str | None = None
    source_url: str | None = None
    artifact_checksum_sha256: str | None = None
    source_record_ids: list[uuid.UUID] = Field(default_factory=list)
    contributing_record_count: int = Field(default=0, ge=0)
    contributing_records_truncated: bool = False


class EnrichmentSummary(ApiModel):
    parcel_count: int
    gross_gis_acres: Decimal
    appraisal_acres: Decimal | None = None
    ownership_count: int | None = None
    is_contiguous: bool | None = None
    unique_constraint_acres: Decimal | None = None
    mapped_unconstrained_acres: Decimal | None = None
    data_completeness: Decimal = Field(ge=0, le=1)
    is_full_site_analysis: bool


class ScoreComponentRead(ApiModel):
    key: str
    score: Decimal | None = None
    weight: Decimal
    explanation: str
    metric_references: list[dict[str, Any]] = Field(default_factory=list)


class EnrichmentScoreRead(ApiModel):
    profile: str
    profile_key: str
    profile_version: str
    overall_score: Decimal | None = None
    confidence: Decimal = Field(ge=0, le=1)
    recommendation: Recommendation
    components: list[ScoreComponentRead] = Field(default_factory=list)
    red_flags: list[dict[str, Any]] = Field(default_factory=list)
    open_questions: list[dict[str, Any]] = Field(default_factory=list)


class EnrichmentResponse(ApiModel):
    job: uuid.UUID
    job_id: uuid.UUID
    status: Literal["pending", "running", "succeeded", "failed", "cancelled"]
    site_snapshot_id: uuid.UUID | None = None
    site_version: int
    current_site_version: int
    is_current_site_version: bool
    is_current_inputs: bool
    calculation_version: str
    input_fingerprint: str | None = None
    input_manifest: dict[str, Any] | None = None
    summary: EnrichmentSummary | None = None
    metrics: list[EnrichmentMetricRead] = Field(default_factory=list)
    evidence: list[EnrichmentEvidenceRead] = Field(default_factory=list)
    score: EnrichmentScoreRead | None = None


class ParcelScreenerMetric(ApiModel):
    key: str
    label: str
    unit: str | None = None
    numeric_value: Decimal | None = None
    text_value: str | None = None
    json_value: dict[str, Any] | None = None
    calculation_version: str
    computed_at: datetime
    evidence_id: uuid.UUID | None = None
    effective_date: date | None = None
    freshness: Literal["current", "unknown"] = "unknown"
    limitation: str | None = None
    source: str | None = None
    dataset_key: str | None = None
    source_url: str | None = None
    artifact_checksums: list[str] = Field(default_factory=list)
    source_artifact_ids: list[uuid.UUID] = Field(default_factory=list)
    method: str | None = None
    source_record_ids: list[uuid.UUID] = Field(default_factory=list)
    contributing_record_count: int = Field(default=0, ge=0)
    contributing_records_truncated: bool = False


class ParcelScreenerItem(ApiModel):
    parcel: ParcelSummary
    mapped_unconstrained_acres: Decimal | None = None
    unique_constraint_percent: Decimal | None = None
    data_completeness: Decimal | None = Field(default=None, ge=0, le=1)
    precomputed_at: datetime | None = None
    metrics: list[ParcelScreenerMetric] = Field(default_factory=list)


class ParcelScreenerResponse(ApiModel):
    items: list[ParcelScreenerItem]
    limit: int
    offset: int
    total: int
