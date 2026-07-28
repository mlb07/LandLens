# LandLens

LandLens is a browser-based US land intelligence MVP. It helps users decide whether a site is interesting enough for deeper development research without presenting the result as a final investment or development decision.

## Run locally

```bash
npm install
npm run dev
```

Open the local URL printed by Vite. A production build can be generated with `npm run build`.

```bash
npm run test       # run 281 unit/provider/component/worker tests
npm run lint       # eslint
npm run build      # tsc + vite build
npm run test:e2e   # browser save → compare → report regression test
npm run verify:providers # 79 live national/local, jurisdiction, parcel, and schema contracts
npm run verify:architecture # keep jurisdiction-specific logic isolated behind packs
npm run audit:parcel-facts # compare registered public fields with live service schemas
npm run calibrate -- <portfolio-export.csv> <ground-truth.csv> # check scores against your own judgment
```

## Checking the score against your own judgment

The score is an absolute scale — 100 is a parcel at the top of every category
this screen can verify — but where real land falls on it is derived from the
model, not from outcomes. `npm run calibrate` compares
LandLens scores against parcels *you* have rated, which is the only way to
find out whether the number means anything for the land you actually look at.

1. Batch-screen 20–30 parcels you can judge yourself — good, average, and bad
   land, not just sites you liked — through the saved-sites CSV screen.
2. Export the portfolio CSV.
3. Copy `calibration/ground-truth.template.csv` and **rank** the parcels best
   to worst, 1..N with no ties. Mark at least three as `typical`. **Rank before
   looking at the scores**, or you are measuring your memory of the scores
   rather than the model.
4. Run `npm run calibrate -- portfolio.csv your-ranking.csv`.

Ranking is preferred over grading because it carries more ordering information
per parcel and does not drift — "is this one better than that one" stays
consistent in a way that "is this a 4" does not. If ranking N parcels is too
tedious, supply a `rating` column instead (any scale, higher = better).

It reports **Kendall τ-b** (the headline number — above ~0.7 means LandLens
orders land the way you do, which is what matters for shortlisting), Spearman ρ
alongside it, where your `typical` parcels actually score, and the parcels
where the two of you disagree most, by rank percentile.

τ-b leads because coarse grades create ties, and ties cap ρ below 1.0 — with
grades against continuous scores, ρ = 0.95 can *be* perfect agreement. The tool
prints ρ's ceiling whenever ties bind, so a good result is never misread as a
mediocre one. `typical` is a separate column from the grade on purpose: a
correctly ordered list can still sit entirely too high, and only those parcels
test where the centre is.

Your own rankings and exports stay untracked by git.

## Production data proxy

Production builds route public GIS requests through the same-origin Cloudflare worker at `/api/data`. The worker accepts only registered LandLens providers, rejects redirects, bounds request and response bodies, and returns explicit gateway errors. Local development calls providers directly by default.

The standalone Node proxy remains available for non-Sites deployments:

```bash
npm run proxy
VITE_DATA_PROXY_URL=http://localhost:8787/api/data npm run dev
```

Saved portfolios use a user-scoped D1 repository in Sites. Browser storage is only a migration and interrupted-sync recovery buffer. Full versioned JSON backup/restore remains available from the portfolio.

## MVP capabilities

