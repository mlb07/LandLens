import { afterEach, describe, expect, it, vi } from 'vitest'
import { fetchCanonicalParcelById, fetchParcelAt } from './parcelProvider'

afterEach(() => {
  vi.unstubAllEnvs()
  vi.unstubAllGlobals()
})

describe('canonical V2 parcel preference', () => {
  it('hydrates the exact requested UUID without a centroid lookup fallback', async () => {
    vi.stubEnv('VITE_V2_API_URL', 'https://v2.landlens.test')
    const requestedId = '11111111-1111-4111-8111-111111111111'
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({
      id: requestedId,
      state_code: 'TX',
      county_fips: '48201',
      status: 'active',
      situs_address: 'STACKED ACCOUNT B',
      gis_acres: '10',
      geometry: { type: 'Polygon', coordinates: [[[-95.4, 29.7], [-95.39, 29.7], [-95.39, 29.71], [-95.4, 29.7]]] },
      provenance: { dataset_name: 'Canonical stacked accounts' },
    }), { headers: { 'Content-Type': 'application/json' } }))
    vi.stubGlobal('fetch', fetchMock)

    const result = await fetchCanonicalParcelById(requestedId)

    expect(result).toMatchObject({ status: 'found', id: requestedId, name: 'STACKED ACCOUNT B' })
    expect(fetchMock).toHaveBeenCalledWith(
      `https://v2.landlens.test/api/v2/parcels/${requestedId}`,
      expect.objectContaining({ credentials: 'same-origin' }),
    )
    expect(String(fetchMock.mock.calls[0][0])).not.toContain('/parcels/at')
  })

  it('fails clearly on an exact UUID miss instead of substituting a covering parcel', async () => {
    const requestedId = '11111111-1111-4111-8111-111111111111'
    const fetchMock = vi.fn().mockResolvedValue(new Response('', { status: 404 }))
    vi.stubGlobal('fetch', fetchMock)
    await expect(fetchCanonicalParcelById(requestedId)).rejects.toThrow(/No nearby parcel was substituted/i)
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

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
        artifacts: [
          {
            role: 'geometry', source_url: 'https://www.fbcad.org/gis-data/', original_filename: 'private-shapefile.zip', effective_date: '2025-01-01',
            artifact_checksum_sha256: 'a'.repeat(64), contributed_fields: ['geometry', 'gis_acres'], storage_uri: 's3://private-bucket/geometry.zip', ignored: 'never persist me',
          },
          {
            role: 'attributes', source_url: 'https://www.fbcad.org/gis-data/', original_filename: 'private-export.csv', effective_date: '2025-02-01',
            artifact_checksum_sha256: 'b'.repeat(64), contributed_fields: ['TotalValue', 'LandUse'], local_path: '/private/attributes.csv',
          },
        ],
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
    expect(result.provenance?.coverageNote).toContain(`Geometry artifact effective 2025-01-01 SHA-256: ${'a'.repeat(64)}`)
    expect(result.provenance?.coverageNote).toContain(`Attributes artifact effective 2025-02-01 SHA-256: ${'b'.repeat(64)}`)
    expect(result.provenance?.coverageNote).toContain('Contributed fields: TotalValue, LandUse')
    expect(result.provenance?.artifacts).toEqual([
      { role: 'geometry', sourceUrl: 'https://www.fbcad.org/gis-data/', effectiveDate: '2025-01-01', checksumSha256: 'a'.repeat(64), contributedFields: ['geometry', 'gis_acres'] },
      { role: 'attributes', sourceUrl: 'https://www.fbcad.org/gis-data/', effectiveDate: '2025-02-01', checksumSha256: 'b'.repeat(64), contributedFields: ['TotalValue', 'LandUse'] },
    ])
    expect(JSON.stringify(result.provenance)).not.toMatch(/storage_uri|private-bucket|local_path|private-export|ignored/)
    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining('/api/v2/parcels/at?'),
      expect.objectContaining({ signal: expect.any(AbortSignal) }),
    )
  })

  it('drops malformed artifact entries and never links internal source URIs', async () => {
    const validChecksum = 'c'.repeat(64)
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({
      id: '8b303db2-48f1-4f8e-9ca1-369bf52b15ec', state_code: 'TX', county_fips: '48157', status: 'active', effective_date: '2025-01-01',
      geometry: { type: 'Polygon', coordinates: [[[-95.81, 29.59], [-95.79, 29.59], [-95.79, 29.61], [-95.81, 29.59]]] },
      provenance: {
        dataset_name: 'Bounded lineage', source_url: 's3://private-bucket/dataset', limitations: 'x'.repeat(2_001),
        artifacts: [
          { role: 'geometry', source_url: 'http://127.0.0.1/admin', artifact_checksum_sha256: validChecksum, contributed_fields: ['geometry'] },
          { role: 'owners', source_url: 'https://public.example.gov', artifact_checksum_sha256: 'd'.repeat(64), contributed_fields: ['owner'] },
          { role: 'attributes', source_url: 'file:///private.csv', artifact_checksum_sha256: 'not-a-checksum', contributed_fields: ['TotalValue'] },
          { role: 'attributes', source_url: 'https://public.example.gov', artifact_checksum_sha256: 'e'.repeat(64), contributed_fields: Array.from({ length: 101 }, (_, index) => `field-${index}`) },
          { role: 'attributes', source_url: 'https://public.example.gov', artifact_checksum_sha256: 'f'.repeat(64), contributed_fields: ['bad\nfield'] },
          { role: 'attributes', source_url: 'https://public.example.gov', artifact_checksum_sha256: 'g'.repeat(64), contributed_fields: [] },
          { role: 'attributes', source_url: 'https://public.example.gov', artifact_checksum_sha256: 'h'.repeat(64), contributed_fields: [42] },
          { role: 'attributes', source_url: 'https://public.example.gov', artifact_checksum_sha256: 'i'.repeat(64), effective_date: '2025-02-30', contributed_fields: ['safe'] },
          ...Array.from({ length: 100 }, (_, index) => ({ role: 'attributes', source_url: 'https://public.example.gov', artifact_checksum_sha256: index.toString(16).padStart(64, '0'), contributed_fields: ['safe'] })),
        ],
      },
    }), { headers: { 'Content-Type': 'application/json' } }))
    vi.stubGlobal('fetch', fetchMock)

    const result = await fetchCanonicalParcelById('8b303db2-48f1-4f8e-9ca1-369bf52b15ec')

    expect(result.status).toBe('found')
    if (result.status !== 'found') return
    expect(result.provenance?.sourceUrl).not.toContain('s3:')
    expect(result.provenance?.coverageNote).not.toContain('x'.repeat(2_001))
    expect(result.provenance?.artifacts).toEqual([{ role: 'geometry', effectiveDate: undefined, checksumSha256: validChecksum, contributedFields: ['geometry'], sourceUrl: undefined }])
    expect(JSON.stringify(result.provenance)).not.toMatch(/127\.0\.0\.1|file:|owners|field-100/)
  })

  it('probes the same-origin private bridge when no separate API origin is configured', async () => {
    vi.stubEnv('VITE_V2_API_URL', '')
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({
      id: 'f85f79cc-c10c-47fd-9d83-d1cf12df90f2',
      state_code: 'TX',
      county_fips: '48157',
      status: 'active',
      gis_acres: '80.5',
      appraisal_acres: null,
      effective_date: '2026-01-01',
      geometry: {
        type: 'MultiPolygon',
        coordinates: [[[[-95.72, 29.52], [-95.71, 29.52], [-95.71, 29.53], [-95.72, 29.52]]]],
      },
      provenance: { dataset_name: 'Canonical test parcels' },
    }), { headers: { 'Content-Type': 'application/json' } }))
    vi.stubGlobal('fetch', fetchMock)

    const result = await fetchParcelAt({ lat: 29.52001, lng: -95.71999 }, 'TX')

    expect(result.status).toBe('found')
    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringMatching(/^\/api\/v2\/parcels\/at\?/),
      expect.objectContaining({ credentials: 'same-origin' }),
    )
  })
})
