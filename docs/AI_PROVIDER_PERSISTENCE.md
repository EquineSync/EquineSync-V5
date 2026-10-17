# AI Responses storage and temporary File cleanup

This increment implements the bounded INT-35-AC013/018 request and cleanup
contract. It does not establish a deployed/provider proof or full acceptance.

All Responses requests made by `OpenAIDraftExtractor` explicitly set
`store: false`, including direct PDF and fallback paths. New jobs record
`responses-store-false-v1`; older jobs report `not_recorded`. This controls
ordinary Response application-state storage, not provider abuse-monitoring
retention or the retention of EquineSync private drafts and source objects.
See [OpenAI data controls](https://developers.openai.com/api/docs/guides/your-data).

The temporary provider PDF File lifecycle is embedded in the original private
job. Upload uncertainty is recorded before the upload; a returned File ID must
be durably bound to the exact job, source, author and barn before generation.
The File ID is never returned in the job projection, audit metadata or UI.
The original R2 source and accepted/shared records are not deleted by this
workflow. Their retention remains governed by `PRIVATE_RECOVERY_DISPOSITION.md`.

After the direct PDF generation attempt finishes, one cleanup attempt is made.
A successful response containing the exact File ID and literal `deleted: true`
records `confirmed_deleted`, meaning **provider acknowledgment**, not independent
verification of absence or erasure of every retained copy. A 404, malformed 2xx,
provider failure or timeout remains unconfirmed. See the
[File deletion reference](https://developers.openai.com/api/reference/resources/files/methods/delete).

If cleanup remains pending, the current author with AI access in the same barn
may explicitly call `POST /api/ai/draft-jobs/{job_id}/provider-file-cleanup`
with a stable `request_id`. The UI exposes this action and reads the exact
private job after an uncertain outcome. Each recorded request is replay-only;
it cannot trigger a second DELETE. A compare-and-swap claim serializes distinct
requests. Three total deletion attempts, including the initial attempt, are the
implementation safety ceiling. Each attempt has a 20-second outer timeout and
a 120-second durable lease. An expired claim permits another explicit request
against the same File, within the ceiling. No automatic retry or worker is added.

The retry does not extract, upload, alter quota counters, approve an AI output,
send a message or modify official records. Official-save transactions, versions
and authority remain unchanged. Cleanup status may remain pending after the
attempt ceiling; the UI directs the user to support review without claiming a
supported operator cleanup endpoint.

Unresolved boundaries are explicit:

- An upload acknowledgment or durable File-ID write may be lost. Without a
  verified recorded ID, cleanup remains unknown and no guessed ID is deleted.
- Running/in-use jobs cannot be cleaned by the retry route. Process-crash
  reconciliation and scheduled cleanup are separate future work; this does not
  satisfy INT-35-AC015's cancellation/scheduled-cleanup workflow.
- Historical jobs are not migrated, scanned, or retroactively declared clean.
- Provider account policy, real deletion outcomes and provider-side absence
  require separately scoped evidence. No zero-retention claim follows here.
- Local simulated tests are implementation evidence; original full acceptance
  cases remain Not run until controlled user workflow evidence is reviewed.
