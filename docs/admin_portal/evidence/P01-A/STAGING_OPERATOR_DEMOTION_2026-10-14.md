# Gate D staging operator: demotion and verification record

Builder: Claude Code. Reviewer: Codex. The Founder ran both helpers. This record states what was observed; it is not a role decision for any future test.

## Founder decision (13 Oct 2026, builder session)

"Demote UAT_PLATFORM_LOGIN_GATE_D on Gate D app-development staging only. Retain the account and vault credentials. Verify its platform role is removed and portal access is denied, and record the result. End any remaining sessions belonging to this dedicated account. Restore only the necessary role during future authorized staging tests, then demote afterward." Recorded as D-16 in `APG_DECISION_LOG.md`.

## The account

| Item | Value |
|---|---|
| Account | `apg-staging-operator@fixtures.equinesync.invalid`, user id `2fc5f52d-194f-4f20-b6f0-8811d11e799a` (synthetic; created for the P01-A staging capture) |
| Vault item | `UAT_PLATFORM_LOGIN_GATE_D`, vault EquineSync Development: **kept** |
| Service / database | Render `srv-dac5ttp5efls73flnsgg` (`equinesync-api-app-development`), `equinesync_gate_d_app_development` only |
| Production | untouched; no production account is involved |

## Demotion (13 Oct 2026; Founder ran `apg_staging_operator_demote.sh`)

| Step | Observed |
|---|---|
| Before | `platform_role: support_admin`, 0 active refresh tokens |
| Role removed | `backend/scripts/bootstrap_platform_admin.py` set the platform role to none; audit row `admin.platform_role.bootstrap` written |
| Sessions ended | `apg_staging_operator_sessions.py end`: 0 refresh tokens to revoke, `session_version` bumped; audit row `admin.staging_operator.sessions_ended` |
| After | `platform_role: null`, active refresh tokens 0 |
| Verification in that run | **not performed**: the helper's check sign-in failed on a newline appended to the password. No 403 result was produced that day. The successful verification is the separate 14 Oct run below |
| Archived helper | `session_helpers/apg_staging_operator_demote.sh` is the retained helper snapshot **with the newline correction already present**; it is not byte-for-byte the version that produced the 13 Oct failure. Its verification step was superseded by `backend/scripts/apg_staging_operator_verify.py` |

## Verification (14 Oct 2026, 13:59:21Z to 13:59:24Z; Founder ran the launcher for `backend/scripts/apg_staging_operator_verify.py` at `main` `a0abf68`)

The script is the one Codex approved at `c654f05` (#408; `git diff c654f05 a0abf68` empty). It makes bounded authentication writes: one sign-in and the sign-out of exactly that session. Both authentication routes attempt audit writes; this verifier run did not check whether those audit rows persisted. Full summary: `STAGING_OPERATOR_DEMOTION_VERIFY_329a0c37_2026-10-14.json` (run id `329a0c37707c4235aac8fdf1fa168154`; the summary carries no token, password, connection string or IP address).

| Check | Result |
|---|---|
| Destination bound to the service's own Render configuration | yes (`mongo_host_fingerprint 1b26af1c8d5b`; no local URI) |
| Before sign-in: expected user id, platform role absent, active sessions | id matches; role `null`; 0 |
| Sign-in | 200, both tokens, no MFA challenge, expected id and email, no platform role in the response; the issued session attributed to this run by its marker |
| `GET /api/admin/portal/me` | **403** |
| `GET /api/admin/portal/assist/search` | **403** |
| Sign-out of that session | 200; row confirmed revoked |
| After: expected user id, platform role, new active sessions | id matches; role `null`; 0 (identity comparison against the baseline set) |
| Interrupts | none |
| Exit status | **0 (PASS)**; all 18 checks PASS; no diagnostics |

**Conclusion within this scope:** on the Gate D app-development service, the dedicated staging operator holds no platform role and is denied the admin portal (`/api/admin/portal/me` and Assist search both 403) when signed in as an ordinary account. The run left no new active refresh session of its own.

**Limits:** two routes were probed, not every admin route; the denial is the server's 403 at the API, not a browser-flow observation (Directive 38 Part 0 found no web build that uses this API, see below); nothing is claimed about any other account, service or database.

## Directive 38 (Cowork)

- **Part 0 (reported by Cowork, 14 Oct 2026; read-only):** the service's `CORS_ORIGINS` allows only `https://app.equine-sync.com`; Vercel Preview builds of `main` point at the financial-assurance staging API; no Preview or Production web build uses the app-development API. Browser Part A was therefore not possible and the script route above was used.
- **Part B (log read, Directive 38B; received 14 Oct, filed unchanged as `DIRECTIVE_38_COWORK_RECORD_2026-10-14.md`):** the service's application log for the run window shows exactly one `POST /api/auth/login` 200 (13:59:23.399Z), `GET /api/admin/portal/me` **403** (13:59:23.621Z) and `GET /api/admin/portal/assist/search` **403** (13:59:23.829Z) for user `2fc5f52d…`, and one `POST /api/auth/logout` 200 (13:59:24.209Z); nothing else in the window but health checks. The 200s at 18:23Z on 13 Oct are the pre-demotion P01-A capture. The server's record of the run therefore agrees with the script's summary. HTTP log lines are not evidence that authentication audit rows persisted; that remains unchecked.
  - **Interpretation of the receipt's negative claim (B.3 and its opening outcome line):** Cowork reported no matching `/api/admin/portal/...` 200 lines in the user-ID full-text search on service `srv-dac5ttp5efls73flnsgg`, from 13 Oct 2026 18:23:38 UTC through 14 Oct 2026 20:54 UTC. This is a bounded search result, not proof that no successful portal request occurred at any time after demotion. The receipt is filed as received; this note states what can be concluded from it.

## Future tests

Any authorized staging test that needs this account's platform role restores only the role that test needs, through `bootstrap_platform_admin.py`, and demotes it afterwards: a separate Founder decision each time (D-16). MFA policy for privileged accounts stays open (D-03).
