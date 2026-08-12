from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from geoalchemy2 import Geometry
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    type_annotation_map = {dict[str, Any]: JSONB}


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class UuidPrimaryKeyMixin:
    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=func.gen_random_uuid(),
    )


class Workspace(UuidPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "workspace"

    name: Mapped[str] = mapped_column(String(200), nullable=False)
    slug: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)


class WorkspaceMember(TimestampMixin, Base):
    __tablename__ = "workspace_member"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workspace.id", ondelete="CASCADE"), primary_key=True
    )
    user_subject: Mapped[str] = mapped_column(String(255), primary_key=True)
    role: Mapped[str] = mapped_column(String(30), nullable=False, default="member")
    __table_args__ = (CheckConstraint("role IN ('owner','admin','member','viewer')"),)


class SourceDataset(UuidPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "source_dataset"

    key: Mapped[str] = mapped_column(String(120), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(240), nullable=False)
    publisher: Mapped[str] = mapped_column(String(240), nullable=False)
    source_url: Mapped[str] = mapped_column(Text, nullable=False)
    license_name: Mapped[str | None] = mapped_column(String(240))
    license_url: Mapped[str | None] = mapped_column(Text)
    coverage: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    update_cadence: Mapped[str | None] = mapped_column(String(120))
    limitations: Mapped[str | None] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class SourceArtifact(UuidPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "source_artifact"

    dataset_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("source_dataset.id", ondelete="RESTRICT"), nullable=False
    )
    original_filename: Mapped[str] = mapped_column(Text, nullable=False)
    storage_uri: Mapped[str] = mapped_column(Text, nullable=False)
    downloaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    effective_date: Mapped[date | None] = mapped_column(Date)
    checksum_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    byte_size: Mapped[int] = mapped_column(BigInteger, nullable=False)
    media_type: Mapped[str | None] = mapped_column(String(160))
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSONB, nullable=False, default=dict
    )
    __table_args__ = (UniqueConstraint("dataset_id", "checksum_sha256"),)


class IngestionJob(UuidPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "ingestion_job"

    dataset_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("source_dataset.id", ondelete="RESTRICT"), nullable=False
    )
    artifact_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("source_artifact.id", ondelete="RESTRICT")
    )
    code_version: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="pending")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    records_seen: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    records_loaded: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    records_rejected: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    errors: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    parameters: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    __table_args__ = (
        CheckConstraint("status IN ('pending','running','succeeded','failed','cancelled')"),
    )


class SourceRecord(UuidPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "source_record"

    dataset_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("source_dataset.id", ondelete="RESTRICT"), nullable=False
    )
    artifact_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("source_artifact.id", ondelete="RESTRICT"), nullable=False
    )
    ingestion_job_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ingestion_job.id", ondelete="RESTRICT"), nullable=False
    )
    source_key: Mapped[str] = mapped_column(Text, nullable=False)
    raw_attributes: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    source_geometry: Mapped[Any | None] = mapped_column(Geometry("GEOMETRY", srid=4326))
    __table_args__ = (
        UniqueConstraint("dataset_id", "artifact_id", "source_key"),
        Index("ix_source_record_source_key", "dataset_id", "source_key"),
    )


class Parcel(UuidPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "parcel"

    country_code: Mapped[str] = mapped_column(String(2), nullable=False, default="US")
    state_code: Mapped[str] = mapped_column(String(2), nullable=False)
    county_fips: Mapped[str] = mapped_column(String(5), nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="active")
    current_snapshot_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("parcel_snapshot.id", use_alter=True, ondelete="SET NULL")
    )
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    identifiers: Mapped[list[ParcelIdentifier]] = relationship(
        back_populates="parcel", cascade="all, delete-orphan"
    )
    snapshots: Mapped[list[ParcelSnapshot]] = relationship(
        back_populates="parcel",
        cascade="all, delete-orphan",
        foreign_keys="ParcelSnapshot.parcel_id",
    )
    __table_args__ = (
        CheckConstraint("status IN ('active','retired','superseded','unknown')"),
        Index("ix_parcel_geography", "state_code", "county_fips", "status"),
    )


