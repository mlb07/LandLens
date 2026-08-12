import { describe, expect, it } from 'vitest'
import { registerDefaultJurisdictionPacks } from './jurisdictions/defaultPacks'
import { getCoverageTelemetry } from './coverageProvider'

registerDefaultJurisdictionPacks()

describe('coverage telemetry', () => {
  it('reports all 50 states and every audited adapter', () => {
    const coverage = getCoverageTelemetry({ lat: 30.2672, lng: -97.7431 }, 'TX')
    expect(coverage.national).toEqual({
      stateCount: 50, statewideStateCount: 34, countyOnlyStateCount: 16,
      adapterCount: 59, enrichedAdapterCount: 58, auditedGeometryOnlyCount: 1,
    })
    expect(coverage.current.parcelStatus).toBe('verified-here')
    expect(coverage.current.jurisdictionPacks).toContain('Austin/Travis jurisdiction pack')
  })

  it('reports verified Fort Bend County parcel coverage', () => {
    const coverage = getCoverageTelemetry({ lat: 29.62, lng: -95.75 }, 'TX')
    expect(coverage.current.parcelStatus).toBe('verified-here')
    expect(coverage.current.parcelSources).toContain('Fort Bend County CAD parcel service')
    expect(coverage.current.richFacts).toBe(true)
  })

  it('classifies every state as statewide or county-only, with no state counted twice', () => {
    const { national } = getCoverageTelemetry({ lat: 30.2672, lng: -97.7431 }, 'TX')
    expect(national.statewideStateCount + national.countyOnlyStateCount).toBe(national.stateCount)
    // A county-only state must report a gap outside its registered bounds, never a silent miss.
    expect(getCoverageTelemetry({ lat: 34.05, lng: -118.24 }, 'CA').current.parcelStatus).toBe('partial-state-gap')
    // A statewide state resolves anywhere inside it.
    expect(getCoverageTelemetry({ lat: 44.0, lng: -72.7 }, 'VT').current.parcelStatus).toBe('verified-here')
  })

  it('distinguishes local state coverage from coverage at the selected point', () => {
    const sonoma = getCoverageTelemetry({ lat: 38.44, lng: -122.71 }, 'CA')
    const losAngeles = getCoverageTelemetry({ lat: 34.05, lng: -118.24 }, 'CA')
    expect(sonoma.current.parcelStatus).toBe('verified-here')
    expect(sonoma.current.richFacts).toBe(true)
    expect(losAngeles.current.parcelStatus).toBe('partial-state-gap')
    expect(losAngeles.current.parcelSources).toEqual([])
  })

  it('reports each added market pack only within its registered geography', () => {
    expect(getCoverageTelemetry({ lat: 29.7604, lng: -95.3698 }, 'TX').current.jurisdictionPacks).toContain('Houston jurisdiction pack')
    expect(getCoverageTelemetry({ lat: 32.7767, lng: -96.7970 }, 'TX').current.jurisdictionPacks).toContain('Dallas jurisdiction pack')
    expect(getCoverageTelemetry({ lat: 35.2271, lng: -80.8431 }, 'NC').current.jurisdictionPacks).toContain('Charlotte jurisdiction pack')
    expect(getCoverageTelemetry({ lat: 34.0522, lng: -118.2437 }, 'CA').current.jurisdictionPacks).toEqual([])
  })
})
