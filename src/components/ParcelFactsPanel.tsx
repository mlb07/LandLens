import { Database, ExternalLink } from 'lucide-react'
import type { DataProvenance, ParcelFacts } from '../types/site'

interface ParcelFactRow {
  key: keyof ParcelFacts | 'propertyUse' | 'lastSale'
  label: string
  value: string
  group: 'Record' | 'Valuation' | 'Improvements' | 'Services' | 'Land profile'
}

const money = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD', maximumFractionDigits: 0 })
const numeric = new Intl.NumberFormat('en-US', { maximumFractionDigits: 2 })

function amount(value?: number): string | undefined {
  return value === undefined ? undefined : money.format(value)
}

function number(value?: number, suffix = ''): string | undefined {
  return value === undefined ? undefined : `${numeric.format(value)}${suffix}`
}

function sale(facts: ParcelFacts): string | undefined {
  if (!facts.lastSalePrice && !facts.lastSaleDate) return undefined
  return [amount(facts.lastSalePrice), facts.lastSaleDate].filter(Boolean).join(' · ')
}

function propertyUse(facts: ParcelFacts): string | undefined {
  const values = [facts.propertyUseDescription, facts.propertyUseCode].filter(Boolean)
  return values.length ? Array.from(new Set(values)).join(' · ') : undefined
}

