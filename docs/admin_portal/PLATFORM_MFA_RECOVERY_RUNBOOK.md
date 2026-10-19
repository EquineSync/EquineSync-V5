# Platform MFA recovery runbook (P01-D, decision D-03 (5))

Scope: a **platform-role account** (super_admin, platform_admin, support_admin, billing_admin, read_only_auditor) that cannot complete its second factor. Today that is the Founder, the sole platform operator (D-09). Customer accounts are not covered: a customer turns the factor off from Settings with a code, as before.

What the server enforces (`core/privileged_session.py`): a platform-role account reaches a privileged endpoint only on a sign-in that completed an authenticator code or a vault-held recovery code; a remembered device never substitutes; the privileged session ends after 30 minutes without privileged activity or 12 hours after sign-in; sensitive actions, and **replacing or turning off the factor**, need a code confirmed within the last 10 minutes on that session. Ordinary account access on the same sign-in is unchanged throughout.

Every path below is tested in `backend/tests/test_privileged_session_p01d.py` (PD-12 for A, PD-13 and PD-14 for B) through the real application.

## A. Lost or replaced authenticator; recovery codes in the vault

Who: the account holder. No operator action.

1. Open the admin sign-in page. Enter email and password. At the code step, enter one **recovery code** from the vault item for this account (eight were issued at enrolment; each works once).
2. The sign-in holds a privileged session (factor: recovery) and counts as a fresh step-up for the next 10 minutes.
3. Within those 10 minutes, open the account's second-factor settings and **start enrolment again** (the server allows replacement only on a privileged session with a fresh step-up; outside the window it answers `step_up_required`, and a code or another recovery code confirms it). Scan the new secret into the new authenticator, confirm one code.
4. The response shows **eight new recovery codes once**. Put them in the vault item, replacing the old ones. The old authenticator secret and every old recovery code are invalid from this moment (PD-12 proves both).
5. Sign in again with the new authenticator to confirm. Note the number of recovery codes left in the vault item.

If step 1 fails with "That code did not match": the code was already used or mistyped; try another code. Five wrong codes end the challenge; sign in again. If no code is accepted, go to B.

## B. No authenticator and no recovery codes

Who: an operator with database access (today: the Founder through the Mac with the vault's production connection string, or Cowork under a directive). This is a production customer-data write under SR-04 / SR-05: it needs its own authorization, a ticket or decision reference, the dry-run output kept with the ticket, and the audit row checked afterwards.

1. Open a ticket / decision reference naming the account and the reason.
2. From the backend directory, **dry run** (no change is made):

   ```bash
   cd backend && python -m scripts.reset_platform_mfa --email <account email> --operator "<who>" --reason "<why>" --ticket <ref>
   ```

   The script refuses an account that holds no platform role (exit 3), an account whose factor is not on (exit 4), and an unknown email (exit 2). It prints the BEFORE facts: role, enrolment time, recovery codes left, remembered devices, session version. Never a secret, hash or code. Keep the output with the ticket.
3. Re-run with `--apply`. In one pass it clears the second factor (secret, pending secret, recovery-code hashes, remembered devices), bumps the account's session version (every access token is refused on its next request), revokes every refresh token and every privileged session, and writes one audit row `auth.mfa.reset_by_operator` with the operator, reason, ticket and the before / after facts. It prints the AFTER facts and `DONE`.
4. The account holder signs in with email and password. The sign-in succeeds for ordinary access; every privileged endpoint answers `enrolment_required`, and the admin shell shows the enrolment panel.
5. They enrol a new authenticator (scan, confirm one code), put the eight new recovery codes in the vault, and **sign in again** with a code. Only that sign-in holds a privileged session (PD-14 proves the whole sequence, including that the old sign-ins ended).
6. Check the audit row exists (`action: auth.mfa.reset_by_operator`, `resource_id` = the account id) and close the ticket.

## C. What is not covered, on purpose

- No path lets a password-only sign-in, a remembered device or an operator script *grant* a privileged session. Recovery always ends in a fresh sign-in with a code.
- Enrolling for the first time from a password-only sign-in is allowed (an account that has never enrolled has no code to give), and does not upgrade that sign-in. The residual risk — someone holding the password of a never-enrolled platform account could enrol their own authenticator — is bounded by granting platform roles only to already-enrolled accounts; that rule belongs to the role-assignment bootstrap (D-02 / D-04 territory) and is recorded as follow-up F-P01D-1 in `PACKET_P01-D_ADM-003.md`.
- The script does not create, promote or demote accounts (`scripts/bootstrap_platform_admin.py` does that, separately audited).
