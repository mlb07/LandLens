import { isSavedSiteEnvelope } from '../src/lib/siteValidation'
import { approvedProviderTarget } from '../shared/provider-policy.mjs'

interface AssetFetcher {
  fetch(request: Request): Promise<Response>
}

interface D1Result<T = unknown> {
  success: boolean
  results?: T[]
  meta?: { changes?: number }
}

interface D1PreparedStatement {
  bind(...values: unknown[]): D1PreparedStatement
  first<T = unknown>(): Promise<T | null>
  all<T = unknown>(): Promise<D1Result<T>>
  run(): Promise<D1Result>
}

interface D1Database {
  prepare(query: string): D1PreparedStatement
  batch<T = unknown>(statements: D1PreparedStatement[]): Promise<Array<D1Result<T>>>
}

interface Env {
  ASSETS: AssetFetcher
  DB: D1Database
  /** Optional private Sites tunnel to the PostGIS/FastAPI V2 service. */
  CUSTOMER_HTTP_V2_API?: AssetFetcher
}

interface StoredRow {
  site_id: string
  payload: string
  revision: number
  operation_id?: string | null
  operation?: string | null
  operation_expected_revision?: number | null
}

const MAX_SITE_BYTES = 2_000_000
const MAX_PROXY_REQUEST_BYTES = 200_000
const MAX_PROXY_RESPONSE_BYTES = 8_000_000
const MAX_V2_REQUEST_BYTES = 1_000_000
const MAX_V2_RESPONSE_BYTES = 16_000_000
const PROXY_REQUESTS_PER_MINUTE = 120
const V2_PUBLIC_REQUESTS_PER_MINUTE = 180
const V2_EXPENSIVE_REQUESTS_PER_MINUTE = 30
const V2_WORKSPACE_REQUESTS_PER_MINUTE = 120
const PROXY_RATE_WINDOW_MS = 60_000
const MAX_TRACKED_PROXY_CLIENTS = 10_000

interface ProxyRateEntry {
  count: number
  windowStartedAt: number
}

const proxyRateEntries = new Map<string, ProxyRateEntry>()
const v2RateEntries = new Map<string, ProxyRateEntry>()

function takeRateLimit(
  entries: Map<string, ProxyRateEntry>,
  key: string,
  limit: number,
): { allowed: boolean; retryAfter: number } {
  const now = Date.now()
  const previous = entries.get(key)
  const next = !previous || now - previous.windowStartedAt >= PROXY_RATE_WINDOW_MS
    ? { count: 1, windowStartedAt: now }
    : { ...previous, count: previous.count + 1 }
  entries.set(key, next)
  if (entries.size > MAX_TRACKED_PROXY_CLIENTS) {
    for (const [candidate, entry] of entries) {
      if (now - entry.windowStartedAt >= PROXY_RATE_WINDOW_MS) entries.delete(candidate)
    }
    // A busy isolate may see more than the tracked-client cap within a single
    // live window. Map iteration follows insertion order, so evicting from the
    // front gives deterministic oldest-tracked-client eviction even when none
    // of the entries has expired.
    while (entries.size > MAX_TRACKED_PROXY_CLIENTS) {
      const oldest = entries.keys().next().value
      if (oldest === undefined) break
      entries.delete(oldest)
    }
  }
  return {
    allowed: next.count <= limit,
    retryAfter: Math.max(1, Math.ceil((next.windowStartedAt + PROXY_RATE_WINDOW_MS - now) / 1000)),
  }
}

const CREATE_SAVED_SITES = `CREATE TABLE IF NOT EXISTS saved_sites (
  owner_key TEXT NOT NULL,
  site_id TEXT NOT NULL,
  payload TEXT NOT NULL,
  format_version INTEGER NOT NULL DEFAULT 1,
  revision INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  stored_at TEXT NOT NULL,
  PRIMARY KEY (owner_key, site_id)
)`
const CREATE_OWNER_UPDATED_INDEX = 'CREATE INDEX IF NOT EXISTS saved_sites_owner_updated_idx ON saved_sites (owner_key, updated_at)'
const CREATE_SAVED_SITE_TOMBSTONES = `CREATE TABLE IF NOT EXISTS saved_site_tombstones (
  owner_key TEXT NOT NULL,
  site_id TEXT NOT NULL,
  deleted_at TEXT NOT NULL,
  PRIMARY KEY (owner_key, site_id)
)`
const CREATE_SAVED_SITE_OPERATIONS = `CREATE TABLE IF NOT EXISTS saved_site_operations (
  owner_key TEXT NOT NULL,
  site_id TEXT NOT NULL,
  operation_id TEXT NOT NULL,
  operation TEXT NOT NULL CHECK (operation IN ('delete', 'canonical-sync')),
  expected_revision INTEGER NOT NULL,
  created_at TEXT NOT NULL,
  expires_at TEXT,
  PRIMARY KEY (owner_key, site_id)
)`
const OPERATION_ID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i