function getParcelFactRows(facts?: ParcelFacts): ParcelFactRow[] {
  if (!facts) return []
  const candidates: Array<ParcelFactRow | undefined> = [
    facts.situsAddress ? { key: 'situsAddress', label: 'Situs address', value: facts.situsAddress, group: 'Record' } : undefined,
    facts.county ? { key: 'county', label: 'County', value: facts.county, group: 'Record' } : undefined,
    facts.municipality ? { key: 'municipality', label: 'Municipality', value: facts.municipality, group: 'Record' } : undefined,
    propertyUse(facts) ? { key: 'propertyUse', label: 'Property use', value: propertyUse(facts)!, group: 'Record' } : undefined,
    facts.propertyClass ? { key: 'propertyClass', label: 'Property class', value: facts.propertyClass, group: 'Record' } : undefined,
    facts.landStatus ? { key: 'landStatus', label: 'Land / tax status', value: facts.landStatus, group: 'Record' } : undefined,
    facts.planningAreaDescription ? { key: 'planningAreaDescription', label: 'Planning-area context', value: facts.planningAreaDescription, group: 'Record' } : undefined,
    facts.zoning ? { key: 'zoning', label: 'Zoning', value: facts.zoning, group: 'Record' } : undefined,
    facts.zoningConditions ? { key: 'zoningConditions', label: 'Zoning conditions', value: facts.zoningConditions, group: 'Record' } : undefined,
    facts.subdivision ? { key: 'subdivision', label: 'Subdivision', value: facts.subdivision, group: 'Record' } : undefined,
    facts.legalDescription ? { key: 'legalDescription', label: 'Legal description', value: facts.legalDescription, group: 'Record' } : undefined,
    facts.deedReference ? { key: 'deedReference', label: 'Deed reference', value: facts.deedReference, group: 'Record' } : undefined,
    facts.platReference ? { key: 'platReference', label: 'Plat reference', value: facts.platReference, group: 'Record' } : undefined,
    facts.recordedDate ? { key: 'recordedDate', label: 'Recorded date', value: facts.recordedDate, group: 'Record' } : undefined,
    facts.taxYear ? { key: 'taxYear', label: 'Tax / valuation year', value: facts.taxYear, group: 'Record' } : undefined,
    amount(facts.marketValue) ? { key: 'marketValue', label: 'Reported market value', value: amount(facts.marketValue)!, group: 'Valuation' } : undefined,
    amount(facts.marketLandValue) ? { key: 'marketLandValue', label: 'Market land value', value: amount(facts.marketLandValue)!, group: 'Valuation' } : undefined,
    amount(facts.marketImprovementValue) ? { key: 'marketImprovementValue', label: 'Market improvement value', value: amount(facts.marketImprovementValue)!, group: 'Valuation' } : undefined,
    amount(facts.appraisedValue) ? { key: 'appraisedValue', label: 'Appraised value', value: amount(facts.appraisedValue)!, group: 'Valuation' } : undefined,
    amount(facts.appraisedLandValue) ? { key: 'appraisedLandValue', label: 'Appraised land value', value: amount(facts.appraisedLandValue)!, group: 'Valuation' } : undefined,
    amount(facts.appraisedImprovementValue) ? { key: 'appraisedImprovementValue', label: 'Appraised improvement value', value: amount(facts.appraisedImprovementValue)!, group: 'Valuation' } : undefined,
    amount(facts.assessedTotalValue) ? { key: 'assessedTotalValue', label: 'Assessed value', value: amount(facts.assessedTotalValue)!, group: 'Valuation' } : undefined,
    amount(facts.assessedLandValue) ? { key: 'assessedLandValue', label: 'Land value', value: amount(facts.assessedLandValue)!, group: 'Valuation' } : undefined,
    amount(facts.assessedImprovementValue) ? { key: 'assessedImprovementValue', label: 'Improvement value', value: amount(facts.assessedImprovementValue)!, group: 'Valuation' } : undefined,
    amount(facts.assessedOtherValue) ? { key: 'assessedOtherValue', label: 'Other assessed value', value: amount(facts.assessedOtherValue)!, group: 'Valuation' } : undefined,
    amount(facts.taxableValue) ? { key: 'taxableValue', label: 'Taxable value', value: amount(facts.taxableValue)!, group: 'Valuation' } : undefined,
    amount(facts.taxAmount) ? { key: 'taxAmount', label: 'Reported property tax', value: amount(facts.taxAmount)!, group: 'Valuation' } : undefined,
    sale(facts) ? { key: 'lastSale', label: 'Last recorded sale', value: sale(facts)!, group: 'Valuation' } : undefined,
    facts.saleQualification ? { key: 'saleQualification', label: 'Sale qualification', value: facts.saleQualification, group: 'Valuation' } : undefined,
    number(facts.yearBuilt) ? { key: 'yearBuilt', label: 'Year built', value: number(facts.yearBuilt)!, group: 'Improvements' } : undefined,
    number(facts.effectiveYearBuilt) ? { key: 'effectiveYearBuilt', label: 'Effective year built', value: number(facts.effectiveYearBuilt)!, group: 'Improvements' } : undefined,
    facts.buildingDescription ? { key: 'buildingDescription', label: 'Building description', value: facts.buildingDescription, group: 'Improvements' } : undefined,
    facts.buildingQuality ? { key: 'buildingQuality', label: 'Building quality', value: facts.buildingQuality, group: 'Improvements' } : undefined,
    number(facts.buildingCount) ? { key: 'buildingCount', label: 'Building count', value: number(facts.buildingCount)!, group: 'Improvements' } : undefined,
    number(facts.buildingAreaSqFt, ' sq ft') ? { key: 'buildingAreaSqFt', label: 'Building area', value: number(facts.buildingAreaSqFt, ' sq ft')!, group: 'Improvements' } : undefined,
    number(facts.livingAreaSqFt, ' sq ft') ? { key: 'livingAreaSqFt', label: 'Living area', value: number(facts.livingAreaSqFt, ' sq ft')!, group: 'Improvements' } : undefined,
    number(facts.lotAreaSqFt, ' sq ft') ? { key: 'lotAreaSqFt', label: 'Recorded lot area', value: number(facts.lotAreaSqFt, ' sq ft')!, group: 'Land profile' } : undefined,
    number(facts.garageAreaSqFt, ' sq ft') ? { key: 'garageAreaSqFt', label: 'Garage area', value: number(facts.garageAreaSqFt, ' sq ft')!, group: 'Improvements' } : undefined,
    number(facts.carportAreaSqFt, ' sq ft') ? { key: 'carportAreaSqFt', label: 'Carport area', value: number(facts.carportAreaSqFt, ' sq ft')!, group: 'Improvements' } : undefined,
    number(facts.stories) ? { key: 'stories', label: 'Stories', value: number(facts.stories)!, group: 'Improvements' } : undefined,
    number(facts.unitCount) ? { key: 'unitCount', label: 'Building units', value: number(facts.unitCount)!, group: 'Improvements' } : undefined,
    number(facts.roomCount) ? { key: 'roomCount', label: 'Total rooms', value: number(facts.roomCount)!, group: 'Improvements' } : undefined,
    number(facts.bedroomCount) ? { key: 'bedroomCount', label: 'Bedrooms', value: number(facts.bedroomCount)!, group: 'Improvements' } : undefined,
    number(facts.bathroomCount) ? { key: 'bathroomCount', label: 'Bathrooms', value: number(facts.bathroomCount)!, group: 'Improvements' } : undefined,
    number(facts.halfBathroomCount) ? { key: 'halfBathroomCount', label: 'Half bathrooms', value: number(facts.halfBathroomCount)!, group: 'Improvements' } : undefined,
    number(facts.fireplaceCount) ? { key: 'fireplaceCount', label: 'Fireplaces', value: number(facts.fireplaceCount)!, group: 'Improvements' } : undefined,
    facts.poolDescription ? { key: 'poolDescription', label: 'Pool indicator', value: facts.poolDescription, group: 'Improvements' } : undefined,
    number(facts.frontageFeet, ' ft') ? { key: 'frontageFeet', label: 'Reported frontage', value: number(facts.frontageFeet, ' ft')!, group: 'Land profile' } : undefined,
    number(facts.depthFeet, ' ft') ? { key: 'depthFeet', label: 'Reported depth', value: number(facts.depthFeet, ' ft')!, group: 'Land profile' } : undefined,
    facts.waterService ? { key: 'waterService', label: 'Water service', value: facts.waterService, group: 'Services' } : undefined,
    facts.sewerService ? { key: 'sewerService', label: 'Sewer service', value: facts.sewerService, group: 'Services' } : undefined,
    facts.utilities ? { key: 'utilities', label: 'Utilities / access', value: facts.utilities, group: 'Services' } : undefined,
    facts.accessDescription ? { key: 'accessDescription', label: 'Recorded access', value: facts.accessDescription, group: 'Land profile' } : undefined,
    facts.irrigationDescription ? { key: 'irrigationDescription', label: 'Irrigation', value: facts.irrigationDescription, group: 'Land profile' } : undefined,
    facts.waterfrontDescription ? { key: 'waterfrontDescription', label: 'Waterfront indicator', value: facts.waterfrontDescription, group: 'Land profile' } : undefined,
    facts.permitDescription ? { key: 'permitDescription', label: 'Building permit descriptor', value: facts.permitDescription, group: 'Improvements' } : undefined,
    facts.criticalAreaDescription ? { key: 'criticalAreaDescription', label: 'Critical-area designation', value: facts.criticalAreaDescription, group: 'Land profile' } : undefined,
    number(facts.percTestArea) ? { key: 'percTestArea', label: 'Recorded perc-test area', value: number(facts.percTestArea)!, group: 'Land profile' } : undefined,
    number(facts.agriculturalAcres, ' ac') ? { key: 'agriculturalAcres', label: 'Agricultural acres', value: number(facts.agriculturalAcres, ' ac')!, group: 'Land profile' } : undefined,
    number(facts.agriculturalPreservationAcres, ' ac') ? { key: 'agriculturalPreservationAcres', label: 'Agricultural preservation area', value: number(facts.agriculturalPreservationAcres, ' ac')!, group: 'Land profile' } : undefined,
    number(facts.croplandAcres, ' ac') ? { key: 'croplandAcres', label: 'Cropland acres', value: number(facts.croplandAcres, ' ac')!, group: 'Land profile' } : undefined,
    number(facts.forestAcres, ' ac') ? { key: 'forestAcres', label: 'Forest acres', value: number(facts.forestAcres, ' ac')!, group: 'Land profile' } : undefined,
    number(facts.grazingAcres, ' ac') ? { key: 'grazingAcres', label: 'Grazing acres', value: number(facts.grazingAcres, ' ac')!, group: 'Land profile' } : undefined,
    number(facts.irrigatedAcres, ' ac') ? { key: 'irrigatedAcres', label: 'Irrigated acres', value: number(facts.irrigatedAcres, ' ac')!, group: 'Land profile' } : undefined,
    number(facts.forestPercent, '%') ? { key: 'forestPercent', label: 'Forest cover', value: number(facts.forestPercent, '%')!, group: 'Land profile' } : undefined,
  ]
  return candidates.filter((row): row is ParcelFactRow => row !== undefined)
}

