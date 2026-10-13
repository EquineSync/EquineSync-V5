# P01-A staging specimen plan (execution contract, revision 4)

Revision 4 corrects Codex's review of `5d7958a`: uncertain inserts and interruption evidence (R-D02c), verified refresh-session cleanup (R-S01), Render transport failures and resource lifecycle. Revision 3 corrected R-D02a–e and the record statements. Revision 2 is in `cf83743`, revision 1 in `d67a060`. The specimens complement the local query-level and real-MongoDB proof; they do not replace it. **Nobody runs `--apply` until Codex has reviewed this revision and its dry-run output. Runtime sender logs and staging evidence remain pending. Staging is not marked verified until the run's evidence has been reviewed.**

## Authority

No fresh product-scope approval is needed:
- The accepted P01-A packet lists "local and staging test runs" under *Actions already authorized*.
- The accepted fixture policy permits synthetic fixtures in shared environments (`APG-00_FIXTURES.md` §2, D-11).
- Staging runs only reviewed, merged `main` code.

SR-04 and SR-05 govern **production** datastore writes and do not apply here.

## Who runs it, and the access it needs (stated, not assumed)

The script needs secrets that must never pass through chat, so it is run from a terminal that holds them. The builder's earlier statement that this session's direct staging-database access is blocked comes from a prior observation recorded on 21 Sep 2026 ("the session's own Atlas/DB access is classifier-blocked"). It was **not** re-established for this revision. Whoever runs the script needs:

| Need | Purpose | Source |
|---|---|---|
| `RENDER_API_KEY` | read the staging service's configuration for the destination binding (read-only) | vault |
| Gate D Render service id | `--render-service-id` (also the GitHub secret `GATE_D_RENDER_SERVICE_ID`) | Render dashboard / Founder |
| staging `DB_NAME` | `--db-name` / `--confirm-db-name`; must equal the service's own `DB_NAME` | Render service env |
| optional local `MONGO_URL` | must address the same hosts as the service's `MONGO_URL`; when omitted, the service's own value is used, so local and remote cannot disagree | vault |
| existing staging operator (super_admin / platform_admin / support_admin) | `--operator-email`, `APG_OPERATOR_PASSWORD` in the environment, MFA code at the prompt | Founder / vault |

If one of these is unavailable, ask only for that item. Never paste secrets into chat.

## Safety order (what the script enforces)

1. **Static:** the API origin must be `https://equinesync-api-app-development.onrender.com`; the database name must be confirmed and must not be `equinesync_production`, `equinesync`, `equinesync_app` or contain `prod`; the evidence file must not exist and its directory must be writable. All of this is checked **before any connection**.
2. **Destination binding (R-D02a):** fetch the Render service. Its URL must equal the API origin. Its `MONGO_URL` hosts and `DB_NAME` define the destination, and `--db-name` and any local URI must match them. Missing identity, any mismatch, or a Render transport failure: a sanitized refusal manifest (the Render key is never written), exit 2, **zero inserts and zero deletes** (no database connection is opened). Render's env-vars endpoint returns only variables set directly on the service; values inherited from an env group are absent, so the run fails closed rather than falling back to an unverified URI. Evidence stores only a 12-character host fingerprint, never a URI or credential.
3. **Collision preflight (R-D02b):** a read-only check. If any planned ID exists, the run stops with zero writes and zero deletes, even when the existing row carries the same markers.
4. **Seed one document at a time.** Each id, unique to this invocation through the run id, is recorded as *attempted* before the write. It becomes *confirmed* when acknowledged, or *uncertain* when the insert raised, because the write may have been applied before its acknowledgement failed. Before cleanup is reported, each uncertain id is reconciled with a scoped count: present (now owned), absent, or **unknown**. Unknown residue is reported as `unknown`, never as zero, together with a recovery filter (`apg_run_id`, `fixture_provenance` and the attempted ids). That filter is safe because the preflight proved no row with these ids existed before this run.
5. **Sign in** (operator with MFA if required; customer and Barn Admin with per-run passwords), then **capture**. The **raw** responses are evaluated in memory (R-D02e) before anything is sanitized:
   - every view returns 200, with no forbidden key at any depth (including a numeric `session_version`, `token`, `hash`) and no sentinel value under any key;
   - search: the envelope `{decision, items, count, limit}` has `items[]` containing the seeded ID (R-D02d). Empty, missing or malformed items fail;
   - account: the seeded user with `id, email, role, role_status, account_status, minor_status, profile`; `memberships`, `horses.owned`, `support_tickets` and `recent_audit` present; `profile.notes` shows `[stripe_id_redacted]` and no `cus_`;
   - horse: the seeded horse, trainer (`u-secret`) and owner (`u-owner`);
   - facility: the seeded barn, with both target users among the members;
   - account without a reason: 422; as the customer: 403; as the Barn Admin: 403.
