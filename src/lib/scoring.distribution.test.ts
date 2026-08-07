import { describe, it, expect } from 'vitest'
import { analyzeSite, SCORE_CEILING } from './scoring'
import { EMPTY_SITE_INPUTS } from '../types/site'
import type { ParcelSelection } from '../types/site'
import type { OfficialSiteData } from '../data/officialDataProvider'
import type { ParcelOverlayData } from '../data/parcelOverlayProvider'
import type { RegionalHazardData } from '../data/regionalHazardProvider'

/**
 * Population-level calibration.
 *
 * scoring.calibration.test.ts pins four hand-authored archetypes, one of which
 * was written to land near 50. That confirms the anchors did not drift, but it
 * cannot confirm the headline claim — that 50 is the average parcel — because
 * the "average" fixture was chosen to be average.
 *
 * This file samples a synthetic population across the realistic range of every
 * scored input and asserts the resulting distribution stays spread across the
 * absolute scale rather than piling into one band. It is deterministic: a
 * seeded LCG, so a regression is reproducible rather than flaky.
 *
 * The population is a uniform-ish sample of the input space, not a survey of
 * real US parcels. It answers "is the transfer function centered?", not "does
 * the score match reality" — that still needs ground-truth parcels.
 */

const COORDS = { lat: 30.27, lng: -97.74 }
const PROV = { source: 'test', sourceUrl: 'x' }
const AT = new Date('2026-07-21T00:00:00Z').toISOString()

/** Deterministic LCG (Numerical Recipes constants). */
function makeRandom(seed: number) {
  let state = seed >>> 0
  return () => {
    state = (state * 1664525 + 1013904223) >>> 0
    return state / 0x100000000
  }
}

interface Draw {
  sfha: number; wetland: number; meanSlope: number; over20: number
  hydric: number; severe: number; moderate: number
  easement: number; setback: number
  roadMeters: number; growth: number; permitTrend: number
  waterSourced: boolean; inWater: boolean; sewerMapped: boolean
  outfall: boolean; contamCount: number
  hazardPenalty: number; frontage: boolean; utilitiesKnown: boolean
}

/**
 * `rho` is how strongly a single latent "site badness" drives every axis.
 *
 * rho=0 treats flood, wetland, slope, soils, access and market as independent.
 * That is unrealistic and it matters: averaging 14 independent categories
 * cancels variance by roughly 1/sqrt(k), so independence understates the real
 * spread. Real bad land is bad in correlated ways — a floodplain parcel tends
 * to also be wet, flat-draining, hydric, and poorly accessed. rho near 0.7 is
 * the more honest model; both are reported.
 */
function drawParcel(rand: () => number, rho: number): Draw {
  const badness = rand()
  /** A per-axis quantile of badness, blended with the shared latent factor. */
  const q = () => rho * badness + (1 - rho) * rand()
  // Zero-inflated constraints: most parcels are clean on any given axis, a
  // minority are badly hit. Uniform-over-[0,1] would model a world where the
  // median parcel is 50% floodplain.
  const zeroInflated = (pZero: number, max: number) => {
    const u = q()
    return u < pZero ? 0 : ((u - pZero) / (1 - pZero)) * max
  }
  const soilSevere = zeroInflated(0.55, 0.5)
  const soilHydric = zeroInflated(0.6, 0.4)
  return {
    sfha: zeroInflated(0.6, 0.7),
    wetland: zeroInflated(0.7, 0.45),
    meanSlope: 1 + q() ** 2 * 28,
    over20: zeroInflated(0.6, 0.5),
    hydric: soilHydric,
    severe: soilSevere,
    moderate: q() * Math.max(0, 1 - soilSevere - soilHydric),
    easement: zeroInflated(0.5, 0.15),
    setback: 0.05 + q() * 0.15,
    roadMeters: 10 + q() ** 2 * 600,
    growth: 12 - q() * 20,
    permitTrend: 40 - q() * 55,
    waterSourced: q() < 0.35,
    inWater: q() < 0.7,
    sewerMapped: q() < 0.45,
    outfall: q() < 0.65,
    contamCount: Math.floor(q() ** 2 * 8),
    hazardPenalty: -Math.floor(q() ** 2 * 6),
    frontage: q() < 0.4,
    utilitiesKnown: q() < 0.5,
  }
}

