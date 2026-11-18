import type { IntendedUse, ParcelSnapshot, SavedSite, ScoreCategory, SiteAnalysis, V2AssemblyEnrichment } from '../types/site'

export interface ParcelAssemblySummary {
  count: number
  summedAcres: number
  acreageParcelCount: number
  appraisalAcres: number
  appraisalParcelCount: number
}

const CANONICAL_UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i

export function parcelKey(parcel: Pick<ParcelSnapshot, 'id' | 'provenance'>): string {
  const normalizedId = parcel.id.trim().toLowerCase()
  // Canonical UUIDs are globally stable parcel identities. Provider display
  // labels and provenance can legitimately change between dataset refreshes,
  // but must never make the same canonical parcel appear twice.
  if (CANONICAL_UUID_PATTERN.test(normalizedId)) return `canonical\u0000${normalizedId}`
  return `${parcel.provenance?.source ?? ''}\u0000${parcel.id}`
}

export function normalizedParcelId(id: string): string {
  const normalized = id.trim()
  return CANONICAL_UUID_PATTERN.test(normalized) ? normalized.toLowerCase() : normalized
}

export function sameOrderedParcelIds(left: string[], right: string[]): boolean {
  return left.length === right.length && left.every((id, index) => normalizedParcelId(id) === normalizedParcelId(right[index]))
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
const SCORE_CATEGORIES = new Set<ScoreCategory>(['zoning', 'netDevelopable', 'floodplain', 'wetlands', 'slope', 'utilities', 'access', 'soils', 'stormwater', 'easements', 'contamination', 'species', 'market', 'hazards'])

export interface AssemblyEnrichmentContext {
  siteVersion?: number
  intendedUse?: IntendedUse
  parcelIds?: string[]
}

export function isCompleteAssemblyEnrichment(enrichment: V2AssemblyEnrichment | undefined, parcelCount: number, context?: AssemblyEnrichmentContext): enrichment is V2AssemblyEnrichment {
  return Boolean(
    enrichment &&
    typeof enrichment === 'object' &&
    enrichment.status === 'succeeded' &&
    enrichment.siteSnapshotId &&
    Number.isInteger(enrichment.siteVersion) &&
    enrichment.isCurrentSiteVersion === true &&
    enrichment.isCurrentInputs === true &&
    enrichment.intendedUse === 'residential' &&
    (context?.siteVersion === undefined || enrichment.siteVersion === context.siteVersion) &&
    (context?.intendedUse === undefined || enrichment.intendedUse === context.intendedUse) &&
    (context?.parcelIds === undefined || (Array.isArray(enrichment.analyzedParcelIds) && sameOrderedParcelIds(enrichment.analyzedParcelIds, context.parcelIds))) &&
    enrichment.summary &&
    enrichment.summary.parcelCount === parcelCount &&
    enrichment.summary.isFullSiteAnalysis === true &&
    Number.isFinite(enrichment.summary.dataCompleteness) &&
    enrichment.summary.dataCompleteness >= 0 &&
    enrichment.summary.dataCompleteness <= 100 &&
    enrichment.score &&
    typeof enrichment.score.profileKey === 'string' &&
    typeof enrichment.score.confidence === 'number' &&
    Array.isArray(enrichment.score.components) &&
    Array.isArray(enrichment.score.redFlags) &&
    Array.isArray(enrichment.score.openQuestions) &&
    Array.isArray(enrichment.metrics) &&
    Array.isArray(enrichment.evidence),
  )
}

export function completeAssemblyEnrichmentOfSite(site: Pick<SavedSite, 'parcels' | 'parcel' | 'coordinates' | 'screeningArea' | 'inputs' | 'v2Binding' | 'assemblyEnrichment'>): V2AssemblyEnrichment | undefined {
  const parcels = parcelsOfSite(site)
  const parcelIds = parcels.map((parcel) => parcel.id)
  if (!site.v2Binding?.connectedParcelIds || !sameOrderedParcelIds(site.v2Binding.connectedParcelIds, parcelIds)) return undefined
  return isCompleteAssemblyEnrichment(site.assemblyEnrichment, parcels.length, {
    intendedUse: site.inputs.intendedUse,
    siteVersion: site.v2Binding.siteVersion,
    parcelIds,
  }) ? site.assemblyEnrichment : undefined
}

export function assemblyScreenDepthDescription(site: Pick<SavedSite, 'parcels' | 'parcel' | 'coordinates' | 'screeningArea' | 'inputs' | 'v2Binding' | 'assemblyEnrichment'>): string {
  const parcels = parcelsOfSite(site)
  const parcelCount = parcels.length
  if (parcelCount < 2) return ''
  const enrichment = completeAssemblyEnrichmentOfSite(site)
  if (enrichment) {
    return `Canonical union and assembly-wide constraints were calculated for all ${parcelCount} parcels at snapshot ${enrichment.siteSnapshotId}, site version ${enrichment.siteVersion}. Boundaries and acreages remain preliminary screening evidence, not a survey.`
  }
  return 'Assembly membership and summed acreage are saved. A geometric union and assembly-wide constraint overlay have not been calculated.'
}

function analysisFromAssemblyEnrichment(analysis: SiteAnalysis, enrichment: V2AssemblyEnrichment): SiteAnalysis {
  const recommendation = enrichment.score.recommendation
  const overallScore = enrichment.score.overallScore
  const components = new Map(enrichment.score.components.flatMap((component) => {
    const rawKey = component.category ?? component.key
    const mappedKey = rawKey === 'physical_constraints' ? 'netDevelopable'
      : rawKey === 'infrastructure_context' ? 'utilities'
        : rawKey === 'jurisdiction_context' ? 'zoning'
          : rawKey === 'market_momentum' ? 'market'
            : rawKey
    const key = mappedKey
    return key && SCORE_CATEGORIES.has(key as ScoreCategory) ? [[key as ScoreCategory, component] as const] : []
  }))
  const metrics = Object.fromEntries(Object.entries(analysis.metrics).map(([key, metric]) => {
    const component = components.get(key as ScoreCategory)
    if (!component) return [key, {
      ...metric,
      score: null,
      status: 'unknown',
      displayValue: 'No V2 component',
      summary: 'The complete-site response did not publish this component.',
      detail: 'No single-parcel score is reused for the assembly.',
      provenance: undefined,
    }]
    return [key, {
      ...metric,
      label: component.label ?? metric.label,
      score: typeof component.score === 'number' ? component.score : null,
      weight: typeof component.weight === 'number' ? component.weight : metric.weight,
      status: 'official',
      displayValue: typeof component.score === 'number' ? `${component.score}/100` : 'V2 evidence',
      summary: component.explanation ?? 'Calculated across the complete canonical site assembly.',
      detail: component.explanation ?? `Complete-site component from ${enrichment.score.profileKey} ${enrichment.score.profileVersion}.`,
      provenance: undefined,
    }]
  })) as SiteAnalysis['metrics']
  const verdict = recommendation === 'advance' ? 'Advance'
    : recommendation === 'hold' ? 'Hold'
      : recommendation === 'reject' ? 'Reject'
        : 'Assembly enriched · recommendation pending'
  const verdictTone = recommendation === 'advance' ? 'strong'
    : recommendation === 'hold' ? 'research'
      : recommendation === 'reject' ? 'weak'
        : 'manual'
  const rejected = recommendation === 'reject'
  const unresolved = recommendation === null
  return {
    ...analysis,
    finalScore: rejected ? null : overallScore,
    rawScore: overallScore,
    scoredWeight: Math.max(0, Math.min(100, enrichment.summary.dataCompleteness)),
    verdict,
    verdictTone,
    confidence: enrichment.score.confidence,
    confidenceLabel: enrichment.score.confidence >= 80 ? 'High' : enrichment.score.confidence >= 50 ? 'Moderate' : 'Limited',
    confidencePenalty: 0,
    hardGates: rejected ? [{
      id: 'v2-canonical-reject',
      label: 'Canonical residential rejection gate',
      reason: enrichment.score.redFlags[0] ?? 'The complete-site residential profile returned a reject recommendation. This site is held out of portfolio ranking.',
      triggered: true,
    }] : unresolved ? [{
      id: 'v2-recommendation-pending',
      label: 'Canonical recommendation pending',
      reason: 'Complete-site metrics were returned, but the scoring profile did not issue an advance, hold, or reject recommendation.',
      triggered: true,
    }] : [],
    gatedToManual: rejected || unresolved,
    metrics,
    nationalContext: undefined,
    strengths: recommendation === 'advance' ? ['The complete-site scoring profile recommends advancing this assembly to the next diligence stage.'] : [],
    redFlags: enrichment.score.redFlags,
    unknowns: enrichment.score.openQuestions,
    nextSteps: enrichment.score.openQuestions.length ? enrichment.score.openQuestions.map((question) => `Resolve: ${question}`) : ['Review complete-site evidence and source limitations before advancing.'],
  }
}

export function analysisForParcelAssembly(analysis: SiteAnalysis, parcelCount: number, enrichment?: V2AssemblyEnrichment, context?: AssemblyEnrichmentContext): SiteAnalysis {
  if (isCompleteAssemblyEnrichment(enrichment, parcelCount, context)) return analysisFromAssemblyEnrichment(analysis, enrichment)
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
