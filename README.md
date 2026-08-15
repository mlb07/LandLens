# LandLens

[![Quality gate](https://github.com/mlb07/LandLens/actions/workflows/quality.yml/badge.svg)](https://github.com/mlb07/LandLens/actions/workflows/quality.yml)

**Decision-first U.S. land screening using public GIS, canonical parcels, site assemblies, and transparent evidence.**

[Try the live demo](https://landlens-screen.mobrr.chatgpt.site/) · [Read the project record](docs/PROJECT_RECORD.md) · [Review privacy and data handling](PRIVACY.md)

![LandLens — decision-first U.S. land screening](public/og.png)

LandLens helps answer one deliberately narrow question: **does this parcel or assembled site deserve deeper diligence?** It combines public-source evidence with user-supplied deal context, surfaces hard blockers before a score, and explains what still needs professional verification. It is a preliminary screening tool—not a survey, title opinion, appraisal, entitlement determination, utility-capacity confirmation, or investment decision.

## Why I built it

Early land review is fragmented across assessor maps, hazard layers, utility context, zoning sources, spreadsheets, and judgment calls. LandLens brings those signals into one repeatable screen while keeping provenance, uncertainty, and unsupported conclusions visible.

The product is designed around three principles:

- **Decision before detail:** blockers, screened net acres, economics, and next diligence appear before factor mechanics.
- **Evidence over invention:** unknown categories stay unknown; the application never fills gaps with fabricated or neutral values.
- **Transparent scoring:** hard gates and a 14-category weighted geometric score make weak dimensions visible instead of averaging them away.

## What it does

- Screens all 50 states with nationwide ZIP navigation, parcel selection, and official map layers. ZIP navigation also recognizes Washington, D.C. and the five inhabited U.S. territories. A five-digit ZIP outlines and fits the county, county equivalent, or territory containing its official Census ZIP-area center without selecting or scoring an arbitrary parcel; the user then zooms in and clicks the intended parcel.
- Connects 59 verified public parcel adapters: 34 statewide/statewide-mosaic sources plus explicit county or city coverage in the remaining states, including the official Fort Bend County service.
- Evaluates floodplain, wetlands, slope, soils, drainage, easements/ROW, contamination, critical habitat, setbacks, access, utilities, zoning, regional hazards, and market context when sources are available.
- Builds a parcel-wide screening envelope without double-counting overlapping spatial constraints.
- Calculates cost per net-developable acre and compares it with public assessor land value when available.
- Builds ordered multi-parcel site assemblies and preserves every parcel boundary through saves, reports, comparison, backup, CSV, and GeoJSON export.
- Runs canonical PostGIS enrichment across a complete one- or multi-parcel site when the private V2 service is connected, and suppresses stale or parcel-only legacy results when they do not represent the full assembly.
- When a populated private V2 service is connected, provides a narrow countywide parcel screener over precomputed, versioned metrics and a bounded PostGIS vector-tile endpoint; unsupported filters remain explicit rather than silently guessed.
- Supports saved-site stages, side-by-side comparison, batch CSV screening, reports, JSON backup/restore, and CSV/GeoJSON export.
- Uses jurisdiction packs for source-faithful Austin, Houston, Dallas, and Charlotte entitlement screening.
- Keeps anonymous portfolios on the visitor's device; authenticated Sites users receive private, user-scoped cloud sync.

## How it works

```mermaid
flowchart LR
  A["Choose a parcel"] --> B["Query approved public sources"]
  B --> C["Normalize evidence + provenance"]
  C --> D["Build parcel-wide constraints"]
  D --> E{"Hard gate?"}
  E -- Yes --> F["Manual diligence required"]
  E -- No --> G["14-category feasibility score"]
  F --> H["Report + next actions"]
  G --> H
```

The production worker proxies requests only to registered providers, rejects redirects, bounds request and response bodies, and applies a bounded, isolate-local abuse throttle to repeated public and canonical queries. Deployments must also configure Cloudflare's account-level rate limiting or WAF for globally enforced quotas across worker isolates. An optional private same-origin tunnel forwards only the platform-authenticated user subject to V2; browser-supplied identity headers are discarded. Saved cloud portfolios use optimistic concurrency and a hashed stable user partition key; anonymous visitors fall back to browser storage.

## Technology

- React 19, TypeScript, Vite, Leaflet, and React Leaflet
- Cloudflare Workers, D1, Drizzle ORM, and Sites hosting for the current product
- FastAPI, PostgreSQL/PostGIS, SQLAlchemy, and config-driven Python ingestion for the reusable V2 data foundation
- Vitest, Testing Library, Playwright, and GitHub Actions
- Public ArcGIS REST, FEMA, USGS, Census, USFWS, USDA, EPA, and regional/local GIS services

## Run locally

Requirements: Node.js 24 and npm.

```bash
git clone https://github.com/mlb07/LandLens.git
cd LandLens
npm ci
cp .env.example .env
npm run dev
```

The Census API key in `.env` is optional. ZIP-to-county navigation uses free Census TIGERweb boundaries and needs no API key. Without a Census API key, ACS population and BPS permit trends are shown as unavailable rather than estimated. `VITE_V2_API_URL` is optional for public lookup: when configured, the browser prefers ingested canonical parcels and falls back to the existing public-adapter network on a miss or outage. Canonical workspace connect, enrichment, and deletion require the configured API origin.

### Zero-cost local V2 integration

After the local PostGIS database is running and the numbered V2 migrations have been applied, one
command starts loopback-only FastAPI and Vite, creates or reuses a private local workspace, and
writes its non-secret connection values to the ignored `.env.development.local` file:

```bash
npm run dev:v2
```

Open `http://127.0.0.1:5173`. Countywide parcel lookup and screening are anonymous public reads.
Saved-site connection and enrichment use a development-only same-origin bridge: Vite removes any
browser-supplied identity assertion and inserts one fixed single-user local subject before proxying
to FastAPI. This convenience boundary is never included in a production build and accepts only
loopback API/frontend origins. The command does not contact, create, or authorize a paid service.

With approved Fort Bend data loaded and both processes running, verify the anonymous screener,
exact-parcel lookup, spoof-resistant workspace bridge, parcel membership, current-input enrichment,
and cleanup against real local PostGIS:

```bash
npm run verify:local-v2
```

The command does not fabricate canonical coverage. A county appears only after approved source
artifacts have been acquired, checksum/manifests have been verified, parcels and evidence have been
ingested, and parcel metrics have been refreshed using the procedures in [`v2/README.md`](v2/README.md).

### Run the V2 data foundation

The national V2 schema and API live in [`v2/`](v2/README.md). They use one canonical parcel model for every state; county and state differences belong in ingestion adapters rather than separate schemas. Fort Bend is the proving ground, Harris is the second verified county adapter, and expansion continues through Houston, Texas, and every state without creating state-specific databases.

The code now includes the reusable enrichment, screener, acquisition, evidence-layer, reconciliation,
and private-bridge machinery. Production PostGIS data is a separate operational concern: a hosted
database, applied migrations, acquired source artifacts, refreshed metrics, and a private tunnel
must be configured before the canonical UI can return real countywide results. The existing public
nationwide point-screen network remains the graceful fallback.

For hosted use, bind the private backend service as `CUSTOMER_HTTP_V2_API`, configure that origin to
trust only the worker-injected `X-LandLens-User-Subject` identity header, and set
`VITE_V2_API_URL` to the same-origin bridge/API origin and `VITE_V2_WORKSPACE_ID` to a workspace in
which the signed-in user is a member. The browser never supplies this trusted header itself.

Authenticated portfolio ownership uses only the stable platform subject. Any historical
email-digest D1 partitions are quarantined rather than guessed onto a current account; deployments
with such rows must follow the independently verified, inventory-guarded
[portfolio recovery runbook](docs/QUARANTINED_PORTFOLIO_RECOVERY.md).

### Validation

```bash
npm test                    # unit/provider/component/worker tests
npm run lint               # ESLint
npm run build              # TypeScript + production build
npm run test:e2e           # Browser save → compare → report flow
npm run verify:architecture
npm run verify:providers   # Live provider contracts; requires network access
npm run audit:parcel-facts # Live public-schema comparison
```

## Score calibration

The 0–100 score is an absolute model scale, not a claim about market outcomes. To compare its ordering with your own judgment:

1. Batch-screen 20–30 parcels representing good, typical, and poor opportunities.
2. Export the portfolio CSV.
3. Copy `calibration/ground-truth.template.csv` and rank the parcels before reviewing their LandLens scores.
4. Run:

```bash
npm run calibrate -- portfolio.csv your-ranking.csv
```

The report leads with Kendall τ-b, includes Spearman ρ, shows where typical parcels sit on the scale, and identifies the largest disagreements.

## Data and limitations

LandLens reads public services that vary in completeness, update schedule, terminology, and availability. A supported geography can still contain gaps. Parcel attributes may be coded or stale; mapped frontage is not proof of legal access; utility descriptors are not capacity commitments; public environmental screens do not replace field or professional diligence. Owner names and mailing addresses are intentionally excluded.

See [PRIVACY.md](PRIVACY.md) for what the application stores and sends. The implementation history, architectural decisions, source coverage, and deferred work are maintained in [docs/PROJECT_RECORD.md](docs/PROJECT_RECORD.md).

## License

Copyright © 2026 Monty Bognar. Source is public for portfolio review, but no reuse license is granted. See [LICENSE](LICENSE).
