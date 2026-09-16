# Build-Next-13J: role first-login evidence

V5 reference for the locked first-login destination matrix. Ported from the V4 phase record
and re-verified against `frontend/src/lib/roleLanding.js` on 8 Sep 2026, after the BN17D
role-journey cleanup changed the destinations from role-home shells to role intake and
dashboards.

## Matrix

See `build_next_13j_role_first_login_matrix.md` in this directory for the per-role table.
The resolver is `resolvePostLoginPath(user)`:

1. Platform admins go to the admin portal dashboard.
2. Facility roles (`admin`, `barn_owner`, `barn_manager`) go to facility setup while
   `shouldRouteToFacilitySetup(user)` is true, otherwise to their dashboard.
3. Service-provider roles go to the provider dashboard.
4. Client and staff roles (`trainer`, `groom`, `working_student`, `horse_owner`, `parent`,
   `rider`) go to their role intake shell until intake is complete, then to their dashboard.
5. An individual owner with a pending or failed subscription is sent to subscription billing
   first.

`safeRedirectPath` keeps platform admins inside `/admin/portal`, keeps everyone else out of
it, maps the legacy `/onboarding` and `/intake/*` paths to their V5 equivalents, and refuses
setup paths to roles that cannot see facility setup.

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
