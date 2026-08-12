import { describe, expect, it } from 'vitest'
import { analyzeSite } from '../lib/scoring'
import { EMPTY_SITE_INPUTS, type SavedSite } from '../types/site'
import { parseSitesBackup, sitesToBackup, sitesToCsv, sitesToGeoJson } from './siteExports'

const boundary = {
  type: 'Polygon' as const,
  coordinates: [[[-97.75, 30.26], [-97.74, 30.26], [-97.74, 30.27], [-97.75, 30.27], [-97.75, 30.26]]],
}

function site(): SavedSite {
  const inputs = { ...EMPTY_SITE_INPUTS, name: 'North, "Test" Tract', intendedUse: 'mixed-use' as const, acres: '12.5' }
  return {
    id: 'site-1', stateCode: 'TX', coordinates: { lat: 30.265, lng: -97.745 }, inputs,
    analysis: analyzeSite({ lat: 30.265, lng: -97.745 }, inputs),
    screeningArea: { kind: 'parcel', boundary },
    parcel: { id: 'parcel-1', provenance: { source: 'Test assessor', sourceUrl: 'https://example.test' } },
    buildableEnvelope: {
      geometry: { type: 'MultiPolygon', coordinates: [[boundary.coordinates[0]]] },
      spatialBuildableAcres: 10, adjustedNetAcres: 9.5, spatialConstraintFraction: 0.2,
      aggregateAdjustmentFraction: 0.05, buildableCellCount: 80, totalCellCount: 100,
      resolutionMeters: 12, includedConstraints: ['Floodway'], aggregateAdjustments: ['Soils'], method: 'shared-grid-union',
    },
    createdAt: '2026-07-11T00:00:00.000Z', updatedAt: '2026-07-11T00:00:00.000Z',
  }
}

describe('site exports', () => {
  it('exports portfolio fields and safely quotes CSV values', () => {
    const saved = site()
    saved.stage = 'shortlist'
    saved.inputs.legalAccess = 'recorded-easement'
    saved.inputs.waterPath = 'private-well'
    saved.inputs.wastewaterPath = 'septic'
    saved.inputs.electricService = 'nearby'
    const csv = sitesToCsv([saved])
    expect(csv).toContain('adjusted_net_acres')
    expect(csv).toContain('legal_access')
    expect(csv).toContain('shared-grid-union')
    expect(csv).toContain('"North, ""Test"" Tract"')
    expect(csv).toContain('9.5')
    expect(csv).toContain('recorded-easement,private-well,septic,nearby')
  })

  it('exports point, parcel, and buildable-envelope GeoJSON features', () => {
    const geojson = sitesToGeoJson([site()])
    expect(geojson.features).toHaveLength(3)
    expect(geojson.features.map((feature) => feature.properties?.featureType)).toEqual([
      'site-point', 'parcel-boundary', 'screening-buildable-envelope',
    ])
    expect(geojson.features[2].geometry.type).toBe('MultiPolygon')
  })

  it('exports price economics against net-developable acreage', () => {
    const priced = site()
    priced.inputs.name = 'Priced Tract'
    priced.inputs.estimatedPrice = '950000'
    priced.parcel = { ...priced.parcel!, facts: { marketLandValue: 500_000 } }
    const csv = sitesToCsv([priced])
    const [headers, row] = csv.split('\n').map((line) => line.split(','))
    const col = (name: string) => row[headers.indexOf(name)]
    expect(headers).toContain('estimated_price')
    expect(headers).toContain('price_per_acre')
    expect(headers).toContain('price_acre_basis')
    expect(col('estimated_price')).toBe('950000')
    // 950000 / 9.5 net acres = 100000
    expect(col('price_per_acre')).toBe('100000')
    expect(col('price_acre_basis')).toBe('net')
    // 950000 / 500000 assessed land = 1.9
    expect(col('price_to_assessed_land')).toBe('1.9')
  })

  it('includes price economics in GeoJSON properties', () => {
    const priced = site()
    priced.inputs.estimatedPrice = '950000'
    const props = sitesToGeoJson([priced]).features[0].properties
    expect(props?.pricePerAcre).toBe(100_000)
    expect(props?.priceAcreBasis).toBe('net')
  })

  it('exports ordered multi-parcel assembly metadata and boundaries', () => {
    const assembled = site()
    assembled.inputs.name = 'Assembly test'
    assembled.parcels = [
      { id: 'parcel-1', acres: 12.5, acreageKind: 'assessor', boundary },
      { id: 'parcel-2', acres: 7, acreageKind: 'mapped', boundary },
    ]
    const csv = sitesToCsv([assembled])
    const [headers, row] = csv.split('\n').map((line) => line.split(','))
    expect(row[headers.indexOf('parcel_count')]).toBe('2')
    expect(row[headers.indexOf('parcel_ids')]).toBe('parcel-1|parcel-2')
    const geojson = sitesToGeoJson([assembled])
    expect(geojson.features.filter((feature) => feature.properties?.featureType === 'parcel-boundary')).toHaveLength(2)
    expect(geojson.features[0].properties?.parcelIds).toEqual(['parcel-1', 'parcel-2'])
  })

  it('round-trips a complete versioned portfolio backup', () => {
    const saved = site()
    saved.stage = 'diligence'
    const restored = parseSitesBackup(sitesToBackup([saved]))
    expect(restored).toHaveLength(1)
    expect(restored[0].id).toBe(saved.id)
    expect(restored[0].stage).toBe('diligence')
    expect(restored[0].buildableEnvelope?.adjustedNetAcres).toBe(9.5)
  })

  it('rejects malformed, duplicate, and future-version backups', () => {
    expect(() => parseSitesBackup('{bad')).toThrow('valid JSON')
    const saved = site()
    expect(() => parseSitesBackup(JSON.stringify({ format: 'landlens-portfolio', version: 1, sites: [saved, saved] }))).toThrow('duplicate')
    expect(() => parseSitesBackup(JSON.stringify({ format: 'landlens-portfolio', version: 2, sites: [] }))).toThrow('Unsupported')
  })

  it.each(['=HYPERLINK("https://bad.test")', '+1+1', '-2+3', '@SUM(A1:A2)', '\t=CMD()'])(
    'neutralizes spreadsheet formulas in exported text: %s',
    (name) => {
      const unsafe = site()
      unsafe.inputs.name = name
      const csv = sitesToCsv([unsafe])
      expect(csv).toContain(`'${name}`.replace(/"/g, '""'))
    },
  )
})
