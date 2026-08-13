# Fort Bend evidence-source contracts

Verified August 12, 2026. These are executable source contracts, not claims that production data is
already loaded. Each run must retain the artifact, acquisition manifest, checksum, effective date,
and reconciliation report. A source being public does not make its output a survey, delineation, or
engineering conclusion.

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

The USFWS NWI program publishes the Wetlands REST service and describes the dataset as updated
twice yearly. The service layer is polygon geometry with Query and GeoJSON support. Its current
qualified field contract includes `Wetlands.OBJECTID`, `Wetlands.GLOBALID`, `Wetlands.ATTRIBUTE`,
and `Wetlands.WETLAND_TYPE`.

The national layer is very large, so do not request it unbounded. Acquire a Fort Bend-clipped
publisher download or a reproducible spatially bounded extract, preserve the publisher's mapping
status and vintage, then load it with `usfws_nwi_fort_bend_wetlands.json`. The generic ArcGIS
acquirer intentionally does not infer county geometry or invent completeness from a bounding box;
an operator must use a verified county boundary/filter workflow before this adapter can emit
complete-coverage zeroes.

For a reviewed local NWI extract, create the required adjacent manifest before ingestion:

```sh
uv run landlens-assert-source \
  --adapter config/spatial_layers/usfws_nwi_fort_bend_wetlands.json \
  --adapter-type spatial \
  --artifact /data/evidence/nwi-fort-bend.gpkg \
  --effective-date YYYY-MM-DD \
  --expected-feature-count EXPECTED_FEATURE_COUNT \
  --asserted-by "REVIEWER NAME" \
  --basis "Official NWI download, layer, vintage, and Fort Bend extract reviewed on YYYY-MM-DD"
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
