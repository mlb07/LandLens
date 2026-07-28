import { AlertOctagon, AlertTriangle, CheckCircle2, CircleHelp, Database, ExternalLink, LoaderCircle, MapPinned, Sparkles, Slash, Waves, Flame, Atom, Landmark } from 'lucide-react'
import type { RegionalHazardData } from '../data/regionalHazardProvider'
import type { DataStatus, SiteAnalysis } from '../types/site'
import { buildScoreImprovements } from '../lib/scoring'
import { formatRatio, formatUsd, type PriceEconomics } from '../lib/valuation'

function StatusBadge({ status }: { status: DataStatus }) {
  const label = status === 'official' ? 'Public source' : status === 'mock' ? 'Legacy mock' : status === 'user' ? 'User supplied' : 'Unavailable'
  return <span className={`status-badge ${status}`}>{label}</span>
}

const HAZARD_ICONS: Record<string, React.ReactNode> = {
  seaLevelRise: <Waves size={14} />,
  wildfire: <Flame size={14} />,
  radon: <Atom size={14} />,
}
const HAZARD_LABELS: Record<string, string> = {
  seaLevelRise: 'Sea-level rise (NOAA)',
  wildfire: 'Wildfire risk (USFS)',
  radon: 'Radon zone (EPA)',
}

