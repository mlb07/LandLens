import { BadgeCheck, Calculator, ChevronDown, Info, MapPinned } from 'lucide-react'
import type { ElectricService, IntendedUse, JurisdictionAuthority, JurisdictionProfile, LegalAccess, NationalContextFinding, ParcelSelection, SiteInputs, WastewaterPath, WaterPath } from '../types/site'
import { JurisdictionPanel } from './JurisdictionPanel'
import { ParcelFactsPanel } from './ParcelFactsPanel'
import { getJurisdictionPack, getJurisdictionProposedUseDefinition, getJurisdictionProposedUses } from '../data/jurisdictions/registry'
import type { CoverageTelemetry } from '../data/coverageProvider'
import { CoveragePanel } from './CoveragePanel'
import { NationalContextPanel } from './NationalContextPanel'

const intendedUses: Array<{ value: IntendedUse; label: string }> = [
  { value: 'residential', label: 'Residential' },
  { value: 'commercial', label: 'Commercial' },
  { value: 'mixed-use', label: 'Mixed-use' },
  { value: 'industrial', label: 'Industrial' },
  { value: 'other', label: 'Other' },
]

function EvidenceField<T extends string>({ label, value, options, hint, onChange }: {
  label: string
  value: T
  options: Array<{ value: T; label: string }>
  hint: string
  onChange: (value: T) => void
}) {
  return (
    <label className="field evidence-field">
      <span>{label}</span>
      <div className="select-wrap">
        <select aria-label={label} value={value} onChange={(event) => onChange(event.target.value as T)}>
          {options.map((option) => <option key={option.value} value={option.value}>{option.label}</option>)}
        </select>
        <ChevronDown size={16} />
      </div>
      <small className="field-hint">{hint}</small>
    </label>
  )
}

