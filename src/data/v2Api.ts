import { parcelsOfSite } from '../lib/siteParcels'
import { isV2Enrichment } from '../lib/siteValidation'
import type { SavedSite, V2AssemblyEnrichment, V2AssemblyEvidence, V2AssemblyMetric, V2AssemblyScoreComponent, V2SiteBinding } from '../types/site'

export interface V2ScreenerFilters {
  stateCode: string
  countyFips: string
  minAcres?: number
  maxAcres?: number
  maxFloodwayPct?: number
  maxFloodplainPct?: number
  maxWetlandsPct?: number
  maxHighSlopePct?: number
  maxArterialDistanceMiles?: number
  schoolDistrict?: string
  mudStatus?: string
  ccnStatus?: string
  likelyUnimproved?: boolean
  minCompleteness?: number
  limit?: number
  offset?: number
}

export interface V2ScreenerMetric {
  key: string
  label: string
  value: string | number | boolean | null
  unit?: string
  source?: string
  effectiveDate?: string
  computedAt?: string
  freshness?: 'current' | 'unknown'
  limitation?: string
}

export interface V2ScreenerParcel {
  id: string
  stateCode: string
  countyFips: string
  parcelIdentifier?: string
  situsAddress?: string
  gisAcres?: number
  appraisalAcres?: number
  centroid?: { lat: number; lng: number }
  metrics: V2ScreenerMetric[]
  dataCompleteness: number
  /** Computation timestamp only; this is not a dataset effective date. */
  precomputedAt?: string
  provenance: Array<{
    datasetName: string
    publisher?: string
    sourceUrl?: string
    effectiveDate?: string
    limitation?: string
  }>
}

export interface V2ScreenerResponse {
  items: V2ScreenerParcel[]
  total: number
  limit: number
  offset: number
}

export interface V2EnrichmentAttempt {
  status: string
  jobId?: string
  siteVersion?: number
  complete?: V2AssemblyEnrichment
  message: string
}

const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i

export function isCanonicalParcelId(value: string): boolean {
  return UUID_PATTERN.test(value)
}

