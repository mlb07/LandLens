import { describe, expect, it } from 'vitest'
import { approvedProviderTarget, providerPolicyTesting } from './provider-policy.mjs'

describe('outbound public-provider policy', () => {
  it('allows exact registered ArcGIS query and identify operations', () => {
    expect(approvedProviderTarget(
      'https://services2.arcgis.com/0NjdXxmJp53hZWPd/arcgis/rest/services/ParcelDataService_2_view/FeatureServer/0/query?f=json&returnIdsOnly=true',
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
    expect(approvedProviderTarget(
      'https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/PUMA_TAD_TAZ_UGA_ZCTA/MapServer/1/query?where=GEOID%3D%2777441%27&outFields=GEOID%2CCENTLAT%2CCENTLON&returnGeometry=false&f=geojson',
      'GET',
    ).pathname).toMatch(/\/query$/)
  })

  it('allows the official Fort Bend public parcel query and rejects the retired service', () => {
    expect(approvedProviderTarget(
      'https://gisweb.fbcad.org/arcgis/rest/services/Hosted/FBCAD_Public_Data/FeatureServer/0/query?f=json&returnIdsOnly=true',
      'GET',
    ).pathname).toMatch(/\/Hosted\/FBCAD_Public_Data\/FeatureServer\/0\/query$/)
    expect(() => approvedProviderTarget(
      'https://gisweb.fortbendcountytx.gov/arcgis/rest/services/InteractiveMap/Parcels/FeatureServer/1/query?f=json',
      'GET',
    )).toThrow('invalid-target')
  })

  it('prevents public parcel queries from relaying ownership or unreviewed Fort Bend fields', () => {
    const base = 'https://gisweb.fbcad.org/arcgis/rest/services/Hosted/FBCAD_Public_Data/FeatureServer/0/query'
    expect(approvedProviderTarget(
      `${base}?f=geojson&where=1%3D1&outFields=uid%2Cpropnumber%2Ctotalvalue`,
      'GET',
    ).pathname).toMatch(/\/query$/)
    for (const outFields of [
      '*', 'UID,*', 'UID,OwnerName', 'UID,OWNER_NAME', 'UID,OwnerAddress1',
      'UID,MailingAddress', 'UID,TaxpayerName', 'UID,ASSESSEE', 'UID,Grantee',
      'UID,care_of', 'UID,RecipientContact', 'UID,UnreviewedField',
    ]) {
      expect(() => approvedProviderTarget(
        `${base}?f=json&outFields=${encodeURIComponent(outFields)}`,
        'GET',
      )).toThrow('invalid-target')
    }
    expect(() => approvedProviderTarget(
      `${base}?f=json&f=geojson&outFields=UID`,
      'GET',
    )).toThrow('invalid-target')
    expect(() => approvedProviderTarget(
      `${base}?f=json&outStatistics=%5B%5D&outFields=UID`,
      'GET',
    )).toThrow('invalid-target')
    expect(() => approvedProviderTarget(
      `${base}?f=json&outfields=UID%2COwnerName`,
      'GET',
    )).toThrow('invalid-target')
    expect(() => approvedProviderTarget(
      `${base}?f=json`,
      'GET',
    )).toThrow('invalid-target')
    expect(approvedProviderTarget(
      `${base}?f=json&returnCountOnly=TRUE`,
      'GET',
    ).pathname).toMatch(/\/query$/)
    for (const suffix of [
      '?f=json&where=OwnerName%3D%27PRIVATE%27&returnIdsOnly=true',
      '?f=json&orderByFields=OwnerName&outFields=UID',
      '?f=geojson&objectIds=1%2C2%20OR%201%3D1&outFields=UID',
    ]) expect(() => approvedProviderTarget(`${base}${suffix}`, 'GET')).toThrow('invalid-target')
    expect(() => approvedProviderTarget(
      'https://gisweb.fbcad.org/arcgis/rest/services/Hosted/FBCAD_Public_Data/FeatureServer/0/identify?f=json',
      'GET',
    )).toThrow('invalid-target')
  })

  it('uses exact reviewed fields for every parcel service, including abbreviated owner fields', () => {
    const chester = 'https://services.arcgis.com/G4S1dGvn7PIgYd6Y/arcgis/rest/services/Parcels_owners/FeatureServer/0/query'
    expect(approvedProviderTarget(
      `${chester}?f=geojson&objectIds=1&outFields=UPI%2CACRE_PLAN_TOT&returnGeometry=true`,
      'GET',
    ).pathname).toMatch(/\/query$/)
    for (const outFields of ['OWN1', 'ADDR1', 'UPI,OWN1', 'UPI,ADDR1', '*']) {
      expect(() => approvedProviderTarget(
        `${chester}?f=json&objectIds=1&outFields=${encodeURIComponent(outFields)}`,
        'GET',
      )).toThrow('invalid-target')
    }
    expect(() => approvedProviderTarget(`${chester}?f=json&objectIds=1`, 'GET'))
      .toThrow('invalid-target')
    for (const suffix of [
      '?f=json&where=OWN1%20LIKE%20%27A%25%27&returnCountOnly=true',
      '?f=geojson&where=OWN1%20LIKE%20%27A%25%27&outFields=UPI&returnGeometry=true',
      '?f=geojson&where=1%3D1&outFields=UPI&orderByFields=OWN1',
      '?f=geojson&objectIds=1%20OR%201%3D1&outFields=UPI',
    ]) expect(() => approvedProviderTarget(`${chester}${suffix}`, 'GET')).toThrow('invalid-target')
    expect(providerPolicyTesting.parcelServiceCount).toBe(59)
  })

  it('does not mistake reviewed transportation operator fields for parcel ownership', () => {
    expect(approvedProviderTarget(
      'https://services.arcgis.com/xOi1kZaI0eWDREZv/arcgis/rest/services/NTAD_North_American_Rail_Network_Lines/FeatureServer/0/query?f=json&outFields=RROWNER1%2CTRACKS',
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

  it('allows only bounded, user-triggered U.S. place searches', () => {
    expect(approvedProviderTarget(
      'https://nominatim.openstreetmap.org/search?q=77441&format=jsonv2&limit=8&countrycodes=us&bounded=0&addressdetails=1',
      'GET',
    ).pathname).toBe('/search')
    for (const target of [
      'https://nominatim.openstreetmap.org/search?q=77441&format=jsonv2&limit=100&countrycodes=us&bounded=0&addressdetails=1',
      'https://nominatim.openstreetmap.org/search?q=77441&format=xml&limit=8&countrycodes=us&bounded=0&addressdetails=1',
      'https://nominatim.openstreetmap.org/search?q=77441&format=jsonv2&limit=8&countrycodes=all&bounded=0&addressdetails=1',
      'https://nominatim.openstreetmap.org/search?q=77441&q=other&format=jsonv2&limit=8&countrycodes=us&bounded=0&addressdetails=1',
      'https://nominatim.openstreetmap.org/reverse?lat=1&lon=1&format=jsonv2',
    ]) expect(() => approvedProviderTarget(target, 'GET')).toThrow('invalid-target')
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