function json(body: unknown, status = 200, headers: HeadersInit = {}): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      'Content-Type': 'application/json; charset=utf-8',
      'Cache-Control': 'no-store',
      'X-Content-Type-Options': 'nosniff',
      'Referrer-Policy': 'strict-origin-when-cross-origin',
      ...headers,
    },
  })
}

function withSecurityHeaders(response: Response): Response {
  const headers = new Headers(response.headers)
  headers.set('X-Content-Type-Options', 'nosniff')
  headers.set('Referrer-Policy', 'strict-origin-when-cross-origin')
  headers.set('Permissions-Policy', 'camera=(), microphone=(), geolocation=()')
  headers.set('X-Frame-Options', 'DENY')
  return new Response(response.body, { status: response.status, statusText: response.statusText, headers })
}

async function hashedOwnerKey(value: string): Promise<string> {
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(value))
  return Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, '0')).join('')
}

async function ownerKeys(request: Request): Promise<{ primary: string } | null> {
  const userId = request.headers.get('oai-authenticated-user-id')?.trim()
  // Email addresses are mutable and may be reassigned. They are never an
  // ownership credential and are deliberately ignored, including for legacy
  // D1 partitions. Recovery of quarantined email-keyed rows must use an
  // explicit administrator-assisted export/import with identity proof.
  if (!userId) return null
  return {
    primary: await hashedOwnerKey(`sites-user:${userId}`),
  }
}

function mutationIsSameOrigin(request: Request): boolean {
  const origin = request.headers.get('Origin')
  return !origin || origin === new URL(request.url).origin
}

async function readBoundedRequest(request: Request, maximumBytes: number): Promise<Uint8Array<ArrayBuffer>> {
  const contentLength = request.headers.get('Content-Length')
  if (contentLength !== null) {
    const declaredLength = Number(contentLength)
    if (!Number.isSafeInteger(declaredLength) || declaredLength < 0) throw new Error('invalid-content-length')
    if (declaredLength > maximumBytes) throw new Error('oversized-request')
  }
  if (!request.body) return new Uint8Array()

  const reader = request.body.getReader()
  const chunks: Uint8Array[] = []
  let totalBytes = 0
  while (true) {
    const { done, value } = await reader.read()
    if (done) break
    totalBytes += value.byteLength
    if (totalBytes > maximumBytes) {
      await reader.cancel()
      throw new Error('oversized-request')
    }
    chunks.push(value)
  }

  const body = new Uint8Array(totalBytes)
  let offset = 0
  for (const chunk of chunks) {
    body.set(chunk, offset)
    offset += chunk.byteLength
  }
  return body
}

async function ensureSchema(db: D1Database): Promise<void> {
  await db.batch([
    db.prepare(CREATE_SAVED_SITES),
    db.prepare(CREATE_OWNER_UPDATED_INDEX),
    db.prepare(CREATE_SAVED_SITE_TOMBSTONES),
    db.prepare(CREATE_SAVED_SITE_OPERATIONS),
  ])
}

