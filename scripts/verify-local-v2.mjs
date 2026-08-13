import { randomUUID } from 'node:crypto'
import { readFile } from 'node:fs/promises'
import { resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { configuredWorkspaceId, requireLoopbackOrigin } from './local-v2-bootstrap.mjs'
import { LOCAL_V2_IDENTITY_HEADER } from '../shared/local-v2-dev.mjs'

const root = resolve(fileURLToPath(new URL('..', import.meta.url)))
const contents = await readFile(resolve(root, '.env.development.local'), 'utf8')
const workspaceId = configuredWorkspaceId(contents)
if (!workspaceId) throw new Error('Run `npm run dev:v2` first so the local workspace is configured.')

const readSetting = (key, fallback) => contents.match(new RegExp(`^${key}\\s*=\\s*([^#\\r\\n]+)\\s*$`, 'm'))?.[1]?.trim() || fallback
const frontendOrigin = requireLoopbackOrigin(readSetting('VITE_V2_API_URL', 'http://127.0.0.1:5173'), 'VITE_V2_API_URL')
const apiOrigin = requireLoopbackOrigin(process.env.LANDLENS_LOCAL_V2_API_URL || 'http://127.0.0.1:8000', 'LANDLENS_LOCAL_V2_API_URL')
const spoofedHeaders = { [LOCAL_V2_IDENTITY_HEADER]: 'spoofed-browser-subject' }

async function json(response, operation) {
  const body = await response.json().catch(() => undefined)
  if (!response.ok) {
    const detail = typeof body?.detail === 'string' ? body.detail : typeof body?.error === 'string' ? body.error : `HTTP ${response.status}`
    throw new Error(`${operation} failed: ${detail}`)
  }
  return body
}

await json(await fetch(`${apiOrigin}/health`), 'Direct API health check')

const query = new URLSearchParams({ state_code: 'TX', county_fips: '48157', limit: '1', offset: '0' })
const anonymous = await json(await fetch(`${apiOrigin}/api/v2/parcels/screener?${query}`), 'Anonymous canonical screener')
const parcel = Array.isArray(anonymous.items) ? anonymous.items[0]?.parcel ?? anonymous.items[0] : undefined
if (typeof parcel?.id !== 'string') {
  throw new Error('Fort Bend has no indexed parcel result. Ingest approved parcel artifacts and refresh parcel metrics before end-to-end verification.')
}
const exact = await json(await fetch(`${apiOrigin}/api/v2/parcels/${encodeURIComponent(parcel.id)}`), 'Anonymous exact-parcel lookup')
if (exact.id?.toLowerCase() !== parcel.id.toLowerCase()) throw new Error('Exact-parcel verification returned a different canonical ID.')

const bridgedList = await json(await fetch(`${frontendOrigin}/api/v2/workspaces/${workspaceId}/sites?limit=1`, {
  headers: spoofedHeaders,
}), 'Same-origin workspace bridge')
if (!Array.isArray(bridgedList.items)) throw new Error('The workspace bridge returned an invalid site list.')

const clientSiteId = randomUUID()
let siteId
try {
  const created = await json(await fetch(`${frontendOrigin}/api/v2/workspaces/${workspaceId}/sites`, {
    method: 'POST',
    headers: { ...spoofedHeaders, 'Content-Type': 'application/json' },
    body: JSON.stringify({
      client_site_id: clientSiteId,
      name: 'Local V2 integration verification',
      stage: 'screening',
      intended_use: 'residential',
    }),
  }), 'Canonical site creation')
  siteId = created.id

  const connected = await json(await fetch(`${frontendOrigin}/api/v2/workspaces/${workspaceId}/sites/${siteId}/parcels/${parcel.id}`, {
    method: 'PUT',
    headers: { ...spoofedHeaders, 'Content-Type': 'application/json' },
    body: JSON.stringify({ inclusion_order: 0, expected_site_version: created.version }),
  }), 'Canonical parcel connection')

  const enrichment = await json(await fetch(`${frontendOrigin}/api/v2/workspaces/${workspaceId}/sites/${siteId}/enrich`, {
    method: 'POST',
    headers: { ...spoofedHeaders, 'Content-Type': 'application/json' },
    body: JSON.stringify({
      expected_site_version: connected.version,
      calculation_version: 'residential-v2.1',
      score_profile_key: 'residential-greenfield',
    }),
  }), 'Canonical assembly enrichment')
  if (enrichment.status !== 'succeeded' || enrichment.is_current_site_version !== true || enrichment.is_current_inputs !== true) {
    throw new Error('Canonical enrichment did not affirm a successful current-site/current-input result.')
  }
  console.log(`Local V2 end-to-end verification passed for canonical parcel ${parcel.id}.`)
} finally {
  if (siteId) {
    const queryDelete = new URLSearchParams({ expected_client_site_id: clientSiteId })
    const deleted = await fetch(`${frontendOrigin}/api/v2/workspaces/${workspaceId}/sites/${siteId}?${queryDelete}`, {
      method: 'DELETE', headers: spoofedHeaders,
    })
    if (!deleted.ok) console.error(`Warning: verification site cleanup returned HTTP ${deleted.status}.`)
  }
}
