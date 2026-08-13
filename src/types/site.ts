export type TriState = 'yes' | 'no' | 'unknown'
export type IntendedUse = 'residential' | 'commercial' | 'mixed-use' | 'industrial' | 'other'
export type ProposedUseId = string
export type DataStatus = 'official' | 'user' | 'unknown' | 'mock'
export type VerdictTone = 'strong' | 'interesting' | 'research' | 'weak' | 'manual'
export type LegalAccess = 'public-frontage' | 'recorded-easement' | 'none' | 'unknown'
export type WaterPath = 'public-water' | 'private-well' | 'none' | 'unknown'
export type WastewaterPath = 'public-sewer' | 'septic' | 'none' | 'unknown'
export type ElectricService = 'capacity-confirmed' | 'nearby' | 'unavailable' | 'unknown'
export type SiteStage = 'new' | 'shortlist' | 'diligence' | 'hold' | 'reject'

export interface Coordinates {
  lat: number
  lng: number
}

export interface SiteInputs {
  name: string
  acres: string
  location: string
  estimatedPrice: string
  intendedUse: IntendedUse
  proposedUse?: ProposedUseId
  legalAccess?: LegalAccess
  waterPath?: WaterPath
  wastewaterPath?: WastewaterPath
  electricService?: ElectricService
  // Retained for backward compatibility with v1/v2 browser saves and batch
  // files. New UI and hard-gate decisions use the structured fields above.
  roadFrontage: TriState
  utilitiesNearby: TriState
  zoningNotes: string
  notes: string
}

// Fourteen weighted core categories (weights sum to 100). Order matches the
// project scoring framework. Unimplemented categories are shown as
// unavailable or user-supplied and excluded from the weighted calc until a
// real source is wired — never fabricated.
export type ScoreCategory =
  | 'zoning'          // 13  zoning & entitlement fit
  | 'netDevelopable'  // 13  net developable acreage & theoretical yield
  | 'floodplain'      //  8  FEMA floodplain & floodway
  | 'wetlands'        //  7  NWI wetlands, waters & buffers
  | 'slope'           //  6  USGS slope, relief & buildable pad area
  | 'utilities'       // 11  utility availability & likely capacity
  | 'access'          //  8  access, frontage & roadway context
  | 'soils'           //  6  NRCS soils & geotechnical suitability
  | 'stormwater'      //  6  stormwater & outfall feasibility
  | 'easements'       //  4  easements, encumbrances & ROW dedication risk
  | 'contamination'   //  5  environmental contamination & prior use
  | 'species'         //  4  species, critical habitat & historic/cultural
  | 'market'          //  5  market support & absorption context
  | 'hazards'         //  4  regional hazards (wildfire, sea-level rise, radon)

export interface DataProvenanceArtifact {
  role: 'geometry' | 'attributes'
  sourceUrl?: string
  effectiveDate?: string
  checksumSha256: string
  contributedFields: string[]
}

export interface DataProvenance {
  source: string
  sourceUrl: string
  vintage?: string
  coverageNote?: string
  /**
   * Immutable artifacts that contributed to a canonical parcel record. The
   * browser stores only this public, bounded projection of the V2 response;
   * storage locations and unrecognized source fields are never retained.
   */
  artifacts?: DataProvenanceArtifact[]
}

export interface MetricResult {
  category: ScoreCategory
  label: string
  score: number | null
  weight: number
  summary: string
  detail: string
  displayValue: string
  status: DataStatus
  provenance?: DataProvenance
}

export interface NationalContextFinding {
  id: 'drinking-water' | 'wastewater' | 'broadband' | 'protected-lands' | 'rail'
  label: string
  status: 'mapped' | 'not-mapped' | 'reference-only' | 'unavailable'
  summary: string
  detail: string
  provenance?: DataProvenance
  actionUrl?: string
}

// A hard gate is a condition serious enough to send the parcel straight to
// manual diligence regardless of the weighted score. The numeric score is
// still computed for transparency but the verdict becomes "Manual diligence
// required" and the gate reason is shown prominently.
export interface HardGate {
  id: string
  label: string
  reason: string
  triggered: boolean
}

export interface SiteAnalysis {
  // Version of the scoring scale that produced this analysis. Saved sites
  // with an older (or missing) version show as outdated until re-screened.
  scoringVersion?: number
  finalScore: number | null
  rawScore: number | null
  scoredWeight: number
  verdict: string
  verdictTone: VerdictTone
  confidence: number
  confidenceLabel: string
  confidencePenalty: number
  hardGates: HardGate[]
  gatedToManual: boolean
  metrics: Record<ScoreCategory, MetricResult>
  nationalContext?: NationalContextFinding[]
  strengths: string[]
  redFlags: string[]
  unknowns: string[]
  nextSteps: string[]
}

