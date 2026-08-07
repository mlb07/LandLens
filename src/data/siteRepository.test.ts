import { afterEach, describe, expect, it, vi } from 'vitest'
import { EMPTY_SITE_INPUTS, type SavedSite } from '../types/site'
import { listCloudSites, mergeSitesByUpdatedAt, putCloudSite, SiteConflictError } from './siteRepository'

function saved(id: string, updatedAt: string): SavedSite {
  return {
    id,
    stateCode: 'TX',
    coordinates: { lat: 30, lng: -97 },
    inputs: { ...EMPTY_SITE_INPUTS, name: id },
    analysis: {
      finalScore: null, rawScore: null, scoredWeight: 0, verdict: 'Unscored', verdictTone: 'research',
      confidence: 0, confidenceLabel: 'Low', confidencePenalty: 0, hardGates: [], gatedToManual: false,
      metrics: {} as never, strengths: [], redFlags: [], unknowns: [], nextSteps: [],
    },
    createdAt: '2026-01-01T00:00:00.000Z',
    updatedAt,
  }
}

afterEach(() => vi.restoreAllMocks())

describe('site repository', () => {
  it('normalizes authenticated cloud records', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({
      ownerFingerprint: 'abc123',
      records: [{ site: saved('one', '2026-07-01T00:00:00.000Z'), revision: 3 }],
    }), { status: 200 }))
    const result = await listCloudSites()
    expect(result.ownerFingerprint).toBe('abc123')
    expect(result.records[0].revision).toBe(3)
    expect(result.records[0].site.inputs.waterPath).toBe('unknown')
  })

  it('surfaces optimistic concurrency conflicts', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({ currentRevision: 4 }), {
      status: 409,
      headers: { 'Content-Type': 'application/json' },
    }))
    await expect(putCloudSite(saved('one', '2026-07-01T00:00:00.000Z'), 3)).rejects.toEqual(expect.any(SiteConflictError))
  })

  it('merges by id using the newest updated timestamp', () => {
    const newer = saved('same', '2026-07-02T00:00:00.000Z')
    const older = saved('same', '2026-07-01T00:00:00.000Z')
    const other = saved('other', '2026-06-30T00:00:00.000Z')
    expect(mergeSitesByUpdatedAt([newer], [older, other])).toEqual([newer, other])
  })
})
