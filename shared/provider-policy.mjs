import { PARCEL_QUERY_FIELDS } from './parcel-provider-fields.mjs'

/**
 * Exact outbound policy for LandLens public-data proxies.
 *
 * A provider host or ArcGIS tenant is not a security boundary: the same host
 * can contain unrelated editable FeatureServers. Only these reviewed services
 * and read-only operations are relayed. Keep this list synchronized with the
 * registered data adapters and jurisdiction packs.
 */
const READ_ONLY_ARCGIS_SERVICES = new Set([
  'https://arcgis.water.nv.gov/arcgis/rest/services/BaseLayers/County_Parcels_in_Nevada/MapServer/0',
  'https://arcweb1.ycpc.org/server/rest/services/OPEN_DATA/Parcels/FeatureServer/0',
  'https://coast.noaa.gov/arcgis/rest/services/Slr/Slr_1ft/MapServer/3',
  'https://ecos.fws.gov/arcgis/rest/services/EndangeredSpecies/CriticalHabitat/MapServer/0',
  'https://egis.dallascityhall.com/arcgis/rest/services/Sdc_public/Zoning/MapServer',
  'https://enterprise.firstmap.delaware.gov/arcgis/rest/services/PlanningCadastre/DE_StateParcels/FeatureServer/0',
  'https://fwspublicservices.wim.usgs.gov/wetlandsmapservice/rest/services/Wetlands/MapServer/0',
  'https://geodata.epa.gov/arcgis/rest/services/FRS/FRS/MapServer/0',
  'https://geodata.epa.gov/arcgis/rest/services/Research/USA_Radon_Zones/MapServer/0',
  'https://geodata.hawaii.gov/arcgis/rest/services/ParcelsZoning/MapServer/25',
  'https://geogimstest.houstontx.gov/arcgis/rest/services/DIR/ReferenceAndBoundaries_gx/MapServer',
  'https://gis.arkansas.gov/arcgis/rest/services/FEATURESERVICES/Planning_Cadastre/FeatureServer/6',
  'https://gis.charlottenc.gov/arcgis/rest/services/PLN/Zoning/MapServer/0',
  'https://gis.colorado.gov/public/rest/services/Address_and_Parcel/Colorado_Public_Parcels/FeatureServer/0',
  'https://gis.lojic.org/maps/rest/services/LojicSolutions/OpenDataPVA/MapServer/1',
  'https://gis.maricopa.gov/arcgis/rest/services/IndividualService/Parcel/MapServer/1',
  'https://gis.minnehahacounty.gov/minnemap/rest/services/Parcels/MapServer/0',
  'https://gis.miottawa.org/arcgis/rest/services/HostedServices/ParcelsPublic/MapServer/0',
  'https://gis.ne.gov/Enterprise/rest/services/StatewideParcelsExternal/FeatureServer/0',
  'https://gis.odf.oregon.gov/ags1/rest/services/WebMercator/TaxlotsDisplay/MapServer/0',
  'https://gis2.statelands.wyo.gov/arcgis/rest/services/oslisde/Parcels2025/MapServer/0',
  'https://gisdata.in.gov/server/rest/services/Hosted/Parcel_Boundaries_of_Indiana_Current/FeatureServer/0',
  'https://gisweb.fbcad.org/arcgis/rest/services/Hosted/FBCAD_Public_Data/FeatureServer/0',
  'https://gisweb.wycokck.org/arcgis/rest/services/UGMAPS/UGMAPS_4_V02_Parcels/MapServer/7',
  'https://hazards.fema.gov/arcgis/rest/services/public/NFHL/MapServer/28',
  'https://mapd.kcmo.org/kcgis/rest/services/AGOL/MapServer/6',
  'https://maps.austintexas.gov/arcgis/rest/services/PropertyProfile/LongRangePlanning/MapServer/4',
  'https://maps.austintexas.gov/arcgis/rest/services/Shared/BoundariesGrids_2/MapServer/1',
  'https://maps.austintexas.gov/arcgis/rest/services/Shared/JurisdictionsFill/MapServer/0',
  'https://maps.austintexas.gov/arcgis/rest/services/Shared/Zoning_1/MapServer/0',
  'https://maps.austintexas.gov/arcgis/rest/services/Shared/Zoning_2/MapServer',
  'https://maps.bcad.org/arcgis/rest/services/PAMapSearch/MapServer/6',
  'https://maps.brla.gov/gis/rest/services/Cadastral/Tax_Parcel/MapServer/0',
  'https://mdgeodata.md.gov/imap/rest/services/PlanningCadastre/MD_ParcelBoundaries/MapServer/0',
  'https://mgis19.mdeq.ms.gov/arcgis/rest/services/GeologyParcelAndFloodGIS/Parcels_Statewide_2023/FeatureServer/3',
  'https://mycity2.houstontx.gov/pubgis02/rest/services/HoustonMap/Administrative_Boundary/MapServer',
  'https://nhgeodata.unh.edu/hosting/rest/services/Hosted/CAD_ParcelMosaic/FeatureServer/1',
  'https://risegis.ri.gov/hosting/rest/services/RIDEM/Tax_Parcels/MapServer/0',
  'https://services.arcgis.com/G4S1dGvn7PIgYd6Y/arcgis/rest/services/Parcels_owners/FeatureServer/0',
  'https://services.arcgis.com/cJ9YHowT8TU7DUyn/arcgis/rest/services/National_Sewershed_Web_Map_Internal_WFL1/FeatureServer/8',
  'https://services.arcgis.com/cJ9YHowT8TU7DUyn/arcgis/rest/services/Water_System_Boundaries/FeatureServer/0',
  'https://services.arcgis.com/jsIt88o09Q0r1j8h/arcgis/rest/services/Current_Parcels/FeatureServer/0',
  'https://services.arcgis.com/qnjIrwR8z5Izc0ij/arcgis/rest/services/Montana_Cadastral_Framework/FeatureServer/1',
  'https://services.arcgis.com/su8ic9KbA7PYVxPS/arcgis/rest/services/Harris_County_Parcels/FeatureServer/1',
  'https://services.arcgis.com/v01gqwM5QqNysAAi/arcgis/rest/services/PADUS_Protection_Status_by_GAP_Status_Code/FeatureServer/0',
  'https://services.arcgis.com/xOi1kZaI0eWDREZv/arcgis/rest/services/NTAD_North_American_Rail_Network_Lines/FeatureServer/0',
  'https://services.nconemap.gov/secure/rest/services/NC1Map_Parcels/MapServer/1',
  'https://services.wvgis.wvu.edu/arcgis/rest/services/Planning_Cadastre/WV_Parcels/MapServer/0',
  'https://services1.arcgis.com/2AGLxyiJoNiVHKwq/arcgis/rest/services/Parcels/FeatureServer/0',
  'https://services1.arcgis.com/7HDiw78fcUiM2BWn/arcgis/rest/services/AK_Parcels/FeatureServer/0',
  'https://services1.arcgis.com/99lidPhWCzftIe9K/arcgis/rest/services/UtahStatewideParcels/FeatureServer/0',
  'https://services1.arcgis.com/BkFxaEFNwHqX3tAw/arcgis/rest/services/FS_VCGI_OPENDATA_Cadastral_VTPARCELS_poly_standardized_parcels_SP_v1/FeatureServer/0',
  'https://services1.arcgis.com/CNPdEkvnGl65jCX8/arcgis/rest/services/Public_Idaho_Parcels_/FeatureServer/7',
  'https://services1.arcgis.com/GOcSXpzwBHyk2nog/arcgis/rest/services/NDGISHUB_Parcels/FeatureServer/0',
  'https://services1.arcgis.com/PRoAPGnMSUqvTrzq/arcgis/rest/services/Tax_Parcel_view/FeatureServer/0',
  'https://services1.arcgis.com/RbMX0mRVOFNTdLzd/arcgis/rest/services/Maine_Parcels_Organized_Towns/FeatureServer/10',
  'https://services1.arcgis.com/Xff0bbfp6vwIWmlU/arcgis/rest/services/WCAD_Tax_Parcels/FeatureServer/0',
  'https://services1.arcgis.com/YuVBSS7Y1of2Qud1/arcgis/rest/services/Tennessee_Property_Boundaries_Public_Use/FeatureServer/0',
  'https://services1.arcgis.com/hGdibHYSPO59RG1h/arcgis/rest/services/Massachusetts_Property_Tax_Parcels/FeatureServer/0',
  'https://services2.arcgis.com/0NjdXxmJp53hZWPd/arcgis/rest/services/ParcelDataService_2_view/FeatureServer/0',
  'https://services2.arcgis.com/IxVN2oUE9EYLSnPE/arcgis/rest/services/Tax_Parcels_2025/FeatureServer/0',
  'https://services2.arcgis.com/MlJ0G8iWUyC7jAmu/arcgis/rest/services/OhioStatewidePacels_full_view/FeatureServer/0',
  'https://services2.arcgis.com/XVOqAjTOJ5P6ngMu/arcgis/rest/services/Parcels_Composite_NJ_WM/FeatureServer/0',
  'https://services2.arcgis.com/rwnOSbfKSwyTBcwN/arcgis/rest/services/CRMHostedLayers/FeatureServer/13',
  'https://services2.arcgis.com/uXyoacYrZTPTKD3R/arcgis/rest/services/CCAD_Parcel_Feature_Set/FeatureServer/4',
  'https://services3.arcgis.com/3FL1kr7L4LvwA2Kb/arcgis/rest/services/Connecticut_CAMA_and_Parcel_Layer/FeatureServer/0',
  'https://services3.arcgis.com/9GbPfrQRyZbRsXU4/arcgis/rest/services/Basemap_Layer/FeatureServer/113',
  'https://services3.arcgis.com/HESxeTbDliKKvec2/arcgis/rest/services/OpenData_ParcelPolygons/FeatureServer/0',
  'https://services3.arcgis.com/kd9gaiUExYqUbnoq/arcgis/rest/services/Iowa_Parcels_2017/FeatureServer/0',
  'https://services3.arcgis.com/n6uYoouQZW75n5WI/arcgis/rest/services/Wisconsin_Statewide_Parcels_DB/FeatureServer/0',
  'https://services6.arcgis.com/EbVsqZ18sv1kVJ3k/arcgis/rest/services/NYS_Tax_Parcels_Public/FeatureServer/1',
  'https://services7.arcgis.com/JMIoqakAkedEx0oU/arcgis/rest/services/DAC_Parcels/FeatureServer/0',
  'https://services8.arcgis.com/HND1NcQt6vgOGn1z/arcgis/rest/services/MCRC_Public_Parcels/FeatureServer/0',
  'https://services9.arcgis.com/Gh9awoU677aKree0/arcgis/rest/services/Florida_Statewide_Cadastral/FeatureServer/0',
  'https://services9.arcgis.com/RHvpFAMq1mKnKjvP/arcgis/rest/services/Wildfire_Hazard_Potential_2024_USGS_view/FeatureServer/0',
  'https://socogis.sonomacounty.ca.gov/map/rest/services/AGCOMMPublic/Sonoma_County_Parcels/FeatureServer/0',
  'https://taxmaps.traviscountytx.gov/arcgis/rest/services/Parcels/FeatureServer/0',
  'https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/Transportation/MapServer',
  'https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/PUMA_TAD_TAZ_UGA_ZCTA/MapServer/1',
  'https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/State_County/MapServer/1',
  'https://utility.arcgis.com/usrsvcs/servers/1627519e8d3f42bcb55532d48e9a61e5/rest/services/OpenParcels/plan_parcels_open/MapServer/0',
  'https://vginmaps.vdem.virginia.gov/arcgis/rest/services/VA_Base_Layers/VA_Parcels/FeatureServer/0',
].map(normalizeService))

