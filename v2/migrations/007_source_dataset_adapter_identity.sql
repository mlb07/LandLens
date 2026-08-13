BEGIN;

-- County parcel adapters populate these immutable fields on first post-migration
-- publication. Existing spatial-only datasets may remain NULL.
ALTER TABLE source_dataset ADD COLUMN adapter_identity jsonb;
ALTER TABLE source_dataset ADD COLUMN adapter_identity_fingerprint varchar(64);
ALTER TABLE source_dataset ADD CONSTRAINT ck_source_dataset_adapter_identity_pair CHECK (
  (adapter_identity IS NULL) = (adapter_identity_fingerprint IS NULL)
);
ALTER TABLE source_dataset ADD CONSTRAINT ck_source_dataset_adapter_identity_fingerprint CHECK (
  adapter_identity_fingerprint IS NULL
  OR adapter_identity_fingerprint ~ '^[0-9a-f]{64}$'
);

-- Bind the two reviewed, shipped county adapters for existing installations.
-- A key with conflicting historical namespace/geography is deliberately left
-- NULL so runtime ingestion fails closed pending an operator-reviewed migration.
UPDATE source_dataset AS dataset
SET
  adapter_identity = '{"adapter_key":"us.tx.fort_bend.fbcad","attribute_join_fields":["PropertyNumber","CADReferenceNumber","UID","prop_id","PROP_ID","property_id","PROPERTY_ID","account","ACCOUNT","quickrefid","QUICKREFID"],"country_code":"US","county_fips":"48157","identifier_fields":["PropertyNumber","CADReferenceNumber","UID","prop_id","PROP_ID","property_id","PROPERTY_ID","account","ACCOUNT","quickrefid","QUICKREFID","geoid","GEOID"],"identifier_namespace":"fbcad.property_id","identifier_normalization":"strip-separators-uppercase-v1","identity_contract_version":"1","state_code":"TX"}'::jsonb,
  adapter_identity_fingerprint = 'b931748c883ccfc209040830be6992acf0ccc455d4b97cea275b2aee80574f72'
WHERE dataset.key = 'fbcad_parcels'
  AND dataset.adapter_identity IS NULL
  AND NOT EXISTS (
    SELECT 1
    FROM parcel_identifier AS identifier
    JOIN parcel ON parcel.id = identifier.parcel_id
    WHERE identifier.source_dataset_id = dataset.id
      AND (
        identifier.namespace <> 'fbcad.property_id'
        OR parcel.state_code <> 'TX'
        OR parcel.county_fips <> '48157'
      )
  );

UPDATE source_dataset AS dataset
SET
  adapter_identity = '{"adapter_key":"us.tx.harris.hcad","attribute_join_fields":["HCAD_NUM","acct_num"],"country_code":"US","county_fips":"48201","identifier_fields":["HCAD_NUM","acct_num"],"identifier_namespace":"hcad.account_number","identifier_normalization":"strip-separators-uppercase-v1","identity_contract_version":"1","state_code":"TX"}'::jsonb,
  adapter_identity_fingerprint = '1c7d364ba1f77c3093062aa1c8e8e6b4c3cb646e408acc9b4948206f12b8d7d0'
WHERE dataset.key = 'hcad_parcels'
  AND dataset.adapter_identity IS NULL
  AND NOT EXISTS (
    SELECT 1
    FROM parcel_identifier AS identifier
    JOIN parcel ON parcel.id = identifier.parcel_id
    WHERE identifier.source_dataset_id = dataset.id
      AND (
        identifier.namespace <> 'hcad.account_number'
        OR parcel.state_code <> 'TX'
        OR parcel.county_fips <> '48201'
      )
  );

-- Preserve the semantics of retained spatial features across future adapter
-- revisions by snapshotting the source dataset identity into layer config.
UPDATE spatial_layer AS layer
SET configuration = layer.configuration || jsonb_build_object(
  'dataset_key', dataset.key,
  'dataset_publisher', dataset.publisher,
  'dataset_source_url', dataset.source_url,
  'coverage', dataset.coverage
)
FROM source_dataset AS dataset
WHERE dataset.id = layer.dataset_id;

COMMIT;
