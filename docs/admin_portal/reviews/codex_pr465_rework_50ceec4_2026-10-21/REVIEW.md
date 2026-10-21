# Codex review — PR #465 at 50ceec4
21 October 2026. **REWORK. Keep auto-merge off.**

Reviewed head: `50ceec464dcdc3c964f8e5248a7b7500b862c589`
Reviewed base: `45562284e59acc7b68f7c268c56fc64a3a8df7a1`
Head tree: `aebe721a492dcbc5d2f836f624f1e3ec623c72a5`
Parents: `7198af3ed3ea15450eb519ac116150e2b532b85f` + reviewed base.
PR: https://github.com/rianray2012-coder/EquineSync-V5/pull/465

This is an independent technical review of the actual merged source, including the #462 password-reset epoch integration. No approval from an older head carries here. Builder files and GitHub state were not modified; all effect probes used synthetic data and stubs. This is not Founder acceptance, ADM-003 completion, APG-01 closure, staging verification or production authority.

## R-465-M01 — P1: three notification entry points still bypass fresh step-up

**Root:** `backend/core/privileged_session.py:120–125` and alias inventory `:158–166`.
Supporting code: `backend/notifications.py:896,912–916,1160–1161`; `backend/core/notification_editor_commands.py:84–86`.

A valid platform session with an eleven-minute-old step-up is accepted by:
- `POST /api/notifications/sms/proof-send`: HTTP 200 and synthetic SMS dispatch.
- `POST /api/notifications/drain`: HTTP 200 and synthetic global drain dispatch.
- `POST /api/editor-commands/notification_sms_proof/send`: HTTP 200/completed and synthetic SMS dispatch.

These paths are absent from the new sensitive-action inventory; the underlying SMS/drain handlers require a platform verdict but do not enforce fresh step-up. A client-supplied confirmation flag is not recent MFA. The own-device push exception is separate and does not cover arbitrary-recipient SMS or global drain.

The probe uses real route factories and the real privilege evaluator. Bare-session direct requests return 403/no_session with no effect, a minimal control handler at a protected inventory path returns 403/step_up_required, and a fresh SMS proof succeeds. Thus the missing boundary is specifically recent same-session MFA, not all authentication. Provider and drain counters demonstrate entry into the effect, not live delivery.

**Repair:** add both direct paths and the SMS editor alias to the named inventory; enforce step-up in the underlying handlers before the first effect so alternate entry points are covered. Preserve the own-device push exception. Add stale/bare/fresh tests for all three routes, asserting zero provider/drain effects on refusal. The existing inventory self-consistency test cannot detect an omitted action by itself.

Evidence: `artifacts/routes50/route_stepup_probe.py`, `route_stepup_probe_output.json`, `review.md`. Seven asserted cases.

## R-465-M02 — P2: unknown step-up persistence restores an already-used recovery code

**Root:** `backend/routes/auth.py:970–982`, especially `:972–974`.
Supporting code: `backend/core/privileged_session.py:457–462`; `backend/core/mfa.py:131–149`.

The broad exception handler restores a claimed recovery code whenever `record_step_up` raises. A write can land before its acknowledgement is lost. In the exact-head fault probe:
1. The recovery code is consumed.
2. Session A's `step_up_at` is written, then a synthetic lost-acknowledgement exception is raised.
3. The handler restores the code even though A now passes the sensitive-action gate.
4. The same code steps up session B; both A and B pass.

This defeats one-use recovery under an ambiguous storage outcome. Generation/secret/epoch bindings are valuable but do not answer whether the first grant persisted. The probe calls the real route body/helpers over synthetic storage; it does not exercise HTTP authentication or claim an attacker can cause a database fault.

**Repair:** restore only after a confirmed non-grant. For an unknown outcome, keep the credential spent or unknown until reconciliation, or durably invalidate the potentially upgraded session before restoring. Preserve safe restoration for a confirmed refusal and all factor/epoch bindings. Add landed-write/lost-ack, confirmed-no-write and unresolved-readback cases; assert one code never grants two usable session proofs.

Evidence: `artifacts/validation/auth_fault_probe.py` and `.log`.

**Related record correction N-465-M01:** `PLATFORM_MFA_RECOVERY_RUNBOOK.md:23` promises that an unknown consumption leaves the code “still usable.” The second fault probe performs the removal before raising: no proof is granted, but the code is gone and retry fails. Say that the code may have been consumed, with another recovery code/documented recovery path as the next step. Do not promise reuse.

## R-465-M03 — P2 functional blocker: cancelling replacement still permits a later confirmation

**Root:** `frontend/src/components/MfaCard.jsx:99–103`; cancellation controls `:149,169`.

