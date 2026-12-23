import { useEffect, useMemo, useRef, useState } from 'react'
import { Layers, LoaderCircle, LocateFixed, MapPin, ScanLine, Search, X } from 'lucide-react'
import L from 'leaflet'
import { GeoJSON, MapContainer, Marker, TileLayer, Tooltip, useMap, useMapEvents } from 'react-leaflet'
import { externalRequest } from '../data/externalRequest'
import { findStateForPoint, getStateDefinition, getStateFeature, isPointInState } from '../data/states'
import { exactZipCode, fetchCountyAreaForPoint, fetchZipCountyArea, type CountyExplorationArea } from '../data/zipAreaProvider'
import type { Coordinates, ParcelSelection, ParcelSnapshot } from '../types/site'
import type { ParcelOverlayData } from '../data/parcelOverlayProvider'

const markerIcon = L.divIcon({
  className: 'landlens-marker-wrap',
  html: '<div class="landlens-marker"><span></span></div>',
  iconSize: [38, 46], iconAnchor: [19, 43],
})

interface SearchResult {
  display_name: string
  lat: string
  lon: string
  type?: string
  addresstype?: string
  address?: { postcode?: string }
}

type SelectLocation = (coordinates: Coordinates, stateCode: string) => void
type ScreeningLayer = 'parcel' | 'buildable' | 'floodway' | 'sfha' | 'wetlands' | 'habitat'

// Convert per-feature polygon rings (number[][][][] — array of multi-ring
// polygons) to a GeoJSON FeatureCollection for Leaflet rendering.
function multiRingsToGeoJSON(rings: number[][][][] | undefined): GeoJSON.FeatureCollection | null {
  if (!rings || !rings.length) return null
  const features: GeoJSON.Feature[] = rings.map((polygon) => ({
    type: 'Feature' as const,
    properties: {},
    geometry: { type: 'Polygon' as const, coordinates: polygon },
  }))
  return { type: 'FeatureCollection', features }
}

// Convert flat single-ring array (number[][][] — array of single rings) to
// a GeoJSON FeatureCollection.
function flatRingsToGeoJSON(rings: number[][][] | undefined): GeoJSON.FeatureCollection | null {
  if (!rings || !rings.length) return null
  const features: GeoJSON.Feature[] = rings.map((ring) => ({
    type: 'Feature' as const,
    properties: {},
    geometry: { type: 'Polygon' as const, coordinates: [ring] },
  }))
  return { type: 'FeatureCollection', features }
}

function MapEvents({ onSelect }: { onSelect: SelectLocation }) {
  useMapEvents({
    click(event) {
      const point = { lat: event.latlng.lat, lng: event.latlng.lng }
      const state = findStateForPoint(point)
      if (state) onSelect(point, state.code)
    },
  })
  return null
}

function StateViewport({ stateCode }: { stateCode: string }) {
  const map = useMap()
  const state = getStateDefinition(stateCode)

  useEffect(() => {
    if (stateCode === 'AK') {
      map.setView([63.5, -152], 4, { animate: false })
      return
    }
    const bounds = L.geoJSON(getStateFeature(stateCode)).getBounds()
    map.fitBounds(bounds, { padding: [34, 34], maxZoom: state.maxFitZoom ?? 7, animate: false })
  }, [map, state.maxFitZoom, stateCode])

  return null
}

function AreaViewport({ area }: { area?: CountyExplorationArea | null }) {
  const map = useMap()

  useEffect(() => {
    if (!area) return
    const bounds = L.geoJSON(area.boundary).getBounds()
    if (bounds.isValid()) map.fitBounds(bounds, { padding: [42, 42], maxZoom: 10, animate: false })
  }, [area, map])

  return null
}

