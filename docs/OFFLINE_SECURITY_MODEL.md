> V5 operating reference, re-verified against the V5 source on 8 Sep 2026. The V4 archive remains the record of the original phase evidence; this file carries only what the current proofs and contract tests read.

# Offline security model

EquineSync is online-first with limited field recovery (RF15). The security model for the
small amount of local state that exists:

- Local device storage is a convenience layer only. The queued-write outbox
  (`equinesync_offline_action_queue`, task complete / skip / bulk complete) and form drafts
  hold only what the user typed; nothing in them is authoritative.
- The backend remains authoritative for every record. A queued action is applied only when
  the server accepts it, with the same permission, tenancy, and idempotency checks as a live
  request; a rejected action is surfaced, never silently applied.
- Do not duplicate tokens into offline queues. Session tokens live where the auth layer keeps
  them and are never copied into queue entries, drafts, or logs.
- Admin surfaces remain online-only. The admin portal, billing, provider payments, documents,
  and every safeguarding surface make no local copies and queue no writes.
- Conflict review must show safe summaries. When a queued action lands on a task that changed
  meanwhile, the review shows task title, time, and outcome only; never notes, medication,
  health, or owner data.
- Sensitive workflows (medication logs, incident reports, owner requests, provider visit
  notes, DocuSign documents, billing checkout) stay online-only; the RF15 registry pins them.
