import { createHash } from 'node:crypto'
import { describe, expect, it } from 'vitest'
import { buildRecoverySql, parseArgs, stableOwnerKey } from './prepare-legacy-portfolio-recovery.mjs'

const legacyOwnerKey = 'a'.repeat(64)

describe('quarantined portfolio recovery generator', () => {
  it('derives the same stable owner partition as the production worker', () => {
    const expected = createHash('sha256').update('sites-user:stable-subject-42').digest('hex')
    expect(stableOwnerKey('stable-subject-42')).toBe(expected)
  })

  it('emits an atomic, count-guarded move that cannot overwrite stable rows or tombstones', () => {
    const sql = buildRecoverySql({
      legacyOwnerKey,
      stableUserId: 'stable-subject-42',
      expectedCount: 7,
      caseId: 'privacy-2026-001',
    })

    expect(sql).toContain('BEGIN IMMEDIATE;')
    expect(sql).toContain('CHECK (ok = 1)')
    expect(sql).toContain('= 7')
    expect(sql).toContain('(SELECT COUNT(*) FROM saved_site_operations')
    expect(sql).toContain('(SELECT COUNT(*) FROM saved_site_tombstones')
    expect(sql).toContain('JOIN saved_sites stable')
    expect(sql).toContain('JOIN saved_site_tombstones tombstone')
    expect(sql).toContain(`DELETE FROM saved_sites WHERE owner_key = '${legacyOwnerKey}'`)
    expect(sql).not.toContain(`DELETE FROM saved_site_operations WHERE owner_key = '${legacyOwnerKey}'`)
    expect(sql.trimEnd()).toMatch(/COMMIT;$/)
    expect(sql).not.toContain('stable-subject-42')
  })

  it('requires explicit identity verification and strict inventory inputs', () => {
    expect(() => parseArgs([])).toThrow(/identity-verified/i)
    expect(() => buildRecoverySql({ legacyOwnerKey: 'not-a-hash', stableUserId: 'subject', expectedCount: 1, caseId: 'case-1' })).toThrow(/SHA-256/)
    expect(() => buildRecoverySql({ legacyOwnerKey, stableUserId: 'subject', expectedCount: 0, caseId: 'case-1' })).toThrow(/positive integer/)
  })
})
