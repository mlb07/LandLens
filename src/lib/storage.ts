import { analyzeSite } from '../lib/scoring'
import { isSavedSiteEnvelope } from './siteValidation'
import { analysisForParcelAssembly, parcelsOfSite } from './siteParcels'
import { EMPTY_SITE_INPUTS, type SavedSite } from '../types/site'

const STORAGE_KEY = 'landlens.saved-sites.v2'
const LEGACY_KEY = 'landlens.saved-sites.v1'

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
  if (!isLegacyAnalysis(normalized.analysis)) {
    const currentAnalysis = {
      ...normalized.analysis,
      rawScore: normalized.analysis.rawScore ?? normalized.analysis.finalScore ?? null,
    }
    return {
      ...normalized,
      analysis: analysisForParcelAssembly(currentAnalysis, parcels.length),
    }
  }
  // We do not retain old official observations on saved sites, so the
  // migrated analysis is recomputed from inputs alone. Opening the site
  // triggers a fresh official-source fetch that repopulates the analysis.
  return {
    ...normalized,
    analysis: analysisForParcelAssembly(analyzeSite(normalized.coordinates, normalized.inputs, undefined, false, null, null), parcels.length),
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

export function loadSites(): SavedSite[] {
  try {
    const stored = localStorage.getItem(STORAGE_KEY) || localStorage.getItem(LEGACY_KEY)
    if (!stored) return []
    const parsed = JSON.parse(stored)
    if (!Array.isArray(parsed)) return []
    const migrated = normalizeSites(parsed)
    // Persist to the v2 key and clear the legacy key only after the new copy
    // is confirmed. Under quota/private-mode failures the legacy record may
    // be the user's only durable copy.
    const migrationWrite = saveSites(migrated)
    if (migrationWrite.ok) localStorage.removeItem(LEGACY_KEY)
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
export function saveSites(sites: SavedSite[]): SaveResult {
  const payload = JSON.stringify(sites)
  const chars = payload.length
  try {
    localStorage.setItem(STORAGE_KEY, payload)
    return { ok: true, chars, nearLimit: chars > SOFT_SAVE_LIMIT_CHARS }
  } catch (error) {
    return { ok: false, reason: isQuotaError(error) ? 'quota' : 'unavailable', chars }
  }
}

// Escape hatch for the top-level error fallback: when a corrupt saved record
// keeps crashing the app, the user can clear persisted sites and reload.
export function clearSavedSites() {
  localStorage.removeItem(STORAGE_KEY)
  localStorage.removeItem(LEGACY_KEY)
}
