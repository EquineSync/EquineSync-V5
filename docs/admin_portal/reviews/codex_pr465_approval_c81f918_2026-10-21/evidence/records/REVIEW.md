# Narrow records and source-integrity review

Exact head: `c81f9186a1fd7a1bb5c3a1db2c6460ef49aded79`.
Parent: `3a6fdd83db6c1dc2705bbb929cb3451a2e45c82a`.
Tree: `fd6351c2a25d1a0963116e396e47e098fac550f6`.

No blocking records or integration discrepancy found in this delta. This review did not run application tests or query GitHub, staging, production, providers or a live database. Main movement and runtime fault validation are handled by the parent reviewer.

## Scope and preserved fixes

The 40-file delta contains two runtime files, the PD-28 test rewrite, five maintained records, and the 32-file prior review archive. Runtime changes are confined to the exception branch in `backend/routes/auth.py` and a clarifying docstring in `backend/core/privileged_session.py`.

The whole frontend tree, both notification implementation files (`backend/notifications.py`, `backend/core/notification_editor_commands.py`), `core/mfa.py`, `auth_security.py`, `core/auth.py`, `core/session_epochs.py`, `core/password_reset_sessions.py`, the reset script and the recovery runbook are byte-identical to the prior reviewed head. Therefore this correction does not alter the M01 route gates, M03 cancellation fix, factor-generation bindings, reset epoch integration or the three resolved documentation notes. No fresh frontend execution is claimed.

## Claims checked

The packet explicitly withdraws the old absent/different stamp implies confirmed non-grant claim. Its replacement description agrees with the actual exception branches: only the explicit `HTTPException` refusal path restores; observed matching stamp reconciles success; generic failure with a missing or different stamp, or a failed read-back, retains consumption and reports uncertainty. `record_step_up` itself raises its explicit refusal before the write through `enforce`, or after an acknowledged update reports no matching open row. The storage operation's transport exceptions are not those explicit HTTP refusals.

The rewritten PD-28 includes landed acknowledgement loss, delayed completion following a negative snapshot, superseding timestamp, failed read-back and acknowledged zero-match refusal. It tests second-session reuse rejection after each applicable uncertain grant. The final successful control reuses the code restored after the acknowledged refusal. These are source-inspected test definitions; their execution is not claimed here.

The handoff and fixtures correctly leave delta review pending. The packet still states no Founder acceptance, ADM-003 completion or APG-01 closure. The build record's newest paragraph identifies the old failed assumption and the corrected behavior. Historical run counts remain attributed to their earlier sections, with the 127/7 builder run separately recorded for this correction.

Minor editorial carry only: the latest build-record heading says "R-465-M02 narrowed and closed" while the other maintained records correctly say review pending. At the next substantive records update, identify the reviewer verdict and exact head there, so "closed" is explicitly attributed. This is not a merge blocker and does not justify a standalone records commit.

## Integrity

- Stored prior review top-level manifest: **31/31 verified**.
- Nested frontend manifest: **9/9 verified**; route manifest: **6/6 verified** (subsets, not additional top-level files).
- Build-record manifest: **1/1 verified**.
- All **32 stored archive files**, including `SHA256SUMS`, match the resident prior review directory byte-for-byte.
- The delivered prior ZIP is present as an iCloud `dataless` placeholder. Its read did not complete; that process was terminated. No ZIP byte-comparison or rehydration success is claimed. Resident member comparison and stored checksums are the evidence used instead.
- Authored `git diff --check 3a6fdd8 HEAD` passes with CRLF allowance and review archives excluded.
- Disposable source remains tracked-clean.

Detailed file comparisons, hashes and scope checks are in `integrity.json`.
