# Codex review — PR #465, P01-D privileged sessions

**Verdict: REWORK at `bddc7152bed8bed366f8c913bcb69f187ee8b1b2`. Keep auto-merge off.**

19 October 2026. Eight blocking findings: four P1 and four P2. The basic MFA/session controls pass their submitted tests, but route coverage, single-use recovery, reset failure handling and real frontend integration remain incomplete. No Founder decision is needed to repair these findings under the accepted D-03 policy.

| Identity | Verified value |
|---|---|
| PR | https://github.com/rianray2012-coder/EquineSync-V5/pull/465 |
| Head | `bddc7152bed8bed366f8c913bcb69f187ee8b1b2` |
| Base/main at review | `65b550e8affae2f99d3e55cdf04797b611efa783` |
| Tree | `16dac38456546d04ed58de932ce355a82075333b` |
| Scope | 80 authored paths plus 26 stored review-pack members; one commit |
| Source integrity | All 106 changed files compared with exact-head Git blobs |

## R-465-01 — P1: enforce step-up against the sensitive-action inventory

**Anchor:** `backend/routes/service_provider_payments.py:736–738`; related `routes/admin_portal/users.py:485–496`, `routes/admin_portal/facilities.py:524–545`, and `tests/test_privileged_session_p01d.py:582–600`.

The new provider-invoice gate checks only an active privileged session, then enters invoice materialization and reminders. The step-up guard enumerates the older runtime `audit_policy.FAIL_CLOSED_ACTIONS`, which is narrower than the accepted sensitive/critical inventory. Through the real application, a session with 11-minute-old proof gets `403 step_up_required` on user suspension but can reactivate a suspended user and re-enable a disabled facility with persisted changes and HTTP 200. The same session reaches provider invoice automation. Its empty fixture avoids actual invoices or messaging; this proves entry past the missing pre-effect gate, not a live send.

D-03's ten-minute rule is independent of the later audit-persistence and permission work. D-08a identifies additional critical actions; P01-E3 explicitly requires D-03 step-up. Audit implementation deferral cannot define this session-policy inventory. Reconcile the named sensitive routes, including administrative resync, financial-policy/KYC overrides, recovery rewrap, facility-access grants, messaging and editor/shared aliases. Do not indiscriminately classify every ordinary mutation as sensitive.

**Repair/evidence required:** gate the approved sensitive actions before effects; preserve existing role/consent rules. Test stale proof refusal with zero domain/provider effects, fresh proof controls, missing/unproven/expired sessions and aliases. Replace the old-list-only source guard with coverage of the reviewed policy inventory. See `evidence/routes_review.md` and `routes_probe.py`.

## R-465-02 — P2: include top-level mounted platform branches

**Anchor:** `backend/tests/test_privileged_session_p01d.py:567–568`; uncovered integration `backend/notifications.py:1078–1082`.

PD-18 scans only `backend/routes/` and `backend/core/`. The mounted top-level notifications router admits a horse-owner account through its super-admin/platform-admin branch at `/api/notifications/push-proof/send-me` without checking the privileged session. A synthetic enrolled platform user with a bare token and no `sid` gets portal `403 no_session`, yet this route returns 200 and calls the synthetic push-provider stub once. The operation targets only the caller's registered device; no cross-customer access or actual push is claimed.

**Repair/evidence required:** when authority depends on platform role, require the session verdict and reconcile the messaging step-up rule; retain the ordinary admin/barn-manager branch within its existing authority. Inventory all mounted routers/helpers, including root-level modules. Test bare, unproven and expired sessions against the platform branch, with no provider call on refusal. See `routes_probe.py` and `routes_stepup_probe.log`.

## R-465-03 — P1: consume recovery credentials atomically

**Anchor:** `backend/routes/auth.py:899–902`.

The new step-up handler reads the recovery-hash list, computes a remaining list and unconditionally replaces the stored list. Two concurrent requests can both accept one single-use code for two different sessions. With two different codes, the last stale write restores a code already accepted by the other request. A subsequent request can use it again.

A real-Mongo probe calls the actual handler and session evaluator, pausing only after both reads to force a valid concurrent ordering. Both same-code requests succeed. Both different-code requests succeed but leave seven codes, rather than six, and the restored code succeeds again. Audit alone is stubbed in this isolated race probe.

**Repair/evidence required:** an acknowledged atomic conditional claim/removal before granting proof; no stale whole-list replacement. Share this operation with the sign-in recovery consumer, whose existing `$set` can otherwise restore codes removed by the corrected step-up consumer. Bind consumption to current factor state/generation. Test same-code, distinct-code, sign-in/step-up and replacement/disable races, plus failed/uncertain storage acknowledgements and sequential reuse. The unchanged sign-in race alone is not presented as a new defect. See `auth_review.md`, `auth_recovery_race_probe.py` and its JSON result.

