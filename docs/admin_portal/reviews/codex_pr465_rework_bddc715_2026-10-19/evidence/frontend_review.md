# PR 465 frontend integration review

Exact source: `bddc7152bed8bed366f8c913bcb69f187ee8b1b2`, compared with `65b550e8affae2f99d3e55cdf04797b611efa783`. No repository or tracked source edits. Only a dependency symlink in the disposable source; all probes live beside this report.

## Findings (root reviewer assigns final IDs)

### UI-1 — P1: The new sign-in-again links return to the same refused session

Changed anchors: `frontend/src/pages/admin/AdminLayout.jsx:90-91` and `:108-109`; unchanged integration: `frontend/src/pages/admin/AdminLogin.jsx:65-70`, `frontend/src/context/AuthContext.jsx:65-69`.

When an authenticated platform user receives `expired_idle`, `expired_absolute`, `revoked`, `mfa_not_proven`, `no_session`, or `no_verdict`, the new full-page sign-in link preserves the existing ordinary tokens. The real AuthProvider restores the user from `/auth/me` (ordinary access deliberately continues), and AdminLogin immediately redirects any platform-role user back to the target without checking the privileged verdict. AdminLayout displays the same refusal again, without a login form or its normal sign-out toolbar. The first-enrollment completion path has the same failure: enabling MFA intentionally leaves the password-only session `mfa_not_proven`, and its Sign in again link bounces back to the ended notice. This prevents the sole Founder from completing the advertised enrollment/expiry recovery through the portal.

Reproduced with real AuthProvider, AdminLogin, AdminLayout and MemoryRouter; API mocks supply the documented `/auth/me` response. The full-page anchor is followed by unmounting and mounting its actual href with unchanged tokens, which matches browser document navigation. All six refusal cases and the enrollment transition reproduce (7 assertions/cases, no login POST).

Repair: implement an explicit reauthentication transition that either safely ends this session through the existing recovery/logout lifecycle, or allows reauthentication without the automatic already-signed-in bounce. Do not clear unrelated sessions or bypass dirty-work protections. Cover the actual provider+router flow and successful return after a code, not only the href attribute. Existing customer navigation/access must remain intact.

### UI-2 — P1: Cross-origin responses hide the header that drives step-up and expiry UI

Changed anchor: `frontend/src/pages/admin/AdminLayout.jsx:59-63`; prerequisite not changed: `backend/server.py:786-792`.

The new interceptor relies exclusively on `X-Privileged-Session`, but CORSMiddleware sets allowed request headers and never exposes this response header. In the supported separate frontend/API origin arrangement, browser JavaScript cannot read it. Step-up is not represented by the `/auth/me` initial verdict either: a still-valid session returns `ok: true`, and the refused action's header is the only trigger. Sensitive actions therefore return 403 without opening the only step-up prompt. First login also returns `user_safe_with_context` without the additional `/auth/me` verdict, so that initial enrollment panel depends on this header until a reload.

`frontend_cors_probe.py` parses the exact server CORSMiddleware keyword settings, substitutes only a synthetic allowed origin, and uses the real Starlette middleware on an in-process 403 response. Raw header is `step_up_required`; allow-origin is correct; `Access-Control-Expose-Headers` is absent. A positive control adds explicit `X-Privileged-Session` exposure and produces the expected expose header. This is an ASGI/header-contract reproduction, **not a live browser/deployment observation**. Browser interpretation is documented by [MDN's response-header reference](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Access-Control-Expose-Headers): non-safelisted response headers must be explicitly exposed to cross-origin scripts.

Repair: expose this specific safe verdict header (or use an equivalent stable structured response body), keeping credential/origin restrictions. Add a cross-origin response-contract test, and assert the actual interceptor handles the browser-visible error. Do not treat `allow_headers=['*']` as response-header exposure. Same-origin unit mocks do not cover this contract.

### UI-3 — P2: The documented recovery replacement control does not exist

Changed anchor: `docs/admin_portal/PLATFORM_MFA_RECOVERY_RUNBOOK.md:15` (also coverage claim line 7); existing integration `frontend/src/components/MfaCard.jsx:53,70`.

Runbook A tells an MFA-enrolled operator, after a recovery-code login, to open second-factor settings and start enrollment again. The real MfaCard presents enrollment only while `!status.enabled`; an enabled account has only Turn off. There is no replacement action elsewhere in the frontend. Turning the factor off is not that documented replacement path: this PR revokes all sessions, changes session_version and requires a new enrollment/sign-in sequence. In addition, outside the fresh 10-minute window the settings page is outside AdminLayout, so its privileged step-up response does not open the new shell-only dialog. Backend PD-12 directly calls enrollment endpoints and does not demonstrate the runbook can be followed in the UI.

Reproduced by rendering real MfaCard with the enabled status returned for a recovery-code sign-in: Turn off exists, no enrollment or replacement action/form exists (one observation test).

Repair: provide and test the protected replacement flow on the real settings surface, including step-up when needed, or document a concrete supported operator procedure that actually exists and test that exact procedure. Do not assert an end-to-end browser runbook from an API-only sequence. Keep original codes/secret until replacement is confirmed, and do not weaken D-03.

## Non-blocking wording note

Reusing MfaCard in the new enrollment panel also shows its generic statement that remembered devices skip MFA for 30 days (`MfaCard.jsx:42`), directly below the platform-specific statement that they never substitute. Contextualize that copy for platform roles when touching the component. Existing AdminLogin comments about whether a platform-role saved token is accepted are now historical, too.

## Validation

- Existing exact-head focused suite: **5 suites, 69 tests passed**, 0 failed (`frontend_focused_tests.log`): AdminLayout privileged-session, AdminLogin, MfaCard, AuthContext resume and device-token files.
- Independent observation probe: **8 cases passed**, each asserts the defect rather than intended healthy behavior (`frontend_integration_probe.test.jsx`, `.json`, `.log`). These are counterexamples, not acceptance evidence.
- CORS: exact middleware arguments probed plus one explicit-header positive control (`frontend_cors_probe.py`, `.json`). No browser, provider, staging, or production action.
- First attempt at external Jest harness failed before collecting tests because image imports lacked a stub. That harness-only failure is preserved in `frontend_integration_harness_first.*`. Adding an external static asset stub produced the 8-case run above. No application source changed.

## Reproduction commands

From exact source `frontend/`:

```sh
CI=true NODE_ENV=test /usr/local/bin/npm test -- --watchAll=false --ci --runInBand --runTestsByPath src/pages/admin/AdminLayout.privilegedSession.test.jsx src/pages/admin/AdminLogin.test.jsx src/components/MfaCard.test.jsx src/context/AuthContext.resume.test.jsx src/context/AuthContext.deviceToken.test.jsx
NODE_ENV=test CI=true /usr/local/bin/node /Users/rianray/EquineSync-V5/frontend/node_modules/jest/bin/jest.js --config /tmp/equinesync-pr465-bddc715/review_pack/evidence/frontend_jest.config.cjs --runInBand --json --outputFile=/tmp/equinesync-pr465-bddc715/review_pack/evidence/frontend_integration_probe.json
/Users/rianray/EquineSync-V5/.venv/bin/python /tmp/equinesync-pr465-bddc715/review_pack/evidence/frontend_cors_probe.py
```

Local dependency versions are those installed in the shared V5 frontend `node_modules`; no dependency install occurred.
