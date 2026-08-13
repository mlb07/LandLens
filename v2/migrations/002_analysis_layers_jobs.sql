BEGIN;

ALTER TABLE parcel_snapshot
  ADD COLUMN land_value numeric(18,2),
  ADD COLUMN improvement_value numeric(18,2),
  ADD COLUMN appraised_value numeric(18,2),
  ADD COLUMN building_count integer CHECK(building_count >= 0),
  ADD COLUMN agricultural_exemption boolean;

CREATE TABLE spatial_layer (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  dataset_id uuid NOT NULL REFERENCES source_dataset(id),
  key varchar(160) NOT NULL UNIQUE,
  name varchar(240) NOT NULL,
  category varchar(40) NOT NULL
    CHECK(category IN ('constraint','road','district','demographic')),
  metric_key varchar(160) NOT NULL,
  is_constraint boolean NOT NULL DEFAULT false,
  expected_for_residential boolean NOT NULL DEFAULT false,
  evidence_class varchar(40) NOT NULL DEFAULT 'context'
    CHECK(evidence_class IN ('authoritative','confirmed','strong','context','user_provided','unknown')),
  effective_date date,
  expires_at timestamptz,
  configuration jsonb NOT NULL DEFAULT '{}',
  active boolean NOT NULL DEFAULT true,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE spatial_feature (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  layer_id uuid NOT NULL REFERENCES spatial_layer(id) ON DELETE CASCADE,
  source_record_id uuid REFERENCES source_record(id) ON DELETE SET NULL,
  source_key text NOT NULL,
  geometry geometry(Geometry,4326) NOT NULL,
  attributes jsonb NOT NULL DEFAULT '{}',
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(layer_id,source_key)
);
CREATE INDEX ix_spatial_feature_geometry ON spatial_feature USING gist(geometry);

CREATE TABLE analysis_job (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  workspace_id uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
  site_id uuid NOT NULL REFERENCES site(id) ON DELETE CASCADE,
  site_snapshot_id uuid REFERENCES site_snapshot(id) ON DELETE SET NULL,
  requested_by varchar(255) NOT NULL,
  job_type varchar(40) NOT NULL DEFAULT 'site_enrichment'
    CHECK(job_type IN ('site_enrichment','parcel_metric_refresh')),
  status varchar(30) NOT NULL DEFAULT 'pending'
    CHECK(status IN ('pending','running','succeeded','failed','cancelled')),
  calculation_version varchar(120) NOT NULL,
  score_profile_key varchar(120),
  input_fingerprint varchar(64),
  input_manifest jsonb,
  expected_site_version integer NOT NULL CHECK(expected_site_version > 0),
  started_at timestamptz,
  finished_at timestamptz,
  error jsonb,
  result_summary jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_analysis_job_site_created ON analysis_job(site_id,created_at);

CREATE TABLE parcel_metric_refresh_job (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  calculation_version varchar(120) NOT NULL,
  status varchar(30) NOT NULL DEFAULT 'running'
    CHECK(status IN ('running','succeeded','failed','cancelled')),
  started_at timestamptz NOT NULL,
  finished_at timestamptz,
  layer_keys jsonb NOT NULL DEFAULT '[]',
  metric_rows_written bigint NOT NULL DEFAULT 0,
  error jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_parcel_metric_refresh_version
  ON parcel_metric_refresh_job(calculation_version,started_at);

-- Supports geographic candidate searches without treating longitude/latitude
-- degrees as a distance metric at northern latitudes.
CREATE INDEX ix_spatial_feature_geography
  ON spatial_feature USING gist ((geometry::geography));

COMMIT;
