import type { SavedSite, V2AssemblyEnrichment } from '../types/site'

export const SAVED_SITE_ID_PATTERN = /^[A-Za-z0-9_-]{1,100}$/

const INTENDED_USES = new Set(['residential', 'commercial', 'mixed-use', 'industrial', 'other'])
const TRI_STATES = new Set(['yes', 'no', 'unknown'])
const LEGAL_ACCESS = new Set(['public-frontage', 'recorded-easement', 'none', 'unknown'])
const WATER_PATHS = new Set(['public-water', 'private-well', 'none', 'unknown'])
const WASTEWATER_PATHS = new Set(['public-sewer', 'septic', 'none', 'unknown'])
const ELECTRIC_SERVICE = new Set(['capacity-confirmed', 'nearby', 'unavailable', 'unknown'])
const SITE_STAGES = new Set(['new', 'shortlist', 'diligence', 'hold', 'reject'])
const VERDICT_TONES = new Set(['strong', 'interesting', 'research', 'weak', 'manual'])
const RECOMMENDATIONS = new Set(['advance', 'hold', 'reject'])
const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value)
}

function isFiniteBetween(value: unknown, minimum: number, maximum: number): value is number {
  return typeof value === 'number' && Number.isFinite(value) && value >= minimum && value <= maximum
}

function isIsoTimestamp(value: unknown): value is string {
  if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}T/.test(value)) return false
  const date = new Date(value)
  return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 10) === value.slice(0, 10)
}

function isStringArray(value: unknown): value is string[] {
  return Array.isArray(value) && value.every((item) => typeof item === 'string')
}

function isOptionalEnum(value: unknown, options: Set<string>): boolean {
  return value === undefined || (typeof value === 'string' && options.has(value))
}

function isParcelSnapshot(value: unknown): boolean {
  if (!isRecord(value) || typeof value.id !== 'string' || value.id.length < 1 || value.id.length > 500) return false
  if (value.acres !== undefined && !isFiniteBetween(value.acres, 0, 100_000_000)) return false
  if (value.acreageKind !== undefined && value.acreageKind !== 'assessor' && value.acreageKind !== 'mapped') return false
  if (value.coordinates !== undefined) {
    if (!isRecord(value.coordinates)) return false
    if (!isFiniteBetween(value.coordinates.lat, -90, 90) || !isFiniteBetween(value.coordinates.lng, -180, 180)) return false
  }
  if (value.provenance !== undefined && !isDataProvenance(value.provenance)) return false
  return true
}

function isNullableFiniteBetween(value: unknown, minimum: number, maximum: number): boolean {
  return value === null || isFiniteBetween(value, minimum, maximum)
}

function isOptionalString(value: unknown, maximum = 10_000): boolean {
  return value === undefined || value === null || (typeof value === 'string' && value.length <= maximum)
}

function hasOnlyKeys(value: Record<string, unknown>, allowed: readonly string[]): boolean {
  const keys = new Set(allowed)
  return Object.keys(value).every((key) => keys.has(key))
}

function hasControlCharacters(value: string): boolean {
  return Array.from(value).some((character) => {
    const code = character.charCodeAt(0)
    return code < 32 || code === 127
  })
}

function isPublicArtifactUrl(value: unknown): boolean {
  if (value === undefined) return true
  if (typeof value !== 'string' || value.length > 2_048) return false
  try {
    const parsed = new URL(value)
    if ((parsed.protocol !== 'https:' && parsed.protocol !== 'http:') || parsed.username || parsed.password) return false
    const hostname = parsed.hostname.toLowerCase().replace(/^\[|\]$/g, '').replace(/\.$/, '')
    if (!hostname || hostname.includes(':') || hostname === 'localhost' || hostname.endsWith('.localhost') || hostname.endsWith('.local') || hostname.endsWith('.internal') || hostname.endsWith('.lan') || hostname.endsWith('.test') || hostname.endsWith('.invalid')) return false
    const ipv4 = hostname.match(/^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/)?.slice(1).map(Number)
    if (!ipv4) return true
    if (ipv4.some((part) => part > 255)) return false
    const [a, b] = ipv4
    return !(a === 0 || a === 10 || a === 127 || a >= 224 || (a === 100 && b >= 64 && b <= 127) || (a === 169 && b === 254) || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168) || (a === 198 && (b === 18 || b === 19)))
  } catch {
    return false
  }
}

