# Directive 38 — Gate D staging operator demotion: portal access denied (verification record)

Recorded 14 Oct 2026 by the Cowork session for the engineering session (Claude Code, admin portal builder). Read-only throughout: no sign-in, no role change, no production.

**Account:** `apg-staging-operator@fixtures.equinesync.invalid`, user id `2fc5f52d-194f-4f20-b6f0-8811d11e799a`
**Service:** Render `srv-dac5ttp5efls73flnsgg` (`equinesync-api-app-development`, `https://equinesync-api-app-development.onrender.com`), Render workspace EquineSync `tea-d8ubov37uimc73e0qtk0`
**Outcome:** PASS. After demotion the account authenticates but every admin-portal request it made returned 403, and it signed out cleanly. No `/api/admin/portal/...` request by this user returned 200 at any time after the demotion.

## 1. Part 0 — which web app talks to the app-development API

Read from the Render and Vercel dashboards on 14 Oct 2026 (approx. 08:10–08:40 UTC).

| Step | Finding |
|---|---|
| 38.1 Render → `srv-dac5ttp5efls73flnsgg` → Environment | `CORS_ORIGINS` = `https://app.equine-sync.com` (sole origin). `MONGO_URL`: present, not opened. `DB_NAME`: present, not opened. |
| 38.2 Vercel → `equine-sync-v5` → Environment Variables, Preview | `REACT_APP_BACKEND_URL`, Preview / branch `main` = `https://equine-sync-financial-assurance-staging.onrender.com` (var comment: Preview builds of main point at the staging rehearsal API, Directive 8a). `REACT_APP_BACKEND_URL`, Preview / branch `audit/matched-45e-20261013` = same value (isolated audit preview). Production value is sensitive/unreadable; its comment says production uses `api.equine-sync.com` (out of scope). |
| 38.3 Web URL | **None.** No Preview or Production build has the app-development API as its base. Consistent from the API side: its CORS allows only `app.equine-sync.com`, a production custom domain on the Vercel project (currently 308 → `[www.equine-sync.com](https://www.equine-sync.com)`), so no `*.vercel.app` preview could call it from a browser. Also noted: the Vercel project has SSO protection on all non-custom-domain deployments, so a fresh private window to a preview URL would hit a Vercel login before the app's own sign-in. |

Stop condition met → Part A moved to the Alternative (the session's verify-only script, corrected in PR #408).

## 2. Part A — results

Not performed in a browser; no screenshots exist and `evidence/directive38/` holds only this record. The equivalent checks were made by the verification script, run by the Founder, as recorded by the server in section 3:

- A.1 sign-in: succeeded (`POST /api/auth/login` 200).
- A.2 portal dashboard equivalent: `GET /api/admin/portal/me` → **403**.
- A.3 Assist equivalent: `GET /api/admin/portal/assist/search` → **403**.
- A.4 sign-out: `POST /api/auth/logout` → 200.

The script's own exit status and its read-back of role / active sessions are the Founder's terminal record; this session did not see that output.

## 3. Part B — the server's record (time UTC · path · status; no client IPs or request ids)

Source: Render logs, service `srv-dac5ttp5efls73flnsgg`, read 14 Oct 2026 20:54–20:58 UTC.

**B.1 / B.2 — the verification run, 14 Oct 2026**

| Time (UTC) | Path | Status | User tag |
|---|---|---|---|
| 13:59:23.399 | `POST /api/auth/login` | 200 | (login line carries no user id) |
| 13:59:23.621 | `GET /api/admin/portal/me` | 403 | `2fc5f52d-194f-4f20-b6f0-8811d11e799a` |
| 13:59:23.829 | `GET /api/admin/portal/assist/search` | 403 | `2fc5f52d-194f-4f20-b6f0-8811d11e799a` |
| 13:59:24.209 | `POST /api/auth/logout` | 200 | (logout line carries no user id) |

Every other request in the 13:58:30–14:00:30 UTC window was the Render health check (`GET /api/health/live` 200). Only one login and one logout occurred in the window.

**B.3 — any post-demotion 200 on `/api/admin/portal/...` for this user?** No. A full-text search for the user id from 13 Oct 18:23:38 UTC (end of the P01-A capture) through 14 Oct 20:54 UTC returns only the two 403 lines above.

**Context — the pre-demotion P01-A capture (13 Oct 2026, 18:23:36–18:23:38 UTC)**, included so the 200s are not mistaken for a B.3 failure. These precede the Founder's 13 Oct demotion decision; the account held `support_admin` at the time.

| Time (UTC) | Path | Status | User tag |
|---|---|---|---|
| 18:23:36.182 | `GET /api/admin/portal/assist/search` | 200 | operator |
| 18:23:36.386 | `GET /api/admin/portal/assist/accounts/apg-p01a-3561e743-u-secret` | 200 | operator |
| 18:23:36.619 | `GET /api/admin/portal/assist/horses/apg-p01a-3561e743-h-1` | 200 | operator |
| 18:23:36.817 | `GET /api/admin/portal/assist/facilities/apg-p01a-3561e743-b-1` | 200 | operator |
| 18:23:37.052 | `GET /api/admin/portal/assist/accounts/apg-p01a-3561e743-u-secret` (no reason) | 422 | operator |
| 18:23:37.220 | `GET /api/admin/portal/assist/accounts/apg-p01a-3561e743-u-secret` | 403 | `apg-p01a-3561e743-u-cust` (control) |
| 18:23:37.360 | `GET /api/admin/portal/assist/accounts/apg-p01a-3561e743-u-secret` | 403 | `apg-p01a-3561e743-u-badmin` (control) |
| 18:23:37.558 | `GET /api/admin/portal/audit-logs` | 200 | operator |
| 18:23:37.721 / 37.966 / 38.197 | `POST /api/auth/logout` ×3 | 200 | (no user id) |

## 4. Timing (UTC)

- Part 0: 14 Oct 2026, approx. 08:10–08:40.
- Part A (script run by Founder): 14 Oct 2026, 13:59:23–13:59:24.
- Part B (log reads): 14 Oct 2026, 09:08–09:10 (first read: no run yet) and 20:54–20:58 (run found and recorded).

## 5. Out of scope / not done

No role changed. No screenshots (no browser Part A). Production untouched. Account and vault item `UAT_PLATFORM_LOGIN_GATE_D` kept. The Founder's P01-A packet acceptance is the engineering session's to record.
