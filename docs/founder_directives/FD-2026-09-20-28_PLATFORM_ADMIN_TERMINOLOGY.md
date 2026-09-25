<!-- Filed 20 Sep 2026 by the engineering session from the founder's attachment. The draft's issuance id FD-2026-09-20-02 is already taken by the minor-communication controls directive; this directive enters the register as FD-2026-09-20-28. Status at filing: draft for founder issuance. Issued by the founder 20 Sep 2026 ("issued - draft supplied is founder approved"); engineering items 2 to 4 delivered the same day. -->

# EquineSync V5 — Platform Administrator Terminology and Assignment Directive

**Issuance ID:** FD-2026-09-20-02 (number confirmed against the decisions workbook on entry)
**Version:** 1.0
**Prepared:** September 20, 2026, by Cowork for the Founder
**Status:** Draft for Founder issuance; not issued
**Target:** EquineSync-V5 `main` (verified at f2bac32 plus the 20 September founder-decisions commit); engineering by the Claude Code session, founder-side work by Cowork
**Purpose:** Fix the meaning of "Admin," "Platform Admin," and "Program Admin" as EquineSync-personnel terms only; verify that no product user carries a platform role; and remove the one place in the pilot record where a client role is described with an administrator term.

> On issuance this directive defines required work. It does not record that any of it is complete.

## 1. Finding and verification (20 September 2026)

The "program admin" assigned to LVM Riding in the pilot cohort is **not** a platform role. It is a descriptive label for the riding program's client administrator, and it appears only in prose: FD-2026-09-20-17 (`docs/FOUNDER_DECISIONS_2026-09-20.md`), the RF19 cohort shape in `backend/core/rf19_staging_uat_evidence_capture.py`, `docs/PILOT_SUPPORT_RUNBOOK.md`, and `docs/PILOT_EVIDENCE_PRIVACY_PROTOCOL.md`. In the system that person will hold the barn-scoped role `admin` (displayed "Barn Admin (Stable Owner)") or `barn_manager`, exactly as Abby Road's "barn admin/manager" does.

The platform has two separate role axes, and the code keeps them apart:

| Axis | Field | Values | Who holds it | How it is set |
| --- | --- | --- | --- | --- |
| Barn-scoped role | `User.role` | `admin` (Barn Admin), `barn_manager`, `trainer`, `groom`, `working_student`, `horse_owner`, `rider`, `parent`, `barn_owner`, `service_provider` (plus the legacy `veterinarian`, `farrier` pending FD-2026-09-20-01) | clients and their staff | sign-up, invites, onboarding |
| Platform role | `User.platform_role` | `super_admin`, `platform_admin`, `support_admin`, `billing_admin`, `read_only_auditor` (`core/permissions.py` `PLATFORM_ROLES`) | the Founder and EquineSync employees only | `scripts/bootstrap_platform_admin.py` only, with a before/after print and an `admin.platform_role.bootstrap` audit entry; no HTTP route and no UI sets it |

`core/permissions.py` states the founder direction in code: a barn `admin` is never auto-elevated, because the barn-admin trust boundary is not the platform-admin trust boundary. The admin portal (`routes/admin_portal/*`) gates on `require_platform_role`, so a Barn Admin receives 403 there. FD-2026-09-09-31 already fixes the naming split ("Admin" = EquineSync employee; "Barn Admin" = client facility administrator).

**What is not yet verified:** the actual list of `platform_role` holders on production. The cutover-day record shows a platform admin signed in and 19 users; it does not list who holds which platform role. Section 4 makes that attestation the first item.

## 2. Lexicon (binding on code, UI copy, documents, and support language)