const FORT_BEND_SERVICE = normalizeService(
  'https://gisweb.fbcad.org/arcgis/rest/services/Hosted/FBCAD_Public_Data/FeatureServer/0',
)
const FORT_BEND_SAFE_FIELDS = new Set([
  'propnumber', 'uid', 'quickrefid', 'totalvalue', 'landvalue', 'impvalue', 'situs',
  'legal', 'yearbuilt', 'totsqftlvg', 'landsizeft', 'landsizeac', 'land_state_code',
].map((value) => value.toLowerCase()))
const ARCGIS_QUERY_PARAMETERS = new Set([
  'f', 'where', 'geometry', 'geometrytype', 'insr', 'outsr', 'spatialrel',
  'returngeometry', 'outfields', 'objectids', 'resultrecordcount', 'resultoffset',
  'orderbyfields', 'returnidsonly', 'returncountonly', 'returnz', 'returnm',
  'geometryprecision', 'maxallowableoffset', 'quantizationparameters',
  'returndomainnames', 'distance', 'units',
])
const ARCGIS_IDENTIFY_PARAMETERS = new Set([
  'f', 'geometry', 'geometrytype', 'sr', 'layers', 'tolerance', 'mapextent',
  'imageDisplay', 'returngeometry', 'returnfieldname', 'returnunformattedvalues',
].map((value) => value.toLowerCase()))
const PROHIBITED_FIELD = /(?:^|[^a-z])(?:owner(?:ship|name|address)?|mail(?:ing)?|taxpayer|assessee|grantee|care.?of|recipient|contact)/i

