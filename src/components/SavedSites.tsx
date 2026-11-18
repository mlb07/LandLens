import { useRef, useState } from 'react'
import { ArrowLeft, BarChart3, Database, Download, FileJson, FileText, FolderOpen, MapPin, Plus, RefreshCw, Search, Trash2, Upload } from 'lucide-react'
import type { MetricResult, SavedSite, ScoreCategory, SiteStage } from '../types/site'
import { parseBatchCsv, type BatchScreeningResult, type BatchScreeningRow } from '../data/batchScreening'
import { parseSitesBackup, sitesToBackup, sitesToCsv, sitesToGeoJson } from '../data/siteExports'
import { SCORING_VERSION } from '../lib/scoring'
import { computePriceEconomics, formatUsd, type PriceEconomics } from '../lib/valuation'
import { completeAssemblyEnrichmentOfSite, parcelsOfSite, summarizeParcels } from '../lib/siteParcels'
import { getConfiguredV2WorkspaceId, isV2SiteBinding } from '../data/v2Api'

const COMPARISON_COLUMNS: Array<{ category: ScoreCategory; short: string }> = [
  { category: 'zoning', short: 'Zoning' },
  { category: 'netDevelopable', short: 'Net ac' },
  { category: 'floodplain', short: 'Flood' },
  { category: 'wetlands', short: 'Wetland' },
  { category: 'slope', short: 'Slope' },
  { category: 'utilities', short: 'Utility' },
  { category: 'access', short: 'Access' },
  { category: 'market', short: 'Market' },
]
const STAGES: Array<{ value: SiteStage; label: string }> = [
  { value: 'new', label: 'New' },
  { value: 'shortlist', label: 'Shortlist' },
  { value: 'diligence', label: 'Diligence' },
  { value: 'hold', label: 'Hold' },
  { value: 'reject', label: 'Reject' },
]
const BATCH_TEMPLATE = [
  'name,latitude,longitude,intended_use,location,acres,estimated_price,legal_access,water_path,wastewater_path,electric_service,notes',
  'Example tract,30.2672,-97.7431,residential,"Austin, TX",12.5,950000,public-frontage,public-water,public-sewer,nearby,Replace this example row',
].join('\n')

function metricOf(site: SavedSite, category: ScoreCategory): MetricResult | undefined {
  return site.analysis?.metrics?.[category]
}

function isOutdated(site: SavedSite): boolean {
  return site.analysis?.scoringVersion !== SCORING_VERSION
}

function priceEconomicsOf(site: SavedSite): PriceEconomics | null {
  const parcels = parcelsOfSite(site)
  return computePriceEconomics({
    estimatedPrice: site.inputs.estimatedPrice,
    netAcres: site.buildableEnvelope?.adjustedNetAcres,
    grossAcres: site.inputs.acres,
    facts: parcels[0]?.facts,
  })
}

function downloadText(filename: string, content: string, type: string) {
  const url = URL.createObjectURL(new Blob([content], { type }))
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = filename
  anchor.click()
  URL.revokeObjectURL(url)
}