export function ParcelArtifactLineage({ provenance }: { provenance?: DataProvenance }) {
  if (!provenance?.artifacts?.length) return null
  return <div className="parcel-artifact-lineage" aria-label="Canonical parcel artifact lineage">
    {provenance.artifacts.slice(0, 8).map((artifact) => {
      const displayedFields = artifact.contributedFields.slice(0, 24)
      return <div className="parcel-artifact" key={`${artifact.role}:${artifact.checksumSha256}`}>
        <div><strong>{artifact.role === 'geometry' ? 'Geometry artifact' : 'Attributes artifact'}</strong>{artifact.sourceUrl && <a href={artifact.sourceUrl} target="_blank" rel="noreferrer" aria-label={`Open ${artifact.role} artifact public source`}><ExternalLink size={10} /> Public source</a>}</div>
        <span>{artifact.effectiveDate ? `Effective ${artifact.effectiveDate}` : 'Effective date not published'}</span>
        <code>SHA-256 {artifact.checksumSha256}</code>
        <span>{displayedFields.length ? `Contributed fields: ${displayedFields.join(', ')}${artifact.contributedFields.length > displayedFields.length ? ` (+${artifact.contributedFields.length - displayedFields.length} more)` : ''}` : 'No contributed fields were published.'}</span>
      </div>
    })}
  </div>
}

