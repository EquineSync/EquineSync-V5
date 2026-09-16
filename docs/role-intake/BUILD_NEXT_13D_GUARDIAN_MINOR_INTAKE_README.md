# Build-Next-13D: Guardian + minor rider intake shell

V5 reference for the parent first-login intake shell. Ported from the V4 phase record and
re-verified against the V5 source on 8 Sep 2026; the V4 archive remains the record of the
original phase evidence.

## What the shell is

A guardian records the minor rider's display name, age range, riding interests, experience, goals, availability, emergency contact, and allergy notes. Consent status is fixed at `pending_formal_consent`: the shell never grants consent; the guardian consent workflow (`routes/student_guardians.py`, `core/minor_safety.py`) owns that.

## Contract

- Backend: `backend/routes/guardian_intake.py` exposes `GET /guardian/minor-rider-profile` and `PATCH /guardian/minor-rider-profile`, scoped to the
  current user and refused (403) for any other role. Rows live in `guardian_minor_rider_profiles`, keyed by the
  current user, and are projected without `_id`, password hashes, or internal review fields.
- Registration: the router is registered in `backend/server.py` under the `Build-Next-13D`
  marker **without** `PRODUCT_FACILITY_DEPS`. Intake happens before an active facility exists,
  so the facility product gate (and the dunning restriction it carries) does not apply here.
  The RF9 trainer operating center, which is facility-gated by design, is registered ahead of
  the intake shells so the two contracts stay visibly separate.
- Frontend: `function GuardianHome` in `frontend/src/pages/RoleIntake.jsx`
  (`data-testid="guardian-intake-shell"`), reached through `/role-intake/…` and the legacy `/role-home/…`
  wrapper. The shell reads and saves through the API only and links to no product workflow
  (no billing, admin, staff, invite, checkout, or document routes).
- First login: `frontend/src/lib/roleLanding.js` sends this role to its intake path until
  `isRoleIntakeComplete(user)` is true, then to its dashboard.
- Navigation: the role's navigation stays on dashboard and account surfaces; no admin,
  billing, staff, or reporting routes.

## Evidence posture

This is an evidence-only reference for the V5 repository. No product behavior changes are
described here beyond what the route and page sources already implement. It does not approve
public launch, pilot expansion, or any activation; launch authority stays with the founder's
gate decisions in the Flight Plan. Localhost runs are reference-only: localhost is not official
staging evidence.

## Where the contract is pinned

The BN13 contract tests in `backend/tests/test_build_next_13*.py` read the route module, the
intake shell source (`frontend/src/pages/RoleIntake.jsx`, which `pages/RoleHome.jsx` renders
since the BN17D role-journey cleanup), the first-login resolver (`frontend/src/lib/roleLanding.js`),
and the role navigation (`frontend/src/lib/roleNavigation.js`).
