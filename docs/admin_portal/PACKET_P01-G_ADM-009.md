# Build packet P01-G: unavailable is not zero; configured is not observed (ADM-009, findings S6 / S8 / E-07-1 first part)

```text
Gate: APG-01 / review checklists RV-02, RV-B, RV-D, RV-H, RV-I, RV-04, RV-05, RV-07, RV-08
Task: ADM-009 Replace false zeros and configuration-derived health
Owner: Claude Code builds; Codex reviews. Accountable: Founder.
Status: BUILT 15 Oct 2026 on the Founder's instruction of 15 Oct ("proceed with
  P01-G / ADM-009 on a fresh branch from current main under its existing
  packet. Keep auto-merge off until Codex reviews the resulting head"); in
  Codex technical review. Packet row: APG-00_FIXTURES.md §3 (P01-G, medium /
  medium).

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
      _coverage {observed, expected}, _data_through, _generated_at.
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
      stripe:   configured = key; observed from billing_events (last processed
                event, retryable count, recent summaries); label per rule.
      webhooks: configured = STRIPE_WEBHOOK_SECRET present (no longer hard-
                coded); observed from billing_events; label per rule.
      resend:   configured = key; no delivery record is kept here, so the
                label is configured_unobserved, never healthy.
      jobs:     configured = SCHEDULER_ENABLED; no job heartbeat is recorded,
                so configured_unobserved, never healthy (heartbeat: later).
      A slug whose status computation fails is listed as unavailable with
      configured null, not dropped. Failed counts are null, not 0.
  Frontend: AdminKpiCards shows "unavailable" (marked data-unavailable) for a
      null metric and a partial notice with the names, coverage and data-
      through; AdminReports shows "unavailable" per stat, "unavailable" for a
      null distribution, and a per-card partial notice; AdminIntegrations and
      the drawer render the two new labels and an "Observed" row (last valid
      observation or unavailable), and "unknown" for a null `configured`.
  Out of scope: population exclusion of staff/seed/tombstone rows from the
      counts (E-07-1 counts, D-01c) and MRR normalisation (S6 second half,
      ADM-008 / D-06); the pulse route (F-06-15); a job heartbeat.

Acceptance cases (backend/tests/test_admin_portal_observed_vs_zero_p01g.py, 22):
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
Frontend (Jest): AdminKpiCards.unavailable.test.jsx (3), AdminReports.
  unavailable.test.jsx (1), AdminIntegrations.observed.test.jsx (1).
Regression: test_admin_portal_*.py, test_equinesync_admin_console.py,
  guards; the whole frontend suite; the CI-mode build.

Data change: none. Rollback: revert the commit.
Authority: build/review under the standing build assignment; merge per the
  Founder's auto-merge instruction after Codex review and GitHub approval.
```
