# Platform MFA recovery runbook (P01-D, decision D-03 (5))

Scope: a **platform-role account** (super_admin, platform_admin, support_admin, billing_admin, read_only_auditor) that cannot complete its second factor. Today that is the Founder, the sole platform operator (D-09). Customer accounts are not covered: a customer turns the factor off or replaces it from Account → Second factor with a code, as before.

What the server enforces (`core/privileged_session.py`): a platform-role account reaches a privileged endpoint only on a sign-in that completed an authenticator code or a vault-held recovery code; a remembered device never substitutes; the privileged session ends after 30 minutes without privileged activity or 12 hours after sign-in; sensitive actions, and **replacing or turning off the factor**, need a code confirmed within the last 10 minutes on that session. Ordinary account access on the same sign-in is unchanged throughout. A recovery code is consumed by one atomic, acknowledged removal (`core/mfa.claim_recovery`): it can never be accepted twice, by any two sign-ins or step-ups, and a code the store could not confirm consuming is refused.

Every path below is tested through the real application in `backend/tests/test_privileged_session_p01d.py` (PD-12 and PD-21 for A, PD-13, PD-14, PD-22, PD-22b and PD-23 for B) and, for the screens path A uses, in `frontend/src/components/MfaCard.test.jsx` and `frontend/src/pages/admin/AdminReauth.integration.test.jsx`. No live browser capture is claimed.

## A. Lost or replaced authenticator; recovery codes in the vault

Who: the account holder. No operator action.

1. Open the admin sign-in page (`/admin/portal/login`). Enter email and password. At the code step, enter one **recovery code** from the vault item for this account (eight were issued at enrolment; each works once).
2. The sign-in holds a privileged session (factor: recovery) and counts as a fresh step-up for the next 10 minutes.
3. Open **Account → Second factor** (the `MfaCard`; the status pill reads "on · N recovery codes left") and press **Replace authenticator**.
   - Within the 10 minutes the card shows the new secret and QR code at once.
   - Outside them the server answers `step_up_required` and the card shows **"Replacing the authenticator needs a code confirmed within the last ten minutes"** with one input: enter the current code or another recovery code, press **Confirm code**; the card then repeats the request and shows the new secret.
   - If the card instead shows **"Sign in again with your password and a code"** (the sign-in expired, ended or never completed the factor), do step 1 again.
4. Scan the new secret into the new authenticator app and enter the code it shows; press **Confirm and replace**. The old app and the old recovery codes keep working until this confirmation and stop working at it (PD-12 proves both). At that confirmation **every other sign-in of the account ends** (their privileged sessions and refresh tokens are revoked; PD-25): a session that was proven with the old factor never outlives it. The sign-in that did the replacement keeps its privilege. If the code you typed was issued more than about a minute before the step-up completed, the card says so and asks for the current code from the new app; the scanned secret is kept.
5. The card shows **eight new recovery codes once**. Put them in the vault item, replacing the old ones. The card says "Authenticator replaced"; if it also says "sign in again with a code from the new app", the sign-in that replaced the factor did not itself complete it (it cannot happen on this path, where step 1 did).
6. Sign in again with the new authenticator to confirm. Note the number of recovery codes left in the vault item.

If step 1 fails with "That code did not match": the code was already used or mistyped; try another code. Five wrong codes end the challenge; sign in again. If the server answers "Could not verify the code right now; try again" the store did not confirm the code's consumption: nothing was granted, but the code **may have been consumed**; try the same code once more, then the next code. If it answers "The step-up could not be confirmed and the recovery code may have been consumed" the same applies (the step-up write was not confirmed either way; a step-up that did land is honoured on the next request). Treat a code that was tried during an error as spent when counting what is left. If no code is accepted, go to B.

## B. No authenticator and no recovery codes