export function ScorePanel({ analysis, dirty, loading, pendingSources = 0, fetchedAt, parcelOverlaysLoading, hazards, priceEconomics }: { analysis: SiteAnalysis; dirty: boolean; loading?: boolean; pendingSources?: number; fetchedAt?: string; parcelOverlaysLoading?: boolean; hazards?: RegionalHazardData | null; priceEconomics?: PriceEconomics | null }) {
  if (loading) {
    return <div className="analysis-pending" role="status"><LoaderCircle className="spin" size={25} /><span className="eyebrow">Live source check</span><h2>Checking this location</h2><p>LandLens is querying national, parcel, hazard, infrastructure, and available local sources. No result will appear until enough verified evidence returns.</p></div>
  }
  const hasScore = analysis.finalScore !== null
  const hasRank = hasScore && !analysis.gatedToManual
  const hasParcelOverlays = analysis.metrics.floodplain.detail.includes('grid points') || analysis.metrics.netDevelopable.status === 'official'
  const usesLocalSetbacks = analysis.metrics.netDevelopable.detail.includes('mapped jurisdiction base-district distances')
  const improvements = hasRank ? buildScoreImprovements(analysis, hasParcelOverlays) : []
  return (
    <div className="score-panel">
      {pendingSources > 0 && <div className="analysis-updating"><LoaderCircle className="spin" size={14} /> Score ready · {pendingSources} {pendingSources === 1 ? 'source is' : 'sources are'} still updating</div>}
      {parcelOverlaysLoading && <div className="analysis-updating parcel-overlay-loading"><LoaderCircle className="spin" size={14} /> Running parcel-wide flood, wetland, slope, soils, stormwater, easement, EPA contamination, USFWS habitat & setback overlays…</div>}
      {dirty && <div className="stale-score"><AlertTriangle size={15} /> Inputs changed. Update the score to include them.</div>}

      {analysis.gatedToManual && (
        <section className="gate-banner">
          <div className="gate-banner-head"><AlertOctagon size={18} /><strong>Manual review required · not ranked</strong></div>
          <p>A hard gate takes priority over the numeric model. Resolve the evidence below before comparing this site with candidates.</p>
          <ul>
            {analysis.hardGates.filter((gate) => gate.triggered).map((gate) => (
              <li key={gate.id}><span>{gate.label}</span><em>{gate.reason}</em></li>
            ))}
          </ul>
        </section>
      )}

      <section className={`score-hero ${analysis.verdictTone}`}>
        <div className={`score-ring ${hasRank ? '' : 'unscored'}`} style={{ '--score': hasRank ? analysis.finalScore ?? 0 : 0 } as React.CSSProperties}>
          <div><strong>{hasRank ? analysis.finalScore : '—'}</strong><span>{analysis.gatedToManual ? 'not ranked' : hasScore ? '/ 100' : 'unscored'}</span></div>
        </div>
        <div className="score-hero-copy">
          <span className="eyebrow">Preliminary screening decision</span>
          <h2>{analysis.verdict}</h2>
          <p>{analysis.gatedToManual ? 'This site is held out of ranking until the hard-gate evidence is cleared.' : 'An evidence-backed signal for whether this parcel deserves deeper diligence.'}</p>
          {!analysis.gatedToManual && <details className="score-method"><summary>How scoring works</summary><p>The absolute 0–100 scale combines verified categories with a geometric mean, so a weak factor cannot be hidden by several strong ones. Missing evidence reduces data completeness and can suppress the score entirely.</p></details>}
        </div>
      </section>

      {priceEconomics && (
        <section className="valuation-card">
          <div className="valuation-primary">
            <span className="eyebrow"><Landmark size={12} /> Cost of buildable land</span>
            <strong>{formatUsd(priceEconomics.pricePerAcre)}</strong>
            <em>per {priceEconomics.acreBasis === 'net' ? 'net-developable' : 'gross'} acre</em>
          </div>
          <div className="valuation-meta">
            <div><span>Asking price</span><strong>{formatUsd(priceEconomics.totalPrice)}</strong></div>
            <div><span>Basis</span><strong>{priceEconomics.acres.toLocaleString('en-US', { maximumFractionDigits: 2 })} {priceEconomics.acreBasis === 'net' ? 'net' : 'gross'} ac</strong></div>
            {priceEconomics.priceToAssessedRatio !== undefined && (
              <div><span>vs. assessed land</span><strong className={priceEconomics.priceToAssessedRatio > 1 ? 'over' : 'under'}>{formatRatio(priceEconomics.priceToAssessedRatio)}</strong></div>
            )}
          </div>
          <p>
            {priceEconomics.acreBasis === 'gross'
              ? 'Gross-acre basis — run parcel overlays to price against net-developable acreage.'
              : 'Priced against the parcel-wide screened net-acre estimate.'}
            {priceEconomics.priceToAssessedRatio !== undefined && ` Asking is ${formatRatio(priceEconomics.priceToAssessedRatio)} the ${priceEconomics.assessedLandBasis} assessor land value (a rough, not market, benchmark).`}
          </p>
        </section>
      )}

      <section className="confidence-card">
        <div className="confidence-title"><Database size={17} /><strong>Data completeness</strong><span>{analysis.confidence}%</span></div>
        <div className="confidence-track"><span style={{ width: `${analysis.confidence}%` }} /></div>
        <p>{analysis.confidenceLabel} coverage of the weighted screening questions. This is completeness—not a statistical probability or site clearance.</p>
        {fetchedAt && <small>Public sources checked {new Date(fetchedAt).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' })}.</small>}
      </section>

      {hasRank && (analysis.confidencePenalty !== 0 || hazards?.available) && (
        <section className="modifier-card">
          {hazards?.available && hazards.hazards.map((hazard) => (
            <div className="modifier-row" key={hazard.type}>
              {HAZARD_ICONS[hazard.type] || <Slash size={14} />}
              <span>{HAZARD_LABELS[hazard.type] || hazard.type}</span>
              <strong className={hazard.penalty < 0 ? 'penalty-active' : ''}>{hazard.available ? (hazard.penalty < 0 ? hazard.level : 'clear') : 'n/a'}</strong>
            </div>
          ))}
          {!hazards?.available && (
            <div className="modifier-row"><Slash size={14} /><span>Regional hazards (weighted category)</span><strong>Unavailable</strong></div>
          )}
          <div className="modifier-row"><Database size={14} /><span>Completeness penalty (missing public data)</span><strong>−{analysis.confidencePenalty}</strong></div>
          <p>Weighted quality {analysis.rawScore ?? '—'} (geometric mean, so one weak category drags the result instead of being averaged away) → mapped onto the absolute 0–100 scale{analysis.confidencePenalty !== 0 ? `, then −${analysis.confidencePenalty} completeness penalty` : ''} → {analysis.finalScore}. Regional hazards contribute through the weighted hazards category, not a separate modifier.</p>
        </section>
      )}

      <div className="point-screen-note"><MapPinned size={16} /><div><strong>{hasParcelOverlays ? 'Parcel-wide overlays active' : 'Point screening'}</strong><span>{hasParcelOverlays ? `FEMA, NWI, slope, NRCS soils, USGS-3DEP stormwater drainage, local easements (where registered), EPA FRS contamination, USFWS critical habitat, and perimeter setbacks are computed across the full parcel boundary. Net developable acreage subtracts floodway, wetlands, steep slope, hydric/severe soils, mapped easements, and setbacks; contamination and critical habitat are hard gates (not land-use takeouts). ${usesLocalSetbacks ? 'Setbacks use mapped jurisdiction base-district values; verify superseding local controls.' : 'Setback distances are conservative US defaults by intended use — verify with the local zoning ordinance.'}` : 'Results describe the selected point and nearby terrain — not the full parcel. Parcel-wide overlays are the next accuracy step.'}</span></div></div>

      <section className="decision-brief">
        <div className="section-heading">
          <div><span className="eyebrow">Decision brief</span><h3>What matters before this site advances</h3></div>
        </div>
        <div className="insight-grid">
          <InsightCard icon={<CheckCircle2 />} title="Strengths" tone="positive" items={analysis.strengths} />
          <InsightCard icon={<AlertTriangle />} title="Red flags" tone="negative" items={analysis.redFlags} />
          <InsightCard icon={<CircleHelp />} title="Unknowns" tone="unknown" items={analysis.unknowns} />
        </div>
        {analysis.nextSteps.length > 0 && (
          <div className="next-action-card">
            <strong>Next diligence</strong>
            <ol>{analysis.nextSteps.slice(0, 3).map((step) => <li key={step}>{step}</li>)}</ol>
          </div>
        )}
      </section>

      {improvements.length > 0 && (
        <section className="improvements-card">
          <div className="section-heading">
            <div><span className="eyebrow">Highest-impact diligence</span><h3>What to verify next</h3></div>
          </div>
          <ul className="improvements-list">
            {improvements.map((item, index) => (
              <li key={item.id}>
                <div className="improvement-gain">Priority {index + 1}</div>
                <div><strong>{item.action}</strong><p>{item.detail}</p></div>
              </li>
            ))}
          </ul>
          <p className="improvements-footnote">Diligence reduces uncertainty; it does not improve the land. Clean evidence may support a higher result, while adverse findings can lower it.</p>
        </section>
      )}

      <div className="section-heading">
        <div><span className="eyebrow">Transparent scoring</span><h3>{analysis.gatedToManual ? 'Category evidence behind manual review' : hasScore ? `Why this site scored ${analysis.finalScore}` : 'Not enough verified evidence to score'}</h3></div>
        <span className="weight-total">{analysis.scoredWeight ?? 100}% evidence coverage</span>
      </div>
      <div className="metric-list">
        {Object.values(analysis.metrics).map((metric) => (
          <article className="metric-card" key={metric.category}>
            <div className="metric-top">
              <div><span className="metric-label">{metric.label} · {metric.weight}%</span><strong>{metric.displayValue}</strong></div>
              <div className={`metric-score ${metric.score === null ? 'unscored' : ''}`}>{metric.score ?? '—'}</div>
            </div>
            <div className={`metric-track ${metric.score === null ? 'unscored' : ''}`}><span className={metric.score !== null && metric.score >= 70 ? 'good' : metric.score !== null && metric.score < 50 ? 'bad' : ''} style={{ width: `${metric.score ?? 0}%` }} /></div>
            <p>{metric.summary}</p>
            <details><summary>What this means</summary><p>{metric.detail}</p>{metric.provenance && <div className="metric-source"><a href={metric.provenance.sourceUrl} target="_blank" rel="noreferrer"><ExternalLink size={11} />{metric.provenance.source}</a>{metric.provenance.vintage && <span>{metric.provenance.vintage}</span>}{metric.provenance.coverageNote && <p>{metric.provenance.coverageNote}</p>}</div>}</details>
            <StatusBadge status={metric.status} />
          </article>
        ))}
      </div>

      <div className="screening-note"><Sparkles size={17} /><div><strong>Screening, not a decision</strong><p>LandLens helps prioritize research. It does not replace surveys, engineering, title, environmental, zoning, utility, market, or financial due diligence.</p></div></div>
    </div>
  )
}

function InsightCard({ icon, title, tone, items }: { icon: React.ReactNode; title: string; tone: string; items: string[] }) {
  const emptyCopy = tone === 'positive'
    ? 'No verified strength has been established yet.'
    : tone === 'negative'
      ? 'No mapped red flag returned; this is not site clearance.'
      : 'No material unknowns are listed from the available screen.'
  return (
    <section className={`insight-card ${tone}`}>
      <h3>{icon}{title}<span>{items.length}</span></h3>
      <ul>{items.length ? items.map((item) => <li key={item}>{item}</li>) : <li>{emptyCopy}</li>}</ul>
    </section>
  )
}
