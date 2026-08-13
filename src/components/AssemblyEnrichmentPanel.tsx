import { AlertTriangle, CheckCircle2, CircleHelp, Database } from 'lucide-react'
import type { V2AssemblyEnrichment } from '../types/site'

function amount(value: number | null, suffix = '') {
  return value === null ? 'Not published' : `${value.toLocaleString(undefined, { maximumFractionDigits: 2 })}${suffix}`
}

export function AssemblyEnrichmentPanel({ enrichment }: { enrichment: V2AssemblyEnrichment }) {
  return <section className="assembly-result-panel">
    <header><div><Database size={16} /><span>Canonical complete-site result</span></div><em>{enrichment.summary.parcelCount} parcels · {Math.round(enrichment.summary.dataCompleteness)}% evidence</em></header>
    <div className="assembly-result-summary"><div><span>Gross GIS acres</span><strong>{amount(enrichment.summary.grossGisAcres)}</strong></div><div><span>Appraisal acres</span><strong>{amount(enrichment.summary.appraisalAcres)}</strong></div><div><span>Unique constraints</span><strong>{amount(enrichment.summary.uniqueConstraintAcres, ' ac')}</strong></div><div><span>Mapped unconstrained</span><strong>{amount(enrichment.summary.mappedUnconstrainedAcres, ' ac')}</strong></div><div><span>Ownership count</span><strong>{amount(enrichment.summary.ownershipCount)}</strong></div><div><span>Contiguity</span><strong>{enrichment.summary.isContiguous === null ? 'Unresolved' : enrichment.summary.isContiguous ? 'Contiguous' : 'Noncontiguous'}</strong></div></div>
    {enrichment.score.components.length > 0 && <div className="assembly-components"><h3>V2 score components</h3>{enrichment.score.components.map((component, index) => <div key={`${component.key ?? component.category ?? 'component'}-${index}`}><span>{component.label ?? component.category?.replaceAll('_', ' ') ?? component.key?.replaceAll('_', ' ') ?? `Component ${index + 1}`}</span><strong>{component.score === null || component.score === undefined ? '—' : component.score}</strong><p>{component.explanation ?? 'No explanation published.'}</p></div>)}</div>}
    <div className="assembly-result-findings">
      <div><h3><AlertTriangle size={13} /> Red flags</h3>{enrichment.score.redFlags.length ? <ul>{enrichment.score.redFlags.map((flag) => <li key={flag}>{flag}</li>)}</ul> : <p><CheckCircle2 size={12} /> None returned; this is not site clearance.</p>}</div>
      <div><h3><CircleHelp size={13} /> Open questions</h3>{enrichment.score.openQuestions.length ? <ul>{enrichment.score.openQuestions.map((question) => <li key={question}>{question}</li>)}</ul> : <p>No open questions published.</p>}</div>
    </div>
    <footer>Snapshot {enrichment.siteSnapshotId.slice(0, 8)} · site v{enrichment.siteVersion} · {enrichment.intendedUse} · {enrichment.score.profileKey} {enrichment.score.profileVersion}. Road context is not legal access; district or CCN context is not utility capacity.</footer>
  </section>
}