## R-465-04 — P1: make operator reset recoverable and invalidate old credentials despite partial failure

**Anchor:** `scripts/reset_platform_mfa.py:95–109`; retry refusal at `:88–90`.

Reset clears the factor and increments session version before separate refresh/session revocations and the final audit insert. If refresh revocation fails, or the initial user write lands but its acknowledgement is lost, MFA is already off while old refresh tokens and privileged rows remain active. A retry exits 4 because the factor is now off, skipping unfinished revocation and audit work.

This is a demonstrated privilege-restoration defect, not only missing logging. Through the full application API and real local Mongo: initial password+MFA login succeeds; the injected reset revocation failure clears MFA and increments session version; the old access token is refused; a legitimate new password login and new-factor enrollment/confirmation succeed; then the **old refresh token returns 200 and its renewed access token reaches `/api/admin/portal/me` with 200**, without proving the replacement factor. The reset audit row never exists. A separate audit-insert outage leaves the reset applied but unaudited and likewise unrecoverable by rerunning the script.

**Repair/evidence required:** persist a sanitized durable intent/stable operation identity before the critical change, establish a revocation barrier that old refresh/session proof cannot cross, and make incomplete/uncertain runs reconcilable and resumable even after `mfa_enabled` becomes false. Use appropriate atomicity or durable operation state on the supported topology; success must follow verified required outcomes. Do not interpret a failed acknowledgement as no write. Revalidate target authority/state at mutation, and keep recovery credentials out of evidence. Test each write failure, landed-but-lost acknowledgement, retry/reconciliation, concurrent refresh/sign-in, and the old-refresh-after-reenrollment counterexample. See `reset_failure_probe.py/.json` and **`auth_reset_e2e_probe.py/.json`**. The latter uses real routes, middleware and dependencies, with only the reset refresh-update fault injected; no provider calls.

## R-465-05 — P1: provide an actual reauthentication transition

**Anchor:** `frontend/src/pages/admin/AdminLayout.jsx:90–91` and `:108–109`; integration `AdminLogin.jsx:65–70`.

The new “Sign in again” anchors preserve the ordinary session. On navigation, AuthProvider restores the same platform-role user from `/auth/me`, and AdminLogin immediately redirects that user back to the portal without considering the failed privileged verdict. The portal shows the same refusal; no credential form appears. First enrollment has the same loop because its password-only session intentionally remains `mfa_not_proven`.

The real AuthProvider, AdminLogin, AdminLayout and router reproduce this for all six ended/unproven codes plus the first-enrollment transition. The API mock supplies the actual documented response shape; full-page navigation is modeled by remounting the actual href with the existing tokens. No live browser observation is claimed.

**Repair/evidence required:** allow explicit reauthentication without the automatic role-only bounce, or safely end this session through the existing logout/recovery lifecycle. Preserve unrelated sessions, ordinary access and dirty-work protections. Test the integrated flow through a successful password+code sign-in and safe redirect, not just the link's href. See `frontend_integration_probe.test.jsx` and `frontend_review.md`.

## R-465-06 — P2: make the session verdict available to cross-origin browser code

**Anchor:** `frontend/src/pages/admin/AdminLayout.jsx:59–63`; prerequisite `backend/server.py:786–792`.

The new interceptor depends on the `X-Privileged-Session` response header, but server CORS never exposes it. Allowing request headers is not response-header exposure. On a separate frontend/API origin, browser JavaScript cannot read the verdict and the step-up dialog cannot open. An otherwise valid session's `/auth/me` result is `ok: true`, so it does not supply an alternative step-up trigger. New login responses also lack the augmented `/auth/me` verdict, making enrollment signaling depend on the header until a reload.

The local ASGI probe uses the exact server middleware arguments with a synthetic allowed origin: raw header present, correct allow-origin, no `Access-Control-Expose-Headers`. Explicitly exposing this one header passes the positive control. This is a middleware/browser-contract finding, not a deployed-browser test.

**Repair/evidence required:** explicitly expose this safe header or provide a stable structured response-body code; preserve origin/credential restrictions. Test the cross-origin response contract and browser-visible interceptor input. See `frontend_cors_probe.py/.json`; the browser rule is linked in `frontend_review.md`.

## R-465-07 — P2: make the documented reset command executable

**Anchor:** `docs/admin_portal/PLATFORM_MFA_RECOVERY_RUNBOOK.md:26–29`; `scripts/reset_platform_mfa.py` usage block.

From the documented backend directory, `python -m scripts.reset_platform_mfa --help` exits 1: **No module named scripts.reset_platform_mfa**. The new file is under repository-root `scripts/`, while the import resolves the different `backend/scripts` package. PD-13/14 import the module by adding root scripts to `sys.path`; they never test this launcher.

