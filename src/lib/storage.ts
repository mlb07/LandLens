import { analyzeSite } from '../lib/scoring'
import { isSavedSiteEnvelope, isV2Enrichment } from './siteValidation'
import { analysisForParcelAssembly, parcelsOfSite, sameOrderedParcelIds } from './siteParcels'
import { EMPTY_SITE_INPUTS, type SavedSite } from '../types/site'

const STORAGE_KEY = 'landlens.saved-sites.v2'
const LEGACY_KEY = 'landlens.saved-sites.v1'
const OWNER_STORAGE_PREFIX = 'landlens.saved-sites.owner.v2.'

export function ownerScopedStorageKey(ownerFingerprint: string): string {
  if (!/^[a-f0-9]{16}$/i.test(ownerFingerprint)) {
    throw new Error('Owner fingerprint is invalid.')
  }
  return `${OWNER_STORAGE_PREFIX}${ownerFingerprint.toLowerCase()}`
}

export function hasStoredSites(storageKey = STORAGE_KEY): boolean {
  try {
    return localStorage.getItem(storageKey) !== null
  } catch {
    return false
  }
}

export function clearStoredSites(storageKey = STORAGE_KEY): void {
  try {
    localStorage.removeItem(storageKey)
  } catch {
    // Clearing an optional recovery cache is best-effort.
  }
}

// Detect the old 6-category analysis shape so legacy saved sites can be
// migrated to the new 14-category shape without losing user-entered inputs.
function isLegacyAnalysis(analysis: SavedSite['analysis']): boolean {
  if (!analysis || typeof analysis !== 'object') return true
  const metrics = analysis.metrics as Record<string, unknown> | undefined
  if (!metrics) return true
  // New schema keys categories by 'zoning', 'floodplain', 'wetlands', etc.
  // Old schema used 'flood', 'road', 'demographics', 'environmental', 'manual'.
  return 'flood' in metrics || 'manual' in metrics || !('floodplain' in metrics)
}

export function migrateSite(site: SavedSite): SavedSite {
  const base = {
    ...site,
    stateCode: site.stateCode || 'TX',
    inputs: { ...EMPTY_SITE_INPUTS, ...site.inputs },
  }
  const parcels = parcelsOfSite(base)
  const normalized = {
    ...base,
    parcels,
    parcel: parcels[0] ?? base.parcel,
  }
  const enrichmentIsStale = isV2Enrichment(normalized.assemblyEnrichment) && (
    normalized.assemblyEnrichment.intendedUse !== normalized.inputs.intendedUse ||
    normalized.assemblyEnrichment.summary.parcelCount !== parcels.length ||
    normalized.assemblyEnrichment.siteVersion !== normalized.v2Binding?.siteVersion ||
    !normalized.v2Binding?.connectedParcelIds ||
    !sameOrderedParcelIds(normalized.v2Binding.connectedParcelIds, parcels.map((parcel) => parcel.id)) ||
    !normalized.assemblyEnrichment.analyzedParcelIds ||
    !sameOrderedParcelIds(normalized.assemblyEnrichment.analyzedParcelIds, parcels.map((parcel) => parcel.id))
  )
  const currentEnrichment = enrichmentIsStale ? undefined : normalized.assemblyEnrichment
  const current = enrichmentIsStale ? { ...normalized, assemblyEnrichment: undefined } : normalized
  const enrichmentContext = { intendedUse: current.inputs.intendedUse, siteVersion: current.v2Binding?.siteVersion, parcelIds: parcels.map((parcel) => parcel.id) }
  if (!enrichmentIsStale && !isLegacyAnalysis(current.analysis)) {
    const currentAnalysis = {
      ...current.analysis,
      rawScore: current.analysis.rawScore ?? current.analysis.finalScore ?? null,
    }
    return {
      ...current,
      analysis: analysisForParcelAssembly(currentAnalysis, parcels.length, currentEnrichment, enrichmentContext),
    }
  }
  // We do not retain old official observations on saved sites, so the
  // migrated analysis is recomputed from inputs alone. Opening the site
  // triggers a fresh official-source fetch that repopulates the analysis.
  return {
    ...current,
    analysis: analysisForParcelAssembly(analyzeSite(current.coordinates, current.inputs, undefined, false, null, null), parcels.length, currentEnrichment, enrichmentContext),
  }
}

