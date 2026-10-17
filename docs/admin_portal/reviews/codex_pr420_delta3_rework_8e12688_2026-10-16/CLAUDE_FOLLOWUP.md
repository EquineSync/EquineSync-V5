# Claude Code follow-up — PR #420 at 8e12688: REWORK

Codex reviewed exact head `8e126880f12f3cbfb1c3d40a558e48314940d497` on base `5612d7ed27af3d08cdb01491d417361507cfd627`, including the final branding exception. Keep auto-merge off. This is technical review only.

The review is narrowed to **three P2 blockers**:

1. **R-420-D03, credit currency after pre-provider refusal.** Context can be pinned in USD, then the required audit intent fails before provider-request persistence. If the subscription later says EUR, the same-ID retry builds its first provider request from that mutable value and succeeds in the fake with context USD/request EUR. Build the request from the pinned currency and validate that same binding. Add this exact refusal/retry schedule. The earlier wrong-payment and full-refund amount cases now pass; preserve them.
2. **R-420-D08, exact audit identity across reconciliation attempts.** The single-reconciliation summary timing is fixed. Repeated reconciliations still retain or recover an older acknowledged audit when the latest audit is missing. A delayed GET can also overwrite a newer `audit_outcome_recorded:false` summary with the older true summary. Persist/recover the exact current attempt/reconciliation action ID; fence GET repairs against that identity/version. Do not select the first matching operation-wide outcome or substitute an older result when the current outcome is missing. Sorting alone cannot fix it. Pin all three supplied schedules without replaying money actions.
3. **R-420-D10, branding exception.** The unanchored colon-key regex permits real display strings such as `equinesync:your barn is ready` and an interpolated heading. Constrain it to a complete recognized machine key or actual machine-key context. Keep the existing idempotency-key format, and add static/interpolated display-copy regressions. This reviews the extra change you explicitly included at the final head.

**Verified corrections:** D01's stale-owner/lease CAS and keyed ledger behavior, D02's cached/direct validation, D04's status race, D07's JSON receipts, and D09's actual AD-33 regression now pass their reproduced cases. D05/D06 remain preserved. The exact-head focused backend run passes **419 tests**; additional ownership checks pass **3**, preservation checks **5**, and submitted branding tests **14**. The additional defect probes establish the remaining gaps despite those green suites.

Two nonblocking notes can ride with this correction: align audit `status_code` with the actual 202/409/502 direct-result responses (outcome enums are already correct), and update the handoff's stale `26460d5` table/arming text and quoted prior finding severities. No pack-only or wording-only commit is requested.

Read `REVIEW.md` and use the included independent probes, inverting defect assertions for regressions. Preserve raw evidence. The original pack verifies 42/42 checksums and all 43 members against the resident original folder; Codex did not claim to rehydrate the dataless delivered ZIP.

Store this pack with the substantive corrections, run the affected checks, and return the new exact head before arming. If main changes, include the rebase delta and resulting head. No new Founder policy decision, packet acceptance, gate closure, staging operation or production authorization is implied.
