import { lazy, Suspense, useEffect, useRef, useState } from 'react'
import { AlertTriangle, CheckCircle2, ChevronRight, FileText, Filter, Map, MapPin, Menu, MousePointer2, Save, Search, ShieldCheck, X } from 'lucide-react'
import { MapExplorer } from './components/MapExplorer'
const SavedSites = lazy(() => import('./components/SavedSites').then(m => ({ default: m.SavedSites })))
import { ScorePanel } from './components/ScorePanel'
import { SiteForm } from './components/SiteForm'
import { SiteAssemblyPanel } from './components/SiteAssemblyPanel'
import { ParcelScreener } from './components/ParcelScreener'
import { AssemblyEnrichmentPanel } from './components/AssemblyEnrichmentPanel'
const SiteReport = lazy(() => import('./components/SiteReport').then(m => ({ default: m.SiteReport })))
import { fetchOfficialSiteData, OFFICIAL_SOURCE_COUNT, type OfficialSiteData } from './data/officialDataProvider'
import { fetchCanonicalParcelById, fetchParcelAt, formatParcelAcres } from './data/parcelProvider'
import { fetchParcelOverlays, recomputeSetbackAndNetDevelopable, type ParcelOverlayData } from './data/parcelOverlayProvider'
import { jurisdictionSetbackStandards } from './data/jurisdictions/setbackStandards'
import { fetchRegionalHazards, type RegionalHazardData } from './data/regionalHazardProvider'
import { registerDefaultLocalAdapters } from './data/localAdapters'
import { getStateDefinition, stateDefinitions } from './data/states'
import { getCoverageTelemetry } from './data/coverageProvider'
import type { CountyExplorationArea } from './data/zipAreaProvider'
import { rescreenSites, screenBatch, type BatchScreeningResult, type BatchScreeningRow } from './data/batchScreening'
import { beginCloudSiteOperation, deleteCloudSite, finishCloudSiteOperation, listCloudSites, mergeSitesByUpdatedAt, putCloudSite, SiteConflictError } from './data/siteRepository'
import { connectAndEnrichV2Site, deleteCanonicalV2Site, isV2SiteBinding, type V2ScreenerParcel } from './data/v2Api'
import { deleteSavedSiteEverywhere } from './data/siteDeletion'
import { analyzeSite, SCORING_VERSION } from './lib/scoring'
import { computePriceEconomics } from './lib/valuation'
import { analysisForParcelAssembly, isCompleteAssemblyEnrichment, parcelKey, parcelsOfSite, sameOrderedParcelIds, summarizeParcels, uniqueParcels } from './lib/siteParcels'
import { ErrorBoundary } from './components/ErrorBoundary'
import { clearStoredSites, hasStoredSites, loadSites, ownerScopedStorageKey, saveSites } from './lib/storage'
import { EMPTY_SITE_INPUTS, type BuildableEnvelopeSnapshot, type Coordinates, type ParcelSelection, type ParcelSnapshot, type SavedSite, type SiteAnalysis, type SiteInputs, type SiteStage } from './types/site'
import './App.css'

type View = 'explorer' | 'screener' | 'saved' | 'report'
type PanelTab = 'details' | 'analysis'
type ToastTone = 'success' | 'warning' | 'error'
type SyncStatus = 'checking' | 'synced' | 'local' | 'error'

interface ToastNotice {
  message: string
  tone: ToastTone
}

const INITIAL_STATE_CODE = 'TX'
const INITIAL_STATE = getStateDefinition(INITIAL_STATE_CODE)
const INITIAL_COORDINATES: Coordinates = INITIAL_STATE.center
const CLOUD_CACHE_OWNER_KEY = 'landlens.cloud-cache-owner.v1'
const CLOUD_MIGRATION_PREFIX = 'landlens.cloud-migrated.v1.'
const PENDING_DELETES_PREFIX = 'landlens.cloud-pending-deletes.v1.'

function safeStorageGet(key: string): string | null {
  try {
    return localStorage.getItem(key)
  } catch {
    return null
  }
}

interface PendingDelete {
  id: string
  expectedRevision: number
  operationId?: string
}

function pendingDeletesKey(ownerFingerprint: string): string {
  return `${PENDING_DELETES_PREFIX}${ownerFingerprint}`
}

function loadPendingDeletes(ownerFingerprint: string): PendingDelete[] {
  try {
    const parsed = JSON.parse(localStorage.getItem(pendingDeletesKey(ownerFingerprint)) ?? '[]')
    if (!Array.isArray(parsed)) return []
    return parsed.filter((item): item is PendingDelete => (
      item &&
      typeof item.id === 'string' &&
      Number.isInteger(item.expectedRevision) &&
      item.expectedRevision > 0 &&
      (item.operationId === undefined || /^[0-9a-f-]{36}$/i.test(item.operationId))
    ))
  } catch {
    return []
  }
}

function savePendingDeletes(ownerFingerprint: string, pending: PendingDelete[]): boolean {
  try {
    if (pending.length) localStorage.setItem(pendingDeletesKey(ownerFingerprint), JSON.stringify(pending))
    else localStorage.removeItem(pendingDeletesKey(ownerFingerprint))
    return true
  } catch {
    // D1 remains authoritative. A disabled/full recovery cache must never
    // prevent the already-queued cloud mutation from running.
    return false
  }
}

// Register verified local jurisdiction adapters (Travis County easements,
// etc.). Idempotent — safe to call once at module load.
registerDefaultLocalAdapters()

function snapshotParcel(parcel?: ParcelSelection, coordinates?: Coordinates): ParcelSnapshot | undefined {
  if (parcel?.status !== 'found' || !parcel.id) return undefined
  return { id: parcel.id, acres: parcel.acres, acreageKind: parcel.acreageKind, facts: parcel.facts, provenance: parcel.provenance, coordinates, boundary: parcel.boundary }
}

function snapshotBuildableEnvelope(overlays?: ParcelOverlayData | null): BuildableEnvelopeSnapshot | undefined {
  const envelope = overlays?.buildableEnvelope.value
  if (!overlays?.buildableEnvelope.available || !envelope) return undefined
  return { ...envelope, provenance: overlays.buildableEnvelope.provenance }
}

function restoreParcel(site: SavedSite): ParcelSelection | undefined {
  const savedParcel = parcelsOfSite(site)[0]
  if (!savedParcel) return undefined
  return {
    status: 'found', message: 'Saved public parcel snapshot; refreshing live source.',
    id: savedParcel.id, acres: savedParcel.acres, acreageKind: savedParcel.acreageKind,
    facts: savedParcel.facts, provenance: savedParcel.provenance,
    boundary: savedParcel.boundary ?? (site.screeningArea?.kind === 'parcel' ? site.screeningArea.boundary : undefined),
  }
}