export function SavedSites({ sites, mutationsDisabled, v2SiteStatus, onEnrichAssembly, onOpen, onReport, onDelete, onSetStage, onRestoreBackup, onExplore, onImportBatch, onRescreenOutdated }: {
  sites: SavedSite[]
  mutationsDisabled: boolean
  v2SiteStatus: Record<string, { busy: boolean; message: string; tone: 'success' | 'warning' | 'error' }>
  onEnrichAssembly: (site: SavedSite) => Promise<void>
  onOpen: (site: SavedSite) => void
  onReport: (site: SavedSite) => void
  onDelete: (id: string) => Promise<void> | void
  onSetStage: (id: string, stage: SiteStage) => void
  onRestoreBackup: (sites: SavedSite[]) => Promise<void>
  onExplore: () => void
  onImportBatch: (rows: BatchScreeningRow[], onProgress: (completed: number, total: number) => void) => Promise<BatchScreeningResult[]>
  onRescreenOutdated: (onProgress: (completed: number, total: number) => void) => Promise<{ updated: number; failed: number }>
}) {
  const fileInput = useRef<HTMLInputElement>(null)
  const backupInput = useRef<HTMLInputElement>(null)
  const [batchStatus, setBatchStatus] = useState('')
  const [batchRunning, setBatchRunning] = useState(false)
  const [filter, setFilter] = useState('')
  const [sortBy, setSortBy] = useState<'score' | 'price' | 'confidence' | 'newest'>('score')
  const [stageFilter, setStageFilter] = useState<'all' | SiteStage>('all')
  const outdatedCount = sites.filter(isOutdated).length
  const canonicalWorkspaceConfigured = Boolean(getConfiguredV2WorkspaceId())
  const canSyncV2 = (site: SavedSite) => isV2SiteBinding(site.v2Binding) || (site.inputs.intendedUse === 'residential' && canonicalWorkspaceConfigured)
  const rankedSites = sites.filter((site) => !isOutdated(site) && !site.analysis.gatedToManual && site.analysis.finalScore !== null)
  const topSite = [...rankedSites].sort((a, b) => (b.analysis.finalScore ?? -1) - (a.analysis.finalScore ?? -1))[0]
  const activePipelineCount = sites.filter((site) => site.stage === 'shortlist' || site.stage === 'diligence').length
  const manualReviewCount = sites.filter((site) => site.analysis.gatedToManual).length
  const visibleSites = sites
    .filter((site) => {
      const query = filter.trim().toLowerCase()
      const matchesStage = stageFilter === 'all' || (site.stage ?? 'new') === stageFilter
      return matchesStage && (!query || `${site.inputs.name} ${site.inputs.location} ${site.stateCode}`.toLowerCase().includes(query))
    })
    .sort((a, b) => {
      if (sortBy === 'newest') return b.updatedAt.localeCompare(a.updatedAt)
      if (sortBy === 'confidence') return b.analysis.confidence - a.analysis.confidence
      if (sortBy === 'price') return (priceEconomicsOf(a)?.pricePerAcre ?? Number.POSITIVE_INFINITY) - (priceEconomicsOf(b)?.pricePerAcre ?? Number.POSITIVE_INFINITY)
      const aScore = a.analysis.gatedToManual || isOutdated(a) ? -1 : (a.analysis.finalScore ?? -1)
      const bScore = b.analysis.gatedToManual || isOutdated(b) ? -1 : (b.analysis.finalScore ?? -1)
      return bScore - aScore
    })

  async function rescreenOutdated() {
    setBatchRunning(true)
    setBatchStatus(`Re-screening 0 of ${outdatedCount} outdated sites…`)
    try {
      const { updated, failed } = await onRescreenOutdated((completed, total) => setBatchStatus(`Re-screening ${completed} of ${total} outdated sites…`))
      setBatchStatus(failed ? `${updated} sites re-screened on the current scale; ${failed} failed — retry later.` : `${updated} sites re-screened on the current scale.`)
    } catch (error) {
      setBatchStatus(error instanceof Error ? error.message : String(error))
    } finally {
      setBatchRunning(false)
    }
  }

  async function importCsv(file?: File) {
    if (!file) return
    setBatchRunning(true)
    setBatchStatus('Validating CSV…')
    try {
      const rows = parseBatchCsv(await file.text())
      setBatchStatus(`Screening 0 of ${rows.length} sites…`)
      const results = await onImportBatch(rows, (completed, total) => setBatchStatus(`Screening ${completed} of ${total} sites…`))
      const failures = results.filter((result) => result.error)
      setBatchStatus(failures.length
        ? `${results.length - failures.length} sites saved; ${failures.length} failed: ${failures.map((result) => `row ${result.row.rowNumber} (${result.error})`).join('; ')}`
        : `${results.length} sites screened and saved.`)
    } catch (error) {
      setBatchStatus(error instanceof Error ? error.message : String(error))
    } finally {
      setBatchRunning(false)
      if (fileInput.current) fileInput.current.value = ''
    }
  }

  async function importBackup(file?: File) {
    if (!file) return
    try {
      const restored = parseSitesBackup(await file.text())
      if (!window.confirm(`Merge ${restored.length} saved site${restored.length === 1 ? '' : 's'} from this backup? Existing records are kept when they are newer.`)) return
      await onRestoreBackup(restored)
      setBatchStatus(`${restored.length} backup site${restored.length === 1 ? '' : 's'} merged successfully.`)
    } catch (error) {
      setBatchStatus(error instanceof Error ? error.message : String(error))
    } finally {
      if (backupInput.current) backupInput.current.value = ''
    }
  }

  return (
    <main className="page-shell saved-page">
      <button className="text-button back-button" onClick={onExplore}><ArrowLeft size={16} /> Back to map</button>
      <div className="page-title-row">
        <div><div className="eyebrow"><BarChart3 size={14} /> Portfolio view</div><h1>Compare saved sites</h1><p>Use the same early-screening criteria to decide which sites deserve the next round of research.</p></div>
        <div className="saved-page-actions">
          <input ref={fileInput} className="sr-only" type="file" accept=".csv,text/csv" onChange={(event) => void importCsv(event.target.files?.[0])} />
          <input ref={backupInput} className="sr-only" type="file" accept=".json,application/json" onChange={(event) => void importBackup(event.target.files?.[0])} />
          <button className="secondary-button" disabled={batchRunning || mutationsDisabled} onClick={() => fileInput.current?.click()}><Upload size={17} /> {batchRunning ? 'Screening…' : 'Import batch CSV'}</button>
          <button className="primary-button" onClick={onExplore}><Plus size={18} /> Evaluate another site</button>
        </div>
      </div>

      <div className="batch-toolbar">
        <p><strong>Batch schema:</strong> name, latitude, longitude; optional use, price, access, water, wastewater, electric, and notes. Up to 100 U.S. sites per run. <button className="inline-link-button" onClick={() => downloadText('landlens-batch-template.csv', BATCH_TEMPLATE, 'text/csv;charset=utf-8')}>Download template</button></p>
        {batchStatus && <span role="status">{batchStatus}</span>}
      </div>

      {outdatedCount > 0 && (
        <div className="outdated-banner">
          <RefreshCw size={16} />
          <p><strong>{outdatedCount} {outdatedCount === 1 ? 'site was' : 'sites were'} screened under older evidence rules.</strong> Re-screen before comparison so structured access and utility gates are applied consistently.</p>
          <button className="secondary-button" disabled={batchRunning || mutationsDisabled} onClick={() => void rescreenOutdated()}><RefreshCw size={15} /> {batchRunning ? 'Re-screening…' : `Re-screen ${outdatedCount} outdated`}</button>
        </div>
      )}
      {!canonicalWorkspaceConfigured && sites.some((site) => site.inputs.intendedUse === 'residential' && parcelsOfSite(site).length > 0 && !isV2SiteBinding(site.v2Binding)) && <div className="outdated-banner v2-setup-banner"><Database size={16} /><p><strong>Canonical residential enrichment is not connected for unlinked sites.</strong> Configure an authorized <code>VITE_V2_WORKSPACE_ID</code> and the private same-origin V2 bridge. Existing explicit site links remain usable; LandLens never invents a workspace mapping or sends an identity header from the browser.</p></div>}

      {sites.length === 0 ? (
        <div className="empty-state"><FolderOpen size={32} /><h2>No saved sites yet</h2><p>Screen one parcel or import a coordinate list to unlock side-by-side comparison, economics, and reports.</p><div><button className="primary-button" onClick={onExplore}>Screen one site</button><button className="secondary-button" disabled={batchRunning} onClick={() => fileInput.current?.click()}><Upload size={16} /> Import CSV</button></div></div>
      ) : (
        <>
          <div className="portfolio-summary">
            <div><span>Top ranked</span><strong>{topSite ? topSite.inputs.name || 'Untitled site' : 'None yet'}</strong><em>{topSite ? `${topSite.analysis.finalScore}/100` : 'Needs a rankable screen'}</em></div>
            <div><span>Active pipeline</span><strong>{activePipelineCount}</strong><em>Shortlist or diligence</em></div>
            <div className={manualReviewCount ? 'warning' : ''}><span>Manual review</span><strong>{manualReviewCount}</strong><em>{manualReviewCount ? 'Held out of ranking' : 'No hard gates saved'}</em></div>
          </div>
          <div className="portfolio-tools">
            <label className="portfolio-search"><Search size={16} /><span className="sr-only">Search saved sites</span><input value={filter} onChange={(event) => setFilter(event.target.value)} placeholder="Search name, place, or state" /></label>
            <label className="portfolio-sort"><span>Stage</span><select value={stageFilter} onChange={(event) => setStageFilter(event.target.value as typeof stageFilter)}><option value="all">All stages</option>{STAGES.map((stage) => <option key={stage.value} value={stage.value}>{stage.label}</option>)}</select></label>
            <label className="portfolio-sort"><span>Sort by</span><select value={sortBy} onChange={(event) => setSortBy(event.target.value as typeof sortBy)}><option value="score">Highest score</option><option value="price">Lowest $ / acre</option><option value="confidence">Data completeness</option><option value="newest">Most recently updated</option></select></label>
          </div>
          <div className="table-caption"><strong>{visibleSites.length} of {sites.length} {sites.length === 1 ? 'site' : 'sites'}</strong><span>Hard-gated sites are held out of ranking. Unscored categories show an em dash.</span></div>
          <div className="portfolio-export-actions">
            <button className="secondary-button" onClick={() => downloadText('landlens-sites.csv', sitesToCsv(sites), 'text/csv;charset=utf-8')}><Download size={16} /> Export CSV</button>
            <button className="secondary-button" onClick={() => downloadText('landlens-sites.geojson', JSON.stringify(sitesToGeoJson(sites), null, 2), 'application/geo+json')}><FileJson size={16} /> Export GeoJSON</button>
            <button className="secondary-button" onClick={() => downloadText('landlens-portfolio-backup.json', sitesToBackup(sites), 'application/json')}><Download size={16} /> Full backup</button>
            <button className="secondary-button" disabled={mutationsDisabled} onClick={() => backupInput.current?.click()}><Upload size={16} /> Restore backup</button>
          </div>
          <div className="compare-table-wrap">
            <table className="compare-table">
              <thead><tr><th>Site</th><th>Stage</th><th>Parcels</th>{COMPARISON_COLUMNS.map((col) => <th key={col.category}>{col.short}</th>)}<th>$/acre</th><th>Score</th><th>Verdict</th><th><span className="sr-only">Actions</span></th></tr></thead>
              <tbody>
                {visibleSites.map((site) => (
                  <tr key={site.id}>
                    <td><button className="site-name-cell" onClick={() => onOpen(site)}><strong>{site.inputs.name || 'Untitled site'}</strong><span><MapPin size={12} />{site.inputs.location || `${site.coordinates.lat.toFixed(3)}, ${site.coordinates.lng.toFixed(3)}`}</span>{parcelsOfSite(site)[0]?.facts && <em>{Object.keys(parcelsOfSite(site)[0].facts!).filter((key) => key !== 'recordUrl').length} parcel facts</em>}{completeAssemblyEnrichmentOfSite(site) && <em className="v2-evidence-badge">V2 complete site · {Math.round(completeAssemblyEnrichmentOfSite(site)!.summary.dataCompleteness)}% evidence</em>}{v2SiteStatus[site.id] && <small className={`v2-site-status ${v2SiteStatus[site.id].tone}`}>{v2SiteStatus[site.id].message}</small>}{completeAssemblyEnrichmentOfSite(site)?.score.redFlags[0] && <small className="assembly-comparison-note">Flag: {completeAssemblyEnrichmentOfSite(site)!.score.redFlags[0]}</small>}{completeAssemblyEnrichmentOfSite(site)?.score.openQuestions[0] && <small className="assembly-comparison-note">Open: {completeAssemblyEnrichmentOfSite(site)!.score.openQuestions[0]}</small>}</button></td>
                    <td><select disabled={mutationsDisabled} className={`stage-select stage-${site.stage ?? 'new'}`} aria-label={`Stage for ${site.inputs.name || 'site'}`} value={site.stage ?? 'new'} onChange={(event) => onSetStage(site.id, event.target.value as SiteStage)}>{STAGES.map((stage) => <option key={stage.value} value={stage.value}>{stage.label}</option>)}</select></td>
                    <td><span className="parcel-count-cell">{parcelsOfSite(site).length || '—'}<em>{parcelsOfSite(site).length > 1 ? 'assembly' : 'parcel'}</em></span></td>
                    {COMPARISON_COLUMNS.map((col) => {
                      const metric = metricOf(site, col.category)
                      return <td key={col.category}><MetricCell score={metric?.score ?? null} label={metric?.displayValue} /></td>
                    })}
                    <td>{(() => { const econ = priceEconomicsOf(site); return econ ? <span className="price-acre-cell" title={`${formatUsd(econ.totalPrice)} asking · ${econ.acreBasis === 'net' ? 'net-developable' : 'gross'}-acre basis`}>{formatUsd(econ.pricePerAcre)}<em>/{econ.acreBasis === 'net' ? 'net' : 'ac'}</em></span> : <span className="price-acre-cell empty">—</span> })()}</td>
                    <td><span className={`table-score ${site.analysis.verdictTone}`} title={site.analysis.gatedToManual ? 'Hard gate triggered — this site is not ranked' : isOutdated(site) ? 'Scored on an older scale — re-screen to compare' : undefined}>{site.analysis.gatedToManual ? '!' : site.analysis.finalScore ?? '—'}</span>{site.analysis.gatedToManual && <em className="manual-badge">not ranked</em>}{isOutdated(site) && <em className="stale-badge">old scale</em>}</td>
                    <td><span className={`verdict-pill ${site.analysis.verdictTone}`}>{site.analysis.verdict}</span></td>
                    <td><div className="table-actions">{parcelsOfSite(site).length > 0 && <button disabled={mutationsDisabled || !canSyncV2(site) || v2SiteStatus[site.id]?.busy} aria-label={`${site.inputs.intendedUse === 'residential' ? 'Enrich' : 'Synchronize'} canonical site for ${site.inputs.name || 'site'}`} title={site.inputs.intendedUse !== 'residential' ? 'Synchronize the existing canonical link; the current score profile supports residential sites only' : completeAssemblyEnrichmentOfSite(site) ? 'Refresh complete-site enrichment' : 'Connect and enrich canonical site'} onClick={() => void onEnrichAssembly(site)}>{v2SiteStatus[site.id]?.busy ? <RefreshCw className="spin" size={16} /> : <Database size={16} />}</button>}<button aria-label={`Open ${site.inputs.name || 'site'}`} title="Open site" onClick={() => onOpen(site)}><FolderOpen size={16} /></button><button aria-label={`View report for ${site.inputs.name || 'site'}`} title="View report" onClick={() => onReport(site)}><FileText size={16} /></button><button disabled={mutationsDisabled || v2SiteStatus[site.id]?.busy} aria-label={`Delete ${site.inputs.name || 'site'}`} title="Delete site" onClick={() => void onDelete(site.id)}><Trash2 size={16} /></button></div></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="saved-card-list">
            {visibleSites.map((site) => (
              <article className="saved-site-card" key={site.id}>
                <div><span className={`table-score ${site.analysis.verdictTone}`}>{site.analysis.gatedToManual ? '!' : site.analysis.finalScore ?? '—'}</span><div><h3>{site.inputs.name || 'Untitled site'}{site.analysis.gatedToManual && <em className="manual-badge">not ranked</em>}{isOutdated(site) && <em className="stale-badge">old scale</em>}</h3><p>{site.inputs.location || `${site.coordinates.lat.toFixed(3)}, ${site.coordinates.lng.toFixed(3)}`}</p></div></div>
                <dl><div><dt>Stage</dt><dd><select disabled={mutationsDisabled} className={`stage-select stage-${site.stage ?? 'new'}`} aria-label={`Stage for ${site.inputs.name || 'site'}`} value={site.stage ?? 'new'} onChange={(event) => onSetStage(site.id, event.target.value as SiteStage)}>{STAGES.map((stage) => <option key={stage.value} value={stage.value}>{stage.label}</option>)}</select></dd></div><div><dt>Parcels</dt><dd>{parcelsOfSite(site).length || '—'}{parcelsOfSite(site).length > 1 ? ' assembled' : ''}</dd></div><div><dt>Acres</dt><dd>{site.inputs.acres || '—'}{parcelsOfSite(site).length > 1 ? ' summed' : ''}</dd></div><div><dt>Appraisal acres</dt><dd>{(() => { const summary = summarizeParcels(parcelsOfSite(site)); return summary.appraisalParcelCount ? `${summary.appraisalAcres.toLocaleString(undefined, { maximumFractionDigits: 2 })} (${summary.appraisalParcelCount}/${summary.count})` : '—' })()}</dd></div><div><dt>$ / acre</dt><dd>{(() => { const econ = priceEconomicsOf(site); return econ ? `${formatUsd(econ.pricePerAcre)}/${econ.acreBasis === 'net' ? 'net' : 'ac'}` : '—' })()}</dd></div><div><dt>Verdict</dt><dd>{site.analysis.verdict}</dd></div></dl>
                {completeAssemblyEnrichmentOfSite(site) && <AssemblyEvidenceSummary site={site} />}
                {v2SiteStatus[site.id] && <p className={`v2-card-status ${v2SiteStatus[site.id].tone}`}>{v2SiteStatus[site.id].message}</p>}
                <details className="mobile-metrics"><summary>8 screening criteria</summary><div>{COMPARISON_COLUMNS.map((col) => { const metric = metricOf(site, col.category); return <div key={col.category}><span>{col.short}</span><MetricCell score={metric?.score ?? null} label={metric?.displayValue} /></div> })}</div></details>
                <div className="card-actions">{parcelsOfSite(site).length > 0 && <button disabled={mutationsDisabled || !canSyncV2(site) || v2SiteStatus[site.id]?.busy} title={site.inputs.intendedUse !== 'residential' ? 'Synchronize the existing canonical link; residential enrichment is unavailable for this intended use' : undefined} onClick={() => void onEnrichAssembly(site)}>{site.inputs.intendedUse !== 'residential' ? 'Sync V2' : completeAssemblyEnrichmentOfSite(site) ? 'Refresh V2' : parcelsOfSite(site).length > 1 ? 'Enrich assembly' : 'Enrich site'}</button>}<button onClick={() => onOpen(site)}>Open</button><button onClick={() => onReport(site)}>Report</button><button disabled={mutationsDisabled || v2SiteStatus[site.id]?.busy} className="danger" onClick={() => void onDelete(site.id)}>Delete</button></div>
              </article>
            ))}
          </div>
          {visibleSites.length === 0 && <div className="filter-empty"><Search size={24} /><strong>No saved sites match “{filter}”</strong><button className="text-button" onClick={() => setFilter('')}>Clear search</button></div>}
        </>
      )}
    </main>
  )
}

function AssemblyEvidenceSummary({ site }: { site: SavedSite }) {
  const enrichment = completeAssemblyEnrichmentOfSite(site)
  if (!enrichment) return null
  return <details className="assembly-evidence-summary"><summary>Complete-site V2 evidence</summary><div className="assembly-summary-stats"><span><strong>{enrichment.summary.mappedUnconstrainedAcres?.toLocaleString(undefined, { maximumFractionDigits: 2 }) ?? '—'}</strong> mapped unconstrained ac</span><span><strong>{enrichment.summary.uniqueConstraintAcres?.toLocaleString(undefined, { maximumFractionDigits: 2 }) ?? '—'}</strong> unique constraint ac</span><span><strong>{enrichment.summary.ownershipCount ?? '—'}</strong> ownership count</span><span><strong>{enrichment.summary.isContiguous === null ? '—' : enrichment.summary.isContiguous ? 'Yes' : 'No'}</strong> contiguous</span><span><strong>{Math.round(enrichment.score.confidence)}%</strong> score confidence</span></div>{enrichment.score.redFlags.length > 0 && <div><strong>Red flags</strong><ul>{enrichment.score.redFlags.map((flag) => <li key={flag}>{flag}</li>)}</ul></div>}{enrichment.score.openQuestions.length > 0 && <div><strong>Open questions</strong><ul>{enrichment.score.openQuestions.map((question) => <li key={question}>{question}</li>)}</ul></div>}</details>
}

function scoreLabel(score: number | null) {
  return score === null ? 'Unavailable' : `${score}/100`
}

function MetricCell({ score, label }: { score: number | null; label?: string }) {
  const display = score === null ? '—' : (label && label.length <= 22 ? label : scoreLabel(score))
  return <span className={`metric-cell ${score !== null && score >= 70 ? 'good' : score !== null && score < 50 ? 'bad' : score === null ? 'unknown' : ''}`}><i />{display}</span>
}
