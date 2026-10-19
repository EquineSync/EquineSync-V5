# Codex review — PR #464, D-22 / D-23 and bounded discount follow-up

**Verdict: REWORK at `8b340900acf3f64c087393edf41cb282207ceffd`.**

19 October 2026. One P2 records finding remains. The discount correction passes this technical review; no runtime repair is requested. Keep auto-merge off and return the corrected head for a narrow delta review.

## R-464-01 — reconcile the current acceptance and completion records

**Priority: P2.** Primary changed location: `docs/admin_portal/HANDOFF.md:93`. Related locations: its current-state paragraph at line 5 and `docs/admin_portal/APG_GATE_REGISTER.csv:3` (APG-01).

This PR records D-22 accepting P01-E part 1 and D-23 accepting P01-F / completing ADM-008 within its reviewed scope. The decisions, packet headers and backlog agree. Two maintained records still contradict them:

- HANDOFF line 93 starts with P01-E and P01-F accepted under D-22 / D-23, then says **“P01-E's packet acceptance is not recorded.”**
- HANDOFF line 5 still contains **“APG-01 stays open on ADM-003 (part 2), ADM-005 and ADM-008”**, then later declares ADM-008 complete and lists only ADM-003 / ADM-005 as remaining.
- The APG-01 gate row omits the E/F technical approvals and packet acceptances, retains ADM-008 in its remaining-work clause, and lacks the corresponding E/F evidence references.

This is a completion-record defect in the purpose of this PR: following the gate register or current next-action list yields a different acceptance state from the decision log. The gate correctly stays open; the problem is the inconsistent packet/task state, not an unsafe gate closure.

**Minimum repair — two records files:**

1. In HANDOFF, remove or explicitly date as historical the obsolete P01-E acceptance sentence and earlier ADM-008 outstanding clause. Current state should consistently read: P01-E part 1 accepted under D-22, ADM-005 still in progress; P01-F / ADM-008 complete within D-23's scope; ADM-003 part 2 and ADM-005 remain before APG-01 closes.
2. In APG_GATE_REGISTER's APG-01 row, add the reviewed/merged P01-E and P01-F identities and their D-22 / D-23 packet acceptances. Add their evidence references and remove ADM-008 from the current remaining-work clause. Preserve all publication, population, resync/backfill and packet limitations.
3. Keep `gate_status=IN_PROGRESS`, gate-level acceptance `NOT_RECORDED`, gate testing/review status and release/deployment authorization unchanged. **Keep ADM-008 in `task_ids`: completed tasks still belong to their assigned gate.** Do not close ADM-005 or its P01-E2 / E3–E6 / P01-H follow-ups.

The reproduction is in `evidence/records_consistency_probe.json`; the independent records assessment is in `evidence/records_review.md`. No new Founder decision is required to reconcile these fields. The supplied D-22 / D-23 decisions already provide the scope.

## What passed

### Discount correction: N-461-D2-01 resolved

The only changed runtime function is `_recurring_money_fields` in `backend/routes/subscriptions_webhook_handlers.py`. The only changed test function is PR-17 in `backend/tests/test_recurring_revenue_p01f.py`.

The producer now chooses a nonempty subscription-level scope before applicability; subscription plus item scopes remain unknown. With no subscription-level discount, the customer scope must be observed. An item discount plus a nonempty customer scope returns `unknown:item_and_customer_unresolved`; an unobserved customer returns `unknown:customer_discounts_unobserved`. With observed-empty customer scope, the item-only branch can apply. No general stacking was added.

Independent controls preserve the original 10,000-cent other-product subscription-coupon case, subscription precedence, customer inheritance, unknown references, and stored repeating-coupon expiry. Modern and legacy coupon representations, list/singular customer scopes and missing/unobserved customer forms were exercised. Unknown results were checked through the downstream recurring-revenue contract, not only the producer's reason string.