export interface SavedSite {
  id: string
  stage?: SiteStage
  stateCode: string
  coordinates: Coordinates
  inputs: SiteInputs
  analysis: SiteAnalysis
  screeningArea?: ScreeningArea
  // Ordered parcel assembly for V2 sites. `parcel` remains the compatibility
  // mirror of the first item so older clients and integrations keep working.
  parcels?: ParcelSnapshot[]
  parcel?: ParcelSnapshot
  /** Explicit canonical IDs supplied by a trusted V2 site bridge. Never inferred from local IDs. */
  v2Binding?: V2SiteBinding
  /** Last verified complete-site result. This is separate from legacy point/parcel observations. */
  assemblyEnrichment?: V2AssemblyEnrichment
  authority?: JurisdictionAuthority
  jurisdiction?: JurisdictionProfile
  buildableEnvelope?: BuildableEnvelopeSnapshot
  createdAt: string
  updatedAt: string
}

export interface V2SiteBinding {
  workspaceId: string
  siteId: string
  siteVersion: number
  /** Canonical UUIDs confirmed as members at the last successful sync step. */
  connectedParcelIds?: string[]
}

export interface V2AssemblyMetric {
  key?: string
  category?: string
  label?: string
  value?: unknown
  unit?: string | null
  score?: number | null
  status?: string
  source?: string
  effectiveDate?: string | null
  limitation?: string | null
  calculationVersion?: string
  order?: number
}

export interface V2AssemblyEvidence {
  key?: string
  label?: string
  source?: string
  sourceUrl?: string
  effectiveDate?: string | null
  confidence?: number | null
  limitation?: string | null
  evidenceClass?: string
  observedAt?: string
  fresh?: boolean
}

export interface V2AssemblyScoreComponent {
  key?: string
  category?: string
  label?: string
  score?: number | null
  weight?: number | null
  explanation?: string
  metricReferences?: unknown[]
}

export interface V2AssemblyEnrichment {
  jobId: string
  status: 'succeeded'
  siteSnapshotId: string
  /** Canonical site version the enrichment job actually analyzed. */
  siteVersion: number
  /** Backend affirmed this job analyzed the current canonical membership version. */
  isCurrentSiteVersion: true
  /** Backend affirmed all spatial artifacts/evidence match current inputs. */
  isCurrentInputs: true
  /** The only currently supported canonical scoring use. */
  intendedUse: 'residential'
  /** Exact ordered canonical parcel membership analyzed by this result. */
  analyzedParcelIds?: string[]
  receivedAt: string
  summary: {
    parcelCount: number
    grossGisAcres: number | null
    appraisalAcres: number | null
    ownershipCount: number | null
    isContiguous: boolean | null
    uniqueConstraintAcres: number | null
    mappedUnconstrainedAcres: number | null
    dataCompleteness: number
    isFullSiteAnalysis: true
  }
  metrics: V2AssemblyMetric[]
  evidence: V2AssemblyEvidence[]
  score: {
    profileKey: string
    profileVersion: string | number
    overallScore: number | null
    confidence: number
    recommendation: 'advance' | 'hold' | 'reject' | null
    components: V2AssemblyScoreComponent[]
    redFlags: string[]
    openQuestions: string[]
  }
}

export interface BuildableEnvelopeSnapshot {
  geometry: { type: 'MultiPolygon'; coordinates: number[][][][] }
  spatialBuildableAcres: number
  adjustedNetAcres: number
  spatialConstraintFraction: number
  aggregateAdjustmentFraction: number
  buildableCellCount: number
  totalCellCount: number
  resolutionMeters: number
  includedConstraints: string[]
  aggregateAdjustments: string[]
  method: 'shared-grid-union'
  provenance?: DataProvenance
}

export type JurisdictionUseStatus = 'likely-compatible' | 'conditional-review' | 'likely-incompatible' | 'unresolved'

export interface JurisdictionOverlay {
  name: string
  detail?: string
  layerId: number
}

export interface DimensionalStandards {
  district: string
  minimumLotSquareFeet?: number
  minimumLotWidthFeet?: number
  maximumHeightFeet?: number
  frontSetbackFeet?: number
  streetSideSetbackFeet?: number
  interiorSideSetbackFeet?: number
  rearSetbackFeet?: number
  maximumBuildingCoveragePercent?: number
  maximumImperviousCoverPercent?: number
  maximumFloorAreaRatio?: number
  sourceSection: string
  sourceUrl?: string
  notes: string[]
}

export interface JurisdictionSource {
  id: string
  label: string
  url: string
  role: 'authority' | 'zoning' | 'overlays' | 'future-land-use' | 'standards' | 'permitted-uses' | 'other'
}

