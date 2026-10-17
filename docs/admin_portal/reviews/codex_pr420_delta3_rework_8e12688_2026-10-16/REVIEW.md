# Codex review: PR #420 at 8e12688 — REWORK

Date: 16 October 2026, America/Chicago. Evidence timestamps are UTC.  
Exact head: `8e126880f12f3cbfb1c3d40a558e48314940d497`  
Base: `5612d7ed27af3d08cdb01491d417361507cfd627`  
Compared with: `feba025`, the unchanged rebased patch of previously reviewed `b7d1026`.  
PR: [EquineSync-V5 #420](https://github.com/rianray2012-coder/EquineSync-V5/pull/420)

**REWORK: three blocking corrections. Keep auto-merge off.** Most of the previous defects are now corrected. D03 remains open for a narrower credit-currency retry case; D08 remains open for audit identity across repeated reconciliations; the final branding change introduces D10. All three are P2 technical corrections, requiring no new Founder policy decision.

This review is not Founder acceptance of P01-E, ADM-005 completion, APG-01 closure, staging verification or production authorization. The 77 unresolved classifications remain outside this technical approval boundary.

## Disposition of prior findings

| Item | Result at this head |
|---|---|
| D01 — exclusive ownership and stale-owner fencing | **Resolved for the reproduced boundary.** Lease-version CAS admits one stale-snapshot claimant; old owner tokens cannot replace a newer result or summary. Eight concurrent real-Mongo ledger writers produce one keyed row. |
| D02 — cached/direct provider evidence | **Resolved for the prior cases.** Wrong-amount cached credits stay insufficient on repeated reconciliation; direct pending/failed/missing-field refunds no longer become settled local refunds. |
| D03 — immutable operation binding | Refund payment rollover and full-amount drift cases are corrected. **Open for currency when context was pinned but the first provider request was not yet persisted**, below. |
| D04 — derived refund status race | **Resolved for the reported race.** Conditional status writes retain `refunded` after concurrent refunds total the payment; real-Mongo route/GET responses are 200. The five-attempt convergence limit remains documented. |
| D05 — replay/no-op ordering | Preserved; submitted regression passes. |
| D06 — explicit unknown audit status/editor recovery | Preserved; six relevant source/test files are byte-identical to `b7d1026`; the new committed AD-33 also passes. |
| D07 — BSON receipt serialization | **Resolved.** Normal real-Mongo credit POST, operation GET and same-ID replay all return 200; one provider effect, one ledger row, no nested internal `_id`. |
| D08 — reconciliation audit result | After-context timing and single-reconciliation persistence are fixed; AD-39 passes. **Repeated reconciliation and concurrent GET recovery remain incorrect**, below. |
| D09 — unsupported AD-33 claim | **Resolved.** AD-33 now exists, executes the claimed recovery transitions and passes; collection finds 43 tests. The records explicitly correct the earlier false claim. |
| Earlier classification/free-text fixes | Preserved. Independent checks retain totals 4 required reads / 18 required actions / 13 routine / 77 unresolved / 5 outside; stored and replayed receipts omit free text. |

## Blocking findings

### R-420-D03 — P2: use the pinned credit currency when constructing the first provider request

Location: `backend/routes/admin_billing_actions.py:1033-1035`, with context pinned at `1019-1022`.

`pin_context` retains the currency of the first attempt, but `credit_params` still reads the current subscription's currency. If the first attempt fails after context persistence and before provider-request persistence, a later retry builds a new request from mutable subscription data rather than the stored binding. This is separate from the now-correct reuse of an already stored provider request.

**Independent real-router reproduction with a synthetic provider:** start with USD; fault the required audit-intent insert. The route returns 503 with USD context persisted, no provider request persisted and no provider call. Change the subscription currency to EUR, restore the audit store and submit the identical operation ID/intent. It returns 200 with one synthetic provider effect, while the operation contains context currency USD and provider-request currency EUR. The committed ledger belongs to that inconsistent operation.

**Required:** construct the request from the pinned context, including currency, even when no previous provider request exists. Validate that the provider evidence belongs to that binding. Test a pre-provider audit refusal followed by a source currency change; preserve the binding or explicitly refuse before another effect. Keep the corrected refund-target/amount behavior.

This proves the request/binding mismatch locally; no real Stripe request was made or accepted. Stripe's balance transaction object identifies both its amount and currency, so currency is part of the monetary result, not a display label. [Stripe Customer Balance Transaction object](https://docs.stripe.com/api/customer_balance_transactions/object).

Evidence: `evidence/actions/test_action_delta.py`, `action_probe_summary.json`, and action logs; case `pinned_credit_currency_drift_DEFECT`.

### R-420-D08 — P2: bind audit recovery to the exact attempt/reconciliation and fence GET repairs

Locations: `backend/core/audit.py:456-458`; `backend/routes/admin_billing_actions.py:736-749`; reconciliation claim at `backend/core/operations.py:527-531`.

`outcome_by_operation` selects the first row matching operation, action and phase. An operation can have several attempts and several reconciliations. A new reconciliation also retains the previous `reconcile_audit` summary; GET trusts any saved non-null status, and writes recovered summaries using only the operation ID. These paths can substitute an old acknowledged audit for the current reconciliation's missing audit.

**Two sequential fault schedules, through the real routes:**

1. Reconciliation A returns insufficient evidence and persists its audit outcome.
2. The provider evidence becomes valid. Reconciliation B completes the operation, but its audit outcome insert and summary save fail. Its direct response correctly reports B's own action ID and `audit_outcome_recorded:false`.
3. GET and replay report A's earlier `audit_outcome_recorded:true` alongside the final succeeded operation. This happens both when A's summary remains on the operation and when both summary writes were lost and the broad lookup recovers A's audit row.

**A third, concurrent schedule:** pause a GET after it reads A's audit result. B completes and stores its correct false summary. Resume the GET: its `_id`-only update overwrites B's newer false summary with A's true summary. All three schedules use one synthetic provider invocation per operation and do not repeat the money effect.

**Required:** persist the current attempt/reconciliation audit identity before relying on it for recovery, recover that exact action, and keep earlier summaries as explicitly historical if retained. Missing current evidence must not be replaced by an earlier result. Conditional GET repairs must match the identity/version observed and must not overwrite a newer summary; refetch or leave uncertainty when the comparison fails. The attempt-level path should use its exact `audit_action_id` too. Sorting by timestamp alone cannot fix a missing latest outcome.

The builder's disclosed “first stored outcome” limitation does not make these false current-status claims acceptable. The issue affects reconciliation, not only the stated best-effort attempt history. Retain the corrected after-context timing and known false/null distinction.

Evidence: `evidence/audit/repro_repeated_reconcile_audit.py/.json/.stderr` and `repro_stale_get_overwrites_audit.py/.json/.stderr`. `AUDIT_DELTA_REVIEW.md` records the precise schedules.

### R-420-D10 — P2: restrict the branding exception to a whole machine key

Location: `scripts/check_brand_spelling.py:79`, introduced by `8e12688` after the main packet correction.

The new unanchored regex replaces an `equinesync:` identifier prefix inside arbitrary text. `machine=True` is also used for generic Python and JavaScript literals that can later be displayed. The rule therefore hides invalid display copy as well as the intended idempotency key.

**Independent source-only reproduction:** the base guard detects four malformed display strings—static `equinesync:your barn is ready` and interpolated `equinesync:{name} is ready`, each in Python and a rendered React heading. The new guard detects none of them. It also correctly permits the legitimate `equinesync:{action}:{operation_id}` machine key. The submitted test only protects text with a space immediately after the colon, missing both partial-match cases.

**Required:** recognize the complete supported machine-key shape or its actual machine-key context; do not erase a prefix from arbitrary copy. Add static and interpolated display-copy regressions for text after the identifier/dynamic segment. Preserve the existing idempotency-key bytes. This is review of the explicitly supplied extra guard change, not an expansion of the admin packet.

Evidence: `evidence/integrity/probe_brand_exception.py`, `brand_fixtures/`, `brand_exception_repro.json`, and its derived summary. The raw `count:5` means files scanned; the summary distinguishes five base findings from zero head findings (four lost display violations plus one intended machine-key exemption). The submitted 14-test suite and current 731-file scan both pass but do not cover this regression.

## Nonblocking notes to carry with the correction

- **N-420-D3-01 — audit HTTP status:** `core/audit.py:444` records status 200 on a normal context exit, even when the new direct-result response is 202, 409 or 502. Independent probes confirm the outcome enums are correctly pending/failed/uncertain and no forbidden local effect occurs; the HTTP status field is inconsistent. Align it with the final response while touching this audit code, or explicitly separate the field's meaning. This note alone is not the merge blocker. Evidence: `evidence/audit/repro_direct_audit_status.*`.
- **N-420-D3-02 — handoff identity/provenance:** the attachment's opening correction selects `8e12688`, but the internal head table and final arming paragraph still name `26460d5`. Use the full final head in the replacement handoff. Preserve the original review severities when quoting them (the previous review had D03 P1, D07 P2 and D09 P2); any reassessment should be labeled as such. No standalone records commit is needed for this tidy-up.

## Independent checks and evidence limits

| Check | Result |
|---|---|
| Focused backend, 22 modules at exact final head | **419 passed**, zero failures/skips; includes all 43 P01-E cases, money/authority, editor/onboarding/care recovery and document guards |
| Additional ownership/ledger probes | **3 passed**, real Mongo: one stale-snapshot winner, stale completion/summary refused, eight concurrent ledger writers yield one row |
| Additional preservation probes | **5 passed**: audit context isolation/cancellation, present/absent/unreadable readback, explicit unresolved alerts, classification inventory, free-text stripping |
| Money-path checks | Eight unique cases: seven verified corrections and one currency-drift reproduction. Initial run had seven passes plus one reviewer label-expectation failure; the corrected affected case passed separately. Both raw runs are retained. |
| Audit recovery checks | AD-39 passes; three additional routed schedules reproduce D08. Separate status-code probes support the nonblocking note. |
| Branding | Submitted suite **14/14**; current scan **731 files, zero findings**; four extra display-copy fixtures expose D10 |
| Rebase | Binary patch `6e6e18b..b7d1026` equals `5612d7e..feba025` byte-for-byte; the 37 inherited files are the base's branding changes |
| Late head movement | `26460d5..8e12688` changes only the two branding scripts and one build-record row; this review includes those changes |
| Stored previous pack | **42/42 checksums** verified; all **43 files** match the resident original review-pack directory; REVIEW.md matches the resident original source |
| Backlog | Only ADM-005's status, verification_status and technical_review_status cells change; whole-file diff noise is CRLF-to-LF normalization |
| Authored whitespace | Clean, excluding preserved review archives |

The delivered previous ZIP/Markdown in Documents were dataless when accessed. The original resident pack directory was available, so identity was verified against those exact files; this is not a fresh rehydrated-ZIP comparison. Archived originals were not rewritten.

The builder's full backend/frontend/build and mutation results are not restated as independently rerun here. The review uses the exact-head focused suite and targeted reproductions above. Six D06-relevant files are unchanged, so no redundant full frontend run was required. Mongo tests used local 8.3.4 and disposable databases; cleanup is recorded. Money providers were synthetic. A passing defect-observation test means it reproduced a bug, not that the product met acceptance.

The timestamped GitHub snapshot in `evidence/github_state.json` records the final head/base, checks and auto-merge state. No GitHub review/comment/approval, merge, provider operation, staging request, deployment or customer-data access was performed. The builder checkout and product source were left unchanged; review scripts and tests ran in isolated copies.

## Return for review

Correct D03's currency case, D08's exact audit identity/conditional repair, and D10's guard scope. Preserve the verified fixes, update the bounded records and return the exact resulting head with measured focused results. Keep auto-merge off. A new base or head requires review of that resulting artifact; this verdict provides no merge or acceptance authority.
