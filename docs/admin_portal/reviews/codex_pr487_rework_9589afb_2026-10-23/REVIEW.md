# Codex review — PR #487 / P01-E2 at 9589afb

**Verdict: REWORK.** Two P2 runtime findings block technical approval. The CI fixture repair is sound; all six published checks pass. Green CI does not cover the reproduced uncertain-write and seed-reset failures below. Keep auto-merge off.

Date: 23 October 2026. Reviewer: Codex, with independent action, policy and test-fixture reviews. Technical review only; no Founder acceptance, ADM-005 completion, APG-01 closure, permission change or staging/production authority.

## Exact artifact and scope

- PR: https://github.com/rianray2012-coder/EquineSync-V5/pull/487
- Reviewed head: `9589afbc8c91e5f5ce094033a7551a32180bfb02`.
- Base/current main: `e19b538c7907c6d3d770d3162ea94e00f8db482b` at the recorded final check.
- Head tree: `ec72c511e0b280b486011055621e08fba6adc59b`.
- Review covers the complete P01-E2 diff from main, including the `64ef710` implementation and the final `9589afb` CI repair. It is not an approval carried from another head.
- All 38 changed files in the extracted source were checked byte-for-byte against the reviewed Git objects. All eight runtime modules, changed tests and maintained records were inspected. Controlling decisions, permission matrix, permissions implementation and privileged-session policy remain unchanged.
- Published state: OPEN, MERGEABLE, CLEAN, GitHub review decision APPROVED, auto-merge null. GitHub's existing approval is separate from this Codex REWORK verdict. Four CI jobs plus two Vercel entries are successful. Snapshot time is in `evidence/final_identity_ci.json`.

## Blocking findings

### R-487-01 — P2: canonical actions do not reconcile uncertain writes or make retries safe

Location: `backend/routes/admin_portal/support.py:309–318`; financial corroboration at `backend/routes/admin_billing_actions.py:1421–1441` and its early no-op return at 1414–1416. Supporting mechanism: `core/audit.required_action` generates a fresh action ID per call, while the atomic editor proof is installed only by the separate editor-command context.

The newly adopted D-08a contract requires a stable action identity, safe before/after evidence, uncertainty reconciliation and no repeated effect on retry (`decisions/founder_decisions_2026-10-18/FOUNDER_DECISIONS_APPROVED.md:92`). Wrapping a direct canonical write with an intent/outcome pair labels an error as uncertain, but does not satisfy the remaining contract.

Two independent synthetic HTTP reproductions use the real routes and real audit context manager:

1. **Support note:** the update appends a note and then loses its acknowledgement. The first POST returns 500, with one note already stored and an uncertain audit outcome. The identical retry, including the same `Idempotency-Key`, returns 200, appends a second note and creates a second audit identity. The header is not currently a supported contract; its identical value demonstrates that it provides no protection. The substantive failure is that the canonical route exposes no stable retry/reconciliation contract at all. AE-6 tests the editor alias only.
2. **Fee-tier assignment:** the provider changes from standard to pro, then the update acknowledgement is lost before the ledger is written. The first request returns 500. The retry sees the desired tier and returns 200/noop, with zero ledger rows and only the first intent plus uncertain outcome. It neither resolves the original action nor preserves the old value in a completed before/after record.

This is an incomplete implementation of the newly approved audit contract, not a claim that duplicate-note behavior first appeared in this PR.

**Repair:** give the canonical execution a durable actor/action/target/payload identity and an effect proof that cannot be separated from the domain write, or route it through the same supported command contract. Retain the identity in an uncertain response and provide read/reconciliation without replay. Refuse identity reuse with changed input. Handle an uncertain landed financial write before treating the desired current state as a fresh no-op. Inventory the other newly classified canonical mutations for the same gap; do not weaken the approved guarantee in the records.

**Regression evidence required:** canonical HTTP lost-ack, delayed-write, retry, concurrent retry and changed-payload cases; one effect and one stable action identity; uncertainty remains held until durable evidence resolves it; missing ledger/outcome completion is reconciled without repeating the domain effect. Preserve existing permissions, step-up and note-body privacy.

Evidence: `evidence/actions/probe_actions.py`, `probe_results.json` (`canonical_note_lost_ack`, `fee_tier_ack_loss_no_reconciliation`).

### R-487-02 — P2: the seed reset deletes its own required intent

Location: `backend/routes/admin.py:101–106`, invoking `backend/seed_data.py:21–31`.

