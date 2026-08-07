import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { buildAustinJurisdictionProfile } from '../data/austinJurisdiction'
import { EMPTY_SITE_INPUTS } from '../types/site'
import { SiteForm } from './SiteForm'
import { registerDefaultJurisdictionPacks } from '../data/jurisdictions/defaultPacks'

registerDefaultJurisdictionPacks()

const profile = buildAustinJurisdictionProfile({ zoningCode: 'SF-3-NP', baseDistrict: 'SF', jurisdictionCode: 'FULL' })

describe('SiteForm jurisdiction proposed use', () => {
  it('maps a concrete use to its broad intended-use model', () => {
    const onChange = vi.fn()
    render(<SiteForm inputs={EMPTY_SITE_INPUTS} jurisdiction={profile} onChange={onChange} onAnalyze={() => undefined} dirty={false} />)
    fireEvent.change(screen.getByTestId('proposed-use'), { target: { value: 'restaurant_general' } })
    expect(onChange).toHaveBeenCalledWith(expect.objectContaining({ proposedUse: 'restaurant_general', intendedUse: 'commercial' }))
  })

  it('clears a concrete use when the broad intended use is changed manually', () => {
    const onChange = vi.fn()
    render(<SiteForm inputs={{ ...EMPTY_SITE_INPUTS, intendedUse: 'commercial', proposedUse: 'restaurant_general' }} jurisdiction={profile} onChange={onChange} onAnalyze={() => undefined} dirty={false} />)
    fireEvent.change(screen.getByLabelText('Intended use'), { target: { value: 'industrial' } })
    expect(onChange).toHaveBeenCalledWith(expect.objectContaining({ intendedUse: 'industrial', proposedUse: undefined }))
  })

  it('captures legal access without turning an easement into road frontage', () => {
    const onChange = vi.fn()
    render(<SiteForm inputs={{ ...EMPTY_SITE_INPUTS, roadFrontage: 'no' }} onChange={onChange} onAnalyze={() => undefined} dirty={false} />)
    fireEvent.change(screen.getByLabelText('Legal access'), { target: { value: 'recorded-easement' } })
    expect(onChange).toHaveBeenCalledWith(expect.objectContaining({
      legalAccess: 'recorded-easement',
      roadFrontage: 'unknown',
    }))
  })

  it('captures distinct water, wastewater, and electric paths', () => {
    const waterChange = vi.fn()
    const { unmount } = render(<SiteForm inputs={EMPTY_SITE_INPUTS} onChange={waterChange} onAnalyze={() => undefined} dirty={false} />)
    fireEvent.change(screen.getByLabelText('Water path'), { target: { value: 'private-well' } })
    expect(waterChange).toHaveBeenCalledWith(expect.objectContaining({ waterPath: 'private-well' }))
    unmount()

    const wastewaterChange = vi.fn()
    render(<SiteForm inputs={EMPTY_SITE_INPUTS} onChange={wastewaterChange} onAnalyze={() => undefined} dirty={false} />)
    fireEvent.change(screen.getByLabelText('Wastewater path'), { target: { value: 'septic' } })
    expect(wastewaterChange).toHaveBeenCalledWith(expect.objectContaining({ wastewaterPath: 'septic' }))
  })
})
