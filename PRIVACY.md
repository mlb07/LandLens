# LandLens privacy and data handling

LandLens is a preliminary land-screening project. It does not include advertising analytics, tracking pixels, or an application-managed user directory.

## What you enter

Site coordinates, names, intended uses, prices, notes, workflow stages, and saved screening results may be stored as part of a portfolio.

- **Anonymous visitors:** portfolio data stays in the browser's local storage on that device. Clearing site data removes that copy. JSON backup and restore are available from the portfolio screen.
- **Authenticated Sites users:** portfolio records are stored in a private Cloudflare D1 database partitioned by a SHA-256 digest of the platform-authenticated email address. LandLens does not store the clear-text email address in its application database. A browser copy may also be retained for migration and interrupted-sync recovery.

Owner names and mailing addresses returned by parcel services are intentionally neither requested nor persisted.

## Public-source requests

When a visitor screens land, LandLens sends coordinates and necessary query parameters through its same-origin data proxy to the relevant registered public GIS providers. Those providers receive only the request needed for the selected screen; requests cannot be redirected through the proxy to arbitrary hosts.

Public providers operate under their own privacy, logging, availability, and data-use policies. LandLens does not control those services.

## Controls

Visitors can delete saved sites, export portfolio data, restore a backup, or clear browser site data. Authenticated portfolio records are deleted through the application's delete controls.

## Important limitation

Do not enter confidential title material, personal information, credentials, or information you are not authorized to process. LandLens is a portfolio project and preliminary research tool, not a system of record.

Last updated: August 7, 2026.
