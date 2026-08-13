BEGIN;

CREATE TABLE source_dataset_coverage_scope (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  dataset_id uuid NOT NULL REFERENCES source_dataset(id) ON DELETE CASCADE,
  state_code varchar(2),
  county_fips varchar(5),
  CONSTRAINT ck_source_dataset_coverage_scope_state
    CHECK (state_code IS NULL OR state_code ~ '^[A-Z]{2}$'),
  CONSTRAINT ck_source_dataset_coverage_scope_county
    CHECK (county_fips IS NULL OR county_fips ~ '^[0-9]{5}$'),
  CONSTRAINT uq_source_dataset_coverage_scope
    UNIQUE NULLS NOT DISTINCT (dataset_id, state_code, county_fips)
);

CREATE INDEX ix_source_dataset_coverage_scope_lookup
  ON source_dataset_coverage_scope(state_code, county_fips, dataset_id);

CREATE OR REPLACE FUNCTION source_dataset_coverage_values(
  coverage_document jsonb,
  plural_key text,
  singular_key text
)
RETURNS text[]
LANGUAGE sql
IMMUTABLE
AS $$
  WITH selected AS (
    SELECT CASE
      WHEN jsonb_typeof(coverage_document -> plural_key) IN ('array', 'string')
        THEN coverage_document -> plural_key
      ELSE coverage_document -> singular_key
    END AS value
  ), normalized AS (
    SELECT CASE jsonb_typeof(value)
      WHEN 'array' THEN value
      WHEN 'string' THEN jsonb_build_array(value)
      ELSE '[]'::jsonb
    END AS values
    FROM selected
  )
  SELECT coalesce(array_agg(item.value), ARRAY[]::text[])
  FROM normalized
  CROSS JOIN LATERAL jsonb_array_elements_text(normalized.values) AS item(value)
$$;

CREATE OR REPLACE FUNCTION sync_source_dataset_coverage_scope(
  target_dataset_id uuid,
  coverage_document jsonb
)
RETURNS void
LANGUAGE plpgsql
AS $$
DECLARE
  state_values text[];
  county_values text[];
  state_value text;
  county_value text;
BEGIN
  state_values := source_dataset_coverage_values(
    coverage_document,
    'state_codes',
    'state'
  );
  IF cardinality(state_values) = 0 THEN
    state_values := source_dataset_coverage_values(
      coverage_document,
      'states',
      'state_code'
    );
  END IF;
  county_values := source_dataset_coverage_values(
    coverage_document,
    'county_fips',
    'county_fips'
  );
  IF cardinality(county_values) = 0 THEN
    county_values := source_dataset_coverage_values(
      coverage_document,
      'counties',
      'county'
    );
  END IF;

  SELECT coalesce(array_agg(DISTINCT upper(trim(value))), ARRAY[]::text[])
  INTO state_values
  FROM unnest(state_values) AS item(value)
  WHERE trim(value) <> '';

  SELECT coalesce(array_agg(DISTINCT trim(value)), ARRAY[]::text[])
  INTO county_values
  FROM unnest(county_values) AS item(value)
  WHERE trim(value) <> '';

  DELETE FROM source_dataset_coverage_scope
  WHERE dataset_id = target_dataset_id;

  IF cardinality(state_values) = 0 AND cardinality(county_values) = 0 THEN
    INSERT INTO source_dataset_coverage_scope(dataset_id, state_code, county_fips)
    VALUES (target_dataset_id, NULL, NULL);
  ELSIF cardinality(county_values) = 0 THEN
    FOREACH state_value IN ARRAY state_values LOOP
      INSERT INTO source_dataset_coverage_scope(dataset_id, state_code, county_fips)
      VALUES (target_dataset_id, state_value, NULL)
      ON CONFLICT ON CONSTRAINT uq_source_dataset_coverage_scope DO NOTHING;
    END LOOP;
  ELSIF cardinality(state_values) = 0 THEN
    FOREACH county_value IN ARRAY county_values LOOP
      INSERT INTO source_dataset_coverage_scope(dataset_id, state_code, county_fips)
      VALUES (target_dataset_id, NULL, county_value)
      ON CONFLICT ON CONSTRAINT uq_source_dataset_coverage_scope DO NOTHING;
    END LOOP;
  ELSE
    FOREACH state_value IN ARRAY state_values LOOP
      FOREACH county_value IN ARRAY county_values LOOP
        INSERT INTO source_dataset_coverage_scope(dataset_id, state_code, county_fips)
        VALUES (target_dataset_id, state_value, county_value)
        ON CONFLICT ON CONSTRAINT uq_source_dataset_coverage_scope DO NOTHING;
      END LOOP;
    END LOOP;
  END IF;
END;
$$;

CREATE OR REPLACE FUNCTION maintain_source_dataset_coverage_scope()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  PERFORM sync_source_dataset_coverage_scope(NEW.id, NEW.coverage);
  RETURN NEW;
END;
$$;

CREATE TRIGGER trg_source_dataset_coverage_scope_insert
AFTER INSERT ON source_dataset
FOR EACH ROW
EXECUTE FUNCTION maintain_source_dataset_coverage_scope();

CREATE TRIGGER trg_source_dataset_coverage_scope_update
AFTER UPDATE OF coverage ON source_dataset
FOR EACH ROW
EXECUTE FUNCTION maintain_source_dataset_coverage_scope();

SELECT sync_source_dataset_coverage_scope(id, coverage)
FROM source_dataset;

COMMIT;
