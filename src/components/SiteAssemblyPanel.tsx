import { Layers3, Plus, Trash2, X } from 'lucide-react'
import { formatParcelAcres } from '../data/parcelProvider'
import { parcelKey, summarizeParcels } from '../lib/siteParcels'
import type { ParcelSelection, ParcelSnapshot } from '../types/site'

export function SiteAssemblyPanel({ parcel, parcels, onAdd, onRemove, onClear }: {
  parcel?: ParcelSelection
  parcels: ParcelSnapshot[]
  onAdd: () => void
  onRemove: (parcel: ParcelSnapshot) => void
  onClear: () => void
}) {
  const summary = summarizeParcels(parcels)
  const currentKey = parcel?.status === 'found' && parcel.id
    ? parcelKey({ id: parcel.id, provenance: parcel.provenance })
    : undefined
  const currentIncluded = Boolean(currentKey && parcels.some((item) => parcelKey(item) === currentKey))
  const summedLabel = summary.acreageParcelCount
    ? `${formatParcelAcres(summary.summedAcres)} ac summed from ${summary.acreageParcelCount}/${summary.count}`
    : 'Acreage unavailable'
  const appraisalLabel = summary.appraisalParcelCount
    ? `${formatParcelAcres(summary.appraisalAcres)} ac across ${summary.appraisalParcelCount}/${summary.count}`
    : 'No appraisal acreage'

  return (
    <section className="site-assembly" aria-label="Parcel assembly">
      <div className="site-assembly-heading">
        <div><Layers3 size={15} /><span>Site assembly</span><strong>{summary.count} {summary.count === 1 ? 'parcel' : 'parcels'}</strong></div>
        <div className="site-assembly-actions">
          <button className="secondary-button" disabled={parcel?.status !== 'found' || currentIncluded} onClick={onAdd}><Plus size={14} /> {currentIncluded ? 'Parcel added' : 'Add current parcel'}</button>
          {summary.count > 0 && <button className="text-button" onClick={onClear}><X size={14} /> Clear</button>}
        </div>
      </div>
      {summary.count > 0 ? (
        <>
          <div className="site-assembly-totals">
            <div><span>Assembled acreage</span><strong>{summedLabel}</strong></div>
            <div><span>Appraisal acreage</span><strong>{appraisalLabel}</strong></div>
          </div>
          <ol className="site-assembly-list">
            {parcels.map((item) => (
              <li key={parcelKey(item)}>
                <span>{item.id}</span>
                <em>{item.acres === undefined ? 'acreage unknown' : `${formatParcelAcres(item.acres)} ac · ${item.acreageKind === 'assessor' ? 'appraisal' : 'mapped'} value`}</em>
                <button aria-label={`Remove parcel ${item.id}`} title="Remove parcel" onClick={() => onRemove(item)}><Trash2 size={14} /></button>
              </li>
            ))}
          </ol>
          <p>Assembled acreage is a sum of available parcel records, not a geometric union or survey.</p>
        </>
      ) : <p>Add the currently matched parcel, then select another parcel on the map to build an ordered site assembly. A normal one-parcel save still works without this step.</p>}
    </section>
  )
}
