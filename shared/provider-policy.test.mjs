import { describe, expect, it } from 'vitest'
import { approvedProviderTarget, providerPolicyTesting } from './provider-policy.mjs'

describe('outbound public-provider policy', () => {
  it('allows exact registered ArcGIS query and identify operations', () => {
    expect(approvedProviderTarget(
      'https://services2.arcgis.com/0NjdXxmJp53hZWPd/arcgis/rest/services/ParcelDataService_2_view/FeatureServer/0/query?f=json',
      'GET',
    ).pathname).toMatch(/\/query$/)
    expect(approvedProviderTarget(
      'https://maps.austintexas.gov/arcgis/rest/services/Shared/Zoning_2/MapServer/identify?f=json',
      'GET',
    ).pathname).toMatch(/\/identify$/)
    expect(approvedProviderTarget(
      'https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/State_County/MapServer/1/query?where=STATE%3D%2748%27&f=json',
      'GET',
    ).pathname).toMatch(/\/query$/)
  })

  it('rejects unrelated editable services and every ArcGIS write operation', () => {
    expect(() => approvedProviderTarget(
      'https://services2.arcgis.com/0NjdXxmJp53hZWPd/arcgis/rest/services/UnrelatedSurvey/FeatureServer/0/addFeatures',
      'POST',
    )).toThrow('invalid-target')
    expect(() => approvedProviderTarget(
      'https://services2.arcgis.com/0NjdXxmJp53hZWPd/arcgis/rest/services/ParcelDataService_2_view/FeatureServer/0/addFeatures',
      'GET',
    )).toThrow('invalid-target')
    expect(() => approvedProviderTarget(
      'https://services2.arcgis.com/0NjdXxmJp53hZWPd/arcgis/rest/services/ParcelDataService_2_view/FeatureServer/0/query',
      'POST',
    )).toThrow('invalid-target')
  })

  it('allows only the reviewed NRCS JSON POST endpoint', () => {
    expect(approvedProviderTarget('https://sdmdataaccess.nrcs.usda.gov/Tabular/post.rest', 'POST').hostname)
      .toBe('sdmdataaccess.nrcs.usda.gov')
    expect(() => approvedProviderTarget('https://sdmdataaccess.nrcs.usda.gov/Tabular/post.rest/other', 'POST'))
      .toThrow('invalid-target')
  })

  it('rejects credentials, ports, fragments, encoded separators, and non-HTTPS targets', () => {
    for (const target of [
      'http://epqs.nationalmap.gov/v1/json',
      'https://user:secret@epqs.nationalmap.gov/v1/json',
      'https://epqs.nationalmap.gov:444/v1/json',
      'https://epqs.nationalmap.gov/v1/json#fragment',
      'https://epqs.nationalmap.gov/v1%2fjson',
    ]) expect(() => approvedProviderTarget(target, 'GET')).toThrow('invalid-target')
    expect(providerPolicyTesting.serviceCount).toBeGreaterThan(70)
  })
})
