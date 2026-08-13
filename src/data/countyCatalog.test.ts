import { afterEach, describe, expect, it, vi } from 'vitest'
import { countyCatalogTesting, loadCounties } from './countyCatalog'

afterEach(() => vi.unstubAllGlobals())

describe('county catalog', () => {
  it('normalizes Census county names while keeping FIPS internal', () => {
    expect(countyCatalogTesting.parseCountyFeatures({ features: [
      { attributes: { GEOID: '48157', NAME: 'Fort Bend County' } },
      { attributes: { GEOID: '06037', NAME: 'Los Angeles County' } },
      { attributes: { GEOID: 'bad', NAME: 'Invalid County' } },
    ] }, 'TX')).toEqual([{ fips: '48157', name: 'Fort Bend County' }])
  })

  it('uses the free Census TIGERweb county directory', async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({ features: [
      { attributes: { GEOID: '06037', NAME: 'Los Angeles County' } },
    ] }), { headers: { 'Content-Type': 'application/json' } }))
    vi.stubGlobal('fetch', fetchMock)

    await expect(loadCounties('CA')).resolves.toEqual([{ fips: '06037', name: 'Los Angeles County' }])
    expect(fetchMock.mock.calls[0][0]).toContain('tigerweb.geo.census.gov')
    expect(fetchMock.mock.calls[0][0]).toContain('returnGeometry=false')
  })
})
