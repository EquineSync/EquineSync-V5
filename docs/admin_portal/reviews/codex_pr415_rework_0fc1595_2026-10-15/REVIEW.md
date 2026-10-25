# Codex technical review — PR #415 — REWORK

Reviewed 15 October 2026. PR: https://github.com/rianray2012-coder/EquineSync-V5/pull/415

- Head: `0fc1595df0102c971ff15c6976a4e67334fa4b80`
- Base: `ba6fc6482ffecace19a718a4ebc11aa3182531c1`
- Packet: P01-C, ADM-003 part 1.
- Verdict: **REWORK**. One functional issue and one required wording correction. Keep auto-merge off; return the corrected exact head for delta review.

## R-415-01 — P2 — Prevent Start over while MFA verification is pending

Location: `frontend/src/pages/admin/AdminLogin.jsx:227-234`; state reset at lines 85-89 and outstanding verification at lines 100-101. Existing AL-7 coverage at `AdminLogin.test.jsx:126-134` clicks Start over before a verification request exists.

The Start over button remains enabled during `verifyMfa()`. Clicking it removes the code step but leaves `submitting=true`: credentials reappear with a disabled “Signing in…” button. The original request still owns an active continuation. If it succeeds later, the real AuthContext saves the session and the page navigates to the portal despite the apparent restart. If the request hangs, the displayed credential form cannot be submitted. This is a UI lifecycle defect, not an MFA or role-check bypass.

**Reproduction:** receive a synthetic challenge, submit a code while holding the response, click Start over, then release a successful response. The full production frontend with the actual router and AuthContext showed credentials with submit disabled, then stored the synthetic access token and navigated to `/admin/portal/support`. See `browser_probe.json`, case `start_over_during_pending_verify`, and `start_over_pending_defect.png`. Two isolated exact-source probes independently reproduce the behavior.

**Requested correction:** disable Start over while verification is pending. This is the smallest correction within the packet; do not expand the packet into session cancellation policy. Keep Start over usable before verification and after a retryable failure. Add deferred-response tests for pending verification, delayed success, and failure/re-enabled controls. A click on the disabled control must leave the code step intact. Simply resetting `submitting` or ignoring page navigation is insufficient: the existing AuthContext commits the session before returning.

## R-415-02 — P3 — Correct the trusted-device guarantee

Locations: `frontend/src/pages/admin/AdminLogin.jsx:97-99`, `docs/admin_portal/PACKET_P01-C_ADM-003.md:28-29`, the ADM-003 status field in `docs/admin_portal/APG_BACKLOG.csv:4`, and the corresponding current-state wording in `docs/admin_portal/HANDOFF.md:5`.

The source comment and packet say the server is “always asked” for a code, and the backlog says “no trusted-device skip on the admin surface.” Those claims exceed this change. The unchanged `AuthContext.jsx:48-52` reads `equine_mfa_device` and includes it in `/auth/login`; the unchanged `backend/routes/auth.py:755-758` allows a valid trusted device to satisfy the second-factor branch. Passing `false` to `verifyMfa` prevents asking to remember a new device on this code step; it does not suppress an existing trusted-device token at initial login.

**Evidence:** the production frontend forwarded a synthetic stored device token, accepted the contract-compatible synthetic session response, and made no `/auth/mfa/verify` request. `browser_probe.json`, case `remembered_device_is_still_used`, demonstrates client behavior. Backend behavior was inspected in source, not exercised live. The independent real-AuthContext probe agrees.

**Requested correction:** replace those statements with a bounded description, for example: “The admin page offers no remember-device control and calls verifyMfa with remember_device=false when challenged. Existing remembered-device handling in AuthContext.login is unchanged; its platform-role policy remains P01-D / D-03.” Preserve runtime policy. The build record's existing “no trusted-device offer” description is supported. Add a focused regression demonstrating the existing token is still forwarded, or explicitly preserve this integration limit in the updated record.

## Checks and scope

| Check | Independent result |
|---|---|
| Exact head/base and clean checkout | Confirmed; only AdminLogin.jsx changes at runtime |
| Existing frontend suite | **70 suites / 278 tests passed**, zero failed or skipped; includes all 31 new cases |
| Production frontend build | Passed with `CI=true`, local API URL and source maps disabled; no dependency installation |
| Guard and platform-role isolation tests | **14 passed**; isolated local MongoDB, primary synthetic DB removed |
| Rendered browser checks | Six desktop/mobile scenarios on the local production build; actual router/AuthContext, synthetic HTTP responses |
| Positive UI behavior | Wrong code stays on the code step; subsequent success honors support redirect; expired challenge restores credentials; idle Start over works; customer completion renders forbidden |
| Console and page health | Zero uncaught page errors; only two expected 401 resource messages from synthetic failure cases; no framework overlay |
| Mobile rendering | 390×844 code step inspected; no horizontal overflow; no remember-device checkbox |
| Stored #414 review pack | 12/12 checksum entries verify |
| #414 merge identity | `ba6fc64` has parent `aa74b00`; tree equals approved `bb4ec31` |
| Records | N-414-01 tidy-up applied; ADM-003 remains in progress; P01-D/D-03 and APG-01 remain open |
| Authored whitespace check | Clean with CRLF allowance and archived review packs excluded |

The uppercase `/admin/portal/LOGIN` redirect is admitted by the helper, but the real router ultimately lands on the dashboard after the query is removed. No redirect loop was reproduced; this is not a blocking finding. External redirect cases pass the supplied tests. No new customer-to-platform access path was found in the reviewed change.

The browser used installed Playwright because the Browser plugin was unavailable. All non-local browser requests were intercepted. Web fonts were therefore unavailable and screenshots use fallback fonts. The screenshot also exposes pre-existing low heading contrast; the heading styling is unchanged by this PR and is not a finding against this delta.

## Evidence limits

This is local frontend and source-contract evidence. No real MFA backend, staging account, Render/Vercel dashboard, provider, or production system was exercised. The browser response stubs do not prove TOTP/recovery-code validation, audit durability, session expiry, or server policy. The builder's mutation counts were not re-run and are not adopted as independent evidence.

The external original #414 ZIP is dataless in this workspace and was not hydrated; the stored pack's own checksums and Git tree identities were verified. Repository source and Git state were not modified. No GitHub review/comment, approval, merge, or auto-merge action was performed.

Technical review is not Founder acceptance, ADM-003 completion, APG-01 closure, resolution of D-03, staging verification, or production authorization.

## Reproduction guide

`source_identity.json` records source hashes. `frontend_tests_metadata.json` and `frontend_build_metadata.json` record commands/environment. The frontend was extracted with `git archive 0fc1595 frontend`, linked to existing node_modules, and tested/built outside the repository. `GENERATE_SOURCEMAP=false` was used for the independent build. `run_frontend_checks.py` reproduces that build/test invocation in a prepared archive. `browser_probe.cjs` expects that build in its adjacent `build/` directory and installed Playwright at the recorded path. It serves only localhost on port 4315, intercepts API and all external requests, and writes the JSON/screenshots. Its defect assertion documents behavior at this reviewed head; it is not an acceptance test for the correction.

The isolated probes additionally need their recorded local checkout/dependency paths. All credentials and tokens in these probes and receipts are explicitly synthetic. `run_guards.py` is the preserved prior runner used with label `records`, so its source label correctly identifies the existing clean checkout.

For future browser reviews, installing the Browser plugin would provide the preferred integrated automation path.
