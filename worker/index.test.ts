import { afterEach, describe, expect, it, vi } from 'vitest'
import worker, { __rateLimitTesting } from './index'

function environment(assetResponse = new Response('asset')) {
  return {
    ASSETS: { fetch: vi.fn().mockResolvedValue(assetResponse) },
    DB: {},
  } as never
}

function authenticatedHeaders(extra: HeadersInit = {}): Headers {
  return new Headers({
    'oai-authenticated-user-email': 'owner@example.com',
    'oai-authenticated-user-id': 'sites-user-123',
    ...extra,
  })
}

function savedSite(id = 'site-one') {
  return {
    id,
    stateCode: 'TX',
    coordinates: { lat: 30, lng: -97 },
    inputs: {
      name: 'Site one',
      acres: '10',
      location: 'Texas',
      estimatedPrice: '',
      intendedUse: 'residential',
      legalAccess: 'unknown',
      waterPath: 'unknown',
      wastewaterPath: 'unknown',
      electricService: 'unknown',
      roadFrontage: 'unknown',
      utilitiesNearby: 'unknown',
      zoningNotes: '',
      notes: '',
    },
    analysis: {
      finalScore: null,
      rawScore: null,
      scoredWeight: 0,
      verdict: 'Unscored',
      verdictTone: 'research',
      confidence: 0,
      confidenceLabel: 'Low',
      confidencePenalty: 0,
      hardGates: [],
      gatedToManual: false,
      metrics: {},
      strengths: [],
      redFlags: [],
      unknowns: [],
      nextSteps: [],
    },
    createdAt: '2026-07-01T00:00:00.000Z',
    updatedAt: '2026-07-27T00:00:00.000Z',
  }
}

afterEach(() => {
  vi.restoreAllMocks()
  __rateLimitTesting.reset()
})

