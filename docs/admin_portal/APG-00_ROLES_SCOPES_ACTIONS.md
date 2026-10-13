# APG-00 / ADM-006: roles, scopes, actions and allow/deny acceptance cases

Gate APG-00 · Task ADM-006 (depends on ADM-001) · Section reviews RV-04, RV-07, RV-10 · Baseline `b4ee8ef` (source findings verified at `fcf03c3`; no cited file changed)

The per-endpoint matrix is `APG-00_ROUTE_ROLE_ACTION_MATRIX.csv`: **100 rows**. That is 94 platform-gated `/api/admin/*` endpoints (portal 47 = 36 GET / 10 POST / 1 PATCH, matching the route lock at `backend/tests/test_admin_portal_route_lock_guard.py:135`); `/api/seed` and two barn-scoped `/api/admin/*` operator routes, listed so their paths are not mistaken for platform routes; and three product routes outside `/admin` whose behaviour changes for a platform role (`/api/minor-contact-restrictions`, `/api/subscriptions/checkout` founder-proof mode, `/api/pulse/today`). **The `proposed_target_allowed` and `proposed_risk_tier` columns are proposals.** They change no code and take effect only through an APG-01+ packet with Founder acceptance.

**Inventory boundary (R-04).** A row is included when an HTTP endpoint (a) is under `/api/admin/`, or (b) changes its authorization or response for a platform role. The (b) set comes from a sweep at `b4ee8ef` of `backend/routes` and `backend/core` for `has_platform_role`, `is_platform_admin`, `require_platform_role`, `in PLATFORM_ROLES`, `platform_role(` and direct `platform_role` field reads. Product-route hits: `pulse.py:346`, `subscriptions.py:667`, `minor_contact_restrictions.py:33`, `trainer_billing_packages.py:863`, `provider_care_reminders.py:221`, `service_provider_payments.py:720`; all are in the matrix. Cross-cutting, non-endpoint hits are recorded but not listed as rows:
- `core/tenancy.py:114,187` and `core/account_route_context.py:37,51`: a platform role bypasses the disabled-facility gate on every barn-scoped route.
- `core/account_context.py:165,173`: a descriptive `platform_context` flag, set from any non-empty value. It has no authorization effect at the baseline, but it does not fail closed like `has_platform_role`.

Fields that only label the actor in audit/ledger records (`admin_billing_actions.py`, `support.py:89`, `billing_seats.py`) do not change behaviour. The frontend is out of this boundary (see F-06-12).

## 1. Role model as built (recorded, not proposed)

| Fact | Source | Authority |
|---|---|---|
| Five platform roles on `user.platform_role`: `super_admin` (SA), `platform_admin` (PA), `support_admin` (SUP), `billing_admin` (BA), `read_only_auditor` (AUD) | `backend/core/permissions.py:95-107` | FD-2026-09-09-31, FD-2026-09-20-28 |
| Barn role `admin` (Barn Admin) never grants platform access; unknown/empty values fail closed | `permissions.py:108-115`; `test_admin_portal_admin1.py:91,149` | FD-2026-09-20-28 PA rules |
| No HTTP route sets `platform_role`; only `scripts/bootstrap_platform_admin.py` writes it, with an `admin.platform_role.bootstrap` audit row | `test_platform_role_isolation.py:91,136` | FD-2026-09-20-28 |
| **Founder-only provisioning (ADM-006 acceptance item):** the named Founder address is SA since 25 Sep 03:16:22Z; the former shared company address is `none`; the UAT-R1 platform account is AUD for Cowork attestation reads | FD-2026-09-24-32 record (Directive 24 done) | FD-2026-09-24-32; FD-2026-09-25-35 |
| AUD may read the holders page and the Users view, and mutates nothing | `users.py:210`; FD-2026-09-25-35 | FD-2026-09-25-35 |
| SR-01: secret fields excluded at the query, one shared serializer denylist | FD-2026-09-24-32 | recorded standing rule |
| SR-04: production-writing scripts run only from `release/production` code | FD-2026-09-29-40 | recorded standing rule |

Not verified in this packet: the live set of production platform-role holders. That needs a read of `/admin/portal/platform-roles` from the Founder's or the auditor's session (no production query was made). The record above comes from the decision log, not a live read.

## 2. Findings against the plan's Section 4 target (all source-level at `fcf03c3`)

