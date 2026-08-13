import type { DataProvenance, ParcelSnapshot, SavedSite, ScoreCategory } from '../types/site'
import { computePriceEconomics } from '../lib/valuation'
import { normalizeSites } from '../lib/storage'
import { completeAssemblyEnrichmentOfSite, parcelsOfSite } from '../lib/siteParcels'

const METRIC_COLUMNS: ScoreCategory[] = ['zoning', 'netDevelopable', 'floodplain', 'wetlands', 'slope', 'utilities', 'access', 'soils', 'stormwater', 'easements', 'contamination', 'species', 'market', 'hazards']

function boundedExportText(value: string | undefined, maximum: number): string | undefined {
  return typeof value === 'string' && value.length <= maximum ? value : undefined
}

function publicArtifactUrlForExport(value: string | undefined): string | undefined {
  if (!value || value.length > 2_048) return undefined
  try {
    const parsed = new URL(value)
    if ((parsed.protocol !== 'https:' && parsed.protocol !== 'http:') || parsed.username || parsed.password) return undefined
    const hostname = parsed.hostname.toLowerCase().replace(/^\[|\]$/g, '').replace(/\.$/, '')
    if (!hostname || hostname.includes(':') || hostname === 'localhost' || hostname.endsWith('.localhost') || hostname.endsWith('.local') || hostname.endsWith('.internal') || hostname.endsWith('.lan') || hostname.endsWith('.test') || hostname.endsWith('.invalid')) return undefined
    const ipv4 = hostname.match(/^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/)?.slice(1).map(Number)
    if (ipv4) {
      if (ipv4.some((part) => part > 255)) return undefined
      const [a, b] = ipv4
      if (a === 0 || a === 10 || a === 127 || a >= 224 || (a === 100 && b >= 64 && b <= 127) || (a === 169 && b === 254) || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168) || (a === 198 && (b === 18 || b === 19))) return undefined
    }
    return parsed.href
  } catch {
    return undefined
  }
}

function artifactsForExport(provenance: DataProvenance) {
  return (provenance.artifacts ?? []).slice(0, 8).flatMap((artifact) => {
    if ((artifact.role !== 'geometry' && artifact.role !== 'attributes') || !/^[0-9a-f]{64}$/.test(artifact.checksumSha256)) return []
    const effectiveDate = artifact.effectiveDate && /^\d{4}-\d{2}-\d{2}$/.test(artifact.effectiveDate) ? artifact.effectiveDate : null
    const contributedFields = artifact.contributedFields.slice(0, 100).filter((field) => typeof field === 'string' && field.length > 0 && field.length <= 160)
    return [{
      role: artifact.role,
      sourceUrl: publicArtifactUrlForExport(artifact.sourceUrl) ?? null,
      effectiveDate,
      checksumSha256: artifact.checksumSha256,
      contributedFields,
    }]
  })
}

/** Explicit export projection: do not spread runtime/API provenance objects,
 * because that could accidentally re-export a storage URI or an unbounded
 * extension field added by a future service response. */
function provenanceForExport(provenance: DataProvenance | undefined) {
  if (!provenance) return null
  return {
    source: boundedExportText(provenance.source, 500) ?? 'Source label unavailable',
    sourceUrl: boundedExportText(provenance.sourceUrl, 5_000) ?? '',
    vintage: boundedExportText(provenance.vintage, 500) ?? null,
    coverageNote: boundedExportText(provenance.coverageNote, 20_000) ?? null,
    artifacts: artifactsForExport(provenance),
  }
}

