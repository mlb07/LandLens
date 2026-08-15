import { afterEach, describe, expect, it, vi } from 'vitest'
import { exactZipCode, fetchCountyAreaForPoint, fetchZipCountyArea, ZipAreaUnavailableError } from './zipAreaProvider'

afterEach(() => vi.unstubAllGlobals())

const countyGeometry = {
  type: 'Polygon' as const,
  coordinates: [[[-96.1, 29.25], [-95.41, 29.25], [-95.41, 29.8], [-96.1, 29.8], [-96.1, 29.25]]],
}

describe('nationwide ZIP county navigation', () => {
  it('recognizes only a ZIP-only search, including ZIP+4', () => {
    expect(exactZipCode('77441')).toBe('77441')
    expect(exactZipCode(' 00501-1234 ')).toBe('00501')
    expect(exactZipCode('29826 FM 1093 RD, Fulshear, TX 77441')).toBeUndefined()
    expect(exactZipCode('7744')).toBeUndefined()
  })

  it('resolves a ZIP centroid to the complete current Census county boundary', async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({
        type: 'FeatureCollection',
        features: [{ type: 'Feature', properties: { GEOID: '77441', CENTLAT: '+29.6954945', CENTLON: '-095.9089370' }, geometry: null }],
      }), { headers: { 'Content-Type': 'application/json' } }))
      .mockResolvedValueOnce(new Response(JSON.stringify({
        type: 'FeatureCollection',
        features: [{ type: 'Feature', properties: { GEOID: '48157', STATE: '48', COUNTY: '157', NAME: 'Fort Bend County' }, geometry: countyGeometry }],
      }), { headers: { 'Content-Type': 'application/json' } }))
    vi.stubGlobal('fetch', fetchMock)

    const result = await fetchZipCountyArea('77441')

    expect(result).toMatchObject({
      kind: 'county', zipCode: '77441', countyName: 'Fort Bend County', countyFips: '48157', stateCode: 'TX', stateName: 'Texas',
      center: { lat: 29.6954945, lng: -95.908937 }, source: 'U.S. Census Bureau TIGERweb',
    })
    expect(result.boundary.geometry).toEqual(countyGeometry)
    expect(fetchMock).toHaveBeenCalledTimes(2)
    const zctaUrl = new URL(String(fetchMock.mock.calls[0][0]))
    expect(zctaUrl.pathname).toContain('/PUMA_TAD_TAZ_UGA_ZCTA/MapServer/1/query')
    expect(zctaUrl.searchParams.get('where')).toBe("GEOID='77441'")
    expect(zctaUrl.searchParams.get('returnGeometry')).toBe('false')
    const countyUrl = new URL(String(fetchMock.mock.calls[1][0]))
    expect(countyUrl.pathname).toContain('/State_County/MapServer/1/query')
    expect(countyUrl.searchParams.get('geometry')).toBe('-95.908937,29.6954945')
    expect(countyUrl.searchParams.get('returnGeometry')).toBe('true')
  })

  it('uses a postal search point for valid mail-only ZIPs without inventing a ZIP polygon', async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({
      type: 'FeatureCollection',
      features: [{ type: 'Feature', properties: { GEOID: '36059', STATE: '36', COUNTY: '059', NAME: 'Nassau County' }, geometry: countyGeometry }],
    }), { headers: { 'Content-Type': 'application/json' } }))
    vi.stubGlobal('fetch', fetchMock)

    const result = await fetchCountyAreaForPoint('00501', { lat: 40.81, lng: -73.04 })

    expect(result).toMatchObject({ zipCode: '00501', countyName: 'Nassau County', stateCode: 'NY' })
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('recognizes Washington, D.C. as a nationwide ZIP jurisdiction', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify({
      type: 'FeatureCollection',
      features: [{ type: 'Feature', properties: { GEOID: '11001', STATE: '11', COUNTY: '001', NAME: 'District of Columbia' }, geometry: countyGeometry }],
    }), { headers: { 'Content-Type': 'application/json' } })))

    await expect(fetchCountyAreaForPoint('20001', { lat: 38.91, lng: -77.018 })).resolves.toMatchObject({
      kind: 'county', countyName: 'District of Columbia', stateCode: 'DC', stateName: 'District of Columbia',
    })
  })

  it('uses the territory boundary when Census publishes no county equivalent', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify({
      type: 'FeatureCollection', features: [],
    }), { headers: { 'Content-Type': 'application/json' } })))

    const result = await fetchCountyAreaForPoint('96799', { lat: -14.2756, lng: -170.702 })

    expect(result).toMatchObject({
      kind: 'territory', countyName: 'American Samoa', countyFips: '60', stateCode: 'AS', stateName: 'American Samoa',
    })
    expect(['Polygon', 'MultiPolygon']).toContain(result.boundary.geometry.type)
  })

  it('fails honestly when a ZIP has no Census land-area centroid', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify({
      type: 'FeatureCollection', features: [],
    }), { headers: { 'Content-Type': 'application/json' } })))

    await expect(fetchZipCountyArea('00501')).rejects.toEqual(expect.objectContaining({
      name: 'ZipAreaUnavailableError', message: expect.stringContaining('does not have a Census land area'),
    }))
  })

  it('rejects malformed county responses instead of fitting an arbitrary geometry', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify({
      type: 'FeatureCollection',
      features: [{ type: 'Feature', properties: { GEOID: '48157', STATE: '99', NAME: 'Unknown' }, geometry: countyGeometry }],
    }), { headers: { 'Content-Type': 'application/json' } })))

    await expect(fetchCountyAreaForPoint('77441', { lat: 29.69, lng: -95.9 }))
      .rejects.toBeInstanceOf(ZipAreaUnavailableError)
  })
})
