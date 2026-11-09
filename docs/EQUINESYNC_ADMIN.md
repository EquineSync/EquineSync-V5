# EquineSync Admin: the employee console, assisted access, and the Admin / Barn Admin naming rule (FD-2026-09-09-31)

Status: `BUILT` (opening slice) — founder decision, 10 Sep 2026. The EquineSync admin surface exists so EquineSync employees and the founder can manage the platform, assist clients and other users, gain detailed insight into each feature's function and usability, and resolve users' issues, with the backend access needed to reach any account and any information on the platform. The rule is `backend/core/platform_assist.py`; the surface is `backend/routes/admin_portal/assist.py` inside the existing admin portal (`/admin/portal`, RF5's inventory); the pages are `frontend/src/pages/admin/AdminAssist.jsx` and `AdminFeatures.jsx`; the tests are `backend/tests/test_equinesync_admin_console.py`.

## The naming rule

"Admin" means an EquineSync employee holding a platform role (`super_admin`, `platform_admin`, `support_admin`, `billing_admin`, `read_only_auditor`, stored on `user.platform_role`). "Barn Admin" means a client facility administrator (the barn-scoped `admin` role on `user.role`). The two are named distinctly everywhere:

- The portal calls itself **EquineSync Admin** (`AdminSidebar.jsx`); its operators are Admins (EquineSync).
- The barn-scoped role label is **Barn Admin (Stable Owner)** (`core/constants.py` `ROLE_LABELS`, the staff invite form).
- Assist views label a platform-role account "Admin (EquineSync)" and a facility `admin` account "Barn Admin"; a facility view lists its Barn Admins separately from its other members.
- A Barn Admin never inherits platform access: `role="admin"` without a platform role is refused by every portal route (the Admin-1 boundary, unchanged).

## Lexicon (FD-2026-09-20-28, binding on code, UI copy, documents and support language)

| Term | Meaning | Applies to |
| --- | --- | --- |
| Admin, Platform Admin, EquineSync Admin, Program Admin, Super Admin, Support Admin, Billing Admin, Auditor | An EquineSync platform role carried on `User.platform_role` | the Founder and EquineSync employees only; never a client, facility, provider, rider, guardian, or any other product user |
| Barn Admin | The client facility administrator; barn-scoped role `admin` | clients |
| Barn Manager | Barn-scoped role `barn_manager` | clients |
| Program Director | Display label for the Barn Admin or Barn Manager of a riding or lesson program | clients; the underlying role is `admin` or `barn_manager`, nothing new |
| "admin" (bare) | Not used for a client anywhere | — |

"Program Admin" is retired as a client description because it reads as a platform role. Rules PA-01 to PA-07 and the acceptance cases are in `docs/founder_directives/FD-2026-09-20-28_PLATFORM_ADMIN_TERMINOLOGY.md`. `backend/tests/test_platform_role_isolation.py` pins that no sign-up, invite, onboarding, intake, admin-portal or support route sets, accepts or copies `platform_role` (the only path is `scripts/bootstrap_platform_admin.py` with its audit entry), that a Barn Admin is refused by the portal with an audit denial, that the holders page (`/admin/portal/platform-roles`) is readable by `super_admin` only, and that "program admin" and bare client-facing "admin" labels do not return.

**Sweep, 20 Sep 2026 (PA-06):** `ROLE_LABELS["admin"]` was already "Barn Admin (Stable Owner)" and the staff-invite form, the invite email and the Assist views already used it. One client-facing bare "Admin" was found and fixed: the welcome email in `routes/auth.py` built its label from the raw role name, so a new Barn Admin read "You're in as a Admin"; it now uses `ROLE_LABELS`. The pilot record's "program admin" for LVM Riding was corrected to "Program Director (Barn Admin role)" in `core/rf19_staging_uat_evidence_capture.py`, `docs/PILOT_SUPPORT_RUNBOOK.md` and `docs/PILOT_EVIDENCE_PRIVACY_PROTOCOL.md`, with an erratum on FD-2026-09-20-17.

## Assisted access: any account, any horse, any facility

Assist reads are for support work and are open to `super_admin`, `platform_admin`, and `support_admin`. `billing_admin` and `read_only_auditor` keep their own surfaces and may read the feature report and the naming rule only.

| Route | Returns |
| --- | --- |
| `GET /admin/portal/assist/search?q=` | accounts across every barn matching an email, name, or id (25 at most) |
| `GET /admin/portal/assist/accounts/{user_id}?reason=` | the account's explicit support fields (identity, role and platform role, role and account status, email verification, workspace and barn, minor status, whether MFA is enabled, last sign-in, `profile`; `ACCOUNT_VIEW_FIELDS` in `core/platform_assist.py`), its facility, memberships, every horse owned or followed (in any barn), the ledger grants held and issued, custodian removals, invoices, support tickets, notification count, recent audit trail |
| `GET /admin/portal/assist/horses/{horse_id}?reason=` | the whole horse and its full ledger with no redaction (care profile, health, farrier history, visit notes, daily checks, alerts, equipment, providers), owner, trainer, facility, grants, removals, service requests |
| `GET /admin/portal/assist/facilities/{barn_id}?reason=` | the facility, its Barn Admins and members, horses, subscription posture, open support tickets |
| `GET /admin/portal/assist/features?days=` | the feature usability report (below) |
| `GET /admin/portal/assist/naming` | the naming rule as data |

**Every read requires a reason** (`reason`, at least five characters; `422 assist_reason_required` otherwise) and writes one audit entry `admin.assist.read.<scope>` carrying the operator and their platform role, the reason, the decision id, the target kind and id, and whether the record holds a minor's data. Search reads are audited with the query length and result count, never the query itself. Assist reads are excluded from the curated activity feed so support work does not flood it; the full trail is on the Audit Logs surface.

**Ticket or incident reference (founder 14i, 9 Nov 2026).** Account, horse, facility and search reads take an optional `case_ref` (one line, at most 120 characters; `422 assist_case_ref_invalid` otherwise). When given it is stored as `metadata.case_ref` on the read's audit entry; it is never required, so account recovery and internally found problems need no ticket. A lookup of an id that does not exist writes its entry (outcome `not_found`) before answering 404, and with break-glass on a refusal for a barn without an open grant writes its entry (outcome `denied`) before answering 403; either entry carries the reason, the reference and the operator's role but nothing about the record, and a refused entry gives 503. Whether an id exists is never answered unaudited. The Assist screen sends the reference when a record is opened; the search endpoint accepts one too. The screen sends the reason and the reference as percent-encoded `X-Assist-Reason` / `X-Assist-Case-Ref` headers rather than in the URL, because a URL lands in the server's access log and a reason often names a person; the `reason` / `case_ref` query parameters still work, and a header wins over its parameter (`422 assist_header_invalid` if a header is not percent-encoded UTF-8). Error monitoring filters these headers, drops the query string of any assist request from both error and performance events, and keeps no stack-frame variables from an error during an assist read. The reference field asks for a ticket or incident ID, not a person's name.

**The six routes are in the admin-portal route lock** (`LOCKED_GET_ROUTES` in `backend/tests/test_admin_portal_admin7a.py`, 35 GET after this decision; the static guard in `test_admin_portal_route_lock_guard.py` refuses any portal route outside the lock).

**Nothing mutates.** The assist surface is read-only; account, facility, subscription, and support actions stay on their existing portal surfaces with their existing audit shapes.

**What never crosses.** Every user read behind Assist names its fields with an inclusion-only projection, so the authentication secrets in `USER_SECRET_FIELDS` (the password hash, MFA secrets, recovery hashes, trusted devices, session version) are never fetched (SR-01, FD-2026-09-24-32; P01-A, #400). Barn and subscription reads also name their fields. As a second layer, secret-bearing keys are stripped from every returned document, recursively (`password_hash`, tokens, refresh tokens, API keys, webhook secrets, MFA secrets, `USER_SECRET_FIELDS`, trusted-device hashes, `subscription_id` per the Admin-4 invariant), and Stripe-shaped identifiers are redacted in every string. `profile` is returned as a whole: it is not a closed schema, so it is protected only by that recursive strip for *known* secret key names. An unknown sensitive value placed inside `profile` would not be excluded at the query.

## Feature usability insight

`feature_usability` reports, for every feature module in the RF4 inventory (`FEATURE_MODULE_CLASSIFICATIONS`), its function (the classification: live, pilot beta, readiness, scaffold, deprecated), the audited activity it produced in the window (audit actions whose first segment is the module's name or one of its mapped prefixes), the count and share of refused or failed outcomes, the open support tickets that name it, and a signal: `no_activity`, `failing` (a quarter or more refused or failed), `support_load`, or `healthy`. The window is 7, 30, or 90 days; the report samples the most recent 5,000 audit entries and says so. It is a usability signal for engineers and support, not an analytics product.

## Privacy note (PIA implications)

Assist reads reach private notes, health records, and minors' data by design, because support cannot resolve a guardian's or a facility's issue without them. The controls are: platform-role gating; a stated reason on every read; a full audit entry per read with the minor-data flag; secret stripping; read-only access; and the Audit Logs surface, where every assist read is reviewable by any platform role including the read-only auditor. Operators follow the minimum-necessary rule: open the record the ticket needs, state the ticket, close it when done. The pilot evidence privacy protocol (`docs/PILOT_EVIDENCE_PRIVACY_PROTOCOL.md`) carries the operator-facing rules for handling what is seen here; the support runbook (`docs/PILOT_SUPPORT_RUNBOOK.md`) says how a ticket is worked.

## What this does not do

- It does not add write actions; the existing portal mutations are unchanged.
- It does not replace the Users, Facilities, Horses, Subscriptions, Billing, Support, Alerts, Reports, Integrations, Settings, or Audit Logs surfaces; it adds reach and insight beside them.
- It does not fence the barn-scoped legacy list routes for a removed custodian (rubric item `removed_custodian_barn_wide_reads`).