function MapReliability() {
  const map = useMap()

  useEffect(() => {
    const container = map.getContainer()
    let animationFrame = 0
    const refreshSize = () => {
      window.cancelAnimationFrame(animationFrame)
      animationFrame = window.requestAnimationFrame(() => map.invalidateSize({ pan: false }))
    }

    const observer = new ResizeObserver(refreshSize)
    observer.observe(container)
    window.addEventListener('resize', refreshSize)
    refreshSize()

    return () => {
      observer.disconnect()
      window.removeEventListener('resize', refreshSize)
      window.cancelAnimationFrame(animationFrame)
    }
  }, [map])

  return null
}

function ParcelViewport({ parcel }: { parcel?: ParcelSelection }) {
  const map = useMap()

  useEffect(() => {
    if (parcel?.status !== 'found' || !parcel.boundary) return
    const feature = { type: 'Feature' as const, properties: {}, geometry: parcel.boundary }
    const bounds = L.geoJSON(feature).getBounds()
    if (bounds.isValid()) map.fitBounds(bounds, { padding: [65, 65], maxZoom: 17, animate: false })
  }, [map, parcel])

  return null
}

export function MapExplorer({ stateCode, coordinates, selected, explorationArea, parcel, assembledParcels = [], parcelLoading, overlays, onSelect, onExploreArea, onLocationLabel }: {
  stateCode: string
  coordinates: Coordinates
  selected: boolean
  explorationArea?: CountyExplorationArea | null
  parcel?: ParcelSelection
  assembledParcels?: ParcelSnapshot[]
  parcelLoading: boolean
  overlays?: ParcelOverlayData | null
  onSelect: SelectLocation
  onExploreArea: (area: CountyExplorationArea) => void
  onLocationLabel: (label: string) => void
}) {
  const [query, setQuery] = useState(() => explorationArea?.zipCode ?? '')
  const [results, setResults] = useState<SearchResult[]>([])
  const [searching, setSearching] = useState(false)
  const [error, setError] = useState('')
  const [layer, setLayer] = useState<'street' | 'terrain'>('street')
  const [visibleLayers, setVisibleLayers] = useState<Record<ScreeningLayer, boolean>>({
    parcel: true, buildable: true, floodway: true, sfha: true, wetlands: true, habitat: true,
  })
  const mapRef = useRef<L.Map | null>(null)
  const state = getStateDefinition(stateCode)

  const parcelFeature = parcel?.status === 'found' && parcel.boundary
    ? { type: 'Feature' as const, properties: {}, geometry: parcel.boundary }
    : null
  const assemblyFeatures: GeoJSON.FeatureCollection = {
    type: 'FeatureCollection',
    features: assembledParcels.flatMap((item, order) => item.boundary ? [{
      type: 'Feature' as const,
      properties: { parcelId: item.id, order },
      geometry: item.boundary,
    } as GeoJSON.Feature] : []),
  }

  // Memoize overlay GeoJSON data so react-leaflet doesn't re-render layers
  // on every state tick. The data only changes when the overlay fetch
  // completes with new polygon rings.
  const floodwayGeo = useMemo(() => multiRingsToGeoJSON(overlays?.floodplain.value?.floodwayPolygons), [overlays?.floodplain.value?.floodwayPolygons])
  const sfhaGeo = useMemo(() => multiRingsToGeoJSON(overlays?.floodplain.value?.sfhaPolygons), [overlays?.floodplain.value?.sfhaPolygons])
  const wetlandsGeo = useMemo(() => multiRingsToGeoJSON(overlays?.wetlands.value?.polygons), [overlays?.wetlands.value?.polygons])
  const habitatGeo = useMemo(() => flatRingsToGeoJSON(overlays?.species.value?.polygons), [overlays?.species.value?.polygons])
  const buildableGeo = useMemo(() => {
    const geometry = overlays?.buildableEnvelope.value?.geometry
    return geometry ? { type: 'Feature' as const, properties: {}, geometry } : null
  }, [overlays?.buildableEnvelope.value?.geometry])
  const screeningLayers: Array<{ id: ScreeningLayer; label: string; present: boolean }> = [
    { id: 'parcel', label: assembledParcels.length ? `Parcels (${assembledParcels.length})` : 'Parcel', present: Boolean(parcelFeature || assemblyFeatures.features.length) },
    { id: 'buildable', label: 'Screened net area', present: Boolean(buildableGeo) },
    { id: 'floodway', label: 'Floodway', present: Boolean(floodwayGeo) },
    { id: 'sfha', label: 'Flood hazard', present: Boolean(sfhaGeo) },
    { id: 'wetlands', label: 'Wetlands', present: Boolean(wetlandsGeo) },
    { id: 'habitat', label: 'Critical habitat', present: Boolean(habitatGeo) },
  ]
  const activeScreeningLayers = screeningLayers.filter((item) => item.present)

  const parcelStatusLabel = parcelLoading
    ? 'Finding parcel…'
    : parcel?.status === 'found'
      ? 'Public parcel outline found'
      : parcel?.status === 'none' && parcel.message.startsWith('No tax parcel')
        ? 'Click inside a parcel—not a street'
        : parcel?.status === 'none'
          ? 'Incomplete parcel record rejected'
          : 'Parcel boundary unavailable here'

  function postalCodeForResult(result: SearchResult): string | undefined {
    if (result.addresstype !== 'postcode' && result.type !== 'postcode') return undefined
    const postalCode = result.address?.postcode ?? result.display_name.match(/(?:^|\D)(\d{5})(?:-\d{4})?(?:\D|$)/)?.[1]
    return postalCode && /^\d{5}$/.test(postalCode) ? postalCode : undefined
  }

  function finishAreaSearch(area: CountyExplorationArea) {
    onExploreArea(area)
    setQuery(area.zipCode)
    setResults([])
    setError('')
  }

  async function openZipArea(zipCode: string, fallbackPoint?: Coordinates) {
    const area = fallbackPoint
      ? await fetchCountyAreaForPoint(zipCode, fallbackPoint)
      : await fetchZipCountyArea(zipCode)
    finishAreaSearch(area)
  }

  async function searchLocation(event: React.FormEvent) {
    event.preventDefault()
    const trimmedQuery = query.trim()
    if (!trimmedQuery) return
    setSearching(true)
    setError('')
    try {
      const zipCode = exactZipCode(trimmedQuery)
      if (zipCode) {
        try {
          await openZipArea(zipCode)
          return
        } catch {
          // Some USPS ZIPs (PO boxes, organizations, and military routes) do
          // not have a Census ZCTA. Continue to the postal-place search so a
          // returned point can still open its containing county.
        }
      }
      const bounds = L.geoJSON(getStateFeature(stateCode)).getBounds()
      const params = new URLSearchParams({
        q: zipCode ? zipCode : `${trimmedQuery}, ${state.name}`, format: 'jsonv2', limit: '8', countrycodes: 'us',
        viewbox: `${bounds.getWest()},${bounds.getNorth()},${bounds.getEast()},${bounds.getSouth()}`,
        bounded: zipCode ? '0' : '1', addressdetails: '1',
      })
      const response = await externalRequest(`https://nominatim.openstreetmap.org/search?${params}`, { headers: { 'Accept-Language': 'en' } })
      if (!response.ok) throw new Error('Search service unavailable')
      const data = await response.json() as SearchResult[]
      const inState = (zipCode ? data : data.filter((result) => isPointInState({ lat: Number(result.lat), lng: Number(result.lon) }, stateCode))).slice(0, 5)
      setResults(inState)
      if (!inState.length) {
        setError(zipCode
          ? `ZIP ${zipCode} has no mappable land area. Search a street address inside it instead.`
          : `No ${state.name} locations found. Try a city, address, or ZIP code.`)
      }
    } catch {
      setError('Location search is unavailable. You can still click the map.')
    } finally {
      setSearching(false)
    }
  }

  async function chooseResult(result: SearchResult) {
    const point = { lat: Number(result.lat), lng: Number(result.lon) }
    const postalCode = postalCodeForResult(result)
    if (postalCode) {
      setSearching(true)
      setError('')
      try {
        await openZipArea(postalCode, point)
      } catch (reason) {
        setError(reason instanceof Error ? reason.message : 'That ZIP could not be opened as a county area.')
      } finally {
        setSearching(false)
      }
      return
    }
    onSelect(point, stateCode)
    onLocationLabel(result.display_name.replace(', United States', ''))
    setQuery(result.display_name.split(',').slice(0, 3).join(','))
    setResults([])
    mapRef.current?.flyTo([point.lat, point.lng], Math.max(mapRef.current.getZoom(), 12), { duration: 0.8 })
  }

  return (
    <section className="map-shell" aria-label={`${state.name} map explorer`}>
      <div className="map-search-panel">
        <form className="map-search" onSubmit={searchLocation}>
          <Search size={18} aria-hidden="true" />
          <input value={query} onChange={(event) => setQuery(event.target.value)} placeholder={`Search ${state.name} address, city, or ZIP`} aria-label={`Search ${state.name} location`} />
          {query && <button type="button" className="icon-button" onClick={() => { setQuery(''); setResults([]) }} aria-label="Clear search"><X size={16} /></button>}
          <button className="search-submit" disabled={searching} type="submit">
            {searching ? <LoaderCircle className="spin" size={17} /> : 'Search'}
          </button>
        </form>
        {(results.length > 0 || error) && (
          <div className="search-results">
            {error && <p className="search-error">{error}</p>}
            {results.map((result) => (
              <button type="button" key={`${result.lat}-${result.lon}`} onClick={() => void chooseResult(result)}>
                <MapPin size={16} /><span>{result.display_name}</span>
              </button>
            ))}
            <small>Search results © OpenStreetMap contributors</small>
          </div>
        )}
      </div>
      <div className="map-layer-control">
        <button type="button" aria-label={`Switch basemap to ${layer === 'street' ? 'terrain' : 'streets'}`} onClick={() => setLayer(layer === 'street' ? 'terrain' : 'street')}>
          <Layers size={17} /><span><small>Basemap</small>{layer === 'street' ? 'Terrain' : 'Streets'}</span>
        </button>
      </div>
      {selected && <div className={`parcel-map-status ${parcelLoading ? 'loading' : parcel?.status || 'unsupported'}`} title={parcel?.provenance?.source}><ScanLine size={14} />{parcelStatusLabel}</div>}
      {explorationArea && !selected && (
        <div className="area-map-status" title={explorationArea.source}>
          <MapPin size={15} />
          <span><strong>{explorationArea.countyName}</strong>ZIP {explorationArea.zipCode} · {explorationArea.kind} outlined</span>
        </div>
      )}
      {activeScreeningLayers.length > 0 && (
        <div className="map-overlay-legend" aria-label="Screening map layers">
          <strong>Screening layers</strong>
          <div>
            {activeScreeningLayers.map((item) => (
              <button
                type="button"
                key={item.id}
                className={visibleLayers[item.id] ? 'active' : ''}
                aria-pressed={visibleLayers[item.id]}
                onClick={() => setVisibleLayers((current) => ({ ...current, [item.id]: !current[item.id] }))}
              >
                <i className={item.id} />{item.label}
              </button>
            ))}
          </div>
        </div>
      )}
      <div className="map-instruction"><LocateFixed size={15} /> {explorationArea && !selected ? 'Area outlined · zoom in and click a parcel' : 'Pan to explore · click land to select and screen'}</div>
      <MapContainer ref={mapRef} center={[coordinates.lat, coordinates.lng]} zoom={6} minZoom={3} className="main-map" zoomControl worldCopyJump>
        {layer === 'street' ? (
          <TileLayer attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> · State boundaries: U.S. Census Bureau' url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png" />
        ) : (
          <TileLayer attribution='Map data &copy; OpenStreetMap contributors, SRTM | Map style &copy; OpenTopoMap · State boundaries: U.S. Census Bureau' url="https://{s}.tile.opentopomap.org/{z}/{x}/{y}.png" />
        )}
        <GeoJSON key={stateCode} data={getStateFeature(stateCode)} style={{ color: '#176b4b', weight: 1.5, opacity: 0.7, fillColor: '#7caf95', fillOpacity: 0.05, dashArray: '5 5' }} interactive={false} />
        {explorationArea && <GeoJSON key={`${explorationArea.countyFips}-${explorationArea.zipCode}`} data={explorationArea.boundary} style={{ color: '#d89b2b', weight: 4, opacity: 0.95, fillColor: '#e6b054', fillOpacity: 0.09, dashArray: '9 6' }} interactive={false} />}
        {assemblyFeatures.features.length > 0 && visibleLayers.parcel && <GeoJSON key={`assembly-${assembledParcels.map((item) => item.id).join('-')}`} data={assemblyFeatures} style={{ color: '#087f5b', weight: 3, opacity: 0.95, fillColor: '#20c997', fillOpacity: 0.18 }} interactive={false} />}
        {parcelFeature && visibleLayers.parcel && <GeoJSON key={parcel?.id || `${coordinates.lat}-${coordinates.lng}`} data={parcelFeature} style={{ color: '#d86b16', weight: 4, opacity: 1, fillColor: '#f59f45', fillOpacity: 0.22 }} interactive={false} />}
        {buildableGeo && visibleLayers.buildable && <GeoJSON key="buildable-envelope" data={buildableGeo} style={{ color: '#008b9a', weight: 1.2, opacity: 0.8, fillColor: '#49d6e7', fillOpacity: 0.34 }} interactive={false} />}
        {/* Constraint polygon overlays — FEMA floodway (red), SFHA (blue), NWI wetlands (green), USFWS critical habitat (purple) */}
        {floodwayGeo && visibleLayers.floodway && <GeoJSON key="floodway" data={floodwayGeo} style={{ color: '#c92a2a', weight: 2, opacity: 0.9, fillColor: '#c92a2a', fillOpacity: 0.35 }} interactive={false} />}
        {sfhaGeo && visibleLayers.sfha && <GeoJSON key="sfha" data={sfhaGeo} style={{ color: '#1971c2', weight: 1, opacity: 0.7, fillColor: '#1971c2', fillOpacity: 0.15 }} interactive={false} />}
        {wetlandsGeo && visibleLayers.wetlands && <GeoJSON key="wetlands" data={wetlandsGeo} style={{ color: '#2f9e44', weight: 1, opacity: 0.7, fillColor: '#2f9e44', fillOpacity: 0.3 }} interactive={false} />}
        {habitatGeo && visibleLayers.habitat && <GeoJSON key="habitat" data={habitatGeo} style={{ color: '#9c36b5', weight: 2, opacity: 0.9, fillColor: '#9c36b5', fillOpacity: 0.3 }} interactive={false} />}
        {selected && <Marker position={[coordinates.lat, coordinates.lng]} icon={markerIcon} draggable eventHandlers={{ dragend: (event) => { const point = event.target.getLatLng(); const next = { lat: point.lat, lng: point.lng }; const nextState = findStateForPoint(next); if (nextState) onSelect(next, nextState.code); else event.target.setLatLng(coordinates) } }}>
          <Tooltip permanent direction="top" offset={[0, -38]}>Selected site</Tooltip>
        </Marker>}
        <MapEvents onSelect={onSelect} />
        <StateViewport stateCode={stateCode} />
        <AreaViewport area={explorationArea} />
        <ParcelViewport parcel={parcel} />
        <MapReliability />
      </MapContainer>
    </section>
  )
}