async function sitesApi(request: Request, env: Env, path: string): Promise<Response> {
  const ownership = await ownerKeys(request)
  if (!ownership) return json({ error: 'Authenticated workspace access is required.' }, 401)
  await ensureSchema(env.DB)
  const owner = ownership.primary

  if (path === '/api/sites' && request.method === 'GET') {
    const now = new Date().toISOString()
    const result = await env.DB.prepare(
      `SELECT s.site_id, s.payload, s.revision,
              o.operation_id, o.operation, o.expected_revision AS operation_expected_revision
       FROM saved_sites s
       LEFT JOIN saved_site_operations o
         ON o.owner_key = s.owner_key
        AND o.site_id = s.site_id
        AND o.operation = 'delete'
        AND (o.expires_at IS NULL OR o.expires_at > ?)
       WHERE s.owner_key = ?
       ORDER BY s.updated_at DESC`,
    ).bind(now, owner).all<StoredRow>()
    const records = (result.results ?? []).flatMap((row) => {
      try {
        const operation = row.operation_id && (row.operation === 'delete' || row.operation === 'canonical-sync') && Number.isInteger(row.operation_expected_revision)
          ? {
              operationId: row.operation_id,
              operation: row.operation,
              expectedRevision: row.operation_expected_revision,
            }
          : undefined
        return [{ site: JSON.parse(row.payload), revision: row.revision, ...(operation ? { operation } : {}) }]
      } catch {
        return []
      }
    })
    return json({ records, ownerFingerprint: owner.slice(0, 16) })
  }

  const operationMatch = path.match(/^\/api\/sites\/([A-Za-z0-9_-]{1,100})\/operations(?:\/([0-9a-f-]{36}))?$/i)
  if (operationMatch) {
    if (!mutationIsSameOrigin(request)) return json({ error: 'Cross-origin mutations are not allowed.' }, 403)
    const siteId = operationMatch[1]
    const pathOperationId = operationMatch[2]
    if (request.method === 'POST' && !pathOperationId) {
      let body: { operation?: unknown; operationId?: unknown; expectedRevision?: unknown }
      try {
        body = JSON.parse(new TextDecoder().decode(await readBoundedRequest(request, 10_000))) as typeof body
      } catch {
        return json({ error: 'Operation request is not valid JSON.' }, 400)
      }
      if ((body.operation !== 'delete' && body.operation !== 'canonical-sync') || typeof body.operationId !== 'string' || !OPERATION_ID_PATTERN.test(body.operationId) || !Number.isInteger(body.expectedRevision) || (body.expectedRevision as number) < 1) {
        return json({ error: 'operation, operationId, and expectedRevision are required.' }, 400)
      }
      const existing = await env.DB.prepare(
        'SELECT operation_id, operation, expected_revision FROM saved_site_operations WHERE owner_key = ? AND site_id = ? AND (expires_at IS NULL OR expires_at > ?)',
      ).bind(owner, siteId, new Date().toISOString()).first<{ operation_id: string; operation: string; expected_revision: number }>()
      if (existing) {
        if (existing.operation_id === body.operationId && existing.operation === body.operation) {
          if (body.operation === 'canonical-sync') {
            const renewed = await env.DB.prepare(
              `UPDATE saved_site_operations SET expected_revision = ?, expires_at = ?
               WHERE owner_key = ? AND site_id = ? AND operation_id = ? AND operation = 'canonical-sync'
                 AND EXISTS (
                   SELECT 1 FROM saved_sites
                   WHERE owner_key = ? AND site_id = ? AND revision = ?
                 )`,
            ).bind(
              body.expectedRevision,
              new Date(Date.now() + 15 * 60_000).toISOString(),
              owner,
              siteId,
              body.operationId,
              owner,
              siteId,
              body.expectedRevision,
            ).run()
            if (renewed.meta?.changes !== 1) {
              const current = await env.DB.prepare(
                'SELECT revision FROM saved_sites WHERE owner_key = ? AND site_id = ?',
              ).bind(owner, siteId).first<{ revision: number }>()
              return json({ error: 'Saved site changed before the canonical operation could renew.', currentRevision: current?.revision ?? 0 }, 409)
            }
          }
          return json({
            operationId: existing.operation_id,
            expectedRevision: body.operation === 'canonical-sync'
              ? body.expectedRevision
              : existing.expected_revision,
          })
        }
        return json({ error: 'Another operation is already changing this saved site.', currentRevision: existing.expected_revision }, 409)
      }
      const createdAt = new Date()
      const expiresAt = body.operation === 'delete'
        ? null
        : new Date(createdAt.getTime() + 15 * 60_000).toISOString()
      const acquired = await env.DB.prepare(
        `INSERT INTO saved_site_operations (owner_key, site_id, operation_id, operation, expected_revision, created_at, expires_at)
         SELECT ?, ?, ?, ?, ?, ?, ? FROM saved_sites
         WHERE owner_key = ? AND site_id = ? AND revision = ?
           AND NOT EXISTS (SELECT 1 FROM saved_site_tombstones WHERE owner_key = ? AND site_id = ?)
         ON CONFLICT(owner_key, site_id) DO UPDATE SET
           operation_id = excluded.operation_id,
           operation = excluded.operation,
           expected_revision = excluded.expected_revision,
           created_at = excluded.created_at,
           expires_at = excluded.expires_at
         WHERE saved_site_operations.expires_at IS NOT NULL
           AND saved_site_operations.expires_at <= excluded.created_at`,
      ).bind(owner, siteId, body.operationId, body.operation, body.expectedRevision, createdAt.toISOString(), expiresAt, owner, siteId, body.expectedRevision, owner, siteId).run()
      if (acquired.meta?.changes !== 1) {
        const current = await env.DB.prepare(
          'SELECT revision FROM saved_sites WHERE owner_key = ? AND site_id = ?',
        ).bind(owner, siteId).first<{ revision: number }>()
        if (body.operation === 'delete' && !current) {
          const deleted = await env.DB.prepare(
            'SELECT 1 AS deleted FROM saved_site_tombstones WHERE owner_key = ? AND site_id = ?',
          ).bind(owner, siteId).first<{ deleted: number }>()
          if (deleted) {
            return json({ operationId: body.operationId, expectedRevision: body.expectedRevision }, 201)
          }
        }
        return json({ error: 'Saved site changed before the operation could start.', currentRevision: current?.revision ?? 0 }, 409)
      }
      return json({ operationId: body.operationId, expectedRevision: body.expectedRevision }, 201)
    }
    if (request.method === 'DELETE' && pathOperationId && OPERATION_ID_PATTERN.test(pathOperationId)) {
      await env.DB.prepare(
        'DELETE FROM saved_site_operations WHERE owner_key = ? AND site_id = ? AND operation_id = ?',
      ).bind(owner, siteId, pathOperationId).run()
      return new Response(null, { status: 204, headers: { 'Cache-Control': 'no-store' } })
    }
    return json({ error: 'Method not allowed.' }, 405, { Allow: 'POST, DELETE' })
  }

  const match = path.match(/^\/api\/sites\/([A-Za-z0-9_-]{1,100})$/)
  if (!match) return json({ error: 'Not found.' }, 404)
  if (!mutationIsSameOrigin(request)) return json({ error: 'Cross-origin mutations are not allowed.' }, 403)
  const siteId = match[1]

  if (request.method === 'PUT') {
    if (!request.headers.get('Content-Type')?.toLowerCase().includes('application/json')) {
      return json({ error: 'Content-Type must be application/json.' }, 415)
    }
    let bodyBytes: Uint8Array
    try {
      bodyBytes = await readBoundedRequest(request, MAX_SITE_BYTES)
    } catch (error) {
      return json(
        { error: error instanceof Error && error.message === 'oversized-request' ? 'Saved site exceeds the 2 MB limit.' : 'Content-Length is invalid.' },
        error instanceof Error && error.message === 'oversized-request' ? 413 : 400,
      )
    }
    const bodyText = new TextDecoder().decode(bodyBytes)
    let body: { site?: unknown; expectedRevision?: unknown; operationId?: unknown }
    try {
      body = JSON.parse(bodyText) as typeof body
    } catch {
      return json({ error: 'Request body is not valid JSON.' }, 400)
    }
    if (!isSavedSiteEnvelope(body.site) || body.site.id !== siteId) {
      return json({ error: 'Saved site is invalid or its route and payload IDs do not match.' }, 400)
    }
    const expectedRevision = body.expectedRevision
    if (!Number.isInteger(expectedRevision) || (expectedRevision as number) < 0) {
      return json({ error: 'expectedRevision must be a non-negative integer.' }, 400)
    }
    const site = body.site
    const operationId = typeof body.operationId === 'string' && OPERATION_ID_PATTERN.test(body.operationId)
      ? body.operationId
      : ''
    const deleted = await env.DB.prepare(
      'SELECT 1 AS deleted FROM saved_site_tombstones WHERE owner_key = ? AND site_id = ?',
    ).bind(owner, siteId).first<{ deleted: number }>()
    if (deleted) return json({ error: 'This saved site was deleted and cannot be restored by a stale session.', currentRevision: 0 }, 409)
    const revision = (expectedRevision as number) + 1
    const now = new Date().toISOString()
    const payload = JSON.stringify(body.site)
    const write = expectedRevision === 0
      ? await env.DB.prepare(
        `INSERT INTO saved_sites (owner_key, site_id, payload, format_version, revision, created_at, updated_at, stored_at)
         SELECT ?, ?, ?, 1, 1, ?, ?, ?
         WHERE NOT EXISTS (SELECT 1 FROM saved_site_tombstones WHERE owner_key = ? AND site_id = ?)
           AND NOT EXISTS (SELECT 1 FROM saved_site_operations WHERE owner_key = ? AND site_id = ? AND (expires_at IS NULL OR expires_at > ?))
         ON CONFLICT(owner_key, site_id) DO NOTHING`,
      ).bind(owner, siteId, payload, site.createdAt, site.updatedAt, now, owner, siteId, owner, siteId, now).run()
      : await env.DB.prepare(
        `UPDATE saved_sites
         SET payload = ?, format_version = 1, revision = ?, updated_at = ?, stored_at = ?
         WHERE owner_key = ? AND site_id = ? AND revision = ?
           AND NOT EXISTS (SELECT 1 FROM saved_site_tombstones WHERE owner_key = ? AND site_id = ?)
           AND (
             NOT EXISTS (
               SELECT 1 FROM saved_site_operations
               WHERE owner_key = ? AND site_id = ? AND (expires_at IS NULL OR expires_at > ?)
             )
             OR EXISTS (
               SELECT 1 FROM saved_site_operations
               WHERE owner_key = ? AND site_id = ?
                 AND (expires_at IS NULL OR expires_at > ?)
                 AND operation_id = ?
                 AND operation = 'canonical-sync'
                 AND expected_revision = ?
             )
           )`,
      ).bind(
        payload,
        revision,
        site.updatedAt,
        now,
        owner,
        siteId,
        expectedRevision,
        owner,
        siteId,
        owner,
        siteId,
        now,
        owner,
        siteId,
        now,
        operationId,
        expectedRevision,
      ).run()
    if (write.meta?.changes !== 1) {
      const deletedAfterWrite = await env.DB.prepare(
        'SELECT 1 AS deleted FROM saved_site_tombstones WHERE owner_key = ? AND site_id = ?',
      ).bind(owner, siteId).first<{ deleted: number }>()
      if (deletedAfterWrite) return json({ error: 'This saved site was deleted and cannot be restored by a stale session.', currentRevision: 0 }, 409)
      const current = await env.DB.prepare(
        'SELECT revision FROM saved_sites WHERE owner_key = ? AND site_id = ?',
      ).bind(owner, siteId).first<{ revision: number }>()
      return json({ error: 'Saved site changed in another session.', currentRevision: current?.revision ?? 0 }, 409)
    }
    return json({ site: body.site, revision })
  }

  if (request.method === 'DELETE') {
    const expectedRevision = Number(new URL(request.url).searchParams.get('expectedRevision'))
    const operationId = new URL(request.url).searchParams.get('operationId') ?? ''
    if (!Number.isInteger(expectedRevision) || expectedRevision < 1) {
      return json({ error: 'expectedRevision query parameter is required.' }, 400)
    }
    const deletedAt = new Date().toISOString()
    // D1 batch is transactional. Every mutation is gated by the same current
    // primary revision: its tombstone is created first and the primary row is
    // removed last. A thrown batch or revision miss commits no partial delete.
    const deletionLease = operationId && OPERATION_ID_PATTERN.test(operationId)
      ? await env.DB.prepare(
        `SELECT expected_revision FROM saved_site_operations
         WHERE owner_key = ? AND site_id = ? AND operation_id = ? AND operation = 'delete'`,
      ).bind(owner, siteId, operationId).first<{ expected_revision: number }>()
      : null
    if (!operationId) {
      const activeOperation = await env.DB.prepare(
        `SELECT expected_revision FROM saved_site_operations
         WHERE owner_key = ? AND site_id = ? AND (expires_at IS NULL OR expires_at > ?)`,
      ).bind(owner, siteId, deletedAt).first<{ expected_revision: number }>()
      if (activeOperation) {
        return json({ error: 'Another operation is already changing this saved site.', currentRevision: activeOperation.expected_revision }, 409)
      }
    }
    if (operationId && !deletionLease) {
      const priorDelete = await env.DB.prepare(
        'SELECT 1 AS deleted FROM saved_site_tombstones WHERE owner_key = ? AND site_id = ?',
      ).bind(owner, siteId).first<{ deleted: number }>()
      if (priorDelete) return new Response(null, { status: 204, headers: { 'Cache-Control': 'no-store' } })
      return json({ error: 'The durable deletion operation is missing or expired.' }, 409)
    }
    const guardedRevision = deletionLease?.expected_revision ?? expectedRevision
    const deletion = await env.DB.batch([
      env.DB.prepare(
        `INSERT INTO saved_site_tombstones (owner_key, site_id, deleted_at)
         SELECT ?, ?, ? FROM saved_sites
         WHERE owner_key = ? AND site_id = ? AND revision = ?
         ON CONFLICT(owner_key, site_id) DO UPDATE SET deleted_at = excluded.deleted_at`,
      ).bind(owner, siteId, deletedAt, owner, siteId, guardedRevision),
      env.DB.prepare(
        `DELETE FROM saved_sites
         WHERE owner_key = ? AND site_id = ? AND revision = ?
           AND EXISTS (SELECT 1 FROM saved_site_tombstones t WHERE t.owner_key = ? AND t.site_id = ?)`,
      ).bind(owner, siteId, guardedRevision, owner, siteId),
    ])
    if (deletion[0]?.meta?.changes !== 1) {
      const remaining = await env.DB.prepare(
        'SELECT revision FROM saved_sites WHERE owner_key = ? AND site_id = ?',
      ).bind(owner, siteId).first<{ revision: number }>()
      if (!remaining) {
        const priorDelete = await env.DB.prepare(
          'SELECT 1 AS deleted FROM saved_site_tombstones WHERE owner_key = ? AND site_id = ?',
        ).bind(owner, siteId).first<{ deleted: number }>()
        if (priorDelete) {
          return new Response(null, { status: 204, headers: { 'Cache-Control': 'no-store' } })
        }
      }
      return json({ error: 'Saved site changed in another session.', currentRevision: remaining?.revision ?? 0 }, 409)
    }
    if (operationId) {
      await env.DB.prepare(
        'DELETE FROM saved_site_operations WHERE owner_key = ? AND site_id = ? AND operation_id = ?',
      ).bind(owner, siteId, operationId).run()
    }
    return new Response(null, { status: 204, headers: { 'Cache-Control': 'no-store' } })
  }

  return json({ error: 'Method not allowed.' }, 405, { Allow: 'GET, PUT, DELETE' })
}

