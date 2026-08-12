# LandLens

[![Quality gate](https://github.com/mlb07/LandLens/actions/workflows/quality.yml/badge.svg)](https://github.com/mlb07/LandLens/actions/workflows/quality.yml)

**Decision-first U.S. land screening using public GIS, parcel constraints, acquisition economics, and transparent scoring.**

[Try the live demo](https://landlens-screen.mobrr.chatgpt.site/) · [Read the project record](docs/PROJECT_RECORD.md) · [Review privacy and data handling](PRIVACY.md)

![LandLens — decision-first U.S. land screening](public/og.png)

LandLens helps answer one deliberately narrow question: **is this parcel interesting enough to justify deeper diligence?** It combines public-source evidence with user-supplied deal context, surfaces hard blockers before a score, and explains what still needs professional verification. It is a preliminary screening tool—not a survey, title opinion, appraisal, entitlement determination, or investment decision.

## Why I built it

Early land review is fragmented across assessor maps, hazard layers, utility context, zoning sources, spreadsheets, and judgment calls. LandLens brings those signals into one repeatable screen while keeping provenance, uncertainty, and unsupported conclusions visible.

The product is designed around three principles:

- **Decision before detail:** blockers, screened net acres, economics, and next diligence appear before factor mechanics.
- **Evidence over invention:** unknown categories stay unknown; the application never fills gaps with fabricated or neutral values.
- **Transparent scoring:** hard gates and a 14-category weighted geometric score make weak dimensions visible instead of averaging them away.

## What it does

- Screens all 50 states with state-scoped search, parcel selection, and official map layers.
- Connects 59 verified public parcel adapters: 34 statewide/statewide-mosaic sources plus explicit county or city coverage in the remaining states, including the official Fort Bend County service.
- Evaluates floodplain, wetlands, slope, soils, drainage, easements/ROW, contamination, critical habitat, setbacks, access, utilities, zoning, regional hazards, and market context when sources are available.
- Builds a parcel-wide screening envelope without double-counting overlapping spatial constraints.
- Calculates cost per net-developable acre and compares it with public assessor land value when available.
- Builds ordered multi-parcel site assemblies and preserves every parcel boundary through saves, reports, comparison, backup, CSV, and GeoJSON export.
- Suppresses single-parcel scores and constraint envelopes for multi-parcel sites until true assembly-wide enrichment has run.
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

The production worker proxies requests only to registered providers, rejects redirects, bounds request and response bodies, and rate-limits repeated public requests. Saved cloud portfolios use optimistic concurrency and a hashed user partition key; anonymous visitors fall back to browser storage.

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

The Census API key in `.env` is optional. Without it, population trend is shown as unavailable rather than estimated. `VITE_V2_API_URL` is also optional: when configured, the browser prefers ingested canonical parcels and falls back to the existing public-adapter network on a miss or outage.

### Run the V2 data foundation

The national V2 schema and API live in [`v2/`](v2/README.md). They use one canonical parcel model for every state; county and state differences belong in ingestion adapters rather than separate schemas. Fort Bend County is the first complete adapter and ingestion slice, not a Texas-only architectural fork.

### Validation

```bash
npm test                    # 291 unit/provider/component/worker tests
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
