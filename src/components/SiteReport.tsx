import { useEffect } from 'react'
import { ArrowLeft, CheckCircle2, CircleHelp, ClipboardCheck, FileDown, MapPin, OctagonAlert, Printer, TriangleAlert } from 'lucide-react'
import L from 'leaflet'
import { GeoJSON, MapContainer, Marker, TileLayer, useMap } from 'react-leaflet'
import { getStateDefinition } from '../data/states'
import { computePriceEconomics, formatRatio, formatUsd } from '../lib/valuation'
import type { HardGate, SavedSite, ScreeningArea, V2AssemblyEnrichment } from '../types/site'
import { ParcelArtifactLineage, ParcelFactsPanel } from './ParcelFactsPanel'
import { JurisdictionPanel } from './JurisdictionPanel'
import { getJurisdictionProposedUseDefinition } from '../data/jurisdictions/registry'
import { NationalContextPanel } from './NationalContextPanel'
import { assemblyScreenDepthDescription, completeAssemblyEnrichmentOfSite, parcelsOfSite, summarizeParcels } from '../lib/siteParcels'

const reportIcon = L.divIcon({ className: 'landlens-marker-wrap', html: '<div class="landlens-marker"><span></span></div>', iconSize: [38, 46], iconAnchor: [19, 43] })

const DILIGENCE_CHECKLIST: Array<{ title: string; detail: string }> = [
  { title: 'ALTA / boundary-topographic survey', detail: 'County parcel GIS is approximate and not survey-grade.' },
  { title: 'Title commitment & access easement review', detail: 'Parcel and road GIS do not prove deeded legal access or easement rights.' },
  { title: 'Zoning verification with local jurisdiction', detail: 'Confirm by-right use, setbacks, density, coverage, height, and overlays.' },
  { title: 'Wetland delineation (if NWI mapped or site is wet)', detail: 'NWI is not a regulatory or jurisdictional delineation.' },
  { title: 'Floodplain review & Elevation Certificate (if mapped)', detail: 'FEMA screening does not replace survey-grade topo or LOMA/LOMR review.' },
  { title: 'Utility will-serve / capacity letters', detail: 'EPA service-area boundaries may differ from actual service; served ≠ has capacity.' },
  { title: 'Geotechnical borings & perc testing', detail: 'NRCS soils are mapped interpretations, not borings or field perc tests.' },
  { title: 'Phase I ESA', detail: 'National EPA screens miss local/historic conditions; Phase I is the diligence standard.' },
  { title: 'Civil concept / stormwater outfall memo', detail: 'Slope alone does not prove drainage, outfall, or detention feasibility.' },
  { title: 'SHPO / historic / archaeology scoping (if indicated)', detail: 'National Register data are helpful; state and local inventories often matter more.' },
]

function ReportParcelViewport({ boundaries }: { boundaries: Array<NonNullable<ScreeningArea['boundary']>> }) {
  const map = useMap()
  useEffect(() => {
    if (!boundaries.length) return
    const collection: GeoJSON.FeatureCollection = { type: 'FeatureCollection', features: boundaries.map((geometry) => ({ type: 'Feature', properties: {}, geometry })) as GeoJSON.Feature[] }
    const bounds = L.geoJSON(collection).getBounds()
    if (bounds.isValid()) map.fitBounds(bounds, { padding: [35, 35], maxZoom: 17, animate: false })
  }, [boundaries, map])
  return null
}

function GateRow({ gate }: { gate: HardGate }) {
  return <li><OctagonAlert size={14} /><div><strong>{gate.label}</strong><span>{gate.reason}</span></div></li>
}