export function SiteForm({ inputs, parcel, jurisdiction, authority, coverage, nationalContext, onChange, onAnalyze, dirty }: {
  inputs: SiteInputs
  parcel?: ParcelSelection
  jurisdiction?: JurisdictionProfile
  authority?: JurisdictionAuthority
  coverage?: CoverageTelemetry
  nationalContext?: NationalContextFinding[]
  onChange: (inputs: SiteInputs) => void
  onAnalyze: () => void
  dirty: boolean
}) {
  function update<K extends keyof SiteInputs>(key: K, value: SiteInputs[K]) {
    onChange({ ...inputs, [key]: value })
  }

  function selectProposedUse(value: string) {
    if (!value) {
      onChange({ ...inputs, proposedUse: undefined })
      return
    }
    const definition = getJurisdictionProposedUseDefinition(jurisdiction, value)
    onChange({ ...inputs, proposedUse: definition?.key, intendedUse: definition?.intendedUse ?? inputs.intendedUse })
  }

  function selectIntendedUse(value: IntendedUse) {
    onChange({ ...inputs, intendedUse: value, proposedUse: undefined })
  }

  function selectLegalAccess(value: LegalAccess) {
    onChange({
      ...inputs,
      legalAccess: value,
      roadFrontage: value === 'public-frontage' ? 'yes' : value === 'none' ? 'no' : 'unknown',
    })
  }

  function updateUtilityPath<K extends 'waterPath' | 'wastewaterPath' | 'electricService'>(key: K, value: NonNullable<SiteInputs[K]>) {
    const next = { ...inputs, [key]: value }
    const hasMappedService = next.waterPath === 'public-water' || next.wastewaterPath === 'public-sewer' || next.electricService === 'capacity-confirmed' || next.electricService === 'nearby'
    const allUnavailable = next.waterPath === 'none' && next.wastewaterPath === 'none' && next.electricService === 'unavailable'
    next.utilitiesNearby = hasMappedService ? 'yes' : allUnavailable ? 'no' : 'unknown'
    onChange(next)
  }

  const hasOfficialContext = Boolean(coverage || nationalContext?.length || parcel?.status === 'found' || jurisdiction || authority)

  return (
    <div className="site-form">
      <div className="panel-heading">
        <div className="eyebrow"><MapPinned size={14} /> Site details</div>
        <h2>What do you know?</h2>
        <p>Enter what you have. Unknown answers are acceptable and will lower data completeness—not secretly count as facts.</p>
      </div>

      <div className="form-grid">
        <label className="field field-full">
          <span>Site name</span>
          <input value={inputs.name} onChange={(event) => update('name', event.target.value)} placeholder="e.g. Cedar Creek tract" />
        </label>
        <label className="field">
          <span>Acres</span>
          <input value={inputs.acres} onChange={(event) => update('acres', event.target.value)} type="number" min="0" step="0.1" placeholder="0.0" />
        </label>
        <label className="field">
          <span>Estimated land price</span>
          <div className="input-prefix"><span>$</span><input value={inputs.estimatedPrice} onChange={(event) => update('estimatedPrice', event.target.value)} type="number" min="0" step="1000" placeholder="0" /></div>
          <small className="field-hint">Powers cost per net-developable acre in the analysis.</small>
        </label>
        <label className="field field-full">
          <span>City / county / state</span>
          <input value={inputs.location} onChange={(event) => update('location', event.target.value)} placeholder="e.g. Franklin County, Ohio" />
        </label>
        <label className="field field-full">
          <span>Intended use</span>
          <div className="select-wrap">
            <select value={inputs.intendedUse} onChange={(event) => selectIntendedUse(event.target.value as IntendedUse)}>
              {intendedUses.map((use) => <option key={use.value} value={use.value}>{use.label}</option>)}
            </select>
            <ChevronDown size={16} />
          </div>
        </label>
        {jurisdiction && getJurisdictionProposedUses(jurisdiction).length > 0 && <label className="field field-full proposed-use-field">
          <span>{getJurisdictionPack(jurisdiction)?.proposedUseLabel ?? 'Proposed-use detail'} <em>Optional</em></span>
          <div className="select-wrap">
            <select data-testid="proposed-use" value={inputs.proposedUse ?? ''} onChange={(event) => selectProposedUse(event.target.value)}>
              <option value="">Use broad intended-use screening</option>
              {Array.from(new Set(getJurisdictionProposedUses(jurisdiction).map((use) => use.group))).map((group) => (
                <optgroup label={group} key={group}>
                  {getJurisdictionProposedUses(jurisdiction).filter((use) => use.group === group).map((use) => <option key={use.key} value={use.key}>{use.label}</option>)}
                </optgroup>
              ))}
            </select>
            <ChevronDown size={16} />
          </div>
          <small>{getJurisdictionPack(jurisdiction)?.proposedUseHelpText ?? 'Checks the selected use against the registered local use table. Other code provisions and overlays may supersede the result.'}</small>
        </label>}
        <EvidenceField<LegalAccess>
          label="Legal access"
          value={inputs.legalAccess ?? 'unknown'}
          options={[
            { value: 'unknown', label: 'Unknown / not verified' },
            { value: 'public-frontage', label: 'Public-road frontage' },
            { value: 'recorded-easement', label: 'Recorded access easement' },
            { value: 'none', label: 'No legal access path' },
          ]}
          hint="Road proximity is not deeded access. Use “none” only after title or plat review."
          onChange={selectLegalAccess}
        />
        <EvidenceField<WaterPath>
          label="Water path"
          value={inputs.waterPath ?? 'unknown'}
          options={[
            { value: 'unknown', label: 'Unknown / not verified' },
            { value: 'public-water', label: 'Public water' },
            { value: 'private-well', label: 'Private well path' },
            { value: 'none', label: 'No viable water path' },
          ]}
          hint="A service area or nearby line does not prove capacity or a connection."
          onChange={(value) => updateUtilityPath('waterPath', value)}
        />
        <EvidenceField<WastewaterPath>
          label="Wastewater path"
          value={inputs.wastewaterPath ?? 'unknown'}
          options={[
            { value: 'unknown', label: 'Unknown / not verified' },
            { value: 'public-sewer', label: 'Public sewer' },
            { value: 'septic', label: 'Septic path' },
            { value: 'none', label: 'No viable wastewater path' },
          ]}
          hint="A septic path still requires soil, perc, reserve-area, and health-department review."
          onChange={(value) => updateUtilityPath('wastewaterPath', value)}
        />
        <EvidenceField<ElectricService>
          label="Electric service"
          value={inputs.electricService ?? 'unknown'}
          options={[
            { value: 'unknown', label: 'Unknown / not verified' },
            { value: 'capacity-confirmed', label: 'Capacity confirmed' },
            { value: 'nearby', label: 'Service nearby' },
            { value: 'unavailable', label: 'Unavailable' },
          ]}
          hint="Confirm voltage, phase, capacity, extension cost, and schedule with the provider."
          onChange={(value) => updateUtilityPath('electricService', value)}
        />
        <details className="optional-notes field-full">
          <summary>Optional zoning and deal notes</summary>
          <div>
            <label className="field">
              <span>Zoning notes</span>
              <textarea value={inputs.zoningNotes} onChange={(event) => update('zoningNotes', event.target.value)} placeholder="Known zoning, future land use, or entitlement notes" rows={3} />
            </label>
            <label className="field">
              <span>Personal notes</span>
              <textarea value={inputs.notes} onChange={(event) => update('notes', event.target.value)} placeholder="Broker details, questions, observations..." rows={3} />
            </label>
          </div>
        </details>
      </div>

      <div className="form-footnote"><Info size={15} /> Manual details are user-supplied and are not independently verified.</div>
      <button className="primary-button analyze-button" type="button" onClick={onAnalyze}>
        <Calculator size={18} /> {dirty ? 'Update development score' : 'Recalculate score'}
      </button>

      {hasOfficialContext && (
        <details className="official-context">
          <summary>
            <span><BadgeCheck size={15} /> Public-source site context</span>
            <span className="context-chips">
              {parcel?.status === 'found' && <em>Parcel matched</em>}
              {jurisdiction && <em>Local rules found</em>}
              {nationalContext?.length ? <em>{nationalContext.length} context layers</em> : null}
            </span>
          </summary>
          <div className="official-context-body">
            {parcel?.status === 'found' && <div className="parcel-autofill-note"><BadgeCheck size={15} /><div><strong>Public parcel match</strong><span>{parcel.acreageKind === 'assessor' ? 'Name and acreage came from public parcel attributes.' : 'Name came from the parcel record when available; mapped acreage was calculated from the returned public boundary.'} Review before relying on them.</span></div></div>}
            {coverage && <CoveragePanel coverage={coverage} />}
            <NationalContextPanel findings={nationalContext} />
            {parcel?.status === 'found' && <ParcelFactsPanel facts={parcel.facts} provenance={parcel.provenance} />}
            {(jurisdiction || authority) && <JurisdictionPanel profile={jurisdiction} authority={authority} intendedUse={inputs.intendedUse} proposedUse={inputs.proposedUse} />}
          </div>
        </details>
      )}
    </div>
  )
}
