#!/usr/bin/env node

import { createHash } from 'node:crypto'
import { writeFile } from 'node:fs/promises'
import { pathToFileURL } from 'node:url'

const OWNER_KEY = /^[0-9a-f]{64}$/
const CASE_ID = /^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$/

export function stableOwnerKey(stableUserId) {
  if (typeof stableUserId !== 'string' || !stableUserId.trim() || stableUserId.length > 256 || /[\u0000-\u001f\u007f]/.test(stableUserId)) {
    throw new Error('Stable user ID must be 1–256 printable characters.')
  }
  return createHash('sha256').update(`sites-user:${stableUserId.trim()}`, 'utf8').digest('hex')
}

export function buildRecoverySql({ legacyOwnerKey, stableUserId, expectedCount, caseId }) {
  if (!OWNER_KEY.test(legacyOwnerKey)) throw new Error('Legacy owner key must be a lowercase SHA-256 hex digest.')
  if (!Number.isSafeInteger(expectedCount) || expectedCount < 1) throw new Error('Expected count must be a positive integer from a reviewed D1 inventory.')
  if (!CASE_ID.test(caseId)) throw new Error('Case ID may contain only letters, digits, dot, underscore, and hyphen.')
  const targetOwnerKey = stableOwnerKey(stableUserId)
  if (targetOwnerKey === legacyOwnerKey) throw new Error('Legacy and stable owner keys must differ.')

  // All interpolated values are validated as hexadecimal, integer, or a
  // comment-safe case identifier. The temporary CHECK turns an inventory or
  // collision mismatch into a transaction-aborting constraint failure.
  return `-- LandLens quarantined portfolio recovery case: ${caseId}
-- Generated for an independently verified stable platform subject.
-- Expected recoverable rows: ${expectedCount}
BEGIN IMMEDIATE;

CREATE TEMP TABLE landlens_recovery_guard (
  ok INTEGER NOT NULL CHECK (ok = 1)
);

INSERT INTO landlens_recovery_guard (ok)
SELECT CASE WHEN
  (SELECT COUNT(*) FROM saved_sites WHERE owner_key = '${legacyOwnerKey}') = ${expectedCount}
  AND (SELECT COUNT(*) FROM saved_site_operations WHERE owner_key = '${legacyOwnerKey}') = 0
  AND (SELECT COUNT(*) FROM saved_site_tombstones WHERE owner_key = '${legacyOwnerKey}') = 0
  AND NOT EXISTS (
    SELECT 1
    FROM saved_sites legacy
    JOIN saved_sites stable ON stable.site_id = legacy.site_id
    WHERE legacy.owner_key = '${legacyOwnerKey}'
      AND stable.owner_key = '${targetOwnerKey}'
  )
  AND NOT EXISTS (
    SELECT 1
    FROM saved_sites legacy
    JOIN saved_site_tombstones tombstone ON tombstone.site_id = legacy.site_id
    WHERE legacy.owner_key = '${legacyOwnerKey}'
      AND tombstone.owner_key = '${targetOwnerKey}'
  )
THEN 1 ELSE 0 END;

INSERT INTO saved_sites (
  owner_key, site_id, payload, format_version, revision,
  created_at, updated_at, stored_at
)
SELECT
  '${targetOwnerKey}', site_id, payload, format_version, revision,
  created_at, updated_at, stored_at
FROM saved_sites
WHERE owner_key = '${legacyOwnerKey}';

DELETE FROM saved_sites WHERE owner_key = '${legacyOwnerKey}';
DROP TABLE landlens_recovery_guard;

COMMIT;
`
}

function usage() {
  return `Usage:
  node scripts/prepare-legacy-portfolio-recovery.mjs \\
    --legacy-owner-key <64-char-sha256> \\
    --stable-user-id <verified-platform-subject> \\
    --expected-count <reviewed-positive-count> \\
    --case-id <audit-case-id> \\
    --output <new-private-sql-file> \\
    --identity-verified

This command never looks up identity and never connects to D1. An authorized
operator must first export/back up D1, independently verify the claimant and
stable platform subject, inventory the exact quarantined partition, review the
generated transaction, and apply it through the approved Sites/D1 admin path.`
}

export function parseArgs(argv) {
  const values = new Map()
  let identityVerified = false
  for (let index = 0; index < argv.length; index += 1) {
    const argument = argv[index]
    if (argument === '--identity-verified') {
      identityVerified = true
      continue
    }
    if (!argument.startsWith('--') || index + 1 >= argv.length) throw new Error(usage())
    values.set(argument, argv[++index])
  }
  if (!identityVerified) throw new Error('Refusing to generate recovery SQL without --identity-verified.\n\n' + usage())
  const output = values.get('--output')
  if (!output) throw new Error(usage())
  return {
    legacyOwnerKey: values.get('--legacy-owner-key'),
    stableUserId: values.get('--stable-user-id'),
    expectedCount: Number(values.get('--expected-count')),
    caseId: values.get('--case-id'),
    output,
  }
}

async function main() {
  const options = parseArgs(process.argv.slice(2))
  const sql = buildRecoverySql(options)
  await writeFile(options.output, sql, { encoding: 'utf8', flag: 'wx', mode: 0o600 })
  process.stdout.write(`Wrote a non-overwriting, inventory-guarded recovery transaction to ${options.output}.\nReview it and retain the identity-verification case outside the repository before applying it.\n`)
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main().catch((error) => {
    process.stderr.write(`${error instanceof Error ? error.message : String(error)}\n`)
    process.exitCode = 1
  })
}