**Repair/evidence required:** choose the actual supported script/module path and working directory, update both usage sources, and test the exact documented invocation with `--help` and a synthetic dry-run subprocess. Do not silently select a different database or require an undocumented PYTHONPATH. See `reset_failure_probe.json`.

## R-465-08 — P2: make the recovery runbook's replacement path available

**Anchor:** `docs/admin_portal/PLATFORM_MFA_RECOVERY_RUNBOOK.md:15`; integration `frontend/src/components/MfaCard.jsx:53,70`.

Path A tells an enrolled operator to open second-factor settings and start enrollment again. The actual enabled-state MfaCard offers only **Turn off**; enrollment appears only when disabled. Turning off is materially different: this PR invalidates sessions and requires a fresh enrollment/sign-in sequence. Settings also lives outside the admin-shell-only step-up interceptor, so the described out-of-window prompt is not available there. PD-12 calls endpoints directly and does not prove the written UI procedure.

**Repair/evidence required:** expose and test the protected replacement flow on the real settings surface, including expired-step-up handling, or document and test a concrete supported operator procedure that exists. Retain the old factor until replacement confirmation and preserve the new one-time recovery codes. Do not describe API-only tests as proof the user-facing runbook can be followed. The real enabled MfaCard observation is included in `frontend_integration_probe.test.jsx`.

## Non-blocking notes

- **N-465-01:** the reused MfaCard says remembered devices skip MFA for 30 days directly below the new platform notice saying they never substitute. Contextualize this copy for platform roles; the old AdminLogin comments about platform saved-device policy are now historical.
- **N-465-02:** packet/build language saying every refusal is audited should distinguish attempted best-effort denial writes from confirmed durable rows. `privileged_session._refuse` catches errors and its writer schedules work; successful refusal is not proof of audit persistence. Keep this distinct from R-465-04's critical-reset durability requirement.

## Validation and evidence boundaries

- **76 submitted backend tests passed, zero failures/skips**: P01-D (all 18), P01-E durability, service-register/document guards and route-lock guards; four deprecation warnings. Real local Mongo on a dedicated synthetic database, subsequently cleared and dropped.
- **69 submitted frontend tests passed**, five suites: new privileged-session shell, AdminLogin, MfaCard, AuthContext resume and device-token behavior.
- Additional observation probes reproduced the defects: two real-application route cases; eight integrated frontend cases; CORS negative/positive controls; two recovery concurrency cases with third-use check; three reset storage-failure cases; and the full-application old-refresh-after-reset sequence. These passing observation probes assert defects, not healthy acceptance behavior.
- First external Jest harness failed before collection because an asset stub was missing; the external harness was corrected, no product file changed. An optional initial route probe encountered ObjectId response serialization outside this delta; the definitive probe omits that unrelated case. Initial logs are retained and not counted as findings.
- Stored #464 pack: **25/25 checksums, 26 members**. Stored REVIEW SHA-256 is `d44dcb74f940a6378612e07215ab816151bcbea1063774756927217a6fb306b2`, matching the prior delivery receipt reported in this conversation. Current local delivery files are iCloud placeholders; no fresh hydrated ZIP/separate-Markdown byte-identity claim is made. The P01-D build-record checksum verifies.
- Backlog: 54 unique tasks, 27 columns, CRLF and complete membership across ten gates. Authored whitespace clean, CRLF allowed and review archives excluded. ADM-003 remains in progress and packet acceptance remains unrecorded. No findings depend on treating the documented first-enrollment or continuing-ordinary-access limits as newly undisclosed defects.
- No whole-suite local backend/frontend rerun, live browser, staging, production, provider mutation, GitHub approval, rerun, comment or merge was performed. Source was extracted and reviewed without changing the shared checkout. Tests/probes use synthetic data; provider behavior in the push probe is stubbed.

## CI and next handoff

Current-head backend non-regression CI is **failed**: **5437 passed, 18 failed, zero skipped**; the configured gate calls all 18 new failures. The retained logs and source support three repair groups: 11 fabricated authentication users missing the new verdict; six module-global proof timestamps aging past ten minutes during the sixteen-minute run; one obsolete literal auth/me source assertion. The fixture-age explanation is source/log-supported, not a separately rerun clock-injection test. Repair test setup/behavioral assertions without exempting runtime gates, extending the step-up window or adding these failures to the accepted baseline. See `evidence/ci_backend_triage.md`, full job log, artifact/JUnit and parsed failure inventory. Frontend component tests/build, collectability and Vercel passed. Passing focused tests do not clear the required gate, and green CI would not resolve the eight source findings.

Repair on the branch, retain the existing scope/permission boundaries, and return the exact new head with dispositions and behavioral evidence for all eight findings. Update the packet/runbook and their checksums to the implemented behavior; preserve earlier reviews as historical records. Keep auto-merge off until review of that head and green checks. Technical review is not Founder acceptance, ADM-003 completion, APG-01 closure, or authorization for a live reset, staging or production operation.
