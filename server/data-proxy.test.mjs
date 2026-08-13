import { afterEach, describe, expect, it, vi } from 'vitest'
import { createDataProxyServer } from './data-proxy.mjs'

let server

afterEach(async () => {
  vi.restoreAllMocks()
  if (server) await new Promise((resolve) => server.close(resolve))
  server = undefined
})

async function start(upstreamFetch) {
  server = createDataProxyServer(upstreamFetch)
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve))
  const address = server.address()
  return `http://127.0.0.1:${address.port}`
}

describe('standalone public data proxy', () => {
  it('rejects unrelated tenant writes before upstream fetch', async () => {
    const upstream = vi.fn()
    const origin = await start(upstream)
    const target = encodeURIComponent(
      'https://services2.arcgis.com/0NjdXxmJp53hZWPd/arcgis/rest/services/UnrelatedSurvey/FeatureServer/0/addFeatures',
    )
    const response = await fetch(`${origin}/api/data?url=${target}`, {
      method: 'POST',
      headers: { Origin: 'http://localhost:5173', 'Content-Type': 'application/json' },
      body: JSON.stringify({ features: [] }),
    })

    expect(response.status).toBe(400)
    expect(upstream).not.toHaveBeenCalled()
  })

  it('rejects cross-origin and malformed POST bodies', async () => {
    const origin = await start()
    const target = encodeURIComponent('https://sdmdataaccess.nrcs.usda.gov/Tabular/post.rest')
    const crossOrigin = await fetch(`${origin}/api/data?url=${target}`, {
      method: 'POST',
      headers: { Origin: 'https://evil.test', 'Content-Type': 'application/json' },
      body: JSON.stringify({ query: 'SELECT 1' }),
    })
    expect(crossOrigin.status).toBe(403)

    const malformed = await fetch(`${origin}/api/data?url=${target}`, {
      method: 'POST',
      headers: { Origin: 'http://localhost:5173', 'Content-Type': 'application/json' },
      body: JSON.stringify({ query: 'SELECT 1', features: [] }),
    })
    expect(malformed.status).toBe(400)
  })

  it('rejects oversized declared and streamed provider responses before caching', async () => {
    const upstream = vi.fn()
      .mockResolvedValueOnce(new Response('{}', {
        status: 200,
        headers: { 'Content-Type': 'application/json', 'Content-Length': '9000000' },
      }))
    const origin = await start(upstream)
    const target = encodeURIComponent(
      'https://gisweb.fbcad.org/arcgis/rest/services/Hosted/FBCAD_Public_Data/FeatureServer/0/query?f=json&returnCountOnly=true',
    )
    const declared = await fetch(`${origin}/api/data?url=${target}`)
    expect(declared.status).toBe(400)
    expect(await declared.json()).toMatchObject({ error: 'Provider response exceeds 8 MB' })

    const large = new Uint8Array(8_000_001)
    large.fill(32)
    large[0] = 123
    large[large.length - 1] = 125
    upstream.mockResolvedValueOnce(new Response(new ReadableStream({
      start(controller) {
        controller.enqueue(large.subarray(0, 4_000_000))
        controller.enqueue(large.subarray(4_000_000))
        controller.close()
      },
    }), { status: 200, headers: { 'Content-Type': 'application/json' } }))
    const streamed = await fetch(`${origin}/api/data?url=${target}`)
    expect(streamed.status).toBe(400)
    expect(await streamed.json()).toMatchObject({ error: 'Provider response exceeds 8 MB' })
  })
})
