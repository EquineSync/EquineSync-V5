# P01-B build record: account-to-ticket linkage (ADM-004, S5)

Builder: Claude Code. Reviewer: Codex. Technical review is not Founder acceptance. Built 14 Oct 2026 on a branch from `main` `4b5af4c` under `PACKET_P01-B_ADM-004.md` and the Founder's instruction of 14 Oct.

## The defect

`POST /api/support/tickets` stores the requester as `submitter_user_id`; the Assist account view joined tickets on `user_id`, `created_by_user_id` and `requester_user_id`, which nothing writes. Every ticket raised through the live form was therefore missing from its account (fixture FX-T-NEW). The P01-A staging specimen seeded its ticket with `submitter_user_id` too, so the staging account view's `support_tickets` was an empty list on 13 Oct.

## The change

| File | Change |
|---|---|
| `backend/core/platform_assist.py` | `TICKET_REQUESTER_FIELD`, `TICKET_REQUESTER_LEGACY_FIELDS`, `TICKET_REQUESTER_FIELDS`, `TICKET_LIMIT`; `ticket_requester_id()`; `tickets_for_user()`; `account_view` calls `tickets_for_user`. Projection `{"_id": 0}` unchanged; the 200 limit now counts eligible tickets (see R-413-01 below) |
| Writers, admin support routes, response shape | unchanged |
| `backend/tests/test_assist_ticket_linkage_p01b.py` (new) | TL-1..TL-7 |

Rule: one `$or` over the four requester fields; the cursor is scanned and a row is kept only if `ticket_requester_id(row) == user_id`, where the canonical field wins over any legacy field; the scan stops once 200 eligible tickets are collected or the cursor is exhausted. A ticket therefore belongs to exactly one account, and rows that belong to someone else never consume the limit.

**Codex R-413-01 (at `1da92b9`):** the first build fetched at most 200 candidates and filtered afterwards, so conflicting legacy rows could consume the cap and hide a valid ticket (Codex measured: 200 or 201 conflicts ahead of one valid ticket → 0 returned; 1 conflict + 200 eligible → 199). Corrected by scanning the cursor for eligible tickets; TL-8, TL-9 and TL-10 pin the 199 / 200 / 201 boundary and the genuine cap on the fake and on real MongoDB. Codex's own probe (`reviews/codex_pr413_rework_1da92b9_2026-10-14/ticket_cap_real_mongo.py`) re-run against the corrected tree on local MongoDB 8.0.26 returns the expected count in all five cases (199/1 → 1, 200/1 → 1, 201/1 → 1, 1/200 → 200, 0/201 → 200), no wrong-owner row, no `_id`; its hard-coded assertion of the defective counts therefore fails and `counterexample_confirmed` is not set. Stored as `codex_ticket_cap_probe_rerun_after_fix_2026-10-14.json` (the `head` it records is the last commit, `1da92b9`; the run used the working tree carrying the fix, which is the next commit).

## Acceptance cases → results

| Case | Test | Result |
|---|---|---|
| TL-1 FX-T-NEW through the real support route, once on its account | `test_tl1_a_ticket_raised_through_the_support_route_appears_once_on_its_account` | PASS |
| TL-2 FX-T-OTHER excluded from the same-named account, once on its own | `test_tl2_a_same_named_persons_ticket_is_not_on_the_other_account` | PASS |
| TL-3 legacy `user_id` / `created_by_user_id` / `requester_user_id` rows | `test_tl3_a_legacy_row_appears_once_on_the_right_account` ×3 | PASS |
| TL-4 canonical + legacy once; contradictory row on the canonical account only | `test_tl4_canonical_field_decides_and_a_row_appears_once` | PASS |
| TL-5 query shape, projection, scrub | `test_tl5_query_shape_projection_and_scrub` | PASS |
| TL-6 real MongoDB (8.0.26, local) | `test_tl6_real_mongodb_returns_each_ticket_once_and_excludes_the_others` | PASS |
| TL-7 precedence | `test_tl7_requester_precedence` | PASS |
| TL-8 199 / 200 / 201 conflicts ahead of one canonical and one legacy valid ticket | `test_tl8_conflicting_rows_never_consume_the_limit` ×3 | PASS |
| TL-9 cap counts eligible only: 201 → 200, 1 conflict + 200 → 200, exactly 200, 199 | `test_tl9_the_returned_ticket_cap_counts_eligible_tickets_only` ×4 | PASS |
| TL-10 real MongoDB boundary and cap | `test_tl10_real_mongodb_boundary` | PASS |

