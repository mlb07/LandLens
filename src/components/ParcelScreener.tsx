import { useEffect, useId, useMemo, useState } from 'react'
import { AlertTriangle, ArrowLeft, ArrowRight, Database, ExternalLink, Filter, LocateFixed, Search } from 'lucide-react'
import { knownCountyName, loadCounties, US_STATES, type CountyOption } from '../data/countyCatalog'
import { getV2ApiBase, screenV2Parcels, type V2ScreenerFilters, type V2ScreenerParcel, type V2ScreenerResponse } from '../data/v2Api'

const DEFAULT_FILTERS: V2ScreenerFilters = {
  stateCode: 'TX', countyFips: '48157', minAcres: 50, maxAcres: 500,
  minCompleteness: 0, limit: 50, offset: 0,
}

function numeric(value: string): number | undefined {
  if (!value.trim()) return undefined
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed : undefined
}

function metric(parcel: V2ScreenerParcel, ...keys: string[]) {
  return parcel.metrics.find((item) => keys.includes(item.key))
}

function displayMetric(parcel: V2ScreenerParcel, keys: string[], fallback = 'Not published') {
  const found = metric(parcel, ...keys)
  if (!found || found.value === null || found.value === undefined) return fallback
  return `${found.value}${found.unit ? ` ${found.unit}` : ''}${found.freshness === 'unknown' ? ' · freshness unknown' : ''}`
}

function percentFilter(label: string, value: number | undefined, onChange: (value?: number) => void) {
  return <label><span>{label}</span><div className="screener-number"><input type="number" min="0" max="100" step="0.1" value={value ?? ''} onChange={(event) => onChange(numeric(event.target.value))} /><em>% max</em></div></label>
}