function isDataProvenance(value: unknown): boolean {
  if (!isRecord(value) || !hasOnlyKeys(value, ['source', 'sourceUrl', 'vintage', 'coverageNote', 'artifacts'])) return false
  if (typeof value.source !== 'string' || value.source.length < 1 || value.source.length > 500) return false
  if (typeof value.sourceUrl !== 'string' || value.sourceUrl.length > 5_000) return false
  if (!isOptionalString(value.vintage, 500) || !isOptionalString(value.coverageNote, 20_000)) return false
  if (value.artifacts === undefined) return true
  if (!Array.isArray(value.artifacts) || value.artifacts.length > 8) return false
  const seen = new Set<string>()
  for (const artifact of value.artifacts) {
    if (!isRecord(artifact) || !hasOnlyKeys(artifact, ['role', 'sourceUrl', 'effectiveDate', 'checksumSha256', 'contributedFields'])) return false
    if (artifact.role !== 'geometry' && artifact.role !== 'attributes') return false
    if (!isPublicArtifactUrl(artifact.sourceUrl)) return false
    if (artifact.effectiveDate !== undefined && (typeof artifact.effectiveDate !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(artifact.effectiveDate))) return false
    if (typeof artifact.checksumSha256 !== 'string' || !/^[0-9a-f]{64}$/.test(artifact.checksumSha256)) return false
    if (!Array.isArray(artifact.contributedFields) || artifact.contributedFields.length > 100) return false
    if (!artifact.contributedFields.every((field) => typeof field === 'string' && field.length > 0 && field.length <= 160 && !hasControlCharacters(field))) return false
    const key = `${artifact.role}:${artifact.checksumSha256}`
    if (seen.has(key)) return false
    seen.add(key)
  }
  return true
}

function isBoundedJsonValue(value: unknown, depth = 0, state = { nodes: 0 }): boolean {
  state.nodes += 1
  if (state.nodes > 500 || depth > 8) return false
  if (value === null || typeof value === 'boolean') return true
  if (typeof value === 'number') return Number.isFinite(value)
  if (typeof value === 'string') return value.length <= 5_000
  if (Array.isArray(value)) return value.length <= 100 && value.every((entry) => isBoundedJsonValue(entry, depth + 1, state))
  if (!isRecord(value)) return false
  const entries = Object.entries(value)
  return entries.length <= 100 && entries.every(([key, entry]) => key.length <= 240 && isBoundedJsonValue(entry, depth + 1, state))
}

function isV2Binding(value: unknown): boolean {
  if (!isRecord(value)) return false
  if (!hasOnlyKeys(value, ['workspaceId', 'siteId', 'siteVersion', 'connectedParcelIds'])) return false
  if (typeof value.workspaceId !== 'string' || !UUID_PATTERN.test(value.workspaceId)) return false
  if (typeof value.siteId !== 'string' || !UUID_PATTERN.test(value.siteId)) return false
  if (!Number.isInteger(value.siteVersion) || !isFiniteBetween(value.siteVersion, 1, Number.MAX_SAFE_INTEGER)) return false
  if (value.connectedParcelIds !== undefined && (!Array.isArray(value.connectedParcelIds) || value.connectedParcelIds.length > 500 || !value.connectedParcelIds.every((id) => typeof id === 'string' && UUID_PATTERN.test(id)))) return false
  return true
}

function isV2Metric(value: unknown): boolean {
  if (!isRecord(value)) return false
  if (!hasOnlyKeys(value, ['key', 'category', 'label', 'value', 'unit', 'score', 'status', 'source', 'effectiveDate', 'limitation', 'calculationVersion', 'order'])) return false
  if (typeof value.key !== 'string' || !value.key || value.key.length > 240) return false
  if (!isOptionalString(value.category, 240) || typeof value.label !== 'string' || !value.label || value.label.length > 500) return false
  if (!isOptionalString(value.unit, 120) || !isOptionalString(value.status, 120) || !isOptionalString(value.source, 500)) return false
  if (!isOptionalString(value.effectiveDate, 100) || !isOptionalString(value.limitation, 20_000)) return false
  if (typeof value.calculationVersion !== 'string' || !value.calculationVersion || value.calculationVersion.length > 240) return false
  if (value.order !== undefined && (!Number.isInteger(value.order) || !isFiniteBetween(value.order, 0, 10_000))) return false
  if (value.score !== undefined && !isNullableFiniteBetween(value.score, 0, 100)) return false
  if (value.value !== undefined && !isBoundedJsonValue(value.value)) return false
  return true
}

function isV2Evidence(value: unknown): boolean {
  if (!isRecord(value)) return false
  if (!hasOnlyKeys(value, ['key', 'label', 'source', 'sourceUrl', 'effectiveDate', 'confidence', 'limitation', 'evidenceClass', 'observedAt', 'fresh'])) return false
  if (typeof value.key !== 'string' || !value.key || value.key.length > 240) return false
  if (typeof value.label !== 'string' || !value.label || value.label.length > 500 || !isOptionalString(value.source, 500)) return false
  if (!isOptionalString(value.sourceUrl, 5_000) || !isOptionalString(value.effectiveDate, 100) || !isOptionalString(value.limitation, 20_000)) return false
  if (typeof value.evidenceClass !== 'string' || !value.evidenceClass || value.evidenceClass.length > 240) return false
  if (!isIsoTimestamp(value.observedAt)) return false
  if (value.fresh !== undefined && typeof value.fresh !== 'boolean') return false
  if (!isFiniteBetween(value.confidence, 0, 100)) return false
  return true
}

