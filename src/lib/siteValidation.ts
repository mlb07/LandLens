import type { SavedSite } from '../types/site'

export const SAVED_SITE_ID_PATTERN = /^[A-Za-z0-9_-]{1,100}$/

const INTENDED_USES = new Set(['residential', 'commercial', 'mixed-use', 'industrial', 'other'])
const TRI_STATES = new Set(['yes', 'no', 'unknown'])
const LEGAL_ACCESS = new Set(['public-frontage', 'recorded-easement', 'none', 'unknown'])
const WATER_PATHS = new Set(['public-water', 'private-well', 'none', 'unknown'])
const WASTEWATER_PATHS = new Set(['public-sewer', 'septic', 'none', 'unknown'])
const ELECTRIC_SERVICE = new Set(['capacity-confirmed', 'nearby', 'unavailable', 'unknown'])
const SITE_STAGES = new Set(['new', 'shortlist', 'diligence', 'hold', 'reject'])
const VERDICT_TONES = new Set(['strong', 'interesting', 'research', 'weak', 'manual'])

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

  const inputs = value.inputs
  if (!isRecord(inputs)) return false
  for (const field of ['name', 'acres', 'location', 'estimatedPrice', 'zoningNotes', 'notes']) {
    if (typeof inputs[field] !== 'string') return false
  }
  if (typeof inputs.intendedUse !== 'string' || !INTENDED_USES.has(inputs.intendedUse)) return false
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