export function SiteReport({ site, onBack }: { site: SavedSite; onBack: () => void }) {
  const { analysis, coordinates, inputs } = site
  const state = getStateDefinition(site.stateCode)
  const parcels = parcelsOfSite(site)
  const assemblySummary = summarizeParcels(parcels)
  const assemblyEnrichment = completeAssemblyEnrichmentOfSite(site)
  const parcelBoundaries = parcels.flatMap((parcel) => parcel.boundary ? [parcel.boundary] : [])
  const legacyBoundary = site.screeningArea?.kind === 'parcel' ? site.screeningArea.boundary : undefined
  if (!parcelBoundaries.length && legacyBoundary) parcelBoundaries.push(legacyBoundary)
  const parcelFeatures: GeoJSON.FeatureCollection | undefined = parcelBoundaries.length ? {
    type: 'FeatureCollection',
    features: parcelBoundaries.map((geometry, order) => ({ type: 'Feature', properties: { parcelId: parcels[order]?.id, order }, geometry })) as GeoJSON.Feature[],
  } : undefined
  const buildableFeature = site.buildableEnvelope?.geometry
    ? { type: 'Feature' as const, properties: {}, geometry: site.buildableEnvelope.geometry }
    : undefined
  const triggeredGates = analysis.hardGates.filter((gate) => gate.triggered)
  const hasParcelFacts = parcels.some((parcel) => Boolean(parcel.facts || parcel.provenance))
  const additionalParcelProvenance = parcels.slice(1).filter((parcel) => Boolean(parcel.provenance))
  const hasJurisdiction = Boolean(site.jurisdiction || site.authority)
  const hasNationalContext = Boolean(analysis.nationalContext?.length)
  const proposedUseDefinition = getJurisdictionProposedUseDefinition(site.jurisdiction, inputs.proposedUse)
  const priceEconomics = computePriceEconomics({ estimatedPrice: inputs.estimatedPrice, netAcres: site.buildableEnvelope?.adjustedNetAcres, grossAcres: inputs.acres, facts: parcels[0]?.facts })
  const sectionNumber = (value: number) => String(value).padStart(2, '0')
  const jurisdictionNumber = sectionNumber(3 + (hasNationalContext ? 1 : 0))
  const parcelNumber = sectionNumber(3 + (hasNationalContext ? 1 : 0) + (hasJurisdiction ? 1 : 0))
  const suppliedNumber = sectionNumber(3 + (hasNationalContext ? 1 : 0) + (hasJurisdiction ? 1 : 0) + (hasParcelFacts ? 1 : 0))
  const checklistNumber = sectionNumber(4 + (hasNationalContext ? 1 : 0) + (hasJurisdiction ? 1 : 0) + (hasParcelFacts ? 1 : 0))
  const researchNumber = sectionNumber(5 + (hasNationalContext ? 1 : 0) + (hasJurisdiction ? 1 : 0) + (hasParcelFacts ? 1 : 0))
  return (
    <main className="report-page">
      <div className="report-toolbar no-print">
        <button className="text-button" onClick={onBack}><ArrowLeft size={16} /> Back</button>
        <div><span>Browser report</span><button className="secondary-button" onClick={() => window.print()}><Printer size={17} /> Print / save PDF</button></div>
      </div>
      <article className="report-sheet">
        <header className="report-header">
          <div className="brand-mark"><MapPin size={20} /><span>Land<strong>Lens</strong></span></div>
          <div><span>PRELIMINARY SITE SCREEN</span><p>Screened {new Date(site.updatedAt).toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' })} · Report exported {new Date().toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' })}</p></div>
        </header>
        <section className="report-title">
          <div><span className="eyebrow">{state.name} · screening for {proposedUseDefinition?.label ?? inputs.intendedUse.replace('-', ' ')}</span><h1>{inputs.name || `Untitled ${state.name} site`}</h1><p>{inputs.location || 'Location description not entered'}</p><div className="coordinate-line"><MapPin size={15} /> {coordinates.lat.toFixed(6)}, {coordinates.lng.toFixed(6)}</div></div>
          <div className={`report-score ${analysis.verdictTone}`}><strong>{analysis.gatedToManual ? '—' : analysis.finalScore ?? '—'}</strong><span>{analysis.gatedToManual ? 'not ranked' : analysis.finalScore === null ? 'unscored' : '/ 100'}</span><em>{analysis.verdict}</em></div>
        </section>
        {analysis.gatedToManual && (
          <section className="report-gates">
            <div className="report-section-title"><span>!</span><div><h2>Hard gates — manual diligence required</h2><p>LandLens will not rank this site as a viable candidate until the gates below are cleared.</p></div></div>
            <ul className="gate-list">{triggeredGates.map((gate) => <GateRow key={gate.id} gate={gate} />)}</ul>
          </section>
        )}
        <section className="report-map">
          <MapContainer center={[coordinates.lat, coordinates.lng]} zoom={13} zoomControl={false} dragging={false} scrollWheelZoom={false} doubleClickZoom={false} attributionControl>
            <TileLayer attribution='&copy; OpenStreetMap contributors' url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png" />
            {parcelFeatures && <GeoJSON data={parcelFeatures} style={{ color: '#d86b16', weight: 4, opacity: 1, fillColor: '#f59f45', fillOpacity: 0.22 }} interactive={false} />}
            {buildableFeature && <GeoJSON data={buildableFeature} style={{ color: '#087f5b', weight: 0.35, opacity: 0.45, fillColor: '#20c997', fillOpacity: 0.36 }} interactive={false} />}
            <Marker position={[coordinates.lat, coordinates.lng]} icon={reportIcon} />
            <ReportParcelViewport boundaries={parcelBoundaries} />
          </MapContainer>
          <div className="report-map-label"><strong>{buildableFeature ? 'Screening buildable envelope' : assemblySummary.count > 1 ? `${assemblySummary.count}-parcel site assembly` : parcelBoundaries.length ? 'Selected parcel' : 'Selected location'}</strong><span>{buildableFeature ? `${site.buildableEnvelope!.adjustedNetAcres.toFixed(2)} adjusted net acres · exact shared-grid union of spatial constraints; raster approximation, not a survey or legal building envelope.` : assemblySummary.count > 1 ? `${assemblySummary.acreageParcelCount ? `${assemblySummary.summedAcres.toFixed(2)} assembled acres; ` : ''}parcel acreages are summed and boundaries are displayed separately—not geometrically unioned or survey verified.` : parcelBoundaries.length ? `${inputs.acres || 'Unknown'} acres supplied by the parcel record; approximate boundary, not a survey.` : 'Map preview for orientation only. Parcel boundaries are not available.'}</span></div>
        </section>
        {priceEconomics && (
          <section className="report-valuation">
            <div className="report-valuation-primary">
              <span>Cost of buildable land</span>
              <strong>{formatUsd(priceEconomics.pricePerAcre)}</strong>
              <em>per {priceEconomics.acreBasis === 'net' ? 'net-developable' : 'gross'} acre</em>
            </div>
            <div><span>Asking price</span><strong>{formatUsd(priceEconomics.totalPrice)}</strong></div>
            <div><span>Basis</span><strong>{priceEconomics.acres.toLocaleString('en-US', { maximumFractionDigits: 2 })} {priceEconomics.acreBasis === 'net' ? 'net' : 'gross'} acres</strong></div>
            {priceEconomics.priceToAssessedRatio !== undefined && (
              <div><span>vs. assessed land</span><strong>{formatRatio(priceEconomics.priceToAssessedRatio)}</strong></div>
            )}
          </section>
        )}
        <section className="report-executive">
          <div><span>Recommendation</span><strong>{analysis.verdict}</strong><p>{analysis.gatedToManual ? 'Resolve the hard-gate evidence before comparison.' : analysis.redFlags[0] ?? 'No mapped red flag returned; this is not site clearance.'}</p></div>
          <div><span>Screen depth</span><strong>{assemblySummary.count > 1 ? `${assemblySummary.count}-parcel assembly` : site.buildableEnvelope ? 'Parcel-wide' : 'Point screen'}</strong><p>{assemblySummary.count > 1 ? assemblyScreenDepthDescription(site) : site.buildableEnvelope ? `${site.buildableEnvelope.adjustedNetAcres.toFixed(2)} screened net acres from ${inputs.acres || 'unknown'} gross acres.` : 'A parcel-wide constraint screen was not saved.'}</p></div>
          <div><span>Data completeness</span><strong>{analysis.confidence}%</strong><p>{analysis.scoredWeight}% of weighted categories have usable evidence.</p></div>
          <div><span>First next action</span><strong>Diligence priority</strong><p>{analysis.nextSteps[0] ?? 'Confirm the public-source findings with the controlling professionals and agencies.'}</p></div>
        </section>
        {assemblyEnrichment && <AssemblyEnrichmentReport enrichment={assemblyEnrichment} />}
        <section className="report-section">
          <div className="report-section-title"><span>01</span><div><h2>Score breakdown</h2><p>Each category contributes its listed weight to the final score. Unscored categories had no verified source.</p></div></div>
          <div className="report-metrics">
            {Object.values(analysis.metrics).map((metric) => <div key={metric.category}><div><span>{metric.label}</span><em>{metric.weight}% weight</em></div><strong>{metric.score ?? '—'}</strong><div className="metric-track"><i style={{ width: `${metric.score ?? 0}%` }} /></div><p>{metric.summary}</p></div>)}
          </div>
          <p className="report-modifier-line">{analysis.gatedToManual ? 'A hard gate holds this site out of ranking. Category scores remain visible only as supporting evidence.' : <>Weighted quality {analysis.rawScore ?? '—'} (geometric mean, so a weak category is not averaged away) mapped onto the absolute 0–100 scale{analysis.confidencePenalty !== 0 ? ` · −${analysis.confidencePenalty} completeness penalty` : ''} · final {analysis.finalScore}.</>}</p>
        </section>
        <section className="report-section">
          <div className="report-section-title"><span>02</span><div><h2>Screening findings</h2><p>What looks promising, what needs attention, and what remains unknown.</p></div></div>
          <div className="report-findings">
            <Finding title="Strengths" icon={<CheckCircle2 />} items={analysis.strengths} tone="positive" />
            <Finding title="Red flags" icon={<TriangleAlert />} items={analysis.redFlags} tone="negative" />
            <Finding title="Unknowns" icon={<CircleHelp />} items={analysis.unknowns} tone="unknown" />
          </div>
        </section>
        {hasNationalContext && (
          <section className="report-section report-national-context">
            <div className="report-section-title"><span>03</span><div><h2>National infrastructure & protected-land context</h2><p>Current federal screening layers with their source limitations preserved.</p></div></div>
            <NationalContextPanel findings={analysis.nationalContext} showHeading={false} />
          </section>
        )}
        {hasJurisdiction && (
          <section className="report-section report-jurisdiction">
            <div className="report-section-title"><span>{jurisdictionNumber}</span><div><h2>{site.jurisdiction ? 'Local development profile' : 'National authority context'}</h2><p>{site.jurisdiction?.profileDescription ?? site.authority?.coverageNote}</p></div></div>
            <JurisdictionPanel profile={site.jurisdiction} authority={site.authority} intendedUse={inputs.intendedUse} proposedUse={inputs.proposedUse} showHeading={false} />
          </section>
        )}
        {hasParcelFacts && (
          <section className="report-section report-parcel-facts">
            <div className="report-section-title"><span>{parcelNumber}</span><div><h2>Official parcel facts &amp; lineage</h2><p>Normalized public assessor/cadastral attributes and their bounded, immutable source-artifact lineage saved with this screening.</p></div></div>
            <ParcelFactsPanel facts={parcels[0]?.facts} provenance={parcels[0]?.provenance} showHeading={false} />
            {additionalParcelProvenance.length > 0 && <div className="report-additional-parcel-lineage">
              {additionalParcelProvenance.slice(0, 9).map((parcel) => <div key={parcel.id}><h3>Parcel {parcel.id}</h3><p>Source: {parcel.provenance?.source}{parcel.provenance?.vintage ? ` · ${parcel.provenance.vintage}` : ''}</p><ParcelArtifactLineage provenance={parcel.provenance} /></div>)}
              {additionalParcelProvenance.length > 9 && <p>{additionalParcelProvenance.length - 9} additional parcel provenance records are preserved in the CSV, GeoJSON, and portfolio backup exports.</p>}
            </div>}
          </section>
        )}
        <section className="report-section report-site-facts">
          <div className="report-section-title"><span>{suppliedNumber}</span><div><h2>Site facts supplied</h2><p>These entries have not been independently verified.</p></div></div>
          <dl>
            <div><dt>Parcel count</dt><dd>{assemblySummary.count || 'None matched'}</dd></div><div><dt>Parcel IDs</dt><dd>{parcels.map((parcel) => parcel.id).join(', ') || 'Unknown'}</dd></div><div><dt>{assemblySummary.count > 1 ? 'Assembled acres (summed)' : 'Acres'}</dt><dd>{inputs.acres || 'Unknown'}</dd></div>{assemblySummary.appraisalParcelCount > 0 && <div><dt>Appraisal acres (summed)</dt><dd>{assemblySummary.appraisalAcres.toFixed(2)} across {assemblySummary.appraisalParcelCount}/{assemblySummary.count} parcels</dd></div>}{site.buildableEnvelope && <div><dt>Adjusted net acres</dt><dd>{site.buildableEnvelope.adjustedNetAcres.toFixed(2)}</dd></div>}<div><dt>Estimated price</dt><dd>{inputs.estimatedPrice ? `$${Number(inputs.estimatedPrice).toLocaleString()}` : 'Unknown'}</dd></div><div><dt>Intended use</dt><dd>{inputs.intendedUse.replace('-', ' ')}{inputs.proposedUse && <> · <span>{proposedUseDefinition?.label ?? inputs.proposedUse}</span></>}</dd></div><div><dt>Legal access</dt><dd>{inputs.legalAccess?.replaceAll('-', ' ') ?? `Legacy frontage answer: ${inputs.roadFrontage}`}</dd></div><div><dt>Water path</dt><dd>{inputs.waterPath?.replaceAll('-', ' ') ?? 'Unknown'}</dd></div><div><dt>Wastewater path</dt><dd>{inputs.wastewaterPath?.replaceAll('-', ' ') ?? 'Unknown'}</dd></div><div><dt>Electric service</dt><dd>{inputs.electricService?.replaceAll('-', ' ') ?? `Legacy utilities answer: ${inputs.utilitiesNearby}`}</dd></div><div><dt>Data completeness</dt><dd>{analysis.confidence}%</dd></div>
          </dl>
          <div className="report-notes"><div><strong>Zoning notes</strong><p>{inputs.zoningNotes || 'Zoning not verified.'}</p></div><div><strong>Personal notes</strong><p>{inputs.notes || 'No personal notes entered.'}</p></div></div>
        </section>
        <section className="report-section">
          <div className="report-section-title"><span>{checklistNumber}</span><div><h2>Recommended manual diligence checklist</h2><p>The lowest-regret diligence package for any shortlisted parcel.</p></div></div>
          <ul className="diligence-checklist">
            {DILIGENCE_CHECKLIST.map((item) => <li key={item.title}><ClipboardCheck size={14} /><div><strong>{item.title}</strong><span>{item.detail}</span></div></li>)}
          </ul>
        </section>
        <section className="report-section">
          <div className="report-section-title"><span>{researchNumber}</span><div><h2>Recommended next research</h2><p>Resolve the highest-impact unknowns before making a land decision.</p></div></div>
          <ol className="next-steps">{analysis.nextSteps.map((step) => <li key={step}>{step}</li>)}</ol>
        </section>
        <footer className="report-footer"><FileDown size={18} /><p><strong>Important:</strong> This is a preliminary {assemblySummary.count > 1 ? 'multi-parcel assembly' : site.buildableEnvelope ? 'parcel-wide grid' : 'point'} screening report based on public-source and user-supplied information. It is not a survey, title opinion, entitlement, appraisal, investment, engineering, environmental, legal, or zoning decision.</p></footer>
      </article>
    </main>
  )
}

