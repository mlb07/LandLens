BEGIN;

ALTER TABLE source_record ADD COLUMN bundle_fingerprint varchar(64);

UPDATE source_record AS record
SET bundle_fingerprint = artifact.checksum_sha256
FROM source_artifact AS artifact
WHERE artifact.id = record.artifact_id;

ALTER TABLE source_record ALTER COLUMN bundle_fingerprint SET NOT NULL;
ALTER TABLE source_record
  DROP CONSTRAINT source_record_dataset_id_artifact_id_source_key_key;
ALTER TABLE source_record
  ADD CONSTRAINT uq_source_record_artifact_bundle
  UNIQUE(dataset_id,artifact_id,source_key,bundle_fingerprint);

CREATE TABLE source_record_artifact (
  source_record_id uuid NOT NULL REFERENCES source_record(id) ON DELETE CASCADE,
  artifact_id uuid NOT NULL REFERENCES source_artifact(id) ON DELETE RESTRICT,
  role varchar(40) NOT NULL CHECK(role IN ('geometry','attributes')),
  contributed_fields jsonb NOT NULL DEFAULT '[]'::jsonb,
  PRIMARY KEY(source_record_id,artifact_id,role),
  CONSTRAINT uq_source_record_artifact_role UNIQUE(source_record_id,role)
);

CREATE INDEX ix_source_record_artifact_artifact
  ON source_record_artifact(artifact_id);

INSERT INTO source_record_artifact(source_record_id,artifact_id,role,contributed_fields)
SELECT id,artifact_id,'geometry','["geometry","gis_acres"]'::jsonb FROM source_record;

-- An identifier has at most one open interval regardless of valid_from. The
-- release advisory lock avoids races; this index is the final database guard.
CREATE UNIQUE INDEX uq_parcel_identifier_active
  ON parcel_identifier(namespace,identifier)
  WHERE valid_to IS NULL;

COMMIT;