function sameParcelAssembly(left: ParcelSnapshot[], right: ParcelSnapshot[]): boolean {
  return left.map((item) => parcelKey(item)).join('|') === right.map((item) => parcelKey(item)).join('|')
}

function compatibleSiteEnrichment(site: SavedSite | undefined, parcels: ParcelSnapshot[], intendedUse: SiteInputs['intendedUse']) {
  if (!site || !sameParcelAssembly(parcelsOfSite(site), parcels)) return undefined
  const parcelIds = parcels.map((parcel) => parcel.id)
  if (!site.v2Binding?.connectedParcelIds || !sameOrderedParcelIds(site.v2Binding.connectedParcelIds, parcelIds)) return undefined
  return isCompleteAssemblyEnrichment(site.assemblyEnrichment, parcels.length, {
    intendedUse,
    siteVersion: site.v2Binding?.siteVersion,
    parcelIds,
  }) ? site.assemblyEnrichment : undefined
}

function App() {
  const [view, setView] = useState<View>('explorer')
  const [panelTab, setPanelTab] = useState<PanelTab>('analysis')
  const [hasSelection, setHasSelection] = useState(false)
  const [explorationArea, setExplorationArea] = useState<CountyExplorationArea | null>(null)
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
  const [parcelAssembly, setParcelAssembly] = useState<ParcelSnapshot[]>([])
  const [parcelLoading, setParcelLoading] = useState(false)
  const [sites, setSites] = useState<SavedSite[]>([])
  const [syncStatus, setSyncStatus] = useState<SyncStatus>('checking')
  const [syncAttempt, setSyncAttempt] = useState(0)
  const [currentId, setCurrentId] = useState<string | null>(null)
  const [reportSite, setReportSite] = useState<SavedSite | null>(null)
  const [reportReturnView, setReportReturnView] = useState<'explorer' | 'saved'>('saved')
  const [dirty, setDirty] = useState(false)
  const [toast, setToast] = useState<ToastNotice | null>(null)
  const [mobileMenu, setMobileMenu] = useState(false)
  const [v2SiteStatus, setV2SiteStatus] = useState<Record<string, { busy: boolean; message: string; tone: 'success' | 'warning' | 'error' }>>({})
  const panelScrollRef = useRef<HTMLDivElement>(null)
  const sitePanelRef = useRef<HTMLElement>(null)
  const sitesRef = useRef(sites)
  const localRecoveryRef = useRef<SavedSite[]>(safeStorageGet(CLOUD_CACHE_OWNER_KEY) ? [] : loadSites())
  const cacheEnabledRef = useRef(false)
  const revisionsRef = useRef(new globalThis.Map<string, number>())
  const ownerFingerprintRef = useRef<string | undefined>(undefined)
  const syncQueueRef = useRef<Promise<void>>(Promise.resolve())
  const toastTimerRef = useRef<number | undefined>(undefined)
  const inputsRef = useRef(inputs)
  const officialDataRef = useRef<OfficialSiteData | undefined>(undefined)
  const parcelRef = useRef<ParcelSelection | undefined>(undefined)
  const exactParcelRef = useRef<ParcelSelection | undefined>(undefined)
  const overlaysRef = useRef<ParcelOverlayData | null>(null)
  const hazardsRef = useRef<RegionalHazardData | null>(null)

  useEffect(() => {
    inputsRef.current = inputs
  }, [inputs])

  useEffect(() => {
    sitesRef.current = sites
  }, [sites])

  function updateSyncStatus(status: SyncStatus) {
    setSyncStatus(status)
  }

  useEffect(() => {
    const controller = new AbortController()
    let current = true
    void (async () => {
      try {
        const cloud = await listCloudSites(controller.signal)
        if (!current) return
        ownerFingerprintRef.current = cloud.ownerFingerprint
        const ownerCacheKey = ownerScopedStorageKey(cloud.ownerFingerprint)
        const migrationKey = `${CLOUD_MIGRATION_PREFIX}${cloud.ownerFingerprint}`
        const alreadyMigrated = safeStorageGet(migrationKey) === 'yes'
        const cachedOwner = safeStorageGet(CLOUD_CACHE_OWNER_KEY)
        const ownerMatches = cachedOwner === cloud.ownerFingerprint
        const scopedCacheExists = hasStoredSites(ownerCacheKey)
        const localSites = scopedCacheExists
          ? loadSites(ownerCacheKey)
          : ownerMatches ? loadSites() : cachedOwner ? [] : localRecoveryRef.current
        localRecoveryRef.current = localSites
        let cloudRecords = cloud.records
        const pendingDeletedIds = new Set<string>()
        {
          const pendingById = new globalThis.Map(
            loadPendingDeletes(cloud.ownerFingerprint).map((pending) => [pending.id, pending]),
          )
          for (const record of cloudRecords) {
            if (record.operation?.operation === 'delete') {
              pendingById.set(record.site.id, {
                id: record.site.id,
                expectedRevision: record.operation.expectedRevision,
                operationId: record.operation.operationId,
              })
            }
          }
          const pendingDeletes = Array.from(pendingById.values())
          const unresolved: PendingDelete[] = []
          for (const pending of pendingDeletes) {
            pendingDeletedIds.add(pending.id)
            const remote = cloudRecords.find((record) => record.site.id === pending.id)
            const recoverySite = remote?.site ?? localSites.find((site) => site.id === pending.id)
            if (remote && remote.revision !== pending.expectedRevision) {
              unresolved.push(pending)
              continue
            }
            const operationId = pending.operationId ?? crypto.randomUUID()
            try {
              await beginCloudSiteOperation(
                pending.id,
                pending.expectedRevision,
                'delete',
                operationId,
              )
              if (recoverySite && isV2SiteBinding(recoverySite.v2Binding)) {
                await deleteCanonicalV2Site(recoverySite.v2Binding, recoverySite.id, controller.signal, true)
              }
              await deleteCloudSite(pending.id, pending.expectedRevision, operationId)
              cloudRecords = cloudRecords.filter((record) => record.site.id !== pending.id)
            } catch {
              unresolved.push({ ...pending, operationId })
            }
          }
          savePendingDeletes(cloud.ownerFingerprint, unresolved)
          if (unresolved.length) throw new SiteConflictError()
        }
        revisionsRef.current = new globalThis.Map(cloudRecords.map((record) => [record.site.id, record.revision]))
        const cloudSites = cloudRecords.map((record) => record.site)
        const retainedLocalSites = localSites.filter((site) => !pendingDeletedIds.has(site.id))
        const isUnownedLegacy = !cachedOwner && !scopedCacheExists && !alreadyMigrated && retainedLocalSites.length > 0
        const importLegacy = isUnownedLegacy && window.confirm(
          `LandLens found ${retainedLocalSites.length} browser-saved site${retainedLocalSites.length === 1 ? '' : 's'} from before private cloud sync. Import ${retainedLocalSites.length === 1 ? 'it' : 'them'} into this signed-in portfolio?`,
        )
        const mayMergeLocal = scopedCacheExists || ownerMatches || importLegacy
        cacheEnabledRef.current = true
        let nextSites = mayMergeLocal ? mergeSitesByUpdatedAt(retainedLocalSites, cloudSites) : cloudSites

        if (mayMergeLocal) {
          for (const site of nextSites) {
            const remote = cloudRecords.find((record) => record.site.id === site.id)
            if (remote && remote.site.updatedAt.localeCompare(site.updatedAt) >= 0) continue
            const stored = await putCloudSite(site, remote?.revision ?? 0)
            revisionsRef.current.set(site.id, stored.revision)
          }
          const intendedSites = nextSites
          const verified = await listCloudSites(controller.signal)
          if (!current) return
          revisionsRef.current = new globalThis.Map(verified.records.map((record) => [record.site.id, record.revision]))
          const verifiedById = new globalThis.Map(verified.records.map((record) => [record.site.id, record.site]))
          if (intendedSites.some((site) => verifiedById.get(site.id)?.updatedAt !== site.updatedAt)) {
            throw new Error('Cloud migration verification failed.')
          }
          nextSites = verified.records.map((record) => record.site)
          try {
            localStorage.setItem(migrationKey, 'yes')
          } catch {
            // Owner-scoped cache still keeps the verified portfolio durable.
          }
        }

        sitesRef.current = nextSites
        setSites(nextSites)
        if (cacheEnabledRef.current) {
          saveSites(nextSites, ownerCacheKey)
          if (ownerMatches) {
            clearStoredSites()
            try {
              localStorage.removeItem(CLOUD_CACHE_OWNER_KEY)
            } catch {
              // Legacy marker removal is best-effort after scoped migration.
            }
          }
          localRecoveryRef.current = nextSites
        }
        updateSyncStatus('synced')
      } catch (error) {
        if (!current || controller.signal.aborted) return
        if (error instanceof SiteConflictError) {
          updateSyncStatus('error')
          return
        }
        // Never expose a legacy owner-marked cache when the current platform
        // identity could not be confirmed. Anonymous browser data has no owner
        // marker and remains available offline.
        const localSites = safeStorageGet(CLOUD_CACHE_OWNER_KEY) ? [] : localRecoveryRef.current
        sitesRef.current = localSites
        setSites(localSites)
        cacheEnabledRef.current = true
        updateSyncStatus('local')
      }
    })()
    return () => {
      current = false
      controller.abort()
    }
  }, [syncAttempt])

  useEffect(() => {
    const retry = () => {
      setSyncStatus('checking')
      setSyncAttempt((attempt) => attempt + 1)
    }
    window.addEventListener('online', retry)
    return () => window.removeEventListener('online', retry)
  }, [])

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
    const exactParcel = exactParcelRef.current
    exactParcelRef.current = undefined
    void (exactParcel ? Promise.resolve(exactParcel) : fetchParcelAt(coordinates, activeStateCode, controller.signal)).then((result) => {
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

  function selectCoordinates(next: Coordinates, nextStateCode = activeStateCode, preserveAssembly?: boolean) {
    const state = getStateDefinition(nextStateCode)
    const continuingAssembly = preserveAssembly ?? (parcelAssembly.length > 0 && state.code === activeStateCode)
    const nextInputs = continuingAssembly ? inputsRef.current : { ...EMPTY_SITE_INPUTS, location: state.name }
    setHasSelection(true)
    setExplorationArea(null)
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
    if (!continuingAssembly) {
      setParcelAssembly([])
      setCurrentId(null)
    }
    setDirty(false)
    setPanelTab('analysis')
  }

  function exploreCountyArea(area: CountyExplorationArea) {
    const state = getStateDefinition(area.stateCode)
    const nextInputs = { ...EMPTY_SITE_INPUTS, location: `${area.zipCode}, ${area.countyName}` }
    setExplorationArea(area)
    setActiveStateCode(state.code)
    setHasSelection(false)
    setCoordinates(area.center)
    setInputs(nextInputs)
    inputsRef.current = nextInputs
    officialDataRef.current = undefined
    parcelRef.current = undefined
    exactParcelRef.current = undefined
    overlaysRef.current = null
    hazardsRef.current = null
    setOfficialData(undefined)
    setParcel(undefined)
    setParcelAssembly([])
    setOverlays(null)
    setHazards(null)
    setHazardsLoading(false)
    setOverlaysLoading(false)
    setParcelLoading(false)
    setAnalysisLoading(false)
    setSourcesPending(0)
    setAnalysis(analyzeSite(area.center, nextInputs))
    setCurrentId(null)
    setDirty(false)
    setPanelTab('analysis')
    setView('explorer')
    setMobileMenu(false)
  }

  async function openScreenerParcel(candidate: V2ScreenerParcel) {
    if (!candidate.centroid) {
      notify('The canonical parcel does not publish a valid map location.', 6500, 'error')
      return
    }
    try {
      const exactParcel = await fetchCanonicalParcelById(candidate.id)
      exactParcelRef.current = exactParcel
      selectCoordinates(candidate.centroid, candidate.stateCode, false)
      setView('explorer')
    } catch (error) {
      notify(error instanceof Error ? error.message : 'The exact canonical parcel could not be opened.', 6500, 'error')
    }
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
    setExplorationArea(null)
    setCoordinates(state.center)
    setInputs(nextInputs)
    inputsRef.current = nextInputs
    officialDataRef.current = undefined
    parcelRef.current = undefined
    overlaysRef.current = null
    hazardsRef.current = null
    setOfficialData(undefined)
    setParcel(undefined)
    setParcelAssembly([])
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
    setView(view === 'screener' ? 'screener' : 'explorer')
    setMobileMenu(false)
  }

  function queueCloudSync(previous: SavedSite[], next: SavedSite[]): Promise<void> {
    const previousById = new globalThis.Map(previous.map((site) => [site.id, site]))
    const nextById = new globalThis.Map(next.map((site) => [site.id, site]))
    const changed = next.filter((site) => {
      const prior = previousById.get(site.id)
      return !prior || JSON.stringify(prior) !== JSON.stringify(site)
    })
    const deleted = previous.filter((site) => !nextById.has(site.id))
    const snapshot = next
    const ownerFingerprint = ownerFingerprintRef.current
    if (ownerFingerprint && deleted.length) {
      const pending = new globalThis.Map(loadPendingDeletes(ownerFingerprint).map((item) => [item.id, item]))
      for (const site of deleted) {
        const expectedRevision = revisionsRef.current.get(site.id)
        const prior = pending.get(site.id)
        if (expectedRevision) pending.set(site.id, { id: site.id, expectedRevision, operationId: prior?.operationId })
      }
      savePendingDeletes(ownerFingerprint, Array.from(pending.values()))
    }

    const operation = syncQueueRef.current.then(async () => {
        for (const site of changed) {
          const stored = await putCloudSite(site, revisionsRef.current.get(site.id) ?? 0)
          revisionsRef.current.set(site.id, stored.revision)
        }
        for (const site of deleted) {
          const revision = revisionsRef.current.get(site.id)
          if (!revision) continue
          const pendingDelete = ownerFingerprint
            ? loadPendingDeletes(ownerFingerprint).find((pending) => pending.id === site.id)
            : undefined
          await deleteCloudSite(site.id, revision, pendingDelete?.operationId)
          revisionsRef.current.delete(site.id)
          if (ownerFingerprint) {
            savePendingDeletes(ownerFingerprint, loadPendingDeletes(ownerFingerprint).filter((pending) => pending.id !== site.id))
          }
        }
        if (sitesRef.current === snapshot) {
          if (cacheEnabledRef.current && ownerFingerprintRef.current) {
            saveSites(snapshot, ownerScopedStorageKey(ownerFingerprintRef.current))
            localRecoveryRef.current = snapshot
          }
          updateSyncStatus('synced')
        }
      })
    syncQueueRef.current = operation.catch((error) => {
        updateSyncStatus('error')
        notify(
          error instanceof SiteConflictError
            ? error.message
            : 'Cloud sync was interrupted. Your current portfolio remains in this browser until sync recovers.',
          6500,
          'error',
        )
      })
    return operation
  }

  // Anonymous visitors use browser storage as the portfolio. Once authenticated
  // cloud storage is available, the browser copy becomes its recovery buffer.
  function persistSites(next: SavedSite[]): boolean {
    if (!ownerFingerprintRef.current) {
      const result = saveSites(next)
      if (!result.ok) {
        notify(
          result.reason === 'quota'
            ? 'This browser is out of storage. Export a backup before adding more sites.'
            : 'This browser could not save the portfolio. Export a backup before leaving.',
          6500,
          'error',
        )
        return false
      }
      sitesRef.current = next
      setSites(next)
      localRecoveryRef.current = next
      updateSyncStatus('local')
      if (result.nearLimit) notify('This browser is nearly out of portfolio storage. Keep a JSON backup.', 6500, 'warning')
      return true
    }
    const previous = sitesRef.current
    const result = saveSites(next, ownerScopedStorageKey(ownerFingerprintRef.current))
    if (!result.ok) {
      notify(
        result.reason === 'quota'
          ? 'The browser recovery cache is full, so this change was not saved. Free space or export a backup and retry.'
          : 'The browser recovery cache is unavailable, so this change was not saved. Restore storage access and retry.',
        6500,
        'error',
      )
      return false
    }
    cacheEnabledRef.current = true
    localRecoveryRef.current = next
    sitesRef.current = next
    setSites(next)
    if (result.nearLimit) {
      notify('The browser recovery cache is nearly full. Private cloud storage remains authoritative; keep a JSON backup as well.', 6500, 'warning')
    }
    updateSyncStatus('checking')
    void queueCloudSync(previous, next)
    return true
  }

  // Deletion is a small saga: canonical evidence is removed first, then the
  // D1 tombstone is awaited while the visible portfolio remains unchanged.
  // Only after D1 confirms the delete do we update React/browser recovery
  // state. A failed D1 request therefore has an intact record to retry, while
  // the canonical DELETE itself is safely idempotent.
  async function persistDeletionDurably(next: SavedSite[]): Promise<boolean> {
    if (!ownerFingerprintRef.current) return persistSites(next)
    const previous = sitesRef.current
    updateSyncStatus('checking')
    await queueCloudSync(previous, next)
    sitesRef.current = next
    setSites(next)
    localRecoveryRef.current = next
    if (cacheEnabledRef.current) {
      const result = saveSites(next, ownerScopedStorageKey(ownerFingerprintRef.current))
      if (!result.ok) {
        notify('The site was deleted from private cloud storage, but the browser recovery cache could not be updated.', 6500, 'warning')
      }
    }
    updateSyncStatus('synced')
    return true
  }

  function saveCurrentSite() {
    if (!hasSelection || screeningBusy) return
    const state = getStateDefinition(activeStateCode)
    const existingSite = sites.find((site) => site.id === currentId)
    const finalInputs = { ...inputs, name: inputs.name.trim() || `${state.name} site ${coordinates.lat.toFixed(3)}, ${coordinates.lng.toFixed(3)}` }
    const currentParcel = snapshotParcel(parcel, coordinates)
    const assembledParcels = uniqueParcels(parcelAssembly.length ? parcelAssembly : currentParcel ? [currentParcel] : existingSite ? parcelsOfSite(existingSite) : [])
    const assemblyEnrichment = compatibleSiteEnrichment(existingSite, assembledParcels, finalInputs.intendedUse)
    const enrichmentContext = { intendedUse: finalInputs.intendedUse, siteVersion: existingSite?.v2Binding?.siteVersion }
    const finalAnalysis = analysisForParcelAssembly(analyzeSite(coordinates, finalInputs, officialData, parcel?.status === 'found', overlays, hazards, parcel), assembledParcels.length, assemblyEnrichment, enrichmentContext)
    const screeningArea = assembledParcels.length > 1
      ? { kind: 'custom' as const, provider: 'Ordered parcel assembly; boundaries are not geometrically unioned' }
      : assembledParcels[0]?.boundary
        ? { kind: 'parcel' as const, provider: assembledParcels[0].provenance?.source, boundary: assembledParcels[0].boundary }
        : existingSite?.screeningArea ?? { kind: 'point' as const }
    const now = new Date().toISOString()
    const parcelSnapshot = assembledParcels[0] ?? existingSite?.parcel
    const jurisdiction = jurisdictionProfile ?? existingSite?.jurisdiction
    const authority = officialData?.authority.available ? officialData.authority.value : existingSite?.authority
    // The live overlay calculation covers only the currently loaded parcel.
    // Never present that geometry as an assembly-wide envelope.
    const buildableEnvelope = assembledParcels.length > 1 ? undefined : snapshotBuildableEnvelope(overlays) ?? existingSite?.buildableEnvelope
    let saved: boolean
    if (currentId) {
      const next = sites.map((site) => site.id === currentId ? { ...site, stateCode: activeStateCode, inputs: finalInputs, coordinates, analysis: finalAnalysis, screeningArea, parcels: assembledParcels, parcel: parcelSnapshot, assemblyEnrichment, authority, jurisdiction, buildableEnvelope, updatedAt: now } : site)
      saved = persistSites(next)
    } else {
      const savedSite: SavedSite = { id: crypto.randomUUID(), stage: 'new', stateCode: activeStateCode, inputs: finalInputs, coordinates, analysis: finalAnalysis, screeningArea, parcels: assembledParcels, parcel: parcelSnapshot, authority, jurisdiction, buildableEnvelope, createdAt: now, updatedAt: now }
      saved = persistSites([savedSite, ...sites])
      if (saved) setCurrentId(savedSite.id)
    }
    setInputs(finalInputs)
    inputsRef.current = finalInputs
    setAnalysis(finalAnalysis)
    setDirty(false)
    // persistSites already surfaces a failure/near-limit toast; only announce
    // the plain success case here.
    if (saved) notify(ownerFingerprintRef.current ? 'Site saved · private cloud sync queued' : 'Site saved locally · cloud sync will retry')
  }

  function openSite(site: SavedSite) {
    const restoredParcel = restoreParcel(site)
    setHasSelection(true)
    setExplorationArea(null)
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
    setParcelAssembly(parcelsOfSite(site))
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
    const currentParcel = snapshotParcel(parcel, coordinates)
    const assembledParcels = uniqueParcels(parcelAssembly.length ? parcelAssembly : currentParcel ? [currentParcel] : existingSite ? parcelsOfSite(existingSite) : [])
    const parcelSnapshot = assembledParcels[0] ?? existingSite?.parcel
    const reportEnrichment = compatibleSiteEnrichment(existingSite, assembledParcels, inputs.intendedUse)
    const reportBaseAnalysis = existingSite?.assemblyEnrichment && !reportEnrichment
      ? analyzeSite(coordinates, inputs, officialData, parcel?.status === 'found', overlays, hazards, parcel)
      : dirty ? analyzeSite(coordinates, inputs, officialData, parcel?.status === 'found', overlays, hazards, parcel) : analysis
    const site: SavedSite = {
      id: currentId ?? 'preview', stage: existingSite?.stage ?? 'new', stateCode: activeStateCode, coordinates, inputs,
      analysis: analysisForParcelAssembly(reportBaseAnalysis, assembledParcels.length, reportEnrichment, { intendedUse: inputs.intendedUse, siteVersion: existingSite?.v2Binding?.siteVersion }),
      screeningArea: assembledParcels.length > 1
        ? { kind: 'custom', provider: 'Ordered parcel assembly; boundaries are not geometrically unioned' }
        : assembledParcels[0]?.boundary
        ? { kind: 'parcel', provider: assembledParcels[0].provenance?.source, boundary: assembledParcels[0].boundary }
        : existingSite?.screeningArea ?? { kind: 'point' },
      parcels: assembledParcels,
      parcel: parcelSnapshot,
      v2Binding: existingSite?.v2Binding,
      assemblyEnrichment: reportEnrichment,
      authority: officialData?.authority.available ? officialData.authority.value : existingSite?.authority,
      jurisdiction: jurisdictionProfile ?? existingSite?.jurisdiction,
      buildableEnvelope: assembledParcels.length > 1 ? undefined : snapshotBuildableEnvelope(overlays) ?? existingSite?.buildableEnvelope,
      createdAt: new Date().toISOString(), updatedAt: new Date().toISOString(),
    }
    showReport(site, 'explorer')
  }

  function setAssembly(next: ParcelSnapshot[]) {
    const unique = uniqueParcels(next)
    setParcelAssembly(unique)
    const summary = summarizeParcels(unique)
    const nextInputs = { ...inputsRef.current, acres: summary.acreageParcelCount > 0 ? formatParcelAcres(summary.summedAcres) : '' }
    inputsRef.current = nextInputs
    setInputs(nextInputs)
    setDirty(true)
  }

  function addCurrentParcel() {
    const snapshot = snapshotParcel(parcel, coordinates)
    if (!snapshot) return
    if (parcelAssembly.some((item) => parcelKey(item) === parcelKey(snapshot))) {
      notify('That parcel is already in this site assembly', 3500, 'warning')
      return
    }
    setAssembly([...parcelAssembly, snapshot])
    notify(`Parcel ${snapshot.id} added to the site assembly`)
  }

  function removeAssembledParcel(removed: ParcelSnapshot) {
    setAssembly(parcelAssembly.filter((item) => parcelKey(item) !== parcelKey(removed)))
  }

  function clearParcelAssembly() {
    setParcelAssembly([])
    const nextInputs = { ...inputsRef.current, acres: parcel?.status === 'found' && parcel.acres ? formatParcelAcres(parcel.acres) : '' }
    inputsRef.current = nextInputs
    setInputs(nextInputs)
    setDirty(true)
  }

  async function deleteSite(id: string) {
    const site = sitesRef.current.find((item) => item.id === id)
    if (!site) return
    const linked = isV2SiteBinding(site.v2Binding)
    const prompt = linked
      ? `Permanently delete “${site.inputs.name || 'Untitled site'}” from your saved portfolio and delete its linked canonical V2 site, parcel membership, evidence snapshots, and analysis jobs? This cannot be undone.`
      : `Delete “${site.inputs.name || 'Untitled site'}” from your saved portfolio?`
    if (!window.confirm(prompt)) return
    setV2SiteStatus((current) => linked ? { ...current, [site.id]: { busy: true, message: 'Deleting linked canonical evidence…', tone: 'warning' } } : current)
    try {
      if (linked && ownerFingerprintRef.current) {
        const expectedRevision = revisionsRef.current.get(site.id)
        if (!expectedRevision) throw new Error('The private portfolio revision is unavailable; refresh before deleting this linked site.')
        const existing = loadPendingDeletes(ownerFingerprintRef.current).find((pending) => pending.id === site.id)
        const operationId = existing?.operationId ?? crypto.randomUUID()
        await beginCloudSiteOperation(site.id, expectedRevision, 'delete', operationId)
        const pending = new globalThis.Map(loadPendingDeletes(ownerFingerprintRef.current).map((item) => [item.id, item]))
        pending.set(site.id, { id: site.id, expectedRevision, operationId })
        if (!savePendingDeletes(ownerFingerprintRef.current, Array.from(pending.values()))) {
          await finishCloudSiteOperation(site.id, operationId)
          throw new Error('The browser could not durably record the linked deletion before it started.')
        }
      }
      const removed = await deleteSavedSiteEverywhere(site, sitesRef.current, persistDeletionDurably)
      if (!removed) return
      if (currentId === id) setCurrentId(null)
      setV2SiteStatus((current) => {
        const next = { ...current }
        delete next[site.id]
        return next
      })
      notify(linked ? 'Site and linked canonical evidence deleted' : 'Site deleted')
    } catch (error) {
      const message = error instanceof Error ? error.message : 'The linked canonical site could not be deleted.'
      setV2SiteStatus((current) => ({ ...current, [site.id]: { busy: false, message: `${message} Your saved portfolio was not changed.`, tone: 'error' } }))
      notify(`${message} Your saved portfolio was not changed.`, 6500, 'error')
    }
  }

  function setSiteStage(id: string, stage: SiteStage) {
    const now = new Date().toISOString()
    const stored = persistSites(sitesRef.current.map((site) => site.id === id ? { ...site, stage, updatedAt: now } : site))
    if (stored) notify(`Site moved to ${stage.replace('-', ' ')}`)
  }

  async function restoreBackup(restored: SavedSite[]): Promise<void> {
    const merged = mergeSitesByUpdatedAt(restored, sitesRef.current)
    if (!ownerFingerprintRef.current) {
      if (!persistSites(merged)) throw new Error('This browser could not restore the portfolio backup.')
      notify(`${restored.length} backup site${restored.length === 1 ? '' : 's'} restored on this device`)
      return
    }
    const previous = sitesRef.current
    const cacheResult = saveSites(merged, ownerScopedStorageKey(ownerFingerprintRef.current))
    if (!cacheResult.ok) {
      throw new Error('The owner-scoped browser recovery cache could not store this backup, so no cloud restore was attempted.')
    }
    cacheEnabledRef.current = true
    localRecoveryRef.current = merged
    updateSyncStatus('checking')
    try {
      await queueCloudSync(previous, merged)
    } catch (error) {
      saveSites(previous, ownerScopedStorageKey(ownerFingerprintRef.current))
      localRecoveryRef.current = previous
      updateSyncStatus('error')
      throw error
    }
    sitesRef.current = merged
    setSites(merged)
    updateSyncStatus('synced')
    notify(`${restored.length} backup site${restored.length === 1 ? '' : 's'} confirmed in the private portfolio`)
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

  async function enrichSavedAssembly(initialSite: SavedSite) {
    let workingSite = sitesRef.current.find((site) => site.id === initialSite.id) ?? initialSite
    setV2SiteStatus((current) => ({ ...current, [workingSite.id]: { busy: true, message: 'Connecting the canonical site…', tone: 'warning' } }))
    let operationId: string | undefined
    try {
      if (ownerFingerprintRef.current) {
        const expectedRevision = revisionsRef.current.get(workingSite.id)
        if (!expectedRevision) throw new Error('The private portfolio revision is unavailable; refresh before canonical synchronization.')
        operationId = crypto.randomUUID()
        await beginCloudSiteOperation(workingSite.id, expectedRevision, 'canonical-sync', operationId)
      }
      const persistCanonicalCheckpoint = async (checkpoint: SavedSite): Promise<boolean> => {
        const next = sitesRef.current.map((site) => site.id === checkpoint.id ? checkpoint : site)
        if (!ownerFingerprintRef.current) return persistSites(next)
        if (!operationId) return false
        const cacheResult = saveSites(next, ownerScopedStorageKey(ownerFingerprintRef.current))
        if (!cacheResult.ok) return false
        const previousRevision = revisionsRef.current.get(checkpoint.id)
        if (!previousRevision) return false
        const stored = await putCloudSite(checkpoint, previousRevision, operationId)
        revisionsRef.current.set(checkpoint.id, stored.revision)
        await beginCloudSiteOperation(
          checkpoint.id,
          stored.revision,
          'canonical-sync',
          operationId,
        )
        localRecoveryRef.current = next
        sitesRef.current = next
        setSites(next)
        updateSyncStatus('checking')
        return true
      }
      const { binding, attempt } = await connectAndEnrichV2Site(workingSite, async ({ binding: progressBinding, message }) => {
        const now = new Date().toISOString()
        const parcelCount = parcelsOfSite(workingSite).length
        workingSite = {
          ...workingSite,
          v2Binding: progressBinding,
          assemblyEnrichment: undefined,
          analysis: analysisForParcelAssembly(analyzeSite(workingSite.coordinates, workingSite.inputs), parcelCount, undefined, { intendedUse: workingSite.inputs.intendedUse, siteVersion: progressBinding.siteVersion }),
          updatedAt: now,
        }
        if (!await persistCanonicalCheckpoint(workingSite)) throw new Error('The canonical binding could not be saved durably; canonical synchronization stopped for a safe retry.')
        setV2SiteStatus((current) => ({ ...current, [workingSite.id]: { busy: true, message, tone: 'warning' } }))
      })
      const now = new Date().toISOString()
      if (attempt.complete) {
        const parcelIds = parcelsOfSite(workingSite).map((parcel) => parcel.id)
        const parcelCount = parcelIds.length
        workingSite = {
          ...workingSite,
          v2Binding: binding,
          assemblyEnrichment: attempt.complete,
          analysis: analysisForParcelAssembly(workingSite.analysis, parcelCount, attempt.complete, { intendedUse: workingSite.inputs.intendedUse, siteVersion: binding.siteVersion, parcelIds }),
          updatedAt: now,
        }
        if (!await persistCanonicalCheckpoint(workingSite)) {
          throw new Error('The complete canonical enrichment could not be saved durably and was not applied.')
        }
        setV2SiteStatus((current) => ({ ...current, [workingSite.id]: { busy: false, message: 'Complete-site enrichment applied from the canonical site snapshot.', tone: 'success' } }))
      } else {
        const parcelCount = parcelsOfSite(workingSite).length
        const parcelIds = parcelsOfSite(workingSite).map((parcel) => parcel.id)
        const retainedEnrichment = binding.connectedParcelIds && sameOrderedParcelIds(binding.connectedParcelIds, parcelIds) && isCompleteAssemblyEnrichment(workingSite.assemblyEnrichment, parcelCount, { intendedUse: workingSite.inputs.intendedUse, siteVersion: binding.siteVersion, parcelIds }) ? workingSite.assemblyEnrichment : undefined
        workingSite = {
          ...workingSite,
          v2Binding: binding,
          assemblyEnrichment: retainedEnrichment,
          analysis: analysisForParcelAssembly(retainedEnrichment ? workingSite.analysis : analyzeSite(workingSite.coordinates, workingSite.inputs), parcelCount, retainedEnrichment, { intendedUse: workingSite.inputs.intendedUse, siteVersion: binding.siteVersion }),
          updatedAt: now,
        }
        if (!await persistCanonicalCheckpoint(workingSite)) {
          throw new Error('The canonical site state could not be saved durably.')
        }
        setV2SiteStatus((current) => ({ ...current, [workingSite.id]: { busy: false, message: attempt.message, tone: 'warning' } }))
      }
    } catch (reason) {
      const message = reason instanceof Error ? reason.message : String(reason)
      setV2SiteStatus((current) => ({ ...current, [workingSite.id]: { busy: false, message, tone: 'error' } }))
    } finally {
      if (operationId) {
        await finishCloudSiteOperation(workingSite.id, operationId).catch(() => undefined)
      }
      if (ownerFingerprintRef.current) updateSyncStatus('synced')
    }
  }

  function navigate(next: View) {
    setView(next)
    setMobileMenu(false)
  }

  function retryPortfolioSync() {
    updateSyncStatus('checking')
    setSyncAttempt((attempt) => attempt + 1)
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
  const priceEconomics = computePriceEconomics({ estimatedPrice: inputs.estimatedPrice, netAcres: parcelAssembly.length > 1 ? undefined : liveNetAcres, grossAcres: inputs.acres, facts: parcel?.facts })
  const activeSavedSite = currentId ? sites.find((site) => site.id === currentId) : undefined
  const activeEnrichment = compatibleSiteEnrichment(activeSavedSite, parcelAssembly, inputs.intendedUse)
  const displayedBaseAnalysis = activeSavedSite?.assemblyEnrichment && !activeEnrichment
    ? analyzeSite(coordinates, inputs, officialData, parcel?.status === 'found', overlays, hazards, parcel)
    : analysis
  const displayedAnalysis = analysisForParcelAssembly(displayedBaseAnalysis, parcelAssembly.length, activeEnrichment, { intendedUse: inputs.intendedUse, siteVersion: activeSavedSite?.v2Binding?.siteVersion })
  const screeningBusy = analysisLoading || parcelLoading || overlaysLoading || hazardsLoading || sourcesPending > 0

  if (view === 'screener') return <AppFrame stateCode={activeStateCode} sitesCount={sites.length} syncStatus={syncStatus} onRetrySync={retryPortfolioSync} active={view} mobileMenu={mobileMenu} setMobileMenu={setMobileMenu} onNavigate={navigate} onStateChange={changeState}><ErrorBoundary variant="inline" title="the parcel screener" resetKeys={[activeStateCode]}><ParcelScreener key={activeStateCode} stateCode={activeStateCode} onOpenParcel={openScreenerParcel} /></ErrorBoundary>{toast && <Toast notice={toast} />}</AppFrame>
  if (view === 'saved') return <AppFrame stateCode={activeStateCode} sitesCount={sites.length} syncStatus={syncStatus} onRetrySync={retryPortfolioSync} active={view} mobileMenu={mobileMenu} setMobileMenu={setMobileMenu} onNavigate={navigate} onStateChange={changeState}><ErrorBoundary variant="inline" title="the portfolio" resetKeys={[sites.length]}><Suspense fallback={<div className="lazy-loading">Loading…</div>}><SavedSites sites={sites} mutationsDisabled={syncStatus === 'checking' || syncStatus === 'error'} v2SiteStatus={v2SiteStatus} onEnrichAssembly={enrichSavedAssembly} onOpen={openSite} onReport={showReport} onDelete={deleteSite} onSetStage={setSiteStage} onRestoreBackup={restoreBackup} onExplore={() => navigate('explorer')} onImportBatch={importBatch} onRescreenOutdated={rescreenOutdated} /></Suspense></ErrorBoundary>{toast && <Toast notice={toast} />}</AppFrame>
  if (view === 'report' && reportSite) return <AppFrame stateCode={activeStateCode} sitesCount={sites.length} syncStatus={syncStatus} onRetrySync={retryPortfolioSync} active={view} mobileMenu={mobileMenu} setMobileMenu={setMobileMenu} onNavigate={navigate} onStateChange={changeState}><ErrorBoundary variant="inline" title="the report" resetKeys={[reportSite.id]}><Suspense fallback={<div className="lazy-loading">Loading…</div>}><SiteReport site={reportSite} onBack={() => navigate(reportReturnView)} /></Suspense></ErrorBoundary></AppFrame>

  return (
    <AppFrame stateCode={activeStateCode} sitesCount={sites.length} syncStatus={syncStatus} onRetrySync={retryPortfolioSync} active={view} mobileMenu={mobileMenu} setMobileMenu={setMobileMenu} onNavigate={navigate} onStateChange={changeState}>
      <main className="explorer-layout">
        <div className="map-column">
          <ErrorBoundary variant="inline" title="the map" resetKeys={[activeStateCode]}>
            <MapExplorer key={activeStateCode} stateCode={activeStateCode} coordinates={coordinates} selected={hasSelection} explorationArea={explorationArea} parcel={parcel} assembledParcels={parcelAssembly} parcelLoading={parcelLoading} overlays={overlays} onSelect={selectCoordinates} onExploreArea={exploreCountyArea} onLocationLabel={setLocationLabel} />
          </ErrorBoundary>
          {hasSelection ? <div className="map-site-strip">
            <div className="selected-coordinate-icon"><MapPin size={18} /></div>
            <div><span>Selected site</span><strong>{inputs.name || `Unnamed ${getStateDefinition(activeStateCode).name} location`}</strong><small className={`parcel-summary ${parcel?.status || 'loading'}`}>{parcelLoading ? 'Finding parcel boundary…' : parcel?.status === 'found' ? `${parcel.acres ? `${formatParcelAcres(parcel.acres)} acres · ` : ''}public parcel matched` : parcel?.message || 'Parcel boundary unavailable'}</small></div>
            <div className="coordinates"><span>LAT</span>{coordinates.lat.toFixed(6)}</div>
            <div className="coordinates"><span>LNG</span>{coordinates.lng.toFixed(6)}</div>
            <button onClick={showResults}>View results <ChevronRight size={15} /></button>
          </div> : <div className="map-site-strip map-start-strip"><div className="selected-coordinate-icon"><MousePointer2 size={18} /></div><div><span>{explorationArea ? `Exploring ZIP ${explorationArea.zipCode}` : 'No site selected'}</span><strong>{explorationArea ? `${explorationArea.countyName} is outlined` : 'Search an address or click a parcel to begin'}</strong><small>{explorationArea ? 'Zoom in and click the exact parcel you want to screen.' : 'A ZIP outlines its area; the default map center is not a screened site.'}</small></div></div>}
          {hasSelection && <SiteAssemblyPanel parcel={parcel} parcels={parcelAssembly} onAdd={addCurrentParcel} onRemove={removeAssembledParcel} onClear={clearParcelAssembly} />}
        </div>

        <aside className="site-panel" ref={sitePanelRef}>
          <div className="panel-tabs" role="tablist" aria-label="Site workspace" onKeyDown={movePanelTab}>
            <button id="analysis-tab" role="tab" tabIndex={panelTab === 'analysis' ? 0 : -1} aria-selected={panelTab === 'analysis'} aria-controls="site-panel-content" disabled={!hasSelection} className={panelTab === 'analysis' ? 'active' : ''} onClick={() => setPanelTab('analysis')}>Analysis {hasSelection && <em>{analysisLoading ? '…' : (displayedAnalysis.gatedToManual ? 'Review' : (displayedAnalysis.finalScore ?? '—'))}</em>}</button>
            <button id="details-tab" role="tab" tabIndex={panelTab === 'details' ? 0 : -1} aria-selected={panelTab === 'details'} aria-controls="site-panel-content" disabled={!hasSelection} className={panelTab === 'details' ? 'active' : ''} onClick={() => setPanelTab('details')}>Site inputs</button>
          </div>
          <div id="site-panel-content" role="tabpanel" aria-labelledby={`${panelTab}-tab`} className="panel-scroll" ref={panelScrollRef} tabIndex={0} aria-label={panelTab === 'details' ? 'Site inputs' : 'Site analysis'}>
            <ErrorBoundary variant="inline" title={panelTab === 'details' ? 'the input panel' : 'the analysis panel'} resetKeys={[coordinates.lat, coordinates.lng, currentId, panelTab]}>
              {!hasSelection ? <StartPanel stateName={getStateDefinition(activeStateCode).name} /> : panelTab === 'details' ? <SiteForm inputs={inputs} parcel={parcel} jurisdiction={jurisdictionProfile} authority={officialData?.authority.value} coverage={getCoverageTelemetry(coordinates, activeStateCode)} nationalContext={displayedAnalysis.nationalContext} onChange={updateInputs} onAnalyze={runAnalysis} dirty={dirty} /> : <>{activeEnrichment && <AssemblyEnrichmentPanel enrichment={activeEnrichment} />}<ScorePanel analysis={displayedAnalysis} dirty={dirty} loading={analysisLoading} pendingSources={sourcesPending} fetchedAt={officialData?.fetchedAt} parcelOverlaysLoading={parcelAssembly.length > 1 ? false : overlaysLoading} hazards={parcelAssembly.length > 1 ? null : hazards} priceEconomics={priceEconomics} /></>}
            </ErrorBoundary>
          </div>
          <div className="panel-actions">
            <button className="secondary-button" disabled={!hasSelection || screeningBusy} onClick={reportCurrent}><FileText size={17} /> Report</button>
            <button className="primary-button" disabled={!hasSelection || screeningBusy || syncStatus === 'checking' || syncStatus === 'error'} onClick={saveCurrentSite}><Save size={17} /> {screeningBusy ? 'Finishing screen…' : syncStatus === 'checking' ? 'Connecting portfolio…' : currentId ? 'Update saved site' : syncStatus === 'local' ? 'Save on this device' : 'Save site'}</button>
          </div>
        </aside>
      </main>
      {toast && <Toast notice={toast} />}
    </AppFrame>
  )
}

function AppFrame({ children, stateCode, sitesCount, syncStatus, onRetrySync, active, onNavigate, onStateChange, mobileMenu, setMobileMenu }: {
  children: React.ReactNode
  stateCode: string
  sitesCount: number
  syncStatus: SyncStatus
  onRetrySync: () => void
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
          <button aria-current={active === 'screener' ? 'page' : undefined} className={active === 'screener' ? 'active' : ''} onClick={() => onNavigate('screener')}><Filter size={17} /> Parcel Screener</button>
          <button aria-current={active === 'saved' || active === 'report' ? 'page' : undefined} className={active === 'saved' || active === 'report' ? 'active' : ''} onClick={() => onNavigate('saved')}><FileText size={17} /> Saved sites <span>{sitesCount}</span></button>
        </nav>
        <button type="button" disabled={syncStatus === 'synced' || syncStatus === 'checking' || syncStatus === 'local'} onClick={onRetrySync} title={syncStatus === 'synced' ? 'Private portfolio is synchronized' : syncStatus === 'checking' ? 'Portfolio sync is in progress' : syncStatus === 'local' ? 'Portfolio changes stay on this device' : 'Retry private portfolio sync'} className={`header-disclaimer sync-${syncStatus}`}><ShieldCheck size={15} /> {syncStatus === 'synced' ? 'Private cloud synced' : syncStatus === 'checking' ? 'Syncing securely…' : syncStatus === 'local' ? 'On-device portfolio' : 'Portfolio needs attention · Retry'} · preliminary only</button>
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
      <p>The map opens at the {stateName} capital or map center for orientation. LandLens will not score or save anything until you choose your site.</p>
      <ol>
        <li><Search size={17} /><div><strong>Find the land</strong><span>A ZIP outlines its county, county equivalent, or territory. Then zoom in and click a parcel, or search a full address.</span></div></li>
        <li><ShieldCheck size={17} /><div><strong>Wait for public sources</strong><span>Parcel, hazard, infrastructure, and local-rule checks run automatically.</span></div></li>
        <li><CheckCircle2 size={17} /><div><strong>Decide what advances</strong><span>Review blockers, screened net acres, economics, and next diligence.</span></div></li>
      </ol>
      <small>Preliminary screening only. Public GIS is not a survey, title opinion, entitlement, or engineering decision. Site details stay on this device unless a signed-in private portfolio is available.</small>
    </div>
  )
}

function Toast({ notice }: { notice: ToastNotice }) {
  const Icon = notice.tone === 'success' ? CheckCircle2 : AlertTriangle
  return <div className={`toast ${notice.tone}`} role={notice.tone === 'error' ? 'alert' : 'status'}><span><Icon size={14} /></span>{notice.message}</div>
}

export default App