Who: an operator with database access (today: the Founder through the Mac with the vault's production connection string, or Cowork under a directive). This is a production customer-data write under SR-04 / SR-05: it needs its own authorization, a ticket or decision reference, the dry-run output kept with the ticket, and the audit row checked afterwards.

The script lives at `backend/scripts/reset_platform_mfa.py` and runs as a module from the backend directory, like the other operator scripts there. It reads `MONGO_URL` and `DB_NAME` from the environment or from `backend/.env` (the same file the API reads) and refuses to run when neither names a database; it never picks one on its own.

1. Open a ticket / decision reference naming the account and the reason.
2. From the repository root, **dry run** (no change is made):

   ```bash
   cd backend && python -m scripts.reset_platform_mfa --email <account email> --operator "<who>" --reason "<why>" --ticket <ref>
   ```

   The script refuses an unknown email (exit 2), an account that holds no platform role (exit 3), and an account whose factor is not on when no incomplete reset exists for it (exit 4). It prints the BEFORE facts: role, enrolment time, recovery codes left, remembered devices, session version, any session barrier. Never a secret, hash or code. Keep the output with the ticket. If an earlier run was left incomplete the dry run says so (`operation <id> is incomplete (done: …)`).
3. Re-run with `--apply`. The run is one recorded operation (collection `platform_mfa_resets`, a stable id printed as `INTENT: operation <id> recorded before any change`), performed in this order and read back before it says `DONE`:
   1. **the factor and the version, one acknowledged write**: clears the second factor (secret, pending secret, recovery-code hashes, remembered devices) and bumps the account's session version. Every access token carries the version it was minted under and is refused on its next request; every privileged-session row and every refresh token record the version they were issued under, so from this write the verdict refuses every older session and `/auth/refresh` refuses every older refresh token, **without comparing any clock** and whether or not the next two steps ever run (PD-22 and PD-26 prove the refusal with the revocations deliberately failed, including after the account has re-enrolled and with rows stamped a day in the future). The same write stamps `session_barrier_at` from the database server's clock as a second, time-based guard; the DONE line names the clock source.
   2. revokes every refresh token issued under the old session version;
   3. revokes every privileged session issued under the old session version;
   4. writes one audit row `auth.mfa.reset_by_operator` (its id is derived from the operation id, so a re-run cannot write a second one) with the operator, reason, ticket, operation id and the before / after facts;
   5. reads every outcome back; prints the AFTER facts and `DONE: operation <id> …` only when all of them hold. The DONE line also says how many sign-ins made after the reset were deliberately left open, so a survivor is seen rather than assumed legitimate.
4. If any step fails, a write's acknowledgement is lost, or anything unexpected happens after the factor write, the script records it on the operation and prints `INCOMPLETE (<what>): operation <id> is recorded; re-run the same command (same operator and ticket) with --apply to finish it`, exit 6; it never dies with a bare traceback. **Re-run the same command with the same `--operator` and `--ticket`.** It resumes the recorded operation: a write that landed without its acknowledgement is recognised by the operation id it carries and is not repeated (the session version is bumped once); steps already confirmed are skipped; sign-ins made after the reset are left alone. A different operator or ticket is refused with exit 7 and the recorded operator, ticket and reason printed: a new loss gets its own operation only once the old one is complete. A failed acknowledgement is never read as "nothing was written". Exit 5 (`the account changed under us`) means the role or state changed between the read and the write and nothing was written; that operation is closed and a later run starts fresh.
5. The account holder signs in with email and password. The sign-in succeeds for ordinary access; the sign-in response and `/auth/me` report `privileged_session.code = enrolment_required`, every privileged endpoint answers `enrolment_required`, and the admin shell shows the enrolment panel.
6. They enrol a new authenticator (scan, confirm one code), put the eight new recovery codes in the vault, and press **Sign in again with a code** on the enrolment panel (it ends the password-only sign-in and opens the sign-in page). Only the sign-in that completes the code holds a privileged session (PD-14 proves the whole sequence, including that the old sign-ins ended; the shell flow is `AdminReauth.integration.test.jsx`).
7. Check the audit row exists (`action: auth.mfa.reset_by_operator`, `resource_id` = the account id, `metadata.operation_id` = the printed operation id, `metadata.clock_source`; it has the portal viewer's `ts` so it sorts and filters like any other row) and that `platform_mfa_resets` shows the operation `completed`; close the ticket.

## C. What is not covered, on purpose

- No path lets a password-only sign-in, a remembered device or an operator script *grant* a privileged session. Recovery always ends in a fresh sign-in with a code.
- Enrolling for the first time from a password-only sign-in is allowed (an account that has never enrolled has no code to give), and does not upgrade that sign-in. The residual risk — someone holding the password of a never-enrolled platform account could enrol their own authenticator — is bounded by granting platform roles only to already-enrolled accounts; that rule belongs to the role-assignment bootstrap (D-02 / D-04 territory) and is recorded as follow-up F-P01D-1 in `PACKET_P01-D_ADM-003.md`.
- The script does not create, promote or demote accounts (`backend/scripts/bootstrap_platform_admin.py` does that, separately audited).
- The script's `platform_mfa_resets` row and audit row hold facts (counts, timestamps, role, operation id), never a secret, hash, code or device.
