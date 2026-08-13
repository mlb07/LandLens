# Quarantined portfolio recovery

LandLens keys current authenticated D1 portfolios from the stable, site-specific platform user
subject. Historical rows keyed from an email digest are deliberately quarantined: email addresses
can be changed or reassigned, so possession of the current address is not proof that a legacy
portfolio belongs to the current account.

There is no automatic email-to-user migration. If an older production D1 database contains legacy
partitions, an authorized operator may recover one only after all of the following are true:

1. Back up/export the D1 database and record the recovery case in the deployment's access-controlled
   incident or privacy system.
2. Independently establish continuity between the original portfolio owner and the stable platform
   subject. A current email address alone is not sufficient evidence.
3. Inventory the exact 64-character legacy owner digest and review every row in that partition.
   Recovery requires zero legacy tombstones and zero in-flight operations; either condition needs a
   separate privacy review rather than automatic migration.
4. Confirm the stable platform subject through an authenticated platform/admin record, not a value
   supplied only by the claimant.
5. Generate a one-use SQL transaction:

   ```bash
   node scripts/prepare-legacy-portfolio-recovery.mjs \
     --legacy-owner-key <64-char-sha256> \
     --stable-user-id <verified-platform-subject> \
     --expected-count <reviewed-positive-count> \
     --case-id <audit-case-id> \
     --output <private-new-file.sql> \
     --identity-verified
   ```

6. Inspect the generated file, then apply it through the deployment's approved Sites/D1
administrative path. The transaction aborts if the saved-site inventory changed, any legacy
tombstone/operation exists, or a recovered site ID would collide with a stable row or stable
tombstone. It moves rather than copies the reviewed `saved_sites` rows.
7. Verify the target partition and the absence of the legacy partition, then securely remove the
   generated SQL file and the working export under the deployment's retention policy.

The generator does not connect to D1, discover accounts, accept an email address, or prove identity.
Those omissions are intentional: the sensitive authorization decision belongs in the operator's
identity-verification process, not in application code.
