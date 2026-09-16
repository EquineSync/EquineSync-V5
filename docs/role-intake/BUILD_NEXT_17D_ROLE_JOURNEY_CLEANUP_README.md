# Build-Next-17D: role journey cleanup

V5 reference for the narrow cleanup phase that closed the BN17C findings. Ported from the V4
phase record and re-verified against the V5 source on 11 Sep 2026.

## Scope

Three findings, three fixes, all in the frontend:

- **BN17D-ROUTE-1**: direct legacy product routes are role-gated through
  `BN17D_DIRECT_ROUTE_ROLES` in `frontend/src/App.js`.
- **BN17D-COPY-1**: launch-hostile copy removed from `StaffStep.jsx`,
  `NotificationPrefsCard.jsx`, `AdminTopbar.jsx`, `FeatureWorkspace.jsx`, and
  `FormsSignatures.jsx`, replaced with status-aware wording.
- **BN17D-FEATURE-1**: owner, individual-owner, guardian, provider, and default navigation no
  longer link to operational messaging; platform navigation keeps only the profile item.

No backend route/schema/auth/permission/privacy changes. No new product behavior.

## What follows

BN18A (app-store and native readiness) picks up after this cleanup; in V5 that work is
carried by RF16 (`docs/MOBILE_BUILD_RUNBOOK.md`) and FD-2026-09-11-02.

## Where it is pinned

`backend/tests/test_build_next_17d_role_journey_cleanup.py` reads `App.js`,
`roleNavigation.js`, the five copy sources, this README, and
`build_next_17d_role_journey_cleanup_evidence.md` in this directory.
