# Codex delta review — PR #465 at 3a6fdd8
21 October 2026. **REWORK: one remaining P2 under R-465-M02. Auto-merge must remain off.**

| Identity | Reviewed value |
|---|---|
| PR | https://github.com/rianray2012-coder/EquineSync-V5/pull/465 |
| Head | `3a6fdd83db6c1dc2705bbb929cb3451a2e45c82a` |
| Base/current main at final snapshot | `894b2b5d9ddf96868b79d2b60a7b58eabcef3e07` |
| Tree | `c12a04a9e4359dab13fee750de2f7c7f2989a7fe` |
| Integration | `6e5f10a27de25086fe73cd3f6120788254827a08`, parents `50ceec4` and `894b2b5` |
| Review basis | Prior exact-head review of `50ceec4`, plus inherited-main integration and this correction |
| GitHub | Same head/base; auto-merge null; all six listed CI/Vercel checks SUCCESS; merge state BLOCKED |

This is a technical review only. The builder checkout, source and GitHub state were left untouched. No staging, production, provider delivery or live database execution occurred. It is not Founder acceptance, ADM-003 completion or APG-01 closure.

## Dispositions

| Item | Result |
|---|---|
| R-465-M01, notification step-up | **Resolved** for both direct routes and the SMS editor alias; shared-handler protection and own-device push exception verified. |
| R-465-M02, recovery restoration | **Still open, narrowed.** Already-landed acknowledgement loss is repaired, but a negative read is incorrectly treated as confirmed non-grant. |
| R-465-M03, cancelled continuation | **Resolved.** Cancellation/unmount prevent the delayed sensitive request; legitimate retry remains. |
| N-465-M01, runbook reuse promise | Corrected: possible consumption is explicit. |
| N-465-M02, reset clock comment | Corrected: cross-clock time barrier and independent epoch fence are distinguished. |
| N-465-M03, historical missing ZIP | Location recorded; reviewer found the resident copy and verified its hash against the historical manifest. It remains absent from the Git archive, as documented. |

## Remaining blocker: R-465-M02 — P2

**Do not restore a recovery code based on one absent or different timestamp.**

Primary location: `backend/core/privileged_session.py:478–493`, especially `:491–493`.
Restoration: `backend/routes/auth.py:979–992`, especially `:991–992`.
Test gap: `backend/tests/test_privileged_session_p01d.py:1059–1070`.

`step_up_landed` returns False when one read finds no row or does not find exactly this request's stamp. The caller treats False as confirmed non-grant and restores the code. That read establishes only the observed state at that instant. It does not stop an outstanding write from completing, and a different timestamp can also mean a later step-up replaced a write that already succeeded.

The independent fault model executes the actual endpoint body and recovery/session helpers:

1. Session A is valid but its step-up is stale. Its recovery-code claim persists.
2. Its step-up update is submitted; the client sees an exception before the outcome is known.
3. Read-back sees the old stamp, so the route returns 503 and restores the recovery code.
4. The submitted update completes afterward. Its unchanged sid/user/unrevoked-row filter still matches. A now passes the sensitive-action gate.
5. The same code is accepted for session B; **both sessions pass**.

A second case first applies the write and then replaces its timestamp with another authorized step-up before read-back. Exact timestamp inequality again restores the used code. This supports the same finding; it is not an additional blocker.

The already-landed case is correctly fixed: read-back finds the stamp, the route returns success, the code stays spent, and reuse is refused. A failed read-back also correctly keeps the code spent and reports uncertainty.

The “confirmed non-write” case in PD-28 has information the production code lacks: its fake is programmed never to write. Both a genuinely absent write and a delayed write produce the same generic exception and old-stamp observation. The latter is why the negative-read branch is not safe.

