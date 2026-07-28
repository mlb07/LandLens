import { lazy, Suspense, useEffect, useRef, useState } from 'react'
import { AlertTriangle, CheckCircle2, ChevronRight, FileText, Map, MapPin, Menu, MousePointer2, Save, Search, ShieldCheck, X } from 'lucide-react'
import { MapExplorer } from './components/MapExplorer'
const SavedSites = lazy(() => import('./components/SavedSites').then(m => ({ default: m.SavedSites })))
import { ScorePanel } from './components/ScorePanel'
import { SiteForm } from './components/SiteForm'
const SiteReport = lazy(() => import('./components/SiteReport').then(m => ({ default: m.SiteReport })))
import { fetchOfficialSiteData, OFFICIAL_SOURCE_COUNT, type OfficialSiteData } from './data/officialDataProvider'
import { fetchParcelAt, formatParcelAcres } from './data/parcelProvider'
import { fetchParcelOverlays, recomputeSetbackAndNetDevelopable, type ParcelOverlayData } from './data/parcelOverlayProvider'
import { jurisdictionSetbackStandards } from './data/jurisdictions/setbackStandards'
import { fetchRegionalHazards, type RegionalHazardData } from './data/regionalHazardProvider'
import { registerDefaultLocalAdapters } from './data/localAdapters'
import { getStateDefinition, stateDefinitions } from './data/states'
import { getCoverageTelemetry } from './data/coverageProvider'
import { rescreenSites, screenBatch, type BatchScreeningResult, type BatchScreeningRow } from './data/batchScreening'
import { analyzeSite, SCORING_VERSION } from './lib/scoring'
import { computePriceEconomics } from './lib/valuation'
import { ErrorBoundary } from './components/ErrorBoundary'
import { loadSites, saveSites } from './lib/storage'
import { EMPTY_SITE_INPUTS, type BuildableEnvelopeSnapshot, type Coordinates, type ParcelSelection, type ParcelSnapshot, type SavedSite, type SiteAnalysis, type SiteInputs } from './types/site'
import './App.css'

type View = 'explorer' | 'saved' | 'report'
type PanelTab = 'details' | 'analysis'
type ToastTone = 'success' | 'warning' | 'error'

interface ToastNotice {
  message: string
  tone: ToastTone
}

const INITIAL_STATE_CODE = 'TX'
const INITIAL_STATE = getStateDefinition(INITIAL_STATE_CODE)
const INITIAL_COORDINATES: Coordinates = INITIAL_STATE.center

// Register verified local jurisdiction adapters (Travis County easements,
// etc.). Idempotent — safe to call once at module load.
registerDefaultLocalAdapters()

function snapshotParcel(parcel?: ParcelSelection): ParcelSnapshot | undefined {
  if (parcel?.status !== 'found' || !parcel.id) return undefined
  return { id: parcel.id, acres: parcel.acres, acreageKind: parcel.acreageKind, facts: parcel.facts, provenance: parcel.provenance }
}

function snapshotBuildableEnvelope(overlays?: ParcelOverlayData | null): BuildableEnvelopeSnapshot | undefined {
  const envelope = overlays?.buildableEnvelope.value
  if (!overlays?.buildableEnvelope.available || !envelope) return undefined
  return { ...envelope, provenance: overlays.buildableEnvelope.provenance }
}

function restoreParcel(site: SavedSite): ParcelSelection | undefined {
  if (!site.parcel) return undefined
  return {
    status: 'found', message: 'Saved public parcel snapshot; refreshing live source.',
    id: site.parcel.id, acres: site.parcel.acres, acreageKind: site.parcel.acreageKind,
    facts: site.parcel.facts, provenance: site.parcel.provenance,
    boundary: site.screeningArea?.kind === 'parcel' ? site.screeningArea.boundary : undefined,
  }
}