function normalizeService(raw) {
  const url = new URL(raw)
  return `${url.hostname.toLowerCase()}${url.pathname.replace(/\/$/, '').toLowerCase()}`
}

function normalizedTarget(rawUrl) {
  if (!rawUrl || rawUrl.length > 4_096) throw new Error('invalid-target')
  const target = new URL(rawUrl)
  if (target.protocol !== 'https:' || target.username || target.password || target.port || target.hash) {
    throw new Error('invalid-target')
  }
  // Every reviewed provider path is plain ASCII. Reject encoded separators,
  // dot segments, and alternate spellings rather than trying to normalize an
  // attacker-controlled path into the allow-list.
  if (/%|\\|\/\//.test(target.pathname)) throw new Error('invalid-target')
  const segments = target.pathname.split('/')
  if (segments.some((segment) => segment === '.' || segment === '..')) throw new Error('invalid-target')
  target.pathname = target.pathname.replace(/\/$/, '') || '/'
  return target
}

function isReadOnlyArcGisRoute(target) {
  const route = `${target.hostname.toLowerCase()}${target.pathname.toLowerCase()}`
  for (const service of READ_ONLY_ARCGIS_SERVICES) {
    if (route === service || route === `${service}/query` || route === `${service}/identify`) return true
    // Three reviewed map services choose a numeric layer dynamically. The
    // operation remains constrained to read-only query on that exact service.
    if (route.startsWith(`${service}/`) && /^\d+\/query$/.test(route.slice(service.length + 1))) return true
  }
  return false
}

function validateArcGisParameters(target) {
  const lowerPath = target.pathname.toLowerCase()
  const operation = lowerPath.endsWith('/query') ? 'query'
    : lowerPath.endsWith('/identify') ? 'identify' : 'metadata'
  const allowed = operation === 'query' ? ARCGIS_QUERY_PARAMETERS
    : operation === 'identify' ? ARCGIS_IDENTIFY_PARAMETERS : new Set(['f'])
  const seen = new Set()
  const values = new Map()
  for (const [rawKey, value] of target.searchParams) {
    const key = rawKey.toLowerCase()
    if (seen.has(key) || !allowed.has(key)) throw new Error('invalid-target')
    seen.add(key)
    values.set(key, value)
  }
  const service = `${target.hostname.toLowerCase()}${target.pathname
    .replace(/\/(?:query|identify)$/i, '').replace(/\/$/, '').toLowerCase()}`
  const parcelFields = PARCEL_QUERY_FIELDS[service]
  if (parcelFields && operation === 'identify') throw new Error('invalid-target')
  if (service === FORT_BEND_SERVICE && operation === 'identify') throw new Error('invalid-target')
  if (operation !== 'query') return
  if (service === FORT_BEND_SERVICE || parcelFields) {
    const where = values.get('where')?.replace(/\s+/g, '')
    if (where !== undefined && where !== '1=1') throw new Error('invalid-target')
    if (values.has('orderbyfields')) throw new Error('invalid-target')
    const objectIds = values.get('objectids')
    if (objectIds !== undefined && !/^\d+(?:,\d+)*$/.test(objectIds)) throw new Error('invalid-target')
  }
  const outFields = values.get('outfields')
  if (outFields === undefined) {
    const identifiersOnly = values.get('returnidsonly')?.toLowerCase() === 'true'
    const countOnly = values.get('returncountonly')?.toLowerCase() === 'true'
    if ((service === FORT_BEND_SERVICE || parcelFields) && !identifiersOnly && !countOnly) {
      throw new Error('invalid-target')
    }
    return
  }
  const fields = outFields.split(',').map((value) => value.trim()).filter(Boolean)
  if (!fields.length || fields.some((field) => field === '*' || PROHIBITED_FIELD.test(field))) {
    throw new Error('invalid-target')
  }
  if (service === FORT_BEND_SERVICE && fields.some((field) => !FORT_BEND_SAFE_FIELDS.has(field.toLowerCase()))) {
    throw new Error('invalid-target')
  }
  if (parcelFields) {
    const approved = new Set(parcelFields)
    if (fields.some((field) => !approved.has(field.toLowerCase()))) throw new Error('invalid-target')
  }
}

function isReadOnlyDirectRoute(target) {
  const host = target.hostname.toLowerCase()
  const path = target.pathname
  if (host === 'epqs.nationalmap.gov' && path === '/v1/json') return true
  if (host === 'geocoding.geo.census.gov' && path === '/geocoder/geographies/coordinates') return true
  if (host === 'api.census.gov' && /^\/data\/\d{4}\/(?:acs\/acs5|cb\/bps)$/.test(path)) return true
  if (host === 'nominatim.openstreetmap.org' && path === '/search') {
    const allowed = new Set(['q', 'format', 'limit', 'countrycodes', 'viewbox', 'bounded', 'addressdetails'])
    const seen = new Set()
    const values = new Map()
    for (const [rawKey, value] of target.searchParams) {
      const key = rawKey.toLowerCase()
      if (!allowed.has(key) || seen.has(key)) throw new Error('invalid-target')
      seen.add(key)
      values.set(key, value)
    }
    const query = values.get('q')
    const limit = Number(values.get('limit'))
    const viewbox = values.get('viewbox')
    if (
      !query || query.length > 200 || /[\u0000-\u001f]/.test(query) ||
      values.get('format') !== 'jsonv2' || !Number.isInteger(limit) || limit < 1 || limit > 8 ||
      values.get('countrycodes') !== 'us' || !['0', '1'].includes(values.get('bounded')) ||
      values.get('addressdetails') !== '1' ||
      (viewbox !== undefined && !/^-?\d+(?:\.\d+)?,-?\d+(?:\.\d+)?,-?\d+(?:\.\d+)?,-?\d+(?:\.\d+)?$/.test(viewbox))
    ) throw new Error('invalid-target')
    return true
  }
  return false
}

/** Validate and return an approved target for the requested HTTP method. */
export function approvedProviderTarget(rawUrl, method = 'GET') {
  const normalizedMethod = String(method).toUpperCase()
  const target = normalizedTarget(rawUrl)
  if (normalizedMethod === 'POST') {
    if (
      target.hostname.toLowerCase() === 'sdmdataaccess.nrcs.usda.gov' &&
      target.pathname === '/Tabular/post.rest' &&
      !target.search
    ) return target
    throw new Error('invalid-target')
  }
  if (normalizedMethod !== 'GET') throw new Error('invalid-target')
  if (isReadOnlyArcGisRoute(target)) {
    validateArcGisParameters(target)
    return target
  }
  if (isReadOnlyDirectRoute(target)) return target
  throw new Error('invalid-target')
}

export const providerPolicyTesting = Object.freeze({
  serviceCount: READ_ONLY_ARCGIS_SERVICES.size,
  parcelServiceCount: Object.keys(PARCEL_QUERY_FIELDS).length,
})