export function ParcelFactsPanel({ facts, provenance, compact = false, showHeading = true }: { facts?: ParcelFacts; provenance?: DataProvenance; compact?: boolean; showHeading?: boolean }) {
  const allRows = getParcelFactRows(facts)
  if (!allRows.length && !provenance) return null
  const rows = compact ? allRows.slice(0, 6) : allRows
  const groups = Array.from(new Set(rows.map((row) => row.group)))
  return (
    <section className={`parcel-facts-card ${compact ? 'compact' : ''}`}>
      {showHeading && <div className="parcel-facts-heading"><div><Database size={15} /><span>{allRows.length ? 'Official parcel facts' : 'Official parcel provenance'}</span><em>{allRows.length ? `${allRows.length} fields` : `${provenance?.artifacts?.length ?? 0} artifacts`}</em></div><p>Public assessor/GIS attributes and immutable import lineage. Values can lag the current market and are not appraisals, title evidence, surveys, or utility commitments.</p></div>}
      {groups.map((group) => (
        <div className="parcel-facts-group" key={group}><h3>{group}</h3><dl>{rows.filter((row) => row.group === group).map((row) => <div key={row.key}><dt>{row.label}</dt><dd>{row.value}</dd></div>)}</dl></div>
      ))}
      <div className="parcel-facts-source">
        {facts?.recordUrl && <a href={facts.recordUrl} target="_blank" rel="noreferrer"><ExternalLink size={11} /> Open assessor record</a>}
        {provenance && <span>Source: {provenance.source}{provenance.vintage ? ` · ${provenance.vintage}` : ''}</span>}
      </div>
      <ParcelArtifactLineage provenance={provenance} />
    </section>
  )
}