- All 50 states with accurate state boundaries, state-scoped address search, street/terrain layers, click selection, and a draggable pin
- Nineteen progressive official/local observations spanning FEMA, USGS, Census, USFWS, USDA, EPA, FCC reference context, PAD-US, BTS rail, regional hazards, zoning, utilities, easements, and authority resolution
- Parcel-wide overlays: FEMA floodplain %, NWI wetland %, USGS slope stats, NRCS hydric/severe-soil %, USGS-3DEP parcel drainage, local easement/ROW intersection, EPA FRS contamination, USFWS critical habitat, and intended-use-aware perimeter setbacks
- Exact screening buildable envelope: floodway, wetlands, interpolated slope over 20%, mapped easement/ROW polygons, and setbacks are unioned cell-by-cell on one deterministic parcel grid so overlaps count once. Soil shares and title-only easement flags are visibly separated as non-spatial aggregate adjustments
- Hybrid gate + 14-category feasibility score on an **absolute 0–100 scale**: 100 is a parcel sitting at the top of every category curve, 0 one at the bottom of all of them, so a score means the same thing in every session rather than a position in a modeled population. Categories combine by **weighted geometric mean**, so one weak axis drags the result instead of being averaged away by strong ones — reaching the top requires being good everywhere. Hard-gate manual-diligence routing, a weighted regional-hazards category (sea-level rise, wildfire, radon), and a weight-scaled confidence penalty
- All 14 scoring categories wired to data sources — no fabricated values, no neutral fallbacks
- Evidence-accurate access and utility inputs: public frontage versus recorded easement, public water versus well, sewer versus septic, and electric availability/capacity. Hard gates fire only from an explicitly missing legal or utility path
- Private user-scoped cloud portfolios with optimistic concurrency, workflow stages, full JSON backup/restore, CSV/GeoJSON export, and batch CSV templates
- Cost of buildable land: price per net-developable acre (falls back to gross acres) with a comparison to the assessor's land value — surfaced in the analysis, the report, the portfolio comparison, and CSV/GeoJSON exports
- Resilient by design: React error boundaries isolate a failure to a single region (map, analysis, report, or portfolio) instead of white-screening, with automatic recovery on navigation; a single corrupt saved record can never take down the whole portfolio; and a full browser-storage quota is reported to the user (with a proactive near-limit warning) instead of silently dropping the save
- Exact parcel outlining and source-backed name/acreage autofill through 58 verified public adapters, including new Sonoma County (CA), Wyandotte County (KS), and statewide Mississippi sources
- Fifty-seven enriched parcel adapters plus one audited geometry-only source normalize every usable development-relevant public field they publish; owner names and mailing addresses are intentionally excluded
- Optional Census ACS population trend with a free Census API key
- Manual land details, source provenance, and transparent weighted scoring
- Guided first-run selection, decision-first findings, map-overlay controls, and explicit weighted evidence completeness
- Browser-local saved sites with persisted parcel, jurisdiction, authority, parcel facts, analysis, and buildable-envelope geometry
- Batch screening for up to 100 U.S. coordinate rows per CSV with bounded concurrency, per-row isolation, automatic saving, and identical official/overlay/scoring logic to the interactive workflow
- Portfolio CSV and GeoJSON export, including parcel and screening-envelope geometries and source-backed decision fields
- Side-by-side site comparison across eight weighted categories
- Browser report with map preview, hard-gate findings, and a printable manual-diligence checklist
- Honest unavailable categories when no official source is wired yet — never fabricated
- No neutral “50” fallback: unknown categories are excluded and the app waits for at least 50% verified evidence before showing an overall score
- Extensible parcel-provider registry with fast two-stage ArcGIS queries and honest gap/offline states
- Pack-based local entitlement engine with national architecture guards and source-faithful Austin, Houston, Dallas, and Charlotte packs
- Austin/Travis: jurisdiction classification, zoning overlays, neighborhood-plan future land use, 30 exact uses across the full §25-2-491 matrix, Austin Energy context, and codified RR/SF principal standards
- Houston: full/limited/ETJ authority, no-citywide-zoning behavior, minimum-lot/building-line/historic controls, and use review definitions
- Dallas: base zoning, 13 high-impact overlays, Chapter 51A district-family logic, ForwardDallas sources, and concrete-use review
- Charlotte: official zoning, UDO district-family/overlay logic, petition context, 2040 policy source, and concrete-use review
- Jurisdiction-aware setbacks: recognized Austin base-district front/interior-side/rear values replace generic distances and immediately recompute net developable acreage; special districts and superseding controls stay flagged for manual review
- Austin exact-use screen: an optional concrete-use selector checks 30 high-value residential, commercial, industrial, agricultural, and civic uses across all 38 §25-2-491 base-district columns, preserving permitted, conditional, prohibited, and footnoted/special-review outcomes

Search and map tiles use public OpenStreetMap-based services. State boundaries are derived from U.S. Census Bureau cartographic data distributed by `us-atlas`. The analysis reads FEMA NFHL, USGS 3DEP elevation, Census TIGERweb Transportation, and FWS National Wetlands Inventory services directly. Population trend uses 2019 and 2024 ACS 5-year tract estimates when `VITE_CENSUS_API_KEY` is configured; copy `.env.example` to `.env` and add a free Census API key.

Verified statewide or statewide-mosaic parcel sources are currently connected for **AK, AR, CO, CT, DE, FL, HI, IA, ID, IN, MA, MD, ME, MN, MS, MT, NC, ND, NE, NH, NJ, NY, NV, OH, OR, RI, TN, UT, VA, VT, WA, WV, WI, and WY**, plus local official coverage from **Travis, Dallas, Harris, Bexar, Collin, Williamson, Montgomery, and Tarrant** sources in Texas; **Sonoma County** in California; **Wyandotte County** in Kansas; **Maricopa County** in Arizona; **Mobile County** in Alabama; **DeKalb County** in Georgia; **Lake County** in Illinois; **Jefferson County** in Kentucky; **Baton Rouge** in Louisiana; **Ottawa County** in Michigan; **Kansas City** in Missouri; **Doña Ana County** in New Mexico; **Canadian County** in Oklahoma; **Chester and York Counties** in Pennsylvania; **York County** in South Carolina; and **Minnehaha County** in South Dakota. That is 58 adapters reaching all 50 states, but the two tiers are not equivalent: 34 states have statewide or statewide-mosaic coverage, and the other 16 are covered only inside the listed county or city boundaries — a point elsewhere in those 16 states returns an explicit coverage gap, not a parcel. Local participation and update dates vary, so even a supported state can contain gaps. Parcel facts are public assessor/GIS attributes and may be coded or stale; values are not appraisals, recorded frontage is not legal access, and utility descriptors are not capacity commitments. Owner names and mailing addresses are intentionally excluded. Unsupported and offline coverage is labeled explicitly; LandLens never invents a boundary or missing fact.

## Batch CSV format

The saved-sites page accepts up to 100 rows per run. Required headers are `name`, `latitude`, and `longitude`. Optional headers are `intended_use`, `location`, `acres`, `estimated_price`, and `notes`. `intended_use` accepts `residential`, `commercial`, `mixed-use`, `industrial`, or `other`; it defaults to `other`. Each row is independently validated and screened, so one provider or coordinate failure does not discard successful rows.

## Project record

The agreed plan, decisions, implementation history, validation, and deferred work are maintained in [docs/PROJECT_RECORD.md](docs/PROJECT_RECORD.md).
