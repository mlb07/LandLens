import { describe, expect, it } from 'vitest'
import { analysisForParcelAssembly, parcelsOfSite, summarizeParcels, uniqueParcels } from './siteParcels'
import { analyzeSite } from './scoring'
import { EMPTY_SITE_INPUTS, type SavedSite } from '../types/site'

describe('site parcel assemblies', () => {
  it('migrates a legacy parcel with its saved location and boundary', () => {
    const boundary = { type: 'Polygon' as const, coordinates: [[[-97, 30], [-96, 30], [-97, 30]]] }
    const site = {
      coordinates: { lat: 30, lng: -97 },
      parcel: { id: 'legacy', acres: 5 },
      screeningArea: { kind: 'parcel', boundary },
    } as SavedSite
    expect(parcelsOfSite(site)).toEqual([{ id: 'legacy', acres: 5, coordinates: site.coordinates, boundary }])
  })

  it('preserves order, prevents source-aware duplicates, and summarizes acreage', () => {
    const source = { source: 'County A', sourceUrl: 'https://example.test' }
    const parcels = [
      { id: '1', acres: 10, acreageKind: 'assessor' as const, provenance: source },
      { id: '2', acres: 4.5, acreageKind: 'mapped' as const, provenance: source },
      { id: '1', acres: 10, acreageKind: 'assessor' as const, provenance: source },
    ]
    expect(uniqueParcels(parcels).map((parcel) => parcel.id)).toEqual(['1', '2'])
    expect(summarizeParcels(parcels)).toEqual({
      count: 2,
      summedAcres: 14.5,
      acreageParcelCount: 2,
      appraisalAcres: 10,
      appraisalParcelCount: 1,
    })
  })

  it('suppresses single-parcel scores until an assembly-wide calculation exists', () => {
    const sourceAnalysis = analyzeSite({ lat: 30, lng: -97 }, EMPTY_SITE_INPUTS)
    const assemblyAnalysis = analysisForParcelAssembly(sourceAnalysis, 2)
    expect(assemblyAnalysis.finalScore).toBeNull()
    expect(assemblyAnalysis.verdict).toBe('Assembly-wide enrichment required')
    expect(assemblyAnalysis.gatedToManual).toBe(true)
    expect(Object.values(assemblyAnalysis.metrics).every((metric) => metric.score === null)).toBe(true)
    expect(analysisForParcelAssembly(sourceAnalysis, 1)).toBe(sourceAnalysis)
  })
})
