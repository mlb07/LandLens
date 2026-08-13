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

  it('exports bounded role-specific parcel provenance without unknown runtime fields', () => {
    const saved = site()
    const provenance = {
      source: 'County certified parcels', sourceUrl: 'https://county.example.gov', vintage: '2025-01-01',
      artifacts: [
        { role: 'geometry' as const, sourceUrl: 'https://county.example.gov/geometry', effectiveDate: '2025-01-01', checksumSha256: 'a'.repeat(64), contributedFields: ['geometry', 'gis_acres'] },
        { role: 'attributes' as const, sourceUrl: 'https://county.example.gov/attributes', effectiveDate: '2025-02-01', checksumSha256: 'b'.repeat(64), contributedFields: ['TotalValue'] },
      ],
    }
    saved.parcel = { ...saved.parcel!, provenance }
    saved.parcels = [{ ...saved.parcel, provenance: { ...provenance, storageUri: 's3://private-bucket/data' } as typeof provenance }]

    const csv = sitesToCsv([saved])
    expect(csv).toContain('parcel_provenance')
    expect(csv).toContain('checksumSha256')
    expect(csv).toContain('TotalValue')
    expect(csv).not.toContain('storageUri')
    expect(csv).not.toContain('private-bucket')
    const geojson = sitesToGeoJson([saved])
    const serialized = JSON.stringify(geojson)
    expect(serialized).toContain('geometry')
    expect(serialized).toContain('attributes')
    expect(serialized).toContain('TotalValue')
    expect(serialized).not.toContain('storageUri')
    expect(serialized).not.toContain('private-bucket')
    const backup = sitesToBackup([saved])
    expect(backup).toContain('checksumSha256')
    expect(backup).toContain('TotalValue')
    expect(backup).not.toContain('storageUri')
    expect(backup).not.toContain('private-bucket')
    expect(parseSitesBackup(backup)[0].parcels?.[0].provenance?.artifacts).toHaveLength(2)
  })

  it('exports complete-site enrichment, components, flags, questions, and evidence', () => {
    const enriched = site()
    const parcelA = '33333333-3333-4333-8333-333333333333'
    const parcelB = '44444444-4444-4444-8444-444444444444'
    enriched.inputs.intendedUse = 'residential'
    enriched.parcels = [{ id: parcelA }, { id: parcelB }]
    enriched.v2Binding = { workspaceId: '11111111-1111-4111-8111-111111111111', siteId: '22222222-2222-4222-8222-222222222222', siteVersion: 3, connectedParcelIds: [parcelA, parcelB] }
    enriched.assemblyEnrichment = {
      jobId: '66666666-6666-4666-8666-666666666666', status: 'succeeded', siteSnapshotId: '55555555-5555-4555-8555-555555555555', siteVersion: 3, isCurrentSiteVersion: true, isCurrentInputs: true, intendedUse: 'residential', analyzedParcelIds: [parcelA, parcelB], receivedAt: '2026-08-12T00:00:00Z',
      summary: { parcelCount: 2, grossGisAcres: 100, appraisalAcres: 99, ownershipCount: null, isContiguous: true, uniqueConstraintAcres: 12, mappedUnconstrainedAcres: 88, dataCompleteness: 80, isFullSiteAnalysis: true },
      metrics: [{ key: 'floodway_pct', value: 1 }], evidence: [{ key: 'fema', source: 'FEMA' }],
      score: { profileKey: 'residential-greenfield', profileVersion: 1, overallScore: 75, confidence: 80, recommendation: 'advance', components: [{ category: 'physical_constraints', score: 70 }], redFlags: ['Floodway'], openQuestions: ['Access rights'] },
    }
    const csv = sitesToCsv([enriched])
    expect(csv).toContain('assembly_components')
    expect(csv).toContain('assembly_site_version')
    expect(csv).toContain('55555555-5555-4555-8555-555555555555')
    expect(csv).toContain('Floodway')
    expect(csv).toContain('Access rights')
    const geo = sitesToGeoJson([enriched])
    expect(geo.features[0].properties?.assemblyEnrichment.score.components).toHaveLength(1)
    expect(geo.features[0].properties?.assemblyEnrichment.siteVersion).toBe(3)
    expect(geo.features[0].properties?.assemblyEnrichment.evidence[0].source).toBe('FEMA')

    const stale = { ...enriched, parcels: [{ id: parcelA }, { id: '77777777-7777-4777-8777-777777777777' }] }
    const staleCsv = sitesToCsv([stale])
    expect(staleCsv).not.toContain('55555555-5555-4555-8555-555555555555')
    expect(sitesToGeoJson([stale]).features[0].properties?.assemblyEnrichment).toBeNull()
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
