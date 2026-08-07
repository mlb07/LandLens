import { afterEach, describe, expect, it, vi } from 'vitest'
import worker from './index'

function environment(assetResponse = new Response('asset')) {
  return {
    ASSETS: { fetch: vi.fn().mockResolvedValue(assetResponse) },
    DB: {},
  } as never
}

function authenticatedHeaders(extra: HeadersInit = {}): Headers {
  return new Headers({
    'oai-authenticated-user-email': 'owner@example.com',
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

afterEach(() => vi.restoreAllMocks())

describe('production worker', () => {
  it('rejects portfolio access without the platform-authenticated user header', async () => {
    const response = await worker.fetch(new Request('https://landlens.test/api/sites'), environment())
    expect(response.status).toBe(401)
  })

  it('rejects unapproved proxy targets', async () => {
    const response = await worker.fetch(new Request('https://landlens.test/api/data?url=https%3A%2F%2Fevil.test%2Fdata'), environment())
    expect(response.status).toBe(400)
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
    const target = encodeURIComponent('https://epqs.nationalmap.gov/v1/json')
    const request = new Request(`https://landlens.test/api/data?url=${target}`, {
      method: 'POST',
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
  })

  it('rejects malformed saved-site envelopes before D1 persistence', async () => {
    const db = {
      prepare: vi.fn(() => ({ bind: vi.fn(), run: vi.fn(), first: vi.fn(), all: vi.fn() })),
      batch: vi.fn().mockResolvedValue([]),
    }
    const invalid = { ...savedSite(), coordinates: { lat: 120, lng: -97 } }
    const response = await worker.fetch(new Request('https://landlens.test/api/sites/site-one', {
      method: 'PUT',
      headers: authenticatedHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify({ site: invalid, expectedRevision: 0 }),
    }), { ...environment(), DB: db } as never)
    expect(response.status).toBe(400)
    expect(db.prepare).not.toHaveBeenCalledWith(expect.stringContaining('INSERT INTO saved_sites'))
  })

  it('adds security headers to asset responses', async () => {
    const env = environment(new Response('<html></html>', { headers: { 'Content-Type': 'text/html' } }))
    const response = await worker.fetch(new Request('https://landlens.test/portfolio'), env)
    expect(response.headers.get('X-Frame-Options')).toBe('DENY')
    expect(response.headers.get('Permissions-Policy')).toContain('camera=()')
  })
})
