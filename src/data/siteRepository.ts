import { normalizeSites } from '../lib/storage'
import type { SavedSite } from '../types/site'

export interface CloudSiteRecord {
  site: SavedSite
  revision: number
  operation?: {
    operationId: string
    operation: CloudSiteOperation
    expectedRevision: number
  }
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
  const body = await response.json() as { records?: Array<{ site?: unknown; revision?: unknown; operation?: unknown }>; ownerFingerprint?: unknown }
  if (!Array.isArray(body.records) || typeof body.ownerFingerprint !== 'string' || !/^[0-9a-f]{16}$/.test(body.ownerFingerprint)) {
    throw new Error('Portfolio service returned an invalid response.')
  }
  const records: CloudSiteRecord[] = []
  for (const record of body.records) {
    const [site] = normalizeSites([record.site])
    if (!site || !Number.isInteger(record.revision) || (record.revision as number) < 1) continue
    const operation = record.operation
    if (operation !== undefined && !(
      operation &&
      typeof operation === 'object' &&
      typeof (operation as { operationId?: unknown }).operationId === 'string' &&
      /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test((operation as { operationId: string }).operationId) &&
      ((operation as { operation?: unknown }).operation === 'delete' || (operation as { operation?: unknown }).operation === 'canonical-sync') &&
      Number.isInteger((operation as { expectedRevision?: unknown }).expectedRevision) &&
      ((operation as { expectedRevision: number }).expectedRevision > 0)
    )) throw new Error('Portfolio service returned an invalid saved-site operation.')
    records.push({
      site,
      revision: record.revision as number,
      ...(operation === undefined ? {} : { operation: operation as CloudSiteRecord['operation'] }),
    })
  }
  return { records, ownerFingerprint: body.ownerFingerprint }
}

export type CloudSiteOperation = 'delete' | 'canonical-sync'

export async function beginCloudSiteOperation(
  siteId: string,
  expectedRevision: number,
  operation: CloudSiteOperation,
  operationId: string,
): Promise<void> {
  const response = await fetch(`/api/sites/${encodeURIComponent(siteId)}/operations`, {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ operation, operationId, expectedRevision }),
  })
  if (!response.ok) throw await responseError(response)
}

export async function finishCloudSiteOperation(siteId: string, operationId: string): Promise<void> {
  const response = await fetch(`/api/sites/${encodeURIComponent(siteId)}/operations/${encodeURIComponent(operationId)}`, {
    method: 'DELETE',
    credentials: 'same-origin',
  })
  if (!response.ok) throw await responseError(response)
}

export async function putCloudSite(site: SavedSite, expectedRevision: number, operationId?: string): Promise<CloudSiteRecord> {
  const response = await fetch(`/api/sites/${encodeURIComponent(site.id)}`, {
    method: 'PUT',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ site, expectedRevision, ...(operationId ? { operationId } : {}) }),
  })
  if (!response.ok) throw await responseError(response)
  const body = await response.json() as { site?: unknown; revision?: unknown }
  const [stored] = normalizeSites([body.site])
  if (!stored || !Number.isInteger(body.revision)) throw new Error('Portfolio service returned an invalid saved site.')
  return { site: stored, revision: body.revision as number }
}

export async function deleteCloudSite(siteId: string, expectedRevision: number, operationId?: string): Promise<void> {
  const query = new URLSearchParams({ expectedRevision: String(expectedRevision) })
  if (operationId) query.set('operationId', operationId)
  const response = await fetch(`/api/sites/${encodeURIComponent(siteId)}?${query}`, {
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