async function stableClientSiteId(savedSiteId: string): Promise<string> {
  if (UUID_PATTERN.test(savedSiteId)) return savedSiteId.toLowerCase()
  if (!globalThis.crypto?.subtle) throw new Error('This browser cannot derive the stable canonical id required for a legacy saved site.')
  const bytes = new Uint8Array(await globalThis.crypto.subtle.digest('SHA-256', new TextEncoder().encode(`landlens:v2:client-site:${savedSiteId}`))).slice(0, 16)
  // RFC 4122 variant with UUIDv8 custom/version bits. The SHA-256 namespace
  // makes this deterministic across retries without exposing a spoofable auth identity.
  bytes[6] = (bytes[6] & 0x0f) | 0x80
  bytes[8] = (bytes[8] & 0x3f) | 0x80
  const hex = Array.from(bytes, (value) => value.toString(16).padStart(2, '0')).join('')
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`
}

function text(value: unknown): string | undefined {
  return typeof value === 'string' && value.trim() ? value.trim() : undefined
}

function number(value: unknown): number | undefined {
  if (value === null || value === undefined || value === '') return undefined
  if (typeof value !== 'number' && typeof value !== 'string') return undefined
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed : undefined
}

function record(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : {}
}

function array(value: unknown): unknown[] {
  return Array.isArray(value) ? value : []
}

export function getV2ApiBase(): string | null {
  const configured = (import.meta.env.VITE_V2_API_URL as string | undefined)?.trim().replace(/\/+$/, '')
  return configured || null
}

export function getConfiguredV2WorkspaceId(): string | null {
  const workspaceId = (import.meta.env.VITE_V2_WORKSPACE_ID as string | undefined)?.trim()
  return workspaceId && UUID_PATTERN.test(workspaceId) ? workspaceId : null
}

export function isV2SiteBinding(value: unknown): value is V2SiteBinding {
  const item = record(value)
  return UUID_PATTERN.test(text(item.workspaceId) ?? '') && UUID_PATTERN.test(text(item.siteId) ?? '') && Number.isInteger(item.siteVersion) && Number(item.siteVersion) > 0 &&
    (item.connectedParcelIds === undefined || (Array.isArray(item.connectedParcelIds) && item.connectedParcelIds.every((id) => typeof id === 'string' && UUID_PATTERN.test(id))))
}

function apiUrl(path: string): string {
  const base = getV2ApiBase()
  if (!base) throw new Error('LandLens V2 is not configured. Set VITE_V2_API_URL to the canonical API or application bridge.')
  return base.endsWith('/api/v2') && path.startsWith('/api/v2/') ? `${base}${path.slice('/api/v2'.length)}` : `${base}${path}`
}

function publicApiUrl(path: string): string {
  return getV2ApiBase() ? apiUrl(path) : path
}

async function apiResponse(response: Response): Promise<unknown> {
  const body = await response.json().catch(() => undefined)
  if (!response.ok) {
    const rawDetail = record(body).detail
    const detail = text(rawDetail) || array(rawDetail).map((item) => text(record(item).msg) || text(record(item).message)).filter(Boolean).join('; ') || text(record(body).error)
    if (response.status === 401) throw new Error('The canonical workspace requires an authenticated same-origin session.')
    if (response.status === 403 || response.status === 404) throw new Error('This account cannot access the linked canonical workspace site.')
    throw new Error(detail || `The canonical V2 service returned ${response.status}.`)
  }
  return body
}

function addNumber(params: URLSearchParams, name: string, value: number | undefined) {
  if (value !== undefined && Number.isFinite(value)) params.set(name, String(value))
}

function normalizeCentroid(value: unknown): { lat: number; lng: number } | undefined {
  const item = record(value)
  const coordinates = Array.isArray(item.coordinates) ? item.coordinates : undefined
  const lat = number(item.lat) ?? (coordinates ? number(coordinates[1]) : undefined)
  const lng = number(item.lng) ?? number(item.lon) ?? (coordinates ? number(coordinates[0]) : undefined)
  return lat !== undefined && lng !== undefined && lat >= -90 && lat <= 90 && lng >= -180 && lng <= 180 ? { lat, lng } : undefined
}

function boundedJson(value: unknown, maximumCharacters = 20_000): Record<string, unknown> | unknown[] | undefined {
  if (!value || typeof value !== 'object') return undefined
  try {
    const serialized = JSON.stringify(value)
    if (serialized.length > maximumCharacters) return undefined
    const parsed = JSON.parse(serialized)
    const state = { nodes: 0 }
    const isBounded = (candidate: unknown, depth: number): boolean => {
      state.nodes += 1
      if (state.nodes > 500 || depth > 8) return false
      if (candidate === null || typeof candidate === 'boolean') return true
      if (typeof candidate === 'number') return Number.isFinite(candidate)
      if (typeof candidate === 'string') return candidate.length <= 5_000
      if (Array.isArray(candidate)) return candidate.length <= 100 && candidate.every((entry) => isBounded(entry, depth + 1))
      if (!candidate || typeof candidate !== 'object') return false
      const entries = Object.entries(candidate as Record<string, unknown>)
      return entries.length <= 100 && entries.every(([key, entry]) => key.length <= 240 && isBounded(entry, depth + 1))
    }
    return parsed && typeof parsed === 'object' && isBounded(parsed, 0) ? parsed as Record<string, unknown> | unknown[] : undefined
  } catch {
    return undefined
  }
}

function normalizeScreenerMetrics(value: unknown): V2ScreenerMetric[] {
  if (Array.isArray(value)) return value.flatMap((raw, index) => {
    const item = record(raw)
    const key = text(item.key) || text(item.metric_key) || text(item.category) || `metric-${index + 1}`
    const numericValue = number(item.numeric_value ?? item.numericValue)
    const textValue = text(item.text_value) || text(item.textValue)
    const jsonValue = boundedJson(item.json_value ?? item.jsonValue)
    const directValue = item.value === null || ['string', 'number', 'boolean'].includes(typeof item.value) ? item.value as V2ScreenerMetric['value'] : null
    const metricValue = numericValue ?? textValue ?? (jsonValue === undefined ? directValue : JSON.stringify(jsonValue))
    const freshness = text(item.freshness)
    return [{
      key,
      label: text(item.label) || key.replaceAll('_', ' '),
      value: metricValue,
      unit: text(item.unit),
      source: text(item.source) || text(item.dataset_name),
      effectiveDate: text(item.effective_date),
      computedAt: text(item.computed_at),
      freshness: freshness === 'current' || freshness === 'unknown' ? freshness : undefined,
      limitation: text(item.limitation) || text(item.limitations),
    }]
  })
  return Object.entries(record(value)).map(([key, raw]) => {
    const item = record(raw)
    const structured = Object.keys(item).length > 0
    const numericValue = number(item.numeric_value ?? item.numericValue)
    const textValue = text(item.text_value) || text(item.textValue)
    const jsonValue = boundedJson(item.json_value ?? item.jsonValue)
    const candidate = structured ? item.value : raw
    const directValue = candidate === null || ['string', 'number', 'boolean'].includes(typeof candidate) ? candidate as V2ScreenerMetric['value'] : null
    const freshness = text(item.freshness)
    return {
      key,
      label: text(item.label) || key.replaceAll('_', ' '),
      value: numericValue ?? textValue ?? (jsonValue === undefined ? directValue : JSON.stringify(jsonValue)),
      unit: text(item.unit),
      source: text(item.source) || text(item.dataset_name),
      effectiveDate: text(item.effective_date),
      computedAt: text(item.computed_at),
      freshness: freshness === 'current' || freshness === 'unknown' ? freshness : undefined,
      limitation: text(item.limitation) || text(item.limitations),
    }
  })
}

function normalizeProvenance(value: unknown): V2ScreenerParcel['provenance'] {
  const values = Array.isArray(value) ? value : Object.keys(record(value)).length ? [value] : []
  if (!values.length) return [{
    datasetName: 'Canonical metric result',
    limitation: 'Dataset-level provenance and effective dates are not included in the screener list response. Review canonical evidence before relying on a metric.',
  }]
  return values.map((raw) => {
    const item = record(raw)
    return {
      datasetName: text(item.dataset_name) || text(item.datasetName) || text(item.source) || 'Canonical dataset',
      publisher: text(item.publisher),
      sourceUrl: text(item.source_url) || text(item.sourceUrl),
      effectiveDate: text(item.effective_date) || text(item.effectiveDate),
      limitation: text(item.limitations) || text(item.limitation),
    }
  })
}

function normalizeScreenerParcel(raw: unknown): V2ScreenerParcel | null {
  const result = record(raw)
  const nestedParcel = record(result.parcel)
  const item = Object.keys(nestedParcel).length ? nestedParcel : result
  const id = text(item.id)
  const stateCode = text(item.state_code) || text(item.stateCode)
  const countyFips = text(item.county_fips) || text(item.countyFips)
  if (!id || !UUID_PATTERN.test(id) || !stateCode || !/^[A-Z]{2}$/.test(stateCode) || !countyFips || !/^\d{5}$/.test(countyFips)) return null
  const identifier = record(item.primary_identifier ?? item.primaryIdentifier)
  const effectiveDate = text(item.effective_date) || text(item.effectiveDate)
  const completenessValue = number(result.data_completeness ?? result.dataCompleteness ?? item.data_completeness ?? item.dataCompleteness) ?? 0
  if (completenessValue < 0 || completenessValue > 1) return null
  const completeness = completenessValue <= 1 ? completenessValue * 100 : completenessValue
  const gisAcres = number(item.gis_acres ?? item.gisAcres)
  const appraisalAcres = number(item.appraisal_acres ?? item.appraisalAcres)
  if ((gisAcres !== undefined && gisAcres < 0) || (appraisalAcres !== undefined && appraisalAcres < 0)) return null
  const rawCentroid = item.centroid
  const centroid = normalizeCentroid(rawCentroid)
  if (rawCentroid !== undefined && rawCentroid !== null && !centroid) return null
  const metricsValue = result.metrics ?? item.metrics ?? {
    mapped_unconstrained_acres: result.mapped_unconstrained_acres,
    unique_constraint_percent: result.unique_constraint_percent,
  }
  return {
    id,
    stateCode,
    countyFips,
    parcelIdentifier: text(identifier.identifier) || text(item.parcel_identifier),
    situsAddress: text(item.situs_address) || text(item.situsAddress),
    gisAcres,
    appraisalAcres,
    centroid,
    metrics: normalizeScreenerMetrics(metricsValue),
    dataCompleteness: completeness,
    precomputedAt: text(result.precomputed_at) || text(result.precomputedAt),
    provenance: normalizeProvenance(result.provenance ?? item.provenance ?? (effectiveDate ? { dataset_name: 'Canonical parcel record', effective_date: effectiveDate } : undefined)),
  }
}

export async function screenV2Parcels(filters: V2ScreenerFilters, signal?: AbortSignal): Promise<V2ScreenerResponse> {
  const params = new URLSearchParams()
  if (filters.stateCode.trim()) params.set('state_code', filters.stateCode.trim().toUpperCase())
  if (filters.countyFips.trim()) params.set('county_fips', filters.countyFips.trim())
  addNumber(params, 'min_acres', filters.minAcres)
  addNumber(params, 'max_acres', filters.maxAcres)
  addNumber(params, 'max_floodway_pct', filters.maxFloodwayPct)
  addNumber(params, 'max_floodplain_pct', filters.maxFloodplainPct)
  addNumber(params, 'max_wetlands_pct', filters.maxWetlandsPct)
  addNumber(params, 'max_high_slope_pct', filters.maxHighSlopePct)
  addNumber(params, 'max_arterial_distance_miles', filters.maxArterialDistanceMiles)
  if (filters.schoolDistrict?.trim()) params.set('school_district', filters.schoolDistrict.trim())
  if (filters.mudStatus?.trim()) params.set('mud_status', filters.mudStatus.trim())
  if (filters.ccnStatus?.trim()) params.set('ccn_status', filters.ccnStatus.trim())
  if (filters.likelyUnimproved !== undefined) params.set('likely_unimproved', String(filters.likelyUnimproved))
  addNumber(params, 'min_completeness', filters.minCompleteness && filters.minCompleteness > 0
    ? filters.minCompleteness / 100
    : undefined)
  params.set('limit', String(filters.limit ?? 50))
  params.set('offset', String(filters.offset ?? 0))
  const response = await fetch(publicApiUrl(`/api/v2/parcels/screener?${params}`), { signal, credentials: 'same-origin' })
  const body = record(await apiResponse(response))
  const items = array(body.items).flatMap((item) => {
    const normalized = normalizeScreenerParcel(item)
    return normalized ? [normalized] : []
  })
  const total = number(body.total)
  const limit = number(body.limit)
  const offset = number(body.offset)
  return {
    items,
    total: Number.isSafeInteger(total) && total! >= 0 && total! <= 1_000_000_000 ? total! : items.length,
    limit: Number.isSafeInteger(limit) && limit! >= 1 && limit! <= 200 ? limit! : Math.max(1, Math.min(200, filters.limit ?? 50)),
    offset: Number.isSafeInteger(offset) && offset! >= 0 && offset! <= 1_000_000_000 ? offset! : Math.max(0, Math.min(1_000_000_000, filters.offset ?? 0)),
  }
}

function entries(value: unknown): Array<Record<string, unknown>> {
  if (Array.isArray(value)) return value.map(record).filter((item) => Object.keys(item).length > 0)
  return Object.entries(record(value)).map(([key, raw]) => ({ key, ...record(raw) }))
}

function normalizeAssemblyMetrics(value: unknown): V2AssemblyMetric[] {
  return entries(value).slice(0, 500).flatMap((item, index) => {
    const key = text(item.key) || text(item.metric_key) || text(item.category)
    if (!key) return []
    const numericValue = number(item.numeric_value ?? item.numericValue)
    const textValue = text(item.text_value) || text(item.textValue)
    const jsonValue = boundedJson(item.json_value ?? item.jsonValue)
    const directValue = typeof item.value === 'number' || typeof item.value === 'string' || typeof item.value === 'boolean' ? item.value : boundedJson(item.value)
    const metricValue = numericValue ?? textValue ?? jsonValue ?? directValue ?? null
    return [{
      key,
      category: text(item.category),
      label: text(item.label) || key.replaceAll('_', ' '),
      value: metricValue as V2AssemblyMetric['value'],
      unit: text(item.unit) ?? null,
      score: number(item.score) ?? null,
      status: text(item.status),
      source: text(item.source),
      effectiveDate: text(item.effective_date) || text(item.effectiveDate) || null,
      limitation: text(item.limitation) || text(item.limitations) || null,
      calculationVersion: text(item.calculation_version) || text(item.calculationVersion),
      order: index,
    }]
  })
}

function normalizeAssemblyEvidence(value: unknown): V2AssemblyEvidence[] {
  return entries(value).slice(0, 1_000).flatMap((item, index) => {
    const key = text(item.key) || text(item.fact_type) || text(item.factType) || `evidence-${index + 1}`
    const confidenceRaw = number(item.confidence)
    const confidence = confidenceRaw === undefined ? null : confidenceRaw <= 1 ? confidenceRaw * 100 : confidenceRaw
    return [{
      key,
      label: text(item.label) || key.replaceAll('_', ' '),
      source: text(item.source),
      sourceUrl: text(item.source_url) || text(item.sourceUrl),
      effectiveDate: text(item.effective_date) || text(item.effectiveDate) || null,
      confidence,
      limitation: text(item.limitation) || text(item.limitations) || null,
      evidenceClass: text(item.evidence_class) || text(item.evidenceClass),
      observedAt: text(item.observed_at) || text(item.observedAt),
      fresh: typeof item.fresh === 'boolean' ? item.fresh : undefined,
    }]
  })
}

function normalizeAssemblyComponents(value: unknown): V2AssemblyScoreComponent[] {
  return entries(value).slice(0, 100).flatMap((item) => {
    const key = text(item.key) || text(item.category)
    if (!key) return []
    const weightRaw = number(item.weight)
    const metricReferences = array(item.metric_references ?? item.metricReferences).slice(0, 100).flatMap((reference) => {
      const bounded = boundedJson(reference, 2_000)
      return bounded === undefined ? [] : [bounded]
    })
    return [{
      key,
      category: text(item.category) || key,
      label: text(item.label) || key.replaceAll('_', ' '),
      score: number(item.score) ?? null,
      weight: weightRaw === undefined ? null : weightRaw <= 1 ? weightRaw * 100 : weightRaw,
      explanation: text(item.explanation) || 'No component explanation published.',
      metricReferences,
    }]
  })
}

export function parseCompleteV2Enrichment(raw: unknown, expectedParcelCount: number, expectedSiteVersion: number, analyzedParcelIds?: string[]): V2EnrichmentAttempt {
  const body = record(raw)
  const job = record(body.job)
  const status = text(body.status) || text(job.status) || 'unknown'
  const jobId = text(body.job_id) || text(body.jobId) || text(job.id) || text(job.job_id)
  const siteVersion = number(body.site_version ?? body.siteVersion)
  const currentSiteVersion = number(body.current_site_version ?? body.currentSiteVersion)
  const isCurrentSiteVersion = body.is_current_site_version ?? body.isCurrentSiteVersion
  const isCurrentInputs = body.is_current_inputs ?? body.isCurrentInputs
  const snapshotId = text(body.site_snapshot_id) || text(body.siteSnapshotId)
  const summary = record(body.summary)
  const parcelCount = number(summary.parcel_count ?? summary.parcelCount)
  if (status !== 'succeeded') return { status, jobId, siteVersion, message: status === 'pending' || status === 'queued' || status === 'running' ? 'Assembly enrichment is still processing. Refresh the saved site when it finishes.' : `Assembly enrichment returned status “${status}”.` }
  if (!jobId || !UUID_PATTERN.test(jobId)) return { status, jobId, siteVersion, message: 'The completed response did not identify a canonical enrichment job.' }
  if (!snapshotId || !UUID_PATTERN.test(snapshotId)) return { status, jobId, siteVersion, message: 'The completed response did not identify a canonical site snapshot.' }
  if (!Number.isInteger(siteVersion) || siteVersion !== expectedSiteVersion) return { status, jobId, siteVersion, message: `The canonical result analyzed site version ${siteVersion ?? 'unknown'}, but the verified membership is version ${expectedSiteVersion}. No stale result was applied.` }
  if (!Number.isInteger(currentSiteVersion) || currentSiteVersion !== expectedSiteVersion) return { status, jobId, siteVersion, message: `The canonical service reports current site version ${currentSiteVersion ?? 'unknown'}, but the verified membership is version ${expectedSiteVersion}. No stale result was applied.` }
  if (isCurrentSiteVersion !== true) return { status, jobId, siteVersion, message: 'The canonical service did not affirm that this result covers the current site membership version. No stale result was applied.' }
  if (isCurrentInputs !== true) return { status, jobId, siteVersion, message: 'The canonical service reported stale spatial inputs or artifacts. Refresh canonical data before applying this result.' }
  if (parcelCount !== expectedParcelCount) return { status, jobId, siteVersion, message: `The canonical result covers ${parcelCount ?? 'an unknown number of'} parcels, but this saved assembly contains ${expectedParcelCount}. No site-wide result was applied.` }
  const fullSite = summary.is_full_site_analysis ?? summary.isFullSiteAnalysis
  if (fullSite !== true) return { status, jobId, siteVersion, message: fullSite === false ? 'The canonical response explicitly identifies this as a partial-site analysis. No assembly-wide result was applied.' : 'The completed response did not affirm that it covers the full canonical site. No assembly-wide result was applied.' }
  const score = record(body.score)
  const scoreProfile = text(score.profile_key) || text(score.profileKey) || text(score.profile)
  if (!scoreProfile || !Array.isArray(score.components) || number(score.confidence) === undefined || !('recommendation' in score) || !('overall_score' in score || 'overallScore' in score)) return { status, jobId, siteVersion, message: 'The completed response did not include a valid complete-site score object.' }
  const completenessRaw = number(summary.data_completeness ?? summary.dataCompleteness)
  if (completenessRaw === undefined || completenessRaw < 0 || completenessRaw > 1) return { status, jobId, siteVersion, message: 'The completed response did not provide valid 0–1 assembly data completeness.' }
  const grossGisAcres = number(summary.gross_gis_acres ?? summary.grossGisAcres)
  if (grossGisAcres === undefined || grossGisAcres <= 0) return { status, jobId, siteVersion, message: 'The completed response did not provide valid positive gross GIS acreage.' }
  const completeness = completenessRaw <= 1 ? completenessRaw * 100 : completenessRaw
  const recommendation = text(score.recommendation)
  if (recommendation && !['advance', 'hold', 'reject'].includes(recommendation)) return { status, jobId, siteVersion, message: 'The completed response contained an unsupported recommendation.' }
  const confidenceRaw = number(score.confidence) ?? completenessRaw
  if (confidenceRaw < 0 || confidenceRaw > 1) return { status, jobId, siteVersion, message: 'The completed response did not provide valid 0–1 score confidence.' }
  const confidence = confidenceRaw <= 1 ? confidenceRaw * 100 : confidenceRaw
  const stringList = (value: unknown, objectKey: string): string[] => array(value).flatMap((item) => {
    if (typeof item === 'string' && item.trim()) return [item.trim()]
    const candidate = text(record(item)[objectKey]) || text(record(item).message) || text(record(item).text)
    return candidate ? [candidate] : []
  })
  const complete: V2AssemblyEnrichment = {
    jobId,
    status: 'succeeded',
    siteSnapshotId: snapshotId,
    siteVersion,
    isCurrentSiteVersion: true,
    isCurrentInputs: true,
    intendedUse: 'residential',
    analyzedParcelIds: analyzedParcelIds?.map((id) => id.toLowerCase()),
    receivedAt: new Date().toISOString(),
    summary: {
      parcelCount,
      grossGisAcres,
      appraisalAcres: number(summary.appraisal_acres ?? summary.appraisalAcres) ?? null,
      ownershipCount: number(summary.ownership_count ?? summary.ownershipCount) ?? null,
      isContiguous: typeof (summary.is_contiguous ?? summary.isContiguous) === 'boolean' ? (summary.is_contiguous ?? summary.isContiguous) as boolean : null,
      uniqueConstraintAcres: number(summary.unique_constraint_acres ?? summary.uniqueConstraintAcres) ?? null,
      mappedUnconstrainedAcres: number(summary.mapped_unconstrained_acres ?? summary.mappedUnconstrainedAcres) ?? null,
      dataCompleteness: completeness,
      isFullSiteAnalysis: true,
    },
    metrics: normalizeAssemblyMetrics(body.metrics),
    evidence: normalizeAssemblyEvidence(body.evidence),
    score: {
      profileKey: scoreProfile,
      profileVersion: text(score.profile_version) || number(score.profile_version) || text(score.profileVersion) || number(score.profileVersion) || text(body.calculation_version) || 'unknown',
      overallScore: number(score.overall_score ?? score.overallScore) ?? null,
      confidence: Math.max(0, Math.min(100, confidence)),
      recommendation: (recommendation || null) as V2AssemblyEnrichment['score']['recommendation'],
      components: normalizeAssemblyComponents(score.components),
      redFlags: stringList(score.red_flags ?? score.redFlags, 'message'),
      openQuestions: stringList(score.open_questions ?? score.openQuestions, 'question'),
    },
  }
  if (!isV2Enrichment(complete)) return { status, jobId, siteVersion, message: 'The completed response contained invalid or out-of-range complete-site metrics, evidence, or score fields.' }
  return { status, jobId, siteVersion, complete, message: 'Assembly-wide enrichment is complete.' }
}

function assertWorkspaceRequest(binding: V2SiteBinding) {
  if (!isV2SiteBinding(binding)) throw new Error('This saved site does not have an explicit canonical workspace/site/version link.')
}

function workspaceApiUrl(path: string): string {
  return path
}

export async function requestV2AssemblyEnrichment(binding: V2SiteBinding, parcelIds: string[], signal?: AbortSignal): Promise<V2EnrichmentAttempt> {
  assertWorkspaceRequest(binding)
  const response = await fetch(workspaceApiUrl(`/api/v2/workspaces/${binding.workspaceId}/sites/${binding.siteId}/enrich`), {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ expected_site_version: binding.siteVersion, calculation_version: 'residential-v2.1', score_profile_key: 'residential-greenfield' }),
    signal,
  })
  return parseCompleteV2Enrichment(await apiResponse(response), parcelIds.length, binding.siteVersion, parcelIds)
}

export async function getLatestV2AssemblyEnrichment(binding: V2SiteBinding, parcelCount: number, signal?: AbortSignal): Promise<V2EnrichmentAttempt> {
  assertWorkspaceRequest(binding)
  const response = await fetch(workspaceApiUrl(`/api/v2/workspaces/${binding.workspaceId}/sites/${binding.siteId}/enrichment/latest`), { credentials: 'same-origin', signal })
  if (response.status === 404) return { status: 'not-found', message: 'No assembly-wide enrichment exists for this canonical site yet.' }
  const analyzedParcelIds = binding.connectedParcelIds?.length === parcelCount ? binding.connectedParcelIds : undefined
  return parseCompleteV2Enrichment(await apiResponse(response), parcelCount, binding.siteVersion, analyzedParcelIds)
}

/**
 * Permanently deletes an explicitly linked canonical site. The browser never
 * treats a missing/forbidden remote site as success: callers can therefore
 * leave the private local/D1 portfolio untouched when this request fails.
 */
export async function deleteCanonicalV2Site(
  binding: V2SiteBinding,
  savedSiteId: string,
  signal?: AbortSignal,
  alreadyDeleted = false,
): Promise<void> {
  assertWorkspaceRequest(binding)
  const expectedClientSiteId = await stableClientSiteId(savedSiteId)
  const query = new URLSearchParams({ expected_client_site_id: expectedClientSiteId })
  const response = await fetch(workspaceApiUrl(`/api/v2/workspaces/${binding.workspaceId}/sites/${binding.siteId}?${query}`), {
    method: 'DELETE',
    credentials: 'same-origin',
    signal,
  })
  // A retry is idempotent only after this client has durably recorded that the
  // exact scoped deletion already succeeded. Never hide an initial 404, which
  // could mean a wrong workspace/site binding or missing authorization.
  if (alreadyDeleted && response.status === 404) return
  await apiResponse(response)
}

interface CanonicalSiteRead {
  id: string
  workspaceId: string
  clientSiteId?: string
  name: string
  intendedUse: string
  version: number
  parcels: string[]
  hasStaleParcelSnapshots: boolean
  staleParcelIds: string[]
}

function parseCanonicalSite(value: unknown): CanonicalSiteRead {
  const item = record(value)
  const id = text(item.id)
  const workspaceId = text(item.workspace_id) || text(item.workspaceId)
  const clientSiteId = text(item.client_site_id) || text(item.clientSiteId)
  const name = text(item.name)
  const intendedUse = text(item.intended_use) || text(item.intendedUse)
  const version = number(item.version)
  if (!id || !workspaceId || !name || !intendedUse || !UUID_PATTERN.test(id) || !UUID_PATTERN.test(workspaceId) || (clientSiteId !== undefined && !UUID_PATTERN.test(clientSiteId)) || !version || !Number.isInteger(version)) {
    throw new Error('The canonical site response was incomplete.')
  }
  const parcels = array(item.parcels).map((raw) => {
    const parcel = record(raw)
    const parcelId = text(parcel.parcel_id) || text(parcel.parcelId)
    const order = number(parcel.inclusion_order ?? parcel.inclusionOrder) ?? Number.MAX_SAFE_INTEGER
    return { parcelId, order }
  }).filter((item): item is { parcelId: string; order: number } => Boolean(item.parcelId && UUID_PATTERN.test(item.parcelId))).sort((a, b) => a.order - b.order).map((item) => item.parcelId)
  const staleRaw = item.has_stale_parcel_snapshots ?? item.hasStaleParcelSnapshots
  const hasStaleParcelSnapshots = staleRaw === true
  if (staleRaw !== undefined && typeof staleRaw !== 'boolean') throw new Error('The canonical site returned an invalid parcel-snapshot freshness state.')
  const staleParcelIds = array(item.stale_parcel_ids ?? item.staleParcelIds).map(text).filter((parcelId): parcelId is string => Boolean(parcelId))
  if (staleParcelIds.some((parcelId) => !UUID_PATTERN.test(parcelId)) || (hasStaleParcelSnapshots && staleParcelIds.length === 0)) {
    throw new Error('The canonical site returned invalid stale parcel-snapshot identifiers.')
  }
  return { id, workspaceId, clientSiteId, name, intendedUse, version, parcels, hasStaleParcelSnapshots, staleParcelIds }
}

async function getCanonicalSite(binding: V2SiteBinding, signal?: AbortSignal): Promise<CanonicalSiteRead> {
  const response = await fetch(workspaceApiUrl(`/api/v2/workspaces/${binding.workspaceId}/sites/${binding.siteId}`), { credentials: 'same-origin', signal })
  const site = parseCanonicalSite(await apiResponse(response))
  if (site.id !== binding.siteId || site.workspaceId !== binding.workspaceId) throw new Error('The canonical response did not match the explicitly linked workspace site.')
  return site
}

async function createCanonicalSite(site: SavedSite, workspaceId: string, signal?: AbortSignal): Promise<CanonicalSiteRead> {
  const clientSiteId = await stableClientSiteId(site.id)
  const response = await fetch(workspaceApiUrl(`/api/v2/workspaces/${workspaceId}/sites`), {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      client_site_id: clientSiteId,
      name: site.inputs.name || 'Untitled LandLens site',
      stage: site.stage === 'diligence' ? 'diligence' : 'screening',
      intended_use: site.inputs.intendedUse,
      notes: site.inputs.notes || null,
    }),
    signal,
  })
  const created = parseCanonicalSite(await apiResponse(response))
  if (created.workspaceId !== workspaceId) throw new Error('The created canonical site did not belong to the configured workspace.')
  if (created.clientSiteId !== clientSiteId) throw new Error('The canonical site response did not echo the saved site idempotency key.')
  return created
}

async function patchCanonicalSiteMetadata(binding: V2SiteBinding, canonical: CanonicalSiteRead, site: SavedSite, signal?: AbortSignal): Promise<CanonicalSiteRead> {
  const desiredName = site.inputs.name.trim() || 'Untitled LandLens site'
  const desiredUse = site.inputs.intendedUse
  if (canonical.name === desiredName && canonical.intendedUse === desiredUse) return canonical
  let current = canonical
  for (let attempt = 0; attempt < 2; attempt += 1) {
    const response = await fetch(workspaceApiUrl(`/api/v2/workspaces/${binding.workspaceId}/sites/${binding.siteId}`), {
      method: 'PATCH',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name: desiredName, intended_use: desiredUse, expected_version: current.version }),
      signal,
    })
    if (response.status !== 409) {
      const updated = parseCanonicalSite(await apiResponse(response))
      if (updated.id !== binding.siteId || updated.workspaceId !== binding.workspaceId) throw new Error('The canonical metadata response did not match the explicitly linked workspace site.')
      return updated
    }
    current = await getCanonicalSite({ ...binding, siteVersion: current.version }, signal)
    if (current.name === desiredName && current.intendedUse === desiredUse) return current
  }
  throw new Error('The canonical site changed while its name or intended use was being synchronized. Retry enrichment from the latest saved site.')
}

async function addCanonicalParcel(binding: V2SiteBinding, parcelId: string, order: number, signal?: AbortSignal): Promise<CanonicalSiteRead> {
  const response = await fetch(workspaceApiUrl(`/api/v2/workspaces/${binding.workspaceId}/sites/${binding.siteId}/parcels/${parcelId}`), {
    method: 'PUT',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ inclusion_order: order, expected_site_version: binding.siteVersion }),
    signal,
  })
  if (response.status === 409) return getCanonicalSite(binding, signal)
  return parseCanonicalSite(await apiResponse(response))
}

async function removeCanonicalParcel(binding: V2SiteBinding, parcelId: string, signal?: AbortSignal): Promise<CanonicalSiteRead> {
  const params = new URLSearchParams({ expected_site_version: String(binding.siteVersion) })
  const response = await fetch(workspaceApiUrl(`/api/v2/workspaces/${binding.workspaceId}/sites/${binding.siteId}/parcels/${parcelId}?${params}`), {
    method: 'DELETE', credentials: 'same-origin', signal,
  })
  if (response.status === 409) return getCanonicalSite(binding, signal)
  return parseCanonicalSite(await apiResponse(response))
}

async function refreshCanonicalParcelSnapshots(binding: V2SiteBinding, canonical: CanonicalSiteRead, signal?: AbortSignal): Promise<CanonicalSiteRead> {
  if (!canonical.hasStaleParcelSnapshots) return canonical
  let current = canonical
  for (let attempt = 0; attempt < 2; attempt += 1) {
    const response = await fetch(workspaceApiUrl(`/api/v2/workspaces/${binding.workspaceId}/sites/${binding.siteId}/parcels/refresh-current`), {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ expected_site_version: current.version }),
      signal,
    })
    if (response.status !== 409) {
      const refreshed = parseCanonicalSite(await apiResponse(response))
      if (refreshed.id !== binding.siteId || refreshed.workspaceId !== binding.workspaceId) throw new Error('The canonical snapshot-refresh response did not match the explicitly linked workspace site.')
      if (refreshed.hasStaleParcelSnapshots) throw new Error('Canonical parcel snapshots remain stale after refresh; no enrichment was requested.')
      return refreshed
    }
    current = await getCanonicalSite({ ...binding, siteVersion: current.version }, signal)
    if (!current.hasStaleParcelSnapshots) return current
  }
  throw new Error('The canonical site changed while parcel snapshots were being refreshed. Retry enrichment from the latest saved site.')
}

export interface V2ConnectionProgress {
  binding: V2SiteBinding
  message: string
}

/**
 * Creates/resumes an explicit canonical site, synchronizes exact membership,
 * and then requests complete-site enrichment. The caller persists every
 * binding update so a partial network failure can resume without duplication.
 */
export async function connectAndEnrichV2Site(
  site: SavedSite,
  onProgress: (progress: V2ConnectionProgress) => void | Promise<void>,
  signal?: AbortSignal,
): Promise<{ binding: V2SiteBinding; attempt: V2EnrichmentAttempt }> {
  const existingBinding = isV2SiteBinding(site.v2Binding) ? site.v2Binding : undefined
  if (site.inputs.intendedUse !== 'residential' && !existingBinding) throw new Error('The current canonical enrichment profile supports residential sites only. Change the intended use to residential or wait for a matching V2 profile.')
  const workspaceId = site.v2Binding?.workspaceId ?? getConfiguredV2WorkspaceId()
  if (!workspaceId) throw new Error('Set VITE_V2_WORKSPACE_ID to an authorized canonical workspace before connecting saved assemblies.')
  const parcelIds = parcelsOfSite(site).map((parcel) => parcel.id)
  if (parcelIds.length < 1) throw new Error('Canonical enrichment requires at least one saved parcel.')
  const nonCanonical = parcelIds.filter((id) => !isCanonicalParcelId(id))
  if (nonCanonical.length) throw new Error(`${nonCanonical.length} parcel${nonCanonical.length === 1 ? '' : 's'} still use a legacy source ID. Resolve every parcel through canonical lookup before connecting this assembly.`)

  let canonical: CanonicalSiteRead
  if (existingBinding) {
    canonical = await getCanonicalSite(existingBinding, signal)
    const expectedClientSiteId = await stableClientSiteId(site.id)
    if (canonical.clientSiteId !== expectedClientSiteId) {
      throw new Error('The linked canonical site identity does not match this saved site. No canonical details or parcel memberships were changed.')
    }
  } else {
    canonical = await createCanonicalSite(site, workspaceId, signal)
  }
  canonical = await patchCanonicalSiteMetadata({ workspaceId: canonical.workspaceId, siteId: canonical.id, siteVersion: canonical.version }, canonical, site, signal)
  let binding: V2SiteBinding = { workspaceId: canonical.workspaceId, siteId: canonical.id, siteVersion: canonical.version, connectedParcelIds: canonical.parcels }
  await onProgress({ binding, message: canonical.parcels.length ? 'Canonical site details synchronized; resuming membership…' : 'Canonical site details synchronized; connecting parcels…' })
  if (site.inputs.intendedUse !== 'residential') throw new Error('Canonical site details were synchronized, but the current enrichment profile supports residential sites only. No residential score was requested or applied.')

  for (const removedId of canonical.parcels.filter((id) => !parcelIds.includes(id))) {
    let retries = 0
    while (canonical.parcels.includes(removedId)) {
      if (retries++ >= 3) throw new Error(`Could not remove stale canonical parcel ${removedId}; retry site synchronization.`)
      canonical = await removeCanonicalParcel(binding, removedId, signal)
      binding = { ...binding, siteVersion: canonical.version, connectedParcelIds: canonical.parcels }
      await onProgress({ binding, message: `Removed stale canonical membership; ${canonical.parcels.length}/${parcelIds.length} parcels connected.` })
    }
  }
  for (let order = 0; order < parcelIds.length; order += 1) {
    const parcelId = parcelIds[order]
    let retries = 0
    while (!canonical.parcels.includes(parcelId)) {
      if (retries++ >= 3) throw new Error(`Could not connect canonical parcel ${parcelId}; retry site synchronization.`)
      canonical = await addCanonicalParcel(binding, parcelId, order, signal)
      binding = { ...binding, siteVersion: canonical.version, connectedParcelIds: canonical.parcels }
      await onProgress({ binding, message: `${canonical.parcels.length}/${parcelIds.length} parcels connected to the canonical site.` })
    }
  }
  if (canonical.parcels.length === parcelIds.length && canonical.parcels.some((id, index) => id !== parcelIds[index])) {
    await onProgress({ binding, message: 'Canonical membership is complete; synchronizing parcel order…' })
    for (const parcelId of [...canonical.parcels]) {
      let retries = 0
      while (canonical.parcels.includes(parcelId)) {
        if (retries++ >= 3) throw new Error('Could not synchronize canonical parcel order; retry site synchronization.')
        canonical = await removeCanonicalParcel(binding, parcelId, signal)
        binding = { ...binding, siteVersion: canonical.version, connectedParcelIds: canonical.parcels }
        await onProgress({ binding, message: `Reordering canonical assembly; ${canonical.parcels.length} existing memberships remain.` })
      }
    }
    for (let order = 0; order < parcelIds.length; order += 1) {
      const parcelId = parcelIds[order]
      let retries = 0
      while (!canonical.parcels.includes(parcelId)) {
        if (retries++ >= 3) throw new Error('Could not synchronize canonical parcel order; retry site synchronization.')
        canonical = await addCanonicalParcel(binding, parcelId, order, signal)
        binding = { ...binding, siteVersion: canonical.version, connectedParcelIds: canonical.parcels }
        await onProgress({ binding, message: `Reordering canonical assembly; ${canonical.parcels.length}/${parcelIds.length} parcels connected.` })
      }
    }
  }
  canonical = await getCanonicalSite(binding, signal)
  binding = { ...binding, siteVersion: canonical.version, connectedParcelIds: canonical.parcels }
  const missing = parcelIds.filter((id) => !canonical.parcels.includes(id))
  const extra = canonical.parcels.filter((id) => !parcelIds.includes(id))
  const wrongOrder = canonical.parcels.some((id, index) => id !== parcelIds[index])
  if (missing.length || extra.length || wrongOrder) throw new Error('Canonical site membership does not exactly match the saved ordered assembly. Retry synchronization before enrichment.')

  if (canonical.hasStaleParcelSnapshots) {
    await onProgress({ binding, message: `Refreshing ${canonical.staleParcelIds.length} stale canonical parcel snapshot${canonical.staleParcelIds.length === 1 ? '' : 's'}…` })
    canonical = await refreshCanonicalParcelSnapshots(binding, canonical, signal)
    binding = { ...binding, siteVersion: canonical.version, connectedParcelIds: canonical.parcels }
    await onProgress({ binding, message: 'Canonical parcel snapshots refreshed; requesting assembly-wide enrichment…' })
  } else {
    await onProgress({ binding, message: 'Canonical membership and parcel snapshots verified; requesting assembly-wide enrichment…' })
  }

  const attempt = await requestV2AssemblyEnrichment(binding, parcelIds, signal)
  if (attempt.complete) binding = { ...binding, siteVersion: attempt.complete.siteVersion }
  return { binding, attempt }
}