The test fakes return each matching row once (as MongoDB does); the P01-A recording wrapper captures the query; the support route runs for real against a fake collection given an `insert_one` that returns an `inserted_id`.

## Real-MongoDB evidence

`P01-B_REAL_MONGO_TICKET_JOIN_2026-10-14.json` (script `p01b_real_mongo_capture.py`, `SHA256SUMS.txt`): seven seeded rows; the `support_tickets` `find` the server received for each account, filter `{"$or": [{"submitter_user_id": …}, {"user_id": …}, {"created_by_user_id": …}, {"requester_user_id": …}]}`, projection `{"_id": 0}`; account 1 returns `t-canonical, t-user_id, t-created_by, t-requester, t-both`, account 2 returns `t-contradictory, t-other`; each id once; the contradictory row on the canonical account only; no `_id` in any response. Temporary database, dropped afterwards. (The server command carries no limit; the 200 eligible-ticket cap is applied while scanning the cursor.)

## Regression

| Suite | Result |
|---|---|
| `test_assist_ticket_linkage_p01b.py`, `test_assist_query_projection_p01a.py`, `test_equinesync_admin_console.py` | 33 passed (after R-413-01) |
| `test_admin_portal_*`, `test_assist*`, `test_support*`, `test_gate7_pilot_support_runbook.py`, `test_role_scoping_audit_batch1.py`, guards, role isolation, capture-script tests (`-m "not live"`) | 214 passed (after R-413-01) |
| flake8 `--extend-ignore=E501` on the changed files | clean |

**Mutation check** (`platform_assist.py` restored and `cmp`-verified after each): canonical field dropped from the join (the S5 defect restored) → 6 tests fail; canonical-wins filter removed → 2 fail; legacy aliases dropped → 4 fail (plus the console suite's legacy ticket); the `1da92b9` post-fetch filter restored → 5 fail (TL-8 ×3, TL-9 one-conflict case, TL-10).

## Limits

- One live intake path exists today; "each supported intake path" is that route plus the three legacy field names found on older rows. No other writer of `support_tickets` exists in the backend.
- The account view's `support_tickets` list is the surface; the chronological timeline is ADM-012.
- Legacy rows show no requester in the admin support roster (it reads `submitter_user_id` only); unchanged here, noted for ADM-014.
- No staging run is part of this packet.

## Not implied

Founder acceptance of P01-B, APG-01 closure, MFA policy (D-03), staging-role restoration, production promotion.

## Review, merge and acceptance (15 Oct 2026)

| Item | Value |
|---|---|
| Codex | REWORK R-413-01 at `1da92b9`; correction resolved at `55adc8f`; **APPROVED at `9837076`** (rebased onto `00db965`; `backend/` identical to `55adc8f`). Packs: `reviews/codex_pr413_rework_1da92b9_2026-10-14/`, `reviews/codex_pr412_approval_75e9411_pr413_delta_55adc8f_2026-10-15/`, `reviews/codex_pr413_approval_9837076_2026-10-15/` |
| Merge | squash auto-merge pinned to `9837076` after the Founder's GitHub approval; merged as `aa74b00`, single parent `00db965`, `git diff 9837076 aa74b00` empty |
| Founder | "Founder accepts P01-B / ADM-004 at 9837076 within the reviewed scope and documented local-test limitations" (15 Oct 2026), recorded as D-18. ADM-004 complete |
| Retained follow-up | legacy rows show no requester in the admin support roster: under ADM-014 |
| Not implied | staging verification, APG-01 closure, D-03, production promotion |