class ParcelIdentifier(Base):
    __tablename__ = "parcel_identifier"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=func.gen_random_uuid(),
    )
    parcel_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("parcel.id", ondelete="CASCADE"), nullable=False
    )
    namespace: Mapped[str] = mapped_column(String(160), nullable=False)
    identifier: Mapped[str] = mapped_column(String(240), nullable=False)
    valid_from: Mapped[date | None] = mapped_column(Date)
    valid_to: Mapped[date | None] = mapped_column(Date)
    source_dataset_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("source_dataset.id", ondelete="SET NULL")
    )
    parcel: Mapped[Parcel] = relationship(back_populates="identifiers")
    __table_args__ = (
        UniqueConstraint("namespace", "identifier", "valid_from"),
        Index("ix_parcel_identifier_lookup", "namespace", "identifier"),
    )


class ParcelSnapshot(UuidPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "parcel_snapshot"

    parcel_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("parcel.id", ondelete="CASCADE"), nullable=False
    )
    source_record_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("source_record.id", ondelete="RESTRICT"), nullable=False
    )
    effective_date: Mapped[date] = mapped_column(Date, nullable=False)
    valid_to: Mapped[date | None] = mapped_column(Date)
    geometry: Mapped[Any] = mapped_column(Geometry("MULTIPOLYGON", srid=4326), nullable=False)
    centroid: Mapped[Any | None] = mapped_column(Geometry("POINT", srid=4326))
    gis_acres: Mapped[Decimal | None] = mapped_column(Numeric(16, 6))
    appraisal_acres: Mapped[Decimal | None] = mapped_column(Numeric(16, 6))
    situs_address: Mapped[str | None] = mapped_column(Text)
    legal_description: Mapped[str | None] = mapped_column(Text)
    land_use_code: Mapped[str | None] = mapped_column(String(120))
    land_use_description: Mapped[str | None] = mapped_column(Text)
    assessed_value: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    market_value: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    attributes: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    parcel: Mapped[Parcel] = relationship(back_populates="snapshots", foreign_keys=[parcel_id])
    __table_args__ = (
        UniqueConstraint("parcel_id", "source_record_id", "effective_date"),
        Index("ix_parcel_snapshot_geometry", "geometry", postgresql_using="gist"),
        Index("ix_parcel_snapshot_address", func.lower(situs_address), postgresql_using="btree"),
    )


class ParcelRelationship(UuidPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "parcel_relationship"

    predecessor_parcel_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("parcel.id", ondelete="RESTRICT"), nullable=False
    )
    successor_parcel_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("parcel.id", ondelete="RESTRICT"), nullable=False
    )
    relationship_type: Mapped[str] = mapped_column(String(30), nullable=False)
    confidence: Mapped[Decimal] = mapped_column(Numeric(5, 4), nullable=False)
    evidence_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("evidence.id", use_alter=True, ondelete="SET NULL")
    )
    __table_args__ = (
        CheckConstraint("predecessor_parcel_id <> successor_parcel_id"),
        CheckConstraint(
            "relationship_type IN ('split','merge','rekey','boundary_change','possible_match')"
        ),
        CheckConstraint("confidence >= 0 AND confidence <= 1"),
        UniqueConstraint("predecessor_parcel_id", "successor_parcel_id", "relationship_type"),
    )


class Party(UuidPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "party"

    normalized_display_name: Mapped[str] = mapped_column(Text, nullable=False)
    party_type: Mapped[str] = mapped_column(String(30), nullable=False, default="unknown")
    protected_attributes: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict
    )
    __table_args__ = (
        CheckConstraint("party_type IN ('person','organization','government','trust','unknown')"),
    )


class ParcelOwnership(UuidPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "parcel_ownership"

    parcel_snapshot_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("parcel_snapshot.id", ondelete="CASCADE"), nullable=False
    )
    party_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("party.id", ondelete="SET NULL")
    )
    reported_owner_text: Mapped[str] = mapped_column(Text, nullable=False)
    ownership_share: Mapped[Decimal | None] = mapped_column(Numeric(7, 6))
    source_record_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("source_record.id", ondelete="RESTRICT"), nullable=False
    )
    confidence: Mapped[Decimal] = mapped_column(Numeric(5, 4), nullable=False, default=1)
    __table_args__ = (
        CheckConstraint(
            "ownership_share IS NULL OR (ownership_share > 0 AND ownership_share <= 1)"
        ),
        CheckConstraint("confidence >= 0 AND confidence <= 1"),
    )


