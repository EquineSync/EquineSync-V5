# Build-Next-2: mobile readiness

V5 reference for the mobile readiness matrix (Build-Next-2A) and the screenshot gate
(Build-Next-2B). Ported from the V4 phase record and re-verified against the V5 source on
11 Sep 2026.

## What the two halves are

- **Build-Next-2A** is the matrix: every launch mobile surface, what pins it at source, and
  whether its 390x844 screenshot exists. The matrix is in
  `build_next_2_mobile_readiness_matrix.md` in this directory. Build-Next-2A is
  not the final mobile screenshot closure gate.
- **Build-Next-2B** is the screenshot pass: capture each surface at 390x844 on the current
  build and commit the JPEGs under `docs/mobile/horseops_1j_screenshots/`. Until that pass
  runs, this README no longer claims full launch-mobile screenshot coverage; the matrix says
  which rows are pending.
  The HorseOps pass ran on 12 Sep 2026 (six rows captured; see `PHASE_HORSEOPS_1J_README.md`);
  the Billing Subscription, Signup Step 3, and Dashboard rows still carry their own gates
  (Build-Next-4, -5, -6), so this README still does not claim full launch-mobile screenshot coverage.

## Scope

Evidence-only. No product behavior changes. The native shell, push notifications, and the
shell's error reports are not measured by this matrix: they are delivered under FD-2026-09-11-02 and
measured by RF16 (`docs/MOBILE_BUILD_RUNBOOK.md`, `backend/core/rf16_pwa_native_app_store_readiness.py`)
and the FCM tests. Offline posture is the narrow field core of FD-2026-09-09-22.

## Where it is pinned

`backend/tests/test_build_next_2_mobile_readiness.py` reads this README, the matrix, the
screenshot directory, and the source of the pinned surfaces.