function isV2Component(value: unknown): boolean {
  if (!isRecord(value)) return false
  if (!hasOnlyKeys(value, ['key', 'category', 'label', 'score', 'weight', 'explanation', 'metricReferences'])) return false
  if (typeof value.key !== 'string' || !value.key || value.key.length > 240) return false
  if (!isOptionalString(value.category, 240) || !isOptionalString(value.label, 500)) return false
  if (typeof value.explanation !== 'string' || !value.explanation || value.explanation.length > 20_000) return false
  if (!isNullableFiniteBetween(value.score, 0, 100)) return false
  if (!isFiniteBetween(value.weight, 0, 100)) return false
  if (!Array.isArray(value.metricReferences) || value.metricReferences.length > 100 || !value.metricReferences.every((reference) => isRecord(reference) && isBoundedJsonValue(reference))) return false
  return true
}

export function isV2Enrichment(value: unknown): value is V2AssemblyEnrichment {
  if (!isRecord(value) || value.status !== 'succeeded') return false
  try {
    if (JSON.stringify(value).length > 2_000_000) return false
  } catch {
    return false
  }
  if (!hasOnlyKeys(value, ['jobId', 'status', 'siteSnapshotId', 'siteVersion', 'isCurrentSiteVersion', 'isCurrentInputs', 'intendedUse', 'analyzedParcelIds', 'receivedAt', 'summary', 'metrics', 'evidence', 'score'])) return false
  if (typeof value.jobId !== 'string' || !UUID_PATTERN.test(value.jobId)) return false
  if (typeof value.siteSnapshotId !== 'string' || !UUID_PATTERN.test(value.siteSnapshotId)) return false
  if (!Number.isInteger(value.siteVersion) || !isFiniteBetween(value.siteVersion, 1, Number.MAX_SAFE_INTEGER)) return false
  if (value.isCurrentSiteVersion !== true || value.isCurrentInputs !== true) return false
  if (value.intendedUse !== 'residential') return false
  if (value.analyzedParcelIds !== undefined && (!Array.isArray(value.analyzedParcelIds) || value.analyzedParcelIds.length < 1 || value.analyzedParcelIds.length > 500 || value.analyzedParcelIds.some((id) => typeof id !== 'string' || !UUID_PATTERN.test(id)))) return false
  if (!isIsoTimestamp(value.receivedAt)) return false
  if (!isRecord(value.summary)) return false
  const summary = value.summary
  if (!hasOnlyKeys(summary, ['parcelCount', 'grossGisAcres', 'appraisalAcres', 'ownershipCount', 'isContiguous', 'uniqueConstraintAcres', 'mappedUnconstrainedAcres', 'dataCompleteness', 'isFullSiteAnalysis'])) return false
  if (!Number.isInteger(summary.parcelCount) || !isFiniteBetween(summary.parcelCount, 1, 500)) return false
  for (const field of ['grossGisAcres', 'appraisalAcres', 'uniqueConstraintAcres', 'mappedUnconstrainedAcres']) {
    if (!isNullableFiniteBetween(summary[field], 0, 100_000_000)) return false
  }
  if (!(summary.ownershipCount === null || (Number.isInteger(summary.ownershipCount) && isFiniteBetween(summary.ownershipCount, 0, 1_000_000)))) return false
  if (!(summary.isContiguous === null || typeof summary.isContiguous === 'boolean')) return false
  if (!isFiniteBetween(summary.dataCompleteness, 0, 100)) return false
  if (summary.isFullSiteAnalysis !== true) return false
  if (!Array.isArray(value.metrics) || value.metrics.length > 500 || !value.metrics.every(isV2Metric)) return false
  if (!Array.isArray(value.evidence) || value.evidence.length > 1_000 || !value.evidence.every(isV2Evidence)) return false
  if (!isRecord(value.score)) return false
  const score = value.score
  if (!hasOnlyKeys(score, ['profileKey', 'profileVersion', 'overallScore', 'confidence', 'recommendation', 'components', 'redFlags', 'openQuestions'])) return false
  if (typeof score.profileKey !== 'string' || !score.profileKey || score.profileKey.length > 240) return false
  if (!((typeof score.profileVersion === 'string' && score.profileVersion.length > 0 && score.profileVersion.length <= 240) || (typeof score.profileVersion === 'number' && Number.isFinite(score.profileVersion)))) return false
  if (!isNullableFiniteBetween(score.overallScore, 0, 100) || !isFiniteBetween(score.confidence, 0, 100)) return false
  if (!(score.recommendation === null || (typeof score.recommendation === 'string' && RECOMMENDATIONS.has(score.recommendation)))) return false
  if (!Array.isArray(score.components) || score.components.length > 100 || !score.components.every(isV2Component)) return false
  if (!isStringArray(score.redFlags) || score.redFlags.length > 1_000 || !isStringArray(score.openQuestions) || score.openQuestions.length > 1_000) return false
  return true
}

