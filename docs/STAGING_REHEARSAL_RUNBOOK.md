# Staging rehearsal runbook (cutover plan §3)

Status: `READY_TO_RUN` — the engineering-side preparation for the production-shaped staging rehearsal against a restored copy of production data (FD-2026-09-09-01). The founder holds the two things this runbook cannot do: the Atlas restore and the Render staging configuration. Everything else is scripted or listed here with the evidence each step must leave behind. The pass criteria are `docs/V5_PRODUCTION_CUTOVER_PLAN.md` §3, encoded in `backend/core/rehearsal_evidence.py` so the record is judged the same way every time.

## 1. Founder-side prerequisites

| # | Step | Where | Evidence |
| --- | --- | --- | --- |
| F1 | Restore a copy of `equinesync_production` from the `ESProduction` cluster (project Equine Sync) into the **EquineSyncFinancialAssurance** cluster in the Financial Assurance Atlas project (not `ESProd1`) as **its own database**, named for the date (for example `equinesync_rehearsal_2026_09_16`). Both clusters are Atlas M0 free tier: M0 has no Cloud Backup snapshots and a free project allows one M0 cluster, so the restore is `mongodump` from production and `mongorestore --nsFrom 'equinesync_production.*' --nsTo '<rehearsal db>.*'` into the shared cluster (`scripts/rehearsal_restore.sh`, secrets via `op run`). Check `db.stats()` on production first: the M0 cluster holds 512 MB across all its databases, and it already carries the financial-assurance and Gate D databases. Never point staging at the production cluster. | Atlas, founder's Mac | rehearsal database name, dump timestamp, `mongorestore` document counts per collection |
| F2 | Create an application database user scoped to the restored database (not `readWriteAnyDatabase`), and put its connection string in the vault (FD-OPS-036). | Atlas, vault | vault entry name only |
| F3 | Set the staging Render service environment per the table in cutover plan §3: `APP_ENV=production`, a **test-mode** `STRIPE_API_KEY` from the **Equine Sync sandbox** account (`acct_1Thn9FJLrkHFRDAg`, which already holds the catalog's test Prices; the main account's test mode is empty), test-mode `STRIPE_PRICE_*` from that sandbox for every provisioned tier including `service_provider_premium` and the two six-month Prices, `MONGO_URL` and `DB_NAME` for the restored copy, a strong `JWT_SECRET`, `CORS_ORIGINS` set to the staging frontend origin, every `STRIPE_LIVE_*_ENABLED` unset, `DISABLE_*` loop flags unset, `RETENTION_JOB_APPLY` unset (dry run). | Render | screenshot of the variable names (values redacted) Since 17 Sep the hosted staging front end is `https://equine-sync-v5-git-main-equine-sync.vercel.app` (cutover plan 4.7); `CORS_ORIGINS` lists that origin, plus `http://localhost:3000` when the web app is run locally. Changing a variable through the Render dashboard or connector redeploys the tracked branch head; when the head must stay fixed (F4 onward), set variables through the Render API path that skips the deploy. |
| F4 | Deploy `release/production` at the head under test to the staging service. | Render | deploy id, commit sha |
| F5 | Reset the UAT roster on the restored copy (RF19 founder action) and place one UAT login in the vault for the evidence collector. | staging, vault | vault entry name only |

## 2. Engineering-side steps

Run from the repository root, at the same commit as F4.

| # | Step | Command or action | Pass condition | Evidence |
| --- | --- | --- | --- | --- |
| E1 | Automated readiness and UAT-login checks | `REHEARSAL_UAT_EMAIL=… REHEARSAL_UAT_PASSWORD=… python backend/scripts/rehearsal_evidence.py --api-base https://<staging-api> --release-head <sha> --operator "<name>" --out outputs/rehearsal-<date>.md` | every automated check `PASS` | the record file (no secrets in it) |
| E2 | Boot log | Render logs after deploy | `startup complete: env=production db_ok=True indexes_ensured=True index_blocks_failed=none` and `Stripe catalog validated against env Price IDs (production).` | copied log lines |
| E3 | `barn_id` audit | paste `scripts/barn_id_null_vs_missing_audit.js` into `mongosh` against the restored copy after boot | `users` explicit-null count unchanged from the 8 Sep production audit; `audit_log` missing count 0 | script output |
| E4 | Launch-migration sizing | `cd backend && python scripts/launch_migrations.py --json ../outputs/launch-migrations-dry-run.json` (dry run; applies nothing) | report produced; unresolved rows listed; `payroll_name_filter_retirement_ready` recorded | the JSON report |
| E5 | Retention dry run | `POST /api/admin/retention/run {"apply": false}` as a platform admin | run record written; `held` and `purged` counts reviewed; nothing removed | the run record from `GET /api/admin/retention/runs` |
| E6 | Trainer UAT scenarios (FD-2026-09-09-33) | with the UAT trainer account: assigned-horse training update, lesson schedule, owner-visible training summary (from 19 Sep: the trainer's "Share with owner" control on the Training Log, FD-2026-09-18-02; Owner Updates remains the narrative channel), unrelated-horse denial | each behaves as the RF9 rows describe; the denial returns 404 | redacted screenshots per the evidence privacy protocol |
| E7 | RF19 UAT rows | execute the RF19 roster rows | evidence captured per row | redacted evidence, RF19 report |
| E8 | Close the record | tick each manual step in the E1 record with its evidence reference; set `Rehearsal passed: YES` only when every automated check passed and every manual step is closed | | the closed record, committed under `outputs/` is ignored, so attach it to the founder decision |

If E1 reports a failed index block, or E2 shows a unique-index failure, the duplicates in the production data must be resolved through a documented, founder-approved data fix before cutover (cutover plan §3). That is the main reason the rehearsal exists, and it is a stop, not a retry.

## 3. What the collector does and does not do

`backend/scripts/rehearsal_evidence.py` is read-only: `GET /api/health/ready`, and when `REHEARSAL_UAT_EMAIL` and `REHEARSAL_UAT_PASSWORD` are set in the environment, one `POST /api/auth/login` and one `GET /api/auth/me`. It writes the markdown record (and JSON with `--json`) with the manual steps open. It never writes a token, password, or connection string, and it never takes credentials as flags.

## 4. After the rehearsal

- A pass within the last 7 days on the current `release/production` head is cutover-day prerequisite 1 (cutover plan §5).
- The founder accepts, fails, defers, or reruns each RF19 row from the captured evidence (the one proof row still open by design).
- Record the pass, the record's location, and the RF19 outcomes in `docs/FOUNDER_DECISIONS_2026-09-09.md`.