function App() {
  const [view, setView] = useState<View>('explorer')
  const [panelTab, setPanelTab] = useState<PanelTab>('analysis')
  const [hasSelection, setHasSelection] = useState(false)
  const [activeStateCode, setActiveStateCode] = useState(INITIAL_STATE_CODE)
  const [coordinates, setCoordinates] = useState<Coordinates>(INITIAL_COORDINATES)
  const [inputs, setInputs] = useState<SiteInputs>({ ...EMPTY_SITE_INPUTS, location: INITIAL_STATE.name })
  const [analysis, setAnalysis] = useState<SiteAnalysis>(() => analyzeSite(INITIAL_COORDINATES, { ...EMPTY_SITE_INPUTS, location: INITIAL_STATE.name }))
  const [officialData, setOfficialData] = useState<OfficialSiteData>()
  const [overlays, setOverlays] = useState<ParcelOverlayData | null>(null)
  const [overlaysLoading, setOverlaysLoading] = useState(false)
  const [hazards, setHazards] = useState<RegionalHazardData | null>(null)
  const [hazardsLoading, setHazardsLoading] = useState(false)
  const [analysisLoading, setAnalysisLoading] = useState(false)
  const [sourcesPending, setSourcesPending] = useState(0)
  const [parcel, setParcel] = useState<ParcelSelection>()
  const [parcelLoading, setParcelLoading] = useState(false)
  const [sites, setSites] = useState<SavedSite[]>(loadSites)
  const [currentId, setCurrentId] = useState<string | null>(null)
  const [reportSite, setReportSite] = useState<SavedSite | null>(null)
  const [reportReturnView, setReportReturnView] = useState<'explorer' | 'saved'>('saved')
  const [dirty, setDirty] = useState(false)
  const [toast, setToast] = useState<ToastNotice | null>(null)
  const [mobileMenu, setMobileMenu] = useState(false)
  const panelScrollRef = useRef<HTMLDivElement>(null)
  const sitePanelRef = useRef<HTMLElement>(null)
  const sitesRef = useRef(sites)
  const toastTimerRef = useRef<number | undefined>(undefined)
  const inputsRef = useRef(inputs)
  const officialDataRef = useRef<OfficialSiteData | undefined>(undefined)
  const parcelRef = useRef<ParcelSelection | undefined>(undefined)
  const overlaysRef = useRef<ParcelOverlayData | null>(null)
  const hazardsRef = useRef<RegionalHazardData | null>(null)

  useEffect(() => {
    inputsRef.current = inputs
  }, [inputs])

  useEffect(() => {
    sitesRef.current = sites
  }, [sites])

  useEffect(() => () => {
    if (toastTimerRef.current !== undefined) window.clearTimeout(toastTimerRef.current)
  }, [])

  useEffect(() => {
    if (!hasSelection) return
    const controller = new AbortController()
    let current = true
    void fetchOfficialSiteData(coordinates, controller.signal, ({ data, pending }) => {
      if (!current) return
      officialDataRef.current = data
      setOfficialData(data)
      const nextAnalysis = analyzeSite(coordinates, inputsRef.current, data, parcelRef.current?.status === 'found', overlaysRef.current, hazardsRef.current, parcelRef.current)
      setAnalysis(nextAnalysis)
      setSourcesPending(pending.length)
      if (nextAnalysis.scoredWeight >= 50 || pending.length === 0) setAnalysisLoading(false)
    }, activeStateCode).then((data) => {
      if (!current) return
      officialDataRef.current = data
      setOfficialData(data)
      setAnalysis(analyzeSite(coordinates, inputsRef.current, data, parcelRef.current?.status === 'found', overlaysRef.current, hazardsRef.current, parcelRef.current))
      setSourcesPending(0)
      setAnalysisLoading(false)
    }).catch(() => {
      if (!current) return
      setAnalysis(analyzeSite(coordinates, inputsRef.current))
      setSourcesPending(0)
      setAnalysisLoading(false)
    })
    return () => {
      current = false
      controller.abort()
    }
  }, [coordinates, activeStateCode, hasSelection])

  useEffect(() => {
    if (!hasSelection) return
    const controller = new AbortController()
    let current = true
    void fetchParcelAt(coordinates, activeStateCode, controller.signal).then((result) => {
      if (!current) return
      parcelRef.current = result
      setParcel(result)
      setParcelLoading(false)

      // Reset overlays when the parcel is not found so stale overlay data
      // doesn't persist across coordinate changes.
      if (result.status !== 'found') {
        overlaysRef.current = null
    hazardsRef.current = null
        setOverlays(null)
    setHazards(null)
        setOverlaysLoading(false)
      } else {
        setOverlaysLoading(true)
      }

      const currentInputs = inputsRef.current
      const nextInputs = { ...currentInputs }
      let changed = false
      if (result.status === 'found' && result.name && !currentInputs.name.trim()) {
        nextInputs.name = result.name
        changed = true
      }
      if (result.status === 'found' && result.acres && !currentInputs.acres) {
        nextInputs.acres = formatParcelAcres(result.acres)
        changed = true
      }
      if (changed) {
        inputsRef.current = nextInputs
        setInputs(nextInputs)
      }
      setAnalysis(analyzeSite(coordinates, changed ? nextInputs : currentInputs, officialDataRef.current, result.status === 'found', overlaysRef.current, hazardsRef.current, result))
    }).catch(() => {
      if (!current) return
      const result: ParcelSelection = { status: 'error', message: 'Parcel lookup was interrupted or unavailable.' }
      parcelRef.current = result
      setParcel(result)
      setParcelLoading(false)
    })
    return () => {
      current = false
      controller.abort()
    }
  }, [activeStateCode, coordinates, hasSelection])

  // Fetch parcel-wide overlays when a parcel boundary is available.
  const parcelBoundary = parcel?.status === 'found' ? parcel.boundary : undefined
  useEffect(() => {
    if (!parcelBoundary) return
    const controller = new AbortController()
    let current = true
    void fetchParcelOverlays(parcelBoundary, controller.signal, ({ data }) => {
      if (!current) return
      overlaysRef.current = data
      setOverlays(data)
      setAnalysis(analyzeSite(coordinates, inputsRef.current, officialDataRef.current, true, data, hazardsRef.current, parcelRef.current))
    }, activeStateCode, coordinates).then((data) => {
      if (!current) return
      overlaysRef.current = data
      setOverlays(data)
      setOverlaysLoading(false)
      setAnalysis(analyzeSite(coordinates, inputsRef.current, officialDataRef.current, true, data, hazardsRef.current, parcelRef.current))
    }).catch(() => {
      if (!current) return
      setOverlaysLoading(false)
    })
    return () => {
      current = false
      controller.abort()
    }
  }, [coordinates, parcelBoundary, activeStateCode])

  const jurisdictionProfile = officialData?.zoning?.value?.profile

  // Recompute setbacks and net developable acreage when the intended use or
  // local zoning profile changes. Registered jurisdiction standards replace
  // generic defaults only when the local pack marks them as applicable.
  useEffect(() => {
    if (!parcelBoundary || !overlaysRef.current) return
    const updated = recomputeSetbackAndNetDevelopable(
      overlaysRef.current,
      parcelBoundary,
      inputs.intendedUse,
      coordinates,
      jurisdictionSetbackStandards(jurisdictionProfile),
    )
    overlaysRef.current = updated
    setOverlays(updated)
    setAnalysis(analyzeSite(coordinates, inputsRef.current, officialDataRef.current, true, updated, hazardsRef.current, parcelRef.current))
  }, [inputs.intendedUse, parcelBoundary, coordinates, jurisdictionProfile])

  // Fetch regional hazards (sea-level rise, wildfire, radon) alongside official data.
  useEffect(() => {
    if (!hasSelection) return
    const controller = new AbortController()
    let current = true
    void fetchRegionalHazards(coordinates, controller.signal).then((data) => {
      if (!current) return
      hazardsRef.current = data
      setHazards(data)
      setHazardsLoading(false)
      setAnalysis(analyzeSite(coordinates, inputsRef.current, officialDataRef.current, parcelRef.current?.status === 'found', overlaysRef.current, data, parcelRef.current))
    }).catch(() => {
      if (!current) return
      setHazardsLoading(false)
    })
    return () => {
      current = false
      controller.abort()
    }
  }, [coordinates, hasSelection])

  useEffect(() => {
    // Each tab is its own document. Never strand a newly opened tab at the
    // scroll position of the previous one.
    if (panelScrollRef.current) panelScrollRef.current.scrollTop = 0
  }, [panelTab])

  function notify(message: string, durationMs = 2800, tone: ToastTone = 'success') {
    if (toastTimerRef.current !== undefined) window.clearTimeout(toastTimerRef.current)
    setToast({ message, tone })
    toastTimerRef.current = window.setTimeout(() => {
      setToast(null)
      toastTimerRef.current = undefined
    }, durationMs)
  }

  function selectCoordinates(next: Coordinates, nextStateCode = activeStateCode) {
    const state = getStateDefinition(nextStateCode)
    const nextInputs = { ...EMPTY_SITE_INPUTS, location: state.name }
    setHasSelection(true)
    setActiveStateCode(state.code)
    setCoordinates(next)
    setInputs(nextInputs)
    inputsRef.current = nextInputs
    officialDataRef.current = undefined
    parcelRef.current = undefined
    overlaysRef.current = null
    hazardsRef.current = null
    setOfficialData(undefined)
    setParcel(undefined)
    setOverlays(null)
    setHazards(null)
    setHazardsLoading(true)
    setOverlaysLoading(false)
    setParcelLoading(true)
    setAnalysisLoading(true)
    setSourcesPending(OFFICIAL_SOURCE_COUNT)
    setAnalysis(analyzeSite(next, nextInputs))
    setCurrentId(null)
    setDirty(false)
    setPanelTab('analysis')
  }

  function setLocationLabel(label: string) {
    setInputs((current) => {
      const next = { ...current, location: label }
      inputsRef.current = next
      return next
    })
  }

  function updateInputs(next: SiteInputs) {
    setInputs(next)
    inputsRef.current = next
    setDirty(true)
  }

  function runAnalysis() {
    setAnalysis(analyzeSite(coordinates, inputs, officialData, parcel?.status === 'found', overlays, hazards, parcel))
    setDirty(false)
    setPanelTab('analysis')
  }

  function changeState(code: string) {
    const state = getStateDefinition(code)
    const nextInputs = { ...EMPTY_SITE_INPUTS, location: state.name }
    setActiveStateCode(state.code)
    setHasSelection(false)
    setCoordinates(state.center)
    setInputs(nextInputs)
    inputsRef.current = nextInputs
    officialDataRef.current = undefined
    parcelRef.current = undefined
    overlaysRef.current = null
    hazardsRef.current = null
    setOfficialData(undefined)
    setParcel(undefined)
    setOverlays(null)
    setHazards(null)
    setHazardsLoading(false)
    setOverlaysLoading(false)
    setParcelLoading(false)
    setAnalysisLoading(false)
    setSourcesPending(0)
    setAnalysis(analyzeSite(state.center, nextInputs))
    setCurrentId(null)
    setDirty(false)
    setPanelTab('analysis')
    setView('explorer')
    setMobileMenu(false)
  }

  // Keeps the in-memory portfolio and the persisted copy in sync. Returns
  // whether the write actually landed so callers can suppress their own
  // success message when storage rejected it. A failed write does not roll
  // back the in-memory state — the session stays usable; the toast warns the
  // change won't survive a reload.
  function persistSites(next: SavedSite[]): boolean {
    sitesRef.current = next
    setSites(next)
    const result = saveSites(next)
    if (!result.ok) {
      notify(
        result.reason === 'quota'
          ? 'Browser storage is full — this change is in memory but was not saved. Export or delete sites, then try again.'
          : 'Could not write to browser storage — this change was not saved and will be lost on reload.',
        6500,
        'error',
      )
      return false
    }
    if (result.nearLimit) {
      notify('Heads up: browser storage is nearly full. Export or delete sites soon to avoid losing new saves.', 6500, 'warning')
    }
    return true
  }

  function saveCurrentSite() {
    if (!hasSelection || screeningBusy) return
    const state = getStateDefinition(activeStateCode)
    const existingSite = sites.find((site) => site.id === currentId)
    const finalInputs = { ...inputs, name: inputs.name.trim() || `${state.name} site ${coordinates.lat.toFixed(3)}, ${coordinates.lng.toFixed(3)}` }
    const finalAnalysis = analyzeSite(coordinates, finalInputs, officialData, parcel?.status === 'found', overlays, hazards, parcel)
    const screeningArea = parcel?.status === 'found' && parcel.boundary
      ? { kind: 'parcel' as const, provider: parcel.provenance?.source, boundary: parcel.boundary }
      : existingSite?.screeningArea ?? { kind: 'point' as const }
    const now = new Date().toISOString()
    const parcelSnapshot = snapshotParcel(parcel) ?? existingSite?.parcel
    const jurisdiction = jurisdictionProfile ?? existingSite?.jurisdiction
    const authority = officialData?.authority.available ? officialData.authority.value : existingSite?.authority
    const buildableEnvelope = snapshotBuildableEnvelope(overlays) ?? existingSite?.buildableEnvelope
    let saved: boolean
    if (currentId) {
      const next = sites.map((site) => site.id === currentId ? { ...site, stateCode: activeStateCode, inputs: finalInputs, coordinates, analysis: finalAnalysis, screeningArea, parcel: parcelSnapshot, authority, jurisdiction, buildableEnvelope, updatedAt: now } : site)
      saved = persistSites(next)
    } else {
      const savedSite: SavedSite = { id: crypto.randomUUID(), stateCode: activeStateCode, inputs: finalInputs, coordinates, analysis: finalAnalysis, screeningArea, parcel: parcelSnapshot, authority, jurisdiction, buildableEnvelope, createdAt: now, updatedAt: now }
      saved = persistSites([savedSite, ...sites])
      setCurrentId(savedSite.id)
    }
    setInputs(finalInputs)
    inputsRef.current = finalInputs
    setAnalysis(finalAnalysis)
    setDirty(false)
    // persistSites already surfaces a failure/near-limit toast; only announce
    // the plain success case here.
    if (saved) notify('Site saved to this browser')
  }

  function openSite(site: SavedSite) {
    const restoredParcel = restoreParcel(site)
    setHasSelection(true)
    setActiveStateCode(site.stateCode)
    setCoordinates(site.coordinates)
    setInputs(site.inputs)
    inputsRef.current = site.inputs
    officialDataRef.current = undefined
    parcelRef.current = restoredParcel
    overlaysRef.current = null
    hazardsRef.current = null
    setOfficialData(undefined)
    setParcel(restoredParcel)
    setOverlays(null)
    setHazards(null)
    setHazardsLoading(true)
    setOverlaysLoading(false)
    setParcelLoading(true)
    setAnalysisLoading(true)
    setSourcesPending(OFFICIAL_SOURCE_COUNT)
    setAnalysis(site.analysis)
    setCurrentId(site.id)
    setDirty(false)
    setPanelTab('analysis')
    setView('explorer')
    setMobileMenu(false)
  }

  function showReport(site: SavedSite, returnView: 'explorer' | 'saved' = 'saved') {
    setReportSite(site)
    setReportReturnView(returnView)
    setView('report')
  }

  function reportCurrent() {
    if (!hasSelection || screeningBusy) return
    const existingSite = sites.find((site) => site.id === currentId)
    const parcelSnapshot = snapshotParcel(parcel) ?? existingSite?.parcel
    const site: SavedSite = {
      id: currentId ?? 'preview', stateCode: activeStateCode, coordinates, inputs,
      analysis: dirty ? analyzeSite(coordinates, inputs, officialData, parcel?.status === 'found', overlays, hazards, parcel) : analysis,
      screeningArea: parcel?.status === 'found' && parcel.boundary
        ? { kind: 'parcel', provider: parcel.provenance?.source, boundary: parcel.boundary }
        : existingSite?.screeningArea ?? { kind: 'point' },
      parcel: parcelSnapshot,
      authority: officialData?.authority.available ? officialData.authority.value : existingSite?.authority,
      jurisdiction: jurisdictionProfile ?? existingSite?.jurisdiction,
      buildableEnvelope: snapshotBuildableEnvelope(overlays) ?? existingSite?.buildableEnvelope,
      createdAt: new Date().toISOString(), updatedAt: new Date().toISOString(),
    }
    showReport(site, 'explorer')
  }

  function deleteSite(id: string) {
    const site = sites.find((item) => item.id === id)
    if (!site || !window.confirm(`Delete “${site.inputs.name || 'Untitled site'}” from this browser?`)) return
    const removed = persistSites(sites.filter((item) => item.id !== id))
    if (currentId === id) setCurrentId(null)
    if (removed) notify('Site deleted')
  }

  async function importBatch(rows: BatchScreeningRow[], onProgress: (completed: number, total: number) => void): Promise<BatchScreeningResult[]> {
    const results = await screenBatch(rows, (completed, total) => onProgress(completed, total))
    const imported = results.flatMap((result) => result.site ? [result.site] : [])
    const failedCount = results.length - imported.length
    const stored = imported.length ? persistSites([...imported, ...sitesRef.current]) : true
    // persistSites surfaces its own storage-failure toast; only report the
    // batch tally when the write actually persisted.
    if (stored) notify(`${imported.length} batch site${imported.length === 1 ? '' : 's'} saved${failedCount ? ` · ${failedCount} failed` : ''}`)
    return results
  }

  async function rescreenOutdated(onProgress: (completed: number, total: number) => void): Promise<{ updated: number; failed: number }> {
    const outdated = sitesRef.current.filter((site) => site.analysis.scoringVersion !== SCORING_VERSION)
    if (!outdated.length) return { updated: 0, failed: 0 }
    const results = await rescreenSites(outdated, onProgress)
    const updatedById: Record<string, SavedSite> = {}
    for (const result of results) if (result.site) updatedById[result.id] = result.site
    const updated = Object.keys(updatedById).length
    const stored = updated ? persistSites(sitesRef.current.map((site) => updatedById[site.id] ?? site)) : true
    const failed = results.length - updated
    if (stored) notify(`${updated} site${updated === 1 ? '' : 's'} re-screened on the current scale${failed ? ` · ${failed} failed` : ''}`)
    return { updated, failed }
  }

  function navigate(next: View) {
    setView(next)
    setMobileMenu(false)
  }

  function showResults() {
    setPanelTab('analysis')
    window.requestAnimationFrame(() => sitePanelRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' }))
  }

  function movePanelTab(event: React.KeyboardEvent<HTMLDivElement>) {
    if (!hasSelection || !['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
    event.preventDefault()
    const next: PanelTab = event.key === 'ArrowRight' || event.key === 'End' ? 'details' : 'analysis'
    setPanelTab(next)
    window.requestAnimationFrame(() => document.getElementById(`${next}-tab`)?.focus())
  }

  const liveNetAcres = (overlays?.buildableEnvelope.available ? overlays.buildableEnvelope.value?.adjustedNetAcres : undefined) ?? overlays?.netDevelopable?.netDevelopableAcres
  const priceEconomics = computePriceEconomics({ estimatedPrice: inputs.estimatedPrice, netAcres: liveNetAcres, grossAcres: inputs.acres, facts: parcel?.facts })
  const screeningBusy = analysisLoading || parcelLoading || overlaysLoading || hazardsLoading || sourcesPending > 0

  if (view === 'saved') return <AppFrame stateCode={activeStateCode} sitesCount={sites.length} active={view} mobileMenu={mobileMenu} setMobileMenu={setMobileMenu} onNavigate={navigate} onStateChange={changeState}><ErrorBoundary variant="inline" title="the portfolio" resetKeys={[sites.length]}><Suspense fallback={<div className="lazy-loading">Loading…</div>}><SavedSites sites={sites} onOpen={openSite} onReport={showReport} onDelete={deleteSite} onExplore={() => navigate('explorer')} onImportBatch={importBatch} onRescreenOutdated={rescreenOutdated} /></Suspense></ErrorBoundary>{toast && <Toast notice={toast} />}</AppFrame>
  if (view === 'report' && reportSite) return <AppFrame stateCode={activeStateCode} sitesCount={sites.length} active={view} mobileMenu={mobileMenu} setMobileMenu={setMobileMenu} onNavigate={navigate} onStateChange={changeState}><ErrorBoundary variant="inline" title="the report" resetKeys={[reportSite.id]}><Suspense fallback={<div className="lazy-loading">Loading…</div>}><SiteReport site={reportSite} onBack={() => navigate(reportReturnView)} /></Suspense></ErrorBoundary></AppFrame>

  return (
    <AppFrame stateCode={activeStateCode} sitesCount={sites.length} active={view} mobileMenu={mobileMenu} setMobileMenu={setMobileMenu} onNavigate={navigate} onStateChange={changeState}>
      <main className="explorer-layout">
        <div className="map-column">
          <ErrorBoundary variant="inline" title="the map" resetKeys={[activeStateCode]}>
            <MapExplorer key={activeStateCode} stateCode={activeStateCode} coordinates={coordinates} selected={hasSelection} parcel={parcel} parcelLoading={parcelLoading} overlays={overlays} onSelect={selectCoordinates} onLocationLabel={setLocationLabel} />
          </ErrorBoundary>
          {hasSelection ? <div className="map-site-strip">
            <div className="selected-coordinate-icon"><MapPin size={18} /></div>
            <div><span>Selected site</span><strong>{inputs.name || `Unnamed ${getStateDefinition(activeStateCode).name} location`}</strong><small className={`parcel-summary ${parcel?.status || 'loading'}`}>{parcelLoading ? 'Finding parcel boundary…' : parcel?.status === 'found' ? `${parcel.acres ? `${formatParcelAcres(parcel.acres)} acres · ` : ''}public parcel matched` : parcel?.message || 'Parcel boundary unavailable'}</small></div>
            <div className="coordinates"><span>LAT</span>{coordinates.lat.toFixed(6)}</div>
            <div className="coordinates"><span>LNG</span>{coordinates.lng.toFixed(6)}</div>
            <button onClick={showResults}>View results <ChevronRight size={15} /></button>
          </div> : <div className="map-site-strip map-start-strip"><div className="selected-coordinate-icon"><MousePointer2 size={18} /></div><div><span>No site selected</span><strong>Search an address or click a parcel to begin</strong><small>Your state capital is only the map viewport—not a screened site.</small></div></div>}
        </div>

        <aside className="site-panel" ref={sitePanelRef}>
          <div className="panel-tabs" role="tablist" aria-label="Site workspace" onKeyDown={movePanelTab}>
            <button id="analysis-tab" role="tab" tabIndex={panelTab === 'analysis' ? 0 : -1} aria-selected={panelTab === 'analysis'} aria-controls="site-panel-content" disabled={!hasSelection} className={panelTab === 'analysis' ? 'active' : ''} onClick={() => setPanelTab('analysis')}>Analysis {hasSelection && <em>{analysisLoading ? '…' : (analysis.gatedToManual ? 'Review' : (analysis.finalScore ?? '—'))}</em>}</button>
            <button id="details-tab" role="tab" tabIndex={panelTab === 'details' ? 0 : -1} aria-selected={panelTab === 'details'} aria-controls="site-panel-content" disabled={!hasSelection} className={panelTab === 'details' ? 'active' : ''} onClick={() => setPanelTab('details')}>Site inputs</button>
          </div>
          <div id="site-panel-content" role="tabpanel" aria-labelledby={`${panelTab}-tab`} className="panel-scroll" ref={panelScrollRef} tabIndex={0} aria-label={panelTab === 'details' ? 'Site inputs' : 'Site analysis'}>
            <ErrorBoundary variant="inline" title={panelTab === 'details' ? 'the input panel' : 'the analysis panel'} resetKeys={[coordinates.lat, coordinates.lng, currentId, panelTab]}>
              {!hasSelection ? <StartPanel stateName={getStateDefinition(activeStateCode).name} /> : panelTab === 'details' ? <SiteForm inputs={inputs} parcel={parcel} jurisdiction={jurisdictionProfile} authority={officialData?.authority.value} coverage={getCoverageTelemetry(coordinates, activeStateCode)} nationalContext={analysis.nationalContext} onChange={updateInputs} onAnalyze={runAnalysis} dirty={dirty} /> : <ScorePanel analysis={analysis} dirty={dirty} loading={analysisLoading} pendingSources={sourcesPending} fetchedAt={officialData?.fetchedAt} parcelOverlaysLoading={overlaysLoading} hazards={hazards} priceEconomics={priceEconomics} />}
            </ErrorBoundary>
          </div>
          <div className="panel-actions">
            <button className="secondary-button" disabled={!hasSelection || screeningBusy} onClick={reportCurrent}><FileText size={17} /> Report</button>
            <button className="primary-button" disabled={!hasSelection || screeningBusy} onClick={saveCurrentSite}><Save size={17} /> {screeningBusy ? 'Finishing screen…' : currentId ? 'Update saved site' : 'Save site'}</button>
          </div>
        </aside>
      </main>
      {toast && <Toast notice={toast} />}
    </AppFrame>
  )
}

function AppFrame({ children, stateCode, sitesCount, active, onNavigate, onStateChange, mobileMenu, setMobileMenu }: {
  children: React.ReactNode
  stateCode: string
  sitesCount: number
  active: View
  onNavigate: (view: View) => void
  onStateChange: (stateCode: string) => void
  mobileMenu: boolean
  setMobileMenu: (open: boolean) => void
}) {
  return (
    <div className="app-frame">
      <header className="app-header no-print">
        <button className="brand" onClick={() => onNavigate('explorer')}><span className="brand-icon"><MapPin size={20} /></span><span>Land<strong>Lens</strong></span></button>
        <label className="state-picker"><span>State</span><select aria-label="Active state" value={stateCode} onChange={(event) => onStateChange(event.target.value)}>{stateDefinitions.map((state) => <option key={state.code} value={state.code}>{state.name}</option>)}</select></label>
        <nav id="primary-navigation" className={mobileMenu ? 'open' : ''}>
          <button aria-current={active === 'explorer' ? 'page' : undefined} className={active === 'explorer' ? 'active' : ''} onClick={() => onNavigate('explorer')}><Map size={17} /> Map explorer</button>
          <button aria-current={active === 'saved' || active === 'report' ? 'page' : undefined} className={active === 'saved' || active === 'report' ? 'active' : ''} onClick={() => onNavigate('saved')}><FileText size={17} /> Saved sites <span>{sitesCount}</span></button>
        </nav>
        <div className="header-disclaimer"><ShieldCheck size={15} /> Saved locally · preliminary only</div>
        <button className="mobile-menu-button" aria-expanded={mobileMenu} aria-controls="primary-navigation" onClick={() => setMobileMenu(!mobileMenu)} aria-label="Toggle navigation">{mobileMenu ? <X /> : <Menu />}</button>
      </header>
      {children}
    </div>
  )
}

function StartPanel({ stateName }: { stateName: string }) {
  return (
    <div className="selection-empty">
      <div className="selection-empty-icon"><MapPin size={24} /></div>
      <span className="eyebrow">Start a site screen</span>
      <h1>Choose a real parcel</h1>
      <p>The map opens at the {stateName} state capital for orientation. LandLens will not score or save anything until you choose your site.</p>
      <ol>
        <li><Search size={17} /><div><strong>Find the land</strong><span>Search an address, city, or ZIP—or click directly on the map.</span></div></li>
        <li><ShieldCheck size={17} /><div><strong>Wait for public sources</strong><span>Parcel, hazard, infrastructure, and local-rule checks run automatically.</span></div></li>
        <li><CheckCircle2 size={17} /><div><strong>Decide what advances</strong><span>Review blockers, screened net acres, economics, and next diligence.</span></div></li>
      </ol>
      <small>Preliminary screening only. Public GIS is not a survey, title opinion, entitlement, or engineering decision.</small>
    </div>
  )
}

function Toast({ notice }: { notice: ToastNotice }) {
  const Icon = notice.tone === 'success' ? CheckCircle2 : AlertTriangle
  return <div className={`toast ${notice.tone}`} role={notice.tone === 'error' ? 'alert' : 'status'}><span><Icon size={14} /></span>{notice.message}</div>
}

export default App