function officialFor(d: Draw): OfficialSiteData {
  const rating = d.severe > 0.35 ? 'severe' : d.severe > 0.1 || d.moderate > 0.4 ? 'moderate' : 'slight'
  return {
    flood: { available: true, value: { zone: d.sfha > 0.2 ? 'AE' : 'X', subtype: '', sfha: d.sfha > 0.2, floodway: false, risk: d.sfha > 0.2 ? 'High' : 'Low' }, provenance: PROV },
    slope: { available: true, value: { slopePercent: d.meanSlope, centerElevationMeters: 150, sampleRadiusMeters: 50 }, provenance: PROV },
    road: { available: true, value: { nearestDistanceMeters: d.roadMeters, roadName: 'Rd', roadClass: d.roadMeters < 60 ? 'Primary' as const : 'Local' as const }, provenance: PROV },
    demographics: { available: true, value: { growthPercent: d.growth, currentPopulation: 10000, priorPopulation: 10000, geography: 'Tract 1' }, provenance: PROV },
    environmental: { available: true, value: { mappedWetland: d.wetland > 0.05 }, provenance: PROV },
    soils: { available: true, value: { mukey: '1', mapUnitName: 'Loam', drainageClass: 'Well drained', hydricClass: d.hydric > 0.2 ? 'Yes' : 'No', dominantRating: rating as 'slight' | 'moderate' | 'severe', septicRating: 'Moderate', dwellingRating: 'Moderate', hydric: d.hydric > 0.2 }, provenance: PROV },
    contamination: { available: true, value: { facilityCount: d.contamCount, nearestDistanceMeters: 400, hasMajorFlag: false, facilityTypes: d.contamCount > 0 ? ['NPDES'] : [], nearestName: d.contamCount > 0 ? 'Site' : '' }, provenance: PROV },
    species: { available: true, value: { criticalHabitatHit: false, criticalHabitatLayers: [], speciesCount: 0 }, provenance: PROV },
    utilityService: { available: true, value: { inWaterServiceArea: d.inWater, pwsName: d.inWater ? 'PWS' : '', pwsId: '1', boundaryMethod: d.waterSourced ? 'sourced' : 'modeled', dataProviderType: 'Utility', dataSourceUrl: 'x', populationServed: 20000, serviceConnections: 8000 }, provenance: PROV },
    sewerService: { available: true, value: { inMappedSewershed: d.sewerMapped, facilityName: d.sewerMapped ? 'WWTP' : '', cwnsId: '1', npdesId: 'TX1', method: d.sewerMapped ? 'sourced' : 'modeled', source: 'EPA', echoUrl: 'x' }, provenance: PROV },
    broadband: { available: true, value: { lookupUrl: 'x', embeddedAvailability: false, dataAccess: 'public-map' }, provenance: PROV },
    protectedLands: { available: true, value: { intersects: false, interests: [], hasFeeInterest: false, hasEasementOrDesignation: false }, provenance: PROV },
    transportation: { available: true, value: { railWithinFiveKm: false, railOwner: '', passengerService: '', strategicRailNetwork: false }, provenance: PROV },
    bps: { available: true, value: { permitsPerThousand2023: 3, permitsPerThousand2024: 3 * (1 + d.permitTrend / 100), permitTrend: d.permitTrend, totalPermits2024: 200, countyName: 'County' }, provenance: PROV },
    stormwater: { available: true, value: { drainageDirection: d.outfall ? 'S' : 'flat', slopeTowardLowPoint: d.outfall ? 2 : 0.2, hasPositiveOutfall: d.outfall, flatnessIndex: d.outfall ? 0.6 : 1, estimatedDetentionSuitability: d.outfall ? 'good' : 'poor', nearestWaterBodyDistanceMeters: 0, screeningLevel: d.outfall ? 'good' : 'challenging' }, provenance: PROV },
    easements: { available: false, provenance: PROV, error: 'No local adapter' },
    authority: { available: true, value: { authorityName: 'City', authorityType: 'incorporated-place' as const, incorporatedPlace: 'City', countyName: 'County', stateCode: 'TX', sourceVintage: 'Current', coverageNote: 'Routing only', resolvedAt: AT }, provenance: PROV },
    fetchedAt: AT,
  }
}

