BEGIN;

CREATE EXTENSION IF NOT EXISTS postgis;
CREATE EXTENSION IF NOT EXISTS pgcrypto;
CREATE EXTENSION IF NOT EXISTS pg_trgm;

CREATE TABLE workspace (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), name varchar(200) NOT NULL,
  slug varchar(100) NOT NULL UNIQUE, created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE workspace_member (
  workspace_id uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
  user_subject varchar(255) NOT NULL, role varchar(30) NOT NULL DEFAULT 'member'
    CHECK (role IN ('owner','admin','member','viewer')),
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (workspace_id,user_subject)
);
CREATE TABLE source_dataset (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), key varchar(120) NOT NULL UNIQUE,
  name varchar(240) NOT NULL, publisher varchar(240) NOT NULL, source_url text NOT NULL,
  license_name varchar(240), license_url text, coverage jsonb NOT NULL DEFAULT '{}',
  update_cadence varchar(120), limitations text, active boolean NOT NULL DEFAULT true,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE source_artifact (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), dataset_id uuid NOT NULL REFERENCES source_dataset(id),
  original_filename text NOT NULL, storage_uri text NOT NULL, downloaded_at timestamptz NOT NULL,
  effective_date date, checksum_sha256 varchar(64) NOT NULL, byte_size bigint NOT NULL CHECK (byte_size >= 0),
  media_type varchar(160), metadata jsonb NOT NULL DEFAULT '{}',
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(dataset_id,checksum_sha256)
);
CREATE TABLE ingestion_job (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), dataset_id uuid NOT NULL REFERENCES source_dataset(id),
  artifact_id uuid REFERENCES source_artifact(id), code_version varchar(120) NOT NULL,
  status varchar(30) NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','running','succeeded','failed','cancelled')),
  started_at timestamptz, finished_at timestamptz, records_seen bigint NOT NULL DEFAULT 0,
  records_loaded bigint NOT NULL DEFAULT 0, records_rejected bigint NOT NULL DEFAULT 0,
  errors jsonb NOT NULL DEFAULT '[]', parameters jsonb NOT NULL DEFAULT '{}',
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE source_record (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), dataset_id uuid NOT NULL REFERENCES source_dataset(id),
  artifact_id uuid NOT NULL REFERENCES source_artifact(id), ingestion_job_id uuid NOT NULL REFERENCES ingestion_job(id),
  source_key text NOT NULL, raw_attributes jsonb NOT NULL, source_geometry geometry(Geometry,4326),
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(dataset_id,artifact_id,source_key)
);
CREATE INDEX ix_source_record_source_key ON source_record(dataset_id,source_key);

CREATE TABLE parcel (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), country_code varchar(2) NOT NULL DEFAULT 'US',
  state_code varchar(2) NOT NULL, county_fips varchar(5) NOT NULL,
  status varchar(30) NOT NULL DEFAULT 'active' CHECK(status IN ('active','retired','superseded','unknown')),
  current_snapshot_id uuid, retired_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_parcel_geography ON parcel(state_code,county_fips,status);
CREATE TABLE parcel_identifier (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), parcel_id uuid NOT NULL REFERENCES parcel(id) ON DELETE CASCADE,
  namespace varchar(160) NOT NULL, identifier varchar(240) NOT NULL, valid_from date, valid_to date,
  source_dataset_id uuid REFERENCES source_dataset(id) ON DELETE SET NULL,
  UNIQUE NULLS NOT DISTINCT(namespace,identifier,valid_from)
);
CREATE INDEX ix_parcel_identifier_lookup ON parcel_identifier(namespace,identifier);
CREATE TABLE parcel_snapshot (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), parcel_id uuid NOT NULL REFERENCES parcel(id) ON DELETE CASCADE,
  source_record_id uuid NOT NULL REFERENCES source_record(id), effective_date date NOT NULL, valid_to date,
  geometry geometry(MultiPolygon,4326) NOT NULL, centroid geometry(Point,4326),
  gis_acres numeric(16,6), appraisal_acres numeric(16,6), situs_address text, legal_description text,
  land_use_code varchar(120), land_use_description text, assessed_value numeric(18,2), market_value numeric(18,2),
  attributes jsonb NOT NULL DEFAULT '{}', created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(parcel_id,source_record_id,effective_date)
);
ALTER TABLE parcel ADD CONSTRAINT fk_parcel_current_snapshot FOREIGN KEY(current_snapshot_id) REFERENCES parcel_snapshot(id) ON DELETE SET NULL;
CREATE INDEX ix_parcel_snapshot_geometry ON parcel_snapshot USING gist(geometry);
CREATE INDEX ix_parcel_snapshot_address_trgm ON parcel_snapshot USING gin(lower(situs_address) gin_trgm_ops);

