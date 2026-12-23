# LandLens privacy and data handling

LandLens is a preliminary land-screening project. It does not include advertising analytics, tracking pixels, or an application-managed user directory.

## What you enter

Site coordinates, names, intended uses, prices, notes, workflow stages, and saved screening results may be stored as part of a portfolio.

- **Anonymous visitors:** portfolio data stays in the browser's local storage on that device. Clearing site data removes that copy. JSON backup and restore are available from the portfolio screen.
- **Authenticated Sites users:** portfolio records are stored in a private Cloudflare D1 database partitioned by a SHA-256 digest of the stable, site-specific platform user ID. Email addresses are never accepted as an ownership credential because they can change or be reassigned. Historical email-hash rows, if any exist from a pre-stable-ID deployment, are quarantined and are not automatically exposed or reassigned; recovery requires the independently verified, inventory-guarded administrator process in [the recovery runbook](docs/QUARANTINED_PORTFOLIO_RECOVERY.md). Browser recovery copies are keyed by the stable owner fingerprint and are not shown until that same platform identity is confirmed. Deleting a cloud record removes its portfolio payload but retains a minimal tombstone—hashed owner key, opaque site ID, and deletion timestamp—to prevent stale devices from recreating it. Tombstones are retained until the deployment processes a verified account-erasure request; an unfinished cross-store deletion also retains its opaque operation ID and expected revision until the deletion completes or an administrator resolves it.

- **Canonical V2 workspaces:** when a user explicitly connects a saved site, the private PostgreSQL/PostGIS service stores the trusted platform subject on workspace membership and analysis-job audit records, plus the site's name, notes, parcel membership, evidence snapshots, and versioned calculations. This data is not created by ordinary anonymous point screening. Deleting a linked site from the portfolio first deletes its canonical site and cascading evidence/jobs, then removes the D1/browser copy; a failed canonical deletion leaves the portfolio entry intact so the UI cannot falsely report complete deletion. Workspace membership and shared source datasets remain until a workspace administrator applies the deployment's account/workspace retention process.

Owner names, taxpayer/grantee names, care-of fields, and mailing addresses returned by parcel
services are intentionally neither requested nor persisted. The V2 acquisition and adapter loaders
reject common publisher aliases for those fields before a request or import runs. Public V2 parcel
responses also clear source-specific raw attributes. Owner search and owner responses remain
disabled even for authenticated workspaces until access can be authorized for a specific dataset.

## Public-source requests

When a visitor searches or screens land, LandLens sends the user-triggered location search text, selected coordinates, and necessary query parameters through its same-origin data proxy to the relevant registered public search and GIS providers. ZIP navigation normally uses U.S. Census Bureau TIGERweb; address, city, and mail-only ZIP fallback search uses OpenStreetMap Nominatim. Those providers receive only the request needed for the selected search or screen; requests cannot be redirected through the proxy to arbitrary hosts.

Public providers operate under their own privacy, logging, availability, and data-use policies. LandLens does not control those services.

## Controls

Visitors can delete saved sites, export portfolio data, restore a backup, or clear browser site data. Authenticated portfolio payloads are deleted through the application's delete controls; the anti-resurrection metadata described above remains. Canonical workspace deletion is role-aware: site deletion requires the backend's owner/admin role and never silently degrades to unlinking only the visible portfolio copy.

## Important limitation

Do not enter confidential title material, personal information, credentials, or information you are not authorized to process. LandLens is a portfolio project and preliminary research tool, not a system of record.

Last updated: August 15, 2026.
