import { isSavedSiteEnvelope } from '../src/lib/siteValidation'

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
}

interface StoredRow {
  site_id: string
  payload: string
  revision: number
}

const MAX_SITE_BYTES = 2_000_000
const MAX_PROXY_REQUEST_BYTES = 200_000
const MAX_PROXY_RESPONSE_BYTES = 8_000_000
const PROXY_REQUESTS_PER_MINUTE = 120
const PROXY_RATE_WINDOW_MS = 60_000
const MAX_TRACKED_PROXY_CLIENTS = 10_000

interface ProxyRateEntry {
  count: number
  windowStartedAt: number
}

const proxyRateEntries = new Map<string, ProxyRateEntry>()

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

const EXACT_PROVIDER_HOSTS = new Set([
  'api.census.gov',
  'arcgis.water.nv.gov',
  'arcweb1.ycpc.org',
  'coast.noaa.gov',
  'ecos.fws.gov',
  'enterprise.firstmap.delaware.gov',
  'epqs.nationalmap.gov',
  'fwspublicservices.wim.usgs.gov',
  'geocoding.geo.census.gov',
  'geodata.epa.gov',
  'geodata.hawaii.gov',
  'geogimstest.houstontx.gov',
  'gisweb.fortbendcountytx.gov',
  'gis.arkansas.gov',
  'gis.charlottenc.gov',
  'gis.colorado.gov',
  'gis.lojic.org',
  'gis.maricopa.gov',
  'gis.minnehahacounty.gov',
  'gis.miottawa.org',
  'gis.ne.gov',
  'gis.odf.oregon.gov',
  'gis2.statelands.wyo.gov',
  'gisdata.in.gov',
  'gisweb.wycokck.org',
  'hazards.fema.gov',
  'mapd.kcmo.org',
  'maps.austintexas.gov',
  'maps.bcad.org',
  'maps.brla.gov',
  'mdgeodata.md.gov',
  'mgis19.mdeq.ms.gov',
  'mycity2.houstontx.gov',
  'nhgeodata.unh.edu',
  'risegis.ri.gov',
  'sdmdataaccess.nrcs.usda.gov',
  'services.nconemap.gov',
  'services.wvgis.wvu.edu',
  'socogis.sonomacounty.ca.gov',
  'taxmaps.traviscountytx.gov',
  'tigerweb.geo.census.gov',
  'utility.arcgis.com',
  'vginmaps.vdem.virginia.gov',
])

const ARCGIS_TENANTS = new Set([
  '0NjdXxmJp53hZWPd', '2AGLxyiJoNiVHKwq', '3FL1kr7L4LvwA2Kb',
  '7HDiw78fcUiM2BWn', '99lidPhWCzftIe9K', '9GbPfrQRyZbRsXU4',
  'BkFxaEFNwHqX3tAw', 'CNPdEkvnGl65jCX8', 'EbVsqZ18sv1kVJ3k',
  'G4S1dGvn7PIgYd6Y', 'GOcSXpzwBHyk2nog', 'Gh9awoU677aKree0',
  'HESxeTbDliKKvec2', 'HND1NcQt6vgOGn1z', 'IxVN2oUE9EYLSnPE',
  'JMIoqakAkedEx0oU', 'MlJ0G8iWUyC7jAmu', 'PRoAPGnMSUqvTrzq',
  'RHvpFAMq1mKnKjvP', 'RbMX0mRVOFNTdLzd', 'XVOqAjTOJ5P6ngMu',
  'Xff0bbfp6vwIWmlU', 'YuVBSS7Y1of2Qud1', 'cJ9YHowT8TU7DUyn',
  'hGdibHYSPO59RG1h', 'jsIt88o09Q0r1j8h', 'kd9gaiUExYqUbnoq',
  'n6uYoouQZW75n5WI', 'qnjIrwR8z5Izc0ij', 'rwnOSbfKSwyTBcwN',
  'su8ic9KbA7PYVxPS', 'uXyoacYrZTPTKD3R', 'v01gqwM5QqNysAAi',
  'xOi1kZaI0eWDREZv',
])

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

async function ownerKey(request: Request): Promise<string | null> {
  const email = request.headers.get('oai-authenticated-user-email')?.trim().toLowerCase()
  if (!email) return null
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(email))
  return Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, '0')).join('')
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
  ])
}

