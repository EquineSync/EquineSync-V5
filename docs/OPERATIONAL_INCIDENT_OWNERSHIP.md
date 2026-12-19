# Operational incident ownership (FF-44-R006)

Source: `main` at `229570d1`, 25 October 2026. This maps each operational
failure signal to how it becomes visible, the severity under the existing
ladder, who owns it, how to contain it, and the safe way to tell people. It
invents no policy. Severity and coverage come from
`docs/PILOT_SUPPORT_RUNBOOK.md` §3 (D-09, Founder, 19 Oct 2026). Each job's
containment switch is the `DISABLE_*` or `ENABLE_*` guard in
`backend/core/lifespan.py`. The job registry proposed in #512 lists them in
one place.

## Roles

| Role | Assigned | Basis |
| --- | --- | --- |
| Incident commander and escalation point | Founder (Rian Ray) | Support runbook §1 and §3: the escalation point for every `urgent` ticket |
| Backup commander | **Unassigned** | D-09: "no backup currently named" |
| Domain owners for containment and recovery | **Unassigned** by role in the repository. The job's purpose names its domain (billing, messaging, care, provider, AI) | No owner roster exists. Support roles in the support runbook are `super_admin`, `platform_admin` and `support_admin` |
| Customer communication | Founder, through `/support` replies and in-app notices | Support runbook §2 |

Coverage is Monday to Sunday, 8:00 am to 7:00 pm Central. Urgent: first
response within 2 hours. Other: within 24 hours. This is not 24/7.

## Signals

| Signal | Where it becomes visible | Alert destination | Severity (support ladder) | Containment | Recovery reference |
| --- | --- | --- | --- | --- | --- |
| A startup index or integrity block fails | `/api/health/ready` returns 503 with `index_blocks_failed`; the deploy health gate fails | Deploy workflow failure (GitHub) | urgent if production | Do not promote; previous deploy keeps serving | `docs/DEPLOY_PIPELINE.md`, cutover plan §5 |
| The running API is not the commit that was meant to ship | `release.commit` on `/api/health/ready` (from `RENDER_GIT_COMMIT`, else `SENTRY_RELEASE`; only a full 40-character hash is shown, otherwise `unrecognised`) differs from the commit deployed: the `main` merge commit on staging, the `release/production` merge commit on production | None automatic: compare by hand after each deploy and promotion | high if production | Redeploy the intended commit; the previous deploy keeps serving until then | `docs/DEPLOY_PIPELINE.md` |
| The process answers but cannot reach the database (readiness 503 while liveness 200) | `/api/health/ready` returns 503 with `database: unreachable` while `/api/health/live` stays 200. Render health-checks `/live`, which never touches the database, so Render does not restart the instance. `.github/workflows/readiness-probe.yml` runs `backend/scripts/readiness_probe.py` against production every 30 minutes (at :07 and :37) and fails when it is not ready on two attempts 60 seconds apart. It also fails when the service is fully down (liveness not answering, for example a Render 502 or DNS failure); the run log says `stuck` or `down`, and only `stuck` with `database=unreachable` points to the restart below | Failed scheduled-run notification from GitHub to the account that last changed the workflow's schedule (the founder's, since merges run as that account); the founder must have Actions failure notifications enabled. A stuck service fails every run until fixed. No heartbeat: if Actions cannot run (quota, billing, plan lapse) the alert is silent too. No paging | urgent if production | Restart the instance with the same commit from the production service (`equine-sync-api`), then confirm a new `started_at` on `/api/health/ready`. With `ENABLE_LIVENESS_DB_WATCHDOG` on, Render does this itself after `LIVENESS_DB_STUCK_SECONDS` plus 60 s | 28 Oct 2026: after the M0 to M10 cluster change the running process kept a stale topology (ReplicaSetNoPrimary, 10:38:47Z to 12:51:47Z) until a same-commit restart (`dep-dbguuboae00c73df0hd0`). Restart the APIs after any cluster migration |
| A background job iteration raises | `logger.exception` in the loop; `job_failures` on `/api/health/ready` (count and last time per job; readiness stays 200) | Sentry event when `SENTRY_DSN` is set (error logs are captured). Otherwise logs only | By effect: payment, outbound-message or data-loss jobs `urgent`; a core workflow (tasks, invoices) `high`; others `medium` | That job's switch (for example `DISABLE_DUNNING_TICK=true`). It takes effect only after the service restarts: a Render variable save does not redeploy where auto-deploy is off (cutover plan; staging F-26-2), so trigger a deploy | The job's owning domain |
| An unhandled request error | Sentry when `SENTRY_DSN` is set; Render logs | Sentry | By journey: safety, payment, privacy, access `urgent`; a core workflow `high` | Feature flag if one exists; otherwise roll back | `docs/RELEASE_COMPATIBILITY_CHECKLIST.md` |
| A provider outage or rejection (Stripe, Resend, Twilio, FCM) | Domain receipts and logs (for example `provider_kyc_notification_log` states) | None automatic | Payments `urgent`; notices `medium` | Effect switches; jobs off | Provider receipts; never resend blindly |
| A participant report | `/support` ticket | Support portal | Participant's choice, re-classified on triage | Per ticket | Support runbook §4 |