The new wrapper acknowledges `admin.seed.intent`, then invokes the actual seeder. Its reset collection list contains `audit_log`, so it deletes that intent, the preceding `admin.seed.attempt`, and earlier audit history. The route then writes an orphan success outcome and returns `audit_intent_recorded: true`. The new adjacent comment also claims the attempt row stays. A crash after the audit deletion would leave neither the required intent nor a subsequent outcome.

Reproduced through the actual seed endpoint and actual `run_seed`, with an explicit synthetic development configuration and in-memory database: HTTP 200; only `admin.seed` remains; zero intent and attempt rows. A separate refusing-store control returns 503 before reset effects. Production denial and the default-disabled flag remain intact; this is a supported nonproduction maintenance-path defect, not a production-execution claim.

**Repair:** preserve immutable audit history across the reset or store its durable intent outside the reset scope. The post-reset outcome must link to an intent that survives. Recreating the intent after destruction does not meet the pre-effect requirement.

**Regression evidence required:** run the actual seeder through the endpoint, preserve a pre-existing audit row plus this operation's intent/attempt/outcome, test an interruption after the destructive boundary, and retain production/default-disabled/refused-store controls.

Evidence: the endpoint reproduction in `evidence/actions/`; independently confirmed by `evidence/policy/probe_seed_endpoint.py` and `probe_seed_intent.py` (when present, companion JSON files hold the measured output).

## Nonblocking corrections to include with the repair

### N-487-01 — state coverage at the measured route grain

The 29 approved action routes are **20 canonical routes + 9 aliases**, not 18 + 11. AE-5 drives eighteen canonical routes; the shared practice fee-tier route and `/api/seed` are absent. Add actual seed coverage for R-487-02, state how the shared helper is covered, and correct packet/build-record counts. AE-2/AE-3 iterate all 45 read templates, but many placeholder detail targets return 404/422; that is not evidence of 45 successful data reads each followed by a failed-store denial. Keep the narrower measured claim or seed the remaining positive paths. The uniform router gate and exact mapping passed review.

### N-487-02 — retain the real rewrap service's safe counters

At `backend/routes/retention.py:128`, the primitive-only filter drops the actual service's nested `counts` dictionary. The actual `rewrap_batch` probe returned `counts: {already_current: 1}` while the linked audit outcome contained no counters, contrary to the comment. The AE-5 stub uses a different flat shape. Preserve an explicit allowlist of integer counters (for example rewrapped, held, already_current, key_unavailable and changed_during_rotation), without plaintext, ciphertext or key material; test the real return shape. Per-record rotation receipts remain a separate source of evidence, so this note is not a third blocker.

## Independent verification

| Check | Measured result / boundary |
|---|---|
| Repaired six suites plus their three imported suites | **169 passed, 1 skipped**; skip is the opt-in real-Mongo concurrency case; fake apps, no global lifespan or network |
| Negative control, keep fixtures but make their audit inserts fail | **16 expected failures, 40 passes**, precisely the original 4/6/2/1/2/1 breakdown; confirms fixtures do not bypass the audit gate |
| P01-E durability plus AE-1 in the isolated fixture run | **39 passed, 9 skipped**; Mongo-dependent cases explicitly skipped in that run |
| Complete new P01-E2 suite on dedicated local Mongo | **7 passed**; real assembled application/router, independent loopback database, lifecycle/background jobs disabled, external sockets blocked; no external attempts observed |
| Adversarial action probes | Both blockers reproduced; fee-tier corroboration and nested rewrap-counter loss also reproduced |
| Policy mapping | Exact 77: 45 reads / 29 actions / 3 routine reads; previous P01-E classes unchanged, 112 disjoint total; five outside routes and sixteen F-PM-4 exclusions match records |
| Stored checksums | Founder decisions **9/9**, archived #483 approval **11/11**, P01-E2 build record **1/1** |
| GitHub checks | All six successful on exact head, as recorded in the final snapshot |

Counts above are separate runs, not a deduplicated grand total. No whole backend suite, frontend suite or build was rerun locally; current GitHub CI supplies that gate evidence. The CI repair changes only module-local function-scoped acknowledging stores plus its record/checksum, preserves assertions/capture stubs and restores `audit.db` through monkeypatch.

## Return to Claude

Keep auto-merge off. Fix R-487-01 and R-487-02 under the existing D-08/D-08a authority, carry N-487-01/02 with that substantive repair, and return the new exact head and base with measured regressions. No new Founder policy decision is needed to repair these two contract failures. F-PM-4's sixteen unclassified routes remain explicit separate work; this review does not invent their classes or close ADM-005. Recheck current main and CI on the returned head. Do not arm or merge based on this report.

Builder files, repository state and GitHub settings were not changed. All runtime verification used synthetic local inputs; no staging, provider or production request was made. The dedicated review Mongo process was shut down after the tests.