function overlaysFor(d: Draw): ParcelOverlayData {
  const gross = 10
  const wetlandAcres = gross * d.wetland
  const steepAcres = gross * d.over20
  const soilAcres = gross * (d.hydric + d.severe) * 0.5
  const easementAcres = gross * d.easement
  const setbackAcres = gross * d.setback
  const constrained = Math.min(gross * 0.92, wetlandAcres + steepAcres + soilAcres + easementAcres + setbackAcres)
  const net = gross - constrained
  const rating = d.severe > 0.35 ? 'severe' : d.severe > 0.1 || d.moderate > 0.4 ? 'moderate' : 'slight'
  return {
    floodplain: { available: true, value: { sfhaFraction: d.sfha, floodwayFraction: 0, floodwayInCore: false, zoneSummary: d.sfha > 0.2 ? 'AE' : 'X', risk: d.sfha > 0.2 ? 'High' : 'Low', samplePoints: 400 }, provenance: PROV },
    wetlands: { available: true, value: { wetlandFraction: d.wetland, wetlandTypeCounts: d.wetland > 0 ? { PEM1: 1 } : {}, samplePoints: 400 }, provenance: PROV },
    slope: { available: true, value: { meanSlopePercent: d.meanSlope, p90SlopePercent: d.meanSlope * 1.6, maxSlopePercent: d.meanSlope * 2.2, fractionOver15: Math.min(1, d.over20 * 1.5), fractionOver20: d.over20, fractionOver30: d.over20 * 0.3, samplePoints: 25, spacingMeters: 40 }, provenance: PROV },
    soils: { available: true, value: { hydricFraction: d.hydric, severeFraction: d.severe, moderateFraction: d.moderate, dominantRating: rating as 'slight' | 'moderate' | 'severe', soilTypeCounts: { Loam: 1 }, samplePoints: 400 }, provenance: PROV },
    stormwater: { available: true, value: { drainageDirection: d.outfall ? 'S' : 'flat', slopeTowardLowPoint: d.outfall ? 2 : 0.2, hasPositiveOutfall: d.outfall, flatnessIndex: d.outfall ? 0.6 : 1, estimatedDetentionSuitability: d.outfall ? 'good' : 'poor', screeningLevel: d.outfall ? 'good' : 'challenging', samplePoints: 25, spacingMeters: 40 }, provenance: PROV },
    easements: { available: true, value: { easementFraction: d.easement, easementTypes: d.easement > 0 ? ['UTILITY'] : [], sourceLayer: 'County GIS', samplePoints: 400 }, provenance: PROV },
    contamination: { available: true, value: { facilityCount: d.contamCount, hasMajorFlag: false, facilityTypes: d.contamCount > 0 ? ['NPDES'] : [], nearestName: d.contamCount > 0 ? 'Site' : '', bufferMeters: 100, samplePoints: 400 }, provenance: PROV },
    species: { available: true, value: { criticalHabitatHit: false, criticalHabitatLayers: [], speciesCount: 0, habitatFraction: 0, samplePoints: 400 }, provenance: PROV },
    setback: { available: true, value: { setbackFraction: d.setback, setbackDistanceMeters: 7.6, frontSetbackMeters: 7.6, sideSetbackMeters: 3, rearSetbackMeters: 7.6, intendedUse: 'residential', samplePoints: 400 }, provenance: PROV },
    buildableEnvelope: { available: false, provenance: PROV, error: 'fixture' },
    netDevelopable: {
      grossAcres: gross, floodwayAcres: 0, wetlandAcres, steepSlopeAcres: steepAcres,
      soilConstrainedAcres: soilAcres, easementAcres, setbackAcres,
      constrainedAcres: constrained, netDevelopableAcres: net, netToGrossRatio: net / gross, samplePoints: 400,
    },
    fetchedAt: AT,
  }
}

function hazardsFor(d: Draw): RegionalHazardData {
  return {
    hazards: [
      { type: 'seaLevelRise', available: true, level: 'none', penalty: 0, summary: '', detail: '', provenance: PROV },
      { type: 'wildfire', available: true, level: d.hazardPenalty <= -3 ? 'high' : d.hazardPenalty < 0 ? 'moderate' : 'low', penalty: d.hazardPenalty, summary: '', detail: '', provenance: PROV },
      { type: 'radon', available: true, level: 'low', penalty: 0, summary: '', detail: '', provenance: PROV },
    ],
    totalPenalty: d.hazardPenalty, available: true, fetchedAt: AT,
  }
}

/** Spearman rank correlation between two equal-length series. */
function spearman(xs: number[], ys: number[]): number {
  const rank = (values: number[]) => {
    const order = values.map((value, index) => ({ value, index })).sort((a, b) => a.value - b.value)
    const ranks = new Array<number>(values.length)
    order.forEach((entry, position) => { ranks[entry.index] = position })
    return ranks
  }
  const rx = rank(xs)
  const ry = rank(ys)
  const n = xs.length
  const mean = (n - 1) / 2
  let num = 0, dx = 0, dy = 0
  for (let i = 0; i < n; i += 1) {
    const a = rx[i] - mean, b = ry[i] - mean
    num += a * b; dx += a * a; dy += b * b
  }
  return num / Math.sqrt(dx * dy)
}

