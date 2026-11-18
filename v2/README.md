# LandLens V2 canonical backend

This directory contains the first reusable V2 data foundation. It preserves source records and
artifacts, gives parcels stable LandLens UUIDs independent of county identifiers, versions parcel
facts and boundaries, and supports sites assembled from one or more parcels. The schema is national:
state and county sources are handled by configurable adapters rather than county-specific tables.

## Local setup

Requirements: Docker and [uv](https://docs.astral.sh/uv/).

```sh
cp .env.example .env
docker compose up -d postgres
uv sync --extra dev
uv run landlens-api
```

The PostGIS image applies every numbered SQL file in `migrations/` when it creates a new database.
For an already initialized database, apply numbered migrations with the deployment's migration
runner rather than recreating the volume.

The API documentation is available at `http://localhost:8000/docs`. The principal routes are:

- `GET /health`
- `GET /api/v2/parcels/at?lat=29.6&lng=-95.8`
- `GET /api/v2/parcels/search?q=parcel-or-address`
- `GET /api/v2/parcels/{parcel_id}`
- `POST /api/v2/workspaces`
- CRUD under `/api/v2/workspaces/{workspace_id}/sites`
- Add or remove membership under
  `/api/v2/workspaces/{workspace_id}/sites/{site_id}/parcels/{parcel_id}`

`SiteRead.has_stale_parcel_snapshots` and `stale_parcel_ids` disclose when pinned membership
snapshots no longer match canonical current parcel snapshots. Authenticated writers can optimistically
repin with `POST .../sites/{site_id}/parcels/refresh-current` and
`{"expected_site_version": N}`; a changed assembly increments the site version and invalidates its
prior enrichment.

Site creation accepts optional UUID `client_site_id`. Its workspace-scoped binding makes an
equivalent retry return the existing site; reuse with a different payload returns HTTP 409 without
mutating the original site.
Site deletion requires query parameter `expected_client_site_id`. The repository locks the
workspace-scoped site and refuses to delete an existing record whose stable client binding differs;
an already-absent authorized site remains an idempotent HTTP 204.

## Authentication and privacy boundary

Authentication is disabled by default. Consequently, public parcel boundaries, identifiers,
addresses, facts, and provenance remain readable, but `reported_owners` is empty, owner names are
not included in parcel search, source-specific raw attributes are withheld to prevent indirect
disclosure through unpredictable county field names, and every workspace route returns `401`.

An authenticated deployment may set `LANDLENS_TRUSTED_IDENTITY_HEADER` to the name of a header
inserted by its trusted authentication edge. This header is an assertion, not a credential. The API
origin must not be directly reachable: the edge must remove any value supplied by the client,
authenticate the request, and then insert the stable user subject. Never configure this setting on
an origin that clients can reach directly.

Workspace creation records the trusted identity as its owner. Subsequent workspace and site access
is checked against `workspace_member`: viewers can read, members can edit, and only owners or
administrators can delete sites. Authenticated non-members receive `404` so the API does not
disclose whether another user's workspace exists. Owner-name matching, reported owner names, and
source-specific raw attributes remain disabled even for authenticated members until authorization
can be proven for the specific parcel dataset. Normalized public parcel facts remain available.

## Assembly enrichment API

`POST /api/v2/workspaces/{workspace_id}/sites/{site_id}/enrich` requires contributor membership and
accepts `expected_site_version`, optional `calculation_version` (default `residential-v2.1`), and
optional `score_profile_key` (default `residential-greenfield`). It returns HTTP 201 with `job` and
`job_id` aliases, `status`, `site_snapshot_id`, the analyzed `site_version`,
`current_site_version`, `is_current_site_version`, `is_current_inputs`, `calculation_version`, a
deterministic `input_fingerprint`, a bounded artifact-level `input_manifest`, and:

- `summary`: parcel count, true union GIS acreage, nullable appraisal acreage and ownership count,
  contiguity, unique mapped constraints, mapped-unconstrained acreage, `data_completeness` from 0
  through 1, and `is_full_site_analysis`;
- typed, versioned `metrics[]` and sourced/freshness-labeled `evidence[]`; and
- `score`: `profile_key`, `profile_version`, attractiveness, separate confidence,
  advance/hold/reject recommendation, five components, red flags, and open questions.

`is_full_site_analysis` means every parcel selected at the asserted site version is in the snapshot;
it does not mean every desired dataset exists. `GET
/api/v2/workspaces/{workspace_id}/sites/{site_id}/enrichment/latest` returns the latest successful
result. Exact site/calculation-version reruns return the existing result. Failed executions roll
back partial facts and leave an auditable failed job. A latest historical result is explicitly
marked stale when either site membership or source artifacts have changed; clients must require
both current flags before treating it as the current site analysis. The only currently supported
profile is residential greenfield, and non-residential sites receive HTTP 422.
Sites are bounded to 500 parcels so synchronous PostGIS union work remains predictable.

## Spatial evidence and parcel screener

Load approved local evidence with `landlens-ingest-spatial-layer` using the config-driven workflow
documented under “Spatial evidence layer ingestion” below. The importer hashes and registers each
artifact, retains only approved source fields, converts valid geometry to EPSG:4326, and
idempotently upserts features. Service-area geometry remains context—not proof of lines or capacity.

After loading layers or new parcel snapshots, build the versioned parcel index:

```sh
uv run landlens-refresh-parcel-metrics \
  --state-code TX \
  --county-fips 48157 \
  --version parcel-screen-v2.1
```

The refresh performs set-based PostGIS intersections and atomically replaces the selected metric
version within the required state/county scope, so refreshing one county never deletes or invalidates
another county's materialization. Each successful job binds its county-scoped parcel, applicable-layer,
artifact, and feature inventory; the screener accepts only the latest matching county job. It emits the explicitly
labeled `likely_unimproved_proxy` only when source-reported improvement value or building count is
present; missing source fields remain unknown. Parcel publication, refresh, screener reads, and site
enrichment share a transaction-scoped inventory barrier. Analysis callers always acquire the spatial
input lock before the parcel-inventory lock, preventing a release from landing between freshness
validation and the corresponding metric/site response.

Parcel and site enrichment share constraint units and scalar semantics. Parcel screening computes
each parcel independently; site enrichment first unions the selected parcel geometry and overlays
that true assembly union, so overlap is counted once. Residential score profiles persist their
complete immutable weights, gates, formulas, curves, and evidence/freshness weights. Components
store replay traces with input values, missingness, formula version, and SiteMetric/Evidence IDs and
dates when available.

`GET /api/v2/parcels/screener` returns `{items,limit,offset,total}`. Each item contains a public-safe
parcel summary plus its precomputed constraint, unconstrained-acreage, completeness, requested/core
metric values, source provenance, freshness, and calculation timestamp.
Each published metric includes `source_record_ids`, `source_artifact_ids`, artifact checksums, the
full contributing-record count, and a truncation flag. Intersection/union lineage is deterministically
bounded to 100 record links per parcel metric; nearest/value metrics cite the exact selected feature.
Verified complete-coverage zeroes retain release-level evidence without inventing a contributing
feature.
Filters are `state_code`, `county_fips`, `min_acres`, `max_acres`, `min_unconstrained_acres`,
`max_constraint_percent`, `min_completeness`, `max_floodway_pct`, `max_floodplain_pct`,
`max_wetlands_pct`, `max_high_slope_pct`, `max_arterial_distance_miles`, `school_district`,
`mud_status`, `ccn_status`, `likely_unimproved`, `limit` (maximum 200), and `offset`. A named filter
returns 422 when its active precomputed metric is unavailable; it is never silently ignored.

Bounded parcel vector tiles are public at `GET /api/v2/tiles/parcels/{z}/{x}/{y}.mvt` for zooms
8–18, optionally filtered by state or county. PostGIS generates at most 10,000 features using
`ST_TileEnvelope`, `ST_AsMVTGeom`, and `ST_AsMVT`; the browser never needs countywide GeoJSON.

Parcel boundaries are GeoJSON in EPSG:4326. Canonical calculations should transform geometry to a
suitable projected coordinate system; latitude/longitude degrees must not be used for acreage or
distance. API results include source provenance and are screening evidence, not surveys, title
opinions, engineering conclusions, or utility-capacity commitments.

## Fort Bend parcel ingestion

Before ingesting data, complete the local setup above and apply every numbered migration in order.
A fresh database created by `docker compose` applies them automatically; an existing database must
be migrated before running the command. The ingestion process requires a reachable PostGIS database
configured by `LANDLENS_DATABASE_URL`.

The current verified local release is FBCAD's **2026 Certified GIS Data — Parcels and
Shapefiles**, published from the official GIS Data page and downloaded from the publisher-hosted
ZIP dated July 9, 2026. Its checksum is retained outside Git with the local artifact manifest. The
`CamaSummary` layer contains 385,212 polygon rows and 385,204 unique appraisal identifiers; six
split identifiers are strictly dissolved only when all approved source attributes match. See
`docs/fort_bend_evidence_sources.md` for the audited geometry limits and evidence-layer sources.

The shipped Fort Bend adapter is
`config/county_adapters/fort_bend_tx.json`. It recognizes current FBCAD identifiers and field names
as well as common bulk-export aliases. It accepts these local geometry inputs:

- GeoPackage (`.gpkg`), shapefile (`.shp` with its sidecar files), GeoJSON, or JSON
  `FeatureCollection`;
- a ZIP containing one of those geometry datasets; and
- an optional CSV, GeoPackage, shapefile, or GeoJSON attribute source joined by the configured
  FBCAD property identifier.

When a ZIP or GeoPackage contains more than one candidate dataset, select it explicitly with
`--geometry-member`/`--attributes-member` or `--geometry-layer`/`--attributes-layer`.

From the `v2` directory, a certified-release import looks like:

```sh
uv run landlens-assert-source \
  --adapter config/county_adapters/fort_bend_tx.json \
  --adapter-type county \
  --artifact /data/fbcad/2025-certified-parcels.zip \
  --effective-date 2025-01-01 \
  --expected-feature-count EXPECTED_PARCEL_COUNT \
  --asserted-by "REVIEWER NAME" \
  --basis "Publisher release page and Fort Bend geography reviewed on YYYY-MM-DD"

uv run landlens-assert-source \
  --adapter config/county_adapters/fort_bend_tx.json \
  --adapter-type county \
  --artifact /data/fbcad/2025-certified-appraisal.csv \
  --effective-date 2025-01-01 \
  --expected-feature-count EXPECTED_ATTRIBUTE_COUNT \
  --asserted-by "REVIEWER NAME" \
  --basis "Matching official appraisal release reviewed on YYYY-MM-DD"

uv run landlens-ingest \
  --adapter config/county_adapters/fort_bend_tx.json \
  --geometry /data/fbcad/2025-certified-parcels.zip \
  --attributes /data/fbcad/2025-certified-appraisal.csv \
  --effective-date 2025-01-01 \
  --geometry-source-uri https://www.fbcad.org/gis-data/ \
  --attributes-source-uri https://www.fbcad.org/gis-data/ \
  --maximum-rejection-rate 0.01 \
  --report /data/reports/fbcad-2025-certified.json
```

Use the release's actual effective date, source URL, and local filenames. LandLens hashes the
original input bytes with SHA-256, registers each artifact and its provenance, records the adapter
and code versions in an ingestion job, repairs polygonal geometry where possible, transforms stored
geometry to EPSG:4326, and calculates GIS acreage in Texas South Central (EPSG:2278). FBCAD property
numbers remain namespaced source identifiers; canonical parcels use independent LandLens UUIDs.
The shipped Fort Bend adapter is strict: the geometry file—and each separately supplied attribute
file—must have its own adjacent checksum-bound assertion manifest. Run `landlens-assert-source`
once per file with its independently counted records. The command records the named operator's
review, official URL, adapter version, effective date, county envelope, and checksum; it always
records `publisher_verified: false` and never turns a local review into publisher attestation. The
configured conservative WGS84 county envelope plus 0.02-degree tolerance is only a wrong-county
guard, not a substitute for the county boundary or evidence of complete coverage.

Before a destructive `--complete-snapshot` parcel import, the geometry assertion must additionally
include `--coverage-complete-reviewed` and a non-empty `--coverage-basis` documenting the separate
review that proved the artifact covers the adapter's entire declared county. A checksum, positive
feature count, stable ArcGIS object-ID inventory, or county envelope alone is insufficient. Without
that exact manifest-bound coverage verification, ingestion fails before registering an artifact or
retiring any parcel.

An exact rerun reuses the same artifact, canonical parcels, source records, and parcel snapshots; it
does not create duplicate facts. A changed artifact creates new source evidence and snapshots while
retaining canonical identity where its active namespaced identifier matches. Every successful run
writes a JSON reconciliation report containing input checksums, source/accepted/rejected counts,
new versus reused records, repaired-geometry counts, GIS and appraisal acreage totals, join failures,
record-level rejection reasons, and dataset limitations.
When geometry and appraisal attributes arrive as separate files, `source_record_artifact` links
both checksum-bound artifacts to each resulting source record with `geometry`/`attributes` roles and
the exact source fields contributed by the attribute file. Parcel-detail provenance returns this
bounded artifact list, so appraisal values are never presented as if they came from the geometry
release alone.

The first county publication also binds its dataset key to an immutable canonical-adapter identity:
adapter key, country/state/county, source identifier namespace and key fields, attribute join keys,
and identifier-normalization version. Reusing that dataset key with a changed identity fails before
dataset metadata or parcel writes; intentional changes require a new dataset key or an explicit
reviewed migration. Migration 007 binds the shipped Fort Bend and Harris identities and leaves any
conflicting or unknown populated legacy dataset fail-closed. Complete-release reconciliation sends
retained parcel IDs as one typed PostgreSQL array, so county-scale inventories do not expand into
tens of thousands of SQL bind parameters.

Source-dataset metadata is immutable for both parcel and spatial adapters. Spatial datasets also
persist an adapter-class and publisher/dataset identity, so a new layer cannot reuse a dataset key
to relabel prior artifacts or cross from parcel to spatial ingestion. Publisher, URL, coverage,
license, cadence, limitations, or dataset-name changes require a new key or reviewed migration.

`--maximum-rejection-rate` is a fraction from `0` through `1`, not a percentage. For example,
`0.01` permits at most one rejected geometry record per 100 source features. If the observed rate is
higher, parcel writes are rolled back and the ingestion job is marked failed. The default is `1`,
which is useful for an initial diagnostic run but should be tightened for certified production
loads. Attribute rows missing a join key are reported, while unmatched attribute rows are counted as
join failures; they do not by themselves count toward the geometry rejection threshold.

Ownership is intentionally excluded from the first ingestion milestone: the adapter does not create
parties or `parcel_ownership` records. Do not supply ownership or mailing extracts until access,
privacy, retention, and permitted-use controls are approved. The current pipeline also does not:

- download non-ArcGIS releases from FBCAD or infer an effective date;
- determine parcel split or merge relationships;
- resolve ambiguous or duplicate attribute join identifiers;
- treat repaired appraisal geometry as a survey or authoritative boundary; or
- infer legal access, title, utility availability, capacity, or development feasibility.

## ArcGIS parcel acquisition

`landlens-acquire-arcgis` is the national acquisition boundary for an explicitly
approved public ArcGIS `FeatureServer` or `MapServer` feature layer. It validates the live layer
schema, requests an explicit non-ownership field list, pages in object-ID order, requests EPSG:4326,
and writes a local GeoJSON artifact plus a checksum manifest. It inventories all source object IDs
first, requests explicit bounded ID batches, then repeats the complete ID inventory and layer edit
timestamp check. It publishes only when the initial and final sorted inventories match and every
expected ID was returned exactly once. The manifest retains both counts, inventory hashes, and edit
timestamps (including explicit nulls when the service publishes none). Artifact and manifest are
staged on the output filesystem with unique names. A stable per-output filesystem lock covers the
entire acquisition and pair replacement, and the manifest checksum/byte count are verified
immediately before and after publication. A failed replacement or post-swap verification restores
the previous published pair. HTTP timeouts and retries are bounded;
only `429` and `5xx` responses are retried. Redirects are accepted only when they remain HTTPS on
the original host. An error removes its private staging files, while a successful output and
manifest are installed as a checksum-bound, rollback-protected pair.

Polygon is the safe default. Evidence acquisition can explicitly pass `--geometry-type point`,
`multipoint`, `polyline`, or `polygon`; a mismatch with live ArcGIS metadata fails before data is
written. The expected geometry type is preserved in the manifest.

For the verified Harris County layer, run this from `v2` after setting the release date confirmed
from the publisher (the service does not expose one as a stable layer field):

```sh
VERIFIED_EFFECTIVE_DATE=YYYY-MM-DD  # replace only after publisher/release verification
uv run landlens-acquire-arcgis \
  --layer-url https://www.gis.hctx.net/arcgis/rest/services/HCAD/Parcels/MapServer/0 \
  --source-url https://www.gis.hctx.net/arcgis/rest/services/HCAD/Parcels/MapServer/0 \
  --effective-date "$VERIFIED_EFFECTIVE_DATE" \
  --out-field OBJECTID \
  --out-field HCAD_NUM \
  --out-field Acreage \
  --out-field SiteNumber \
  --out-field legal_dscr_1 \
  --out-field land_use \
  --out-field total_market_val \
  --out-field total_appraised_val \
  --out-field tax_value \
  --maximum-retries 3 \
  --timeout-seconds 30 \
  --output /data/hcad/harris-parcels.geojson
```

Then pass `harris-parcels.geojson` to `landlens-ingest` with
`config/county_adapters/harris_tx.json` and the same effective date. The adjacent
`harris-parcels.geojson.manifest.json` records the source URL, query, fields, acquisition time,
feature count, byte size, and SHA-256 checksum. Acquisition never sends or follows credentials and
rejects owner, care-of, and mailing-address fields before making a request.
The shipped Harris adapter requires this exact checksum-bound ArcGIS manifest on every load. It
also verifies the exact layer URL, normalized `1=1` query, required field set, polygon type,
effective date, source URL, stable inventory proof, and conservative Harris WGS84 envelope before
the first parcel write.
For `--complete-snapshot`, run `landlens-assert-source` against the acquired GeoJSON with the Harris
county adapter, matching feature count/effective date, `--coverage-complete-reviewed`, and a
documented `--coverage-basis`. The command preserves the acquisition/inventory fields and adds the
independent coverage review. Without it, a complete request is non-destructively refused.

County parcel omissions are retained by default because a partial file is not proof of retirement.
For a publisher release independently verified as a complete replacement snapshot, add
`--complete-snapshot`. Only a zero-rejection run may then soft-retire omitted active parcels: their
identifier and current snapshot validity intervals are closed and the canonical parcel is marked
retired. Destructive reconciliation categorically requires an adapter source contract and adjacent
manifest to bind the artifact checksum to a positive complete count matching parsed records. An
empty, partial, truncated, wrong-layer, wrong-county, modified, or date-relabelled artifact is
refused. The process never guesses split/merge relationships; those remain reviewable evidence.
Out-of-order historical releases reuse the matching identifier's half-open validity interval and
cannot replace a newer current snapshot. If a newer complete release already retired that
identifier, an older backfill remains bounded by the retirement and cannot create a duplicate or
resurrect the parcel. A later reappearance on or after the retirement boundary is rejected until an
operator records an explicit reactivation/rekey decision.

The machine-readable parcel rollout status is `config/adapter_catalog.json`. Fort Bend and Harris have
verified adapters. Brazoria has an official monthly parcel download but remains blocked until a
release's stable field contract is inspected. Montgomery is blocked until the public ArcGIS
candidate's authority, terms, and fields are confirmed. Waller is blocked because the official
county portal does not identify an authoritative parcel artifact and the discovered vendor map has
unconfirmed authority, freshness, and bulk-use terms. These are deliberate coverage gaps: adding a
county means supplying evidence and configuration for the national model, never adding
county-specific canonical tables or guessing source fields.

Verified first-party Fort Bend evidence contracts and exact operator commands are documented in
`docs/fort_bend_evidence_sources.md`. Shipped configs currently cover FEMA special flood hazard
area, FEMA regulatory floodway, and an NWI Fort Bend extract. They are runnable contracts, not a
claim that production artifacts have already been loaded; complete-coverage zeroes stay disabled
until an acquired release and its geographic coverage have been independently validated.

## Spatial evidence layer ingestion

After applying every numbered migration in order, `landlens-ingest-spatial-layer` loads locally acquired GeoJSON,
GeoPackage, shapefile, or ZIP evidence into the canonical `spatial_layer` and `spatial_feature`
tables. Its JSON adapter contract is documented by
`config/spatial_layers/adapter.schema.json`. Adapters define dataset provenance, stable feature-key
fields, an explicit retained-field allow-list, accepted geometry types, category, metric key,
evidence domain/class, expected coverage, freshness days, and constraint-threshold metadata. They
never define new database tables.

Production adapters additionally declare a structured `source_contract`: allowed manifest kind,
exact official layer/source URLs, normalized ArcGIS predicate where applicable, required fields,
record-level equality predicates, expected geometry family, county FIPS, and a conservative WGS84
wrong-county envelope with documented tolerance. The pipeline validates the checksum-bound manifest
and makes a full validation pass over every record before registering or writing the artifact.
Generic test/local adapters may omit this opt-in contract, but cannot use `--complete-snapshot`.

```sh
uv run landlens-ingest-spatial-layer \
  --adapter config/spatial_layers/fema_nfhl_fort_bend_floodway.json \
  --input /data/evidence/fema-floodway.geojson \
  --effective-date 2026-07-01 \
  --source-uri https://hazards.fema.gov/arcgis/rest/services/public/NFHL/MapServer/28 \
  --maximum-rejection-rate 0.001 \
  --report /data/reports/fema-floodway-2026-07-01.json
```

Use only a source-specific adapter whose fields, publication authority, effective date, and terms
have been verified. The repository ships strict FEMA and NWI Fort Bend adapter contracts; the
example paths above illustrate supplying a separately acquired artifact to one of those contracts.
Multi-layer GeoPackages use `--source-layer`; ambiguous ZIPs use `--archive-member`.
Geometry is validated, repaired where possible, transformed to EPSG:4326, and rejected when its type
or CRS violates the adapter. Only retained fields enter `source_record` or `spatial_feature`, and
owner/mailing fields are prohibited in both feature keys and retained fields.

Dataset and artifact records are checksum-idempotent. Exact reruns reuse their artifact and source
records and leave unchanged features untouched; a new artifact upserts the layer's current feature
geometry, approved attributes, and source-record provenance by stable source key. The JSON
reconciliation report records checksum, created/updated/unchanged counts, geometry repairs,
duplicates, and record-level rejections. The rejection threshold is a fraction from `0` through `1`;
exceeding it rolls back feature writes and marks the ingestion job failed. Missing features are not
implicitly deleted, because absence from a release is not sufficient evidence that a published
feature was retired. If—and only if—the publisher's artifact is known to be a complete replacement
snapshot, pass `--complete-snapshot`. Reconciliation then removes omitted current features only
after a zero-rejection load succeeds and the adjacent acquisition manifest verifies the exact
artifact checksum and positive complete feature count, and a manifest-bound independent review
verifies the artifact covers the adapter's complete declared geography. A partial, empty, rejected,
truncated, or modified release never triggers removal. The first load may be partial, and same-effective-date
partial corrections may update its included feature keys without removing omissions. Once a layer
exists, a partial artifact cannot advance the layer-wide effective date because that would relabel
retained older features as current. Only a verified complete snapshot may advance the date; every
publication older than the current layer date is rejected, including a complete snapshot.
An existing spatial layer key also has immutable semantics: dataset, metric/category, constraint and
evidence class, source-key/retained-field schema, units/aggregation, geometry types, coverage mode,
and strict source-contract fingerprint. Same-date corrections may change feature values, but cannot
silently reinterpret retained features under a different dataset or metric; such a change requires
a new layer key or explicit reviewed migration.

`coverage_complete: true` is stronger than a complete object inventory: it is accepted only when
the same checksum-bound manifest contains a named, dated, independently reviewed coverage assertion
exactly matching the adapter coverage. The shipped FEMA and NWI configs intentionally remain
`false`; a complete query or extract alone cannot manufacture complete-coverage zeroes.

Spatial-layer writers take the exclusive transaction-scoped advisory lock defined in
`landlens_v2.db.advisory_lock` before any layer or feature write. Enrichment and parcel-metric
readers must take its shared form in the same transaction before reading analysis inputs. New
analysis writers/readers must follow this contract so an evidence manifest cannot mix releases.
Spatial complete-release reconciliation likewise uses one typed array parameter for retained source
keys, keeping destructive anti-joins safe at production feature counts.

Parcel metric refresh normalizes missing current-snapshot centroids under the parcel-inventory lock
before capturing its input fingerprint, so that normalization cannot invalidate the refresh itself.
Versioned metric definitions are immutable contracts: reusing a metric key/calculation version with
a changed label, unit, or methodology fails and requires a new calculation version. Refresh failure
audits use primitive layer keys/timestamps captured before rollback, preserving the original error
even after ORM objects expire.

## Verification

```sh
uv run pytest
uv run ruff check landlens_v2 tests
```
