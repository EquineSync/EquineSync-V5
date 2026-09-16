# Known-failure baseline: failure-to-gate map

Generated 2026-09-08 from `backend/tests/ci_known_failure_baseline.json` (298 nodes, baseline commit `eebcc2d7`) and the CI run on the #42 merge commit (CI run 99, job `Backend known-failure non-regression gate`, 258 nodes still failing). Every failing node is assigned to the Flight Plan gate whose work closes it. **Founder decision, 8 Sep 2026: every node assigned to G1 must be closed; the baseline target is under 150 remaining by the end of Q4 2026.**

Read the numbers as: *baseline* = nodes recorded on 1 Sep; *failing now* = nodes red on the 8 Sep run. The difference is what merged work has already resolved.

**Baseline reductions since this map was generated** (each a logged `baseline_count_adjustments` entry in the JSON): 10 gate7 pilot-document nodes (#83), 2 RF16 nodes (#86), and on 11 Sep 2026 the 22 nodes of `readiness_items_1_to_3_baseline_reduction` (RF7 and RF8, 10; BN13G, BN17A, BN17C, BN17D, RF17, 8; BN2 mobile readiness, 4), and on 12 Sep 2026 the 6 nodes of `build_next_2b_mobile_screenshot_evidence_baseline_reduction` (the Build-Next-2B screenshot pass: `test_build_next_2_mobile_readiness.py` 1, `test_horse_ledger_1j.py` 2, `test_horse_ledger_1k.py` 3). The baseline now holds 258 nodes. Rows below carry a dated note where a reduction touched them.

## Totals by gate

| Gate | Files | Baseline nodes | Failing now | Character |
|---|---:|---:|---:|---|
| G1 | 24 | 75 | 0 | Code defects, test-harness defects, and V4 reference docs the tests pin against. **All closed 8 Sep 2026** (see the G1 section). |
| G2 | 2 | 8 | 8 | Admin-portal source-contract guards against the V4 layout. |
| G3 | 18 | 73 | 73 | UX evidence packages and frontend source-contract drift. |
| G4 | 5 | 16 | 16 | Mobile / native readiness evidence. |
| G5 | 1 | 2 | 2 | App-store readiness proof. |
| G8 | 16 | 86 | 86 | Staging UAT and launch-gate evidence packages. Documentary, regenerated or retired at G8. |
| Resolved | 11 | 38 | 0 | Files whose every baseline node now passes (trust-workflow guards, Stripe readiness guards, rider intake shell, landing copy). |
| **Total** | 77 | 298 | 185 | 40 baseline nodes resolved before this map plus the 73 G1 nodes closed on 8 Sep; 0 failing nodes not in the baseline |

## Resolved since the baseline

40 nodes in the baseline passed on the 8 Sep run. By file:

- `test_trust_workflow_tw0_tw1.py`: 6
- `test_trust_workflow_tw6_tw7.py`: 5
- `test_trust_workflow_tw9.py`: 5
- `test_build_next_13c_rider_intake_shell.py`: 4
- `test_trust_workflow_tw2_tw3.py`: 4
- `test_trust_workflow_tw4_tw5.py`: 4
- `test_trust_workflow_tw10.py`: 3
- `test_trust_workflow_tw8.py`: 3
- `test_landing_horse_passport_copy.py`: 2
- `test_membership_legacy_stripe_webhook_security.py`: 1
- `test_stripe_live_config_readiness.py`: 1
- `test_stripe_webhook_projection_readiness.py`: 1
- `test_subscriptions_15g.py`: 1

## G1

**Closed 8 Sep 2026 (G1 baseline burn-down PR).** Every row below now reads *Failing now* 0; the Action column records what closed it. Two causes recorded on 8 Sep were wrong and are corrected here: the `PRODUCT_FACILITY_DEPS` pins failed because the RF9 and RF10 operating-center registrations sat between the BN13 intake blocks inside the span the tests scan, not because PR #24 gated the intake routers (it never did); and the DocuSign fixture is inline in the test, not the CI environment variable.

| Test file | Baseline | Failing now | Cause | Action |
|---|---:|---:|---|---|
| `test_build_next_13j_role_first_login_matrix.py` | 6 | 0 | Source drift caused by G1 work: PR #24 wired `PRODUCT_FACILITY_DEPS` (dunning access restriction) into intake routes these tests pin as free of it; the V4 README the test also expects is not in V5 | Closed: the RF9/RF10 operating-center registrations (facility-gated by design) were moved ahead of the intake shells in `server.py`; the intake routers were never gated. Pins updated to the BN17D first-login contract (`ROLE_INTAKE_PATHS`, `DASHBOARD_PATHS`, `RoleIntake.jsx`); evidence docs ported to `docs/role-intake/`. |
| `test_build_next_13k_role_flow_smoke.py` | 6 | 0 | Source drift caused by G1 work: PR #24 wired `PRODUCT_FACILITY_DEPS` (dunning access restriction) into intake routes these tests pin as free of it; the V4 README the test also expects is not in V5 | Closed: same `server.py` reorder and BN17D pins; smoke report ported to `docs/role-intake/build_next_13k_role_flow_smoke_report.md` with the live rows still BLOCKED. |
| `test_build_next_13f_barn_owner_intake_shell.py` | 5 | 0 | Source drift caused by G1 work: PR #24 wired `PRODUCT_FACILITY_DEPS` (dunning access restriction) into intake routes these tests pin as free of it; the V4 README the test also expects is not in V5 | Closed: same reorder; pins updated to `SETUP_ROUTE`/`LEGACY_SETUP_ROUTE`, `SETUP_ELIGIBLE_ROLES` incl. barn_manager, `dashboardFor()` navigation; README ported. |
| `test_build_next_3_multi_barn_gap_report.py` | 5 | 0 | Reference doc from V4 not carried into V5 (`docs/RF*`, `docs/PHASE_15R*`, `docs/assurance/*`); the test pins product boundaries against it | Closed: report and README ported to `docs/multi-barn/` (outputs/ is gitignored); decisions re-verified against `core/account_memberships.py` and `routes/invites.py`. |
| `test_rf7_owner_client_portal_hardening.py` | 5 (removed 11 Sep) | 0 | Reference doc from V4 not carried into V5 (`docs/RF*`, `docs/PHASE_15R*`, `docs/assurance/*`); the test pins product boundaries against it | Closed: `docs/RF5_WEB_ENROLLMENT_ACCOUNT_HEALTH.md` and `docs/RF6_CANONICAL_SYSTEMS_CONSOLIDATION.md` written as V5 references; proof reads `ready`. |
| `test_rf8_staff_workforce_model.py` | 5 (removed 11 Sep) | 0 | Reference doc from V4 not carried into V5 (`docs/RF*`, `docs/PHASE_15R*`, `docs/assurance/*`); the test pins product boundaries against it | Closed: `docs/RF6_…` and `docs/RF8_STAFF_WORKFORCE_MODEL_PLAN.md` written; the staff-directory pin now matches the multi-line decorator that carries the structural `staff:read` dependency. |
| `test_admin_portal_admin5.py` | 4 | 0 | Test harness: calls a live server on 127.0.0.1:8001 with `requests` instead of the in-process app client | Closed: the no-mutation invariants use the in-process, Mongo-gated `client` fixture (`request(method, …)`); the seeded-data tests in the file stay `live`. |
| `test_build_next_13d_guardian_minor_intake.py` | 4 | 0 | Source drift caused by G1 work: PR #24 wired `PRODUCT_FACILITY_DEPS` (dunning access restriction) into intake routes these tests pin as free of it; the V4 README the test also expects is not in V5 | Closed: same reorder and BN17D pins (`RoleIntake.jsx`, `dashboardFor("guardian")`); README ported. |
| `test_build_next_13e_owner_intake_shell.py` | 4 | 0 | Source drift caused by G1 work: PR #24 wired `PRODUCT_FACILITY_DEPS` (dunning access restriction) into intake routes these tests pin as free of it; the V4 README the test also expects is not in V5 | Closed: same reorder and BN17D pins (`dashboardFor("owner")`); README ported. |
| `test_admin_portal_admin2.py` | 3 | 0 | Test harness: calls a live server on 127.0.0.1:8001 with `requests` instead of the in-process app client | Closed: no-mutation invariants rewritten against the Mongo-gated `client` fixture. |
| `test_admin_portal_admin6.py` | 3 | 0 | Test harness: calls a live server on 127.0.0.1:8001 with `requests` instead of the in-process app client | Closed: no-mutation invariants rewritten against the Mongo-gated `client` fixture. |
| `test_build_next_13h_manager_intake_shell.py` | 3 | 0 | Source drift caused by G1 work: PR #24 wired `PRODUCT_FACILITY_DEPS` (dunning access restriction) into intake routes these tests pin as free of it; the V4 README the test also expects is not in V5 | Closed: BN17D pins (`ROLE_INTAKE_PATHS`, `RoleIntake.jsx`); README ported. |
| `test_build_next_13i_staff_intake_shell.py` | 3 | 0 | Source drift caused by G1 work: PR #24 wired `PRODUCT_FACILITY_DEPS` (dunning access restriction) into intake routes these tests pin as free of it; the V4 README the test also expects is not in V5 | Closed: BN17D pins (`ROLE_INTAKE_PATHS`, `RoleIntake.jsx`); README ported. |
| `test_rf15_offline_lock_screen_field_reliability.py` | 3 | 0 | Offline / field-reliability proof reports `blocked` because its evidence inputs were not carried into V5 | Closed: `docs/OFFLINE_SECURITY_MODEL.md` written with the five required commitments; the proof reads `ready` with founder-acceptance rows still `decision_required`. |
| `test_admin_portal_admin1.py` | 2 | 0 | Test harness: one node calls a live server on 127.0.0.1:8001, one uses a hard-coded `/app/` path | Closed: no-mutation invariant on the Mongo-gated `client` fixture; `App.js` resolved from the repo root. |
| `test_admin_portal_admin4.py` | 2 | 0 | Test harness: calls a live server on 127.0.0.1:8001 with `requests` instead of the in-process app client | Closed: no-mutation invariants rewritten against the Mongo-gated `client` fixture. |
| `test_gate7_no_payment_entitlement_projection.py` | 2 | 0 | Real code or test defect | Closed: `SubscriptionBilling.jsx` restores `LOCAL_FREE_TIERS`, `manualOrFreeSubscription`, `canManageStripe`, and the manual-access note; the Stripe portal button renders only for a paid subscription. |
| `test_gate7_pr70_stripe_catalog_static_supersession.py` | 2 | 0 | Reference doc from V4 not carried into V5 (`docs/RF*`, `docs/PHASE_15R*`, `docs/assurance/*`); the test pins product boundaries against it | Closed: `docs/assurance/stripe_sandbox_catalog/PR70_CURRENT_BASE_STATIC_SUPERSESSION.md` and `docs/PHASE_15A_ENV_PLACEHOLDERS.md` written; the PR #70 modules are recorded as absent from V5. |
| `test_app_assembly.py` | 1 | 0 | Real code or test defect | Closed: `server.py` no longer imports `verify_pwd`; the invites router receives it from `core.auth` inside `_build_invites_router`. |
| `test_build_next_6d_docusign_jwt_smoke.py` | 1 | 0 | Real code or test defect | Closed: the inline fixture is PEM-shaped with escaped newlines (the loader unescapes); the CI env var was never the input. |
| `test_membership_legacy_stripe_webhook_security.py` | 2 | 0 | Real code or test defect | Closed: `routes/membership.py` verifies through `core.stripe_client.construct_webhook_event` like every other webhook router. |
| `test_phase15r_stripe_catalog.py` | 1 | 0 | Reference doc from V4 not carried into V5 (`docs/RF*`, `docs/PHASE_15R*`, `docs/assurance/*`); the test pins product boundaries against it | Closed: `docs/PHASE_15R_BILLING_ENTITLEMENTS_REFACTOR.md` written (no secrets). |
| `test_rf9_trainer_operating_center.py` | 1 | 0 | Reference doc from V4 not carried into V5 (`docs/RF*`, `docs/PHASE_15R*`, `docs/assurance/*`); the test pins product boundaries against it | Closed: `docs/RF9_TRAINER_OPERATING_CENTER_PLAN.md` written; proof reads `ready` with two deferred rows. |
| `test_subscriptions_15g.py` | 2 | 0 | Real code or test defect | Closed: `subscriptions.stripe_subscription_id` unique index is partial (strings only), replacing the sparse index in place on boot; manual/free rows no longer stamp a null. Needs Mongo, so verified in CI. |

## G2

| Test file | Baseline | Failing now | Cause | Action |
|---|---:|---:|---|---|
| `test_admin_portal_admin7a2.py` | 6 | 6 | Admin-portal source-contract guard against V4 paths / split-module layout | Re-point to V5 paths; the admin modules (`reports.py`, `integrations.py`, `settings.py`) exist. Closes with the G2 hardening pass. |
| `test_admin_portal_admin7b.py` | 2 | 2 | Admin-portal source-contract guard against V4 paths / split-module layout | Re-point to V5 paths; the admin modules (`reports.py`, `integrations.py`, `settings.py`) exist. Closes with the G2 hardening pass. |

## G3

| Test file | Baseline | Failing now | Cause | Action |
|---|---:|---:|---|---|
| `test_build_next_15e_today_pulse_founder_acceptance_ledger.py` | 10 | 10 | V4 UX evidence package (README + `outputs/` report or screenshots) not carried into V5 | Regenerate the evidence on the V5 build as each G3 surface is accepted, or retire by founder decision if the surface is superseded. |
| `test_build_next_15f1_live_today_pulse_walkthrough.py` | 8 | 8 | V4 UX evidence package (README + `outputs/` report or screenshots) not carried into V5 | Regenerate the evidence on the V5 build as each G3 surface is accepted, or retire by founder decision if the surface is superseded. |
| `test_build_next_15f_live_today_pulse_walkthrough.py` | 8 | 8 | V4 UX evidence package (README + `outputs/` report or screenshots) not carried into V5 | Regenerate the evidence on the V5 build as each G3 surface is accepted, or retire by founder decision if the surface is superseded. |
| `test_build_next_13b_role_navigation.py` | 6 | 6 | V4 UX evidence package (README + `outputs/` report or screenshots) not carried into V5 | Regenerate the evidence on the V5 build as each G3 surface is accepted, or retire by founder decision if the surface is superseded. |
| `test_build_next_13l_role_smoke_prep.py` | 6 | 6 | V4 UX evidence package (README + `outputs/` report or screenshots) not carried into V5 | Regenerate the evidence on the V5 build as each G3 surface is accepted, or retire by founder decision if the surface is superseded. |
| `test_build_next_13m_role_smoke_evidence.py` | 6 | 6 | V4 UX evidence package (README + `outputs/` report or screenshots) not carried into V5 | Regenerate the evidence on the V5 build as each G3 surface is accepted, or retire by founder decision if the surface is superseded. |
| `test_build_next_13o_role_screenshot_pass.py` | 6 | 6 | V4 UX evidence package (README + `outputs/` report or screenshots) not carried into V5 | Regenerate the evidence on the V5 build as each G3 surface is accepted, or retire by founder decision if the surface is superseded. |
| `test_build_next_13a_role_routing.py` | 4 | 4 | V4 UX evidence package (README + `outputs/` report or screenshots) not carried into V5 | Regenerate the evidence on the V5 build as each G3 surface is accepted, or retire by founder decision if the surface is superseded. |
| `test_build_next_15d_today_pulse_uat_evidence.py` | 4 | 4 | V4 UX evidence package (README + `outputs/` report or screenshots) not carried into V5 | Regenerate the evidence on the V5 build as each G3 surface is accepted, or retire by founder decision if the surface is superseded. |
| `test_build_next_13n_role_credential_readiness.py` | 3 | 3 | V4 UX evidence package (README + `outputs/` report or screenshots) not carried into V5 | Regenerate the evidence on the V5 build as each G3 surface is accepted, or retire by founder decision if the surface is superseded. |
| `test_build_next_17c_role_journey_launch_trust_evidence.py` | 3 | 0 | V4 UX evidence package (README + `outputs/` report or screenshots) not carried into V5 | Closed 11 Sep 2026: the BN17C report was regenerated from the V5 source under `docs/role-intake/` (`outputs/` is gitignored) with the status line updated to the V5 posture; nodes removed from the baseline (adjustment `readiness_items_1_to_3_baseline_reduction`). |
| `test_build_next_13g_trainer_intake_shell.py` | 2 | 0 | V4 UX evidence package (README + `outputs/` report or screenshots) not carried into V5 | Closed 11 Sep 2026: README ported to `docs/role-intake/`, the Gate 2 promise plan written as `docs/GATE_2_TRAINER_PROVIDER_PROMISE_PLAN.md`; every source pin already held. Nodes removed from the baseline. |
| `test_build_next_13p_role_home_title_case.py` | 2 | 2 | V4 UX evidence package (README + `outputs/` report or screenshots) not carried into V5 | Regenerate the evidence on the V5 build as each G3 surface is accepted, or retire by founder decision if the surface is superseded. |
| `test_build_next_15c_a_today_pulse_frontend_wiring.py` | 1 | 1 | V4 UX evidence package (README + `outputs/` report or screenshots) not carried into V5 | Regenerate the evidence on the V5 build as each G3 surface is accepted, or retire by founder decision if the surface is superseded. |
| `test_build_next_15c_c_today_pulse_role_home_evidence.py` | 1 | 1 | V4 UX evidence package (README + `outputs/` report or screenshots) not carried into V5 | Regenerate the evidence on the V5 build as each G3 surface is accepted, or retire by founder decision if the surface is superseded. |
| `test_build_next_17a_launch_trust_route_taxonomy.py` | 1 | 0 | Frontend source-contract drift (nav labels, dashboard shell wrappers, subscription-billing helper location) | Closed 11 Sep 2026: the provider-dashboard pin now follows the decided provider workspace (reads `/service-provider/*` endpoints only, no raw fetch; FD-2026-09-09-09 to -12, -14, -17). Node removed from the baseline. |
| `test_build_next_17d_role_journey_cleanup.py` | 1 | 0 | V4 UX evidence package (README + `outputs/` report or screenshots) not carried into V5 | Closed 11 Sep 2026: README and evidence report regenerated from the V5 source under `docs/role-intake/`. Node removed from the baseline. |
| `test_rf17_feature_shell_ux_truth.py` | 1 | 0 | RF17 package manifest named V4 planning documents never carried into V5 | Closed 11 Sep 2026: the manifest names the V5 module, script, test, sources, and references, and the generated report enters the zip under its conventional name (same fix as RF16). Node removed from the baseline. |

## G4

| Test file | Baseline | Failing now | Cause | Action |
|---|---:|---:|---|---|
| `test_build_next_2_mobile_readiness.py` | 5 | 0 | Native / mobile readiness evidence not carried into V5 | 11 Sep 2026: README and matrix regenerated under `docs/mobile/`, routing pin follows the V5 navigation source, scope pin follows FD-2026-09-11-02 and FD-2026-09-09-22; four nodes removed from the baseline. 12 Sep 2026: the Build-Next-2B screenshot pass ran on the founder's Mac against the local V5 build (390x844, seeded test accounts only); the six JPEGs are committed under `docs/mobile/horseops_1j_screenshots/` and `test_build_next_2_reuses_locked_horseops_mobile_evidence` is removed from the baseline. |
| `test_build_next_2b_mobile_screenshot_gate.py` | 4 | 4 | Native / mobile readiness evidence not carried into V5 | Regenerate during the G4 native pilot. |
| `test_horse_ledger_1k.py` | 3 | 0 | Native / mobile readiness evidence not carried into V5 | Closed 12 Sep 2026: the V5 1K README and release-readiness matrix were written under `docs/mobile/`, the test reads the committed screenshot directory, and the three nodes are removed from the baseline. |
| `test_horse_ledger_1j.py` | 2 | 0 | Native / mobile readiness evidence not carried into V5 | Closed 12 Sep 2026: the six 390x844 screenshots were captured on the V5 build and committed under `docs/mobile/horseops_1j_screenshots/`, the V5 1J README written under `docs/mobile/`, and both nodes removed from the baseline. |
| `test_rf16_pwa_native_app_store_readiness.py` | 2 | 0 | Native / mobile readiness evidence not carried into V5 | Closed 2026-09-11 (baseline adjustment `rf16_native_readiness_baseline_reduction`): the evidence package manifest points at V5 files and the backend CI job builds the frontend bundle before the suite, so the RF16 build rows are measured. The iOS simulator and Android debug rows are produced by `docs/MOBILE_BUILD_RUNBOOK.md` on the founder's Mac or by the manual `native-builds` workflow. |

## G5

| Test file | Baseline | Failing now | Cause | Action |
|---|---:|---:|---|---|
| `test_build_next_18e_app_store_readiness_proof.py` | 2 | 2 | App-store readiness proof not carried into V5 | Regenerate during G5 store submission. |

## G8

| Test file | Baseline | Failing now | Cause | Action |
|---|---:|---:|---|---|
| `test_build_next_10_staging_uat_closure.py` | 9 | 9 | Staging UAT, launch-gate, go-live runbook, pilot go/no-go evidence packages from V4 (READMEs, `outputs/` reports, decision matrices, screenshots) | Documentary. Regenerate against the V5 staging service as part of G8's UAT closure, or retire by founder decision at G8. Not a code defect. |
| `test_build_next_11_staging_environment_proof.py` | 9 | 9 | Staging UAT, launch-gate, go-live runbook, pilot go/no-go evidence packages from V4 (READMEs, `outputs/` reports, decision matrices, screenshots) | Documentary. Regenerate against the V5 staging service as part of G8's UAT closure, or retire by founder decision at G8. Not a code defect. |
| `test_build_next_9_staging_uat_execution.py` | 9 | 9 | Staging UAT, launch-gate, go-live runbook, pilot go/no-go evidence packages from V4 (READMEs, `outputs/` reports, decision matrices, screenshots) | Documentary. Regenerate against the V5 staging service as part of G8's UAT closure, or retire by founder decision at G8. Not a code defect. |
| `test_build_next_12_prep_staging_inputs.py` | 8 | 8 | Staging UAT, launch-gate, go-live runbook, pilot go/no-go evidence packages from V4 (READMEs, `outputs/` reports, decision matrices, screenshots) | Documentary. Regenerate against the V5 staging service as part of G8's UAT closure, or retire by founder decision at G8. Not a code defect. |
| `test_build_next_12_closure.py` | 6 | 6 | Staging UAT, launch-gate, go-live runbook, pilot go/no-go evidence packages from V4 (READMEs, `outputs/` reports, decision matrices, screenshots) | Documentary. Regenerate against the V5 staging service as part of G8's UAT closure, or retire by founder decision at G8. Not a code defect. |
| `test_build_next_7_launch_gate.py` | 6 | 6 | Staging UAT, launch-gate, go-live runbook, pilot go/no-go evidence packages from V4 (READMEs, `outputs/` reports, decision matrices, screenshots) | Documentary. Regenerate against the V5 staging service as part of G8's UAT closure, or retire by founder decision at G8. Not a code defect. |
| `test_build_next_7a_staging_uat_evidence.py` | 6 | 6 | Staging UAT, launch-gate, go-live runbook, pilot go/no-go evidence packages from V4 (READMEs, `outputs/` reports, decision matrices, screenshots) | Documentary. Regenerate against the V5 staging service as part of G8's UAT closure, or retire by founder decision at G8. Not a code defect. |
| `test_build_next_8_go_live_runbook.py` | 6 | 6 | Staging UAT, launch-gate, go-live runbook, pilot go/no-go evidence packages from V4 (READMEs, `outputs/` reports, decision matrices, screenshots) | Documentary. Regenerate against the V5 staging service as part of G8's UAT closure, or retire by founder decision at G8. Not a code defect. |
| `test_gate7_pilot_evidence_privacy_protocol.py` | 5 | 0 | Staging UAT, launch-gate, go-live runbook, pilot go/no-go evidence packages from V4 (READMEs, `outputs/` reports, decision matrices, screenshots) | Closed: `docs/PILOT_EVIDENCE_PRIVACY_PROTOCOL.md` written for the V5 pilot on 2026-09-11 (baseline adjustment `pilot_documents_baseline_reduction`); all five pins pass and the nodes are removed from the baseline. |
| `test_gate7_pilot_support_runbook.py` | 5 | 0 | Staging UAT, launch-gate, go-live runbook, pilot go/no-go evidence packages from V4 (READMEs, `outputs/` reports, decision matrices, screenshots) | Closed: `docs/PILOT_SUPPORT_RUNBOOK.md` written for the V5 pilot on 2026-09-11 (baseline adjustment `pilot_documents_baseline_reduction`); all five pins pass and the nodes are removed from the baseline. |
| `test_build_next_19_founder_acceptance_ledger.py` | 3 | 3 | Staging UAT, launch-gate, go-live runbook, pilot go/no-go evidence packages from V4 (READMEs, `outputs/` reports, decision matrices, screenshots) | Documentary. Regenerate against the V5 staging service as part of G8's UAT closure, or retire by founder decision at G8. Not a code defect. |
| `test_build_next_20_bn12_closure.py` | 3 | 3 | Staging UAT, launch-gate, go-live runbook, pilot go/no-go evidence packages from V4 (READMEs, `outputs/` reports, decision matrices, screenshots) | Documentary. Regenerate against the V5 staging service as part of G8's UAT closure, or retire by founder decision at G8. Not a code defect. |
| `test_build_next_21_pilot_go_no_go.py` | 3 | 3 | Staging UAT, launch-gate, go-live runbook, pilot go/no-go evidence packages from V4 (READMEs, `outputs/` reports, decision matrices, screenshots) | Documentary. Regenerate against the V5 staging service as part of G8's UAT closure, or retire by founder decision at G8. Not a code defect. |
| `test_rf18_qa_uat_public_launch_readiness.py` | 3 | 3 | Staging UAT, launch-gate, go-live runbook, pilot go/no-go evidence packages from V4 (READMEs, `outputs/` reports, decision matrices, screenshots) | Documentary. Regenerate against the V5 staging service as part of G8's UAT closure, or retire by founder decision at G8. Not a code defect. |
| `test_rf19_staging_uat_evidence_capture.py` | 3 | 3 | Staging UAT, launch-gate, go-live runbook, pilot go/no-go evidence packages from V4 (READMEs, `outputs/` reports, decision matrices, screenshots) | Documentary. Regenerate against the V5 staging service as part of G8's UAT closure, or retire by founder decision at G8. Not a code defect. |
| `test_build_next_12a_uat_account_seed.py` | 2 | 2 | Staging UAT, launch-gate, go-live runbook, pilot go/no-go evidence packages from V4 (READMEs, `outputs/` reports, decision matrices, screenshots) | Documentary. Regenerate against the V5 staging service as part of G8's UAT closure, or retire by founder decision at G8. Not a code defect. |

## Resolved files (no failing nodes on the 8 Sep run)

| Test file | Baseline | Failing now | Cause | Action |
|---|---:|---:|---|---|
| `test_build_next_13c_rider_intake_shell.py` | 4 | 0 | Resolved before this map was written; listed so the file inventory stays complete. | None. |
| `test_landing_horse_passport_copy.py` | 2 | 0 | Resolved before this map was written; listed so the file inventory stays complete. | None. |
| `test_stripe_live_config_readiness.py` | 1 | 0 | Resolved before this map was written; listed so the file inventory stays complete. | None. |
| `test_stripe_webhook_projection_readiness.py` | 1 | 0 | Resolved before this map was written; listed so the file inventory stays complete. | None. |
| `test_trust_workflow_tw0_tw1.py` | 6 | 0 | Resolved before this map was written; listed so the file inventory stays complete. | None. |
| `test_trust_workflow_tw10.py` | 3 | 0 | Resolved before this map was written; listed so the file inventory stays complete. | None. |
| `test_trust_workflow_tw2_tw3.py` | 4 | 0 | Resolved before this map was written; listed so the file inventory stays complete. | None. |
| `test_trust_workflow_tw4_tw5.py` | 4 | 0 | Resolved before this map was written; listed so the file inventory stays complete. | None. |
| `test_trust_workflow_tw6_tw7.py` | 5 | 0 | Resolved before this map was written; listed so the file inventory stays complete. | None. |
| `test_trust_workflow_tw8.py` | 3 | 0 | Resolved before this map was written; listed so the file inventory stays complete. | None. |
| `test_trust_workflow_tw9.py` | 5 | 0 | Resolved before this map was written; listed so the file inventory stays complete. | None. |

## How to refresh this map

Run the gate's own inputs (see `backend/tests/README.md`), parse the `FAILED` lines of the pytest short summary, and re-apply the file-to-gate assignments above. Any file not listed here is a new failure and must be root-caused before it is assigned anywhere; the baseline is never expanded to absorb it.
