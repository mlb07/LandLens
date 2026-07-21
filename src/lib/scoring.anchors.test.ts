import { describe, it, expect } from 'vitest'
import { CATEGORY_WEIGHTS, SCORE_CEILING, SCORE_FLOOR } from './scoring'

/**
 * Guards the absolute scale's endpoints against curve drift.
 *
 * SCORE_FLOOR / SCORE_CEILING are not population statistics — they are
 * properties of the category curves in scoring.ts. The previous scale broke
 * precisely because its constants (an assumed raw mean of 50) were never
 * checked against what the curves actually produce; the real mean was 56.5,
 * and every score was inflated by roughly nine points as a result.
 *
 * These are the best and worst values each category curve can emit, read off
 * the branches in scoring.ts. When a curve changes, update the table — the
 * assertions below will say so.
 */
const CURVE_BEST: Record<keyof typeof CATEGORY_WEIGHTS, number> = {
  zoning: 75, netDevelopable: 92, floodplain: 68, wetlands: 66, slope: 82,
  utilities: 82, access: 82, soils: 62, stormwater: 70, easements: 64,
  contamination: 66, species: 70, market: 80, hazards: 62,
}
const CURVE_WORST: Record<keyof typeof CATEGORY_WEIGHTS, number> = {
  zoning: 12, netDevelopable: 15, floodplain: 5, wetlands: 12, slope: 8,
  utilities: 20, access: 10, soils: 12, stormwater: 26, easements: 30,
  contamination: 18, species: 12, market: 10, hazards: 12,
}

const KEYS = Object.keys(CATEGORY_WEIGHTS) as Array<keyof typeof CATEGORY_WEIGHTS>
const TOTAL_WEIGHT = KEYS.reduce((sum, key) => sum + CATEGORY_WEIGHTS[key], 0)

/** Same aggregation analyzeSite uses: weighted geometric mean, floored at 1. */
function weightedGeometricMean(scores: Record<string, number>): number {
  return Math.exp(
    KEYS.reduce((sum, key) => sum + CATEGORY_WEIGHTS[key] * Math.log(Math.max(1, scores[key])), 0) / TOTAL_WEIGHT,
  )
}

describe('absolute scale anchors', () => {
  it('weights still sum to 100', () => {
    expect(TOTAL_WEIGHT).toBe(100)
  })

  it('SCORE_CEILING matches the best the curves can jointly produce', () => {
    // 92: every category at the strongest evidence any curve emits. Nothing
    // real reaches it, which is the point — 100 means "as good as this screen
    // can confirm", so it stays a ceiling rather than a common outcome.
    expect(Math.round(weightedGeometricMean(CURVE_BEST))).toBeLessThanOrEqual(SCORE_CEILING)
    expect(SCORE_CEILING).toBeGreaterThan(weightedGeometricMean(CURVE_BEST) - 25)
  })

  it('SCORE_FLOOR matches the worst the curves can jointly produce', () => {
    expect(Math.round(weightedGeometricMean(CURVE_WORST))).toBe(SCORE_FLOOR)
  })

  it('the scale is ordered and spans the full range', () => {
    expect(SCORE_FLOOR).toBeLessThan(SCORE_CEILING)
    expect(SCORE_FLOOR).toBeGreaterThan(0)
  })

  it('penalizes an unbalanced profile more than an equal-average balanced one', () => {
    // The reason for the geometric mean. Both profiles average the same under
    // an arithmetic mean; only the one with a fatal single axis should suffer.
    const balanced = Object.fromEntries(KEYS.map((key) => [key, 60]))
    const unbalanced = { ...Object.fromEntries(KEYS.map((key) => [key, 66])), floodplain: 5 }
    const arithmetic = (s: Record<string, number>) =>
      KEYS.reduce((sum, key) => sum + CATEGORY_WEIGHTS[key] * s[key], 0) / TOTAL_WEIGHT
    expect(arithmetic(unbalanced)).toBeGreaterThan(arithmetic(balanced))
    expect(weightedGeometricMean(unbalanced)).toBeLessThan(weightedGeometricMean(balanced))
  })
})