| ID | Finding | Evidence | Severity for the admin build | Owning task |
|---|---|---|---|---|
| F-06-1 | Two mutating endpoints write **no audit**: `POST /admin/billing/dunning/tick` (can trigger a reinstatement-fee charge) and `POST /admin/subscriptions/email-pass` (sends customer mail) | `admin_billing_actions.py:661-667`; `subscription_emails.py:25` | High (money/message without attribution) | ADM-005 |
| F-06-2 | `SECTION_CAPABILITIES` (`admin_portal/_helpers.py:42-70`) is served to the UI but enforced server-side only for `horses`. APIs are wider than the section map: BA reads Users; BA/SUP/AUD read Approvals; BA/AUD read Facilities. `_helpers.py:280-282` claims the facilities map is enforced, which it is not. `test_admin_portal_admin4.py:96-110` locks 200 for all five on facilities. | as cited | Medium (least-privilege drift; customer metadata to BA) | ADM-006 → APG-01/02 packet |
| F-06-3 | Legacy `/api/admin/billing/*` reads (7), `grant-facility-access` and `email-pass` require **both** barn `role=="admin"` (`require_capability("admin:access")`, which has no platform bypass, `permissions.py:171-179`) **and** a platform role. The comment at `admin_billing.py:193` says "Platform roles only". Test fixtures build platform users from `BARN_ADMIN` (`test_role_scoping_audit_batch1.py:15-18`), which hides this. The portal UI does not call these reads today. | as cited | Medium (an employee without a barn admin role is wrongly denied; a staffer's customer role becomes part of platform authorization) | ADM-006 → APG-01 packet |
| F-06-4 | Most per-surface denials (`_require_*`, `_check_user_mutation_allowed`, `_require_platform_billing_authority` via `has_platform_role`) raise 403 **without** a `permission.denied` audit; only `require_platform_role` failures are audited | `permissions.py:124-143`; surfaces as cited | Low-Medium (denial visibility) | ADM-005 |
| F-06-5 | Unaudited reads outside the portal: all `admin_billing.py` GETs, review-queue GETs, retention GETs, 9 billing-action GETs (KYC, fee tiers, barn fee revenue) | matrix | Medium (plan H: sensitive reads audited) | ADM-005 |
| F-06-6 | High-impact writes with no operator reason: suspend, reactivate, approve, facility PATCH/reenable, support status/assign, grant-facility-access, retention apply, payouts backfill, dunning tick | matrix | Medium | ADM-016 |
| F-06-7 | **No MFA requirement or step-up for any platform role.** MFA is opt-in per user (`routes/auth.py:755+`); no admin route checks enrolment or recency, including SA-only destructive actions and money movement | grep of permissions/tenancy/admin routes | High (plan Section 3I) | ADM-003 |
| F-06-8 | `"ops_admin"` appears in two allowlists but is not a platform role, so it never matches | `provider_care_reminders.py:221`; `service_provider_payments.py:720` | Low (dead code; signals an unrecorded intended role) | ADM-006 |
| F-06-9 | BA's audit-log scope covers only four `admin.portal.read.*` prefixes, so BA cannot see `admin.billing.refund/void/credit` rows for its own actions | `audit_logs.py:73-81` | Low-Medium | ADM-006 |
| F-06-10 | Two approval paths set different statuses: portal approve sets `role_status="active"`, review-queue sets `"approved"`; `grant-facility-access` requires `"approved"`. SUP may approve/reject in the review queue but not in the portal. | `users.py:380`; `admin_review.py:33,75`; `admin_billing.py:494` | Medium (workflow inconsistency) | ADM-006 → ADM-016/017 |
| F-06-11 | Route lock covers only `/admin/portal/*`; ~48 other platform endpoints have no drift lock beyond batch 1's 13-route list | `test_admin_portal_route_lock_guard.py` | Low-Medium | ADM-006 → APG-01 packet |
| F-06-12 | Frontend has no per-section route guard; a direct URL renders the page and relies on the API 403. Permissions placeholder makes no API call. `AdminLogin` ignores `?redirect=`. | frontend sweep | Low (API is the boundary; matches plan "hidden nav is never authorization") | ADM-047 |
| F-06-14 | The minors route `GET /api/minor-contact-restrictions` has three branches (`routes/minor_contact_restrictions.py:32-66`): guardian, barn `ADMIN_READ_ROLES`, and **any platform role**. The platform branch returns existence-only rows (never the reason) for the caller's **effective authorized barn** (`list_for_admin`, `core/minor_contact_restrictions.py:163-167`). That barn is `users.barn_id` resolved at request time (`core/auth.py:116`, with the legacy `primary` fallback), or a barn named by `X-Active-Barn` only when the caller holds an active membership there (`core/active_barn.py:48-63`, called at `core/auth.py:121-122`). There is no arbitrary cross-barn selector. No reason requirement; audit not inspected. **Any restriction proposed here applies to the platform branch only; the guardian and barn branches are preserved unchanged** (AC-06-24..26) | as cited | Low (platform role treated as a barn reader of its effective barn) | ADM-006 → ADM-041 |
| F-06-15 | `GET /api/pulse/today` gives every recognised platform role a platform branch (`routes/pulse.py:346`) with global counts over all `users`, all `barns` rows, open owner requests and open ledger alerts (`:167-187`), with no audit and no population filter. This is aggregate-only (no identities). It inherits the E-07-1 inflation; query-failure behaviour not inspected | as cited | Low-Medium (data truth on a daily surface) | ADM-009, ADM-020 |
| F-06-13 | Stale comments/docstrings: `portal.py:15` (46/35), `test_platform_role_isolation.py:8` (holders "super_admin only"), `AdminLogin.jsx:5`, `AdminFacilities.jsx:5`, `AdminBilling.jsx:3`, `AdminPlatformRoles.jsx:1-4`, `lib/permissions.js:87` | as cited | Cosmetic | any touching packet |

## 3. Proposed target policy (PROPOSED: for Founder decision D-02)

Principle: the server enforces one capability map per action, and the same map feeds the Permissions page (plan 3I). The proposal keeps the five role strings and changes only where the current API is wider than the existing section map, or where Section 4 limits apply:

1. Make `SECTION_CAPABILITIES` server-enforced for reads (closes F-06-2). Exception: keep BA on Subscriptions/Billing/Reports, and add BA's own `admin.billing.*` audit rows to its audit scope (F-06-9).
2. Replace `admin:access` on legacy billing routes with platform-only gates (F-06-3), matching the comment's stated intent.
3. Money actions (refund/credit/void): SA and BA. PA loses money movement (Section 4: "No automatic permission to change … financial limits"). Amount limits wait on D-04.
4. Destructive/critical actions (tenant-reset, retention apply, legal-hold lift, dunning tick, grant-facility-access) stay SA-only, or SA+PA where noted, and are **blocked under sole operation until a recorded sole-operator procedure exists** (plan Section 4, D-05).
5. Every platform session requires MFA; sensitive and critical actions require step-up (F-06-7, ADM-003; detail is D-03).

Items 1–2 narrow access and would change existing tests that lock the wider behaviour (`test_admin_portal_admin4.py:96-110`, batch 1 fixtures). The plan requires those tests to be changed deliberately, not bypassed.

## 4. Allow/deny acceptance cases (ADM-006 acceptance item)

Fixture identities are defined in `APG-00_FIXTURES.md`. "Current" is the expected result at the baseline from source reading (not yet executed). "Target" is the expected result after the owning packet. A case where Current ≠ Target is a known defect, not a test to make pass against today's code.

| Case | Actor (fixture) | Request | Current | Target | Owning task |
|---|---|---|---|---|---|
| AC-06-01 | `FX-U-CUST-OWNER` (no platform role) | `GET /api/admin/portal/me` | 403 + `permission.denied` audit | same | ADM-006 |
| AC-06-02 | `FX-U-BARN-ADMIN` (barn `admin`, no platform role) | `GET /api/admin/portal/users` | 403 + denial audit | same | ADM-006 |
| AC-06-03 | `FX-U-BARN-ADMIN` | `GET /api/admin/billing/overview` | 403 (platform gate) | same | ADM-006 |
| AC-06-04 | `FX-P-SA-NOBARN` (SA, barn role `horse_owner`) | `GET /api/admin/billing/overview` | **403 "Admin only"** (F-06-3) | 200 | APG-01 packet |
| AC-06-05 | `FX-P-BA` | `GET /api/admin/portal/users` | **200** (F-06-2) | 403 | APG-01/02 packet |
| AC-06-06 | `FX-P-AUD` | `GET /api/admin/portal/facilities` | **200** (F-06-2) | 403 | APG-01/02 packet |
| AC-06-07 | `FX-P-AUD` | `GET /api/admin/portal/platform-roles` | 200 | 200 | ADM-006 |
| AC-06-08 | `FX-P-PA` | `GET /api/admin/portal/platform-roles` | 403 + denial audit | 403 | ADM-006 |
| AC-06-09 | `FX-P-SUP` | `POST /api/admin/billing/subscriptions/{id}/refund` | 403 (no denial audit, F-06-4) | 403 + denial audit | ADM-005 |
| AC-06-10a | `FX-P-AUD` | money, user-state and configuration mutations: `POST …/refund`, `…/credit`, `…/void`, `POST /api/admin/portal/users/{id}/suspend`, `PATCH /api/admin/portal/facilities/{id}`, `PUT …/fee-tier`, `POST /api/admin/retention/legal-holds` | 403 (per-surface guards; mostly **no** denial audit, F-06-4) | 403 + denial audit | ADM-005 |
| AC-06-10b | `FX-P-AUD` | `POST /api/admin/retention/run` with `apply: false` (dry run) | **200**: any platform role may dry-run (`routes/retention.py:71-78`); the run **persists a `retention_runs` row and a `retention.dry_run_completed` audit row** (`core/retention.py:488-492`) | proposed: SA PA only (dry runs write records and reveal retention candidate counts; D-02) | ADM-041 (policy), P01-H (enforcement) |
| AC-06-10c | `FX-P-AUD` | `POST /api/admin/retention/run` with `apply: true` | 403 (`_APPLY_ROLES` SA PA, `retention.py:31,73`) | 403; apply SA-only under sole-operator procedure (D-05) | ADM-041 |
| AC-06-10d | `FX-P-AUD` | mixed customer/platform routes (e.g. `POST /api/subscriptions/checkout`) | governed by the **customer** branch for the auditor's own workspace; the platform role adds nothing unless founder-proof mode is on and the role is a billing role | unchanged; not a platform mutation | n/a (product route) |
| AC-06-11 | `FX-P-PA` | `POST …/refund` | **200** | 403 (D-02) | ADM-016/031 |
| AC-06-12 | `FX-P-SUP` | `GET /api/admin/portal/assist/accounts/{FX-U-SECRET}?reason=ticket-123` | 200, response **contains** `mfa_recovery_hashes`, `mfa_trusted_devices[].hash`, `mfa_pending_secret`, `session_version` (S3/S4) | 200 with none of the `USER_SECRET_FIELDS` sentinels at any depth | ADM-002 |
| AC-06-13 | `FX-P-SUP` | same without `reason` | 422 `assist_reason_required` | same | ADM-002 |
| AC-06-14 | `FX-P-SA-MFA` (MFA enrolled) | sign in at `/admin/portal/login` | **stalls; no code prompt** (S9) | challenge then portal | ADM-003 |
| AC-06-15 | `FX-P-SA-NOMFA` (not enrolled) | any `/api/admin/portal/*` | 200 (F-06-7) | denied until enrolled (D-03) | ADM-003 |
| AC-06-16 | any platform role | request to set `platform_role` via signup/invite/profile | ignored/refused | same | ADM-006 |
| AC-06-17 | `FX-P-SA` | `POST /api/admin/tenant-reset` with `APP_ENV=production` | 403 | same | ADM-006 |
| AC-06-18 | `FX-P-PA` acting on `FX-P-SA` | `POST /api/admin/portal/users/{sa}/suspend` | 403 | same | ADM-006 |
| AC-06-19 | `FX-P-SA` | `POST /api/admin/portal/users/{self}/suspend` | 403 (self-action) | same | ADM-006 |
| AC-06-20 | `FX-P-BA` | `GET /api/admin/portal/audit-logs?action=admin.billing.refund` | **no rows** (F-06-9) | own billing rows | APG-01/02 packet |
| AC-06-21 | suspended `FX-P-SUP` with a live token | any portal call | 401 (`core/auth.py:102`) | same | ADM-006 |
| AC-06-22 | `FX-P-SUP` after `session_version` bump | any portal call with old token | 401 (`core/auth.py:105`) | same | ADM-006 |
| AC-06-23 | `FX-P-BA` | `GET /api/admin/portal/reports/export.csv` | 200 + export audit | 200 + export audit; formula cells neutralised | ADM-043 |
| AC-06-24 | guardian of a linked student (no platform role) | `GET /api/minor-contact-restrictions` | 200, own students' rows **with** reason | unchanged (preservation) | ADM-006 |
| AC-06-25 | `FX-U-BARN-ADMIN` in `FX-B-1` | same | 200, `FX-B-1` rows, existence only | unchanged (preservation) | ADM-006 |
| AC-06-26 | `FX-P-AUD` with home barn `FX-B-1` and header `X-Active-Barn: FX-B-2` without a membership in `FX-B-2` | same | **403 `NOT_A_MEMBER`**: the whole request is refused in the auth dependency before the route runs (`core/active_barn.py:58-59`); without the header, rows are limited to `FX-B-1`, existence only | proposed: 403 for AUD on the platform branch (D-02); guardian/barn branches unaffected | ADM-006 → ADM-041 |
| AC-06-27 | `FX-P-AUD` | `GET /api/pulse/today` | 200 platform branch, global counts | 200; counts exclude non-customer populations and show unavailable on query failure | ADM-009 |
| AC-06-28 | `FX-U-CUST-OWNER` | `GET /api/pulse/today` | 200 own owner/facility cards; **no** platform card | unchanged | ADM-006 |

Many current-state cases are already covered by existing tests (`test_admin_portal_admin1.py`, `test_platform_role_isolation.py`, `test_refund_void_credit_authority.py`, `test_role_scoping_audit_batch1.py`, `test_equinesync_admin_console.py`). APG-01 packets map each case to an existing or new test and record the run on the integrated SHA.
