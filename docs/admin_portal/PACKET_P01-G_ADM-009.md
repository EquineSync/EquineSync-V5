# Build packet P01-G: unavailable is not zero; configured is not observed (ADM-009, findings S6 / S8 / E-07-1 first part)

```text
Gate: APG-01 / review checklists RV-02, RV-B, RV-D, RV-H, RV-I, RV-04, RV-05, RV-07, RV-08
Task: ADM-009 Replace false zeros and configuration-derived health
Owner: Claude Code builds; Codex reviews. Accountable: Founder.
Status: COMPLETE. Built 15 Oct 2026 on the Founder's instruction of 15 Oct; Codex
  REWORK R-417-01..04 at 6af0294 applied; Codex APPROVED 55df7aa and the rebased
  final head 6b6a0fc (#417); merged as bb832a3 (tree identical); Founder accepted
  15 Oct 2026 (D-20). The follow-up the Founder directed with D-20 (below,
  "Follow-up": the subscription-health freshness line) was Codex APPROVED at
  13c874c (#418), merged as fe19253 (tree identical) and accepted 15 Oct 2026
  (D-21): ADM-009 is complete within the reviewed scope. Deferred separately,
  not closed by D-21: Jobs heartbeat and delivery evidence, population exclusion
  (D-01c), MRR normalisation (ADM-008 / D-06), the pulse route, the CSV export.
  Packet row: APG-00_FIXTURES.md §3 (P01-G, medium / medium).

Problem (APG-00 findings S6 and S8):
  S6  routes/admin_portal/dashboard.py turned a failed KPI query into 0 (a
      `_partial` flag was set, but the card showed 0); reports.py did the same
      for its counts and turned a failed distribution into {}.
  S8  routes/admin_portal/integrations.py derived "healthy" from configuration:
      Stripe from a key plus a stale count that defaulted to 0 when its query
      failed; Resend from key presence alone; Webhooks from a hard-coded
      `configured: True`; Jobs from SCHEDULER_ENABLED, which defaults to true.
      A slug whose status computation failed was dropped from the list.
  Effect: an outage read as an empty platform or a healthy integration.

Acceptance criteria (APG_BACKLOG.csv ADM-009):
  Query failure yields unavailable/partial rather than zero or healthy;
  configured differs from observed success; cards show coverage, data-through
  and last valid observation.

Scope:
  routes/admin_portal/_observations.py (new)
    MetricSet: awaits each named read; on failure logs, records the name and
      returns None. meta() adds _partial (kept), _unavailable (names),
      _coverage {observed, expected}, _generated_at (when the attempt ran) and
      _data_through: the time the surviving numbers describe, present only when
      at least one read succeeded; null when none did, never the attempt time
      (R-417-03). A cache hit returns the cached observation's timestamps.
    health_label(configured, observed_ok, has_observation, attention):
      not configured → not_configured (or "disabled" for jobs);
      observation query failed → unavailable; attention → attention;
      nothing observed → configured_unobserved; else healthy. Configuration
      alone never yields healthy.
    observation(): {status ok|unavailable, last_valid_observation_at, basis,
      unavailable, observed_at}, kept apart from `configured`.
  dashboard.py  _compute_kpis: every KPI and MRR through MetricSet; a failed
      metric is null, never 0; a partial result is not cached (the next call
      re-reads). Response keys unchanged; the meta keys are added.
  reports.py    usage / subscriptions / facilities: the same; a failed
      distribution is null, not {}. The CSV export is unchanged.
  integrations.py  `configured` and `observed` are separate fields:
      stripe:   configured = key; observed from billing_events using the webhook
                handler's own contract (routes/subscriptions_webhook_handlers.py):
                a successful event ends in STATUS_OK ("ok"), the retryable ones
                are REPLAY_STATUSES; the last valid observation is the handler's
                processed_at of the latest ok row (last_processed_at), with
                Stripe's event_created_at kept as last_successful_event_at for
                readers (R-417-01); label per rule.
      webhooks: configured = STRIPE_WEBHOOK_SECRET present (no longer hard-
                coded); observed the same way; label per rule.
      resend:   configured = key; no delivery record is kept here, so the
                label is configured_unobserved, never healthy.
      jobs:     configured = SCHEDULER_ENABLED; no job heartbeat is recorded,
                so configured_unobserved, never healthy (heartbeat: later). That
                flag is a stated intent only: core/lifespan.py starts each loop
                unless its own DISABLE_* variable is set, so "configured" here
                does not establish effective loop configuration (N-417-01).
      A slug whose status computation fails is listed as unavailable with
      configured null, not dropped. Failed counts are null, not 0.
  dashboard.py  /admin/portal/subscription-health: its twelve counts through
      MetricSet too (N-417-01): a failed count is null and named; the meta keys
      are added; response keys unchanged.
  Frontend: AdminKpiCards shows "unavailable" (marked data-unavailable) for a
      null metric, a partial notice with the names, and a freshness line with
      coverage and data-through on every result, "unknown (no valid
      observation)" when data-through is null (R-417-03/04); AdminReports shows
      "unavailable" per stat, "unavailable" for a null distribution, a per-card
      freshness line (its own coverage and data-through, complete or partial)
      and a partial notice; AdminIntegrations and the drawer render the two new
      labels, an "Observed" row, "unknown" for a null `configured`, and
      "unavailable" for a null stale / retry / pending-email counter on both
      surfaces, a genuine 0 staying 0 (R-417-02); AdminSubscriptionHealth shows
      "unavailable" per null count and a partial notice that states coverage.
      At acceptance (D-20) it rendered no _data_through and no coverage on a
      complete result (N-417-D01); the follow-up below adds its freshness line,
      after which every KPI, report and subscription-health card states its own
      coverage and data-through. No freshness value is generated in the client.
  Out of scope: population exclusion of staff/seed/tombstone rows from the
      counts (E-07-1 counts, D-01c) and MRR normalisation (S6 second half,
      ADM-008 / D-06); the pulse route (F-06-15); the CSV export; a job
      heartbeat or delivery record (so Resend and Jobs stay configured_unobserved).

Acceptance cases (backend/tests/test_admin_portal_observed_vs_zero_p01g.py, 29):
  OZ-1  all KPI reads succeed → _partial false, coverage 11/11, numbers shown.
  OZ-2  a failed count → null, named, coverage 9/11, unaffected metrics kept,
        no 0 substituted.
  OZ-3  a failed MRR aggregation → mrr_cents null, named.
  OZ-4  a partial KPI result is not cached; a recovered read reappears at once;
        a full result is cached.
  OZ-5  usage report: failed audit counts → null, coverage 4/6.
  OZ-6  subscriptions report: failed distributions → null (not {}), coverage 2/4.
  OZ-7  facilities report: failed totals → null, coverage 3/5.
  OZ-8  stripe configured + failed observation → unavailable, not healthy.
  OZ-9  stripe configured + nothing observed → configured_unobserved.
  OZ-10 stripe healthy needs an observation; a retryable event → attention.
  OZ-11 stripe not configured → not_configured whatever was observed.
  OZ-12 webhooks configured from the signing secret; webhooks failed count →
        unavailable; resend and jobs → configured_unobserved; jobs disabled.
  OZ-13 a slug whose status computation fails is listed as unavailable.
  OZ-14 health_label truth table (8 rows) and the jobs "disabled" label.
  OZ-15 (R-417-01) a row finalized by the handler's own _finalize(STATUS_OK) is
        a valid observation for stripe and webhooks (processed_at reported); a
        "processed" row is not a producer outcome and is not counted.
  OZ-16 the retry statuses are the producer's REPLAY_STATUSES; STATUS_OK is "ok".
  OZ-17 (R-417-03) all reads failed: coverage 0/n, _data_through null,
        _generated_at present, nothing cached (KPIs and the three reports).
  OZ-18 partial keeps a data-through; genuine zeros with every read succeeding
        keep 0 and a data-through.
  OZ-19 a cache hit returns the cached timestamps; MetricSet.meta rules.
  OZ-20 (N-417-01) subscription-health: failed webhook counts null and named,
        coverage 10/12; all twelve failed → 0/12 and data-through null.
Frontend (Jest): AdminKpiCards.unavailable.test.jsx (4: complete coverage,
  unknown data-through, partial, genuine zero), AdminReports.unavailable.test.jsx
  (2: per-card freshness with distinct timestamps and complete coverage; an
  all-failed card with an unknown data-through),
  AdminIntegrations.observed.test.jsx (1: pills, observed, null vs zero
  counters), AdminIntegrationDrawer.counts.test.jsx (2), AdminSubscriptionHealth.
  unavailable.test.jsx (2).
Regression: test_admin_portal_*.py, test_equinesync_admin_console.py,
  guards; the whole frontend suite; the CI-mode build.

Follow-up (Founder, 15 Oct 2026, with D-20): subscription-health freshness.
  AdminSubscriptionHealth renders admin-subscription-health-freshness on every
  result: "Coverage x/y · data through …" from the response's _coverage and
  _data_through, "unknown (no valid observation)" when _data_through is null;
  the partial notice is unchanged. No backend change: the route already returns
  the meta keys (N-417-01). Cases (AdminSubscriptionHealth.unavailable.test.jsx,
  5): SH-3 complete 12/12 with the response timestamp and no "unknown"; SH-4
  partial 10/12 with the surviving reads' timestamp; SH-5 all twelve failed →
  0/12, "unknown", and not the attempt time (_generated_at).

Data change: none. Rollback: revert the commit.
Authority: build/review under the standing build assignment; merge per the
  Founder's auto-merge instruction after Codex review and GitHub approval.
```