function parcelProvenanceForExport(parcels: ParcelSnapshot[]) {
  return parcels.slice(0, 500).map((parcel) => ({ parcelId: parcel.id.slice(0, 500), provenance: provenanceForExport(parcel.provenance) }))
}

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
    'assembly_snapshot_id', 'assembly_site_version', 'assembly_current_site_version', 'assembly_current_inputs', 'assembly_intended_use', 'assembly_gross_gis_acres', 'assembly_appraisal_acres', 'assembly_ownership_count', 'assembly_is_contiguous', 'assembly_unique_constraint_acres',
    'assembly_mapped_unconstrained_acres', 'assembly_data_completeness', 'assembly_score_profile', 'assembly_profile_version',
    'assembly_overall_score', 'assembly_score_confidence', 'assembly_recommendation', 'assembly_components', 'assembly_metrics',
    'assembly_red_flags', 'assembly_open_questions', 'assembly_evidence',
    'authority', 'parcel_source', 'parcel_provenance', ...METRIC_COLUMNS.map((category) => `${category}_score`), 'updated_at',
  ]
  const rows = sites.map((site) => {
    const parcels = parcelsOfSite(site)
    const enrichment = completeAssemblyEnrichmentOfSite(site)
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
      site.analysis.gatedToManual,
      enrichment?.siteSnapshotId ?? '', enrichment?.siteVersion ?? '', enrichment?.isCurrentSiteVersion ?? '', enrichment?.isCurrentInputs ?? '', enrichment?.intendedUse ?? '', enrichment?.summary.grossGisAcres ?? '',
      enrichment?.summary.appraisalAcres ?? '', enrichment?.summary.ownershipCount ?? '', enrichment?.summary.isContiguous ?? '', enrichment?.summary.uniqueConstraintAcres ?? '',
      enrichment?.summary.mappedUnconstrainedAcres ?? '', enrichment?.summary.dataCompleteness ?? '',
      enrichment?.score.profileKey ?? '', enrichment?.score.profileVersion ?? '',
      enrichment?.score.overallScore ?? '', enrichment?.score.confidence ?? '',
      enrichment?.score.recommendation ?? '', enrichment ? JSON.stringify(enrichment.score.components) : '',
      enrichment ? JSON.stringify(enrichment.metrics) : '',
      enrichment?.score.redFlags.join(' | ') ?? '', enrichment?.score.openQuestions.join(' | ') ?? '',
      enrichment ? JSON.stringify(enrichment.evidence) : '',
      site.jurisdiction?.authorityName ?? site.authority?.authorityName,
      parcels[0]?.provenance?.source, JSON.stringify(parcelProvenanceForExport(parcels)), ...METRIC_COLUMNS.map((category) => site.analysis.metrics[category]?.score), site.updatedAt,
    ]
  })
  return [headers, ...rows].map((row) => row.map(csvCell).join(',')).join('\n')
}

export function sitesToGeoJson(sites: SavedSite[]): GeoJSON.FeatureCollection {
  const features: GeoJSON.Feature[] = []
  for (const site of sites) {
    const parcels = parcelsOfSite(site)
    const enrichment = completeAssemblyEnrichmentOfSite(site)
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
      assemblyEnrichment: enrichment ? {
        siteSnapshotId: enrichment.siteSnapshotId,
        siteVersion: enrichment.siteVersion,
        isCurrentSiteVersion: enrichment.isCurrentSiteVersion,
        isCurrentInputs: enrichment.isCurrentInputs,
        intendedUse: enrichment.intendedUse,
        analyzedParcelIds: enrichment.analyzedParcelIds,
        receivedAt: enrichment.receivedAt,
        summary: enrichment.summary,
        score: enrichment.score,
        metrics: enrichment.metrics,
        evidence: enrichment.evidence,
      } : null,
    }
    features.push({ type: 'Feature', properties: { ...sharedProperties, featureType: 'site-point', parcelProvenance: parcelProvenanceForExport(parcels) }, geometry: { type: 'Point', coordinates: [site.coordinates.lng, site.coordinates.lat] } })
    const parcelBoundaries = parcels.filter((parcel) => parcel.boundary)
    if (parcelBoundaries.length) {
      parcelBoundaries.forEach((parcel, assemblyOrder) => features.push({
        type: 'Feature',
        properties: { ...sharedProperties, featureType: 'parcel-boundary', parcelId: parcel.id, assemblyOrder, source: parcel.provenance?.source ?? null, provenance: provenanceForExport(parcel.provenance) },
        geometry: parcel.boundary as GeoJSON.Polygon | GeoJSON.MultiPolygon,
      }))
    } else {
      const boundary = site.screeningArea?.kind === 'parcel' ? site.screeningArea.boundary : undefined
      if (boundary) features.push({ type: 'Feature', properties: { ...sharedProperties, featureType: 'parcel-boundary', source: parcels[0]?.provenance?.source ?? null, provenance: provenanceForExport(parcels[0]?.provenance) }, geometry: boundary as GeoJSON.Polygon | GeoJSON.MultiPolygon })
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
  }, (key, value: unknown) => {
    if (key !== 'provenance' || !value || typeof value !== 'object' || Array.isArray(value)) return value
    const candidate = value as Partial<DataProvenance>
    if (typeof candidate.source !== 'string' || typeof candidate.sourceUrl !== 'string') return value
    return provenanceForExport(candidate as DataProvenance)
  }, 2)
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
