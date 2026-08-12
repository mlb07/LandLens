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

The PostGIS image applies `migrations/001_canonical_schema.sql` when it creates a new database.
For an already initialized database, apply numbered migrations with the deployment's migration
runner rather than recreating the volume.

The API documentation is available at `http://localhost:8000/docs`. The principal routes are:

- `GET /health`
- `GET /api/v2/parcels/at?lat=29.6&lng=-95.8`
- `GET /api/v2/parcels/search?q=parcel-or-address-or-owner`
- `GET /api/v2/parcels/{parcel_id}`
- `POST /api/v2/workspaces`
- CRUD under `/api/v2/workspaces/{workspace_id}/sites`
- Add or remove membership under
  `/api/v2/workspaces/{workspace_id}/sites/{site_id}/parcels/{parcel_id}`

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
disclose whether another user's workspace exists. Sensitive owner-name matching, reported owner
names, and source-specific raw attributes are available only when the authenticated identity is an
owner, administrator, or member of at least one workspace; viewer membership alone is insufficient.

Parcel boundaries are GeoJSON in EPSG:4326. Canonical calculations should transform geometry to a
suitable projected coordinate system; latitude/longitude degrees must not be used for acreage or
distance. API results include source provenance and are screening evidence, not surveys, title
opinions, engineering conclusions, or utility-capacity commitments.

## Fort Bend parcel ingestion

Before ingesting data, complete the local setup above and apply
`migrations/001_canonical_schema.sql`. A fresh database created by `docker compose` applies it
automatically; an existing database must be migrated before running the command. The ingestion
process requires a reachable PostGIS database configured by `LANDLENS_DATABASE_URL`.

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

An exact rerun reuses the same artifact, canonical parcels, source records, and parcel snapshots; it
does not create duplicate facts. A changed artifact creates new source evidence and snapshots while
retaining canonical identity where its active namespaced identifier matches. Every successful run
writes a JSON reconciliation report containing input checksums, source/accepted/rejected counts,
new versus reused records, repaired-geometry counts, GIS and appraisal acreage totals, join failures,
record-level rejection reasons, and dataset limitations.

`--maximum-rejection-rate` is a fraction from `0` through `1`, not a percentage. For example,
`0.01` permits at most one rejected geometry record per 100 source features. If the observed rate is
higher, parcel writes are rolled back and the ingestion job is marked failed. The default is `1`,
which is useful for an initial diagnostic run but should be tightened for certified production
loads. Attribute rows missing a join key are reported, while unmatched attribute rows are counted as
join failures; they do not by themselves count toward the geometry rejection threshold.

Ownership is intentionally excluded from the first ingestion milestone: the adapter does not create
parties or `parcel_ownership` records. Do not supply ownership or mailing extracts until access,
privacy, retention, and permitted-use controls are approved. The current pipeline also does not:

- download releases from FBCAD or infer an effective date;
- determine parcel split or merge relationships;
- resolve ambiguous or duplicate attribute join identifiers;
- treat repaired appraisal geometry as a survey or authoritative boundary; or
- infer legal access, title, utility availability, capacity, or development feasibility.

## Verification

```sh
uv run pytest
uv run ruff check landlens_v2/api landlens_v2/db tests/test_api_contract.py tests/test_domain_schema.py
```
