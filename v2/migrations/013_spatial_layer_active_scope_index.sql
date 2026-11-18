BEGIN;

CREATE INDEX ix_spatial_layer_active_dataset_expiry
  ON spatial_layer(dataset_id, expires_at)
  WHERE active IS TRUE;

COMMIT;
