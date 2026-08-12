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


class ProvenanceSummary(ApiModel):
    source: str
    dataset_key: str
    dataset_name: str
    publisher: str
    source_url: str
    effective_date: date | None = None
    artifact_checksum_sha256: str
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
    parcels: list[SiteParcelRead] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class AddSiteParcel(ApiModel):
    included_snapshot_id: uuid.UUID | None = None
    inclusion_order: int = Field(default=0, ge=0)
    user_note: str | None = None
    expected_site_version: int = Field(gt=0)


class SiteListResponse(ApiModel):
    items: list[SiteRead]
    limit: int
    offset: int
