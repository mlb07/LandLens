import type { Feature, MultiPolygon, Polygon } from 'geojson'
import { externalRequest } from './externalRequest'
import { findStateForPoint, getStateFeature, stateDefinitions } from './states'
import type { Coordinates } from '../types/site'

const ZCTA_QUERY_URL = 'https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/PUMA_TAD_TAZ_UGA_ZCTA/MapServer/1/query'
const COUNTY_QUERY_URL = 'https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/State_County/MapServer/1/query'

interface CensusFeatureCollection {
  type?: string
  features?: Array<{
    type?: string
    properties?: Record<string, unknown>
    geometry?: Polygon | MultiPolygon | null
  }>
  error?: { message?: string }
}

export interface CountyExplorationArea {
  kind: 'county' | 'territory'
  zipCode: string
  countyName: string
  countyFips: string
  stateCode: string
  stateName: string
  center: Coordinates
  boundary: Feature<Polygon | MultiPolygon>
  source: 'U.S. Census Bureau TIGERweb'
}

export class ZipAreaUnavailableError extends Error {
  constructor(message: string) {
    super(message)
    this.name = 'ZipAreaUnavailableError'
  }
}

export function exactZipCode(query: string): string | undefined {
  return query.trim().match(/^(\d{5})(?:-\d{4})?$/)?.[1]
}

function finiteCoordinate(value: unknown, minimum: number, maximum: number): number | undefined {
  const parsed = typeof value === 'string' || typeof value === 'number' ? Number(value) : Number.NaN
  return Number.isFinite(parsed) && parsed >= minimum && parsed <= maximum ? parsed : undefined
}

function validBoundary(geometry: unknown): geometry is Polygon | MultiPolygon {
  if (!geometry || typeof geometry !== 'object') return false
  const candidate = geometry as { type?: unknown; coordinates?: unknown }
  return (candidate.type === 'Polygon' || candidate.type === 'MultiPolygon') && Array.isArray(candidate.coordinates)
}

function territoryForZip(zipCode: string) {
  const code = zipCode === '96799'
    ? 'AS'
    : /^9695[0-2]$/.test(zipCode)
      ? 'MP'
      : /^969(?:1\d|2\d|3[0-2])$/.test(zipCode)
        ? 'GU'
        : /^008\d{2}$/.test(zipCode)
          ? 'VI'
          : /^(?:006|007|009)\d{2}$/.test(zipCode)
            ? 'PR'
            : undefined
  return code ? stateDefinitions.find((candidate) => candidate.code === code) : undefined
}

async function getFeatureCollection(url: URL, signal?: AbortSignal): Promise<CensusFeatureCollection> {
  const response = await externalRequest(url.toString(), { signal })
  if (!response.ok) throw new ZipAreaUnavailableError('The free Census boundary service is temporarily unavailable.')
  const data = await response.json() as CensusFeatureCollection
  if (data.error) throw new ZipAreaUnavailableError(data.error.message || 'The Census boundary request was rejected.')
  return data
}

export async function fetchCountyAreaForPoint(
  zipCode: string,
  center: Coordinates,
  signal?: AbortSignal,
): Promise<CountyExplorationArea> {
  if (!/^\d{5}$/.test(zipCode)) throw new ZipAreaUnavailableError('Enter a five-digit ZIP code.')
  if (!Number.isFinite(center.lat) || !Number.isFinite(center.lng)) {
    throw new ZipAreaUnavailableError('The ZIP location was not valid.')
  }

  const params = new URLSearchParams({
    geometry: `${center.lng},${center.lat}`,
    geometryType: 'esriGeometryPoint',
    inSR: '4326',
    spatialRel: 'esriSpatialRelIntersects',
    outFields: 'GEOID,STATE,COUNTY,NAME,BASENAME',
    returnGeometry: 'true',
    outSR: '4326',
    geometryPrecision: '5',
    maxAllowableOffset: '0.0005',
    f: 'geojson',
  })
  const data = await getFeatureCollection(new URL(`${COUNTY_QUERY_URL}?${params}`), signal)
  const feature = data.features?.[0]
  const properties = feature?.properties
  const stateFips = typeof properties?.STATE === 'string' ? properties.STATE : ''
  const countyFips = typeof properties?.GEOID === 'string' ? properties.GEOID : ''
  const countyName = typeof properties?.NAME === 'string' ? properties.NAME.trim() : ''
  const state = stateDefinitions.find((candidate) => candidate.fips === stateFips)
  if (!feature || !validBoundary(feature.geometry) || !state || !/^\d{5}$/.test(countyFips) || !countyName) {
    // Some island ZIP-area centroids fall in surrounding water after Census
    // generalization. Territory ZIP prefixes are unambiguous once a real ZCTA
    // has already been found, so use them before point-in-polygon fallback.
    const territory = territoryForZip(zipCode) ?? findStateForPoint(center)
    if (!territory || !['AS', 'GU', 'MP', 'PR', 'VI'].includes(territory.code)) {
      throw new ZipAreaUnavailableError('No current U.S. county or territory boundary was found for that ZIP location.')
    }
    return {
      kind: 'territory',
      zipCode,
      countyName: territory.name,
      countyFips: territory.fips,
      stateCode: territory.code,
      stateName: territory.name,
      center,
      boundary: getStateFeature(territory.code),
      source: 'U.S. Census Bureau TIGERweb',
    }
  }

  return {
    kind: 'county',
    zipCode,
    countyName,
    countyFips,
    stateCode: state.code,
    stateName: state.name,
    center,
    boundary: {
      type: 'Feature',
      properties: { countyName, countyFips, zipCode },
      geometry: feature.geometry,
    },
    source: 'U.S. Census Bureau TIGERweb',
  }
}

export async function fetchZipCountyArea(zipCode: string, signal?: AbortSignal): Promise<CountyExplorationArea> {
  if (!/^\d{5}$/.test(zipCode)) throw new ZipAreaUnavailableError('Enter a five-digit ZIP code.')
  const params = new URLSearchParams({
    where: `GEOID='${zipCode}'`,
    outFields: 'GEOID,NAME,CENTLAT,CENTLON',
    returnGeometry: 'false',
    f: 'geojson',
  })
  const data = await getFeatureCollection(new URL(`${ZCTA_QUERY_URL}?${params}`), signal)
  const properties = data.features?.[0]?.properties
  const lat = finiteCoordinate(properties?.CENTLAT, -90, 90)
  const lng = finiteCoordinate(properties?.CENTLON, -180, 180)
  if (lat === undefined || lng === undefined) {
    throw new ZipAreaUnavailableError(
      `ZIP ${zipCode} does not have a Census land area. Search an address inside it to open the correct county.`,
    )
  }
  return fetchCountyAreaForPoint(zipCode, { lat, lng }, signal)
}