export function ParcelScreener({ stateCode, onOpenParcel }: {
  stateCode: string
  onOpenParcel: (parcel: V2ScreenerParcel) => void
}) {
  const [filters, setFilters] = useState<V2ScreenerFilters>({ ...DEFAULT_FILTERS, stateCode, countyFips: stateCode === 'TX' ? '48157' : '' })
  const [counties, setCounties] = useState<CountyOption[]>([])
  const [countyInput, setCountyInput] = useState(stateCode === 'TX' ? 'Fort Bend County' : '')
  const [countyDirectoryLoading, setCountyDirectoryLoading] = useState(true)
  const [result, setResult] = useState<V2ScreenerResponse>()
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const configured = Boolean(getV2ApiBase())
  const countyListId = useId()
  const countyNames = useMemo(() => new Map(counties.map((county) => [county.fips, county.name])), [counties])

  useEffect(() => {
    let current = true
    void loadCounties(filters.stateCode).then((options) => {
      if (!current) return
      setCounties(options)
      setCountyDirectoryLoading(false)
    })
    return () => { current = false }
  }, [filters.stateCode])

  function patch(next: Partial<V2ScreenerFilters>) {
    setFilters((current) => ({ ...current, ...next }))
  }

  function chooseState(nextState: string) {
    setCountyInput('')
    setCounties([])
    setCountyDirectoryLoading(true)
    setResult(undefined)
    setError('')
    patch({ stateCode: nextState, countyFips: '', offset: 0 })
  }

  function chooseCounty(value: string) {
    setCountyInput(value)
    const selected = counties.find((county) => county.name.toLocaleLowerCase() === value.trim().toLocaleLowerCase())
    patch({ countyFips: selected?.fips ?? '', offset: 0 })
  }

  async function run(nextOffset = 0) {
    setError('')
    if (!filters.countyFips) return setError('Choose a county from the county-name suggestions before running the screen.')
    if (filters.minAcres !== undefined && filters.maxAcres !== undefined && filters.minAcres > filters.maxAcres) return setError('Minimum acreage cannot exceed maximum acreage.')
    setLoading(true)
    try {
      const response = await screenV2Parcels({ ...filters, offset: nextOffset })
      setResult(response)
      patch({ offset: nextOffset })
    } catch (reason) {
      const detail = reason instanceof Error ? reason.message : String(reason)
      setError(configured
        ? `${detail} This county may not have indexed parcels and current screening data yet.`
        : 'Countywide screening data has not been connected to this LandLens deployment yet. The regular map and parcel lookup still work while countywide indexing is prepared.')
    } finally {
      setLoading(false)
    }
  }

  return (
    <main className="page-shell screener-page">
      <div className="page-title-row">
        <div><div className="eyebrow"><Filter size={14} /> Canonical parcel discovery</div><h1>Parcel Screener</h1><p>Find candidates using versioned county data and precomputed site-screening evidence. Filters only apply where the canonical database publishes the required metric.</p></div>
      </div>
      {!configured && <div className="screener-setup"><Database size={19} /><div><strong>Countywide screening data is being prepared.</strong><p>The regular map and parcel lookup remain available. This page will begin returning countywide candidates after LandLens’s indexed county database is connected; no setup codes or technical configuration are required from you.</p></div></div>}
      <section className="screener-layout">
        <form className="screener-filters" onSubmit={(event) => { event.preventDefault(); void run(0) }}>
          <div className="screener-filter-title"><Filter size={15} /><div><strong>Defensible filters</strong><span>Blank optional fields do not restrict results.</span></div></div>
          <div className="screener-filter-grid">
            <label><span>State</span><select aria-label="State" value={filters.stateCode} onChange={(event) => chooseState(event.target.value)}>{US_STATES.map(([code, name]) => <option key={code} value={code}>{name}</option>)}</select></label>
            <label><span>County</span><input aria-label="County" list={countyListId} value={countyInput} onChange={(event) => chooseCounty(event.target.value)} placeholder={countyDirectoryLoading ? 'Loading counties…' : 'Type a county name'} autoComplete="off" /><datalist id={countyListId}>{counties.map((county) => <option key={county.fips} value={county.name} />)}</datalist></label>
            <label><span>Minimum acres</span><input type="number" min="0" step="0.1" value={filters.minAcres ?? ''} onChange={(event) => patch({ minAcres: numeric(event.target.value) })} /></label>
            <label><span>Maximum acres</span><input type="number" min="0" step="0.1" value={filters.maxAcres ?? ''} onChange={(event) => patch({ maxAcres: numeric(event.target.value) })} /></label>
            {percentFilter('Floodway area', filters.maxFloodwayPct, (value) => patch({ maxFloodwayPct: value }))}
            {percentFilter('1% floodplain area', filters.maxFloodplainPct, (value) => patch({ maxFloodplainPct: value }))}
            {percentFilter('Mapped wetlands', filters.maxWetlandsPct, (value) => patch({ maxWetlandsPct: value }))}
            {percentFilter('Mapped high slope', filters.maxHighSlopePct, (value) => patch({ maxHighSlopePct: value }))}
            <label><span>Max arterial distance</span><div className="screener-number"><input type="number" min="0" step="0.1" value={filters.maxArterialDistanceMiles ?? ''} onChange={(event) => patch({ maxArterialDistanceMiles: numeric(event.target.value) })} /><em>miles</em></div></label>
            <label><span>School district</span><input value={filters.schoolDistrict ?? ''} onChange={(event) => patch({ schoolDistrict: event.target.value || undefined })} placeholder="Published district name" /></label>
            <label><span>MUD mapped status</span><select value={filters.mudStatus ?? ''} onChange={(event) => patch({ mudStatus: event.target.value || undefined })}><option value="">Any published status</option><option value="inside">Inside mapped district</option><option value="outside">Outside mapped district</option><option value="unknown">Unknown / incomplete</option></select></label>
            <label><span>Water/sewer CCN status</span><select value={filters.ccnStatus ?? ''} onChange={(event) => patch({ ccnStatus: event.target.value || undefined })}><option value="">Any published status</option><option value="inside">Inside mapped CCN</option><option value="outside">Outside mapped CCN</option><option value="unknown">Unknown / incomplete</option></select></label>
            <label><span>Likely-unimproved proxy</span><select value={filters.likelyUnimproved === undefined ? '' : String(filters.likelyUnimproved)} onChange={(event) => patch({ likelyUnimproved: event.target.value === '' ? undefined : event.target.value === 'true' })}><option value="">Either</option><option value="true">Likely unimproved</option><option value="false">Not indicated</option></select></label>
            <label><span>Minimum data completeness</span><div className="screener-number"><input type="number" min="0" max="100" step="1" value={filters.minCompleteness ?? ''} onChange={(event) => patch({ minCompleteness: numeric(event.target.value) })} /><em>%</em></div></label>
          </div>
          <div className="screener-filter-notes"><AlertTriangle size={14} /><p>Road proximity does not establish legal access. MUD or CCN intersection does not establish service availability, line proximity, capacity, or a will-serve commitment. “Likely unimproved” is an appraisal-data proxy, not a field inspection.</p></div>
          <button className="primary-button" disabled={loading} type="submit"><Search size={16} /> {loading ? 'Screening indexed parcels…' : 'Run parcel screen'}</button>
        </form>
        <section className="screener-results" aria-live="polite">
          {error ? <div className="screener-empty error"><AlertTriangle size={25} /><strong>Canonical screening unavailable</strong><p>{error}</p></div>
            : !result ? <div className="screener-empty"><Database size={25} /><strong>No countywide query has run</strong><p>Choose Fort Bend County or another county with indexed parcels and current screening data. Absence here means “not indexed or not matched,” never “constraint-free.”</p></div>
              : result.items.length === 0 ? <div className="screener-empty"><Search size={25} /><strong>No indexed parcels matched</strong><p>This can mean the filters are too narrow, county coverage is not ingested, or one of the required precomputed metrics is unavailable. It does not prove that no suitable land exists.</p></div>
                : <>
                  <div className="screener-results-title"><div><strong>{result.total.toLocaleString()} indexed matches</strong><span>Showing {result.offset + 1}–{Math.min(result.offset + result.items.length, result.total)}</span></div><p>Rank is not a recommendation. Review evidence completeness and limitations for every candidate.</p></div>
                  <div className="screener-result-list">{result.items.map((parcel) => <ParcelResult key={parcel.id} parcel={parcel} countyName={countyNames.get(parcel.countyFips) ?? knownCountyName(parcel.countyFips)} onOpenParcel={onOpenParcel} />)}</div>
                  <div className="screener-pagination"><button className="secondary-button" disabled={loading || result.offset === 0} onClick={() => void run(Math.max(0, result.offset - result.limit))}><ArrowLeft size={15} /> Previous</button><button className="secondary-button" disabled={loading || result.offset + result.items.length >= result.total} onClick={() => void run(result.offset + result.limit)}>Next <ArrowRight size={15} /></button></div>
                </>}
        </section>
      </section>
    </main>
  )
}

