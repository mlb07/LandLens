import { describe, expect, it } from 'vitest'
import { analysisForParcelAssembly, assemblyScreenDepthDescription, parcelsOfSite, summarizeParcels, uniqueParcels } from './siteParcels'
import { analyzeSite } from './scoring'
import { EMPTY_SITE_INPUTS, type SavedSite, type V2AssemblyEnrichment } from '../types/site'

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

  it('deduplicates a canonical UUID across provenance changes while retaining source-aware legacy IDs', () => {
    const canonicalId = '33333333-3333-4333-8333-333333333333'
    const parcels = [
      { id: canonicalId.toUpperCase(), acres: 10, provenance: { source: '2025 county parcel release', sourceUrl: 'https://example.test/2025' } },
      { id: canonicalId, acres: 11, provenance: { source: '2026 renamed canonical dataset', sourceUrl: 'https://example.test/2026' } },
      { id: 'ACCOUNT-7', provenance: { source: 'County A', sourceUrl: 'https://a.test' } },
      { id: 'ACCOUNT-7', provenance: { source: 'County B', sourceUrl: 'https://b.test' } },
    ]

    expect(uniqueParcels(parcels)).toEqual([parcels[0], parcels[2], parcels[3]])
    expect(summarizeParcels(parcels)).toMatchObject({ count: 3, summedAcres: 10, acreageParcelCount: 1 })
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

  it('uses only a genuine matching complete-site result for assembly scoring', () => {
    const sourceAnalysis = analyzeSite({ lat: 30, lng: -97 }, EMPTY_SITE_INPUTS)
    const enrichment: V2AssemblyEnrichment = {
      jobId: '66666666-6666-4666-8666-666666666666', status: 'succeeded', siteSnapshotId: '55555555-5555-4555-8555-555555555555', siteVersion: 3, isCurrentSiteVersion: true, isCurrentInputs: true, intendedUse: 'residential', analyzedParcelIds: ['A', 'B'], receivedAt: '2026-08-12T00:00:00Z',
      summary: { parcelCount: 2, grossGisAcres: 100, appraisalAcres: 99, ownershipCount: null, isContiguous: true, uniqueConstraintAcres: 20, mappedUnconstrainedAcres: 80, dataCompleteness: 85, isFullSiteAnalysis: true },
      metrics: [], evidence: [],
      score: { profileKey: 'residential-greenfield', profileVersion: 1, overallScore: 76, confidence: 80, recommendation: 'advance' as const, components: [{ category: 'physical_constraints', score: 70, explanation: 'Full-site union' }], redFlags: ['Constraint'], openQuestions: ['Access'] },
    }
    const enriched = analysisForParcelAssembly(sourceAnalysis, 2, enrichment)
    expect(enriched.finalScore).toBe(76)
    expect(enriched.verdict).toBe('Advance')
    expect(enriched.metrics.netDevelopable.score).toBe(70)
    expect(enriched.redFlags).toEqual(['Constraint'])
    expect(analysisForParcelAssembly(sourceAnalysis, 3, enrichment).finalScore).toBeNull()
    const singleParcelEnrichment = { ...enrichment, summary: { ...enrichment.summary, parcelCount: 1 } }
    expect(analysisForParcelAssembly(sourceAnalysis, 1, singleParcelEnrichment).finalScore).toBe(76)
    expect(analysisForParcelAssembly(sourceAnalysis, 2, enrichment, { siteVersion: 4, intendedUse: 'residential' }).finalScore).toBeNull()
    expect(analysisForParcelAssembly(sourceAnalysis, 2, enrichment, { siteVersion: 3, intendedUse: 'industrial' }).finalScore).toBeNull()
    expect(analysisForParcelAssembly(sourceAnalysis, 2, enrichment, { siteVersion: 3, intendedUse: 'residential', parcelIds: ['A', 'C'] }).finalScore).toBeNull()
    expect(analysisForParcelAssembly(sourceAnalysis, 2, enrichment, { siteVersion: 3, intendedUse: 'residential', parcelIds: ['B', 'A'] }).finalScore).toBeNull()

    const rejected = analysisForParcelAssembly(sourceAnalysis, 2, { ...enrichment, score: { ...enrichment.score, recommendation: 'reject', redFlags: ['Noncontiguous assembly'] } })
    expect(rejected.gatedToManual).toBe(true)
    expect(rejected.finalScore).toBeNull()
    expect(rejected.hardGates[0]?.id).toBe('v2-canonical-reject')

    const reportSite = { coordinates: { lat: 30, lng: -97 }, inputs: EMPTY_SITE_INPUTS, parcels: [{ id: 'A' }, { id: 'B' }], v2Binding: { workspaceId: '11111111-1111-4111-8111-111111111111', siteId: '22222222-2222-4222-8222-222222222222', siteVersion: 3, connectedParcelIds: ['A', 'B'] }, assemblyEnrichment: enrichment }
    expect(assemblyScreenDepthDescription(reportSite)).toContain('Canonical union and assembly-wide constraints were calculated')
    expect(assemblyScreenDepthDescription({ ...reportSite, assemblyEnrichment: undefined })).toContain('have not been calculated')
  })
})
