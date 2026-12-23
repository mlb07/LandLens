import type { SavedSite } from '../types/site'
import { deleteCanonicalV2Site, isV2SiteBinding } from './v2Api'

const PENDING_CANONICAL_DELETES_KEY = 'landlens.pending-canonical-deletes.v1'

function pendingKey(site: SavedSite): string | undefined {
  const binding = site.v2Binding
  return isV2SiteBinding(binding) ? `${site.id}\u0000${binding.workspaceId}\u0000${binding.siteId}` : undefined
}

function loadPending(): Set<string> {
  try {
    const value = JSON.parse(localStorage.getItem(PENDING_CANONICAL_DELETES_KEY) ?? '[]')
    return new Set(Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : [])
  } catch {
    return new Set()
  }
}

function savePending(values: Set<string>): boolean {
  try {
    if (values.size) localStorage.setItem(PENDING_CANONICAL_DELETES_KEY, JSON.stringify([...values]))
    else localStorage.removeItem(PENDING_CANONICAL_DELETES_KEY)
    return true
  } catch {
    return false
  }
}

/**
 * Deletes remote canonical data before changing the local/private portfolio.
 * A remote failure rejects before `persist` is called, which keeps the user's
 * local and D1 records available for a safe retry.
 */
export async function deleteSavedSiteEverywhere(
  site: SavedSite,
  currentSites: SavedSite[],
  persist: (next: SavedSite[]) => boolean | Promise<boolean>,
  deleteCanonical: typeof deleteCanonicalV2Site = deleteCanonicalV2Site,
): Promise<boolean> {
  const key = pendingKey(site)
  const pending = loadPending()
  if (isV2SiteBinding(site.v2Binding)) {
    const resuming = Boolean(key && pending.has(key))
    if (resuming) await deleteCanonical(site.v2Binding, site.id, undefined, true)
    else await deleteCanonical(site.v2Binding, site.id)
    if (key) {
      pending.add(key)
      // The API DELETE is idempotent for an authorized workspace, so a
      // storage-disabled browser can still safely retry even when this local
      // recovery hint cannot be written.
      savePending(pending)
    }
  }
  const persisted = await persist(currentSites.filter((candidate) => candidate.id !== site.id))
  if (persisted && key) {
    pending.delete(key)
    savePending(pending)
  }
  return persisted
}
