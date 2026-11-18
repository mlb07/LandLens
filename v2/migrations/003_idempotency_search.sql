BEGIN;

ALTER TABLE site ADD COLUMN client_site_id uuid;
ALTER TABLE site ADD CONSTRAINT uq_site_workspace_client_site
  UNIQUE(workspace_id,client_site_id);

CREATE INDEX ix_parcel_identifier_trgm
  ON parcel_identifier USING gin(lower(identifier) gin_trgm_ops);

COMMIT;