export function isSavedSiteEnvelope(value: unknown): value is SavedSite {
  if (!isRecord(value)) return false
  if (typeof value.id !== 'string' || !SAVED_SITE_ID_PATTERN.test(value.id)) return false
  if (typeof value.stateCode !== 'string' || !/^[A-Z]{2}$/.test(value.stateCode)) return false
  if (!isRecord(value.coordinates)) return false
  if (!isFiniteBetween(value.coordinates.lat, -90, 90) || !isFiniteBetween(value.coordinates.lng, -180, 180)) return false
  if (!isIsoTimestamp(value.createdAt) || !isIsoTimestamp(value.updatedAt)) return false
  if (!isOptionalEnum(value.stage, SITE_STAGES)) return false
  if (value.parcel !== undefined && !isParcelSnapshot(value.parcel)) return false
  if (value.parcels !== undefined && (!Array.isArray(value.parcels) || value.parcels.length > 500 || !value.parcels.every(isParcelSnapshot))) return false
  if (value.v2Binding !== undefined && !isV2Binding(value.v2Binding)) return false
  if (value.assemblyEnrichment !== undefined && !isV2Enrichment(value.assemblyEnrichment)) return false

  const inputs = value.inputs
  if (!isRecord(inputs)) return false
  for (const field of ['name', 'acres', 'location', 'estimatedPrice', 'zoningNotes', 'notes']) {
    if (typeof inputs[field] !== 'string') return false
  }
  if (typeof inputs.intendedUse !== 'string' || !INTENDED_USES.has(inputs.intendedUse)) return false
  if (value.assemblyEnrichment !== undefined) {
    const enrichment = value.assemblyEnrichment
    if (!isRecord(enrichment)) return false
    if (!isRecord(value.v2Binding)) return false
    if (enrichment.intendedUse !== inputs.intendedUse) return false
    if (enrichment.siteVersion !== value.v2Binding.siteVersion) return false
    const savedParcelCount = Array.isArray(value.parcels) && value.parcels.length ? value.parcels.length : value.parcel ? 1 : 0
    if (!isRecord(enrichment.summary) || enrichment.summary.parcelCount !== savedParcelCount) return false
  }
  if (typeof inputs.roadFrontage !== 'string' || !TRI_STATES.has(inputs.roadFrontage)) return false
  if (typeof inputs.utilitiesNearby !== 'string' || !TRI_STATES.has(inputs.utilitiesNearby)) return false
  if (inputs.proposedUse !== undefined && typeof inputs.proposedUse !== 'string') return false
  if (!isOptionalEnum(inputs.legalAccess, LEGAL_ACCESS)) return false
  if (!isOptionalEnum(inputs.waterPath, WATER_PATHS)) return false
  if (!isOptionalEnum(inputs.wastewaterPath, WASTEWATER_PATHS)) return false
  if (!isOptionalEnum(inputs.electricService, ELECTRIC_SERVICE)) return false

  const analysis = value.analysis
  if (!isRecord(analysis) || !isRecord(analysis.metrics)) return false
  if (!(analysis.finalScore === null || isFiniteBetween(analysis.finalScore, 0, 100))) return false
  if (!(analysis.rawScore === null || isFiniteBetween(analysis.rawScore, 0, 100))) return false
  if (!isFiniteBetween(analysis.scoredWeight, 0, 100)) return false
  if (typeof analysis.verdict !== 'string') return false
  if (typeof analysis.verdictTone !== 'string' || !VERDICT_TONES.has(analysis.verdictTone)) return false
  if (!isFiniteBetween(analysis.confidence, 0, 100)) return false
  if (typeof analysis.confidenceLabel !== 'string') return false
  if (!isFiniteBetween(analysis.confidencePenalty, 0, 100)) return false
  if (!Array.isArray(analysis.hardGates) || typeof analysis.gatedToManual !== 'boolean') return false
  if (!isStringArray(analysis.strengths) || !isStringArray(analysis.redFlags)) return false
  if (!isStringArray(analysis.unknowns) || !isStringArray(analysis.nextSteps)) return false
  return true
}