| Term | Meaning | Applies to |
| --- | --- | --- |
| Admin, Platform Admin, EquineSync Admin, Program Admin, Super Admin, Support Admin, Billing Admin, Auditor | An EquineSync platform role carried on `User.platform_role` | the Founder and EquineSync employees only; never a client, facility, provider, rider, guardian, or any other product user |
| Barn Admin | The client facility administrator; barn-scoped role `admin` | clients |
| Barn Manager | Barn-scoped role `barn_manager` | clients |
| Program Director | Display label for the Barn Admin or Barn Manager of a riding or lesson program (LVM Riding's administrator) | clients; the underlying role is `admin` or `barn_manager`, nothing new |
| "admin" (bare) | Not used for a client anywhere | — |

"Program Admin" is retired as a client description because it reads as a platform role. Where a lesson program's administrator needs a distinct label, it is "Program Director."

## 3. Rules

| ID | Rule |
| --- | --- |
| PA-01 | A platform role is assigned only by the Founder, only through `scripts/bootstrap_platform_admin.py` (or a successor flow approved by its own FD), with the audit entry the script writes, and only to the Founder or an EquineSync employee under a signed employment or contractor agreement. |
| PA-02 | No sign-up, invite, onboarding, intake, import, admin-portal, or support route may set, accept, or copy `platform_role`. A test pins this for every public and admin write route. |
| PA-03 | A barn `admin` or `barn_manager` never receives a platform role by virtue of that role, a subscription tier, a pilot invitation, or a support case. |
| PA-04 | The admin portal shows the current platform-role holders (email, role, set-by, set-at) on a page readable by `super_admin` and, since F-24-1 (25 Sep 2026, founder-accepted), by `read_only_auditor`, so the list can be attested without a database query and without the super_admin's own session. |
| PA-05 | A register of platform-role holders is kept in the vault (1Password, "EquineSync Development": entry names only) and attested by the Founder before the pilot opens, before hard launch, and at each quarter end. A holder who leaves EquineSync is demoted with the same script the same day. |
| PA-06 | UI copy, role labels, documents, the support runbook, and store or marketing text use the Section 2 lexicon; a client is never shown or described as an "admin" without the "Barn" qualifier. |
| PA-07 | Pilot and cohort records describe client roles with client terms. "Program admin" for LVM Riding becomes "Program Director (Barn Admin role)." |

## 4. Work

| # | Item | Owner | Done when |
| --- | --- | --- | --- |
| 1 | Attest the production platform-role holders: read the list (admin portal today via the users view, or a read-only query run by the Claude Code session against production with the result recorded without personal data beyond email and role), confirm each is the Founder or an employee, and demote any other. | Founder, with Claude Code | attestation recorded in the decisions workbook with date and count |
| 2 | Add the platform-role holders page (PA-04) and a `test_platform_role_isolation.py` proving PA-02 and PA-03 across `routes/auth.py`, `routes/invites.py`, `routes/onboarding.py`, the intake routes, `routes/admin_portal/users.py`, and the support assignee path. | Claude Code | PR merged on `main` with tests green |
| 3 | Rename the LVM Riding role label to "Program Director (Barn Admin role)" in `rf19_staging_uat_evidence_capture.py`, `PILOT_SUPPORT_RUNBOOK.md`, `PILOT_EVIDENCE_PRIVACY_PROTOCOL.md`, and record an erratum to FD-2026-09-20-17 in `FOUNDER_DECISIONS_2026-09-20.md` (the decision is unchanged; the label is corrected). | Claude Code | same PR |
| 4 | Add the Section 2 lexicon to `docs/EQUINESYNC_ADMIN.md` beside FD-2026-09-09-31 and sweep UI copy for bare "admin" shown to clients (`ROLE_LABELS`, admin-portal facility and user drawers, invite emails). | Claude Code | sweep results listed in the PR; no client-facing bare "admin" remains |
| 5 | Create the vault register entry and the attestation row pattern (PA-05); add "Program Director" to the vocabulary section of the decisions workbook. | Cowork | entry name recorded; first attestation row filled by the Founder |
| 6 | Enter this directive and the erratum in the Workstream F decisions workbook. | Cowork | rows present |

## 5. Acceptance

| ID | Scenario | Required result |
| --- | --- | --- |
| PA-AT-01 | Sign up on every public profile type with a `platform_role` field in the request | The field is ignored or refused; the created user has no platform role. |
| PA-AT-02 | Invite and onboard a Barn Admin, then open the admin portal as that user | 403 with an audit denial; no portal data returned. |
| PA-AT-03 | As `super_admin`, attempt to set a platform role through any admin-portal route | No route accepts it; the only path is the bootstrap script, which writes the audit entry. |
| PA-AT-04 | Run the bootstrap script for a non-listed value and for `none` | Refused for the invalid value; demotion for `none` with before/after and audit entry. |
| PA-AT-05 | Open the platform-role holders page as `super_admin` and as `support_admin` | Visible to `super_admin`; refused to `support_admin`. |
| PA-AT-06 | Grep the repository, UI bundle, and pilot documents for "program admin" and for bare "admin" in client-facing strings | Only the FD-2026-09-20-17 erratum text and the lexicon remain. |

## 6. Founder issuance record

| Field | Recorded value |
| --- | --- |
| Directive issued by / date | Founder, 20 September 2026 |
| Production platform-role attestation (item 1) | Pending |
| Erratum to FD-2026-09-20-17 recorded | 20 September 2026, `docs/FOUNDER_DECISIONS_2026-09-20.md` and the -09 register row |