describe('production worker', () => {
  it('hard-bounds fresh isolate-local rate entries with deterministic oldest eviction', () => {
    const entries = new Map<string, { count: number; windowStartedAt: number }>()
    const maximum = __rateLimitTesting.maximumTrackedClients
    for (let index = 0; index <= maximum; index += 1) {
      __rateLimitTesting.take(entries, `client-${index}`, 10)
    }

    expect(entries.size).toBe(maximum)
    expect(entries.has('client-0')).toBe(false)
    expect(entries.has('client-1')).toBe(true)
    expect(entries.has(`client-${maximum}`)).toBe(true)
  })

  it('rejects portfolio access without the platform-authenticated user header', async () => {
    const response = await worker.fetch(new Request('https://landlens.test/api/sites'), environment())
    expect(response.status).toBe(401)
  })

  it('uses only the stable Sites user subject and ignores mutable email identity', async () => {
    const runs: string[] = []
    const db = {
      prepare: vi.fn((query: string) => {
        const statement = {
          query,
          bind: vi.fn(() => statement),
          all: vi.fn().mockResolvedValue({ success: true, results: [] }),
          run: vi.fn(async () => {
            runs.push(query)
            return { success: true, meta: { changes: 1 } }
          }),
          first: vi.fn().mockResolvedValue(null),
        }
        return statement
      }),
      batch: vi.fn(async (statements: Array<{ query: string }>) => {
        runs.push(...statements.map((statement) => statement.query))
        return statements.map(() => ({ success: true }))
      }),
    }
    const response = await worker.fetch(new Request('https://landlens.test/api/sites', {
      headers: authenticatedHeaders(),
    }), { ...environment(), DB: db } as never)
    expect(response.status).toBe(200)
    expect(runs.some((query) => query.includes('INSERT INTO saved_sites')
      && query.includes('SELECT ?, site_id'))).toBe(false)
    expect(runs.some((query) => query.includes('saved_site_owner_claims'))).toBe(false)
  })

  it('never exposes a quarantined legacy email portfolio after email reassignment', async () => {
    const digest = async (value: string) => Array.from(
      new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(value))),
      (byte) => byte.toString(16).padStart(2, '0'),
    ).join('')
    const email = 'reassigned@example.com'
    const legacy = await digest(email)
    const secondOwner = await digest('sites-user:second-user')
    const rows = new Map<string, { owner_key: string; site_id: string; payload: string; revision: number; updated_at: string }>()
    const rowKey = (owner: string, siteId: string) => `${owner}\u0000${siteId}`
    const legacySite = savedSite('legacy-private-site')
    rows.set(rowKey(legacy, legacySite.id), {
      owner_key: legacy,
      site_id: legacySite.id,
      payload: JSON.stringify(legacySite),
      revision: 1,
      updated_at: legacySite.updatedAt,
    })

    const db = {
      prepare(query: string) {
        let values: unknown[] = []
        const statement = {
          query,
          bind(...next: unknown[]) { values = next; return statement },
          values: () => values,
          async all() {
            if (query.includes('SELECT site_id, payload, revision')) {
              return {
                success: true,
                results: Array.from(rows.values()).filter((row) => row.owner_key === values[0]),
              }
            }
            return { success: true, results: [] }
          },
          async first() { return null },
          async run() { return { success: true, meta: { changes: 0 } } },
        }
        return statement
      },
      async batch(statements: Array<ReturnType<typeof db.prepare>>) {
        const results = []
        for (const statement of statements) {
          const values = statement.values().map(String)
          void values
          results.push({ success: true, meta: { changes: 1 } })
        }
        return results
      },
    }
    const env = { ...environment(), DB: db } as never
    const stableHeaders = (userId: string) => authenticatedHeaders({
      'oai-authenticated-user-id': userId,
      'oai-authenticated-user-email': email,
    })

    const reassigned = await worker.fetch(new Request('https://landlens.test/api/sites', {
      headers: stableHeaders('second-user'),
    }), env)
    expect((await reassigned.json() as { records: unknown[] }).records).toEqual([])
    expect(rows.has(rowKey(legacy, legacySite.id))).toBe(true)
    expect(rows.has(rowKey(secondOwner, legacySite.id))).toBe(false)

    const legacyOnly = await worker.fetch(new Request('https://landlens.test/api/sites', {
      headers: { 'oai-authenticated-user-email': email },
    }), env)
    expect(legacyOnly.status).toBe(401)
  })

  it('keeps the primary record intact when the atomic delete batch fails', async () => {
    const executedOutsideBatch: string[] = []
    let deletionBatch: Array<{ query: string }> = []
    const db = {
      prepare: vi.fn((query: string) => {
        const statement = {
          query,
          bind: vi.fn(() => statement),
          run: vi.fn(async () => { executedOutsideBatch.push(query); return { success: true, meta: { changes: 1 } } }),
          first: vi.fn().mockResolvedValue(null),
          all: vi.fn().mockResolvedValue({ success: true, results: [] }),
        }
        return statement
      }),
      batch: vi.fn(async (statements: Array<{ query: string }>) => {
        if (statements.some((statement) => statement.query.includes('INSERT INTO saved_site_tombstones') && statement.query.includes('SELECT ?, ?, ? FROM saved_sites'))) {
          deletionBatch = statements
          throw new Error('Injected atomic D1 batch failure')
        }
        return statements.map(() => ({ success: true }))
      }),
    }
    const request = new Request('https://landlens.test/api/sites/site-one?expectedRevision=1', {
      method: 'DELETE',
      headers: authenticatedHeaders(),
    })

    await expect(worker.fetch(request, { ...environment(), DB: db } as never)).rejects.toThrow('Injected atomic D1 batch failure')

    expect(deletionBatch).toHaveLength(2)
    expect(deletionBatch[0].query).toContain('INSERT INTO saved_site_tombstones')
    expect(deletionBatch[0].query).toContain('revision = ?')
    expect(deletionBatch.at(-1)?.query).toContain('DELETE FROM saved_sites')
    expect(executedOutsideBatch.some((query) => query.includes('DELETE FROM saved_sites'))).toBe(false)
  })

  it('pins a durable site operation to the current revision before canonical work', async () => {
    const queries: string[] = []
    const db = {
      prepare: vi.fn((query: string) => {
        queries.push(query)
        const statement = {
          bind: vi.fn(() => statement),
          run: vi.fn().mockResolvedValue({ success: true, meta: { changes: 1 } }),
          first: vi.fn().mockResolvedValue(null),
          all: vi.fn().mockResolvedValue({ success: true, results: [] }),
        }
        return statement
      }),
      batch: vi.fn(async (statements: unknown[]) => statements.map(() => ({ success: true }))),
    }
    const operationId = '11111111-1111-4111-8111-111111111111'
    const response = await worker.fetch(new Request('https://landlens.test/api/sites/site-one/operations', {
      method: 'POST',
      headers: authenticatedHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify({ operation: 'canonical-sync', operationId, expectedRevision: 3 }),
    }), { ...environment(), DB: db } as never)

    expect(response.status).toBe(201)
    expect(queries.some((query) => query.includes('INSERT INTO saved_site_operations')
      && query.includes('revision = ?'))).toBe(true)
  })

  it('renews canonical operations only while the saved revision still matches', async () => {
    const queries: string[] = []
    const operationId = '11111111-1111-4111-8111-111111111111'
    const db = {
      prepare: vi.fn((query: string) => {
        queries.push(query)
        const statement = {
          bind: vi.fn(() => statement),
          run: vi.fn().mockResolvedValue({ success: true, meta: { changes: 1 } }),
          first: vi.fn().mockResolvedValue(
            query.includes('SELECT operation_id')
              ? { operation_id: operationId, operation: 'canonical-sync', expected_revision: 3 }
              : null,
          ),
          all: vi.fn().mockResolvedValue({ success: true, results: [] }),
        }
        return statement
      }),
      batch: vi.fn(async (statements: unknown[]) => statements.map(() => ({ success: true }))),
    }
    const response = await worker.fetch(new Request('https://landlens.test/api/sites/site-one/operations', {
      method: 'POST',
      headers: authenticatedHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify({ operation: 'canonical-sync', operationId, expectedRevision: 4 }),
    }), { ...environment(), DB: db } as never)

    expect(response.status).toBe(200)
    await expect(response.json()).resolves.toMatchObject({ expectedRevision: 4 })
    expect(queries.some((query) => query.includes("operation = 'canonical-sync'")
      && query.includes('SELECT 1 FROM saved_sites')
      && query.includes('revision = ?'))).toBe(true)
  })

  it('returns an idempotent delete success after a committed response is lost', async () => {
    const boundValues: Array<{ query: string; values: unknown[] }> = []
    const db = {
      prepare: vi.fn((query: string) => {
        let values: unknown[] = []
        const statement = {
          bind: vi.fn((...next: unknown[]) => {
            values = next
            boundValues.push({ query, values })
            return statement
          }),
          run: vi.fn().mockResolvedValue({ success: true, meta: { changes: 0 } }),
          first: vi.fn().mockResolvedValue(
            query.includes('saved_site_tombstones') ? { deleted: 1 } : null,
          ),
          all: vi.fn().mockResolvedValue({ success: true, results: [] }),
        }
        return statement
      }),
      batch: vi.fn(async (statements: unknown[]) => statements.map(() => ({ success: true, meta: { changes: 0 } }))),
    }
    const response = await worker.fetch(new Request(
      'https://landlens.test/api/sites/site-one?expectedRevision=3&operationId=11111111-1111-4111-8111-111111111111',
      { method: 'DELETE', headers: authenticatedHeaders() },
    ), { ...environment(), DB: db } as never)

    expect(response.status).toBe(204)
    const leaseRead = boundValues.find(({ query }) => query.includes("operation = 'delete'"))
    expect(leaseRead?.values).toHaveLength(3)
  })

  it('rejects unapproved proxy targets', async () => {
    const response = await worker.fetch(new Request('https://landlens.test/api/data?url=https%3A%2F%2Fevil.test%2Fdata'), environment())
    expect(response.status).toBe(400)
  })

  it('rejects unrelated ArcGIS tenant mutations before making an upstream request', async () => {
    const target = encodeURIComponent(
      'https://services2.arcgis.com/0NjdXxmJp53hZWPd/arcgis/rest/services/UnrelatedSurvey/FeatureServer/0/addFeatures',
    )
    const fetchSpy = vi.spyOn(globalThis, 'fetch')
    const response = await worker.fetch(new Request(`https://landlens.test/api/data?url=${target}`, {
      method: 'POST',
      headers: authenticatedHeaders({ Origin: 'https://landlens.test', 'Content-Type': 'application/json' }),
      body: JSON.stringify({ features: [] }),
    }), environment())

    expect(response.status).toBe(400)
    expect(fetchSpy).not.toHaveBeenCalled()
  })

  it('allows the exact same-origin NRCS query POST contract', async () => {
    const upstream = vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({ Table: [] }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    }))
    const target = encodeURIComponent('https://sdmdataaccess.nrcs.usda.gov/Tabular/post.rest')
    const response = await worker.fetch(new Request(`https://landlens.test/api/data?url=${target}`, {
      method: 'POST',
      headers: { Origin: 'https://landlens.test', 'Content-Type': 'application/json' },
      body: JSON.stringify({ query: 'SELECT TOP 1 mukey FROM mapunit' }),
    }), environment())

    expect(response.status).toBe(200)
    expect(upstream).toHaveBeenCalledOnce()
  })

  it('returns an explicit unavailable response when the private V2 service is not connected', async () => {
    const response = await worker.fetch(new Request('https://landlens.test/api/v2/parcels/at?lat=29.6&lng=-95.8'), environment())
    expect(response.status).toBe(503)
    await expect(response.json()).resolves.toMatchObject({ error: expect.stringContaining('not connected') })
  })

  it('forwards only the platform identity through the private V2 tunnel', async () => {
    const upstreamFetch = vi.fn(async (request: Request) => new Response(JSON.stringify({
      path: new URL(request.url).pathname,
      subject: request.headers.get('X-LandLens-User-Subject'),
    }), { headers: { 'Content-Type': 'application/json' } }))
    const env = { ...environment(), CUSTOMER_HTTP_V2_API: { fetch: upstreamFetch } }
    const response = await worker.fetch(new Request('https://landlens.test/api/v2/workspaces/one/sites', {
      headers: authenticatedHeaders({ 'X-LandLens-User-Subject': 'spoofed-client' }),
    }), env as never)
    expect(response.status).toBe(200)
    await expect(response.json()).resolves.toEqual({
      path: '/api/v2/workspaces/one/sites',
      subject: 'sites-user-123',
    })
    expect(response.headers.get('Cache-Control')).toBe('private, no-store')
  })

  it('rejects cross-origin V2 mutations before contacting the private service', async () => {
    const upstreamFetch = vi.fn()
    const response = await worker.fetch(new Request('https://landlens.test/api/v2/workspaces/one/sites', {
      method: 'POST',
      headers: authenticatedHeaders({ Origin: 'https://evil.test', 'Content-Type': 'application/json' }),
      body: '{}',
    }), { ...environment(), CUSTOMER_HTTP_V2_API: { fetch: upstreamFetch } } as never)
    expect(response.status).toBe(403)
    expect(upstreamFetch).not.toHaveBeenCalled()
  })

  it('preserves binary vector tiles returned by the private V2 service', async () => {
    const tile = new Uint8Array([0, 255, 12, 34])
    const upstreamFetch = vi.fn().mockResolvedValue(new Response(tile, {
      headers: { 'Content-Type': 'application/vnd.mapbox-vector-tile' },
    }))
    const response = await worker.fetch(new Request('https://landlens.test/api/v2/tiles/parcels/12/100/200.mvt'), {
      ...environment(), CUSTOMER_HTTP_V2_API: { fetch: upstreamFetch },
    } as never)
    expect(response.status).toBe(200)
    expect(response.headers.get('Content-Type')).toBe('application/vnd.mapbox-vector-tile')
    expect(Array.from(new Uint8Array(await response.arrayBuffer()))).toEqual(Array.from(tile))
  })

  it('rate-limits expensive anonymous V2 queries before the private service', async () => {
    const upstreamFetch = vi.fn(async () => new Response('{"items":[]}', {
      headers: { 'Content-Type': 'application/json' },
    }))
    const env = { ...environment(), CUSTOMER_HTTP_V2_API: { fetch: upstreamFetch } }
    const request = () => new Request('https://landlens.test/api/v2/parcels/screener?state_code=TX', {
      headers: { 'CF-Connecting-IP': '198.51.100.31' },
    })
    for (let attempt = 0; attempt < 30; attempt += 1) {
      expect((await worker.fetch(request(), env as never)).status).toBe(200)
    }

    const limited = await worker.fetch(request(), env as never)

    expect(limited.status).toBe(429)
    expect(limited.headers.get('Retry-After')).toBeTruthy()
    expect(upstreamFetch).toHaveBeenCalledTimes(30)
  })

  it('rate-limits repeated public proxy requests from one client', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async () => new Response('{}', { status: 200 }))
    const target = encodeURIComponent('https://epqs.nationalmap.gov/v1/json?x=1')
    const request = () => new Request(`https://landlens.test/api/data?url=${target}`, {
      headers: { 'CF-Connecting-IP': '203.0.113.42' },
    })
    for (let attempt = 0; attempt < 120; attempt += 1) {
      expect((await worker.fetch(request(), environment())).status).toBe(200)
    }
    const limited = await worker.fetch(request(), environment())
    expect(limited.status).toBe(429)
    expect(limited.headers.get('Retry-After')).toBeTruthy()
  })

  it('uses the shared bounded limiter for both public proxy and canonical requests', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response('{}'))
    const target = encodeURIComponent('https://epqs.nationalmap.gov/v1/json?x=shared')
    const publicResponse = await worker.fetch(new Request(`https://landlens.test/api/data?url=${target}`, {
      headers: { 'CF-Connecting-IP': '203.0.113.77' },
    }), environment())
    const canonicalResponse = await worker.fetch(new Request('https://landlens.test/api/v2/parcels/screener?state_code=TX', {
      headers: { 'CF-Connecting-IP': '203.0.113.77' },
    }), { ...environment(), CUSTOMER_HTTP_V2_API: { fetch: vi.fn().mockResolvedValue(new Response('{"items":[]}')) } } as never)

    expect(publicResponse.status).toBe(200)
    expect(canonicalResponse.status).toBe(200)
    expect(__rateLimitTesting.sizes()).toEqual({ proxy: 1, v2: 1 })
  })

  it('does not follow provider redirects', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(null, { status: 302, headers: { Location: 'https://evil.test' } }))
    const target = encodeURIComponent('https://epqs.nationalmap.gov/v1/json?x=1')
    const response = await worker.fetch(new Request(`https://landlens.test/api/data?url=${target}`), environment())
    expect(response.status).toBe(502)
    expect(globalThis.fetch).toHaveBeenCalledWith(expect.any(URL), expect.objectContaining({ redirect: 'manual' }))
  })

  it('rejects a streamed proxy body once it crosses the byte limit', async () => {
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(new Uint8Array(200_001))
        controller.close()
      },
    })
    const target = encodeURIComponent('https://sdmdataaccess.nrcs.usda.gov/Tabular/post.rest')
    const request = new Request(`https://landlens.test/api/data?url=${target}`, {
      method: 'POST',
      headers: { Origin: 'https://landlens.test', 'Content-Type': 'application/json' },
      body: stream,
      duplex: 'half',
    } as RequestInit & { duplex: 'half' })
    const fetchSpy = vi.spyOn(globalThis, 'fetch')
    const response = await worker.fetch(request, environment())
    expect(response.status).toBe(413)
    expect(fetchSpy).not.toHaveBeenCalled()
  })

  it('enforces the expected revision in the atomic update statement', async () => {
    const queries: string[] = []
    const db = {
      prepare: vi.fn((query: string) => {
        queries.push(query)
        const statement = {
          bind: vi.fn(() => statement),
          all: vi.fn().mockResolvedValue({ success: true, results: [] }),
          run: vi.fn().mockResolvedValue({ success: true, meta: { changes: query.includes('UPDATE saved_sites') ? 0 : 1 } }),
          first: vi.fn().mockResolvedValue(query.includes('SELECT revision') ? { revision: 4 } : null),
        }
        return statement
      }),
      batch: vi.fn().mockResolvedValue([]),
    }
    const site = savedSite()
    const response = await worker.fetch(new Request('https://landlens.test/api/sites/site-one', {
      method: 'PUT',
      headers: authenticatedHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify({ site, expectedRevision: 3 }),
    }), { ...environment(), DB: db } as never)
    expect(response.status).toBe(409)
    await expect(response.json()).resolves.toMatchObject({ currentRevision: 4 })
    expect(queries.some((query) => query.includes('WHERE owner_key = ? AND site_id = ? AND revision = ?'))).toBe(true)
    expect(queries.some((query) => query.includes('UPDATE saved_sites') && query.includes('NOT EXISTS (SELECT 1 FROM saved_site_tombstones'))).toBe(true)
    expect(queries.some((query) => query.includes('UPDATE saved_sites')
      && query.includes("operation = 'canonical-sync'")
      && query.includes('expected_revision = ?'))).toBe(true)
  })

  it('blocks an ordinary delete while a canonical operation owns the site revision', async () => {
    const db = {
      prepare: vi.fn((query: string) => {
        const statement = {
          bind: vi.fn(() => statement),
          run: vi.fn().mockResolvedValue({ success: true, meta: { changes: 1 } }),
          first: vi.fn().mockResolvedValue(
            query.includes('FROM saved_site_operations') ? { expected_revision: 5 } : null,
          ),
          all: vi.fn().mockResolvedValue({ success: true, results: [] }),
        }
        return statement
      }),
      batch: vi.fn(),
    }
    const response = await worker.fetch(new Request(
      'https://landlens.test/api/sites/site-one?expectedRevision=5',
      { method: 'DELETE', headers: authenticatedHeaders() },
    ), { ...environment(), DB: db } as never)

    expect(response.status).toBe(409)
    // The one batch call is the idempotent schema bootstrap; no deletion
    // batch is submitted after the active-operation check fails.
    expect(db.batch).toHaveBeenCalledTimes(1)
  })

  it.each([0, 3])('prevents a PUT racing after deletion at SQL execution for expected revision %i', async (expectedRevision) => {
    let precheckCount = 0
    let writeQuery = ''
    const db = {
      prepare: vi.fn((query: string) => {
        const statement = {
          bind: vi.fn(() => statement),
          all: vi.fn().mockResolvedValue({ success: true, results: [] }),
          run: vi.fn(async () => {
            writeQuery = query
            // Simulate DELETE committing after the initial tombstone precheck
            // but before this INSERT/UPDATE statement executes. The SQL-level
            // NOT EXISTS gate makes the write affect zero rows.
            return { success: true, meta: { changes: 0 } }
          }),
          first: vi.fn(async () => {
            if (query.includes('saved_site_tombstones')) {
              precheckCount += 1
              return precheckCount === 1 ? null : { deleted: 1 }
            }
            return null
          }),
        }
        return statement
      }),
      batch: vi.fn().mockResolvedValue([]),
    }
    const site = savedSite()

    const response = await worker.fetch(new Request('https://landlens.test/api/sites/site-one', {
      method: 'PUT',
      headers: authenticatedHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify({ site, expectedRevision }),
    }), { ...environment(), DB: db } as never)

    expect(response.status).toBe(409)
    await expect(response.json()).resolves.toEqual({
      error: 'This saved site was deleted and cannot be restored by a stale session.',
      currentRevision: 0,
    })
    expect(writeQuery).toContain('NOT EXISTS (SELECT 1 FROM saved_site_tombstones')
    expect(precheckCount).toBe(2)
  })

  it('rejects malformed saved-site envelopes before D1 persistence', async () => {
    const db = {
      prepare: vi.fn(() => {
        const statement = {
          bind: vi.fn(() => statement),
          run: vi.fn().mockResolvedValue({ success: true, meta: { changes: 0 } }),
          first: vi.fn(),
          all: vi.fn(),
        }
        return statement
      }),
      batch: vi.fn().mockResolvedValue([]),
    }
    const invalid = { ...savedSite(), coordinates: { lat: 120, lng: -97 } }
    const response = await worker.fetch(new Request('https://landlens.test/api/sites/site-one', {
      method: 'PUT',
      headers: authenticatedHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify({ site: invalid, expectedRevision: 0 }),
    }), { ...environment(), DB: db } as never)
    expect(response.status).toBe(400)
    const preparedQueries = db.prepare.mock.calls.map(([query]) => query)
    expect(preparedQueries.some((query) => query.includes('VALUES (?, ?, ?, 1, 1'))).toBe(false)
  })

  it('adds security headers to asset responses', async () => {
    const env = environment(new Response('<html></html>', { headers: { 'Content-Type': 'text/html' } }))
    const response = await worker.fetch(new Request('https://landlens.test/portfolio'), env)
    expect(response.headers.get('X-Frame-Options')).toBe('DENY')
    expect(response.headers.get('Permissions-Policy')).toContain('camera=()')
  })
})
