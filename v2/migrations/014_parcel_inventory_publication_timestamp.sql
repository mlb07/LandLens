BEGIN;

CREATE OR REPLACE FUNCTION advance_county_parcel_inventory_revision()
RETURNS trigger
LANGUAGE plpgsql
AS $$
DECLARE
  publication_state varchar(2);
  publication_county varchar(5);
  publication_timestamp timestamptz;
BEGIN
  IF NEW.status <> 'succeeded' THEN
    RETURN NEW;
  END IF;
  IF TG_OP = 'UPDATE' AND OLD.status = 'succeeded' THEN
    RETURN NEW;
  END IF;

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

  -- now() is fixed at transaction start, which can predate a long-running
  -- import by many hours. The job completion time is the canonical publication
  -- timestamp; clock_timestamp() is only a defensive fallback for legacy jobs.
  publication_timestamp := coalesce(NEW.finished_at, clock_timestamp());

  INSERT INTO parcel_inventory_revision (
    state_code,
    county_fips,
    revision,
    last_ingestion_job_id,
    published_at
  )
  VALUES (
    publication_state,
    publication_county,
    1,
    NEW.id,
    publication_timestamp
  )
  ON CONFLICT (state_code, county_fips) DO UPDATE
  SET
    revision = parcel_inventory_revision.revision + 1,
    last_ingestion_job_id = EXCLUDED.last_ingestion_job_id,
    published_at = EXCLUDED.published_at;

  RETURN NEW;
END;
$$;

-- Repair release tokens written by the original trigger. The bound succeeded
-- job is authoritative and makes this correction exact rather than heuristic.
UPDATE parcel_inventory_revision AS revision
SET published_at = job.finished_at
FROM ingestion_job AS job
WHERE job.id = revision.last_ingestion_job_id
  AND job.finished_at IS NOT NULL
  AND revision.published_at IS DISTINCT FROM job.finished_at;

COMMIT;