async function readBoundedResponse(response: Response): Promise<string> {
  const contentLength = response.headers.get('Content-Length')
  if (contentLength !== null) {
    const declaredLength = Number(contentLength)
    if (!Number.isSafeInteger(declaredLength) || declaredLength < 0) throw new Error('invalid-upstream-length')
    if (declaredLength > MAX_PROXY_RESPONSE_BYTES) throw new Error('oversized-upstream')
  }
  if (!response.body) return ''
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let bytes = 0
  let text = ''
  while (true) {
    const { done, value } = await reader.read()
    if (done) break
    bytes += value.byteLength
    if (bytes > MAX_PROXY_RESPONSE_BYTES) {
      await reader.cancel()
      throw new Error('oversized-upstream')
    }
    text += decoder.decode(value, { stream: true })
  }
  return text + decoder.decode()
}

async function readBoundedResponseBytes(response: Response, maximumBytes: number): Promise<Uint8Array<ArrayBuffer>> {
  const contentLength = response.headers.get('Content-Length')
  if (contentLength !== null) {
    const declaredLength = Number(contentLength)
    if (!Number.isSafeInteger(declaredLength) || declaredLength < 0) throw new Error('invalid-upstream-length')
    if (declaredLength > maximumBytes) throw new Error('oversized-upstream')
  }
  if (!response.body) return new Uint8Array()

  const reader = response.body.getReader()
  const chunks: Uint8Array[] = []
  let totalBytes = 0
  while (true) {
    const { done, value } = await reader.read()
    if (done) break
    totalBytes += value.byteLength
    if (totalBytes > maximumBytes) {
      await reader.cancel()
      throw new Error('oversized-upstream')
    }
    chunks.push(value)
  }
  const body = new Uint8Array(totalBytes)
  let offset = 0
  for (const chunk of chunks) {
    body.set(chunk, offset)
    offset += chunk.byteLength
  }
  return body
}

