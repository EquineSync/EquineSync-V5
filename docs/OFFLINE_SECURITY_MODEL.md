> V5 operating reference. The original field-recovery reference was verified on 8 Sep 2026; the private-input distinction below was reconciled to the item-2 implementation on 14 Oct 2026. The V4 archive remains the record of the original phase evidence; this file carries only what the current proofs and contract tests read. Source implementation is not production activation evidence.

# Offline security model

EquineSync is online-first with limited field recovery (RF15). The security model for the
small amount of local state that exists:

- Local device storage is a convenience layer only. The submitted-action outbox
  retains the existing approved write allowlist; private unfinished-input recovery is
  a separate mechanism. Neither is an authoritative business record. Recovery does not
  enroll another action in the outbox or expand the RF15/D4 offline submission scope.
- The backend remains authoritative for every record. A queued action is applied only when
  the server accepts it, with the same permission, tenancy, and idempotency checks as a live
  request; a rejected action is surfaced, never silently applied.
- Do not duplicate tokens into offline queues. Session tokens live where the auth layer keeps
  them and are never copied into queue entries, drafts, or logs.
- Admin surfaces remain online-only. Official billing, provider-payment, document and
  safeguarding operations also remain online-only. They do not acquire an offline record cache or submitted
  write queue through private input recovery. Billing checkout and AI extraction/adoption
  still require their existing online authority, validation and explicit confirmation.
- QR-088–090 and IS-R01–10 permit protected private recovery for registered unfinished
  forms, including unconfirmed AI suggestions. The implemented adapter scope is recorded
  in [Everyday input recovery and explicit adult payers](EVERYDAY_RECOVERY_AND_PAYERS.md).
  Browser persistence contains encrypted snapshots; working keys and decrypted input stay
  in memory and are released only after current author, facility and subject checks.
  Restoring a private copy does not restore operational approval, submit, publish, notify
  or charge. This is not universal offline support for all editable surfaces.
- Conflict review must show safe summaries. When a queued action lands on a task that changed
  meanwhile, the review shows task title, time, and outcome only; never notes, medication,
  health, or owner data.
- Sensitive workflows (medication logs, incident reports, owner requests, provider visit
  notes, DocuSign documents, billing checkout) stay online-only; the RF15 registry pins them.

Private recovery activation requires configured durable key custody and a verified
retention/disposition mapping for snapshots, keys, conflicts and attachments, as specified
in [the activation prerequisites](EVERYDAY_RECOVERY_AND_PAYERS.md#activation-prerequisites).
A configured policy identifier alone does not implement a retention schedule. Existing
online-only actions and the submitted-write allowlist remain unchanged; this reference
does not authorize production recovery activation or invent an expiry duration.
