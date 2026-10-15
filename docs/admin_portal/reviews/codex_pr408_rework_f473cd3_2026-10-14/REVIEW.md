**Codex review: REWORK — PR #408 at f473cd3 — 14 October 2026**

Reviewed [PR #408](https://github.com/rianray2012-coder/EquineSync-V5/pull/408), head `f473cd31ed4118f4595926e958f4c4d75d6ee8a5`, base `39b4cf02106f9c4c3f9329d0b62382c6678dc679`. Four findings below block this verifier's technical approval. Keep auto-merge off and return the corrected head for review before the Founder runs it.

The independent focused suite passes **77/77** (30 verifier tests and 47 existing tests; four warnings). Actual OS-signal probes establish that cancellation and cleanup work after the login tokens are registered. The remaining defects concern unsafe response handling, session attribution, uncertain sign-in outcomes, and exception output. Reproductions use synthetic local fakes; none establishes an incident on staging.

**R-V01 — P2: validate the login and session ownership before requests or revocation.**

Locations: `backend/scripts/apg_staging_operator_verify.py:131–144, 158–173`. `login_ok` can be false while a nonempty access token still reaches both portal GETs. Cleanup then calls `_revoke_and_verify` before checking the refresh row's owner. Its fallback updates by hash alone. A failed check after mutation does not enforce the promised scope.

Offline evidence: a wrong user ID with `support_admin` still triggers both portal requests. In a separate injected response returning a preexisting different user's refresh token, logout 500 causes direct revocation of that other user's row before the owner check fails. Returning a preexisting token for the expected operator revokes that older session and produces PASS. These latter cases deliberately simulate bad login responses; the current authentication implementation is not claimed to return them normally.

Required correction: stop portal probes on any failed login validation. Before using a refresh token for logout or direct fallback, establish that the database row belongs to the expected operator and is attributable to this invocation, rather than a baseline session. Include the expected owner and proven session identity in any direct update. Cleanup may still be needed after a failed response check, but only for a session whose ownership and provenance have been established. Report ambiguous ownership as unknown and do not mutate an unrelated or preexisting session.

Acceptance: wrong identity, email, role, MFA result, status or missing tokens produces no portal GETs; a wrong-owner or preexisting returned token does not revoke that row; a new, attributable operator session is still cleaned up on a failed verification. Add assertions about HTTP calls and unchanged rows, not only the final exit code. Existing wrong-identity fakes always insert the token under the expected operator and therefore miss the wrong-owner mutation.

**R-V02 — P2: compare session identities; equal counts and an absent row are insufficient proof.**

Locations: `backend/scripts/apg_staging_operator_verify.py:92–98, 170–173, 183–187`. The final check compares totals, and an absent returned-token row passes both revocation and ownership checks. Binding to Render configuration and finding the expected user do not establish that this returned token was ever observed in that database.

Offline evidence: one baseline operator session ends while a second new session is present. After the known run token is revoked, the count is still one, so the verifier returns PASS despite the new active row. A second case persists a row different from the returned token; the returned row is absent, an older row ends concurrently, and the verifier again passes with a new active row remaining. These are explicitly injected response/concurrency faults, not a live concurrency claim.

Required correction: keep the baseline row identities in memory, compare the final active set against that baseline, and require an empty new-active difference. Recheck the expected user ID after the run as well as the role. Treat an absent row as confirmed cleanup only when issuance/ownership was previously established or another sufficiently narrow reconciliation proves the result; otherwise report unknown. Keep raw tokens, token hashes and session identifiers that act as credentials out of printed evidence. Do not automatically revoke a concurrent legitimate sign-in merely because it is new.

Acceptance: a baseline revocation cannot offset a new active row; absent-before-ever-observed is not accepted as proof of ownership; a known run row subsequently deleted is handled safely; unknown readback fails; unrelated concurrent rows are preserved. The dedicated-account convention can reduce concurrency likelihood, but it does not make counts an identity check.

**R-V03 — P2: preserve cleanup across the login-response boundary and represent uncertainty explicitly.**

Locations: `backend/scripts/apg_staging_operator_verify.py:120–129, 149–163` and the guarantee at `34–38`. Tokens are registered only after the login await returns. The real login route stores the refresh row before returning its response (`backend/routes/auth.py:792–801`). Cancellation or a transport error can therefore occur after the write but before registration.

Offline evidence: a real SIGINT at that boundary exits 130, closes both clients, records `session: null`, makes no logout attempt, and leaves the synthetic new row active (counts 1 → 2). A lost-response exception also leaves an active row and exits 1. Both are detected failures, not false passes. They disprove the claim that only a hard kill can bypass effective session cleanup.

Required correction: defer cancellation through a bounded login-completion/token-registration phase, then clean up the attributable session before returning interruption. Merely shielding an untracked task and abandoning its result is insufficient. For a genuinely unrecoverable response, track an explicit uncertain login/session state and provide bounded reconciliation or recovery. A per-run correlation marker stored by the existing session-creation path, combined with expected user ID, baseline identities and a time bound, is one possible approach. Never use account-wide revocation or guess which concurrent session belongs to the run. If ownership cannot be resolved safely, a nonzero unknown result with a precise safe recovery procedure is acceptable; do not claim verified cleanup.

Acceptance: actual cancellation after server-side issuance but before response delivery is exercised; recoverable responses lead to verified narrow cleanup and exit 130; irrecoverable responses report unknown with actionable recovery; unrelated sessions remain untouched. Correct the next-run claim: today's next run merely adopts an old leftover into its baseline and may pass, so `after_no_new_active_sessions` is not a detector for previous-run residue. Preserve the documented unavoidable SIGKILL/power-loss limitation.

**R-V04 — P2: prevent raw exception text from entering the evidence.**

Locations: `backend/scripts/apg_staging_operator_verify.py:153, 161, 175–189, 286, 290`; imported `_err` at `backend/scripts/apg_p01a_staging_specimens.py:307–308`. `_err` copies `str(exc)[:300]`; truncation is not redaction. The pre-sign-in Render refusal path is safer, but async setup, probe and cleanup paths print exception text without an equivalent boundary.

Offline evidence: the installed `h11.Request` header validator rejected a malformed synthetic bearer token and included its value in `LocalProtocolError`. The verifier printed that token value in its summary. This uses the actual library validator through a fake adapter, with no network or real token. It is not proof that an ordinary valid JWT or current MongoDB credentials have leaked.

Required correction: use controlled error codes/phase/type-only diagnostics in the public summary, or a robust redaction layer applied to every output path including reused helper errors. Do not depend on today's typical Motor server-selection wording. Known Render key, password, Mongo URI, access and refresh token values must never appear, including escaped representations of malformed values.

Acceptance: inject exceptions containing each synthetic secret in setup, login/probe and revocation/readback paths, and retain a real malformed-header case. Assert that stdout, stderr and any evidence file exclude those values. Keep enough controlled diagnostics to identify the failed phase. The original capture helper need not be changed if the new verifier safely wraps its diagnostics.

**Answers to the eight requested checks**

| Point | Review result |
|---|---|
| 1. Python 3.11 real signal handling | Verified locally with real SIGINT, SIGTERM and SIGHUP during awaited portal requests: exit 130, newly issued refresh row revoked, unrelated row preserved, clients closed. Second INT/TERM/HUP during awaited cleanup is ignored and cleanup completes. The handler replacement works on this macOS/Python 3.11 runtime. R-V03 covers the earlier login boundary. |
| 2. SIGKILL/power loss | An unavoidable limit. The next-run detection claim needs correction because old residue becomes baseline. A separate inspection/recovery procedure must identify prior-run uncertainty. |
| 3. Server issues session, response is lost | Nonzero failure is necessary and currently happens in the simple case. Add explicit unknown state and bounded recovery; automatic broad revocation is not acceptable. Deferrable cancellation should preserve the response and clean up. See R-V02/R-V03. |
| 4. Absent refresh row | Acceptable after established session ownership/issuance or equivalent reconciliation. Binding/preflight plus a post-mutation owner check alone is insufficient. See R-V01/R-V02. |
| 5. Counts instead of identities | Insufficient; an offline counterexample passes with a new active row. Compare identities in memory without exposing token material. |
| 6. Generic probe exception | Independently verified: exit 1, logout and confirmed revocation, existing session preserved, HTTP client closed. Add a focused regression case while revising the error path; this is not a separate blocking defect. |
| 7. Setup-error secrecy | No assurance is justified for unrestricted exception strings. The concrete reproduction is a token-bearing protocol error, not a demonstrated Motor URI leak. Fix the common output boundary as R-V04. |
| 8. Local launcher | Inspected on disk, not executed. Its executable behavior matches the pasted launcher, with additional comments: quoted cd/Python paths, child exit code captured and propagated. It targets a mutable worktree; confirm its checkout contains the reviewed/merged script before the authorized run. |

The signal observations agree with Python's documented [runner cancellation behavior](https://docs.python.org/3.11/library/asyncio-runner.html#handling-keyboard-interruption) and [Unix signal handlers](https://docs.python.org/3.11/library/asyncio-eventloop.html#unix-signals). The custom handlers replace the runner's normal SIGINT behavior; the verifier then supplies its own outcome and exit code. A first signal received only during cleanup is ignored and can finish with exit 0. TERM/HUP before installation can terminate before sign-in without a JSON summary. Reflect these limits in the wording.

**Evidence and scope**

- Exactly two files are added in #408. The reused capture script is byte-identical to its approved `e21aed4` version. Repository worktree remains clean.
- The 77-test suite ran with normal conftest against an isolated local synthetic MongoDB database, with external providers/background senders/dotenv disabled; the temporary database was cleaned afterward. See the packaged JUnit and test metadata. `git diff --check` passes. Ruff could not be rerun: it is absent from the selected venv and PATH; no package was installed.
- Additional evidence: 12 real-signal subprocess cases, seven session fault cases including a positive control, and four reliability/error cases. Test programs and results are supplied. Signal children and service/database fakes are local only. Builder-reported mutation counts were not independently rerun.
- GitHub readback at review time: OPEN, APPROVED, CLEAN, all six checks successful, auto-merge disabled, head still `f473cd3`. GitHub approval and CI do not supersede this technical REWORK result.
- No repository files were edited; no GitHub review/comment, merge setting, role change, credential read, staging helper execution, deployment or provider call was performed. The checks here do not establish current staging demotion, browser configuration, runtime log evidence, MFA policy, production promotion or APG-01 closure. Accepted P01-A / ADM-002 and #407 are not reopened by these verifier findings.

Return a corrected verifier/test delta with exact head and focused results. Keep the later staging run and Directive 38 log evidence separate. Store this review without making an additional approval-pack-only commit a condition of technical approval.
