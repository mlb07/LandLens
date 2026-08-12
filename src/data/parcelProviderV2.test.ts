import { afterEach, describe, expect, it, vi } from 'vitest'
import { fetchParcelAt } from './parcelProvider'

afterEach(() => {
  vi.unstubAllEnvs()
  vi.unstubAllGlobals()
})

describe('canonical V2 parcel preference', () => {
  it('uses an ingested canonical UUID and provenance without exposing owners', async () => {
    vi.stubEnv('VITE_V2_API_URL', 'https://v2.landlens.test')
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({
      id: '8b303db2-48f1-4f8e-9ca1-369bf52b15ec',
      state_code: 'TX',
      county_fips: '48157',
      status: 'active',
      situs_address: '100 TEST ROAD, RICHMOND, TX 77406',
      gis_acres: '125.125000',
      appraisal_acres: '125.000000',
      effective_date: '2025-01-01',
      geometry: {
        type: 'MultiPolygon',
        coordinates: [[[[-95.81, 29.59], [-95.79, 29.59], [-95.79, 29.61], [-95.81, 29.61], [-95.81, 29.59]]]],
      },
      legal_description: 'TRACT 1',
      land_use_code: 'AG',
      market_value: '1500000',
      reported_owners: ['PRIVATE OWNER'],
      provenance: {
        dataset_name: '2025 FBCAD Certified Parcels',
        source_url: 'https://www.fbcad.org/gis-data/',
        artifact_checksum_sha256: 'a'.repeat(64),
        limitations: 'Screening data; not a survey.',
      },
    }), { status: 200, headers: { 'Content-Type': 'application/json' } }))
    vi.stubGlobal('fetch', fetchMock)

    const result = await fetchParcelAt({ lat: 29.60001, lng: -95.80001 }, 'TX')

    expect(result.status).toBe('found')
    if (result.status !== 'found') return
    expect(result.id).toBe('8b303db2-48f1-4f8e-9ca1-369bf52b15ec')
    expect(result.acres).toBe(125)
    expect(result.acreageKind).toBe('assessor')
    expect(result.facts?.marketValue).toBe(1_500_000)
    expect(result.facts).not.toHaveProperty('ownerName')
    expect(result.provenance?.source).toBe('2025 FBCAD Certified Parcels')
    expect(result.provenance?.coverageNote).toContain('SHA-256')
    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining('/api/v2/parcels/at?'),
      expect.objectContaining({ signal: expect.any(AbortSignal) }),
    )
  })
})
