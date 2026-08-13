# Fort Bend evidence-source contracts

Verified August 12, 2026. These are executable source contracts, not claims that production data is
already loaded. Each run must retain the artifact, acquisition manifest, checksum, effective date,
and reconciliation report. A source being public does not make its output a survey, delineation, or
engineering conclusion.

The shared wrong-county envelope was corrected on August 13, 2026 against the official Census
TIGERweb Fort Bend County extent and the FBCAD 2026 certified layer extent. It is deliberately
rounded outward and retains the configured tolerance; it remains a preflight guard rather than a
county boundary or evidence of completeness.

The 2026 certified `CamaSummary` layer has 385,212 polygon records and 385,204 unique appraisal
identifiers. Six identifiers span multiple geometry rows (eight additional pieces) with identical
approved attributes; LandLens dissolves those pieces into one canonical parcel and rejects any
future duplicate whose approved attributes conflict. A full offline audit found no null, empty, or
nonpositive-area geometry; the smallest valid mapped remnant is approximately 0.000042 acres, so
the Fort Bend adapter retains a positive 0.000001-acre floor. This accommodates the certified
source without weakening the existing rejection of empty and zero-area geometry.

## FEMA NFHL flood hazard and regulatory floodway

FEMA's public NFHL MapServer layer 28 is an authoritative polygon feature layer with Query and
GeoJSON support. Its published fields include `OBJECTID`, `DFIRM_ID`, `FLD_AR_ID`, `FLD_ZONE`,
`ZONE_SUBTY`, `SFHA_TF`, and `SOURCE_CIT`. Fort Bend's DFIRM identifier is `48157C` in the live
service. Keep the two evidence products separate so the floodway fatal-flaw signal is not lost in
the broader special flood hazard area.

Acquire the SFHA release:

```sh
uv run landlens-acquire-arcgis \
  --layer-url https://hazards.fema.gov/arcgis/rest/services/public/NFHL/MapServer/28 \
  --source-url https://hazards.fema.gov/arcgis/rest/services/public/NFHL/MapServer/28 \
  --effective-date YYYY-MM-DD \
  --where "DFIRM_ID='48157C' AND SFHA_TF='T'" \
  --out-field OBJECTID --out-field FLD_AR_ID --out-field DFIRM_ID \
  --out-field FLD_ZONE --out-field ZONE_SUBTY --out-field SFHA_TF \
  --out-field SOURCE_CIT --geometry-type polygon \
  --output /data/evidence/fema-fort-bend-sfha.geojson
```

Repeat with `--where "DFIRM_ID='48157C' AND ZONE_SUBTY='FLOODWAY'"` and the floodway output path.
Load the files with their matching configs under `config/spatial_layers/`. Do not add
`coverage_complete` to an adapter until the ID inventory, manifest count, geography filter, and
release status have been independently reviewed. The shipped adapters enforce the exact URL,
normalized predicate, field contract, record equalities, polygon type, effective date, stable
initial/final object-ID inventory, and Fort Bend envelope before writes; changing only prose cannot
weaken that contract.

Likewise, never pass `--complete-snapshot` merely because the ArcGIS acquisition returned its full
filtered object-ID inventory. First run `landlens-assert-source` against that acquired artifact with
the matching spatial adapter, exact count/date, `--coverage-complete-reviewed`, and a concrete
`--coverage-basis`. It preserves the ArcGIS acquisition proof while adding the independent declared-
coverage review required before omitted features may be removed.

## USFWS National Wetlands Inventory

The USFWS NWI program publishes official state GeoPackage downloads and describes the dataset as
updated twice yearly. The May 2026 Texas package's `TX_Wetlands` layer is polygon geometry with
stable `NWI_ID`, `ATTRIBUTE`, and `WETLAND_TYPE` fields. Use the publisher GeoPackage for analysis
rather than treating a REST bounding-box query as a county extract.

The state layer is very large, so clip `TX_Wetlands` to the exact Census TIGERweb county boundary
for GEOID `48157`, preserve the publisher artifact checksum, mapping metadata, and vintage, then
load the extract with `usfws_nwi_fort_bend_wetlands.json`. An operator must separately validate NWI
mapping-status coverage before this adapter can emit complete-coverage zeroes; a successful clip
alone does not prove that every acre has been mapped.

For a reviewed local NWI extract, create the required adjacent manifest before ingestion:

```sh
uv run landlens-assert-source \
  --adapter config/spatial_layers/usfws_nwi_fort_bend_wetlands.json \
  --adapter-type spatial \
  --artifact /data/evidence/nwi-fort-bend.geojson \
  --effective-date 2026-05-04 \
  --expected-feature-count EXPECTED_FEATURE_COUNT \
  --asserted-by "REVIEWER NAME" \
  --basis "Official May 2026 Texas GeoPackage, TX_Wetlands layer, checksum, and Census GEOID 48157 clip reviewed on YYYY-MM-DD"
```

This is a local operator assertion and always says `publisher_verified: false`. Do not use the
coverage-review flags or set `coverage_complete: true` unless a separate mapping-status and county
coverage review supports it. The configured county envelope and 0.02-degree tolerance only reject
obvious wrong-county data; they are not the extraction boundary or completeness proof.

## Not yet enabled

TxDOT road inventory, TEA school districts, PUCT water/sewer CCNs, TCEQ/MUD boundaries, terrain,
and Census growth remain in the required-data backlog. Their concepts exist in the canonical metric
model, but no source adapter is enabled until an official service/download, stable source key,
retained fields, coverage behavior, vintage, and permitted-use statement are verified. A road
intersection will be mapped context—not legal access. A CCN or district intersection will be
service-area context—not line proximity, service availability, or capacity.
