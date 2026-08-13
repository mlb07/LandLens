import { afterEach, describe, expect, it, vi } from 'vitest'
import { connectAndEnrichV2Site, deleteCanonicalV2Site, parseCompleteV2Enrichment, screenV2Parcels } from './v2Api'
import { analyzeSite } from '../lib/scoring'
import { EMPTY_SITE_INPUTS, type SavedSite } from '../types/site'

const UUIDS = {
  workspace: '11111111-1111-4111-8111-111111111111',
  site: '22222222-2222-4222-8222-222222222222',
  parcelA: '33333333-3333-4333-8333-333333333333',
  parcelB: '44444444-4444-4444-8444-444444444444',
  snapshot: '55555555-5555-4555-8555-555555555555',
  job: '66666666-6666-4666-8666-666666666666',
  clientSite: '77777777-7777-4777-8777-777777777777',
}

afterEach(() => {
  vi.unstubAllEnvs()
  vi.unstubAllGlobals()
})

function response(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

function completeResponse(siteVersion = 3, parcelCount = 2) {
  return {
    job: UUIDS.job, job_id: UUIDS.job, status: 'succeeded', site_snapshot_id: UUIDS.snapshot,
    site_version: siteVersion, current_site_version: siteVersion, is_current_site_version: true, is_current_inputs: true, calculation_version: 'residential-v2.1',
    summary: { parcel_count: parcelCount, gross_gis_acres: 120, appraisal_acres: 119, ownership_count: null, is_contiguous: true, is_full_site_analysis: true, unique_constraint_acres: 20, mapped_unconstrained_acres: 100, data_completeness: 0.82 },
    metrics: [{ key: 'floodway_pct', label: 'Floodway', numeric_value: '2.5000', unit: '%', calculation_version: 'residential-v2.1' }, { key: 'district', label: 'District', text_value: 'Fort Bend ISD', calculation_version: 'residential-v2.1' }, { key: 'layers', label: 'Layers', json_value: { counted: ['floodway'] }, calculation_version: 'residential-v2.1' }], evidence: [{ fact_type: 'fema', evidence_class: 'official', source: 'FEMA', effective_date: '2025-01-01', observed_at: '2026-08-12T00:00:00Z', confidence: '0.9', fresh: true, limitation: 'Screening only' }],
    score: { profile: 'residential-greenfield', profile_version: 1, overall_score: '74.000', confidence: '0.8', recommendation: 'advance', components: [{ key: 'physical_constraints', score: '71.000', weight: '0.3', explanation: 'Complete-site union.' }], red_flags: [{ message: 'Mapped floodway' }], open_questions: [{ question: 'Confirm legal access' }] },
  }
}

function savedAssembly(): SavedSite {
  const coordinates = { lat: 29.6, lng: -95.8 }
  const inputs = { ...EMPTY_SITE_INPUTS, name: 'Assembly', acres: '120' }
  return { id: UUIDS.clientSite, stateCode: 'TX', coordinates, inputs, analysis: analyzeSite(coordinates, inputs), parcels: [{ id: UUIDS.parcelA }, { id: UUIDS.parcelB }], createdAt: '2026-08-12T00:00:00Z', updatedAt: '2026-08-12T00:00:00Z' }
}

describe('V2 API contract', () => {
  it('deletes only the explicitly linked canonical workspace site', async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(null, { status: 204 }))
    vi.stubGlobal('fetch', fetchMock)
    await deleteCanonicalV2Site(
      { workspaceId: UUIDS.workspace, siteId: UUIDS.site, siteVersion: 3 },
      UUIDS.clientSite,
    )
    expect(fetchMock).toHaveBeenLastCalledWith(
      `/api/v2/workspaces/${UUIDS.workspace}/sites/${UUIDS.site}?expected_client_site_id=${UUIDS.clientSite}`,
      expect.objectContaining({ method: 'DELETE', credentials: 'same-origin' }),
    )
  })

  it('rejects failed canonical deletion so callers retain local and D1 data', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(response({ detail: 'Forbidden' }, 403)))
    await expect(deleteCanonicalV2Site(
      { workspaceId: UUIDS.workspace, siteId: UUIDS.site, siteVersion: 3 },
      UUIDS.clientSite,
    )).rejects.toThrow(/cannot access/i)
  })

  it('does not hide a backend rejection for a mismatched stable client identity', async () => {
    const fetchMock = vi.fn().mockResolvedValue(response({ detail: 'Canonical site identity does not match the expected client_site_id' }, 409))
    vi.stubGlobal('fetch', fetchMock)

    await expect(deleteCanonicalV2Site(
      { workspaceId: UUIDS.workspace, siteId: UUIDS.site, siteVersion: 3 },
      UUIDS.clientSite,
    )).rejects.toThrow(/identity does not match/i)
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(fetchMock.mock.calls[0][1]?.method).toBe('DELETE')
  })

  it('accepts only a genuine full-site response and normalizes 0–1 confidence', () => {
    const raw = completeResponse() as ReturnType<typeof completeResponse> & { unused_manifest?: unknown }
    raw.unused_manifest = { record_ids: Array.from({ length: 10_000 }, (_, index) => `record-${index}`) }
    Object.assign(raw.metrics[0], { source_record_ids: Array(10_000).fill('unused') })
    Object.assign(raw.evidence[0], { source_record_ids: Array(10_000).fill('unused') })
    Object.assign(raw.score.components[0], { internal_manifest: { unused: true } })
    const parsed = parseCompleteV2Enrichment(raw, 2, 3)
    expect(parsed.complete?.summary.dataCompleteness).toBe(82)
    expect(parsed.complete?.summary.isFullSiteAnalysis).toBe(true)
    expect(parsed.complete).toMatchObject({ siteVersion: 3, intendedUse: 'residential' })
    expect(parsed.complete?.score.confidence).toBe(80)
    expect(parsed.complete?.score.profileKey).toBe('residential-greenfield')
    expect(parsed.complete?.score.redFlags).toEqual(['Mapped floodway'])
    expect(parsed.complete?.score.openQuestions).toEqual(['Confirm legal access'])
    expect(parsed.complete?.score.components[0]).toMatchObject({ score: 71, weight: 30 })
    expect(parsed.complete?.metrics[0]).toMatchObject({ value: 2.5, effectiveDate: null })
    expect(parsed.complete?.metrics[1]).toMatchObject({ value: 'Fort Bend ISD' })
    expect(parsed.complete?.metrics[2]).toMatchObject({ value: { counted: ['floodway'] } })
    expect(parsed.complete?.evidence[0]).toMatchObject({ key: 'fema', evidenceClass: 'official', effectiveDate: '2025-01-01', observedAt: '2026-08-12T00:00:00Z', confidence: 90, fresh: true })
    expect(parsed.complete?.metrics[0]).not.toHaveProperty('source_record_ids')
    expect(parsed.complete?.evidence[0]).not.toHaveProperty('source_record_ids')
    expect(parsed.complete?.score.components[0]).not.toHaveProperty('internal_manifest')

    expect(parseCompleteV2Enrichment({ ...completeResponse(), summary: { ...completeResponse().summary, parcel_count: 1 } }, 2, 3).complete).toBeUndefined()
    expect(parseCompleteV2Enrichment({ ...completeResponse(), summary: { ...completeResponse().summary, is_full_site_analysis: false } }, 2, 3).complete).toBeUndefined()
    const missingFullSite = completeResponse()
    delete (missingFullSite.summary as Partial<typeof missingFullSite.summary>).is_full_site_analysis
    expect(parseCompleteV2Enrichment(missingFullSite, 2, 3).complete).toBeUndefined()
    expect(parseCompleteV2Enrichment({ ...completeResponse(), score: null }, 2, 3).complete).toBeUndefined()
    expect(parseCompleteV2Enrichment(completeResponse(2), 2, 3)).toMatchObject({ siteVersion: 2 })
    expect(parseCompleteV2Enrichment(completeResponse(2), 2, 3).complete).toBeUndefined()
    expect(parseCompleteV2Enrichment({ ...completeResponse(), is_current_site_version: false }, 2, 3).complete).toBeUndefined()
    expect(parseCompleteV2Enrichment({ ...completeResponse(), is_current_inputs: false }, 2, 3).complete).toBeUndefined()
  })

  it('sends all defensible screener filters and normalizes nested results', async () => {
    vi.stubEnv('VITE_V2_API_URL', 'https://v2.example.test')
    const fetchMock = vi.fn().mockResolvedValue(response({ items: [{ parcel: { id: UUIDS.parcelA, state_code: 'TX', county_fips: '48157', primary_identifier: { identifier: 'R123' }, gis_acres: '100.000', centroid: { type: 'Point', coordinates: [-95.8, 29.6] } }, mapped_unconstrained_acres: '85.000', unique_constraint_percent: '15.000', data_completeness: '0.9', precomputed_at: '2026-08-12T00:00:00Z', metrics: [{ key: 'mapped_unconstrained_acres', label: 'Mapped unconstrained acres', unit: 'acres', numeric_value: '85.000', text_value: null, json_value: null, calculation_version: 'residential-v2.1', computed_at: '2026-08-12T00:00:00Z', effective_date: '2025-01-01', freshness: 'current', limitation: 'Mapped screening result' }, { key: 'school_district', label: 'School district', numeric_value: null, text_value: 'Fort Bend ISD', json_value: null, calculation_version: 'residential-v2.1', computed_at: '2026-08-12T00:00:00Z', freshness: 'unknown' }, { key: 'mud_context', label: 'MUD context', numeric_value: null, text_value: null, json_value: { status: 'inside' }, calculation_version: 'residential-v2.1', computed_at: '2026-08-12T00:00:00Z', freshness: 'current' }] }], total: 1, limit: 50, offset: 0 }))
    vi.stubGlobal('fetch', fetchMock)
    const result = await screenV2Parcels({ stateCode: 'TX', countyFips: '48157', minAcres: 50, maxAcres: 500, maxFloodwayPct: 5, maxFloodplainPct: 20, maxWetlandsPct: 10, maxHighSlopePct: 8, maxArterialDistanceMiles: 3, schoolDistrict: 'Fort Bend ISD', mudStatus: 'inside', ccnStatus: 'inside', likelyUnimproved: true, minCompleteness: 75 })
    const url = String(fetchMock.mock.calls[0][0])
    expect(url).toContain('max_floodway_pct=5')
    expect(url).toContain('max_arterial_distance_miles=3')
    expect(url).toContain('school_district=Fort+Bend+ISD')
    expect(url).toContain('likely_unimproved=true')
    expect(url).toContain('min_completeness=0.75')
    expect(result.items[0].dataCompleteness).toBe(90)
    expect(result.items[0].centroid).toEqual({ lat: 29.6, lng: -95.8 })
    expect(result.items[0].precomputedAt).toBe('2026-08-12T00:00:00Z')
    expect(result.items[0].provenance[0].effectiveDate).toBeUndefined()
    expect(result.items[0].metrics).toEqual(expect.arrayContaining([
      expect.objectContaining({ key: 'mapped_unconstrained_acres', value: 85, unit: 'acres', effectiveDate: '2025-01-01', freshness: 'current' }),
      expect.objectContaining({ key: 'school_district', value: 'Fort Bend ISD', freshness: 'unknown' }),
      expect.objectContaining({ key: 'mud_context', value: '{"status":"inside"}' }),
    ]))
  })

  it('drops malformed canonical screener rows and bounds pagination metadata', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(response({
      items: [
        { parcel: { id: 'not-a-uuid', state_code: 'TX', county_fips: '48157' }, data_completeness: 0.8 },
        { parcel: { id: UUIDS.parcelA, state_code: 'Texas', county_fips: '48157' }, data_completeness: 0.8 },
        { parcel: { id: UUIDS.parcelA, state_code: 'TX', county_fips: 'bad' }, data_completeness: 0.8 },
        { parcel: { id: UUIDS.parcelA, state_code: 'TX', county_fips: '48157', centroid: { type: 'Point', coordinates: [-95, 999] } }, data_completeness: 0.8 },
        { parcel: { id: UUIDS.parcelA, state_code: 'TX', county_fips: '48157', gis_acres: -1 }, data_completeness: 0.8 },
        { parcel: { id: UUIDS.parcelA, state_code: 'TX', county_fips: '48157' }, data_completeness: 80 },
      ], total: -2, limit: 500, offset: 1.5,
    })))
    const result = await screenV2Parcels({ stateCode: 'TX', countyFips: '48157', limit: 50, offset: 0 })
    expect(result).toMatchObject({ items: [], total: 0, limit: 50, offset: 0 })
  })

  it('treats zero completeness as no restriction so unknown evidence stays visible', async () => {
    vi.stubEnv('VITE_V2_API_URL', 'https://v2.example.test')
    const fetchMock = vi.fn().mockResolvedValue(response({
      items: [{
        parcel: {
          id: UUIDS.parcelA,
          state_code: 'TX',
          county_fips: '48157',
          gis_acres: '75',
        },
        data_completeness: null,
        metrics: [],
      }],
      total: 1,
      limit: 50,
      offset: 0,
    }))
    vi.stubGlobal('fetch', fetchMock)

    const result = await screenV2Parcels({
      stateCode: 'TX',
      countyFips: '48157',
      minCompleteness: 0,
      limit: 50,
      offset: 0,
    })

    expect(String(fetchMock.mock.calls[0][0])).not.toContain('min_completeness')
    expect(result.items[0]).toMatchObject({ dataCompleteness: 0, gisAcres: 75 })
  })

  it('creates, persists progress, connects both UUID parcels, then enriches', async () => {
    vi.stubEnv('VITE_V2_WORKSPACE_ID', UUIDS.workspace)
    let version = 1
    let members: string[] = []
    let conflictReturned = false
    const siteRead = () => ({ id: UUIDS.site, workspace_id: UUIDS.workspace, client_site_id: UUIDS.clientSite, name: 'Assembly', intended_use: 'residential', version, parcels: members.map((parcel_id, inclusion_order) => ({ parcel_id, inclusion_order })) })
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url.endsWith(`/workspaces/${UUIDS.workspace}/sites`) && init?.method === 'POST') return response(siteRead(), 201)
      if (url.includes('/parcels/') && init?.method === 'PUT') {
        if (!conflictReturned) { conflictReturned = true; return response({ detail: 'Version conflict' }, 409) }
        members = [...members, url.split('/').at(-1)!]; version += 1; return response(siteRead())
      }
      if (url.endsWith(`/sites/${UUIDS.site}`)) return response(siteRead())
      if (url.endsWith('/enrich') && init?.method === 'POST') return response(completeResponse(version), 201)
      return response({ detail: 'Unexpected' }, 500)
    })
    vi.stubGlobal('fetch', fetchMock)
    const progress = vi.fn()
    const { binding, attempt } = await connectAndEnrichV2Site(savedAssembly(), progress)
    expect(binding.siteVersion).toBe(3)
    expect(binding.connectedParcelIds).toEqual([UUIDS.parcelA, UUIDS.parcelB])
    expect(attempt.complete?.score.recommendation).toBe('advance')
    const createBody = JSON.parse(String(fetchMock.mock.calls.find(([url, init]) => String(url).endsWith(`/workspaces/${UUIDS.workspace}/sites`) && init?.method === 'POST')?.[1]?.body))
    expect(createBody.client_site_id).toBe(UUIDS.clientSite)
    expect(progress).toHaveBeenCalled()
    expect(fetchMock.mock.calls.filter(([, init]) => init?.method === 'PUT')).toHaveLength(3)
    expect(fetchMock.mock.calls.some(([url, init]) => String(url).endsWith('/enrich') && init?.method === 'POST')).toBe(true)
    expect(fetchMock.mock.calls.some(([url]) => String(url).endsWith('/enrichment/latest'))).toBe(false)
  })

  it('connects one canonical membership when provenance changes duplicate the same UUID', async () => {
    vi.stubEnv('VITE_V2_WORKSPACE_ID', UUIDS.workspace)
    const site = savedAssembly()
    site.parcels = [
      { id: UUIDS.parcelA, provenance: { source: 'Old canonical dataset label', sourceUrl: 'https://example.test/old' } },
      { id: UUIDS.parcelA.toUpperCase(), provenance: { source: 'Renamed canonical dataset', sourceUrl: 'https://example.test/new' } },
    ]
    let version = 1
    let members: string[] = []
    const siteRead = () => ({ id: UUIDS.site, workspace_id: UUIDS.workspace, client_site_id: UUIDS.clientSite, name: 'Assembly', intended_use: 'residential', version, parcels: members.map((parcel_id, inclusion_order) => ({ parcel_id, inclusion_order })) })
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url.endsWith(`/workspaces/${UUIDS.workspace}/sites`) && init?.method === 'POST') return response(siteRead(), 201)
      if (url.includes('/parcels/') && init?.method === 'PUT') {
        members = [url.split('/').at(-1)!]
        version += 1
        return response(siteRead())
      }
      if (url.endsWith(`/sites/${UUIDS.site}`)) return response(siteRead())
      if (url.endsWith('/enrich')) return response(completeResponse(version, 1), 201)
      return response({ detail: 'Unexpected request' }, 500)
    })
    vi.stubGlobal('fetch', fetchMock)

    const result = await connectAndEnrichV2Site(site, vi.fn())

    expect(result.binding.connectedParcelIds).toEqual([UUIDS.parcelA])
    expect(result.attempt.complete?.summary.parcelCount).toBe(1)
    expect(fetchMock.mock.calls.filter(([, init]) => init?.method === 'PUT')).toHaveLength(1)
  })

  it('retries an ambiguous create with the identical stable client_site_id and resumes the existing site', async () => {
    vi.stubEnv('VITE_V2_WORKSPACE_ID', UUIDS.workspace)
    let createCalls = 0
    let version = 1
    let members: string[] = []
    const createBodies: string[] = []
    const siteRead = () => ({ id: UUIDS.site, workspace_id: UUIDS.workspace, client_site_id: UUIDS.clientSite, name: 'Assembly', intended_use: 'residential', version, parcels: members.map((parcel_id, inclusion_order) => ({ parcel_id, inclusion_order })) })
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url.endsWith(`/workspaces/${UUIDS.workspace}/sites`) && init?.method === 'POST') {
        createCalls += 1
        createBodies.push(String(init.body))
        if (createCalls === 1) throw new Error('Connection closed after the canonical commit')
        return response(siteRead(), 201)
      }
      if (url.includes('/parcels/') && init?.method === 'PUT') {
        members = [...members, url.split('/').at(-1)!]
        version += 1
        return response(siteRead())
      }
      if (url.endsWith(`/sites/${UUIDS.site}`)) return response(siteRead())
      if (url.endsWith('/enrich') && init?.method === 'POST') return response(completeResponse(version), 201)
      return response({ detail: 'Unexpected' }, 500)
    })
    vi.stubGlobal('fetch', fetchMock)

    await expect(connectAndEnrichV2Site(savedAssembly(), vi.fn())).rejects.toThrow('after the canonical commit')
    const retried = await connectAndEnrichV2Site(savedAssembly(), vi.fn())

    expect(createBodies).toHaveLength(2)
    expect(createBodies[1]).toBe(createBodies[0])
    expect(JSON.parse(createBodies[0])).toMatchObject({ client_site_id: UUIDS.clientSite, name: 'Assembly', intended_use: 'residential' })
    expect(retried.binding).toMatchObject({ siteId: UUIDS.site, siteVersion: 3, connectedParcelIds: [UUIDS.parcelA, UUIDS.parcelB] })
    expect(retried.attempt.complete?.siteSnapshotId).toBe(UUIDS.snapshot)
  })

  it('derives the same RFC UUID idempotency key for a legacy non-UUID saved site id', async () => {
    vi.stubEnv('VITE_V2_WORKSPACE_ID', UUIDS.workspace)
    const legacy = savedAssembly()
    legacy.id = 'imported-site-1998'
    const bodies: Array<Record<string, unknown>> = []
    vi.stubGlobal('fetch', vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      bodies.push(JSON.parse(String(init?.body)))
      throw new Error('Ambiguous connection loss')
    }))

    await expect(connectAndEnrichV2Site(legacy, vi.fn())).rejects.toThrow('Ambiguous')
    await expect(connectAndEnrichV2Site(legacy, vi.fn())).rejects.toThrow('Ambiguous')

    expect(bodies[1]).toEqual(bodies[0])
    expect(bodies[0].client_site_id).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-8[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/)
    expect(bodies[0].client_site_id).not.toBe(legacy.id)
  })

  it('stops safely when a client_site_id is already bound to a different create payload', async () => {
    vi.stubEnv('VITE_V2_WORKSPACE_ID', UUIDS.workspace)
    const progress = vi.fn()
    const fetchMock = vi.fn().mockResolvedValue(response({ detail: 'client_site_id is already bound to a different site payload' }, 409))
    vi.stubGlobal('fetch', fetchMock)

    await expect(connectAndEnrichV2Site(savedAssembly(), progress)).rejects.toThrow('client_site_id is already bound')
    expect(progress).not.toHaveBeenCalled()
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('does not mutate an existing binding whose client_site_id belongs to another save', async () => {
    const site = savedAssembly()
    site.v2Binding = {
      workspaceId: UUIDS.workspace,
      siteId: UUIDS.site,
      siteVersion: 3,
      connectedParcelIds: [UUIDS.parcelA, UUIDS.parcelB],
    }
    const fetchMock = vi.fn().mockResolvedValue(response({
      id: UUIDS.site,
      workspace_id: UUIDS.workspace,
      client_site_id: UUIDS.parcelA,
      name: 'Other canonical site',
      intended_use: 'commercial',
      version: 3,
      parcels: [{ parcel_id: UUIDS.parcelA, inclusion_order: 0 }],
    }))
    vi.stubGlobal('fetch', fetchMock)

    await expect(connectAndEnrichV2Site(site, vi.fn())).rejects.toThrow(/identity does not match/i)
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(fetchMock.mock.calls.some(([, init]) => ['PATCH', 'PUT', 'DELETE', 'POST'].includes(String(init?.method)))).toBe(false)
  })

  it('refuses to create a partial canonical site for legacy parcel IDs', async () => {
    vi.stubEnv('VITE_V2_WORKSPACE_ID', UUIDS.workspace)
    const site = savedAssembly()
    site.parcels![1].id = 'legacy-county-id'
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)
    await expect(connectAndEnrichV2Site(site, vi.fn())).rejects.toThrow('legacy source ID')
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('does not downgrade a verified binding when a same-count response analyzed an older version', async () => {
    const site = savedAssembly()
    site.v2Binding = { workspaceId: UUIDS.workspace, siteId: UUIDS.site, siteVersion: 3, connectedParcelIds: [UUIDS.parcelA, UUIDS.parcelB] }
    const siteRead = { id: UUIDS.site, workspace_id: UUIDS.workspace, client_site_id: UUIDS.clientSite, name: 'Assembly', intended_use: 'residential', version: 3, parcels: [{ parcel_id: UUIDS.parcelA, inclusion_order: 0 }, { parcel_id: UUIDS.parcelB, inclusion_order: 1 }] }
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url.endsWith(`/sites/${UUIDS.site}`)) return response(siteRead)
      if (url.endsWith('/enrich') && init?.method === 'POST') return response(completeResponse(2), 201)
      return response({ detail: 'Unexpected' }, 500)
    }))
    const result = await connectAndEnrichV2Site(site, vi.fn())
    expect(result.binding.siteVersion).toBe(3)
    expect(result.attempt.complete).toBeUndefined()
    expect(result.attempt.message).toContain('version 2')
  })

  it('synchronizes linked name and intended use with one conflict retry before enrichment', async () => {
    const site = savedAssembly()
    site.inputs.name = 'Renamed residential site'
    site.v2Binding = { workspaceId: UUIDS.workspace, siteId: UUIDS.site, siteVersion: 3, connectedParcelIds: [UUIDS.parcelA, UUIDS.parcelB] }
    let version = 3
    let name = 'Old canonical name'
    let intendedUse = 'commercial'
    let conflicted = false
    const siteRead = () => ({ id: UUIDS.site, workspace_id: UUIDS.workspace, client_site_id: UUIDS.clientSite, name, intended_use: intendedUse, version, parcels: [{ parcel_id: UUIDS.parcelA, inclusion_order: 0 }, { parcel_id: UUIDS.parcelB, inclusion_order: 1 }] })
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url.endsWith(`/sites/${UUIDS.site}`) && init?.method === 'PATCH') {
        if (!conflicted) { conflicted = true; version = 4; return response({ detail: 'Version conflict' }, 409) }
        const body = JSON.parse(String(init.body))
        expect(body).toEqual({ name: 'Renamed residential site', intended_use: 'residential', expected_version: 4 })
        name = body.name; intendedUse = body.intended_use; version = 5
        return response(siteRead())
      }
      if (url.endsWith(`/sites/${UUIDS.site}`)) return response(siteRead())
      if (url.endsWith('/enrich') && init?.method === 'POST') return response(completeResponse(version), 201)
      return response({ detail: 'Unexpected' }, 500)
    })
    vi.stubGlobal('fetch', fetchMock)
    const result = await connectAndEnrichV2Site(site, vi.fn())
    expect(fetchMock.mock.calls.filter(([, init]) => init?.method === 'PATCH')).toHaveLength(2)
    expect(result.binding.siteVersion).toBe(5)
    expect(result.attempt.complete?.siteVersion).toBe(5)
  })

  it('synchronizes a linked move away from residential but does not request a residential score', async () => {
    const site = savedAssembly()
    site.inputs.name = 'Industrial candidate'
    site.inputs.intendedUse = 'industrial'
    site.v2Binding = { workspaceId: UUIDS.workspace, siteId: UUIDS.site, siteVersion: 3, connectedParcelIds: [UUIDS.parcelA, UUIDS.parcelB] }
    let version = 3
    let name = 'Assembly'
    let intendedUse = 'residential'
    const siteRead = () => ({ id: UUIDS.site, workspace_id: UUIDS.workspace, client_site_id: UUIDS.clientSite, name, intended_use: intendedUse, version, parcels: [{ parcel_id: UUIDS.parcelA, inclusion_order: 0 }, { parcel_id: UUIDS.parcelB, inclusion_order: 1 }] })
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url.endsWith(`/sites/${UUIDS.site}`) && init?.method === 'PATCH') {
        const body = JSON.parse(String(init.body)); name = body.name; intendedUse = body.intended_use; version += 1
        return response(siteRead())
      }
      if (url.endsWith(`/sites/${UUIDS.site}`)) return response(siteRead())
      return response({ detail: 'Unexpected score request' }, 500)
    })
    vi.stubGlobal('fetch', fetchMock)
    const progress = vi.fn()
    await expect(connectAndEnrichV2Site(site, progress)).rejects.toThrow('details were synchronized')
    expect(progress).toHaveBeenCalledWith(expect.objectContaining({ binding: expect.objectContaining({ siteVersion: 4 }) }))
    expect(fetchMock.mock.calls.some(([url]) => String(url).endsWith('/enrich'))).toBe(false)
  })

  it('connects and enriches a single canonical parcel site', async () => {
    vi.stubEnv('VITE_V2_WORKSPACE_ID', UUIDS.workspace)
    const site = savedAssembly()
    site.parcels = [{ id: UUIDS.parcelA }]
    let version = 1
    let connected = false
    const siteRead = () => ({ id: UUIDS.site, workspace_id: UUIDS.workspace, client_site_id: UUIDS.clientSite, name: 'Assembly', intended_use: 'residential', version, parcels: connected ? [{ parcel_id: UUIDS.parcelA, inclusion_order: 0 }] : [] })
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url.endsWith(`/workspaces/${UUIDS.workspace}/sites`) && init?.method === 'POST') return response(siteRead(), 201)
      if (url.includes('/parcels/') && init?.method === 'PUT') { connected = true; version += 1; return response(siteRead()) }
      if (url.endsWith(`/sites/${UUIDS.site}`)) return response(siteRead())
      if (url.endsWith('/enrich')) return response(completeResponse(version, 1), 201)
      return response({ detail: 'Unexpected' }, 500)
    }))
    const result = await connectAndEnrichV2Site(site, vi.fn())
    expect(result.binding.connectedParcelIds).toEqual([UUIDS.parcelA])
    expect(result.attempt.complete?.summary.parcelCount).toBe(1)
  })

  it('repins stale parcel snapshots and persists the bumped version before enrichment', async () => {
    const site = savedAssembly()
    site.v2Binding = { workspaceId: UUIDS.workspace, siteId: UUIDS.site, siteVersion: 3, connectedParcelIds: [UUIDS.parcelA, UUIDS.parcelB] }
    let version = 3
    let stale = true
    const siteRead = () => ({
      id: UUIDS.site,
      workspace_id: UUIDS.workspace,
      client_site_id: UUIDS.clientSite,
      name: 'Assembly',
      intended_use: 'residential',
      version,
      parcels: [{ parcel_id: UUIDS.parcelA, inclusion_order: 0 }, { parcel_id: UUIDS.parcelB, inclusion_order: 1 }],
      has_stale_parcel_snapshots: stale,
      stale_parcel_ids: stale ? [UUIDS.parcelB] : [],
    })
    const progress = vi.fn()
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url.endsWith('/parcels/refresh-current')) {
        expect(init?.method).toBe('POST')
        expect(JSON.parse(String(init?.body))).toEqual({ expected_site_version: 3 })
        stale = false
        version = 4
        return response(siteRead())
      }
      if (url.endsWith('/enrich')) {
        expect(JSON.parse(String(init?.body))).toMatchObject({ expected_site_version: 4 })
        return response(completeResponse(4), 201)
      }
      if (url.endsWith(`/sites/${UUIDS.site}`)) return response(siteRead())
      return response({ detail: 'Unexpected request' }, 500)
    })
    vi.stubGlobal('fetch', fetchMock)

    const result = await connectAndEnrichV2Site(site, progress)

    expect(result.binding.siteVersion).toBe(4)
    expect(result.attempt.complete?.siteVersion).toBe(4)
    expect(progress).toHaveBeenCalledWith(expect.objectContaining({
      binding: expect.objectContaining({ siteVersion: 4 }),
      message: expect.stringContaining('snapshots refreshed'),
    }))
    expect(fetchMock.mock.calls.findIndex(([url]) => String(url).endsWith('/parcels/refresh-current')))
      .toBeLessThan(fetchMock.mock.calls.findIndex(([url]) => String(url).endsWith('/enrich')))
  })

  it('refuses the residential profile for a non-residential site before network access', async () => {
    vi.stubEnv('VITE_V2_WORKSPACE_ID', UUIDS.workspace)
    const site = savedAssembly()
    site.inputs.intendedUse = 'industrial'
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)
    await expect(connectAndEnrichV2Site(site, vi.fn())).rejects.toThrow('supports residential sites only')
    expect(fetchMock).not.toHaveBeenCalled()
  })
})