function ParcelResult({ parcel, countyName, onOpenParcel }: { parcel: V2ScreenerParcel; countyName?: string; onOpenParcel: (parcel: V2ScreenerParcel) => void }) {
  const primarySource = parcel.provenance[0]
  return <article className="screener-result-card">
    <header><div><span>{parcel.parcelIdentifier || `Parcel ${parcel.id.slice(0, 8)}`}</span><h2>{parcel.situsAddress || 'No situs address published'}</h2><p>{countyName ?? 'County name unavailable'} · {parcel.stateCode}</p></div><div className="completeness-ring"><strong>{Math.round(parcel.dataCompleteness)}%</strong><span>evidence</span></div></header>
    <dl><div><dt>GIS acres</dt><dd>{parcel.gisAcres?.toLocaleString(undefined, { maximumFractionDigits: 2 }) ?? 'Unknown'}</dd></div><div><dt>Appraisal acres</dt><dd>{parcel.appraisalAcres?.toLocaleString(undefined, { maximumFractionDigits: 2 }) ?? 'Unknown'}</dd></div><div><dt>Mapped unconstrained</dt><dd>{displayMetric(parcel, ['mapped_unconstrained_acres'])}</dd></div><div><dt>Unique constraints</dt><dd>{displayMetric(parcel, ['unique_constraint_percent', 'unique_constraint_pct'])}</dd></div><div><dt>Floodway</dt><dd>{displayMetric(parcel, ['floodway_pct', 'floodway_percent'])}</dd></div><div><dt>Wetlands</dt><dd>{displayMetric(parcel, ['wetlands_pct', 'wetlands_percent'])}</dd></div></dl>
    <div className="screener-provenance"><Database size={13} /><div><strong>{primarySource?.datasetName ?? 'Canonical provenance unavailable'}</strong><span>{[primarySource?.publisher, primarySource?.effectiveDate && `effective ${primarySource.effectiveDate}`, parcel.precomputedAt && `computed ${parcel.precomputedAt}`].filter(Boolean).join(' · ') || 'Source and computation dates not published'}</span>{primarySource?.limitation && <p>{primarySource.limitation}</p>}</div>{primarySource?.sourceUrl && <a href={primarySource.sourceUrl} target="_blank" rel="noreferrer" aria-label="Open source dataset"><ExternalLink size={14} /></a>}</div>
    <footer><small>No legal-access or utility-capacity conclusion is made.</small><button className="secondary-button" disabled={!parcel.centroid} onClick={() => onOpenParcel(parcel)}><LocateFixed size={15} /> Open on map</button></footer>
  </article>
}
