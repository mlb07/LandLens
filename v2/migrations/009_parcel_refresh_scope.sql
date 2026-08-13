BEGIN;

ALTER TABLE parcel_metric_refresh_job
  ADD COLUMN state_code varchar(2),
  ADD COLUMN county_fips varchar(5);

UPDATE parcel_metric_refresh_job
SET
  state_code = upper(input_manifest #>> '{scope,state_code}'),
  county_fips = input_manifest #>> '{scope,county_fips}'
WHERE input_manifest IS NOT NULL;

ALTER TABLE parcel_metric_refresh_job
  ADD CONSTRAINT ck_parcel_metric_refresh_state_code
    CHECK (state_code IS NULL OR state_code ~ '^[A-Z]{2}$'),
  ADD CONSTRAINT ck_parcel_metric_refresh_county_fips
    CHECK (county_fips IS NULL OR county_fips ~ '^[0-9]{5}$');

CREATE INDEX ix_parcel_metric_refresh_scope_latest
  ON parcel_metric_refresh_job(
    calculation_version,
    state_code,
    county_fips,
    status,
    finished_at DESC
  );

CREATE INDEX ix_parcel_metric_evidence ON parcel_metric(evidence_id);
CREATE INDEX ix_site_metric_evidence ON site_metric(evidence_id);
CREATE INDEX ix_parcel_relationship_evidence ON parcel_relationship(evidence_id);

COMMIT;