export function normalizeSites(value: unknown): SavedSite[] {
  if (!Array.isArray(value)) return []
  const normalized: SavedSite[] = []
  for (const candidate of value) {
    if (!candidate || typeof candidate !== 'object') continue
    const raw = candidate as SavedSite & { isSample?: boolean }
    if (
      raw.isSample ||
      typeof raw.id !== 'string' ||
      !/^[A-Za-z0-9_-]{1,100}$/.test(raw.id) ||
      !raw.coordinates ||
      !Number.isFinite(raw.coordinates.lat) ||
      !Number.isFinite(raw.coordinates.lng) ||
      !raw.inputs ||
      typeof raw.inputs !== 'object' ||
      !raw.analysis ||
      typeof raw.analysis !== 'object'
    ) continue
    try {
      const cleanSite = { ...raw }
      delete cleanSite.isSample
      const migrated = migrateSite(cleanSite)
      if (isSavedSiteEnvelope(migrated)) normalized.push(migrated)
    } catch {
      // Skip a single corrupt record rather than discarding the portfolio.
    }
  }
  return normalized
}

export function loadSites(storageKey = STORAGE_KEY): SavedSite[] {
  try {
    const stored = localStorage.getItem(storageKey)
      || (storageKey === STORAGE_KEY ? localStorage.getItem(LEGACY_KEY) : null)
    if (!stored) return []
    const parsed = JSON.parse(stored)
    if (!Array.isArray(parsed)) return []
    const migrated = normalizeSites(parsed)
    // Persist to the v2 key and clear the legacy key only after the new copy
    // is confirmed. Under quota/private-mode failures the legacy record may
    // be the user's only durable copy.
    const migrationWrite = saveSites(migrated, storageKey)
    if (storageKey === STORAGE_KEY && migrationWrite.ok) localStorage.removeItem(LEGACY_KEY)
    return migrated
  } catch {
    // Fall through to a clean portfolio when stored data is malformed or unavailable.
    return []
  }
}

// localStorage has no reliable cross-browser quota API, so we watch the
// serialized payload size ourselves. Most browsers cap an origin at ~5 MB of
// UTF-16 data; we warn well before that so the user can export or prune
// before a save is actually rejected. Size is measured in characters (a
// dependency-free proxy for the real UTF-16 budget), not exact bytes.
export const SOFT_SAVE_LIMIT_CHARS = 4_200_000

export type SaveResult =
  | { ok: true; chars: number; nearLimit: boolean }
  | { ok: false; reason: 'quota' | 'unavailable'; chars: number }

function isQuotaError(error: unknown): boolean {
  return (
    error instanceof DOMException &&
    // Standard, Firefox legacy, and the legacy numeric codes respectively.
    (error.name === 'QuotaExceededError' ||
      error.name === 'NS_ERROR_DOM_QUOTA_REACHED' ||
      error.code === 22 ||
      error.code === 1014)
  )
}

// Persists the portfolio and reports the outcome instead of throwing, so
// callers can tell the user when a save was silently rejected (full storage)
// rather than losing the write with no feedback.
export function saveSites(sites: SavedSite[], storageKey = STORAGE_KEY): SaveResult {
  const payload = JSON.stringify(sites)
  const chars = payload.length
  try {
    localStorage.setItem(storageKey, payload)
    return { ok: true, chars, nearLimit: chars > SOFT_SAVE_LIMIT_CHARS }
  } catch (error) {
    return { ok: false, reason: isQuotaError(error) ? 'quota' : 'unavailable', chars }
  }
}

// Escape hatch for the top-level error fallback: when a corrupt saved record
// keeps crashing the app, the user can clear persisted sites and reload.
export function clearSavedSites() {
  try {
    for (let index = localStorage.length - 1; index >= 0; index -= 1) {
      const key = localStorage.key(index)
      if (
        key === STORAGE_KEY ||
        key === LEGACY_KEY ||
        key === 'landlens.cloud-cache-owner.v1' ||
        key === 'landlens.pending-canonical-deletes.v1' ||
        key?.startsWith(OWNER_STORAGE_PREFIX) ||
        key?.startsWith('landlens.cloud-pending-deletes.v1.') ||
        key?.startsWith('landlens.cloud-migrated.v1.')
      ) localStorage.removeItem(key)
    }
  } catch {
    // The error fallback reloads even when browser storage is unavailable.
  }
}
