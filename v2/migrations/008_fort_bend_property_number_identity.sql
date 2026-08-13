BEGIN;

-- FBCAD's certified shapefile publishes its semantic parcel number as
-- Property_N, while the official public FeatureServer publishes the same
-- identifier as PROPNUMBER. Prefer those aliases ahead of CAD reference and
-- internal UID values without rewriting migration 007 or silently changing a
-- populated dataset's established parcel identity.
--
-- An empty dataset can be upgraded safely because no canonical parcel has yet
-- been bound to the old alias order. A populated dataset deliberately retains
-- the 1.0 fingerprint so repository contract checks fail closed until an
-- operator reviews and performs an explicit identifier rekey.
UPDATE source_dataset AS dataset
SET
  adapter_identity = '{"adapter_key":"us.tx.fort_bend.fbcad","attribute_join_fields":["PropertyNumber","PROPNUMBER","Property_N"],"country_code":"US","county_fips":"48157","identifier_fields":["PropertyNumber","PROPNUMBER","Property_N"],"identifier_namespace":"fbcad.property_id","identifier_normalization":"strip-separators-uppercase-v1","identity_contract_version":"1","state_code":"TX"}'::jsonb,
  adapter_identity_fingerprint = '29b1fd71b76b58ffca6b93b7d2d81960a2ebb838e3338f24bf5e2b5e8f35a8e7'
WHERE dataset.key = 'fbcad_parcels'
  AND dataset.adapter_identity_fingerprint = 'b931748c883ccfc209040830be6992acf0ccc455d4b97cea275b2aee80574f72'
  AND NOT EXISTS (
    SELECT 1
    FROM parcel_identifier AS identifier
    WHERE identifier.source_dataset_id = dataset.id
  );

COMMIT;
