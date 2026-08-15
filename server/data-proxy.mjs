import { createServer } from 'node:http'
import { approvedProviderTarget } from '../shared/provider-policy.mjs'

const port = Number(process.env.PORT || 8787)
const ttlMs = Number(process.env.LANDLENS_CACHE_TTL_MS || 300_000)
const maxCacheEntries = Number(process.env.LANDLENS_CACHE_MAX_ENTRIES || 1_000)
const maxCacheBytes = Number(process.env.LANDLENS_CACHE_MAX_BYTES || 16_000_000)
const maxResponseBytes = Number(process.env.LANDLENS_PROXY_MAX_RESPONSE_BYTES || 8_000_000)
const allowedOrigin = process.env.LANDLENS_ALLOWED_ORIGIN || 'http://localhost:5173'
const listenHost = process.env.LANDLENS_PROXY_HOST || '127.0.0.1'
const cache = new Map()
let cacheBytes = 0
const clients = new Map()
let server

function setCors(req, res) {
  const origin = req.headers.origin
  if (origin && (allowedOrigin === '*' || origin === allowedOrigin)) res.setHeader('Access-Control-Allow-Origin', origin)
  res.setHeader('Vary', 'Origin')
  res.setHeader('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
  res.setHeader('Access-Control-Allow-Headers', 'Content-Type, Accept-Language')
}

function send(res, status, body, headers = {}) {
  res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', ...headers })
  res.end(JSON.stringify(body))
}

function readBody(req) {
  return new Promise((resolve, reject) => {
    let body = ''
    req.on('data', (chunk) => {
      body += chunk
      if (body.length > 200_000) reject(new Error('Request body exceeds 200 KB'))
    })
    req.on('end', () => resolve(body))
    req.on('error', reject)
  })
}

async function readBoundedResponse(response) {
  const contentLength = response.headers.get('content-length')
  if (contentLength !== null) {
    const declared = Number(contentLength)
    if (!Number.isSafeInteger(declared) || declared < 0) throw new Error('Provider returned an invalid content length')
    if (declared > maxResponseBytes) throw new Error('Provider response exceeds 8 MB')
  }
  if (!response.body) return ''
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let bytes = 0
  let text = ''
  while (true) {
    const { done, value } = await reader.read()
    if (done) break
    bytes += value.byteLength
    if (bytes > maxResponseBytes) {
      await reader.cancel()
      throw new Error('Provider response exceeds 8 MB')
    }
    text += decoder.decode(value, { stream: true })
  }
  return text + decoder.decode()
}

function setCache(cacheKey, data, byteSize) {
  const prior = cache.get(cacheKey)
  if (prior) cacheBytes -= prior.byteSize
  cache.set(cacheKey, { data, byteSize, expiresAt: Date.now() + ttlMs })
  cacheBytes += byteSize
  while (cache.size > maxCacheEntries || cacheBytes > maxCacheBytes) {
    const oldestKey = cache.keys().next().value
    const oldest = cache.get(oldestKey)
    if (oldest) cacheBytes -= oldest.byteSize
    cache.delete(oldestKey)
  }
}

function allowRequest(req) {
  const now = Date.now()
  const key = req.socket.remoteAddress || 'unknown'
  const entry = clients.get(key) || { startedAt: now, count: 0 }
  if (now - entry.startedAt > 60_000) Object.assign(entry, { startedAt: now, count: 0 })
  entry.count += 1
  clients.set(key, entry)
  return entry.count <= 120
}

function targetFrom(req) {
  const target = new URL(req.url, `http://${req.headers.host}`).searchParams.get('url')
  return approvedProviderTarget(target || '', req.method)
}

export function createDataProxyServer(upstreamFetch = fetch) {
  return createServer(async (req, res) => {
  setCors(req, res)
  if (req.method === 'OPTIONS') return res.writeHead(204).end()
  if (req.url?.startsWith('/health')) return send(res, 200, { ok: true, cacheEntries: cache.size })
  if (!req.url?.startsWith('/api/data')) return send(res, 404, { error: 'Not found' })
  if (!['GET', 'POST'].includes(req.method || '')) return send(res, 405, { error: 'Method not allowed' })
  const origin = req.headers.origin
  if (req.method === 'POST' && origin !== allowedOrigin) return send(res, 403, { error: 'Cross-origin mutations are not allowed' })
  if (!allowRequest(req)) return send(res, 429, { error: 'Rate limit exceeded; retry in one minute' })

  try {
    const target = targetFrom(req)
    const body = req.method === 'POST' ? await readBody(req) : ''
    if (req.method === 'POST') {
      const contentType = String(req.headers['content-type'] || '').toLowerCase()
      if (!contentType.startsWith('application/json')) throw new Error('POST content type must be application/json')
      const parsedBody = JSON.parse(body)
      if (
        !parsedBody || typeof parsedBody !== 'object' || Array.isArray(parsedBody) ||
        Object.keys(parsedBody).some((key) => key !== 'query') ||
        typeof parsedBody.query !== 'string' || !parsedBody.query.trim() || parsedBody.query.length > 190_000
      ) throw new Error('POST body must contain only one non-empty query string')
    }
    const cacheKey = `${req.method}:${target}:${body}`
    const hit = cache.get(cacheKey)
    if (hit && hit.expiresAt > Date.now()) return send(res, 200, hit.data, { 'X-LandLens-Cache': 'HIT' })

    const response = await upstreamFetch(target, {
      method: req.method,
      headers: {
        Accept: 'application/json',
        ...(target.hostname === 'nominatim.openstreetmap.org'
          ? { 'User-Agent': 'LandLens/1.0 (+https://github.com/mlb07/LandLens)' }
          : {}),
        ...(req.headers['accept-language'] ? { 'Accept-Language': req.headers['accept-language'] } : {}),
        ...(req.method === 'POST' ? { 'Content-Type': 'application/json' } : {}),
      },
      ...(req.method === 'POST' ? { body } : {}),
      redirect: 'manual',
      signal: AbortSignal.timeout(25_000),
    })
    if (response.status >= 300 && response.status < 400) throw new Error('Provider redirects are not followed')
    const text = await readBoundedResponse(response)
    let data
    try { data = JSON.parse(text) } catch { throw new Error('Provider did not return JSON') }
    if (!response.ok) return send(res, response.status, data)
    setCache(cacheKey, data, new TextEncoder().encode(text).byteLength)
    return send(res, 200, data, { 'X-LandLens-Cache': 'MISS' })
  } catch (error) {
    return send(res, 400, { error: error instanceof Error ? error.message : 'Proxy request failed' })
  }
  })
}

if (process.env.NODE_ENV !== 'test') {
  server = createDataProxyServer().listen(port, listenHost, () => console.log(`LandLens data proxy listening on ${listenHost}:${port}`))
}

export function closeDataProxy() {
  server?.close()
}
