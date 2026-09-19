<!-- Copy of outputs/rehearsal-2026-09-17.md (outputs/ is gitignored); attached to FD-2026-09-17-01. -->

# Staging rehearsal evidence

Generated: 2026-09-17T14:48:08.513192+00:00  
API: https://equine-sync-financial-assurance-staging.onrender.com  
Release head: e0a6e155976866b3d5890996e0668ff5f4bb64b0  
Operator: Rian Ray  
Policy: cutover-plan-3-2026-09-09

## Automated checks

| Check | Result |
| --- | --- |
| GET /api/health/ready returns 200 | PASS |
| database: connected | PASS |
| indexes_ensured: true | PASS |
| index_blocks_failed: [] | PASS |
| config.environment: production | PASS |
| config.jwt_configured and config.cors_configured | PASS |
| UAT login succeeds | PASS |
| /auth/me carries dunning_status | PASS |
| /auth/me carries facility_status | PASS |

Index blocks failed: none  
Index blocks skipped: none  
Index blocks pending: none  
Service version: 0.1.0

Automated result: **PASS**

## Manual steps (close each with its evidence reference)

- [x] `boot_log` — Boot log line: startup complete: env=production db_ok=True indexes_ensured=True index_blocks_failed=none, and: Stripe catalog validated against env Price IDs (production).
- [x] `barn_id_audit` — scripts/barn_id_null_vs_missing_audit.js run after boot: users explicit-null count unchanged, audit_log missing count 0.
- [x] `launch_migrations_dry_run` — backend/scripts/launch_migrations.py dry run against the copy, report saved (sizing per category, payroll signal).
- [x] `retention_dry_run` — POST /admin/retention/run {"apply": false} against the copy, run record saved.
- [x] `trainer_uat_scenarios` — FD-2026-09-09-33 scenarios: assigned-horse training update, lesson schedule, owner-visible training summary, unrelated-horse denial.
- [x] `rf19_rows` — **Deferred to the closed production pilot by founder decision FD-2026-09-17-01 (17 Sep 2026).** Reasons on record: staging enforces email verification with no mailer, so the enrollment row cannot complete a sign-up there; the seeded roster has no service-provider login for the provider row; and FD-2026-09-11-01 already feeds these rows from the pilot, where they are accepted, failed, deferred, or rerun at the close-of-pilot review. Not silently skipped.

## Evidence for the closed manual steps (17 Sep 2026)

