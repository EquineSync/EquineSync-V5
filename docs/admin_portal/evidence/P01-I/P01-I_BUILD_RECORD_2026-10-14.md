# P01-I build record: horse-view minor-owner flag (F-P01A-1)

Builder: Claude Code. Reviewer: Codex. Technical review is not Founder acceptance. Built 14 Oct 2026 on a branch from `main` `f226afe` under the packet `PACKET_P01-I_F-P01A-1.md` (revision 2) and the Founder's instruction of 14 Oct: keep the fix scoped to the missing `minor_status` projection and its response/audit behaviour; preserve the existing classification policy.

## The defect

`core/horse_ledger_grants.horse_owner_user` projected `{_id, id, role, barn_id, email, full_name}`. `core/platform_assist.horse_view` computes `includes_minor_data = _is_minor_data(owner)` from that projected row, so the flag was always false for a minor owner. The flag drives the Assist UI warning and the audit classification of the read (`routes/admin_portal/assist.py`, `record_access(... includes_minor_data=view["includes_minor_data"])`).

## The change (one field)

| File | Change |
|---|---|
| `backend/core/horse_ledger_grants.py` | `horse_owner_user`'s inclusion projection gains `"minor_status": 1`; a two-line comment states why. Nothing else |
| `backend/tests/test_assist_query_projection_p01a.py` | `OWNER_LOOKUP_PROJECTION` gains only `minor_status` (used by QL-5 and the real-server assertion; both assertions and all secret checks kept) |
| `backend/tests/test_assist_horse_minor_owner_p01i.py` (new) | acceptance cases MI-1..MI-6 and a classifier policy table |
| `core/platform_assist._is_minor_data` | **unchanged** (Codex R-D01). Policy on a present owner row: `minor_13_to_17`, `under_13`, explicit `unknown` → true; `adult` → false; absent / null / empty → false |
| The helper's other caller, `horse_ledger_grants.request_removal` → `owner_account_standing` | reads only `role`, `barn_id` and `id` from the owner row; behaviour unchanged (pinned by a test) |
| Response shape | the owner summary in the horse view is still filtered to `USER_SUMMARY_FIELDS`; `minor_status` reaches the classifier, not the response (pinned) |

Data change: none. Rollback: revert the commit.

## Acceptance cases → tests

| Case | Test | Result |
|---|---|---|
| MI-1 minor owner → response flag true | `test_horse_view_flags_a_minor_owner_in_the_response_and_the_audit[minor_13_to_17]` | PASS |
| MI-2 audit metadata flag true | same test (captured `core.audit.record` kwargs, `admin.assist.read.horse`) | PASS |
| MI-3 adult control → both false | `[adult]` | PASS |
| MI-4a explicit `unknown` → both TRUE | `test_mi4a_explicit_unknown_status_classifies_as_minor_data` | PASS |
| MI-4b absent / null / empty / blank → both false | `test_mi4b_absent_null_or_empty_status_on_a_present_owner_is_not_minor_data` (4 cases) | PASS |
| MI-4c `under_13` → both true | `[under_13]` | PASS |
| MI-5 projection inclusion-only, no `USER_SECRET_FIELDS` / `SENSITIVE_KEYS`, no SENTINEL in response, audit or logs | `test_mi5_owner_lookup_projection_is_inclusion_only_and_names_no_secret`, `test_mi5_direct_helper_call_sends_the_projection_and_returns_no_secret` | PASS |
| MI-6 real MongoDB: command listener shows the new projection; minor flag true | `test_mi6_real_mongodb_sends_the_projection_and_flags_the_minor_owner` (local MongoDB 8.0.26; fails in CI if MongoDB is absent, per `conftest`) | PASS |
| Policy pinned independently of the projection | `test_classifier_policy_table_is_unchanged` | PASS |
| Other caller unaffected | `test_other_caller_account_standing_ignores_minor_status` | PASS |

The fakes apply projections (the P01-A `_Rec` wrapper), so a true flag in these tests is true because the field was requested, not because the fake returned a full row.

## Real-MongoDB evidence

`P01-I_REAL_MONGO_PROJECTION_2026-10-14.json`, produced by `p01i_real_mongo_capture.py` (stored beside it) against a temporary database on local MongoDB 8.0.26, dropped afterwards. It records the `find` commands the server received for the owner lookup (`projection: {_id: 0, id: 1, role: 1, barn_id: 1, email: 1, full_name: 1, minor_status: 1}`, three times: two horse views and one direct helper call), that all five `users` finds were inclusion-only and secret-free, the minor owner's view flagged true, the adult's false, the owner summary fields in the response, the six raw fields returned to the helper, and no SENTINEL in any view. Fixtures synthetic; no secret value is stored.

## Regression

| Suite | Result |
|---|---|
| `test_assist_horse_minor_owner_p01i.py` + `test_assist_query_projection_p01a.py` | 24 passed |
| `test_equinesync_admin_console.py`, `test_horse_ledger_grants.py`, `test_service_register_and_stead.py`, `test_platform_role_isolation.py` | 29 passed |
| `test_admin_portal_*.py`, `test_horse_*.py`, `test_assist*.py`, `test_minor*.py` (`-m "not live"`) | 244 passed |
| flake8 (`--extend-ignore=E501`) on the new test file | clean; `horse_ledger_grants.py` shows five E127 continuation warnings that all exist on `main` (my edit keeps the file's own style) |

**Mutation check:** with the one projection field reverted, 9 tests fail (MI-1, MI-4c, the adult control's projection pin, MI-4a, both MI-5 tests, MI-6, QL-5 and the P01-A real-server assertion); with it, all pass. File restored and `cmp`-verified.

## Limits

- The flag follows the owner found by `_horse_owner_id` (the first populated `OWNER_FIELDS` entry); horses with no owner field still report false, as before.
- Only the horse view changes. The account and facility views already classified minors (admin-console tests) and are untouched.
- No staging run is part of this packet; the real-MongoDB evidence is local.

## Not implied

Founder acceptance of P01-I, APG-01 closure, MFA policy (D-03), any staging-role restoration, production promotion.