PyMongo documents that a write affected by NetworkTimeout has an unknown success/failure outcome. This corroborates the uncertainty premise; the timing reproduction here is a controlled fault model, not a claim that we observed this race against a deployed MongoDB server. [PyMongo NetworkTimeout documentation](https://pymongo.readthedocs.io/en/stable/api/pymongo/errors.html#pymongo.errors.NetworkTimeout).

### Narrow repair guidance

- Keep the recovery code spent when an uncertain write is followed by absence or a mismatched stamp. Treat it as unknown, as the failed-read branch already does.
- Preserve restoration only where there is explicit proof that no grant was issued, or after an acknowledged durable fence makes the pending grant unable to become usable. A generic transport exception, timeout, error message or single negative read is not that proof.
- Retain the positive observed-stamp success path and existing factor/epoch bindings.
- Add delayed-completion-after-negative-read and superseded-stamp regressions. Assert that one code cannot grant two usable proofs.
- Revise PD-28 and the packet/build record's “stamp absent → confirmed non-grant” claim to match the implemented guarantee.

A large operation-ledger redesign is not required for the conservative repair. This is an implementation correction under the existing policy, not a new Founder decision.

## Independent verification

### Notifications

The actual notification router, editor registration and privileged evaluator passed **14 synthetic cases**:
- stale proof denied on all three paths, with zero effect counters;
- bare sessions denied;
- fresh proof reaches exactly one effect;
- calling the underlying handlers through an unlisted path still refuses stale proof;
- own-device push remains verdict-only and selects only the caller's token.

PD-18's source guard independently passed. PD-19/27 were inspected but not independently executed because they use shared real-database fixtures. No actual SMS/push/drain delivery was performed.

### Frontend

**104 passed, zero failed/skipped across eight suites:**
- 96 existing tests across MfaCard, AdminLogin, AdminLayout, AdminReauth, Login MFA and Login return;
- the original independent cancellation reproduction, changed to the repaired expectation;
- seven additional delayed-response, cancellation, unmount, new-flow and uncancelled controls.

No delayed sensitive action is dispatched after cancellation or unmount. Obsolete failures may still display an error, and success after unmount emits a cancellation toast; these bounded presentation behaviors do not reopen the reported replay bug.

### Authentication and records

- **80 passed, one intentionally deselected:** 74 password-reset/reset-session tests plus six documentation guards, no network/process attempts. The omitted guard launches a subprocess; the initial run was stopped by the reviewer fence (80 assertion passes/one harness refusal), retained in the pack.
- **Five fault-model tests passed:** three controls plus the delayed-write and superseded-stamp reproductions. Passing these tests means the asserted behavior was reproduced; it does not mean the vulnerability is fixed.
- The auth agent also reran the same 74 reset tests; this is duplicate corroboration, not 74 additional distinct cases.
- Source guard PD-18: one passed with no network/process attempts.
- A supplemental SMS/dispatcher run reported 22 assertion passes but attempted one blocked DNS lookup. Its launcher exited 90; it is retained as limited evidence, **not a clean isolated run**.
- The stored prior review pack verifies **19/19**, and all members match the prior delivered ZIP byte-for-byte. The P01-D build-record checksum verifies.
- The historical resident `ci_backend_report.zip` matches the expected SHA-256 `b82b19c65702e32ed64f5123aff90b7a416fe6f1bb2417355f0569601d8001d1`.

The clean probes exclude shared application lifespan/conftest and block socket/process activity. Recovery probes invoke the real route body/helpers with synthetic storage, not the full HTTP authentication chain or real MongoDB wire timing. Frontend requests are mocked. Full backend/frontend suites and the build were not independently rerun; green GitHub checks are recorded separately and include the known-failure non-regression gate.

## Main integration and scope

The merge from main adds typography, fonts, shared presentation and customer Login presentation changes; its backend diff against `50ceec4` is empty. Main's customer `Login.jsx` is preserved byte-for-byte, and its authentication logic remains unchanged from the previous reviewed head. The focused customer and admin sign-in suites pass. This review does not supply visual/native acceptance of typography.

`auth_security.py`, `core/auth.py`, `core/mfa.py`, `core/session_epochs.py`, `core/password_reset_sessions.py` and both reset test files remain byte-identical to `50ceec4`. No new epoch-bypass finding was confirmed in this delta.

Authored correction whitespace is clean with CRLF allowance and archived reviews excluded. Comparing the whole inherited-main delta also exposes existing typography Markdown/license whitespace; it is not a P01-D correction defect. The disposable source remained tracked-clean.

## Builder return

Keep auto-merge off. Fix the single remaining recovery-uncertainty case, add the focused regressions, correct the accompanying claims, and return the new exact head/base and CI status for delta review. R-465-M01, R-465-M03 and N-465-M01…M03 need no further scope expansion.

The accompanying ZIP includes this report, source diff, integrity/identity snapshots, reproduction code, configs and measured logs, with SHA256SUMS. Reproducer paths refer to this machine; adjust paths to a disposable checkout of the exact head. Do not run these probes against staging or production.

