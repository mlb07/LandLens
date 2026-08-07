import { normalizeSites } from '../lib/storage'
import type { SavedSite } from '../types/site'

export interface CloudSiteRecord {
  site: SavedSite
  revision: number
}

export interface CloudPortfolio {
  records: CloudSiteRecord[]
  ownerFingerprint: string
}

export class SiteConflictError extends Error {
  readonly currentRevision?: number

  constructor(currentRevision?: number) {
    super('This saved site changed in another session. Refresh the portfolio before editing it again.')
    this.name = 'SiteConflictError'
    this.currentRevision = currentRevision
  }
}

async function responseError(response: Response): Promise<Error> {
  if (response.status === 409) {
    const body = await response.json().catch(() => ({})) as { currentRevision?: number }
    return new SiteConflictError(body.currentRevision)
  }
  const body = await response.json().catch(() => ({})) as { error?: string }
  return new Error(body.error || `Portfolio service returned ${response.status}.`)
}

export async function listCloudSites(signal?: AbortSignal): Promise<CloudPortfolio> {
  const response = await fetch('/api/sites', { credentials: 'same-origin', signal })
  if (!response.ok) throw await responseError(response)
  const body = await response.json() as { records?: Array<{ site?: unknown; revision?: unknown }>; ownerFingerprint?: unknown }
  if (!Array.isArray(body.records) || typeof body.ownerFingerprint !== 'string') throw new Error('Portfolio service returned an invalid response.')
  const records: CloudSiteRecord[] = []
  for (const record of body.records) {
    const [site] = normalizeSites([record.site])
    if (!site || !Number.isInteger(record.revision) || (record.revision as number) < 1) continue
    records.push({ site, revision: record.revision as number })
  }
  return { records, ownerFingerprint: body.ownerFingerprint }
}

export async function putCloudSite(site: SavedSite, expectedRevision: number): Promise<CloudSiteRecord> {
  const response = await fetch(`/api/sites/${encodeURIComponent(site.id)}`, {
    method: 'PUT',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ site, expectedRevision }),
  })
  if (!response.ok) throw await responseError(response)
  const body = await response.json() as { site?: unknown; revision?: unknown }
  const [stored] = normalizeSites([body.site])
  if (!stored || !Number.isInteger(body.revision)) throw new Error('Portfolio service returned an invalid saved site.')
  return { site: stored, revision: body.revision as number }
}

export async function deleteCloudSite(siteId: string, expectedRevision: number): Promise<void> {
  const response = await fetch(`/api/sites/${encodeURIComponent(siteId)}?expectedRevision=${expectedRevision}`, {
    method: 'DELETE',
    credentials: 'same-origin',
  })
  if (!response.ok) throw await responseError(response)
}

export function mergeSitesByUpdatedAt(primary: SavedSite[], secondary: SavedSite[]): SavedSite[] {
  const merged = new Map<string, SavedSite>()
  for (const site of [...secondary, ...primary]) {
    const existing = merged.get(site.id)
    if (!existing || site.updatedAt.localeCompare(existing.updatedAt) >= 0) merged.set(site.id, site)
  }
  return Array.from(merged.values()).sort((a, b) => b.updatedAt.localeCompare(a.updatedAt))
}
