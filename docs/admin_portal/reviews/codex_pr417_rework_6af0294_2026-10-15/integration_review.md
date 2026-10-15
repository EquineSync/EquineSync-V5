# PR417 integration observation review — 6af0294

Base: `353c20005d5664adb0d462a5310ad194e2ce3951`; reviewed head: `6af0294ba1f31c49629b1347c0404abae04a4937`. Repository inspection was read-only. Exact-source functions were executed only with fake in-memory collections and stubbed audit/authorization dependencies, without application startup, providers or database connections.

## Required correction: P2 — use the actual ledger success status

`backend/routes/admin_portal/integrations.py:94` and `:168` select `processing_status: "processed"`, but the subscription ledger producer declares `STATUS_OK = "ok"` at `backend/routes/subscriptions_webhook_handlers.py:40` and finalizes a successful dispatch using that constant at `:354-355`; `_finalize` writes the status and completion time at `:361-366`. The new health decisions at `integrations.py:131-133` and `:188-190` now require the timestamp returned by those impossible-success queries. Consequently a configured service with real successful billing events and no retries is reported as `configured_unobserved`, and the observation timestamp remains absent.

The offline probe called the actual finalizer with its source-defined success constant, then passed the resulting row through the exact current integration readers. Both Stripe and Webhooks returned `configured_unobserved` and null `last_successful_event_at`. Changing only the fake row's status to `processed` made both readers return `healthy`. New test OZ-10 at `backend/tests/test_admin_portal_observed_vs_zero_p01g.py:282-294` uses that nonproducer status, so it cannot catch the contract mismatch.

Correct both readers to the producer's actual success contract and update the fixtures to realistic emitted records; prove successful rows are observed, empty ledgers stay unobserved, and retry/read-failure cases remain attention/unavailable. Preserve the distinction between event creation time (`event_created_at`) and processing/observation time (`processed_at`) when naming the selected timestamp.

Classification: the impossible timestamp query already existed, but this patch newly makes it determine the configured-unobserved versus healthy result. This blocks acceptance of the new observation-label behavior; it is not a newly broken webhook processor.

## Confirmed boundaries, not additional introduced blockers

- The `SCHEDULER_ENABLED` configuration source at `integrations.py:195-210` is inherited and does not control the real background loops. For example, task materialization and notifications start under `DISABLE_TASK_MATERIALIZER` / `DISABLE_NOTIFICATIONS` at `backend/core/lifespan.py:529-550`, while subscription email and dunning use their own flags at `:679` and `:709`. Evaluating all 12 actual startup predicates shows `SCHEDULER_ENABLED=false` still permits every loop when its disable flag is absent; setting the unrelated flag true while all 12 disable flags are true reports configured even though none of these loops is enabled. Removing the old healthy label is an improvement, but this card cannot establish effective worker configuration. No actual tasks were launched by the probe. Follow-up can display real per-loop configuration or explicitly label the aggregate as unknown; introducing a global scheduler control would be separate product work.
- No freshness window is implemented in `health_label` (`_observations.py:78-89`); it tests whether an observation exists, as the packet describes. It cannot prove current provider reachability or continued webhook delivery. No extra threshold is proposed in this scoped review.
- The readers cover the subscription `billing_events` ledger, not all Connect/store webhook ledgers. This is inherited coverage. Resend pending-queue reads and the Jobs flag have no delivery/heartbeat proof; keeping them unobserved is conservative.
- Read failures correctly produce unavailable/null in the exercised paths; retryable status rows correctly produce attention. `_observations.py` introduces no additional actionable defect found in this review.

## Evidence

`integration_probes.py` and `integration_probes.json` contain 12 local cases: producer-success schema, empty ledger, count-read failure, retry attention and nonproducer control for both Stripe and Webhooks, plus two scheduler-configuration contrasts. The original probe needed one harness-only repair to supply the finalizer's `SUMMARY_MAX_CHARS` constant; all 12 then executed successfully. This is not a claim that the required behavior passes: the producer-success cases deliberately record the defect above. Parent owns full test/build/browser verification and final PR acceptance.
