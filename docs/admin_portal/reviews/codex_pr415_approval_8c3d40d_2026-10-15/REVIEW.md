# Codex delta review — PR #415 — APPROVED

Reviewed 15 October 2026. PR: https://github.com/rianray2012-coder/EquineSync-V5/pull/415

| Identity | Value |
|---|---|
| Approved head | `8c3d40de709a8fd76e891c329bde8e508be680d4` |
| Earlier reviewed head | `0fc1595df0102c971ff15c6976a4e67334fa4b80` |
| PR base | `ba6fc6482ffecace19a718a4ebc11aa3182531c1` |
| Verdict | **APPROVED — technical review; no blocking findings** |
| GitHub state observed | Open; auto-merge not armed; required review still outstanding; all six reported checks/statuses successful |

The approval applies to the full head above after reviewing the delta from `0fc1595`, with the unchanged portions carried from the earlier source review. The earlier head was REWORK; this is a new technical approval.

## Findings resolved

**R-415-01 — resolved.** `AdminLogin.jsx` now guards the Start over handler when `submitting` and disables the button. In the production frontend with the actual AuthContext and router, a held verification response left the code step visible, hid credentials, and disabled both submit and Start over. Invoking the disabled button's native click did not change the form. Releasing a successful response established the synthetic session and reached `/admin/portal/support`. A separate held response released as a wrong-code 401 re-enabled the controls; Start over then returned to usable credentials, cleared the error, and created no session. The four new deferred-response page tests cover the requested transitions. The fix does not cancel an in-flight request or alter shared session handling.

**R-415-02 — resolved.** The source comments, packet, backlog, handoff and build record consistently state that the page offers no remember-device control and passes `remember_device=false` when challenged, while shared AuthContext.login may forward an existing device token and the server may accept it. Mandatory enrollment, remembered-device policy for platform roles and step-up remain P01-D / D-03. The new device-token test file uses the real AuthProvider and actual localStorage with mocked API/token and native/analytics adapters: it verifies the exact login payload and session commit when a stored token is accepted, and credentials-only/challenge behavior without a token. A browser case independently confirmed forwarded-token behavior with a synthetic session response. None of these tests proves a live server accepts a particular token.

## Verification

| Check | Independent result |
|---|---|
| Source identity and scope | Clean checkout at the approved full head. Only AdminLogin.jsx changes at runtime in this delta; AuthContext, API/session handling and backend runtime remain unchanged |
| Full frontend component suite | **71 suites / 284 tests passed**, zero failed or skipped; 35 AdminLogin cases and 2 device-token cases included |
| Production frontend build | Passed in CI mode, using a localhost API URL and source maps disabled |
| Guard and platform-role isolation checks | **14 passed**; isolated local MongoDB database removed afterward |
| Rendered browser scenarios | **7 completed**, with no uncaught page errors or framework overlay; actual production frontend/router/AuthContext, synthetic API responses |
| Desktop/mobile interaction | Wrong-code retry then success, expired challenge, idle restart, customer denied, existing remembered device, delayed success, delayed failure and uppercase-login redirect behavior checked; mobile code step has no horizontal overflow |
| Browser console | Only three expected 401 resource messages from deliberately rejected synthetic responses |
| Stored earlier review pack | **26/26 checksums** verified against both Git blobs and working files; narrow guard exception names exactly its archived jest_summary.json |
| Historical preservation | 263 previous review files and 33 earlier evidence files preserved, excluding the deliberately maintained P01-C build record |
| Authored whitespace | Clean for the delta with CRLF allowance and archived review files excluded |
| GitHub | Exact head unchanged; all reported CI/deployment statuses green when checked; no approval or merge action performed by Codex |

The prior pack's external original ZIP remains dataless and was not hydrated. This review verifies the repository archive's own checksums and historical Git/source identities; it does not claim a fresh comparison with the external ZIP. The guard exception is one exact archived JSON path, with no wildcard or broader relaxation.

## Non-blocking note

**N-415-01:** the P01-C build record's acceptance-section heading still says “31 cases”; its table and run paragraph correctly state 35 page cases plus 2 integration cases. Tidy that heading at the next substantive records touch. No separate commit or new review cycle is needed solely for this note.

AL-15's “exactly once” assertion is scoped to its mocked navigate function. The independent real-router browser checks verify the final safe destination and state transitions; they do not claim a count of internal navigate calls. This does not affect approval.

## Limits and next step

This is local frontend and source-contract evidence. Browser API replies were synthetic; all requests outside localhost were intercepted. No real authentication backend, staging account, provider, production system, TOTP/recovery-code validation, durable audit storage, or session-expiry policy was exercised. Third-party web fonts were intercepted, so screenshots use fallback fonts. The new builder mutation count was not independently rerun.

The browser used installed Playwright because the Browser plugin was unavailable. Screenshots were inspected at 1365×900 and 390×844. Installing the Browser plugin would provide the preferred integrated path for future UI reviews.

Under the existing Founder merge workflow, the builder can recheck the full approved head and proceed with squash auto-merge pinned to it, subject to required checks and the Founder's GitHub approval. If the head changes, return that delta before carrying this approval forward. After merge, record the actual merge SHA and verify its tree matches the reviewed tree. Store this approval pack with the next substantive records touch; no pack-only commit is requested.

This is **not Founder acceptance of P01-C**, ADM-003 completion, APG-01 closure, resolution of D-03, staging verification or production authorization. ADM-003 remains open for part 2.

## Evidence and reproduction

`source_identity.json`, `github_snapshot.json`, `validation_summary.json`, and `artifact_and_r41502_review.json` carry identity and disposition details. Frontend command/environment metadata and logs accompany the suite/build results. `jest_summary.json` retains totals and the two affected suites, rather than the entire historical test inventory. The production frontend came from an exact `git archive 8c3d40d frontend` outside the repository, linked to existing node_modules; no dependencies were installed. `run_frontend_checks.py` reproduces those test/build commands in that prepared archive.

`browser_probe.cjs` serves the adjacent build on localhost port 4315, mocks API responses, intercepts outside requests, and writes `browser_probe.json` plus screenshots. Its fixtures, passwords, codes and tokens are explicitly synthetic. `auth_ui_probe.cjs/json` separately exercise the exact component with a real memory router. `run_guards.py` uses an isolated local database and label `records`, accurately identifying the existing clean checkout. No repository source or Git state was changed during review.
