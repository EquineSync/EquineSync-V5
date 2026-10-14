# Private recovery disposition — approved classification, bounded controls

Founder decision **FD-2026-10-14-PRIVATE-RECOVERY-1** records the human approval on 14 October 2026 of the six-point `Recovery_Disposition_Decision.md` proposal in the Item 2 output packet. This maps the new private artifacts to FD-2026-09-09-20; it does not authorize production activation, deletion or key retirement.

- Active drafts, unconfirmed AI suggestions, unresolved commands and conflicting branches remain private customer records while the account is active. Timeout, completion elsewhere and revoked access do not erase work.
- Explicit discard follows the existing 30-day soft-delete window. Restoration requires the same author's current authority; an administrator gains no private-content read permission. Unresolved command outcomes prevent discard. Physical removal must include the ciphertext and wrapped per-draft key, subject to holds and dependencies.
- Completion markers keep keys available for late offline branches. A single writer's success does not authorize deletion of other unfinished work.
- Account closure follows the existing 30-day export window and irreversible deletion within 90 days, except holds. Official command evidence stays separate. Content-free audit records follow the existing seven-year class.
- Uploaded private source objects may follow private disposition only when all references are known and explicitly discarded. Shared or accepted sources follow their controlling official record policy. Unknown dependencies block deletion. Signed URL expiration is not deletion.
- Browser removal follows authenticated disposition acknowledgment on reconnect. Unavailable devices cannot be guaranteed remotely erased. Keys needed by retained drafts/backups remain available; backups follow provider policy. No automatic master-key retirement is approved.

## Implemented controls

`core/recovery_disposition.py` resolves only this approved ID in non-test environments; the synthetic fixture ID is available only with `APP_ENV=test`. Unknown policy strings no longer suffice. Existing snapshots pinned to another policy are retained and withheld for reviewed migration. Saving captures content-free lifecycle metadata; pending submission outcomes prevent discard.

Founder-only `/admin/retention/recovery/inventory` is read-only and reports bounded counts, policy mismatches, holds, source dependencies and expired-discard candidates. It does not decrypt form input, expose keys or apply deletion. Follow `next_after` as the next request's `after` cursor through every batch. A truncated inventory cannot establish complete custody readiness. More than 5,000 active legal holds fails closed instead of omitting older holds.

Founder-only `/admin/retention/recovery/rewrap` can preview or apply compare-and-swap rotation under the configured durable keyring. The exact per-draft key and snapshot survive; revision/state/envelope races are not overwritten. Each changed row atomically retains a content-free rotation receipt. Holds and policy mismatches are skipped. No key is retired. A dry run and backup-restore evidence are required operationally before retiring any old wrapping key.

## Author review, restoration and reconnect receipts

Account → Private drafts exposes a paginated catalogue for the current author and facility. Every row is reauthorized; unavailable contexts are withheld. An explicit per-draft export decrypts only that author's currently permitted input and includes no recovery keys. This is not the separate post-account-closure export path.

Explicitly discarded drafts can be restored within the existing 30-day window after fresh review. Restoration uses the exact discarded revision, retains its ciphertext and wrapped key, and cannot overwrite a newer active draft for that editor. A successful restoration is private input only; it does not send, approve, charge, accept terms, or apply an AI suggestion. Expired drafts remain retained pending coordinated disposition.

The browser checks authenticated, content-free discard receipts on open/reconnect. An IndexedDB transaction removes only a matching draft ID, snapshot revision and write ID. Different offline revisions, archives, completion receipts and unknown/foreign contexts remain retained. Lost or unverified acknowledgment never authorizes erasure. This protocol does not prove all devices or all branches have been accounted for.

## Remaining activation prerequisites

Classification is approved. The local implementation now includes known device/branch inventory, private and accepted/shared source references, author exports and a separate frozen account-closure export, immutable disposal proposals with revalidation, and paired ciphertext/wrapped-key backup evidence records. These controls preserve unresolved dependencies and do not establish that every source, device or backup has been inventoried in the deployed environment.

Remaining prerequisites are deployed backup/restore evidence with the applicable wrapping keys, verified coverage and reconnect disposition for the actual devices and branches, and resolution of holds and shared-source dependencies for the exact proposed manifest. Operator-supplied backup metadata is not live restore proof. Coordinated physical disposal and key retirement remain unimplemented and separately unauthorized; no purge timer, object deletion, complete remote erasure or key destruction is claimed. The inventory continues to report coordination requirements instead of deleting expired candidates.

This increment does not establish production activation. Do not release the integrated form build until the recovery service is operationally ready; protected submissions otherwise remain blocked before official mutation.