**E2 boot_log** — deploy `dep-dalv5667bikc73amla7g` of `e0a6e155…` (PR #123), instance `rkmwz`, Render app log 14:02Z:
`Stripe catalog validated against env Price IDs (production).` and
`startup complete: env=production db_ok=True indexes_ensured=True index_blocks_failed=none index_blocks_skipped=none task_materializer=True notifications=True owner_digest=True weekly_recap=True auto_nudges=True subscription_emails=True dunning_tick=True community_help_escalation=True retention_job=True retention_apply=False`.
Preceded by attempt 1 (`dep-dalqij8ae00c73ca5atg`, `d6c6fd3`), which aborted in `_validate_prod_catalog` with `AttributeError: get` on a stripe-python 15 object; fixed in PR #122 and re-promoted as #123. That failure is the rehearsal's first finding and would have aborted the production cutover boot identically.

**E3 barn_id_audit** — `outputs/e3-barn-id-audit.txt` (Cowork, via the vault URI): `users` explicit_null=1, missing=0 (unchanged from the 8 Sep production audit); `audit_log` missing=0; 86 of 87 collections all-zero. PASS.

**E4 launch_migrations_dry_run** — `outputs/launch-migrations-dry-run.json`: all six categories scanned=0, migrated=0, unresolved=0; `payroll_name_filter_retirement_ready: true`. PASS (nothing to migrate in the production copy).

**E5 retention_dry_run** — run `96938e5c-3077-4784-be16-a36aa0209072`, mode dry_run, policy FD-2026-09-09-20, triggered by the UAT platform admin: totals candidates 0, held 0, purged 0, object_failures 0, active_legal_holds 0. Nothing removed. PASS. The session used was signed out everywhere afterwards (`/auth/logout-all` 200).

**E6 trainer_uat_scenarios (FD-2026-09-09-33)** — run in the founder's Chrome against the staging API with the web app served from this Mac (origin `http://localhost:3000`); sign-ins performed by the founder with 1Password; no credential passed through the Claude Code session.
1. *Training update for an assigned horse* — PASS. `uat.trainer@equine-sync.com` (assigned trainer on Valencia, `eba2a5c6…`) logged a Dressage session (rating 7, exercises, notes, homework) from Training Log → Log session; UI confirmed "Added" and the row rendered.
2. *Lesson schedule* — VIEWED. Lesson Program loads for the trainer; no lessons and no riders linked to this trainer exist in the production copy, so scheduling could not be exercised. Recorded as a data observation, not a defect.
3. *Owner-visible training summary* — PASS via Owner Updates. The trainer authored and published an Owner Update (kind `training`, `owner_facing`, id `92d6a63e…`, published 15:11Z) from the horse's Updates tab; the owner (`uat.owner@equine-sync.com`, `owner_id` on Valencia) sees it on Owner Portal → "Updates from your barn" (screenshot captured, no secrets shown). Finding F-2 below explains why the care ledger's training section stays empty.
4. *Unrelated-horse denial* — PASS at the API. As the trainer, `GET /api/horses/<unknown id>` → 404 "Horse not found"; `GET /api/horse-ledger/<unknown id>/owner-summary` → 404 "Not found."; nothing reveals existence. Only one horse exists in the copy, so an unknown id stood in for an unrelated horse. Finding F-3 below covers the page behaviour.

## Findings (none is a stop; all are recorded for the founder)

- **F-1 (fixed, PR #122):** production catalog validation crashed on real Stripe objects. Class: would have aborted the cutover boot.
- **F-2 (closed 19 Sep by FD-2026-09-18-02: per-session "Share with owner" control on the Training Log; originally recorded as open, product gap):** a trainer's Training Log entry can never become owner-visible. The owner-safe summary only lists training rows flagged `owner_visible`/`visibility`, and no form or route sets that flag; the care ledger's `recent_owner_updates` is a reserved placeholder. Owner Updates is the only working path to an owner-visible training summary. Suggested gate: G1 (RF9 trainer workflow) with a G3 UI item.
- **F-3 (open, frontend):** the horse profile page shows an unhandled request error instead of a "not found" view when the API answers 404. Suggested gate: G3.
- **F-4 (open, frontend, minor):** the Training Log renders a session entered on 17 Sep as "Sep 16" (timezone display). Suggested gate: G3.
- **F-5 (observation):** the production copy holds one horse, no lessons, and no riders linked to the UAT trainer, so lesson scheduling and a true unrelated-horse case could not be exercised. The pilot cohort's data will.
- **F-6 (staging config):** `mailer_configured=false` on staging; anything that sends email is inert there. Expected for the rehearsal.

## Result

Rehearsal passed: **YES** — every automated check passed and every manual step is closed (E2–E6 with evidence above; E7 deferred to the pilot by written founder decision FD-2026-09-17-01). Closed 17 Sep 2026 by the Claude Code session on the founder's instruction. Release head `e0a6e155976866b3d5890996e0668ff5f4bb64b0`; rehearsal database `equinesync_rehearsal_2026_09_17`.

No token, password, or connection string appears in this record.

## Addendum, 17 Sep 2026 17:52Z: staging head moved after close

Changing `CORS_ORIGINS` on the staging service through the Render connector (to admit the hosted staging front end, `https://equine-sync-v5-git-main-equine-sync.vercel.app`, plus `http://localhost:3000`) triggered an automatic redeploy of the tracked branch head. `release/production` had advanced since F4, so staging now runs **`f6511be`** (PR #126) instead of the rehearsal head `e0a6e15`; deploy `dep-dam2gogae00c73cs0mh0`, live 17:52:07Z, trigger `api`.

This does not reopen the record. `git diff e0a6e15 f6511be` touches only three files under `docs/` (this record, the runbook, the cutover plan); the running code is byte-identical to the head the rehearsal closed on. The boot log of the new deploy was read from Render: `Stripe catalog validated against env Price IDs (production)`, then `startup complete: env=production db_ok=True indexes_ensured=True index_blocks_failed=none index_blocks_skipped=none`, then the previous instance shut down cleanly. A preflight from the hosted origin returns `access-control-allow-origin` for that origin only; a foreign origin gets no header.

Rows E1 to E6 stand as recorded against `e0a6e15`. Future staging variable changes go through the Render API path that sets the value without a deploy unless a redeploy is wanted.