export interface JurisdictionAuthority {
  authorityName: string
  authorityType: 'incorporated-place' | 'county-subdivision' | 'county' | 'unresolved'
  incorporatedPlace?: string
  countySubdivision?: string
  countyName?: string
  stateName?: string
  stateCode: string
  geoid?: string
  sourceVintage: string
  coverageNote: string
  resolvedAt: string
}

export type ProposedUseStatus = 'permitted' | 'conditional' | 'prohibited' | 'special-review' | 'unresolved'

export interface ProposedUseDefinition {
  key: ProposedUseId
  label: string
  codeLabel: string
  group: string
  intendedUse: IntendedUse
}

export interface ProposedUseAssessment {
  proposedUse: ProposedUseId
  useLabel: string
  district: string
  status: ProposedUseStatus
  statusLabel: string
  rawCell?: string
  sourceSection: string
  requiresCombiningDistrictReview: boolean
  requiresOverlayReview: boolean
  explanation: string
}

export interface JurisdictionProfile {
  profileId: string
  packId?: string
  profileLabel?: string
  profileDescription?: string
  authorityName: string
  jurisdictionLabel: string
  jurisdictionType: string
  jurisdictionCode?: string
  zoningCode: string
  baseDistrict: string
  standardsApply: boolean
  standards?: DimensionalStandards
  overlays: JurisdictionOverlay[]
  futureLandUse?: string
  useCompatibility: Record<IntendedUse, JurisdictionUseStatus>
  reviewFlags: string[]
  sources?: JurisdictionSource[]
  verifiedAt: string
}

export interface ParcelFacts {
  situsAddress?: string
  county?: string
  municipality?: string
  propertyUseCode?: string
  propertyUseDescription?: string
  propertyClass?: string
  landStatus?: string
  planningAreaDescription?: string
  zoning?: string
  zoningConditions?: string
  legalDescription?: string
  subdivision?: string
  deedReference?: string
  platReference?: string
  recordedDate?: string
  marketValue?: number
  marketLandValue?: number
  marketImprovementValue?: number
  appraisedValue?: number
  appraisedLandValue?: number
  appraisedImprovementValue?: number
  assessedTotalValue?: number
  assessedLandValue?: number
  assessedImprovementValue?: number
  assessedOtherValue?: number
  taxableValue?: number
  taxAmount?: number
  lastSalePrice?: number
  lastSaleDate?: string
  saleQualification?: string
  taxYear?: string
  yearBuilt?: number
  effectiveYearBuilt?: number
  buildingDescription?: string
  buildingQuality?: string
  buildingCount?: number
  buildingAreaSqFt?: number
  livingAreaSqFt?: number
  lotAreaSqFt?: number
  garageAreaSqFt?: number
  carportAreaSqFt?: number
  stories?: number
  unitCount?: number
  roomCount?: number
  bedroomCount?: number
  bathroomCount?: number
  halfBathroomCount?: number
  fireplaceCount?: number
  poolDescription?: string
  frontageFeet?: number
  depthFeet?: number
  waterService?: string
  sewerService?: string
  utilities?: string
  accessDescription?: string
  irrigationDescription?: string
  waterfrontDescription?: string
  permitDescription?: string
  criticalAreaDescription?: string
  percTestArea?: number
  agriculturalAcres?: number
  agriculturalPreservationAcres?: number
  croplandAcres?: number
  forestAcres?: number
  grazingAcres?: number
  irrigatedAcres?: number
  forestPercent?: number
  recordUrl?: string
}

export interface ParcelSnapshot {
  id: string
  acres?: number
  acreageKind?: 'assessor' | 'mapped'
  facts?: ParcelFacts
  provenance?: DataProvenance
  coordinates?: Coordinates
  boundary?: ScreeningArea['boundary']
}

export interface ScreeningArea {
  kind: 'point' | 'parcel' | 'custom'
  provider?: string
  boundary?: {
    type: 'Polygon' | 'MultiPolygon'
    coordinates: number[][][] | number[][][][]
  }
}

export interface ParcelSelection {
  status: 'found' | 'none' | 'unsupported' | 'error'
  message: string
  id?: string
  name?: string
  acres?: number
  acreageKind?: 'assessor' | 'mapped'
  facts?: ParcelFacts
  boundary?: ScreeningArea['boundary']
  provenance?: DataProvenance
}

export const EMPTY_SITE_INPUTS: SiteInputs = {
  name: '',
  acres: '',
  location: '',
  estimatedPrice: '',
  intendedUse: 'residential',
  legalAccess: 'unknown',
  waterPath: 'unknown',
  wastewaterPath: 'unknown',
  electricService: 'unknown',
  roadFrontage: 'unknown',
  utilitiesNearby: 'unknown',
  zoningNotes: '',
  notes: '',
}
