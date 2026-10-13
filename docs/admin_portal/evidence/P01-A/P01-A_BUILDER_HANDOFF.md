# P01-A builder completion handoff (plan Section 13 template)

```text
Gate / task / packet / section review IDs:
  APG-01 / ADM-002 / P01-A rev 2 / RV-02, RV-B, RV-H, RV-04, RV-07, RV-08
  Builder: Claude Code. Reviewer: Codex.
Basis:
  Built under the recorded immediate-secret-repair basis (plan s.10 / s.2; the
  P01-A packet's early-start block). APG-00 is PASSED with Founder acceptance
  (D-11, D-13, 13 Oct 2026; records branch claude/admin-portal-apg-00,
  df60d8c). No merge, promotion or deployment authority is claimed.
In-scope capability; excluded or still-disabled capability:
  In: Assist user reads Q1-Q4 use inclusion-only projections; Q5 preserved;
  barn and subscription reads use explicit projections; scrub() defence in
  depth. Out: ticket linkage (P01-B), audit durability (P01-E), Assist access
  roles (P01-H/D-02), operator UI (ADM-011).
Repository, baseline SHA, integrated SHA and environment:
  rianray2012-coder/EquineSync-V5; branch claude/admin-portal-p01a from
  origin/main b4ee8ef; code commit a17054e (integrated revision for review);
  evidence/handoff in the following commit. Local only: worktree
  .claude/worktrees/admin-p01a, local mongod 27017, Python 3.11 venv.
Provider mode / app platform / relevant configuration version:
  none exercised; web API only.
Prerequisite gate records and task dependencies:
  ADM-002 depends on ADM-001 (met; APG-00 PASSED).
Changed files and schema/migration impact:
  backend/core/platform_assist.py (projections, SCRUB_KEYS, docstring);
  backend/tests/test_assist_query_projection_p01a.py (new). No schema,
  migration or data change.
```

## Diff summary (`git diff b4ee8ef a17054e`)

- `platform_assist.py`:
  - imports `USER_SECRET_FIELDS`;
  - adds `SCRUB_KEYS = SENSITIVE_KEYS | USER_SECRET_FIELDS | {"hash"}`;
  - adds `_inclusion()`, which raises at import on any forbidden field or an empty list;
  - adds `SUMMARY_PROJECTION`, `ACCOUNT_VIEW_FIELDS`/`ACCOUNT_PROJECTION`, `MEMBER_PROJECTION`, `BARN_VIEW_FIELDS`/`BARN_PROJECTION` and `SUBSCRIPTION_VIEW_FIELDS`/`SUBSCRIPTION_PROJECTION`;
  - replaces `{"_id": 0}` with these on the users reads (`search_accounts`, `account_view`, `horse_view` trainer, `facility_view` members) and on the barns/subscriptions reads (account, horse and facility views).
- New test module as described in its docstring.

## Acceptance case → check → expected → actual

| Case | Check | Expected | Actual |
|---|---|---|---|
| QL-1 search | recorded users projection | inclusion-only, `_id:0`, no forbidden | PASS (11 keys) |
| QL-2 account | recorded users projection | ACCOUNT_PROJECTION | PASS (18 keys) |
| QL-3 horse trainer | recorded users projection for `trainer_id` | SUMMARY_PROJECTION | PASS (11 keys) |
| QL-4 facility members | recorded users / barns / subscriptions projections | MEMBER / BARN / SUBSCRIPTION | PASS (13 / 30 / 29 keys); `subscription_source.billing_provider` still `stripe` |
| QL-5 owner lookup | recorded projection | unchanged `{_id:0,id,role,barn_id,email,full_name}` | PASS |
| QL-6 | every constant safe; `_inclusion` refuses each forbidden field and `()`; a projection naming no field is rejected | refuse | PASS |
| Server level | pymongo `CommandListener` on real MongoDB: every `find` on `users` | safe inclusion projections; the raw server document for FX-U-SECRET has only allowed keys | PASS (14 keys returned, none forbidden) |
| Response / log | 4 endpoints through the real router (SUP, reason given); audit payloads; `caplog` | no `SENTINEL-` anywhere; support fields present; `profile.notes` Stripe id redacted | PASS, both with projections applied and with projections ignored (scrub only) |
| Denial | no reason; customer caller | 422; 403 | PASS |
| Regression | `test_equinesync_admin_console.py` (incl. `test_assist_strips_secrets_and_flags_minor_data`) | unchanged | PASS |

