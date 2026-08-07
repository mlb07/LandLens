import { index, integer, primaryKey, sqliteTable, text } from 'drizzle-orm/sqlite-core'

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
