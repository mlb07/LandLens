import { expect, test } from '@playwright/test'

test.beforeEach(async ({ page }, testInfo) => {
  await page.addInitScript(() => window.localStorage.clear())
  const records = new Map<string, { site: unknown; revision: number }>()
  await page.route('**/api/sites**', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    if (url.pathname === '/api/sites' && request.method() === 'GET') {
      if (testInfo.title.includes('anonymous')) {
        return route.fulfill({
          status: 401,
          contentType: 'application/json',
          body: JSON.stringify({ error: 'Authenticated workspace access is required.' }),
        })
      }
      return route.fulfill({
        contentType: 'application/json',
        body: JSON.stringify({ records: Array.from(records.values()), ownerFingerprint: '0123456789abcdef' }),
      })
    }
    const siteId = url.pathname.match(/^\/api\/sites\/([^/]+)$/)?.[1]
    if (!siteId) return route.fulfill({ status: 404, contentType: 'application/json', body: JSON.stringify({ error: 'Not found.' }) })
    const current = records.get(siteId)
    if (request.method() === 'PUT') {
      const body = request.postDataJSON() as { site: unknown; expectedRevision: number }
      if ((current?.revision ?? 0) !== body.expectedRevision) {
        return route.fulfill({ status: 409, contentType: 'application/json', body: JSON.stringify({ currentRevision: current?.revision ?? 0 }) })
      }
      const revision = body.expectedRevision + 1
      records.set(siteId, { site: body.site, revision })
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ site: body.site, revision }) })
    }
    if (request.method() === 'DELETE') {
      const expectedRevision = Number(url.searchParams.get('expectedRevision'))
      if (!current || current.revision !== expectedRevision) {
        return route.fulfill({ status: 409, contentType: 'application/json', body: JSON.stringify({ currentRevision: current?.revision ?? 0 }) })
      }
      records.delete(siteId)
      return route.fulfill({ status: 204, body: '' })
    }
    return route.fulfill({ status: 405, contentType: 'application/json', body: JSON.stringify({ error: 'Method not allowed.' }) })
  })
  await page.route(/https:\/\/(?!127\.0\.0\.1)/, async (route) => {
    const url = route.request().url()
    const parsed = new URL(url)
    if (parsed.hostname === 'taxmaps.traviscountytx.gov' && parsed.pathname.endsWith('/Parcels/FeatureServer/0/query')) {
      if (parsed.searchParams.get('returnIdsOnly') === 'true') {
        return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ objectIdFieldName: 'OBJECTID', objectIds: [101] }) })
      }
      if (parsed.searchParams.get('f') === 'geojson') {
        return route.fulfill({ contentType: 'application/json', body: JSON.stringify({
          type: 'FeatureCollection',
          features: [{
            type: 'Feature',
            properties: {
              PROP_ID: 'T-101', situs_address: '101 Main Street', tcad_acres: 12.5, land_state_cd: 'F1', land_type_desc: 'Commercial land', sub_dec: 'Downtown subdivision',
              legal_desc: 'Lot 7 Block A', market_value: 1_500_000, appraised_val: 1_350_000, assessed_val: 1_200_000,
              land_homesite_val: 400_000, land_non_homesite_val: 100_000, imprv_homesite_val: 650_000, imprv_non_homesite_val: 50_000, F1year_imprv: 1998,
            },
            geometry: { type: 'Polygon', coordinates: [[[-97.744, 30.266], [-97.742, 30.266], [-97.742, 30.268], [-97.744, 30.268], [-97.744, 30.266]]] },
          }],
        }) })
      }
    }
    if (parsed.hostname === 'maps.austintexas.gov' && parsed.pathname.endsWith('/Shared/Zoning_1/MapServer/0/query')) {
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ features: [{ attributes: { ZONING_ZTYPE: 'SF-3-NP', ZONING_BASE: 'SF' } }] }) })
    }
    if (parsed.hostname === 'maps.austintexas.gov' && parsed.pathname.endsWith('/Shared/JurisdictionsFill/MapServer/0/query')) {
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ features: [{ attributes: { CITY_NAME: 'City of Austin', JURISDICTION_LABEL: 'FULL PURPOSE', JURISDICTION_TYPE: 'FULL' } }] }) })
    }
    if (parsed.hostname === 'maps.austintexas.gov' && parsed.pathname.endsWith('/PropertyProfile/LongRangePlanning/MapServer/4/query')) {
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ features: [{ attributes: { FUTURE_LAND_USE: 100 } }] }) })
    }
    if (parsed.hostname === 'maps.austintexas.gov' && parsed.pathname.endsWith('/Shared/Zoning_2/MapServer/identify')) {
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ results: [{ layerId: 22, layerName: 'Residential Design Standards', attributes: { ZONING_OVERLAY_SUB_NAME: 'Subchapter F' } }] }) })
    }
    if (parsed.hostname === 'nominatim.openstreetmap.org') {
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify([{ display_name: '101 Main Street, Austin, Texas, United States', lat: '30.2672', lon: '-97.7431' }]) })
    }
    if (parsed.hostname === 'tigerweb.geo.census.gov' && parsed.pathname.endsWith('/PUMA_TAD_TAZ_UGA_ZCTA/MapServer/1/query')) {
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify({
        type: 'FeatureCollection',
        features: [{ type: 'Feature', properties: { GEOID: '77441', CENTLAT: '+29.6954945', CENTLON: '-095.9089370' }, geometry: null }],
      }) })
    }
    if (parsed.hostname === 'tigerweb.geo.census.gov' && parsed.pathname.endsWith('/State_County/MapServer/1/query')) {
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify({
        type: 'FeatureCollection',
        features: [{
          type: 'Feature',
          properties: { GEOID: '48157', STATE: '48', COUNTY: '157', NAME: 'Fort Bend County' },
          geometry: { type: 'Polygon', coordinates: [[[-96.1, 29.25], [-95.41, 29.25], [-95.41, 29.8], [-96.1, 29.8], [-96.1, 29.25]]] },
        }],
      }) })
    }
    // Map tiles are visual-only for this workflow; every data provider gets a
    // safe empty response so the test exercises the UI, not live API uptime.
    if (/tile\.openstreetmap\.org/.test(url)) return route.abort()
    return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ features: [], Table: [] }) })
  })
})

