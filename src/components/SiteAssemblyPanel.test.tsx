import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { SiteAssemblyPanel } from './SiteAssemblyPanel'

const parcels = [
  { id: 'A-100', acres: 10, acreageKind: 'assessor' as const },
  { id: 'B-200', acres: 4.25, acreageKind: 'mapped' as const },
]

describe('SiteAssemblyPanel', () => {
  it('shows parcel count and honestly labeled acreage sums', () => {
    render(<SiteAssemblyPanel parcels={parcels} onAdd={vi.fn()} onRemove={vi.fn()} onClear={vi.fn()} />)
    expect(screen.getByText('2 parcels')).toBeInTheDocument()
    expect(screen.getByText('14.25 ac summed from 2/2')).toBeInTheDocument()
    expect(screen.getByText('10 ac across 1/2')).toBeInTheDocument()
    expect(screen.getByText(/not a geometric union or survey/i)).toBeInTheDocument()
  })

  it('prevents duplicate addition and removes the selected parcel', () => {
    const onRemove = vi.fn()
    const parcel = { status: 'found' as const, message: 'Found', id: 'A-100', acres: 10 }
    render(<SiteAssemblyPanel parcel={parcel} parcels={parcels} onAdd={vi.fn()} onRemove={onRemove} onClear={vi.fn()} />)
    expect(screen.getByRole('button', { name: 'Parcel added' })).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: 'Remove parcel B-200' }))
    expect(onRemove).toHaveBeenCalledWith(parcels[1])
  })
})
