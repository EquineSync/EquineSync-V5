# P01-A staging specimen plan (execution contract, revision 2)

Revision 2 corrects Codex delta-review findings R-D02 and the authorization note. Revision 1 is in `d67a060`. The specimens complement the local query-level and real-MongoDB proof; they do not replace it. **Staging is not marked verified until this run's evidence has been reviewed.**

## Authority (corrected)

No fresh product-scope approval is needed:
- The accepted P01-A packet lists "local and staging test runs" under *Actions already authorized* (`PACKET_P01-A_ADM-002.md`, "Actions already authorized").
- The accepted fixture policy permits synthetic fixtures in shared environments (`APG-00_FIXTURES.md` §2, D-11).
- Staging runs only `main` code that is already reviewed and merged.

No additional restriction applies to a synthetic staging run. FD-2026-09-29-40 (SR-04) and FD-2026-10-03-45 (SR-05) govern **production** datastore writes.

**The one concrete access step:** this session's direct staging-database access is blocked, so **the Founder runs the reviewed script in their own terminal**. The Founder:
- loads `MONGO_URL` for the staging database from the vault into the environment;
- sets `APG_OPERATOR_PASSWORD` for an existing staging platform login;
- types an MFA code at the prompt if that login has MFA.

Nothing is pasted into chat. If no controlled staging login with super_admin, platform_admin or support_admin exists, that is the access gap to raise. The fix is not a new role on a fixture.

## Target identity (pinned at run time)

- **API origin:** `https://equinesync-api-app-development.onrender.com`, the only host the script accepts.
- **Deployed code:** `main` `b7d39b1` or later. At the last observation, staging restarted 15:14:30Z after the #399 docs merge `67c341e`; P01-A code is unchanged since `b7d39b1`. The run records `/api/health/ready` `started_at` and `version`, plus the Render deploy id from the workflow run.
- **Database:**
  - `--db-name` is required and must be repeated in `--confirm-db-name`.
  - The script refuses `equinesync_production`, `equinesync`, `equinesync_app` and any name containing `prod`.
  - **Canary:** the run-specific search must return the seeded `u-secret` ID. That proves the API serves the database just written. An empty search fails the run, and an empty response never counts as secret-exclusion evidence.

## Fixtures and actors (`backend/scripts/apg_p01a_staging_specimens.py`)

Every row (users, barn, horse, ticket) carries `fixture_id`, `fixture_provenance: "apg_synthetic"`, `population: "synthetic"`, `created_by_seed: "apg_fixtures"` and `apg_run_id`. IDs are `apg-p01a-<run>-…`, so collisions are refused before any write. These labels do **not** show that the (not yet built) metric exclusions work.

| Kind | Rows | Signs in? | Secrets |
|---|---|---|---|
| Sentinel targets | `u-secret` (trainer of the horse, member of the barn), `u-owner` (horse owner, ticket submitter) | **Never** (sentinel `password_hash`) | `SENTINEL-*` in `password_hash`, `mfa_secret`, `mfa_pending_secret`, `mfa_recovery_hashes`, `mfa_trusted_devices[].hash`, `refresh_tokens`. `session_version` stays the integer `0` (valid state) |
| Login actor: customer | `u-cust`, horse_owner, its own workspace (not the fixture barn) | Yes; random per-run password held in memory, real bcrypt hash, `email_verified: true`, no MFA | none |
| Login actor: Barn Admin | `u-badmin`, barn role `admin` of the fixture barn | Yes, as above | none |
| Platform operator | **existing** controlled staging login (super_admin / platform_admin / support_admin), given by `--operator-email` | Yes; password from the environment, MFA typed by the person | not seeded; no fixture is ever given a platform role |
| Facility, horse, ticket | `b-1`, `h-1` (owner `u-owner`, trainer `u-secret`), `t-1` | n/a | none |

Search term: the run-specific display name `APG P01A <run>`, which appears in the fixture names and is matched by substring.

## Requests and checks

| Request (operator unless noted) | Pass condition |
|---|---|
| `GET /api/admin/portal/assist/search?q=APG P01A <run>` | 200; the body contains the `u-secret` ID (canary); no `SENTINEL-` |
| `…/assist/accounts/<u-secret>?reason=…` | 200; no `SENTINEL-`; `id, email, role, role_status, account_status, minor_status, profile` present |
| `…/assist/horses/<h-1>?reason=…` | 200; no `SENTINEL-` (the trainer is `u-secret`) |
| `…/assist/facilities/<b-1>?reason=…` | 200; no `SENTINEL-` (`u-secret` and `u-owner` are members) |
| account view without a reason | 422 |
| account view as `u-cust` / as `u-badmin` | 403 / 403 |

## Sender side effects (checked, not assumed)

| Path | Why it cannot or does not reach these fixtures during the run | Evidence |
|---|---|---|
| Sign-in | `routes/auth.py` login sends no mail; it writes audit rows only | code reading at `b7d39b1` |
| Assist reads | read-only; audit rows only | code reading |
| Daily owner digest (07:00 UTC) and weekly recap (18:00 UTC) | **run the capture outside 06:45–07:15 and 17:45–18:15 UTC**; fixtures are removed in minutes | `core/lifespan.py:561-611`; run timestamps |
| Nudges | select `onboarding_progress` rows older than 3 days; fixtures have none | `routes/reports.py:100-122` |
| Subscription emails, dunning | act on subscription rows; fixtures have none | `core/lifespan.py:682-717` |
| Notification dispatcher | sends existing `notifications` rows | the script counts `notifications` for the fixture IDs (expected 0) and does **not** delete app-created rows |
| Anything missed | grep the staging Render logs for `fixtures.equinesync.invalid` between `started_at` and `ended_at` | log excerpt attached to the evidence |

## Cleanup and what is retained

- `finally:` runs even after a failed check or sign-in. It removes exactly the rows this run inserted, matched by `apg_run_id` **and** `fixture_provenance` **and** the created IDs, and records the counts removed.
- **Retained as evidence:** the API's audit rows for these sign-ins and reads (`auth.login.*`, `admin.assist.read.*`). They reference fixture IDs only.
- Also retained: app-created rows, if any (reported, not deleted).

## Steps

1. **Dry run** (writes nothing, connects to nothing): `python backend/scripts/apg_p01a_staging_specimens.py --api-origin https://equinesync-api-app-development.onrender.com --db-name <staging> --confirm-db-name <staging> --operator-email <existing staging operator> --evidence-out <file>`. Its printed plan goes to Codex for review **before apply**.
2. **Apply** with `--apply`, outside the digest and recap windows. The script exits 1 if any check fails.
3. **Record:** the evidence JSON (redacted: no tokens, challenges or credentials), the readiness and deploy identity, and the Render log grep, in `P01-A_STAGING_SPECIMENS_<date>.md`. Then Codex reviews.
