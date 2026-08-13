import { afterEach, describe, expect, it, vi } from 'vitest'
import { createDataProxyServer } from './data-proxy.mjs'

let server

afterEach(async () => {
  vi.restoreAllMocks()
  if (server) await new Promise((resolve) => server.close(resolve))
  server = undefined
})

async function start() {
  server = createDataProxyServer()
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve))
  const address = server.address()
  return `http://127.0.0.1:${address.port}`
}

describe('standalone public data proxy', () => {
  it('rejects unrelated tenant writes before upstream fetch', async () => {
    const origin = await start()
    const upstream = vi.spyOn(globalThis, 'fetch')
    const target = encodeURIComponent(
      'https://services2.arcgis.com/0NjdXxmJp53hZWPd/arcgis/rest/services/UnrelatedSurvey/FeatureServer/0/addFeatures',
    )
    const response = await fetch(`${origin}/api/data?url=${target}`, {
      method: 'POST',
      headers: { Origin: 'http://localhost:5173', 'Content-Type': 'application/json' },
      body: JSON.stringify({ features: [] }),
    })

    expect(response.status).toBe(400)
    // The only fetch is this test's call to the local proxy; no nested fetch
    // reaches the attacker-selected ArcGIS target.
    expect(upstream).toHaveBeenCalledTimes(1)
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
})