6. **Audit readback:** `GET /api/admin/portal/audit-logs?action_prefix=admin.assist.read.&from_ts=<run start>` with the operator's token. The run records the action names it sees. If the readback fails, it is recorded as **unverified**. This is an API readback of rows visible to the operator, **not** durable-audit proof (that is P01-E).
7. **Sessions (R-S01):** sign-in mints a stored refresh-token session for each actor (`routes/auth.py:790-801`, `auth_security.issue_refresh_token`), including **the real operator**.
   - For each session **this run received**, the script calls `/auth/logout` and records its HTTP status.
   - Because that route can return 200 after a caught revocation error, it then **reads back that run's own row** by the token's SHA-256 hash, computed in memory and never stored, and requires it to be revoked or absent.
   - If logout did not take effect, it revokes exactly that row (the same update logout performs) and re-reads it.
   - Each session is recorded as `confirmed`, `failed` or `unknown`, with its HTTP status and method. A failed or unknown session fails the run.

   It never calls logout-all and never touches the operator's other sessions. The fixture users' refresh-token rows are then deleted with them, since those users are owned by the run.
8. **Cleanup (R-D02c):** each owned collection is attempted independently. Removed and residual counts are recorded (or `"unknown"` when a count fails). Primary and cleanup errors are kept apart. The database and HTTP clients are closed in an outer finalizer. A failed delete does not stop the others.
9. **Manifest on every path:** binding refusal (including Render transport failure), collision, seed failure, sign-in or capture failure, an operator **interrupt** at the MFA prompt (`interrupted`, recorded after cleanup), cleanup failure and success all produce one. Database and HTTP clients are constructed inside the closing lifecycle, so a construction failure still closes whatever was opened. It is sanitized: no tokens, challenges, credentials, forbidden values or sentinels. Exit 0 only when every check passed, residual counts are zero and no error occurred. Otherwise exit 1, or 2 for a pre-write refusal.

## Fixtures and actors

| Kind | Rows | Signs in? | Notes |
|---|---|---|---|
| Sentinel targets | `u-secret` (trainer of the horse, barn member), `u-owner` (horse owner via `primary_owner_id`, ticket submitter) | never (sentinel `password_hash`) | `SENTINEL-*` in every secret field; `session_version` is the integer `0` (valid state; returning it is still a leak) |
| Customer actor | `u-cust`, horse_owner, its own workspace | yes, per-run password | no sentinels |
| Barn Admin actor | `u-badmin`, barn role `admin` of the fixture barn | yes, per-run password | no sentinels |
| Operator | existing staging login (SA / PA / SUP) | yes | not seeded; no fixture is given a platform role |
| Barn, horse, ticket | `b-1`, `h-1`, `t-1` | — | — |

Every row carries `fixture_id`, `fixture_provenance: "apg_synthetic"`, `population: "synthetic"`, `created_by_seed: "apg_fixtures"` and `apg_run_id`. Search term: `APG P01A <run>`.

## Audit attribution (corrected)

The API's audit rows for these sign-ins and reads carry normal attribution: the **real operator's** id, email, IP and user agent (`core/audit.py:114-144`), as well as fixture IDs. Those authentic records stay in staging. The stored evidence keeps only action names, never operator email, IP or user agent.

## Sender side effects (corrected rationale)

| Path | Why it does not reach these fixtures | Status |
|---|---|---|
| Sign-in, Assist reads | no mail is sent; audit rows and refresh-token sessions only | source reading |
| Owner digest / weekly recap | the builders select horses by `owner_id` (`owner_digest.py:212-216,549-553`); the fixture horse has only `primary_owner_id`, and no task or event payload is seeded, so no digest is built for these users. (Run hours are configurable, `OWNER_DIGEST_HOUR_UTC` / `OWNER_WEEKLY_RECAP_HOUR_UTC`, and span the whole hour, so timing is **not** the safeguard) | source reading; not a reproduced send |
| Nudges | select `onboarding_progress` rows older than 3 days; none seeded | source reading |
| Subscription emails, dunning | act on subscription rows; none seeded | source reading |
| Notification dispatcher | sends existing `notifications` rows; the script counts them for the fixture users (expected 0) and does not delete app-created rows | runtime count in the manifest |
| Anything missed | grep the staging Render logs for `fixtures.equinesync.invalid` between `started_at` and `ended_at` | **pending** (operator), attached to the evidence |

## Steps

1. **Dry run (no connection; prints the plan; writes no evidence file):** `python backend/scripts/apg_p01a_staging_specimens.py --api-origin https://equinesync-api-app-development.onrender.com --db-name <staging> --confirm-db-name <staging> --render-service-id <id> --operator-email <operator> --evidence-out <new file>`. Adding `--check-binding` also performs the read-only Render binding.
2. Codex reviews the dry-run output and this revision.
3. **Apply:** add `--apply`. The script writes the manifest and exits non-zero on any failure. The manifest's cleanup and session records are **attempted-and-verified results**: a `confirmed` or zero entry was read back; anything not read back is `unknown`.
4. **Record:** the manifest, the Render log grep and the deploy identity go in `P01-A_STAGING_SPECIMENS_<date>.md`, then to Codex.
