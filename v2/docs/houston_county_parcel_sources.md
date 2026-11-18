# Houston-area parcel source audit

Verified August 12, 2026. “Verified” means the named public publisher describes the dataset and its
purpose; it does not imply survey accuracy, unrestricted redistribution, or approval to ingest owner
data. The operational status is maintained in `config/adapter_catalog.json`.

## Harris County — adapter available

- Primary service: Harris County's public `HCAD/Parcels` MapServer layer 0:
  `https://www.gis.hctx.net/arcgis/rest/services/HCAD/Parcels/MapServer/0`
- Publisher evidence: the service credits Harris County Appraisal District and identifies the layer
  as parcel polygons. HCAD's official GIS readme defines `HCAD_NUM` as the unique 13-digit real
  property account number and Texas South Central EPSG:2278 as the source projection:
  `https://hcad.org/assets/uploads/pdf/GIS-ReadMe.pdf`
- Verified service fields used by the adapter: `HCAD_NUM`, `Acreage`, `SiteNumber`,
  `legal_dscr_1`, `land_use`, `state_class`, `total_market_val`, `total_appraised_val`, and
  `tax_value`. `OBJECTID` is acquired solely for deterministic paging.
- Limitation: the REST layer does not expose a stable effective-date field. The operator must verify
  and record the release date before acquisition. Western Harris is a downstream geographic filter,
  not a distinct parcel identity namespace.

## Brazoria County — blocked on field contract

- Official source: Brazoria Central Appraisal District's public GIS downloads:
  `https://brazoriacad.org/public-gis-and-property-data-downloads/`
- Verified availability: BCAD states that parcel shapefiles containing account numbers are updated
  monthly and publishes the standard appraisal-geometry disclaimer.
- Blocker: the page does not publish a stable machine-readable parcel schema. A downloaded release
  must be inspected and its account identifier, join fields, CRS, field types, and terms documented
  before an adapter is enabled. The generic local-file ingestion path already supports the format.

## Montgomery County — blocked on authority and field contract

- Appraisal district: `https://mcad-tx.org/`
- Candidate discovery: ArcGIS item `75341b12a8774bd1a7df1c2d1797497c` describes a monthly parcel
  ZIP as MCAD-derived.
- Blocker: the audit did not verify an authoritative MCAD publication connecting that item to an
  approved public bulk source, a stable source-field contract, or permitted-use terms. No adapter is
  enabled from the candidate item alone.

## Waller County — blocked on authoritative parcel source

- Official county GIS portal: `https://www.co.waller.tx.us/page/GIS%20Page`
- Candidate discovery: an LJA-hosted MapServer layer exposes `PropertyID`, `CROSSREFID`,
  `SiteAddress`, `legal_acreage`, and `land_state_cd`.
- Blocker: the official portal does not identify that vendor layer as its authoritative appraisal
  parcel distribution, and freshness and permitted bulk-use terms were not established. Those field
  names are therefore not promoted into an adapter.

## State program context

The Texas Geographic Information Office confirms that appraisal districts or their vendors create
the source parcel data and that TxGIO compiles contributed releases without editing geometry:
`https://geographic.texas.gov/stratmap/land-parcels.html`. TxGIO is a useful future state-level
adapter candidate, but county freshness varies and each acquisition still needs source-date and
field-contract verification.

Owner and mailing attributes remain outside acquisition for every county until legal, privacy,
retention, and redistribution policy has been explicitly approved.
