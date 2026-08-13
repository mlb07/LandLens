BEGIN;

CREATE TABLE parcel_inventory_revision (
  state_code varchar(2) NOT NULL,
  county_fips varchar(5) NOT NULL,
  revision bigint NOT NULL DEFAULT 1,
  last_ingestion_job_id uuid REFERENCES ingestion_job(id) ON DELETE SET NULL,
  published_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (state_code, county_fips),
  CONSTRAINT ck_parcel_inventory_revision_state
    CHECK (state_code ~ '^[A-Z]{2}$'),
  CONSTRAINT ck_parcel_inventory_revision_county
    CHECK (county_fips ~ '^[0-9]{5}$'),
  CONSTRAINT ck_parcel_inventory_revision_positive CHECK (revision > 0)
);

-- Seed each already-published county once. This is the only migration-time
-- inventory scan; request-time freshness checks read one primary-key row.
INSERT INTO parcel_inventory_revision (state_code, county_fips)
SELECT DISTINCT upper(state_code), county_fips
FROM parcel
WHERE status = 'active'
ON CONFLICT (state_code, county_fips) DO NOTHING;

CREATE OR REPLACE FUNCTION advance_county_parcel_inventory_revision()
RETURNS trigger
LANGUAGE plpgsql
AS $$
DECLARE
  publication_state varchar(2);
  publication_county varchar(5);
BEGIN
  IF NEW.status <> 'succeeded' THEN
    RETURN NEW;
  END IF;
  IF TG_OP = 'UPDATE' AND OLD.status = 'succeeded' THEN
    RETURN NEW;
  END IF;

  -- County adapters persist immutable state/county identity. Spatial-layer
  -- adapters use adapter_class=spatial_layer and have no county_fips identity,
  -- so their jobs cannot advance a canonical parcel token.
  SELECT
    upper(dataset.adapter_identity ->> 'state_code'),
    dataset.adapter_identity ->> 'county_fips'
  INTO publication_state, publication_county
  FROM source_dataset AS dataset
  WHERE dataset.id = NEW.dataset_id
    AND dataset.adapter_identity ? 'state_code'
    AND dataset.adapter_identity ? 'county_fips'
    AND coalesce(dataset.adapter_identity ->> 'adapter_class', '') <> 'spatial_layer';

  IF publication_state IS NULL OR publication_county IS NULL THEN
    RETURN NEW;
  END IF;

  INSERT INTO parcel_inventory_revision (
    state_code,
    county_fips,
    revision,
    last_ingestion_job_id,
    published_at
  )
  VALUES (publication_state, publication_county, 1, NEW.id, now())
  ON CONFLICT (state_code, county_fips) DO UPDATE
  SET
    revision = parcel_inventory_revision.revision + 1,
    last_ingestion_job_id = EXCLUDED.last_ingestion_job_id,
    published_at = EXCLUDED.published_at;

  RETURN NEW;
END;
$$;

CREATE TRIGGER trg_advance_county_parcel_inventory_revision
AFTER INSERT OR UPDATE ON ingestion_job
FOR EACH ROW
EXECUTE FUNCTION advance_county_parcel_inventory_revision();

COMMIT;
