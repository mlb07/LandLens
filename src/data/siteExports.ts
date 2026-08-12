import type { SavedSite, ScoreCategory } from '../types/site'
import { computePriceEconomics } from '../lib/valuation'
import { normalizeSites } from '../lib/storage'
import { parcelsOfSite } from '../lib/siteParcels'

const METRIC_COLUMNS: ScoreCategory[] = ['zoning', 'netDevelopable', 'floodplain', 'wetlands', 'slope', 'utilities', 'access', 'soils', 'stormwater', 'easements', 'contamination', 'species', 'market', 'hazards']

function csvCell(value: unknown): string {
  let text = value === null || value === undefined ? '' : String(value)
  // Spreadsheet apps can execute cells beginning with formula sigils. Treat
  // exported user/source text as data even when it contains leading spaces or
  // control characters intended to hide one of those sigils.
  const firstMeaningful = Array.from(text).find((character) => character.charCodeAt(0) > 32)
  if (firstMeaningful && '=+-@'.includes(firstMeaningful)) text = `'${text}`
  return /[",\n\r]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text
}

export function sitesToCsv(sites: SavedSite[]): string {
  const headers = [
    'site_id', 'name', 'state', 'latitude', 'longitude', 'intended_use', 'parcel_id', 'parcel_count', 'parcel_ids', 'gross_acres',
    'stage', 'legal_access', 'water_path', 'wastewater_path', 'electric_service',
    'adjusted_net_acres', 'net_method', 'estimated_price', 'price_per_acre', 'price_acre_basis', 'price_to_assessed_land',
    'final_score', 'verdict', 'data_completeness', 'gated_to_manual',
    'authority', 'parcel_source', ...METRIC_COLUMNS.map((category) => `${category}_score`), 'updated_at',
  ]
  const rows = sites.map((site) => {
    const parcels = parcelsOfSite(site)
    const econ = computePriceEconomics({
      estimatedPrice: site.inputs.estimatedPrice,
      netAcres: site.buildableEnvelope?.adjustedNetAcres,
      grossAcres: site.inputs.acres,
      facts: site.parcel?.facts,
    })
    return [
      site.id, site.inputs.name, site.stateCode, site.coordinates.lat, site.coordinates.lng, site.inputs.intendedUse,
      parcels[0]?.id, parcels.length, parcels.map((parcel) => parcel.id).join('|'), site.inputs.acres, site.stage ?? 'new', site.inputs.legalAccess ?? 'unknown',
      site.inputs.waterPath ?? 'unknown', site.inputs.wastewaterPath ?? 'unknown', site.inputs.electricService ?? 'unknown',
      site.buildableEnvelope?.adjustedNetAcres,
      site.buildableEnvelope?.method ?? '',
      econ?.totalPrice ?? '', econ ? Math.round(econ.pricePerAcre) : '', econ?.acreBasis ?? '',
      econ?.priceToAssessedRatio !== undefined ? Math.round(econ.priceToAssessedRatio * 100) / 100 : '',
      site.analysis.gatedToManual ? '' : site.analysis.finalScore, site.analysis.verdict, site.analysis.confidence,
      site.analysis.gatedToManual, site.jurisdiction?.authorityName ?? site.authority?.authorityName,
      site.parcel?.provenance?.source, ...METRIC_COLUMNS.map((category) => site.analysis.metrics[category]?.score), site.updatedAt,
    ]
  })
  return [headers, ...rows].map((row) => row.map(csvCell).join(',')).join('\n')
}

export function sitesToGeoJson(sites: SavedSite[]): GeoJSON.FeatureCollection {
  const features: GeoJSON.Feature[] = []
  for (const site of sites) {
    const parcels = parcelsOfSite(site)
    const econ = computePriceEconomics({
      estimatedPrice: site.inputs.estimatedPrice,
      netAcres: site.buildableEnvelope?.adjustedNetAcres,
      grossAcres: site.inputs.acres,
      facts: site.parcel?.facts,
    })
    const sharedProperties = {
      siteId: site.id, name: site.inputs.name, stateCode: site.stateCode,
      finalScore: site.analysis.gatedToManual ? null : site.analysis.finalScore, verdict: site.analysis.verdict,
      dataCompleteness: site.analysis.confidence, intendedUse: site.inputs.intendedUse,
      stage: site.stage ?? 'new',
      legalAccess: site.inputs.legalAccess ?? 'unknown',
      waterPath: site.inputs.waterPath ?? 'unknown',
      wastewaterPath: site.inputs.wastewaterPath ?? 'unknown',
      electricService: site.inputs.electricService ?? 'unknown',
      parcelId: parcels[0]?.id ?? null,
      parcelCount: parcels.length,
      parcelIds: parcels.map((parcel) => parcel.id),
      adjustedNetAcres: site.buildableEnvelope?.adjustedNetAcres ?? null,
      estimatedPrice: econ?.totalPrice ?? null,
      pricePerAcre: econ ? Math.round(econ.pricePerAcre) : null,
      priceAcreBasis: econ?.acreBasis ?? null,
    }
    features.push({ type: 'Feature', properties: { ...sharedProperties, featureType: 'site-point' }, geometry: { type: 'Point', coordinates: [site.coordinates.lng, site.coordinates.lat] } })
    const parcelBoundaries = parcels.filter((parcel) => parcel.boundary)
    if (parcelBoundaries.length) {
      parcelBoundaries.forEach((parcel, assemblyOrder) => features.push({
        type: 'Feature',
        properties: { ...sharedProperties, featureType: 'parcel-boundary', parcelId: parcel.id, assemblyOrder, source: parcel.provenance?.source ?? null },
        geometry: parcel.boundary as GeoJSON.Polygon | GeoJSON.MultiPolygon,
      }))
    } else {
      const boundary = site.screeningArea?.kind === 'parcel' ? site.screeningArea.boundary : undefined
      if (boundary) features.push({ type: 'Feature', properties: { ...sharedProperties, featureType: 'parcel-boundary', source: parcels[0]?.provenance?.source ?? null }, geometry: boundary as GeoJSON.Polygon | GeoJSON.MultiPolygon })
    }
    if (site.buildableEnvelope) features.push({ type: 'Feature', properties: { ...sharedProperties, featureType: 'screening-buildable-envelope', method: site.buildableEnvelope.method, resolutionMeters: site.buildableEnvelope.resolutionMeters }, geometry: site.buildableEnvelope.geometry })
  }
  return { type: 'FeatureCollection', features }
}

export const LANDLENS_BACKUP_FORMAT = 'landlens-portfolio'
export const LANDLENS_BACKUP_VERSION = 1

export function sitesToBackup(sites: SavedSite[]): string {
  return JSON.stringify({
    format: LANDLENS_BACKUP_FORMAT,
    version: LANDLENS_BACKUP_VERSION,
    exportedAt: new Date().toISOString(),
    sites,
  }, null, 2)
}

export function parseSitesBackup(text: string): SavedSite[] {
  if (text.length > 20_000_000) throw new Error('Backup exceeds the 20 MB import limit.')
  let parsed: unknown
  try {
    parsed = JSON.parse(text)
  } catch {
    throw new Error('Backup is not valid JSON.')
  }
  if (!parsed || typeof parsed !== 'object') throw new Error('Backup must be a LandLens portfolio object.')
  const backup = parsed as { format?: unknown; version?: unknown; sites?: unknown }
  if (backup.format !== LANDLENS_BACKUP_FORMAT) throw new Error('This is not a LandLens portfolio backup.')
  if (backup.version !== LANDLENS_BACKUP_VERSION) throw new Error(`Unsupported LandLens backup version: ${String(backup.version)}.`)
  if (!Array.isArray(backup.sites)) throw new Error('Backup does not contain a sites array.')
  if (backup.sites.length > 1_000) throw new Error('Backups are limited to 1,000 saved sites.')
  const sites = normalizeSites(backup.sites)
  if (sites.length !== backup.sites.length) throw new Error('Backup contains one or more invalid or incomplete site records.')
  const uniqueIds = new Set(sites.map((site) => site.id))
  if (uniqueIds.size !== sites.length) throw new Error('Backup contains duplicate site IDs.')
  return sites
}
