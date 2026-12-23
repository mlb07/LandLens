import { randomUUID } from 'node:crypto'
import { chmod, readFile, rename, writeFile } from 'node:fs/promises'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { LOCAL_V2_IDENTITY_HEADER, LOCAL_V2_IDENTITY_SUBJECT } from '../shared/local-v2-dev.mjs'

const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i
const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..')

export function requireLoopbackOrigin(raw, label) {
  const url = new URL(raw)
  if (url.protocol !== 'http:' || !['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname)) {
    throw new Error(`${label} must be an http:// loopback origin; received ${raw}`)
  }
  if (url.pathname !== '/' || url.search || url.hash || url.username || url.password) {
    throw new Error(`${label} must contain only a loopback origin; received ${raw}`)
  }
  return url.origin
}

export function requireLocalPostgresUrl(raw) {
  const url = new URL(raw)
  if (
    !['postgresql:', 'postgresql+asyncpg:'].includes(url.protocol)
    || !['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname)
  ) {
    throw new Error('LANDLENS_DATABASE_URL must point to PostgreSQL on this computer.')
  }
  if (url.search || url.hash || !url.pathname || url.pathname === '/') {
    throw new Error('LANDLENS_DATABASE_URL must name a local PostgreSQL database.')
  }
  return raw
}

export function configuredWorkspaceId(contents) {
  const match = contents.match(/^VITE_V2_WORKSPACE_ID\s*=\s*([^#\r\n]+)\s*$/m)
  const value = match?.[1]?.trim()
  return value && UUID_PATTERN.test(value) ? value.toLowerCase() : undefined
}

export function updateLocalEnv(contents, frontendOrigin, workspaceId) {
  const replacements = new Map([
    ['VITE_V2_API_URL', frontendOrigin],
    ['VITE_V2_WORKSPACE_ID', workspaceId],
  ])
  const seen = new Set()
  const lines = contents.split(/\r?\n/).flatMap((line) => {
    const match = line.match(/^\s*(VITE_V2_API_URL|VITE_V2_WORKSPACE_ID)\s*=/)
    if (!match) return [line]
    const key = match[1]
    if (seen.has(key)) return []
    seen.add(key)
    return [`${key}=${replacements.get(key)}`]
  })
  if (contents && !contents.endsWith('\n')) lines.push('')
  if (!seen.has('VITE_V2_API_URL')) lines.push(`VITE_V2_API_URL=${frontendOrigin}`)
  if (!seen.has('VITE_V2_WORKSPACE_ID')) lines.push(`VITE_V2_WORKSPACE_ID=${workspaceId}`)
  return `${lines.join('\n').replace(/^\n+/, '').replace(/\n+$/, '')}\n`
}

export function localViteEnvironment(inherited, configured) {
  return {
    ...inherited,
    LANDLENS_ENABLE_LOCAL_V2_BRIDGE: '1',
    LANDLENS_LOCAL_V2_API_URL: configured.apiOrigin,
    VITE_V2_API_URL: configured.frontendOrigin,
    VITE_V2_WORKSPACE_ID: configured.workspaceId,
  }
}

async function responseDetail(response) {
  const body = await response.json().catch(() => undefined)
  return typeof body?.detail === 'string' ? body.detail : typeof body?.error === 'string' ? body.error : `HTTP ${response.status}`
}

export async function ensureLocalWorkspace(apiOrigin, previousWorkspaceId, fetchImpl = fetch) {
  const headers = { [LOCAL_V2_IDENTITY_HEADER]: LOCAL_V2_IDENTITY_SUBJECT }
  if (previousWorkspaceId) {
    const existing = await fetchImpl(`${apiOrigin}/api/v2/workspaces/${previousWorkspaceId}/sites?limit=1`, { headers })
    if (existing.ok) return previousWorkspaceId
    if (existing.status === 401) {
      throw new Error('FastAPI is running without the trusted local identity header configuration.')
    }
    if (![403, 404].includes(existing.status)) {
      throw new Error(`Could not validate the existing local workspace: ${await responseDetail(existing)}`)
    }
  }

  const suffix = randomUUID().replaceAll('-', '').slice(0, 12)
  const created = await fetchImpl(`${apiOrigin}/api/v2/workspaces`, {
    method: 'POST',
    headers: { ...headers, 'Content-Type': 'application/json' },
    body: JSON.stringify({ name: 'LandLens local development', slug: `landlens-local-${suffix}` }),
  })
  if (!created.ok) throw new Error(`Could not create the local workspace: ${await responseDetail(created)}`)
  const body = await created.json()
  if (typeof body?.id !== 'string' || !UUID_PATTERN.test(body.id)) {
    throw new Error('The local API created a workspace without returning a valid UUID.')
  }
  return body.id.toLowerCase()
}

export async function bootstrapLocalV2({
  apiOrigin = 'http://127.0.0.1:8000',
  frontendOrigin = 'http://127.0.0.1:5173',
  envPath = resolve(ROOT, '.env.development.local'),
  fetchImpl = fetch,
} = {}) {
  const safeApiOrigin = requireLoopbackOrigin(apiOrigin, 'LANDLENS_LOCAL_V2_API_URL')
  const safeFrontendOrigin = requireLoopbackOrigin(frontendOrigin, 'LANDLENS_LOCAL_FRONTEND_URL')
  const health = await fetchImpl(`${safeApiOrigin}/health`)
  if (!health.ok) throw new Error(`Local PostGIS/API health check failed: ${await responseDetail(health)}`)

  const existing = await readFile(envPath, 'utf8').catch((error) => {
    if (error?.code === 'ENOENT') return ''
    throw error
  })
  const workspaceId = await ensureLocalWorkspace(safeApiOrigin, configuredWorkspaceId(existing), fetchImpl)
  const output = updateLocalEnv(existing, safeFrontendOrigin, workspaceId)
  const temporary = `${envPath}.${process.pid}.${randomUUID()}.tmp`
  await writeFile(temporary, output, { encoding: 'utf8', mode: 0o600, flag: 'wx' })
  await rename(temporary, envPath)
  await chmod(envPath, 0o600)
  return { apiOrigin: safeApiOrigin, frontendOrigin: safeFrontendOrigin, workspaceId, envPath }
}
