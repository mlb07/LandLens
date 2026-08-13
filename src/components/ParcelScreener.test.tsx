import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ParcelScreener } from './ParcelScreener'

afterEach(() => { vi.unstubAllEnvs(); vi.unstubAllGlobals() })

describe('ParcelScreener', () => {
  it('shows an exact setup and coverage state without configured canonical data', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('', { status: 503 })))
    render(<ParcelScreener stateCode="TX" onOpenParcel={vi.fn()} />)
    expect(screen.getByText(/Canonical API URL is not configured/i)).toBeInTheDocument()
    expect(screen.getByText(/No countywide query has run/i)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /Run parcel screen/i }))
    await waitFor(() => expect(screen.getByText(/Canonical screening unavailable/i)).toBeInTheDocument())
    expect(screen.getByText(/nationwide point-screen fallback is intentionally not used/i)).toBeInTheDocument()
  })

  it('disclaims access and utility capacity in the filter workflow', () => {
    render(<ParcelScreener stateCode="TX" onOpenParcel={vi.fn()} />)
    expect(screen.getByText(/Road proximity does not establish legal access/i)).toBeInTheDocument()
    expect(screen.getByText(/does not establish service availability/i)).toBeInTheDocument()
  })

  it('passes the exact selected UUID when overlapping accounts share a centroid', async () => {
    const onOpenParcel = vi.fn()
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify({
      items: [
        { parcel: { id: '11111111-1111-4111-8111-111111111111', state_code: 'TX', county_fips: '48201', situs_address: 'STACKED ACCOUNT A', gis_acres: '10', centroid: { coordinates: [-95.4, 29.7] } }, data_completeness: 0.8 },
        { parcel: { id: '22222222-2222-4222-8222-222222222222', state_code: 'TX', county_fips: '48201', situs_address: 'STACKED ACCOUNT B', gis_acres: '10', centroid: { coordinates: [-95.4, 29.7] } }, data_completeness: 0.8 },
      ],
      total: 2,
      limit: 50,
      offset: 0,
    }), { headers: { 'Content-Type': 'application/json' } })))
    render(<ParcelScreener stateCode="TX" onOpenParcel={onOpenParcel} />)
    fireEvent.click(screen.getByRole('button', { name: /Run parcel screen/i }))
    await screen.findByText('STACKED ACCOUNT B')

    fireEvent.click(screen.getAllByRole('button', { name: /Open on map/i })[1])

    expect(onOpenParcel).toHaveBeenCalledOnce()
    expect(onOpenParcel.mock.calls[0][0]).toMatchObject({
      id: '22222222-2222-4222-8222-222222222222',
      centroid: { lat: 29.7, lng: -95.4 },
    })
  })
})