## Missing (not invented here)

- **Alert routing.** Whether Sentry is configured in each environment, and
  where Sentry alerts go, is not recorded in the repository. Owner: Founder.
- **Backup commander.** Unassigned (D-09).
- **Self-restart on a stuck database connection: switching it on.** Built dormant (founder, 28 Oct 2026): with `ENABLE_LIVENESS_DB_WATCHDOG=true`, `core/db_watchdog.py` pings the database every 15 s and `/api/health/live` returns 503 once it has been unreachable continuously for `LIVENESS_DB_STUCK_SECONDS` (default 300, minimum 120), so Render restarts the instance after its 60 s of failed checks. Staging first; switching it on in production is the founder's decision. During a genuine Atlas outage it restarts the instance about every 10 minutes (startup's index waits of about 215 s when last counted, about 30 s more for each independent index block added since, such as the `barns.id` unique index's; plus the threshold, plus 60 s; accepted). Owner: Founder.
- **Paging.** Outside coverage hours there is no paging path. Urgent
  requests wait for the next coverage day (D-09).
- **Exercised runbook.** No incident drill is recorded. FF-44-R006's G8
  exercise is still to be run.

`job_failures` counts are per running instance since its `started_at`; a
restart clears them. The document-expiry and missed-care sweeps report under
`task_materializer`, and the AI workflow cleanup consumer does not report.

Logs and Sentry use redacted correlations. `core/monitoring.py` sets
`send_default_pii=False` and filters events in `_before_send`.

### Recurring-invoice startup index (FF-44-R001)

The designated release owner holds promotion if the recurring-invoice index fails.
The authorized Render service-log operator selects the exact API service and deploy, then
finds the `startup_index_failed` record for `billing_dedup`. Match the block and
`process_started_at` to the public probe's failed block and `started_at` when the
process can answer. The private record names the operator role and has a fresh incident
reference for each transition to failure. Repeated probes refer to the same failure.
In production the startup handler aborts after recording it. Consult the failed deploy's
logs even when the previous instance still answers readiness. Finance owns invoice
behavior and recovery. The Founder handles urgent escalation and production intervention.

Public Stripe posture reports whether a key is configured and its mode. For the existing
account check before placing a webhook secret (Directive 26 F-26-4), the authorized
operator uses the intended service's configured key in the restricted provider check.
Compare the account returned by `StripeClient(key).v1.accounts.retrieve_current()`
with the account owning the destination. Record only the match or mismatch in shared
evidence. Key mode alone cannot establish that the accounts match.
