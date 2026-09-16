# Build-Next-13K: role-flow smoke evidence

V5 reference for the role-flow smoke record. This is an evidence-only phase: it records what
can be shown from source and from a local run, and what remains blocked. No product behavior
changes. No backend route, schema, auth, permission, or navigation change is part of this
record.

## What the smoke covers

For every supported BN13 role, the smoke checks that first login resolves to the destination
in `build_next_13j_role_first_login_matrix.md`, that the role's intake shell renders from
`frontend/src/pages/RoleIntake.jsx`, and that the role's navigation stays inside its
permitted surfaces (`frontend/src/lib/roleNavigation.js`).

## What is and is not evidence

- Source-level evidence is complete and is pinned by `backend/tests/test_build_next_13k_role_flow_smoke.py`.
- Credentialed staging login smoke is blocked until the UAT role accounts are exercised on the
  official staging service; see `build_next_13k_role_flow_smoke_report.md`.
- Screenshots are intentionally not included. Screenshots require credentialed role sessions
  on the official staging service; localhost captures are reference-only and are not official
  staging evidence.

This record does not approve public launch.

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