function valueLabel(value: unknown): string {
  if (value === null || value === undefined || value === '') return 'Not published'
  if (typeof value === 'number') return value.toLocaleString(undefined, { maximumFractionDigits: 2 })
  if (typeof value === 'boolean') return value ? 'Yes' : 'No'
  if (typeof value === 'string') return value
  return JSON.stringify(value)
}

function AssemblyEnrichmentReport({ enrichment }: { enrichment: V2AssemblyEnrichment }) {
  return <section className="report-section report-v2-enrichment">
    <div className="report-section-title"><span>V2</span><div><h2>Canonical complete-site enrichment</h2><p>Calculated for all {enrichment.summary.parcelCount} parcels in canonical site snapshot {enrichment.siteSnapshotId}, site version {enrichment.siteVersion}, using the {enrichment.intendedUse} profile. Dataset completeness is separate from site coverage.</p></div></div>
    <div className="report-v2-summary"><div><span>Gross GIS acres</span><strong>{valueLabel(enrichment.summary.grossGisAcres)}</strong></div><div><span>Appraisal acres</span><strong>{valueLabel(enrichment.summary.appraisalAcres)}</strong></div><div><span>Ownership count</span><strong>{valueLabel(enrichment.summary.ownershipCount)}</strong></div><div><span>Unique constraints</span><strong>{valueLabel(enrichment.summary.uniqueConstraintAcres)}</strong></div><div><span>Mapped unconstrained</span><strong>{valueLabel(enrichment.summary.mappedUnconstrainedAcres)}</strong></div><div><span>Evidence completeness</span><strong>{Math.round(enrichment.summary.dataCompleteness)}%</strong></div><div><span>Contiguity</span><strong>{enrichment.summary.isContiguous === null ? 'Not determined' : enrichment.summary.isContiguous ? 'Contiguous' : 'Noncontiguous'}</strong></div></div>
    <h3>Professional score components</h3>
    <div className="report-v2-components">{enrichment.score.components.map((component, index) => <div key={`${component.key ?? component.category ?? 'component'}-${index}`}><span>{component.label ?? component.category?.replaceAll('_', ' ') ?? component.key?.replaceAll('_', ' ') ?? `Component ${index + 1}`}</span><strong>{component.score === null || component.score === undefined ? '—' : `${component.score}/100`}{component.weight !== null && component.weight !== undefined ? ` · ${component.weight}% weight` : ''}</strong><p>{component.explanation ?? 'No component explanation published.'}</p>{component.metricReferences && component.metricReferences.length > 0 && <small>Metric references: {valueLabel(component.metricReferences)}</small>}</div>)}</div>
    <div className="report-v2-decisions"><div><h3>Red flags</h3>{enrichment.score.redFlags.length ? <ul>{enrichment.score.redFlags.map((item) => <li key={item}>{item}</li>)}</ul> : <p>No red flags were returned by this profile; that is not site clearance.</p>}</div><div><h3>Open questions</h3>{enrichment.score.openQuestions.length ? <ul>{enrichment.score.openQuestions.map((item) => <li key={item}>{item}</li>)}</ul> : <p>No open questions were published.</p>}</div></div>
    {enrichment.metrics.length > 0 && <><h3>Assembly metrics</h3><div className="report-v2-metrics">{enrichment.metrics.map((metric, index) => <div key={`${metric.key ?? metric.category ?? 'metric'}-${index}`}><span>{metric.label ?? metric.key?.replaceAll('_', ' ') ?? metric.category?.replaceAll('_', ' ') ?? `Metric ${index + 1}`}</span><strong>{valueLabel(metric.value)}{metric.unit ? ` ${metric.unit}` : ''}</strong>{metric.limitation && <p>{metric.limitation}</p>}</div>)}</div></>}
    {enrichment.evidence.length > 0 && <><h3>Evidence and provenance</h3><div className="report-v2-evidence">{enrichment.evidence.map((evidence, index) => <div key={`${evidence.key ?? evidence.source ?? 'evidence'}-${index}`}><strong>{evidence.label ?? evidence.key ?? evidence.source ?? `Evidence ${index + 1}`}</strong><span>{[evidence.evidenceClass, evidence.source, evidence.effectiveDate && `effective ${evidence.effectiveDate}`, evidence.observedAt && `observed ${evidence.observedAt}`, evidence.confidence !== null && evidence.confidence !== undefined && `${Math.round(evidence.confidence)}% confidence`, evidence.fresh === true ? 'fresh' : evidence.fresh === false ? 'stale' : undefined].filter(Boolean).join(' · ') || 'Source date not published'}</span>{evidence.limitation && <p>{evidence.limitation}</p>}{evidence.sourceUrl && <a href={evidence.sourceUrl} target="_blank" rel="noreferrer">Open source</a>}</div>)}</div></>}
    <p className="report-v2-disclaimer">Road adjacency or proximity does not prove legal access. MUD, CCN, provider, or line context does not prove utility availability or capacity. All mapped acreage remains preliminary screening evidence.</p>
  </section>
}

function Finding({ title, icon, items, tone }: { title: string; icon: React.ReactNode; items: string[]; tone: string }) {
  return <div className={tone}><h3>{icon}{title}</h3><ul>{items.map((item) => <li key={item}>{item}</li>)}</ul></div>
}
