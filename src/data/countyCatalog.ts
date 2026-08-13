import { externalRequest } from './externalRequest'

export interface CountyOption {
  fips: string
  name: string
}

export const US_STATES = [
  ['AL', 'Alabama', '01'], ['AK', 'Alaska', '02'], ['AZ', 'Arizona', '04'], ['AR', 'Arkansas', '05'],
  ['CA', 'California', '06'], ['CO', 'Colorado', '08'], ['CT', 'Connecticut', '09'], ['DE', 'Delaware', '10'],
  ['DC', 'District of Columbia', '11'], ['FL', 'Florida', '12'], ['GA', 'Georgia', '13'], ['HI', 'Hawaii', '15'],
  ['ID', 'Idaho', '16'], ['IL', 'Illinois', '17'], ['IN', 'Indiana', '18'], ['IA', 'Iowa', '19'],
  ['KS', 'Kansas', '20'], ['KY', 'Kentucky', '21'], ['LA', 'Louisiana', '22'], ['ME', 'Maine', '23'],
  ['MD', 'Maryland', '24'], ['MA', 'Massachusetts', '25'], ['MI', 'Michigan', '26'], ['MN', 'Minnesota', '27'],
  ['MS', 'Mississippi', '28'], ['MO', 'Missouri', '29'], ['MT', 'Montana', '30'], ['NE', 'Nebraska', '31'],
  ['NV', 'Nevada', '32'], ['NH', 'New Hampshire', '33'], ['NJ', 'New Jersey', '34'], ['NM', 'New Mexico', '35'],
  ['NY', 'New York', '36'], ['NC', 'North Carolina', '37'], ['ND', 'North Dakota', '38'], ['OH', 'Ohio', '39'],
  ['OK', 'Oklahoma', '40'], ['OR', 'Oregon', '41'], ['PA', 'Pennsylvania', '42'], ['RI', 'Rhode Island', '44'],
  ['SC', 'South Carolina', '45'], ['SD', 'South Dakota', '46'], ['TN', 'Tennessee', '47'], ['TX', 'Texas', '48'],
  ['UT', 'Utah', '49'], ['VT', 'Vermont', '50'], ['VA', 'Virginia', '51'], ['WA', 'Washington', '53'],
  ['WV', 'West Virginia', '54'], ['WI', 'Wisconsin', '55'], ['WY', 'Wyoming', '56'],
] as const

const STATE_FIPS = new Map<string, string>(US_STATES.map(([code, , fips]) => [code, fips]))
const COUNTY_SERVICE = 'https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/State_County/MapServer/1/query'
const FALLBACK_COUNTIES: Record<string, CountyOption[]> = {
  TX: [
    { fips: '48157', name: 'Fort Bend County' },
    { fips: '48201', name: 'Harris County' },
  ],
}

const cache = new Map<string, CountyOption[]>()

function parseCountyFeatures(value: unknown, stateCode: string): CountyOption[] {
  if (!value || typeof value !== 'object') return []
  const features = (value as { features?: unknown }).features
  if (!Array.isArray(features)) return []
  const stateFips = STATE_FIPS.get(stateCode)
  if (!stateFips) return []
  const counties = features.flatMap((feature): CountyOption[] => {
    if (!feature || typeof feature !== 'object') return []
    const attributes = (feature as { attributes?: unknown }).attributes
    if (!attributes || typeof attributes !== 'object') return []
    const item = attributes as Record<string, unknown>
    const fips = typeof item.GEOID === 'string' ? item.GEOID.trim() : ''
    const name = typeof item.NAME === 'string' ? item.NAME.trim() : ''
    return /^\d{5}$/.test(fips) && fips.startsWith(stateFips) && name ? [{ fips, name }] : []
  })
  return counties.sort((left, right) => left.name.localeCompare(right.name))
}

export async function loadCounties(stateCode: string): Promise<CountyOption[]> {
  const normalizedState = stateCode.trim().toUpperCase()
  const existing = cache.get(normalizedState)
  if (existing) return existing
  const stateFips = STATE_FIPS.get(normalizedState)
  if (!stateFips) return []
  const params = new URLSearchParams({
    where: `STATE='${stateFips}'`,
    outFields: 'GEOID,NAME',
    returnGeometry: 'false',
    orderByFields: 'NAME',
    f: 'json',
  })
  try {
    const response = await externalRequest(`${COUNTY_SERVICE}?${params}`)
    if (!response.ok) throw new Error(`County directory returned ${response.status}`)
    const counties = parseCountyFeatures(await response.json(), normalizedState)
    if (!counties.length) throw new Error('County directory returned no counties')
    cache.set(normalizedState, counties)
    return counties
  } catch {
    const fallback = FALLBACK_COUNTIES[normalizedState] ?? []
    cache.set(normalizedState, fallback)
    return fallback
  }
}

export function knownCountyName(fips: string): string | undefined {
  for (const counties of Object.values(FALLBACK_COUNTIES)) {
    const match = counties.find((county) => county.fips === fips)
    if (match) return match.name
  }
  return undefined
}

export const countyCatalogTesting = { parseCountyFeatures }