function scorePopulation(size: number, seed: number, rho = 0.7) {
  const rand = makeRandom(seed)
  const scores: number[] = []
  const badness: number[] = []
  let gated = 0
  for (let i = 0; i < size; i += 1) {
    // Recover the latent draw by sampling it first, so score-vs-badness can be
    // rank-correlated without depending on any marginal assumption.
    const d = drawParcel(rand, rho)
    const latent = (d.sfha / 0.7 + d.wetland / 0.45 + d.meanSlope / 29 + d.over20 / 0.5 + d.severe / 0.5) / 5
    const parcel: ParcelSelection = { status: 'found', message: 'matched', id: `P-${i}`, facts: d.frontage ? { frontageFeet: 150 } : {}, provenance: PROV }
    const analysis = analyzeSite(
      COORDS,
      { ...EMPTY_SITE_INPUTS, acres: '10', roadFrontage: d.frontage ? 'yes' : 'unknown', utilitiesNearby: d.utilitiesKnown ? 'yes' : 'unknown' },
      officialFor(d), true, overlaysFor(d), hazardsFor(d), parcel,
    )
    if (analysis.gatedToManual || analysis.finalScore === null) { gated += 1; continue }
    scores.push(analysis.finalScore)
    badness.push(latent)
  }
  const sorted = scores.slice().sort((a, b) => a - b)
  const n = sorted.length
  const mean = sorted.reduce((sum, s) => sum + s, 0) / n
  const sd = Math.sqrt(sorted.reduce((sum, s) => sum + (s - mean) ** 2, 0) / n)
  const pct = (p: number) => sorted[Math.min(n - 1, Math.floor((p / 100) * n))]
  return {
    n, gated, mean, sd, median: pct(50), p10: pct(10), p90: pct(90),
    min: sorted[0], max: sorted[n - 1], all: sorted, rankCorrelation: spearman(badness, scores),
  }
}

describe('score calibration — sampled population', () => {
  const stats = scorePopulation(600, 20260721)

  it('reports the distribution for review', () => {
    // Visible in test output so a drift shows its shape, not just a pass/fail.
    for (const rho of [0, 0.4, 0.7, 0.9]) {
      const s = scorePopulation(600, 20260721, rho)
      console.log(`rho=${rho} n=${s.n} gated=${s.gated} mean=${s.mean.toFixed(1)} sd=${s.sd.toFixed(1)} `
        + `p10=${s.p10} median=${s.median} p90=${s.p90} range=${s.min}-${s.max}`)
    }
    expect(stats.n).toBeGreaterThan(100)
  })

  it('ranks parcels by constraint severity', () => {
    // The strongest assumption-free check: whatever the marginals, a more
    // constrained parcel must score lower. If this breaks, the score is not
    // measuring land quality regardless of where its mean sits.
    expect(stats.rankCorrelation).toBeLessThanOrEqual(-0.85)
  })

  it('leaves the top of the scale genuinely hard to reach', () => {
    // The point of anchoring 100 to the curve ceiling. Under the old z-score
    // scale ~24% of parcels landed in 80-89 and none reached 90, so the top
    // of the range was simultaneously crowded and unreachable. Ordinary land
    // should now sit below it.
    expect(stats.p90).toBeLessThanOrEqual(85)
    expect(stats.max).toBeLessThan(SCORE_CEILING)
  })

  it('does not pile the population into any single band', () => {
    const buckets = new Array(10).fill(0)
    for (const score of stats.all) buckets[Math.min(9, Math.floor(score / 10))] += 1
    const largest = Math.max(...buckets) / stats.all.length
    // A perfectly uniform spread would be 10% per bucket; only a percentile
    // transform achieves that, and it would cost the fixed meaning of 100.
    // This bounds how lumpy an absolute scale is allowed to get.
    expect(largest).toBeLessThan(0.3)
  })

  it('spreads more when constraints co-occur than when they are independent', () => {
    // At rho=0 the sd collapses — averaging 14 semi-independent categories
    // cancels variance by roughly 1/sqrt(k). That is a property of the
    // sampler, not the score: real constraints co-occur.
    expect(stats.sd).toBeGreaterThanOrEqual(15)
    expect(scorePopulation(600, 20260721, 0).sd).toBeLessThan(stats.sd)
  })

  it('is stable under a different seed', () => {
    const other = scorePopulation(600, 987654321)
    expect(Math.abs(other.mean - stats.mean)).toBeLessThanOrEqual(4)
    expect(Math.abs(other.sd - stats.sd)).toBeLessThanOrEqual(4)
  })
})