CREATE TABLE party (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), normalized_display_name text NOT NULL,
  party_type varchar(30) NOT NULL DEFAULT 'unknown' CHECK(party_type IN ('person','organization','government','trust','unknown')),
  protected_attributes jsonb NOT NULL DEFAULT '{}', created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE parcel_ownership (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), parcel_snapshot_id uuid NOT NULL REFERENCES parcel_snapshot(id) ON DELETE CASCADE,
  party_id uuid REFERENCES party(id) ON DELETE SET NULL, reported_owner_text text NOT NULL,
  ownership_share numeric(7,6) CHECK(ownership_share IS NULL OR (ownership_share > 0 AND ownership_share <= 1)),
  source_record_id uuid NOT NULL REFERENCES source_record(id), confidence numeric(5,4) NOT NULL DEFAULT 1 CHECK(confidence BETWEEN 0 AND 1),
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_parcel_owner_trgm ON parcel_ownership USING gin(lower(reported_owner_text) gin_trgm_ops);

CREATE TABLE site (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), workspace_id uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
  name varchar(240) NOT NULL, stage varchar(40) NOT NULL DEFAULT 'screening', intended_use varchar(120) NOT NULL DEFAULT 'residential',
  recommendation varchar(30) CHECK(recommendation IS NULL OR recommendation IN ('advance','hold','reject')),
  notes text, version integer NOT NULL DEFAULT 1 CHECK(version > 0), current_snapshot_id uuid,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_site_workspace_updated ON site(workspace_id,updated_at);
CREATE TABLE site_parcel (
  site_id uuid NOT NULL REFERENCES site(id) ON DELETE CASCADE, parcel_id uuid NOT NULL REFERENCES parcel(id),
  included_snapshot_id uuid NOT NULL REFERENCES parcel_snapshot(id), inclusion_order integer NOT NULL DEFAULT 0 CHECK(inclusion_order >= 0),
  user_note text, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY(site_id,parcel_id)
);
CREATE TABLE site_snapshot (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), site_id uuid NOT NULL REFERENCES site(id) ON DELETE CASCADE,
  created_at timestamptz NOT NULL DEFAULT now(), combined_geometry geometry(MultiPolygon,4326),
  gross_acres numeric(16,6) NOT NULL DEFAULT 0, parcel_count integer NOT NULL,
  owner_count integer, is_contiguous boolean, parcel_snapshot_ids jsonb NOT NULL,
  calculation_version varchar(120) NOT NULL
);
ALTER TABLE site ADD CONSTRAINT fk_site_current_snapshot FOREIGN KEY(current_snapshot_id) REFERENCES site_snapshot(id) ON DELETE SET NULL;
CREATE INDEX ix_site_snapshot_geometry ON site_snapshot USING gist(combined_geometry);

CREATE TABLE evidence (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), subject_type varchar(40) NOT NULL CHECK(subject_type IN ('parcel','parcel_snapshot','site','site_snapshot','metric','score','document')),
  subject_id uuid NOT NULL, fact_type varchar(160) NOT NULL,
  evidence_class varchar(40) NOT NULL CHECK(evidence_class IN ('authoritative','confirmed','strong','context','user_provided','unknown')),
  source_record_id uuid REFERENCES source_record(id) ON DELETE SET NULL, source_artifact_id uuid REFERENCES source_artifact(id) ON DELETE SET NULL,
  observed_at timestamptz NOT NULL, effective_date date, confidence numeric(5,4) NOT NULL CHECK(confidence BETWEEN 0 AND 1),
  limitation text, details jsonb NOT NULL DEFAULT '{}', created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_evidence_subject ON evidence(subject_type,subject_id,fact_type);
CREATE TABLE parcel_relationship (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), predecessor_parcel_id uuid NOT NULL REFERENCES parcel(id),
  successor_parcel_id uuid NOT NULL REFERENCES parcel(id),
  relationship_type varchar(30) NOT NULL CHECK(relationship_type IN ('split','merge','rekey','boundary_change','possible_match')),
  confidence numeric(5,4) NOT NULL CHECK(confidence BETWEEN 0 AND 1), evidence_id uuid REFERENCES evidence(id) ON DELETE SET NULL,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  CHECK(predecessor_parcel_id <> successor_parcel_id), UNIQUE(predecessor_parcel_id,successor_parcel_id,relationship_type)
);

