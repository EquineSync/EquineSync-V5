# Build-Next-13G: Trainer intake shell

V5 reference for the trainer first-login intake shell. Ported from the V4 phase record and
re-verified against the V5 source on 11 Sep 2026; the V4 archive remains the record of the
original phase evidence.

## What the shell is

A trainer records contact preference, rider levels, program focus, availability, and facility
connection notes before any lesson, rider enrollment, horse assignment, staff permission,
billing change, signature envelope, or HorseOps write exists. The shell is where a trainer
waits while EquineSync reviews the account (FD-2026-09-09-07: trainer sign-ups remain
pending-review at launch).

## Contract

- Backend: `backend/routes/trainer_intake.py` exposes `GET /trainer-intake/profile` and
  `PATCH /trainer-intake/profile`, scoped to the current user and refused (403) for any other
  role. Rows live in `trainer_intake_profiles`, keyed by the current user, and are projected
  without `_id`, password hashes, or internal review fields. The PATCH persists only the
  whitelisted intake fields (`TRAINER_INTAKE_FIELDS`); assignment, review, and role fields in
  the body are ignored, and enum or type violations are rejected.
- Registration: the router is registered in `backend/server.py` under the `Build-Next-13G`
  marker **without** `PRODUCT_FACILITY_DEPS`. Intake happens before an active facility exists,
  so the facility product gate (and the dunning restriction it carries) does not apply here.
  The RF9 trainer operating center, which is facility-gated by design, is registered ahead of
  the intake shells so the two contracts stay visibly separate.
- Frontend: `function TrainerHome` in `frontend/src/pages/RoleIntake.jsx`
  (`data-testid="trainer-intake-shell"`, `data-testid="trainer-intake-save"`), reached through
  `/role-intake/trainer` and the legacy `/role-home/trainer` wrapper. The shell reads and saves
  through the API only and links to no product workflow (no lessons, horses, billing, admin,
  staff, invite, checkout, subscription, signature, student, or arena routes).
- Review posture: the shell carries `data-testid="trainer-review-posture"` and
  `data-testid="trainer-operating-summary"` and names the Trainer Workspace at
  `/trainer/operating-center` as what unlocks after review. The sign-up card says the trainer
  path starts with profile review, trainer intake, and approved assigned-work visibility; the
  pending-review banner in `frontend/src/components/AppShell.jsx` says the same. See
  `docs/GATE_2_TRAINER_PROVIDER_PROMISE_PLAN.md` for the TP-1 and TP-2 wording rules.
- First login: `frontend/src/lib/roleLanding.js` sends this role to its intake path until
  `isRoleIntakeComplete(user)` is true, then to `/dashboard/trainer`.
- Navigation: `TRAINER_NAVIGATION` in `frontend/src/lib/roleNavigation.js` carries no admin,
  billing, or staff routes.

## Evidence posture

This is an evidence-only reference for the V5 repository. No product behavior changes are
described here beyond what the route and page sources already implement. It does not approve
public launch, pilot expansion, or any activation; launch authority stays with the founder's
gate decisions in the Flight Plan. Localhost runs are reference-only: localhost is not official
staging evidence.

## Where the contract is pinned

`backend/tests/test_build_next_13g_trainer_intake_shell.py` reads the route module, the
intake shell source (`frontend/src/pages/RoleIntake.jsx`, which `pages/RoleHome.jsx` renders
since the BN17D role-journey cleanup), the first-login resolver (`frontend/src/lib/roleLanding.js`),
the role navigation (`frontend/src/lib/roleNavigation.js`), the sign-up card, the app shell
banner, and the Gate 2 promise plan.