test('saves a site, compares it, and opens its report', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByRole('button', { name: /Map explorer/i })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Choose a real parcel' })).toBeVisible()

  await page.getByRole('textbox', { name: 'Search Texas location' }).fill('101 Main Street')
  await page.getByRole('button', { name: 'Search', exact: true }).click()
  await page.getByRole('button', { name: /101 Main Street, Austin/i }).click()
  await page.getByRole('tab', { name: /Site inputs/i }).click()
  await page.locator('summary').filter({ hasText: 'Public-source site context' }).click()
  await expect(page.getByText('34 statewide · 16 county-only', { exact: true })).toBeVisible()
  await expect(page.getByText('Official parcel facts', { exact: true })).toBeVisible()
  await expect(page.getByText('$1,500,000', { exact: true })).toBeVisible()
  await expect(page.getByText('Local development profile', { exact: true })).toBeVisible()
  await expect(page.getByText('SF-3-NP · base SF-3', { exact: true })).toBeVisible()
  await page.getByTestId('proposed-use').selectOption('single_family')
  await expect(page.getByText('Permitted in base table', { exact: true })).toBeVisible()
  await expect(page.getByText('Table cell: P', { exact: true })).toBeVisible()
  await page.getByLabel('Site name').fill('E2E screening tract')
  await page.getByLabel('Acres').fill('12.5')
  await page.getByLabel('Legal access').selectOption('public-frontage')
  await page.getByLabel('Water path', { exact: true }).selectOption('public-water')
  await page.getByLabel('Wastewater path', { exact: true }).selectOption('public-sewer')
  await page.getByLabel('Electric service', { exact: true }).selectOption('nearby')
  await page.getByRole('button', { name: /Save site/i }).click()
  await expect(page.getByRole('status')).toContainText(/Site saved/)

  await page.getByRole('button', { name: /Saved sites/i }).click()
  await expect(page.getByRole('heading', { name: 'Compare saved sites' })).toBeVisible()
  await expect(page.locator('.site-name-cell').filter({ hasText: 'E2E screening tract' })).toBeVisible()
  await page.getByTitle('View report').click()
  await expect(page.getByRole('heading', { name: 'Score breakdown' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Official parcel facts' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Local development profile' })).toBeVisible()
  await expect(page.getByText('Single Family', { exact: true })).toBeVisible()
  await expect(page.getByText('Single-family home', { exact: true })).toBeVisible()
  await expect(page.getByText('Permitted in base table', { exact: true })).toBeVisible()
  await expect(page.getByText('Lot 7 Block A', { exact: true })).toBeVisible()
})

