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
| A background job iteration raises | `logger.exception` in the loop; `job_failures` on `/api/health/ready` (count and last time per job; readiness stays 200) | Sentry event when `SENTRY_DSN` is set (error logs are captured). Otherwise logs only | By effect: payment, outbound-message or data-loss jobs `urgent`; a core workflow (tasks, invoices) `high`; others `medium` | That job's switch (for example `DISABLE_DUNNING_TICK=true`). It takes effect only after the service restarts: a Render variable save does not redeploy where auto-deploy is off (cutover plan; staging F-26-2), so trigger a deploy | The job's owning domain |
| An unhandled request error | Sentry when `SENTRY_DSN` is set; Render logs | Sentry | By journey: safety, payment, privacy, access `urgent`; a core workflow `high` | Feature flag if one exists; otherwise roll back | `docs/RELEASE_COMPATIBILITY_CHECKLIST.md` |
| A provider outage or rejection (Stripe, Resend, Twilio, FCM) | Domain receipts and logs (for example `provider_kyc_notification_log` states) | None automatic | Payments `urgent`; notices `medium` | Effect switches; jobs off | Provider receipts; never resend blindly |
| A participant report | `/support` ticket | Support portal | Participant's choice, re-classified on triage | Per ticket | Support runbook §4 |

## Missing (not invented here)

- **Alert routing.** Whether Sentry is configured in each environment, and
  where Sentry alerts go, is not recorded in the repository. Owner: Founder.
- **Backup commander.** Unassigned (D-09).
- **Paging.** Outside coverage hours there is no paging path. Urgent
  requests wait for the next coverage day (D-09).
- **Exercised runbook.** No incident drill is recorded. FF-44-R006's G8
  exercise is still to be run.

`job_failures` counts are per running instance since its `started_at`; a
restart clears them. The document-expiry and missed-care sweeps report under
`task_materializer`, and the AI workflow cleanup consumer does not report.

Logs and Sentry use redacted correlations. `core/monitoring.py` sets
`send_default_pii=False` and filters events in `_before_send`.