**64 named controls passed.** A bounded **588-input differential** against the prior approved helper produced 60 changes, all confined to the intended item/customer or unobserved-customer boundary; zero unexpected changes. The primary reviewer reran the probe and received identical JSON. The probe uses actual candidate modules, synthetic objects, and a network-denial audit hook; zero network attempts occurred. This is not provider-response or invoice evidence and does not expand current resync coupon coverage.

### Records and integrity

- D-22 is tied to reviewed P01-E `8cb55cd`, merged `d77dac9`. It preserves ADM-005's remaining work.
- D-23 is tied to reviewed P01-F `9c7a108`, merged `5bccfb6`. It preserves the population/publication gate, ADM-054, missing-evidence/resync limits, item-discount coverage and the gross-amount limitation. It authorizes no customer-data resync, backfill or deployment.
- The review uses the Founder acceptance attribution supplied in the handoff. It does not independently retrieve the original builder conversation or turn that statement into future blanket acceptance. The new runtime correction is reviewed at this new head; the prior #461 approval is not carried forward to it.
- N-461-D2-02 now correctly names six customer-ID persistence sites. N-461-D2-03 correctly labels fixture population coverage as subscription rows classified through their billing workspaces.
- The stored #461 approval pack verifies **38/38 checksums**, and all **39 members**, including its manifest, are byte-identical to the resident original. Preserve the archived review's historical acceptance limits; do not rewrite them.
- The updated build-record checksum verifies. The backlog retains **54 unique tasks, 27 columns, UTF-8 BOM, CRLF and complete gate membership**; only ADM-005 and ADM-008 rows change.
- All 49 delta files match the exact-head Git blobs: ten authored files plus 39 stored-pack members. Authored whitespace is clean with the CRLF allowance and review archives excluded. No frontend source changes.

## Independent test results

| Check | Result |
|---|---|
| P01-F + P01-G + service-register/doc guards + route-lock guard + brand-spelling tests | **121 passed, 0 failed, 0 skipped**; four deprecation warnings |
| Independent discount controls | **64 passed**; downstream unknown/value assertions included |
| Bounded old/new differential | **588 inputs; 60 intended changes; 0 unexpected changes** |
| Brand scan | **810 active source files; 0 violations** |
| Stored pack and build-record hashes | Passed |
| Backlog structure / gate membership / authored whitespace | Passed |

The first focused run had 111 passes and ten brand-fixture failures because the disposable extraction lacked Babel dependencies. After linking the existing local `frontend/node_modules` into that extraction, the same 121 tests all passed. Both raw runs are retained; no source fix was made for this harness setup issue. The P01-F isolated local-Mongo cases ran without skips. No live API, staging, Stripe, production operation, full backend suite or local frontend suite/build was run for this review.

## Exact identity and GitHub snapshot

| Item | Value |
|---|---|
| PR | https://github.com/rianray2012-coder/EquineSync-V5/pull/464 |
| Head | `8b340900acf3f64c087393edf41cb282207ceffd` |
| Tree | `83442d2a7ef820d81ddd52f398fb11728499dc71` |
| Sole parent, base and current main | `5bccfb62364ec4c9e3d41bde605de7b0a491707a` |
| Snapshot | 19 October 2026, approximately 13:59 UTC |
| GitHub | OPEN, MERGEABLE, REVIEW_REQUIRED; auto-merge null |
| Checks | Five of six reported checks successful; backend known-failure non-regression gate still running. The required-check query likewise showed that backend check pending. |

CI is a separate merge condition; this review does not claim it finished. The shared checkout was not edited. No GitHub review, comment, approval, merge or provider mutation was made.

Return the corrected head and its narrow records delta. Keep the passing runtime correction and archived evidence unchanged unless a separate reason requires a change. After technical approval of that head, recheck head/base/main and required checks, arm pinned squash auto-merge under the standing process, and obtain the Founder's GitHub approval last. This report neither changes the supplied D-22 / D-23 packet acceptances nor closes APG-01.