test('keeps Austin setbacks when a delayed parcel overlay finishes', async ({ page }) => {
  const floodRequest = Promise.withResolvers<void>()
  const releaseFlood = Promise.withResolvers<void>()
  await page.route('https://hazards.fema.gov/**', async (route) => {
    const params = new URL(route.request().url()).searchParams
    if (params.get('geometryType') !== 'esriGeometryPolygon') return route.fallback()
    floodRequest.resolve()
    await releaseFlood.promise
    await route.fulfill({ json: { features: [] } })
  })

  try {
    await page.goto('/')
    await page.getByRole('textbox', { name: 'Search Texas location' }).fill('101 Main Street')
    await page.getByRole('button', { name: 'Search', exact: true }).click()
    await page.getByRole('button', { name: /101 Main Street, Austin/i }).click()
    await floodRequest.promise

    const screeningNote = page.locator('.point-screen-note')
    const loading = page.getByText(/Running parcel-wide flood/)
    await expect(loading).toBeVisible()
    await expect(screeningNote).toContainText('Setbacks use mapped jurisdiction base-district values')
    releaseFlood.resolve()
    await expect(loading).toHaveCount(0)
    await expect(screeningNote).toContainText('Setbacks use mapped jurisdiction base-district values')
  } finally {
    releaseFlood.resolve()
  }
})

test('anonymous visitors can save a portfolio on their device', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByRole('button', { name: /On-device portfolio/i })).toBeVisible()

  await page.getByRole('textbox', { name: 'Search Texas location' }).fill('101 Main Street')
  await page.getByRole('button', { name: 'Search', exact: true }).click()
  await page.getByRole('button', { name: /101 Main Street, Austin/i }).click()
  await page.getByRole('tab', { name: /Site inputs/i }).click()
  await page.getByLabel('Site name').fill('Anonymous screening tract')

  const saveButton = page.getByRole('button', { name: /Save on this device/i })
  await expect(saveButton).toBeEnabled()
  await saveButton.click()
  await expect(page.getByRole('status')).toContainText('Site saved locally')

  await page.getByRole('button', { name: /Saved sites/i }).click()
  await expect(page.locator('.site-name-cell').filter({ hasText: 'Anonymous screening tract' })).toBeVisible()
})

test('a ZIP outlines its county before the user chooses a parcel', async ({ page }) => {
  const parcelLookups: string[] = []
  page.on('request', (request) => {
    if (request.url().includes('/parcels/at?')) parcelLookups.push(request.url())
  })

  await page.goto('/')
  await page.getByRole('textbox', { name: 'Search Texas location' }).fill('77441')
  await page.getByRole('button', { name: 'Search', exact: true }).click()

  await expect(page.locator('.area-map-status')).toContainText('Fort Bend County')
  await expect(page.locator('.map-site-strip')).toContainText('Exploring ZIP 77441')
  await expect(page.locator('.map-site-strip')).toContainText('Zoom in and click the exact parcel')
  await expect(page.getByRole('tab', { name: 'Analysis' })).toBeDisabled()
  expect(parcelLookups).toHaveLength(0)

  await page.locator('.main-map').click({ position: { x: 420, y: 300 } })
  await expect(page.locator('.map-site-strip')).toContainText('Selected site')
})
