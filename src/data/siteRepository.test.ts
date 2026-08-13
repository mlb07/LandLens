import { afterEach, describe, expect, it, vi } from 'vitest'
import { EMPTY_SITE_INPUTS, type SavedSite } from '../types/site'
import { beginCloudSiteOperation, deleteCloudSite, listCloudSites, mergeSitesByUpdatedAt, putCloudSite, SiteConflictError } from './siteRepository'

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
      ownerFingerprint: '0123456789abcdef',
      records: [{ site: saved('one', '2026-07-01T00:00:00.000Z'), revision: 3 }],
    }), { status: 200 }))
    const result = await listCloudSites()
    expect(result.ownerFingerprint).toBe('0123456789abcdef')
    expect(result.records[0].revision).toBe(3)
    expect(result.records[0].site.inputs.waterPath).toBe('unknown')
  })

  it('preserves a server-durable deletion operation for recovery on another browser', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({
      ownerFingerprint: '0123456789abcdef',
      records: [{
        site: saved('one', '2026-07-01T00:00:00.000Z'),
        revision: 3,
        operation: {
          operationId: '11111111-1111-4111-8111-111111111111',
          operation: 'delete',
          expectedRevision: 3,
        },
      }],
    }), { status: 200 }))

    const result = await listCloudSites()

    expect(result.records[0].operation).toEqual({
      operationId: '11111111-1111-4111-8111-111111111111',
      operation: 'delete',
      expectedRevision: 3,
    })
  })

  it('fails closed on malformed durable-operation metadata', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({
      ownerFingerprint: '0123456789abcdef',
      records: [{
        site: saved('one', '2026-07-01T00:00:00.000Z'),
        revision: 3,
        operation: { operationId: 'guessable', operation: 'delete', expectedRevision: 3 },
      }],
    }), { status: 200 }))

    await expect(listCloudSites()).rejects.toThrow(/invalid saved-site operation/i)
  })

  it('surfaces optimistic concurrency conflicts', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({ currentRevision: 4 }), {
      status: 409,
      headers: { 'Content-Type': 'application/json' },
    }))
    await expect(putCloudSite(saved('one', '2026-07-01T00:00:00.000Z'), 3)).rejects.toEqual(expect.any(SiteConflictError))
  })

  it('acquires a revision-pinned canonical operation before remote mutation', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({
      operationId: '11111111-1111-4111-8111-111111111111',
      expectedRevision: 3,
    }), { status: 201, headers: { 'Content-Type': 'application/json' } }))

    await beginCloudSiteOperation('one', 3, 'canonical-sync', '11111111-1111-4111-8111-111111111111')

    expect(fetchMock).toHaveBeenCalledWith('/api/sites/one/operations', expect.objectContaining({
      method: 'POST',
      body: JSON.stringify({
        operation: 'canonical-sync',
        operationId: '11111111-1111-4111-8111-111111111111',
        expectedRevision: 3,
      }),
    }))
  })

  it('passes the durable operation through checkpoint and deletion requests', async () => {
    const operationId = '11111111-1111-4111-8111-111111111111'
    const fetchMock = vi.spyOn(globalThis, 'fetch')
      .mockResolvedValueOnce(new Response(JSON.stringify({ site: saved('one', '2026-07-01T00:00:00.000Z'), revision: 4 }), { status: 200 }))
      .mockResolvedValueOnce(new Response(null, { status: 204 }))

    await putCloudSite(saved('one', '2026-07-01T00:00:00.000Z'), 3, operationId)
    await deleteCloudSite('one', 4, operationId)

    expect(JSON.parse(String(fetchMock.mock.calls[0][1]?.body))).toMatchObject({ operationId })
    expect(String(fetchMock.mock.calls[1][0])).toContain(`operationId=${operationId}`)
  })

  it('merges by id using the newest updated timestamp', () => {
    const newer = saved('same', '2026-07-02T00:00:00.000Z')
    const older = saved('same', '2026-07-01T00:00:00.000Z')
    const other = saved('other', '2026-06-30T00:00:00.000Z')
    expect(mergeSitesByUpdatedAt([newer], [older, other])).toEqual([newer, other])
  })
})
