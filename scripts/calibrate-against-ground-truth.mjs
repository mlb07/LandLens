#!/usr/bin/env node
/**
 * Compare LandLens scores against human judgment.
 *
 * scoring.distribution.test.ts showed the score ranks parcels correctly but
 * puts the median at ~64 rather than 50 — under a synthetic population whose
 * marginal assumptions are estimates, not measured land statistics. That
 * question cannot be settled from inside the codebase. It needs real parcels
 * that someone has judged.
 *
 * Workflow:
 *   1. Build a batch CSV of parcels you can judge yourself (name, latitude,
 *      longitude, ...) and run it through the app's saved-sites batch screen.
 *   2. Export the portfolio CSV from the app.
 *   3. Rate the same parcels by hand in a ground-truth CSV (see
 *      calibration/ground-truth.template.csv). Rate them BEFORE looking at the
 *      scores — otherwise this measures your memory, not the model.
 *   4. node scripts/calibrate-against-ground-truth.mjs <portfolio.csv> <truth.csv>
 *
 * Reports rank agreement, where the median "typical" parcel actually lands,
 * and the parcels where the model and the human disagree most.
 */

import { readFileSync } from 'node:fs'

/** RFC4180-ish parser: handles quoted fields, escaped quotes, CRLF. */
function parseCsv(text) {
  const rows = []
  let row = []
  let field = ''
  let quoted = false
  for (let i = 0; i < text.length; i += 1) {
    const char = text[i]
    if (quoted) {
      if (char === '"') {
        if (text[i + 1] === '"') { field += '"'; i += 1 } else { quoted = false }
      } else field += char
      continue
    }
    if (char === '"') { quoted = true; continue }
    if (char === ',') { row.push(field); field = ''; continue }
    if (char === '\n' || char === '\r') {
      if (char === '\r' && text[i + 1] === '\n') i += 1
      row.push(field); field = ''
      if (row.some((cell) => cell.trim() !== '')) rows.push(row)
      row = []
      continue
    }
    field += char
  }
  row.push(field)
  if (row.some((cell) => cell.trim() !== '')) rows.push(row)
  if (rows.length === 0) return []
  const headers = rows[0].map((header) => header.trim().toLowerCase())
  return rows.slice(1)
    // The rating template ships with `#` instructions the user edits around.
    .filter((cells) => !cells[0].trimStart().startsWith('#'))
    .map((cells) => Object.fromEntries(headers.map((header, index) => [header, (cells[index] ?? '').trim()])))
}

const normalizeKey = (value) => value.toLowerCase().replace(/\s+/g, ' ').trim()

/** Spearman rank correlation, with average ranks for ties. */
function spearman(pairs) {
  const rankOf = (values) => {
    const order = values.map((value, index) => ({ value, index })).sort((a, b) => a.value - b.value)
    const ranks = new Array(values.length)
    let i = 0
    while (i < order.length) {
      let j = i
      while (j + 1 < order.length && order[j + 1].value === order[i].value) j += 1
      const shared = (i + j) / 2
      for (let k = i; k <= j; k += 1) ranks[order[k].index] = shared
      i = j + 1
    }
    return ranks
  }
  const xs = rankOf(pairs.map((p) => p.human))
  const ys = rankOf(pairs.map((p) => p.model))
  const n = pairs.length
  const mx = xs.reduce((a, b) => a + b, 0) / n
  const my = ys.reduce((a, b) => a + b, 0) / n
  let num = 0, dx = 0, dy = 0
  for (let i = 0; i < n; i += 1) {
    const a = xs[i] - mx, b = ys[i] - my
    num += a * b; dx += a * a; dy += b * b
  }
  return dx === 0 || dy === 0 ? NaN : num / Math.sqrt(dx * dy)
}

function describe(values) {
  const sorted = values.slice().sort((a, b) => a - b)
  const n = sorted.length
  const mean = sorted.reduce((a, b) => a + b, 0) / n
  const sd = Math.sqrt(sorted.reduce((sum, v) => sum + (v - mean) ** 2, 0) / n)
  const at = (p) => sorted[Math.min(n - 1, Math.floor((p / 100) * n))]
  return { n, mean, sd, median: at(50), p10: at(10), p90: at(90), min: sorted[0], max: sorted[n - 1] }
}

const [portfolioPath, truthPath] = process.argv.slice(2)
if (!portfolioPath || !truthPath) {
  console.error('Usage: node scripts/calibrate-against-ground-truth.mjs <portfolio-export.csv> <ground-truth.csv>')
  console.error('See calibration/ground-truth.template.csv for the expected rating file.')
  process.exit(2)
}

const portfolio = parseCsv(readFileSync(portfolioPath, 'utf8'))
const truth = parseCsv(readFileSync(truthPath, 'utf8'))

if (!portfolio.length) { console.error(`No rows in ${portfolioPath}`); process.exit(2) }
if (truth.length && !('rating' in truth[0])) {
  console.error(`${truthPath} needs a "rating" column (1-5, where 3 = typical parcel).`)
  process.exit(2)
}

const scoreByName = new Map()
for (const row of portfolio) {
  if (!row.name) continue
  scoreByName.set(normalizeKey(row.name), row)
}