class Site(UuidPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "site"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workspace.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(240), nullable=False)
    stage: Mapped[str] = mapped_column(String(40), nullable=False, default="screening")
    intended_use: Mapped[str] = mapped_column(String(120), nullable=False, default="residential")
    recommendation: Mapped[str | None] = mapped_column(String(30))
    notes: Mapped[str | None] = mapped_column(Text)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    current_snapshot_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("site_snapshot.id", use_alter=True, ondelete="SET NULL")
    )
    __table_args__ = (
        CheckConstraint("recommendation IS NULL OR recommendation IN ('advance','hold','reject')"),
        CheckConstraint("version > 0"),
        Index("ix_site_workspace_updated", "workspace_id", "updated_at"),
    )


class SiteParcel(TimestampMixin, Base):
    __tablename__ = "site_parcel"

    site_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("site.id", ondelete="CASCADE"), primary_key=True
    )
    parcel_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("parcel.id", ondelete="RESTRICT"), primary_key=True
    )
    included_snapshot_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("parcel_snapshot.id", ondelete="RESTRICT"), nullable=False
    )
    inclusion_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    user_note: Mapped[str | None] = mapped_column(Text)
    __table_args__ = (CheckConstraint("inclusion_order >= 0"),)


class SiteSnapshot(UuidPrimaryKeyMixin, Base):
    __tablename__ = "site_snapshot"

    site_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("site.id", ondelete="CASCADE"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    combined_geometry: Mapped[Any | None] = mapped_column(Geometry("MULTIPOLYGON", srid=4326))
    gross_acres: Mapped[Decimal] = mapped_column(Numeric(16, 6), nullable=False, default=0)
    parcel_count: Mapped[int] = mapped_column(Integer, nullable=False)
    owner_count: Mapped[int | None] = mapped_column(Integer)
    is_contiguous: Mapped[bool | None] = mapped_column(Boolean)
    parcel_snapshot_ids: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    calculation_version: Mapped[str] = mapped_column(String(120), nullable=False)
    __table_args__ = (
        Index("ix_site_snapshot_geometry", "combined_geometry", postgresql_using="gist"),
    )


class Evidence(UuidPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "evidence"

    subject_type: Mapped[str] = mapped_column(String(40), nullable=False)
    subject_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    fact_type: Mapped[str] = mapped_column(String(160), nullable=False)
    evidence_class: Mapped[str] = mapped_column(String(40), nullable=False)
    source_record_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("source_record.id", ondelete="SET NULL")
    )
    source_artifact_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("source_artifact.id", ondelete="SET NULL")
    )
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    effective_date: Mapped[date | None] = mapped_column(Date)
    confidence: Mapped[Decimal] = mapped_column(Numeric(5, 4), nullable=False)
    limitation: Mapped[str | None] = mapped_column(Text)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    __table_args__ = (
        CheckConstraint(
            "subject_type IN ('parcel','parcel_snapshot','site','site_snapshot',"
            "'metric','score','document')"
        ),
        CheckConstraint(
            "evidence_class IN ('authoritative','confirmed','strong','context',"
            "'user_provided','unknown')"
        ),
        CheckConstraint("confidence >= 0 AND confidence <= 1"),
        Index("ix_evidence_subject", "subject_type", "subject_id", "fact_type"),
    )


class MetricDefinition(UuidPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "metric_definition"

    key: Mapped[str] = mapped_column(String(160), nullable=False)
    label: Mapped[str] = mapped_column(String(240), nullable=False)
    unit: Mapped[str | None] = mapped_column(String(80))
    subject_level: Mapped[str] = mapped_column(String(30), nullable=False)
    methodology: Mapped[str] = mapped_column(Text, nullable=False)
    version: Mapped[str] = mapped_column(String(80), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    __table_args__ = (
        CheckConstraint("subject_level IN ('parcel','site','both')"),
        UniqueConstraint("key", "version"),
    )


class ParcelMetric(UuidPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "parcel_metric"

    parcel_snapshot_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("parcel_snapshot.id", ondelete="CASCADE"), nullable=False
    )
    metric_definition_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("metric_definition.id", ondelete="RESTRICT"), nullable=False
    )
    numeric_value: Mapped[Decimal | None] = mapped_column(Numeric(24, 8))
    text_value: Mapped[str | None] = mapped_column(Text)
    json_value: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    result_geometry: Mapped[Any | None] = mapped_column(Geometry("GEOMETRY", srid=4326))
    calculation_version: Mapped[str] = mapped_column(String(120), nullable=False)
    evidence_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("evidence.id", ondelete="SET NULL")
    )
    __table_args__ = (
        UniqueConstraint("parcel_snapshot_id", "metric_definition_id", "calculation_version"),
        CheckConstraint(
            "num_nonnulls(numeric_value, text_value, json_value, result_geometry) >= 1"
        ),
    )