## Raw results

Integrated revision `a17054e`, worktree, local mongod, `DB_NAME=equinesync_test`:

```text
pytest backend/tests/test_assist_query_projection_p01a.py backend/tests/test_equinesync_admin_console.py -rA
  -> 16 passed (11 new + 5 existing)
pytest test_assist_query_projection_p01a.py test_equinesync_admin_console.py test_admin_portal_admin1.py
       test_admin_portal_admin7a.py test_admin_portal_admin7a2.py test_admin_portal_route_lock_guard.py
       test_platform_role_isolation.py test_role_scoping_audit_batch1.py test_owner_sees_everything.py
       test_identity_e5b.py -m "not live"
  -> 132 passed, 23 deselected (live-only)
flake8 --max-line-length=120 on both changed files
  -> new test file clean; platform_assist.py one E501 at :377, pre-existing (main :324);
     the change removed the other pre-existing E501 (main :231)
```

**Mutation check (do the tests catch the defect?).** I temporarily restored `{"_id": 0}` on the account and member reads, ran the tests, then reverted:

```text
FAILED test_ql2_account_view_reads_the_user_with_the_account_projection
FAILED test_ql4_facility_view_reads_members_with_the_member_projection
FAILED test_projections_reach_the_server_and_mongodb_returns_no_secret
PASSED test_responses_..._[projection-applied]        <- scrub still hides the secrets
PASSED test_responses_..._[projection-ignored-scrub-only]
3 failed, 8 passed
```

The response-level tests **cannot** detect a full-row read; only the query-level and server-level checks can. Two builder defects were found and fixed during this check:
1. The projection-safety helper first accepted `{"_id": 0}`, which is a full-row read.
2. The fake's projection emulation treated `{"_id": 0}` as an empty inclusion.

**Projection captures:** `P01-A_projection_captures_2026-10-13.json`. It is raw, captured at `a17054e` with a clean tree, and holds the fake-DB recordings and the server `find` commands for all four views. It contains no sentinel values.

## Findings and limits for the reviewer

1. **F-P01A-1 (outside this packet; recorded, not fixed).** The preserved owner lookup (`horse_ledger_grants.py:579`) does not project `minor_status`, so `horse_view`'s `includes_minor_data` is false even when the owner is a minor. The packet requires Q5 unchanged. Proposed: a separate small packet adds `minor_status` to that projection, with a test.
2. **Behaviour change: field narrowing.** The account view now returns only `ACCOUNT_VIEW_FIELDS` instead of every non-secret field. Fields support might have seen before are no longer returned: for example `phone`, legacy `membership_tier`/`subscription_status`, `stripe_connect_*`, `signup_source`, `suspended`/deletion timestamps. Barn and subscription views are narrowed to their lists the same way. This is the minimum-necessary intent of the plan, but the reviewer should confirm that no support workflow depended on a dropped field. Extending a list is a one-line change.
3. **Scope note.** The barn projection is applied to the barn reads in the account and horse views too, not only the facility view, so the three stay consistent.
4. **Not verified:** staging response specimen (packet step, pending), deployed behaviour, durable audit (audit is monkeypatched in these tests), MFA.

```text
Rollback/compensation: revert a17054e (no data change).
What was deployed, if anything: nothing. Not merged.
Recommended next dependency-ready packet: after Codex review, P01-B (ADM-004)
or P01-C (ADM-003 part 1), which need no open decision.
```