const matched = []
const unmatched = []
const gated = []
for (const row of truth) {
  const site = scoreByName.get(normalizeKey(row.name ?? ''))
  if (!site) { unmatched.push(row.name); continue }
  if (String(site.gated_to_manual).toLowerCase() === 'true') { gated.push(row.name); continue }
  const model = Number(site.final_score)
  const human = Number(row.rating)
  if (!Number.isFinite(model) || !Number.isFinite(human)) { unmatched.push(row.name); continue }
  matched.push({ name: row.name, model, human, verdict: site.verdict, notes: row.notes ?? '' })
}

console.log(`\nGround-truth calibration — ${matched.length} of ${truth.length} rated parcels matched\n`)
if (unmatched.length) console.log(`  Unmatched or unscored (name must match the export exactly): ${unmatched.join(', ')}`)
if (gated.length) console.log(`  Excluded, hard-gated to manual diligence (no numeric score): ${gated.join(', ')}`)

if (matched.length < 8) {
  console.log('\n  Fewer than 8 usable parcels. Rank agreement below is not meaningful yet;')
  console.log('  aim for 20-30 spanning good, average, and bad land.\n')
}
if (matched.length === 0) process.exit(1)

const stats = describe(matched.map((m) => m.model))
const rho = spearman(matched)

console.log('\n── Rank agreement ─────────────────────────────────────────')
console.log(`  Spearman rho (your rating vs LandLens score): ${Number.isNaN(rho) ? 'n/a — ratings have no spread' : rho.toFixed(2)}`)
console.log('  Above ~0.7 means LandLens orders land the way you do, which is')
console.log('  the property that actually matters for shortlisting.')

console.log('\n── Where the scores land ──────────────────────────────────')
console.log(`  mean ${stats.mean.toFixed(1)}  median ${stats.median}  sd ${stats.sd.toFixed(1)}`)
console.log(`  p10 ${stats.p10}  p90 ${stats.p90}  range ${stats.min}-${stats.max}`)

// The open question: does a parcel you consider typical actually score ~50?
const typical = matched.filter((m) => m.human === 3)
console.log('\n── Is 50 the average parcel? ──────────────────────────────')
if (typical.length < 3) {
  console.log(`  Only ${typical.length} parcel(s) rated 3 (typical). Rate at least 3 to test this.`)
} else {
  const t = describe(typical.map((m) => m.model))
  const offset = t.median - 50
  console.log(`  ${typical.length} parcels you rated typical (3) score: median ${t.median}, mean ${t.mean.toFixed(1)}`)
  console.log(`  Offset from 50: ${offset >= 0 ? '+' : ''}${offset.toFixed(1)}`)
  if (Math.abs(offset) <= 5) {
    console.log('  Within tolerance. The mean-50 calibration is holding on real parcels.')
  } else {
    console.log(`  Outside tolerance. SCORE_MEAN in src/lib/scoring.ts is the lever;`)
    console.log(`  shifting it by ${(-offset).toFixed(0)} would recentre this sample.`)
    console.log('  Confirm the sample spans good AND bad land before retuning — a')
    console.log('  sample of parcels you were interested in is biased upward.')
  }
}

console.log('\n── Biggest disagreements ──────────────────────────────────')
// Compared by rank position, not by value. Mapping a 1-5 rating onto 0-100
// would flag every 1 and every 5 as a disagreement when the real cause is
// that the two scales have different shapes. Percentile gap is scale-free.
const percentiles = (values) => {
  const order = values.map((value, index) => ({ value, index })).sort((a, b) => a.value - b.value)
  const out = new Array(values.length)
  let i = 0
  while (i < order.length) {
    let j = i
    while (j + 1 < order.length && order[j + 1].value === order[i].value) j += 1
    const shared = order.length === 1 ? 50 : (100 * ((i + j) / 2)) / (order.length - 1)
    for (let k = i; k <= j; k += 1) out[order[k].index] = shared
    i = j + 1
  }
  return out
}
const humanPct = percentiles(matched.map((m) => m.human))
const modelPct = percentiles(matched.map((m) => m.model))
const disagreements = matched
  .map((m, i) => ({ ...m, gap: modelPct[i] - humanPct[i], humanPct: humanPct[i], modelPct: modelPct[i] }))
  .sort((a, b) => Math.abs(b.gap) - Math.abs(a.gap))
console.log('  score  you  your %ile → LandLens %ile   parcel')
for (const row of disagreements.slice(0, 8)) {
  if (Math.abs(row.gap) < 1) continue
  const arrow = row.gap > 0 ? 'ranks HIGHER' : 'ranks LOWER '
  console.log(`  ${String(row.model).padStart(5)}  ${row.human}    ${String(Math.round(row.humanPct)).padStart(3)} → ${String(Math.round(row.modelPct)).padStart(3)}  ${arrow}  ${row.name}${row.notes ? ` — ${row.notes}` : ''}`)
}
if (disagreements.every((row) => Math.abs(row.gap) < 1)) console.log('  None — LandLens reproduced your ordering exactly.')
console.log('\n  Read these individually. A pattern in the disagreements (all')
console.log('  floodplain parcels, all rural ones) points at a specific weight;')
console.log('  scattered noise usually means the sample is still too small.\n')
