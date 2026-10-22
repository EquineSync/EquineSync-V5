# Codex review handoff — PR #465 (P01-D, ADM-003 part 2: the privileged session under D-03), head `bddc7152bed8bed366f8c913bcb69f187ee8b1b2`

Date: 19 October 2026. Builder: Claude Code. Technical review requested; auto-merge **off**. Founder GitHub approval comes last.

| Identity | Value |
|---|---|
| PR | https://github.com/rianray2012-coder/EquineSync-V5/pull/465 |
| Head | `bddc7152bed8bed366f8c913bcb69f187ee8b1b2` (one commit) |
| Base / main | `65b550e8affae2f99d3e55cdf04797b611efa783` (the #464 merge; tree identical to your approved `91da197`) |
| Packet / record / runbook | `docs/admin_portal/PACKET_P01-D_ADM-003.md`; `evidence/P01-D/P01-D_BUILD_RECORD_2026-10-19.md` (+ `SHA256SUMS.txt`); `PLATFORM_MFA_RECOVERY_RUNBOOK.md` |
| Stored pack | `reviews/codex_pr464_approval_91da197_2026-10-19/` from the delivered ZIP (the resident `/private/tmp` copy had gone): 25 / 25 checksums, 26 members. The separately delivered markdown was not byte-identical to the pack's `REVIEW.md` (the pack's own manifest is the record). |

## What to review (D-03 (1)–(6))

1. **`backend/core/privileged_session.py`** (new): `open_session` (row for platform-role holders; claims for everyone), `evaluate` (enrolment → row by `sid` + user → revoked → 12 h absolute from `auth_time` → 30 min idle from the row → factor proof; expiry revokes the row), `enforce` (absent verdict = refusal; 403 with `X-Privileged-Session: <code>`; audited `permission.denied`, capability `admin:privileged_session`), `enforce_step_up` (`admin:step_up`), `ok`, `touch_activity` (fire-and-forget, `NON_ACTIVITY_PATHS` = the health poll), `record_step_up`, `revoke` / `revoke_all`, indexes.
2. **The two current-user dependencies** (`core/auth.get_current_user`, `routes/auth.make_current_user_dependency`) attach the verdict for platform-role holders only; `core/helpers.USER_SECRET_FIELDS` and the specimens script's forbidden set keep it off every response.
3. **The gate**: `core/permissions.require_platform_role` → `enforce` + `touch_activity` after the role check (72 call sites); the four custom `has_platform_role` gates (`admin_billing_actions._require_platform_billing_authority`, `trainer_billing_packages` resync, `provider_care_reminders` run [step-up], `service_provider_payments` run); the product platform branches (`pulse`, `minor_contact_restrictions._is_admin`, the founder-proof checkout branch) and the bypasses in `core/tenancy.py` (`_require_active_facility`, and `_gate`, which evaluates from the token because it runs before the user dependency) and `core/account_route_context.py` fall back to the member branch. PD-18 scans the source for any platform check not routed through `enforce` / `ok` / `evaluate`.
4. **`routes/auth.py`**: `_issue_session(amr)`; login ignores a device token for a platform role (`auth.login.mfa_device_ignored`); `mfa_verify` records `otp` / `recovery` and never issues a device token to a platform role; **`POST /auth/mfa/step-up`**; enrol / confirm / disable: a platform role needs `enforce_step_up` to replace or turn off (first enrolment open; `sign_in_again` flag; disable revokes every session); refresh carries `session_claims` (stored on the refresh token record) forward; logout / logout-all revoke; the two sign-up paths open a `pwd` session; `/auth/me` adds `privileged_session {ok, code, step_up_at, auth_time}`.
5. **Step-up set**: `enforce_step_up(user)` inserted after the role check in the 16 D-08 fail-closed handlers (8 in `admin_billing_actions.py`, `subscription_emails.manual_email_pass`, `admin.tenant_reset`, `retention` run-apply / place_hold / lift_hold, `admin_portal/users.suspend_user`, `admin_portal/facilities.disable_facility`; the editor aliases call the wrapped handlers) and `provider_care_reminders.run_now`.
6. **Recovery**: `scripts/reset_platform_mfa.py` (`main(argv, db=, out=)` injectable; exit codes 2 / 3 / 4 / 5; dry run default; `--apply` clears the four factor fields, bumps `session_version`, revokes this user's refresh tokens and privileged sessions, writes `auth.mfa.reset_by_operator` with before / after facts; prints no secret) and the runbook (A: vault code → replacement within the window; B: operator reset → password sign-in → enrolment → sign-in with a code). PD-12 / PD-13 / PD-14.
7. **Admin shell**: `AdminLayout.jsx` (`usePrivilegedSessionSignal`: interceptor while mounted, tolerant of partial API mocks; `EnrolmentRequired` with `MfaCard`; `SessionEndedNotice` with redirect back; `StepUpDialog` over the shell; the health poll paused while a code shows) and `StepUpDialog.jsx` (code → `/auth/mfa/step-up`; "repeat the action"; no retry).
8. **Fixtures**: `backend/tests/privileged_session_support.py` (`proven_verdict()`; `establish_privileged_session(db, uid)` for real databases); 82 literals in 36 in-process suites; `_admin_session` in admin2 / 3 / 4 / 4b / 5 / 6 / 7b and 15e's `_mint_user`; admin3 `test_user_detail_returns_generic_404` and admin4b `test_r1c_…` (the "known role still bypasses" clause) now establish a session, because D-03 (2)–(3) supersede the bare-role bypass; the specimens script test's `OPERATOR`.

## Measured results (19 Oct)

| Run | Result |
|---|---|
| `backend/tests/test_privileged_session_p01d.py` (real app over local Mongo) | **18 passed** |
| P01-D + identity (MFA) + P01-E + P01-F + P01-G + the 36 fixture-edited suites + tenancy + minor-contact + route-lock + service-register / mascot guard + brand-spelling tests, one run | **750 passed**; the specimens script test failed 3 before its fake operator carried the verdict, **33 passed** after |
| Live-API suites against a local uvicorn (admin2, 3, 4, 4b, 5, 6, 7b, 15b, directive23, the two 15e cases) | 347 passed, 7 failed: 2 `STRIPE_API_KEY` (environmental), 3 seeded `primary` barn absent from this database (environmental; F-P01D-5), 2 superseded-rule cases → updated; re-run of those two with admin2 and admin6: **71 passed** |
| Frontend (CI Jest command): admin pages, auth context, MFA card, customer login MFA | **154 passed** (new suite 10) |
| `check_brand_spelling.py --root .` | 812 files, 0 violations |
| whitespace (CRLF allowance; review archives excluded) | clean |
| backlog | 54 unique tasks, CRLF, 27 columns, complete gate membership |