async function sitesApi(request: Request, env: Env, path: string): Promise<Response> {
  const owner = await ownerKey(request)
  if (!owner) return json({ error: 'Authenticated workspace access is required.' }, 401)
  await ensureSchema(env.DB)

  if (path === '/api/sites' && request.method === 'GET') {
    const result = await env.DB.prepare(
      'SELECT site_id, payload, revision FROM saved_sites WHERE owner_key = ? ORDER BY updated_at DESC',
    ).bind(owner).all<StoredRow>()
    const records = (result.results ?? []).flatMap((row) => {
      try {
        return [{ site: JSON.parse(row.payload), revision: row.revision }]
      } catch {
        return []
      }
    })
    return json({ records, ownerFingerprint: owner.slice(0, 16) })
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
    let body: { site?: unknown; expectedRevision?: unknown }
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
    const revision = (expectedRevision as number) + 1
    const now = new Date().toISOString()
    const payload = JSON.stringify(body.site)
    const write = expectedRevision === 0
      ? await env.DB.prepare(
        `INSERT INTO saved_sites (owner_key, site_id, payload, format_version, revision, created_at, updated_at, stored_at)
         VALUES (?, ?, ?, 1, 1, ?, ?, ?)
         ON CONFLICT(owner_key, site_id) DO NOTHING`,
      ).bind(owner, siteId, payload, site.createdAt, site.updatedAt, now).run()
      : await env.DB.prepare(
        `UPDATE saved_sites
         SET payload = ?, format_version = 1, revision = ?, updated_at = ?, stored_at = ?
         WHERE owner_key = ? AND site_id = ? AND revision = ?`,
      ).bind(payload, revision, site.updatedAt, now, owner, siteId, expectedRevision).run()
    if (write.meta?.changes !== 1) {
      const current = await env.DB.prepare(
        'SELECT revision FROM saved_sites WHERE owner_key = ? AND site_id = ?',
      ).bind(owner, siteId).first<{ revision: number }>()
      return json({ error: 'Saved site changed in another session.', currentRevision: current?.revision ?? 0 }, 409)
    }
    return json({ site: body.site, revision })
  }

  if (request.method === 'DELETE') {
    const expectedRevision = Number(new URL(request.url).searchParams.get('expectedRevision'))
    if (!Number.isInteger(expectedRevision) || expectedRevision < 1) {
      return json({ error: 'expectedRevision query parameter is required.' }, 400)
    }
    const result = await env.DB.prepare(
      'DELETE FROM saved_sites WHERE owner_key = ? AND site_id = ? AND revision = ?',
    ).bind(owner, siteId, expectedRevision).run()
    if (result.meta?.changes !== 1) {
      const remaining = await env.DB.prepare(
        'SELECT revision FROM saved_sites WHERE owner_key = ? AND site_id = ?',
      ).bind(owner, siteId).first<{ revision: number }>()
      return json({ error: 'Saved site changed in another session.', currentRevision: remaining?.revision ?? 0 }, 409)
    }
    return new Response(null, { status: 204, headers: { 'Cache-Control': 'no-store' } })
  }

  return json({ error: 'Method not allowed.' }, 405, { Allow: 'GET, PUT, DELETE' })
}

function allowedTarget(rawUrl: string): URL {
  if (!rawUrl || rawUrl.length > 4_096) throw new Error('invalid-target')
  const target = new URL(rawUrl)
  if (target.protocol !== 'https:' || target.username || target.password || target.port) throw new Error('invalid-target')
  const host = target.hostname.toLowerCase()
  if (EXACT_PROVIDER_HOSTS.has(host)) return target
  if (/^services\d*\.arcgis\.com$/.test(host)) {
    const tenant = target.pathname.split('/').filter(Boolean)[0]
    if (tenant && ARCGIS_TENANTS.has(tenant)) return target
  }
  throw new Error('invalid-target')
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

async function dataProxy(request: Request): Promise<Response> {
  if (!['GET', 'POST'].includes(request.method)) return json({ error: 'Method not allowed.' }, 405, { Allow: 'GET, POST' })
  const now = Date.now()
  const client = request.headers.get('CF-Connecting-IP')?.trim() || 'unidentified-client'
  const previousRate = proxyRateEntries.get(client)
  const rate = !previousRate || now - previousRate.windowStartedAt >= PROXY_RATE_WINDOW_MS
    ? { count: 1, windowStartedAt: now }
    : { ...previousRate, count: previousRate.count + 1 }
  proxyRateEntries.set(client, rate)
  if (proxyRateEntries.size > MAX_TRACKED_PROXY_CLIENTS) {
    for (const [key, entry] of proxyRateEntries) {
      if (now - entry.windowStartedAt >= PROXY_RATE_WINDOW_MS) proxyRateEntries.delete(key)
      if (proxyRateEntries.size <= MAX_TRACKED_PROXY_CLIENTS) break
    }
  }
  if (rate.count > PROXY_REQUESTS_PER_MINUTE) {
    const retryAfter = Math.max(1, Math.ceil((rate.windowStartedAt + PROXY_RATE_WINDOW_MS - now) / 1000))
    return json(
      { error: 'Public data request limit reached. Please wait before screening more land.' },
      429,
      { 'Retry-After': String(retryAfter), 'X-RateLimit-Limit': String(PROXY_REQUESTS_PER_MINUTE) },
    )
  }
  let target: URL
  try {
    target = allowedTarget(new URL(request.url).searchParams.get('url') ?? '')
  } catch {
    return json({ error: 'Source URL is not an approved LandLens provider.' }, 400)
  }
  let body: Uint8Array | undefined
  if (request.method === 'POST') {
    try {
      body = await readBoundedRequest(request, MAX_PROXY_REQUEST_BYTES)
    } catch (error) {
      return json(
        { error: error instanceof Error && error.message === 'oversized-request' ? 'Proxy request body exceeds 200 KB.' : 'Content-Length is invalid.' },
        error instanceof Error && error.message === 'oversized-request' ? 413 : 400,
      )
    }
  }

  try {
    const upstream = await fetch(target, {
      method: request.method,
      headers: {
        Accept: 'application/json',
        ...(request.headers.get('Accept-Language') ? { 'Accept-Language': request.headers.get('Accept-Language')! } : {}),
        ...(request.method === 'POST' ? { 'Content-Type': request.headers.get('Content-Type') ?? 'application/json' } : {}),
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

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const path = new URL(request.url).pathname
    if (path === '/api/data') return dataProxy(request)
    if (path === '/api/sites' || path.startsWith('/api/sites/')) return sitesApi(request, env, path)
    if (path === '/api/health') return json({ ok: true })
    return withSecurityHeaders(await env.ASSETS.fetch(request))
  },
}