class SiteMetric(UuidPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "site_metric"

    site_snapshot_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("site_snapshot.id", ondelete="CASCADE"), nullable=False
    )
    metric_definition_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("metric_definition.id", ondelete="RESTRICT"), nullable=False
    )
    numeric_value: Mapped[Decimal | None] = mapped_column(Numeric(24, 8))
    text_value: Mapped[str | None] = mapped_column(Text)
    json_value: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    result_geometry: Mapped[Any | None] = mapped_column(Geometry("GEOMETRY", srid=4326))
    calculation_version: Mapped[str] = mapped_column(String(120), nullable=False)
    evidence_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("evidence.id", ondelete="SET NULL")
    )
    __table_args__ = (
        UniqueConstraint("site_snapshot_id", "metric_definition_id", "calculation_version"),
        CheckConstraint(
            "num_nonnulls(numeric_value, text_value, json_value, result_geometry) >= 1"
        ),
    )


class ScoreProfile(UuidPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "score_profile"

    name: Mapped[str] = mapped_column(String(200), nullable=False)
    intended_use: Mapped[str] = mapped_column(String(120), nullable=False)
    geography_scope: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    version: Mapped[str] = mapped_column(String(80), nullable=False)
    gates: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    curves: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    active_from: Mapped[date] = mapped_column(Date, nullable=False)
    active_to: Mapped[date | None] = mapped_column(Date)
    __table_args__ = (UniqueConstraint("name", "version"),)


class ScoreResult(UuidPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "score_result"

    site_snapshot_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("site_snapshot.id", ondelete="CASCADE"), nullable=False
    )
    score_profile_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("score_profile.id", ondelete="RESTRICT"), nullable=False
    )
    overall_score: Mapped[Decimal | None] = mapped_column(Numeric(7, 3))
    confidence: Mapped[Decimal] = mapped_column(Numeric(5, 4), nullable=False)
    recommendation: Mapped[str] = mapped_column(String(30), nullable=False)
    red_flags: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    missing_inputs: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list
    )
    calculation_version: Mapped[str] = mapped_column(String(120), nullable=False)
    __table_args__ = (
        CheckConstraint("overall_score IS NULL OR (overall_score >= 0 AND overall_score <= 100)"),
        CheckConstraint("confidence >= 0 AND confidence <= 1"),
        CheckConstraint("recommendation IN ('advance','hold','reject')"),
        UniqueConstraint("site_snapshot_id", "score_profile_id", "calculation_version"),
    )


class ScoreComponent(UuidPrimaryKeyMixin, Base):
    __tablename__ = "score_component"

    score_result_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("score_result.id", ondelete="CASCADE"), nullable=False
    )
    component_key: Mapped[str] = mapped_column(String(160), nullable=False)
    score: Mapped[Decimal | None] = mapped_column(Numeric(7, 3))
    weight: Mapped[Decimal] = mapped_column(Numeric(7, 6), nullable=False)
    explanation: Mapped[str] = mapped_column(Text, nullable=False)
    metric_references: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list
    )
    __table_args__ = (
        CheckConstraint("score IS NULL OR (score >= 0 AND score <= 100)"),
        CheckConstraint("weight >= 0 AND weight <= 1"),
        UniqueConstraint("score_result_id", "component_key"),
    )


class UploadedDocument(UuidPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "uploaded_document"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workspace.id", ondelete="CASCADE"), nullable=False
    )
    site_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("site.id", ondelete="CASCADE")
    )
    document_type: Mapped[str] = mapped_column(String(120), nullable=False)
    original_filename: Mapped[str] = mapped_column(Text, nullable=False)
    storage_uri: Mapped[str] = mapped_column(Text, nullable=False)
    checksum_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    uploaded_by: Mapped[str] = mapped_column(String(255), nullable=False)
    effective_date: Mapped[date | None] = mapped_column(Date)


class DocumentFact(UuidPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "document_fact"

    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("uploaded_document.id", ondelete="CASCADE"), nullable=False
    )
    fact_type: Mapped[str] = mapped_column(String(160), nullable=False)
    candidate_value: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    extraction_method: Mapped[str] = mapped_column(String(120), nullable=False)
    review_status: Mapped[str] = mapped_column(String(30), nullable=False, default="pending")
    reviewed_by: Mapped[str | None] = mapped_column(String(255))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        CheckConstraint("review_status IN ('pending','accepted','rejected','superseded')"),
    )