CREATE TABLE metric_definition (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), key varchar(160) NOT NULL, label varchar(240) NOT NULL,
  unit varchar(80), subject_level varchar(30) NOT NULL CHECK(subject_level IN ('parcel','site','both')),
  methodology text NOT NULL, version varchar(80) NOT NULL, active boolean NOT NULL DEFAULT true,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(), UNIQUE(key,version)
);
CREATE TABLE parcel_metric (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), parcel_snapshot_id uuid NOT NULL REFERENCES parcel_snapshot(id) ON DELETE CASCADE,
  metric_definition_id uuid NOT NULL REFERENCES metric_definition(id), numeric_value numeric(24,8), text_value text,
  json_value jsonb, result_geometry geometry(Geometry,4326), calculation_version varchar(120) NOT NULL,
  evidence_id uuid REFERENCES evidence(id) ON DELETE SET NULL, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  CHECK(num_nonnulls(numeric_value,text_value,json_value,result_geometry) >= 1), UNIQUE(parcel_snapshot_id,metric_definition_id,calculation_version)
);
CREATE TABLE site_metric (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), site_snapshot_id uuid NOT NULL REFERENCES site_snapshot(id) ON DELETE CASCADE,
  metric_definition_id uuid NOT NULL REFERENCES metric_definition(id), numeric_value numeric(24,8), text_value text,
  json_value jsonb, result_geometry geometry(Geometry,4326), calculation_version varchar(120) NOT NULL,
  evidence_id uuid REFERENCES evidence(id) ON DELETE SET NULL, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  CHECK(num_nonnulls(numeric_value,text_value,json_value,result_geometry) >= 1), UNIQUE(site_snapshot_id,metric_definition_id,calculation_version)
);
CREATE TABLE score_profile (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), name varchar(200) NOT NULL, intended_use varchar(120) NOT NULL,
  geography_scope jsonb NOT NULL DEFAULT '{}', version varchar(80) NOT NULL, gates jsonb NOT NULL DEFAULT '[]',
  curves jsonb NOT NULL DEFAULT '{}', active_from date NOT NULL, active_to date,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(), UNIQUE(name,version)
);
CREATE TABLE score_result (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), site_snapshot_id uuid NOT NULL REFERENCES site_snapshot(id) ON DELETE CASCADE,
  score_profile_id uuid NOT NULL REFERENCES score_profile(id), overall_score numeric(7,3) CHECK(overall_score IS NULL OR overall_score BETWEEN 0 AND 100),
  confidence numeric(5,4) NOT NULL CHECK(confidence BETWEEN 0 AND 1), recommendation varchar(30) NOT NULL CHECK(recommendation IN ('advance','hold','reject')),
  red_flags jsonb NOT NULL DEFAULT '[]', missing_inputs jsonb NOT NULL DEFAULT '[]', calculation_version varchar(120) NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(site_snapshot_id,score_profile_id,calculation_version)
);
CREATE TABLE score_component (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), score_result_id uuid NOT NULL REFERENCES score_result(id) ON DELETE CASCADE,
  component_key varchar(160) NOT NULL, score numeric(7,3) CHECK(score IS NULL OR score BETWEEN 0 AND 100),
  weight numeric(7,6) NOT NULL CHECK(weight BETWEEN 0 AND 1), explanation text NOT NULL,
  metric_references jsonb NOT NULL DEFAULT '[]', UNIQUE(score_result_id,component_key)
);
CREATE TABLE uploaded_document (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), workspace_id uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
  site_id uuid REFERENCES site(id) ON DELETE CASCADE, document_type varchar(120) NOT NULL,
  original_filename text NOT NULL, storage_uri text NOT NULL, checksum_sha256 varchar(64) NOT NULL,
  uploaded_by varchar(255) NOT NULL, effective_date date,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE document_fact (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), document_id uuid NOT NULL REFERENCES uploaded_document(id) ON DELETE CASCADE,
  fact_type varchar(160) NOT NULL, candidate_value jsonb NOT NULL, extraction_method varchar(120) NOT NULL,
  review_status varchar(30) NOT NULL DEFAULT 'pending' CHECK(review_status IN ('pending','accepted','rejected','superseded')),
  reviewed_by varchar(255), reviewed_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now()
);

COMMIT;
