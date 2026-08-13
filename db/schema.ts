import { sql } from 'drizzle-orm'
import { check, index, integer, primaryKey, sqliteTable, text } from 'drizzle-orm/sqlite-core'

export const savedSites = sqliteTable('saved_sites', {
  ownerKey: text('owner_key').notNull(),
  siteId: text('site_id').notNull(),
  payload: text('payload').notNull(),
  formatVersion: integer('format_version').notNull().default(1),
  revision: integer('revision').notNull().default(1),
  createdAt: text('created_at').notNull(),
  updatedAt: text('updated_at').notNull(),
  storedAt: text('stored_at').notNull(),
}, (table) => [
  primaryKey({ columns: [table.ownerKey, table.siteId] }),
  index('saved_sites_owner_updated_idx').on(table.ownerKey, table.updatedAt),
])

// Durable tombstones prevent a stale browser or a lost DELETE response from
// recreating a portfolio record that the user already removed.
export const savedSiteTombstones = sqliteTable('saved_site_tombstones', {
  ownerKey: text('owner_key').notNull(),
  siteId: text('site_id').notNull(),
  deletedAt: text('deleted_at').notNull(),
}, (table) => [
  primaryKey({ columns: [table.ownerKey, table.siteId] }),
])

// Cross-store operations pin the D1 revision before LandLens mutates the
// linked canonical PostGIS site. Delete intents intentionally have no expiry;
// canonical-sync leases are renewed by the client and carry an expiry.
export const savedSiteOperations = sqliteTable('saved_site_operations', {
  ownerKey: text('owner_key').notNull(),
  siteId: text('site_id').notNull(),
  operationId: text('operation_id').notNull(),
  operation: text('operation').notNull(),
  expectedRevision: integer('expected_revision').notNull(),
  createdAt: text('created_at').notNull(),
  expiresAt: text('expires_at'),
}, (table) => [
  primaryKey({ columns: [table.ownerKey, table.siteId] }),
  check('saved_site_operations_operation_check', sql`${table.operation} IN ('delete', 'canonical-sync')`),
])
