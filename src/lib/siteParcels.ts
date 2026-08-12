import type { ParcelSnapshot, SavedSite, SiteAnalysis } from '../types/site'

export interface ParcelAssemblySummary {
  count: number
  summedAcres: number
  acreageParcelCount: number
  appraisalAcres: number
  appraisalParcelCount: number
}

export function parcelKey(parcel: Pick<ParcelSnapshot, 'id' | 'provenance'>): string {
  return `${parcel.provenance?.source ?? ''}\u0000${parcel.id}`
}

export function uniqueParcels(parcels: ParcelSnapshot[]): ParcelSnapshot[] {
  const seen = new Set<string>()
  return parcels.filter((parcel) => {
    const key = parcelKey(parcel)
    if (seen.has(key)) return false
    seen.add(key)
    return true
  })
}

/** Returns the V2 assembly, or upgrades a legacy single-parcel site in memory. */
export function parcelsOfSite(site: Pick<SavedSite, 'parcels' | 'parcel' | 'coordinates' | 'screeningArea'>): ParcelSnapshot[] {
  if (site.parcels?.length) return uniqueParcels(site.parcels)
  if (!site.parcel) return []
  return [{
    ...site.parcel,
    coordinates: site.parcel.coordinates ?? site.coordinates,
    boundary: site.parcel.boundary ?? (site.screeningArea?.kind === 'parcel' ? site.screeningArea.boundary : undefined),
  }]
}

export function summarizeParcels(parcels: ParcelSnapshot[]): ParcelAssemblySummary {
  let summedAcres = 0
  let acreageParcelCount = 0
  let appraisalAcres = 0
  let appraisalParcelCount = 0
  for (const parcel of uniqueParcels(parcels)) {
    if (parcel.acres === undefined || !Number.isFinite(parcel.acres)) continue
    summedAcres += parcel.acres
    acreageParcelCount += 1
    if (parcel.acreageKind === 'assessor') {
      appraisalAcres += parcel.acres
      appraisalParcelCount += 1
    }
  }
  return { count: uniqueParcels(parcels).length, summedAcres, acreageParcelCount, appraisalAcres, appraisalParcelCount }
}

/** Prevents a last-selected parcel result from being presented as a site-wide result. */
export function analysisForParcelAssembly(analysis: SiteAnalysis, parcelCount: number): SiteAnalysis {
  if (parcelCount <= 1) return analysis
  return {
    ...analysis,
    finalScore: null,
    rawScore: null,
    scoredWeight: 0,
    verdict: 'Assembly-wide enrichment required',
    verdictTone: 'manual',
    confidence: 0,
    confidenceLabel: 'Assembly incomplete',
    confidencePenalty: 0,
    hardGates: [{
      id: 'assembly-wide-enrichment',
      label: 'Assembly-wide enrichment required',
      reason: `${parcelCount} parcels are assembled, but constraints and evidence have not yet been calculated across the complete site.`,
      triggered: true,
    }],
    gatedToManual: true,
    metrics: Object.fromEntries(Object.entries(analysis.metrics).map(([category, metric]) => [category, {
      ...metric,
      score: null,
      status: 'unknown',
      displayValue: 'Assembly pending',
      summary: 'Assembly-wide calculation required.',
      detail: 'A result from one selected parcel is intentionally not reused as evidence for the complete site assembly.',
      provenance: undefined,
    }])) as SiteAnalysis['metrics'],
    nationalContext: undefined,
    strengths: [],
    redFlags: [],
    unknowns: ['Site-wide constraints, access, jurisdiction, infrastructure, and environmental evidence have not been aggregated across this parcel assembly.'],
    nextSteps: ['Run assembly-wide enrichment before ranking or comparing this site.'],
  }
}