/**
 * Private V2 service boundary.
 *
 * Sites terminates authentication. This worker discards every client-supplied
 * identity header and inserts only the stable platform subject before calling
 * the private tunnel. The FastAPI origin must configure
 * LANDLENS_TRUSTED_IDENTITY_HEADER=X-LandLens-User-Subject and must not also be
 * exposed directly to the internet.
 */
async function v2Api(request: Request, env: Env, path: string): Promise<Response> {
  const upstreamService = env.CUSTOMER_HTTP_V2_API
  if (!upstreamService) {
    return json({ error: 'The canonical V2 data service is not connected to this deployment.' }, 503)
  }
  if (!['GET', 'POST', 'PUT', 'PATCH', 'DELETE'].includes(request.method)) {
    return json({ error: 'Method not allowed.' }, 405, { Allow: 'GET, POST, PUT, PATCH, DELETE' })
  }
  if (request.method !== 'GET' && !mutationIsSameOrigin(request)) {
    return json({ error: 'Cross-origin mutations are not allowed.' }, 403)
  }
  const subject = request.headers.get('oai-authenticated-user-id')?.trim()
  const client = subject || request.headers.get('CF-Connecting-IP')?.trim() || 'unidentified-client'
  const isWorkspace = path.startsWith('/api/v2/workspaces/')
  const isExpensivePublic = path === '/api/v2/parcels/search'
    || path === '/api/v2/parcels/screener'
    || path === '/api/v2/parcels/at'
  const routeClass = isWorkspace ? 'workspace' : isExpensivePublic ? 'expensive' : 'public'
  const limit = isWorkspace
    ? V2_WORKSPACE_REQUESTS_PER_MINUTE
    : isExpensivePublic
      ? V2_EXPENSIVE_REQUESTS_PER_MINUTE
      : V2_PUBLIC_REQUESTS_PER_MINUTE
  const rate = takeRateLimit(v2RateEntries, `${routeClass}:${client}`, limit)
  if (!rate.allowed) {
    return json(
      { error: 'Canonical data request limit reached. Please wait before trying again.' },
      429,
      { 'Retry-After': String(rate.retryAfter), 'X-RateLimit-Limit': String(limit) },
    )
  }

  let body: Uint8Array | undefined
  if (request.method !== 'GET' && request.body) {
    try {
      body = await readBoundedRequest(request, MAX_V2_REQUEST_BYTES)
    } catch (error) {
      return json(
        { error: error instanceof Error && error.message === 'oversized-request' ? 'V2 request exceeds the 1 MB limit.' : 'Content-Length is invalid.' },
        error instanceof Error && error.message === 'oversized-request' ? 413 : 400,
      )
    }
  }

  const requestUrl = new URL(request.url)
  const upstreamUrl = new URL(`${path}${requestUrl.search}`, 'https://landlens-v2.internal')
  const headers = new Headers({ Accept: request.headers.get('Accept') ?? 'application/json' })
  const contentType = request.headers.get('Content-Type')
  if (contentType && body) headers.set('Content-Type', contentType)
  if (subject) headers.set('X-LandLens-User-Subject', subject)

  try {
    const upstream = await upstreamService.fetch(new Request(upstreamUrl, {
      method: request.method,
      headers,
      body: body ? body.buffer as ArrayBuffer : undefined,
      redirect: 'manual',
      signal: AbortSignal.timeout(30_000),
    }))
    if (upstream.status >= 300 && upstream.status < 400) {
      return json({ error: 'The V2 service returned an unexpected redirect.' }, 502)
    }
    const responseBody = await readBoundedResponseBytes(upstream, MAX_V2_RESPONSE_BYTES)
    const responseHeaders = new Headers({
      'Content-Type': upstream.headers.get('Content-Type') ?? 'application/octet-stream',
      'Cache-Control': 'private, no-store',
      'X-Content-Type-Options': 'nosniff',
    })
    const retryAfter = upstream.headers.get('Retry-After')
    if (retryAfter) responseHeaders.set('Retry-After', retryAfter)
    return new Response(responseBody, {
      status: upstream.status,
      statusText: upstream.statusText,
      headers: responseHeaders,
    })
  } catch (error) {
    const timeout = error instanceof DOMException && error.name === 'TimeoutError'
    return json({ error: timeout ? 'The V2 data service timed out.' : 'The V2 data service is unavailable.' }, timeout ? 504 : 502)
  }
}

