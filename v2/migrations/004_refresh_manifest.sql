BEGIN;

ALTER TABLE parcel_metric_refresh_job
  ADD COLUMN input_fingerprint varchar(64),
  ADD COLUMN input_manifest jsonb;

CREATE INDEX ix_parcel_metric_refresh_fingerprint
  ON parcel_metric_refresh_job(calculation_version,input_fingerprint,status);

COMMIT;
