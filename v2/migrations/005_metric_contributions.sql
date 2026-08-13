BEGIN;

CREATE TABLE parcel_metric_contribution (
  parcel_metric_id uuid NOT NULL REFERENCES parcel_metric(id) ON DELETE CASCADE,
  source_record_id uuid NOT NULL REFERENCES source_record(id) ON DELETE RESTRICT,
  ordinal integer NOT NULL CHECK(ordinal > 0 AND ordinal <= 100),
  total_contributors integer NOT NULL CHECK(total_contributors >= ordinal),
  PRIMARY KEY(parcel_metric_id,source_record_id)
);
CREATE INDEX ix_parcel_metric_contribution_record
  ON parcel_metric_contribution(source_record_id);

COMMIT;