async function dataProxy(request: Request): Promise<Response> {
  if (!['GET', 'POST'].includes(request.method)) return json({ error: 'Method not allowed.' }, 405, { Allow: 'GET, POST' })
  const client = request.headers.get('CF-Connecting-IP')?.trim() || 'unidentified-client'
  const rate = takeRateLimit(proxyRateEntries, client, PROXY_REQUESTS_PER_MINUTE)
  if (!rate.allowed) {
    return json(
      { error: 'Public data request limit reached. Please wait before screening more land.' },
      429,
      { 'Retry-After': String(rate.retryAfter), 'X-RateLimit-Limit': String(PROXY_REQUESTS_PER_MINUTE) },
    )
  }
  let target: URL
  try {
    target = approvedProviderTarget(new URL(request.url).searchParams.get('url') ?? '', request.method)
  } catch {
    return json({ error: 'Source URL is not an approved LandLens provider.' }, 400)
  }
  let body: Uint8Array | undefined
  if (request.method === 'POST') {
    if (request.headers.get('Origin') !== new URL(request.url).origin) {
      return json({ error: 'Cross-origin mutations are not allowed.' }, 403)
    }
    if (!request.headers.get('Content-Type')?.toLowerCase().startsWith('application/json')) {
      return json({ error: 'POST content type must be application/json.' }, 415)
    }
    try {
      body = await readBoundedRequest(request, MAX_PROXY_REQUEST_BYTES)
    } catch (error) {
      return json(
        { error: error instanceof Error && error.message === 'oversized-request' ? 'Proxy request body exceeds 200 KB.' : 'Content-Length is invalid.' },
        error instanceof Error && error.message === 'oversized-request' ? 413 : 400,
      )
    }
    try {
      const parsedBody = JSON.parse(new TextDecoder().decode(body)) as unknown
      if (
        !parsedBody || typeof parsedBody !== 'object' || Array.isArray(parsedBody) ||
        Object.keys(parsedBody).some((key) => key !== 'query') ||
        typeof (parsedBody as { query?: unknown }).query !== 'string' ||
        !(parsedBody as { query: string }).query.trim()
      ) throw new Error('invalid-post-body')
    } catch {
      return json({ error: 'POST body must contain only one non-empty query string.' }, 400)
    }
  }

  try {
    const upstream = await fetch(target, {
      method: request.method,
      headers: {
        Accept: 'application/json',
        ...(target.hostname === 'nominatim.openstreetmap.org'
          ? { 'User-Agent': 'LandLens/1.0 (+https://github.com/mlb07/LandLens)' }
          : {}),
        ...(request.headers.get('Accept-Language') ? { 'Accept-Language': request.headers.get('Accept-Language')! } : {}),
        ...(request.method === 'POST' ? { 'Content-Type': 'application/json' } : {}),
      },
      body: body ? body.buffer as ArrayBuffer : undefined,
      redirect: 'manual',
      signal: AbortSignal.timeout(25_000),
    })
    if (upstream.status >= 300 && upstream.status < 400) return json({ error: 'Provider redirects are not followed.' }, 502)
    const text = await readBoundedResponse(upstream)
    try {
      JSON.parse(text)
    } catch {
      return json({ error: 'Provider did not return valid JSON.' }, 502)
    }
    return new Response(text, {
      status: upstream.status,
      headers: {
        'Content-Type': 'application/json; charset=utf-8',
        'Cache-Control': request.method === 'GET' && upstream.ok ? 'private, max-age=300' : 'no-store',
        'X-Content-Type-Options': 'nosniff',
      },
    })
  } catch (error) {
    const timeout = error instanceof DOMException && error.name === 'TimeoutError'
    return json({ error: timeout ? 'Provider request timed out.' : 'Provider request failed.' }, timeout ? 504 : 502)
  }
}

// Narrow test seam for asserting the isolate-local memory bound. This is not
// a global quota: production-wide enforcement belongs in Cloudflare WAF or the
// account-level rate-limiting product, as documented in the deployment guide.
export const __rateLimitTesting = {
  maximumTrackedClients: MAX_TRACKED_PROXY_CLIENTS,
  take(entries: Map<string, ProxyRateEntry>, key: string, limit: number) {
    return takeRateLimit(entries, key, limit)
  },
  reset() {
    proxyRateEntries.clear()
    v2RateEntries.clear()
  },
  sizes() {
    return { proxy: proxyRateEntries.size, v2: v2RateEntries.size }
  },
}

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const path = new URL(request.url).pathname
    if (path === '/api/data') return dataProxy(request)
    if (path.startsWith('/api/v2/')) return v2Api(request, env, path)
    if (path === '/api/sites' || path.startsWith('/api/sites/')) return sitesApi(request, env, path)
    if (path === '/api/health') return json({ ok: true })
    return withSecurityHeaders(await env.ASSETS.fetch(request))
  },
}
