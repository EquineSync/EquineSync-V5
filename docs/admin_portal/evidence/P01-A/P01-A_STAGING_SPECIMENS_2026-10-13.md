# P01-A staging specimens: evidence record (13 Oct 2026)

Builder: Claude Code. **Codex reviewed this record at `7d125f6` (PR #402, merged as `6a5c336`). The functional specimens passed technical review within stated limits, with REWORK limited to R-E01 (the sender-evidence claim), N-E01 to N-E03. This revision applies those corrections** (`reviews/codex_pr402_7d125f6_2026-10-13/`). ADM-002 remains In progress and APG-01 remains open.

## Identity

| Item | Value |
|---|---|
| Script | `backend/scripts/apg_p01a_staging_specimens.py`, sha256 `81204f49e5210b113f4bb053c2920aa401286bd2bc8c9c3fdaa9ca96cc302b4e`, byte-identical to the Codex-approved `e21aed4` (checked at run time from worktree `ce19d32`; `main` `3ae9b7f` has the same tree) |
| Deployed code on staging | `main` `3ae9b7f` (#401 squash; tree = reviewed `ce19d32`). The P01-A Assist code is unchanged since `b7d39b1` |
| Deployment | Deploy workflow run `38442330911` ("Deploy Gate D app-development" success 17:55:47Z); Render deploy `dep-db770arl550s73avtaa0`; Vercel `8oCsNnSSH7HAoT3ftH7R6vP4KbnZ` success. `/api/health/ready`: status ok, instance `started_at` 2026-10-13T17:55:09Z, unchanged across all three runs (18:11–18:23Z) |
| Binding (from the run, Render config) | service `srv-dac5ttp5efls73flnsgg` `equinesync-api-app-development`, URL `https://equinesync-api-app-development.onrender.com`, `DB_NAME=equinesync_gate_d_app_development`, Mongo host fingerprint `1b26af1c8d5b`, no local URI supplied |
| Who ran it | The Founder, in a terminal tab, through the session **capture launcher** `apg_p01a_staging_run.sh`: it reads the Render key at a hidden prompt and the operator login from 1Password, prints only the service id and `DB_NAME`, and calls the reviewed script unchanged. |
| Session helper roles (N-E03) | The other archived helpers are different in kind: `apg_staging_operator_setup.sh` and `apg_create_staging_operator.py` **provision**. They use 1Password, create a user and an audit row, and invoke the role bootstrap. `apg_render_lookup.py` reads Render configuration. `apg_staging_log_check.sh` is the **superseded** log helper: it returned 0 and then an HTTP error, and is retained as history, not as an approved log verifier. Copies are in `session_helpers/` with `SHA256SUMS.txt`. Codex inspected their source at `7d125f6` but did not execute them. Archiving them is **not** approval to reuse them as general provisioning tools |

## Runs (all three kept as evidence)

| Run | Manifest | Outcome | Cause | Cleanup |
|---|---|---|---|---|
| 1 (18:11Z) | `P01-A_STAGING_MANIFEST_20261013T181106Z.json` | failed, exit 1 | operator sign-in **401** with vault item `UAT_PLATFORM_LOGIN_STAGING`, which the repository's earlier capture script used against the financial-assurance staging, not this database. Underlying cause of the 401 not established; the builder's pointer to that item was the error | 7 inserted, 7 removed, residual 0; no session created |
| 2 (18:18Z) | `P01-A_STAGING_MANIFEST_20261013T181716Z.json` | failed, exit 1 | operator sign-in **401** with the Founder's `EquineSync_Admin_Login`; **underlying cause not established** (a 401 cannot distinguish an absent account from wrong credentials) | 7 inserted, 7 removed, residual 0; no session created |
| 3 (18:23Z) | `P01-A_STAGING_MANIFEST_20261013T182304Z.json` | **captured, passed, exit 0** | operator = the dedicated staging operator (below) | 7 inserted, 7 removed + 2 fixture refresh-token rows; residual 0 |

Both failed runs show the fail-safe path working on the live system: a binding pass, then sign-in failure, a manifest, full cleanup, and a non-zero exit. No manifest contains a sentinel value or forbidden-field marker (`grep -c` = 0 for all three).

## Run 3 results (raw responses evaluated before sanitization)

| Check | Result |
|---|---|
| search / account / horse / facility: 200, no forbidden field or sentinel at any depth | PASS ×4 (`forbidden_paths: []`) |
| search envelope `items[]` contains the seeded fixture (canary: the API served the seeded database) | PASS (4 fixture ids returned) |
| account: seeded user `apg-p01a-3561e743-u-secret` with required support fields | PASS. Keys returned: `account_status, barn_id, created_at, email, email_verified, full_name, id, mfa_enabled, minor_status, profile, role, role_status, workspace` (no `session_version`, no MFA material) |
| account: memberships, horses.owned, support_tickets, recent_audit present | PASS |
| account: `profile.notes` = `synthetic fixture [stripe_id_redacted]` | PASS |
| horse: seeded horse, trainer (`u-secret`), owner (`u-owner`) | PASS |
| facility: seeded barn with both target users as members | PASS |
| account without reason → 422 | PASS |
| customer → 403; Barn Admin → 403 | PASS ×2 |
| Sessions: operator, customer, Barn Admin | all **confirmed** (logout HTTP 200, then readback of this run's refresh-token row by hash: revoked or absent). No logout-all; other operator sessions untouched |
| Cleanup | users 4, barns 1, horses 1, support_tickets 1, fixture refresh-token rows 2 removed; residual 0 in every collection; no uncertain inserts |

## Audit (limitation preserved)

API readback (`/admin/portal/audit-logs?action_prefix=admin.assist.read.` since the run start), rows visible to the operator: `admin.assist.read.search`, `.account`, `.horse`, `.facility`. **This is an API readback, not durable-audit proof (that is P01-E).** The authentic rows carry the operator's attribution and stay on staging; this record stores action names only.

## Runtime sender-log check (Render logs, read through the Render connector, workspace confirmed by the Founder)

| Query (service `srv-dac5ttp5efls73flnsgg`) | Window (UTC) | Result |
|---|---|---|
| **Positive control:** text `*admin/portal/assist*` | 18:23:25–18:23:45 | 14 lines: the seven run-3 requests. search, account, horse, facility → 200 as operator `2fc5f52d…`; no reason → 422; `…u-cust` → 403; `…u-badmin` → 403. This matches the manifest independently. (Client IP present in the raw logs; deliberately not copied here) |
| text `*fixtures.equinesync.invalid*` | 18:10–18:30 | **0 lines** |
| text `*mailer*`, `*resend*`, `*Email*` (one query each in the receipt) | 18:10–18:30 | **0 lines** each |
| Manifest `notifications_for_fixture_users` | run 3 | 0 |

**Bounded result (R-E01):** the builder reports zero matching fixture-domain and sender log lines in the queried service and window, with seven Assist requests as a positive control; the manifest counts zero notifications for fixture users. The positive control shows request logging for this service and window. It does **not** show that every possible sender path emits one of the searched strings, so this is not a statement that no mail was attempted. A sanitized connector receipt with exact filters, windows, retrieval time (19:10:07–19:10:18Z), counts and completeness is in `P01-A_STAGING_LOG_RECEIPT_2026-10-13.md`. The earlier helper log query (0 lines, then an HTTP error) had no positive control; it is superseded and retained as history only.

## Staging operator provisioned for this run (standing access, disclosed)

Founder decision (13 Oct, after two 401s): "Create a staging operator". Done through the session helper `apg_staging_operator_setup.sh`, on `equinesync_gate_d_app_development` only:
- 1Password generated and stored the password as `UAT_PLATFORM_LOGIN_GATE_D` (EquineSync Development vault); it was never displayed.
- User `2fc5f52d-194f-4f20-b6f0-8811d11e799a`, `apg-staging-operator@fixtures.equinesync.invalid`, was created by direct database insert, email marked verified (the insert calls no mail-sending code path; `population: internal_staff`) with an `admin.staging_operator.created` audit row.
- It was promoted to `support_admin` by the sanctioned `bootstrap_platform_admin.py`, with an `admin.platform_role.bootstrap` audit row.
- **No MFA** on this account (D-03 is still open). It remains a standing staging platform-role holder until demoted with `--platform-role none`. Keeping it for later staging packets, or demoting it, is the Founder's call.

## What this establishes, and what it does not

- Establishes: on the deployed staging build, the four Assist views return the support fields without any user secret for a user seeded with every secret field. Search, denial and reason behaviour match the packet. The run's sessions and fixtures were cleaned up and verified. In the queried service and window, the logs show no fixture-domain or sender lines (bounded as above).
- Does not establish: that no mail was attempted on every possible path (no email-provider audit was done or required); the database projection itself on staging (that proof is the local query-level and real-MongoDB capture in P01-A); durable audit (P01-E); MFA (D-03 / P01-D); production behaviour; packet acceptance. ADM-002 stays In progress pending Codex review of this evidence, Founder acceptance of the packet, and the P01-I follow-up before APG-01 can close.