The pending step-up retains a captured confirmation action and code. “Not now” stays enabled, hides the step-up form, and allows the enrollment “Cancel” control to abandon replacement. When the delayed step-up succeeds, the continuation nevertheless sends another `/auth/mfa/confirm` request and displays the resulting recovery codes.

The second sensitive request is sent **after** cancellation; this is not a request already sent before the user cancelled. The real-component Jest reproducer confirms both forms disappear before the promise resolves and then observes the new confirmation request.

**Repair:** either disable cancellation and guard handlers while this request owns a sensitive continuation, or invalidate the continuation on cancellation/unmount and check its generation before dispatching the follow-up action. Keep the legitimate same-secret confirmation retry. Add deferred-success tests showing cancelled flows cannot dispatch a new confirmation (or cancellation remains unavailable until completion).

Evidence: `artifacts/frontend50/cancel_replay.test.jsx`, `jest_results.json`, `REVIEW.md`.
This remains a P2 functional PR finding. The security scan excludes it from vulnerability findings because no adversarial authority crossing was demonstrated; it does not claim account takeover.

## Integration checks that held

- `test_password_reset_sessions.py` and `test_reset_session_routes.py`: **74 passed** independently with real application helpers and synthetic test storage.
- Source tracing found no confirmed route by which an old authenticated proof acquires the new reset epoch. Refresh retains its authenticated epoch, both bearer dependencies check access epoch, and the recovery-sign-in removal keeps the epoch CAS.
- The merge's fake collection adaptation supports scalar-against-array matching and `$pull`; the CAS test still asserts 401, code retained and no session.
- All 38 source/frontend-test inventory files were reviewed, with supporting traces and review of the remaining changed backend-test/record/archive files. Total diff: 245 files. Historical archived code is evidence, not an active runtime surface.
- Authored whitespace passes with the CRLF allowance and archived reviews excluded. Disposable checkout remains tracked-clean.

## Measured evidence and limits

| Check | Independent result |
|---|---|
| Reset-session suites | 74 passed; no network/process attempts |
| Current changed frontend suites | 73 authored tests passed across four suites |
| Independent frontend reproducer | 1 passed, proving the unwanted post-cancellation dispatch |
| Recovery fault probe | 1 passed, proving both duplicate grant and the inaccurate runbook promise |
| Notification probe | 7 asserted control/reproduction cases |
| Supplemental backend regression selection | 41 passed, 1 failed because the reviewer fence blocks an existing bootstrap subprocess test; setup also attempted blocked network operations. This is not presented as a clean gate or product regression. |
| Full backend/frontend/build | Not independently rerun in full |

The Python launcher excludes shared conftest/lifespan, sets synthetic test configuration and blocks socket/process activity. This bounds the local evidence and does not replace required CI or a deployed test. No real Mongo transaction, SMS, mail, staging, production or live browser flow was performed.

At the final read-only snapshot, the reviewed head remained published, auto-merge was null, and all six listed GitHub/Vercel checks were green, including the backend **known-failure non-regression** gate. GitHub reported BEHIND. The independently queried current main ref was `894b2b5d9ddf96868b79d2b60a7b58eabcef3e07`; it is outside the fixed reviewed range. See `artifacts/identity_and_ci.json` for exact times, identities and URLs. Green CI does not resolve the reproductions above. Return any repaired/integrated head for fresh review.

## Nonblocking records/evidence notes

- N-465-M02: `backend/scripts/reset_platform_mfa.py:129–146` calls the database barrier clock the same clock as session issuance. Session rows use the application's clock. Keep the independent epoch fence and existing cross-clock residual limitation clear.
- N-465-M03: the archived `codex_pr465_rework_bddc715_2026-10-19` manifest has 52 matching available files and one missing Git-tracked artifact, `evidence/ci_backend_report.zip`. There is no digest mismatch. Historical “53/53 from resident copy” is not disproved, but the repository archive alone is not self-contained. Preserve original bytes; identify the external retained copy if needed.
- Other checked manifests: P01-D 1/1; CI repair independent review 4/4; CI repair pack 65/65; #464 approval 25/25. Details in `artifacts/archive_integrity.json`.

## Return from builder

Fix R-465-M01 through M03 and the inaccurate recovery guidance, preserve the reset epoch controls, add the bounded regressions, and return the exact new head/base with current CI. Do not arm or merge this head. No new Founder policy decision is needed to address these implementation defects.

The accompanying evidence ZIP contains this handoff, probes, logs, harness configuration, source excerpts and a SHA-256 manifest. Some reproducer/config paths point to this review machine; adjust paths to a disposable checkout of the exact head without changing assertions. Do not execute probes against staging or production.
