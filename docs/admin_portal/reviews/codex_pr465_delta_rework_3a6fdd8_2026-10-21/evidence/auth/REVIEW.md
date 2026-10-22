# Auth delta review: PR #465 at 3a6fdd8

Exact source: `3a6fdd83db6c1dc2705bbb929cb3451a2e45c82a`, reviewed against prior head `50ceec4` on the supplied main merge `894b2b5`. Source at `/private/tmp/equinesync-pr465-3a6fdd8/source`. Reviewer-only; repository source, builder worktree and remote PR were not changed.

## Result: REWORK — R-465-M02 remains open in one narrower case (P2)

**A missing or different step-up stamp after a transport error is not confirmed non-grant.** `backend/core/privileged_session.py:491-493` returns `False` for one missing/mismatched observation, and `backend/routes/auth.py:991-992` consequently restores the single-use recovery code. Neither observation proves that the unacknowledged write cannot finish later. It also cannot establish that an earlier grant never happened when another step-up overwrites its timestamp.

The controlled late-write reproduction executes the current endpoint body and the actual claim, record, reconciliation, restore and evaluation helpers:

1. Session A has a valid privileged session but stale step-up. Its recovery-code claim persists.
2. The step-up store operation is submitted; the client receives an exception while the write's outcome remains pending.
3. Read-back sees the previous stamp. The route reports 503 and restores the code.
4. The submitted write completes; its unchanged `sid` / `user_id` / `revoked_at: None` filter still matches. Session A now passes the sensitive-action step-up gate.
5. The same recovery code is accepted for session B; both sessions pass that gate.

A separate superseding-stamp case persists A's write and replaces its timestamp before read-back. The equality-only receipt likewise restores the spent code. This is supporting evidence for the same uncertainty flaw, not a separate finding.

**Minimal repair guidance:** leave the recovery code spent when a generic write error is followed by absence or a mismatched stamp; treat that result as unknown. Restore only on explicit evidence that no grant was issued, or after a durable fence makes any pending write unable to grant privilege. An exact observed stamp can retain the current success path. Do not infer a completed no-write from a timeout or one negative read. A new ledger design is not required to implement the conservative path. Extend PD-28 with a late completion after negative read-back and a superseded-stamp case.

## Verified repaired behavior and limits

- Already-persisted write with lost acknowledgement: 200 after read-back, code remains spent, reuse on another session is 401. The original 50ceec4 counterexample is repaired.
- Read-back failure: 503 names possible consumption, code remains spent; another code still works.
- Genuine pre-write failure in the controlled model: recovery code is restored and only the later retry grants privilege. The test knows the write never occurred; production cannot infer that fact merely from the same generic exception plus a negative read.
- The new reset-script clock comment accurately distinguishes application timestamps from the database barrier clock and identifies the independent epoch fence.
- `auth_security.py`, `core/auth.py`, `core/mfa.py`, `core/session_epochs.py` and `core/password_reset_sessions.py` have no delta from 50ceec4. Both existing reset suites pass at this head.

## Checks run

| Check | Result |
|---|---|
| Five controlled reconciliation fault cases | 5 passed |
| Existing password-reset and reset-session suites | 74 passed |
| Network/process audit fence | No attempted network or subprocess operations in either run |

The reproduction invokes the actual route **body** and helpers against an in-memory store; it does not run the HTTP dependency chain, shared application lifespan, real MongoDB wire timing, staging or a provider. The endpoint's HTTP-equivalent statuses are captured from its return or `HTTPException`. PD-28's live application fixture was inspected, not executed independently. The synthetic delayed completion models an uncertain transport outcome; this is not a claim that such a timing was observed in deployment.

## Reproduce

Run the supplied launcher with the shared read-only Python environment and exact source directory:

```bash
/Users/rianray/EquineSync-V5/.venv/bin/python /private/tmp/equinesync-pr465-3a6fdd8/evidence/auth/run_isolated_pytest.py /private/tmp/equinesync-pr465-3a6fdd8/source /private/tmp/equinesync-pr465-3a6fdd8/evidence/auth/test_auth_delta_probe.py -s
/Users/rianray/EquineSync-V5/.venv/bin/python /private/tmp/equinesync-pr465-3a6fdd8/evidence/auth/run_isolated_pytest.py /private/tmp/equinesync-pr465-3a6fdd8/source tests/test_password_reset_sessions.py tests/test_reset_session_routes.py
```

Evidence: `auth_fault_results.json`, `auth_fault_results.log`, `reset_suites.log`, `test_auth_delta_probe.py`, `run_isolated_pytest.py`. All credentials and user IDs in probes are synthetic; no real provider or database was contacted.
