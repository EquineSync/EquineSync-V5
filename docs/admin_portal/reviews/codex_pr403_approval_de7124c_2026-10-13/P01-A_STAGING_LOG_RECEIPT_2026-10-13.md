# P01-A staging: Render log-query receipt (addendum, Codex R-E01)

A timestamped addendum to `P01-A_STAGING_SPECIMENS_2026-10-13.md`. The three staging manifests are unchanged. Their `runtime_log_grep: pending (operator)` was true when each was written; this receipt is the later log result.

## Provenance

| Item | Value |
|---|---|
| Retrieved by | Claude Code builder, through the Render connector (`list_logs`), read-only |
| Workspace | `EquineSync` (`tea-d8ubov37uimc73e0qtk0`), confirmed by the Founder in the builder session |
| Service | `srv-dac5ttp5efls73flnsgg` (`equinesync-api-app-development`) |
| Retrieval time (UTC) | **2026-10-13T19:10:07Z – 19:10:18Z** (shell timestamps either side of the five queries). Earlier, untimed connector queries in the session differed: one used the `path` filter (0 lines; the wrong filter for app logs), and one combined `*mailer*`, `*resend*` and `*Email*` in a single query (0 lines; combination semantics not confirmed). They are superseded by this receipt |
| Re-seeding | none; logs queried only |
| Sanitization | client IPs, request ids and timing fields removed; the staging operator id and synthetic fixture ids kept |

## Queries and results

All five queries: `direction: forward`, `limit: 100`, one text value each. Wildcards are as Render documents for text search: app request lines are type `app`, so they are searched as text, not by the `path` filter.

| # | Window (UTC) | Text filter | Lines returned | `hasMore` | Complete? |
|---|---|---|---|---|---|
| 1 positive control | 18:23:25 – 18:23:45 | `*admin/portal/assist*` | **14** | false | yes |
| 2 | 18:10:00 – 18:30:00 | `*fixtures.equinesync.invalid*` | **0** | false | yes |
| 3 | 18:10:00 – 18:30:00 | `*mailer*` | **0** | false | yes |
| 4 | 18:10:00 – 18:30:00 | `*resend*` | **0** | false | yes |
| 5 | 18:10:00 – 18:30:00 | `*Email*` | **0** | false | yes |

### Query 1 lines, sanitized (instance `srv-dac5ttp5efls73flnsgg-xzxwt`)

Each request appears twice: the uvicorn access line and the app's `equinesync.request` line. The seven requests:

| Time | Method / path (query string as logged) | Status | Actor (from the app line) |
|---|---|---|---|
| 18:23:36.18 | `GET /api/admin/portal/assist/search?q=APG+P01A+3561e743` | 200 | `2fc5f52d-194f-4f20-b6f0-8811d11e799a` (staging operator) |
| 18:23:36.39 | `GET /api/admin/portal/assist/accounts/apg-p01a-3561e743-u-secret?reason=APG+P01-A+staging+specimen` | 200 | staging operator |
| 18:23:36.62 | `GET /api/admin/portal/assist/horses/apg-p01a-3561e743-h-1?reason=…` | 200 | staging operator |
| 18:23:36.82 | `GET /api/admin/portal/assist/facilities/apg-p01a-3561e743-b-1?reason=…` | 200 | staging operator |
| 18:23:37.05 | `GET /api/admin/portal/assist/accounts/apg-p01a-3561e743-u-secret` (no reason) | 422 | staging operator |
| 18:23:37.22 | `GET …/accounts/apg-p01a-3561e743-u-secret?reason=…` | 403 | `apg-p01a-3561e743-u-cust` |
| 18:23:37.36 | `GET …/accounts/apg-p01a-3561e743-u-secret?reason=…` | 403 | `apg-p01a-3561e743-u-badmin` |

These match the run-3 manifest's statuses one for one.

## What this supports, and what it does not

- **Supports:** the connector returned the run's seven Assist requests (so text search reads this service and window). In 18:10–18:30 it returned zero lines matching the fixture domain, `mailer`, `resend` or `Email`. The run-3 manifest counts zero notifications for fixture users.
- **Does not support:** a universal statement that no mail was attempted. The positive control shows request logging, not that every possible sender path emits one of the searched strings. Zero notification rows does not prove zero provider attempts. No email-provider audit was performed, and none is required by the plan.
