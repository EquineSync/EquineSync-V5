# P01-G build record: unavailable is not zero; configured is not observed (ADM-009)

Builder: Claude Code. Reviewer: Codex. Technical review is not Founder acceptance. Built 15 Oct 2026 on a branch from `main` `353c200` under `PACKET_P01-G_ADM-009.md` and the Founder's instruction of 15 Oct. Corrected the same day for Codex REWORK R-417-01..04 and N-417-01 at `6af0294` (section "Codex R-417 corrections" below).

## The defects (APG-00 S6, S8)

| Surface | Before | After |
|---|---|---|
| `GET /admin/portal/kpis` | a failed read became 0; only `_partial` said anything; the partial result was cached for 30 s | the metric is `null`, named in `_unavailable`, counted in `_coverage`; `_data_through` and `_generated_at` set; a partial result is not cached |
| `GET /admin/portal/reports/{usage,subscriptions,facilities}` | failed counts became 0, failed distributions became `{}` | `null`, named, counted; a failed distribution is `null` |
| `GET /admin/portal/integrations[/{slug}]` | "healthy" from configuration (Stripe key + a stale count defaulting to 0 on failure; Resend key; Webhooks `configured: True` hard-coded; Jobs flag defaulting to true); a failed slug dropped from the list | `configured` and `observed` are separate fields; `status_label` from four facts (`health_label`): `not_configured` / `disabled`, `unavailable` (observation query failed), `attention`, `configured_unobserved` (nothing observed), `healthy` only with all four right; Webhooks `configured` from `STRIPE_WEBHOOK_SECRET`; a failed slug listed as `unavailable` with `configured: null` |
| Cards | 0 and "Healthy" | "unavailable" (marked `data-unavailable`), a partial notice with names, coverage and data-through; an Observed row with the last valid observation; "Configured, unobserved" and "Unavailable" pills |

Response keys that existed before are unchanged; the meta keys and `observed` are added. The CSV export is unchanged.

## Change set

| File | Change |
|---|---|
| `backend/routes/admin_portal/_observations.py` (new) | `MetricSet`, `health_label`, `observation`, label constants |
| `backend/routes/admin_portal/dashboard.py` | `_compute_kpis` through `MetricSet`; `_v` returns `None`; MRR as a named metric; partial results not cached |
| `backend/routes/admin_portal/reports.py` | the three routes through `MetricSet`; `_safe` kept for the export only |
| `backend/routes/admin_portal/integrations.py` | `_integration_status` rewritten per slug; list route lists a failed slug as unavailable |
| `frontend/src/pages/admin/AdminKpiCards.jsx` | "unavailable" values, partial notice, data-through |
| `frontend/src/pages/admin/AdminReports.jsx` | `Stat` unavailable, `Dist` (null distribution), per-card `PartialNotice` |
| `frontend/src/pages/admin/AdminIntegrations.jsx`, `AdminIntegrationDrawer.jsx` | two new tones, Observed row, "unknown" for a null `configured` |

## Acceptance cases → tests

Backend (`backend/tests/test_admin_portal_observed_vs_zero_p01g.py`, the real admin-portal router over a fake database whose named reads can be made to fail): OZ-1..OZ-20 (OZ-15..OZ-20 added for R-417 / N-417-01), **29 passed**. Frontend (Jest, CI command): `AdminKpiCards.unavailable.test.jsx` 4, `AdminReports.unavailable.test.jsx` 2, `AdminIntegrations.observed.test.jsx` 1, `AdminIntegrationDrawer.counts.test.jsx` 2, `AdminSubscriptionHealth.unavailable.test.jsx` 2, **11 passed**.

| Case | Result |
|---|---|
| OZ-1 all KPI reads succeed: `_partial` false, coverage 11/11 | PASS |
| OZ-2 a failed count → `null`, named, coverage 9/11, unaffected metrics kept, no 0 | PASS |
| OZ-3 a failed MRR aggregation → `mrr_cents` null, named | PASS |
| OZ-4 a partial result is not cached; a recovered read reappears; a full result is cached | PASS |
| OZ-5 usage: failed audit counts → null, coverage 4/6 | PASS |
| OZ-6 subscriptions: failed distributions → null (not `{}`), coverage 2/4 | PASS |
| OZ-7 facilities: failed totals → null, coverage 3/5 | PASS |
| OZ-8 stripe configured + failed observation → `unavailable` | PASS |
| OZ-9 stripe configured + nothing observed → `configured_unobserved` | PASS |
| OZ-10 stripe healthy needs an observation; a retryable event → `attention` | PASS |
| OZ-11 stripe not configured → `not_configured` | PASS |
| OZ-12 webhooks `configured` from the signing secret; failed count → `unavailable`; resend and jobs `configured_unobserved`; jobs `disabled` | PASS |
| OZ-13 a slug whose computation fails is listed as `unavailable`, not dropped | PASS |
| OZ-14 `health_label` truth table (8) + jobs `disabled` | PASS |
| OZ-15 (R-417-01) a billing event finalized by the handler's own `_finalize(STATUS_OK)` is a valid observation for stripe and webhooks; `last_processed_at` = its `processed_at`; a `"processed"` row is not counted | PASS |
| OZ-16 retry statuses are the producer's `REPLAY_STATUSES`; `STATUS_OK == "ok"` | PASS |
| OZ-17 (R-417-03) every read failed: coverage 0/n, `_data_through` null, `_generated_at` set, nothing cached (KPIs, usage, subscriptions, facilities) | PASS |
| OZ-18 a partial result keeps its data-through; genuine zeros with every read succeeding keep 0 and a data-through | PASS |
| OZ-19 a cache hit returns the cached observation's timestamps; `MetricSet.meta` rules | PASS |
| OZ-20 (N-417-01) subscription-health: failed webhook counts null and named, coverage 10/12; all twelve failed → 0/12, data-through null | PASS |
| KPI cards: full result; null metric reads unavailable with the notice (names, coverage, "Unavailable is not zero"); a genuine 0 is 0 | PASS |
| Reports: null stats and a null distribution read unavailable; per-card notice | PASS |
| Integrations: `unavailable` and `configured_unobserved` pills, Observed row, "unknown" configured | PASS |

## Regression

| Suite | Result |
|---|---|
| `test_admin_portal_*.py`, the P01-G file, `test_equinesync_admin_console.py`, guards, role isolation (`-m "not live"`) | 140 passed (133 before R-417) |
| whole frontend component suite (`CI=true npm test -- --watchAll=false --ci`) | 76 suites, 295 tests passed (74 / 289 before R-417) |
| flake8 `--extend-ignore=E501` on the four backend files | no findings beyond those already on `main` (`_observations.py` clean) |
| `CI=true craco build` (lint warnings are errors) | compiled, rc 0; third-party source-map notices only, none for `src/` (re-run after R-417) |
| Browser preview of this branch's build (`serve -s`, no API reachable; the portal's calls answered by an in-page XHR stub after a stubbed sign-in) | dashboard: `horses` and `mrr` values read "unavailable" (marked `data-unavailable`), `users` 12, notice "Partial data: 3 of 11 metrics unavailable (horses_new_7d, horses_total, mrr_cents). Coverage 8/11; data through …. Unavailable is not zero."; integrations: pills Unavailable / Configured, unobserved / Healthy / Configured, unobserved, Observed rows "unavailable (last_successful_event_at, stale_count, recent_summaries)", "none recorded", "last valid …". Screenshots `P01-G_PREVIEW_KPI_PARTIAL_2026-10-15.jpg`, `P01-G_PREVIEW_INTEGRATIONS_2026-10-15.jpg` |

**Mutation check** (files restored and `cmp`-verified): KPI failed metric → 0 (old behaviour): 2 fail; configured ⇒ healthy (old rule): 6 fail; partial results cached: 1 fails; report distribution failure → `{}`: 1 fails. After R-417: readers select `"processed"` instead of the producer's `STATUS_OK` (the 6af0294 defect): 2 fail (OZ-15, OZ-16); `_data_through` defaulted to the attempt time on all-failure (the 6af0294 defect): 3 fail (OZ-17 ×2, OZ-20).

## Codex R-417 corrections (REWORK at `6af0294`, pack `reviews/codex_pr417_rework_6af0294_2026-10-15/`)

| Finding | Correction |
|---|---|
| R-417-01 readers selected `processing_status="processed"`, a value the webhook handler never writes | `integrations.py` imports `STATUS_OK` and `REPLAY_STATUSES` from `routes/subscriptions_webhook_handlers.py` and selects `{"processing_status": STATUS_OK}` sorted by the handler's `processed_at`; `observed.last_valid_observation_at` and the new `last_processed_at` are that `processed_at`, with Stripe's `event_created_at` kept as `last_successful_event_at`; the stale count uses `REPLAY_STATUSES`. OZ-15 builds its fixture through the handler's own `_finalize`. |
| R-417-02 null counters rendered as blank cells | `AdminIntegrations.jsx` and `AdminIntegrationDrawer.jsx` render a null / undefined stale, retry or pending-email count as "unavailable" (`data-unavailable`) through a shared `Count`; a numeric 0 stays 0; no numeric fallback. Tests on both surfaces for null versus zero. |
| R-417-03 `_data_through` defaulted to the generation time when every read failed | `MetricSet.meta()` keeps `_generated_at` (the attempt) apart from `_data_through`, which is null when `observed == 0` and otherwise the caller's `data_through` or the generation time of the surviving reads; a cache hit returns the cached observation's timestamps. OZ-17/18/19. |
| R-417-04 reports never rendered data-through; complete results dropped coverage | `AdminKpiCards.jsx` renders an `admin-kpi-freshness` line (coverage and data-through, "unknown (no valid observation)" for null) on every result; `AdminReports.jsx` renders a `Freshness` line per card from that card's own response; no client-side "now". Tests for distinct per-card timestamps, complete and partial coverage, and the unknown state. |
| N-417-01 `/admin/portal/subscription-health` still turned failed reads into zeros | its twelve counts go through `MetricSet` (names `status.*`, `provider.*`, `webhook.*`); a failed count is null and named; meta keys added; `AdminSubscriptionHealth.jsx` shows "unavailable" per null count and a partial notice. OZ-20 and two Jest cases. |
| N-417-01 jobs flag | recorded in the packet and the Limits below: `SCHEDULER_ENABLED` is a stated intent; `core/lifespan.py` consults each loop's own `DISABLE_*` variable. |
| Minor records note | `HANDOFF.md` remaining-packets list now names P01-H (D-02). |

## Limits

- Counts still include every row (staff, seeds, tombstones; E-07-1): population exclusion is D-01c, not this packet. MRR is still a plain sum of `amount_cents` (ADM-008 / D-06).
- "Observed" for Resend and Jobs cannot be more than "nothing recorded here" until a delivery record or a job heartbeat exists (later packets); until then they are never "healthy".
- `_data_through` for counts is the generation time of the surviving reads (a count has no later observation to report); it is null when no read succeeded, and `_generated_at` always records the attempt (R-417-03).
- At acceptance (D-20) `AdminSubscriptionHealth` showed coverage only in its partial notice and never rendered `_data_through` (N-417-D01); the follow-up below adds its freshness line, so every KPI, report and subscription-health card states its own coverage and data-through.
- `configured` for Jobs reflects `SCHEDULER_ENABLED` only; the lifespan loops consult their own `DISABLE_*` variables, so the flag does not establish effective loop configuration or operation (N-417-01). Real job observation is deferred.
- The pulse route (F-06-15) is untouched.
- No staging run; the browser preview used stubbed responses.

## Codex delta approval and rebase (15 Oct 2026)

| Item | Value |
|---|---|
| Codex | **APPROVED the correction content at `55df7aa`** (R-417-01..04 resolved; N-417-01 false-zero correction verified). Pack: `reviews/codex_pr417_delta_approval_55df7aa_2026-10-15/` (38/38). Non-blocking N-417-D01 (subscription-health freshness limit, recorded above) and N-417-D02 (packet heading 22 → 29, corrected) |
| #416 | merged as `3d7b235` (sole parent `353c200`; `git diff 6c65ce6 3d7b235` empty). Pack: `reviews/codex_pr416_approval_6c65ce6_2026-10-15/`; N-416-01 applied (the redundant `codex_pr415_approval_8c3d40d_2026-10-15/jest_summary.json` guard entry removed; `artifact_and_r41502_review.json` kept) |
| Rebase | `6af0294` → `88e4499`, `55df7aa` → `fd7d9d1` on `3d7b235`; both conflicts in `HANDOFF.md` line 5 and the next-actions list only; `git diff 353c200 55df7aa` and `git diff 3d7b235 fd7d9d1` identical outside `HANDOFF.md` (one `index` line differs for the backlog, whose base changed in #416) |
| Approval carry | none: the rebased head needs Codex's final-head review before auto-merge is armed |

## Review, merge and acceptance (15 Oct 2026)

| Item | Value |
|---|---|
| Codex | final-head **APPROVED at `6b6a0fc`** (new approval of the rebased head; N-416-01, N-417-D01/D02 resolved). Pack: `reviews/codex_pr417_final_head_approval_6b6a0fc_2026-10-15/` |
| Merge | squash auto-merge pinned to `6b6a0fc`, armed after that approval on the Founder's existing GitHub approval (11:40:34Z); merged as `bb832a3` at 11:50:11Z, sole parent `3d7b235`, `git diff 6b6a0fc bb832a3` empty, tree `84d67d8f` on both |
| Founder | "Founder accepts P01-G at 6b6a0fc, merged as bb832a3, within the reviewed scope and documented limitations" (15 Oct 2026), recorded as D-20. ADM-009 stays in progress for the follow-up below |
| Not implied | ADM-009 completion, APG-01 closure, staging verification, policy decisions (D-01c / D-03 / D-06), production authorization |

## Follow-up: subscription-health freshness (Founder, 15 Oct 2026, with D-20)

`frontend/src/pages/admin/AdminSubscriptionHealth.jsx` renders `admin-subscription-health-freshness` on every result: "Coverage x/y · data through …" from the response's `_coverage` and `_data_through`, "unknown (no valid observation)" when `_data_through` is null; the partial notice is unchanged; no client-side clock. No backend change: the route has returned the meta keys since N-417-01.

| Case (`AdminSubscriptionHealth.unavailable.test.jsx`) | Result |
|---|---|
| SH-1 null webhook counts read unavailable, zeros stay zero, notice names the gap (from #417) | PASS |
| SH-2 complete result shows no notice (from #417) | PASS |
| SH-3 complete 12/12: full coverage, the response's timestamp, no "unknown" | PASS |
| SH-4 partial 10/12: coverage and the surviving reads' timestamp; notice still states coverage | PASS |
| SH-5 all twelve failed: 0/12, "unknown (no valid observation)", not the `_generated_at` time | PASS |

## Follow-up review, merge and acceptance (15 Oct 2026)

| Item | Value |
|---|---|
| Codex | **APPROVED at `13c874c`** (#418; N-417-D01 closed in the reviewed source). Pack: `reviews/codex_pr418_approval_13c874c_2026-10-15/`. Non-blocking N-418-01 (backlog acceptance field made explicit) and N-418-02 (this record's closing paragraph scoped) applied with D-21 |
| Merge | squash auto-merge pinned to `13c874c`, armed after Codex's approval; the Founder approved on GitHub at 14:08:06Z; merged as `fe19253` at 14:10:44Z (re-armed once to nudge a slow trigger), sole parent `bb832a3`, `git diff 13c874c fe19253` empty, tree `2dccb759` on both |
| Founder | "Once #418 merges and you verify its tree matches 13c874c, Founder accepts the P01-G subscription-health follow-up within the reviewed scope and documented local-test limitations. Mark ADM-009 complete within that scope." (15 Oct 2026), recorded as D-21 after the condition was met |

## Not implied

D-20 (the original P01-G scope) and D-21 (the follow-up; ADM-009 complete within the reviewed scope) are recorded above. Not implied: APG-01 closure; the separately deferred work (a Jobs heartbeat and delivery evidence (Resend and Jobs stay `configured_unobserved`; `SCHEDULER_ENABLED` is stated intent), population exclusion from counts (D-01c), MRR normalisation (ADM-008 / D-06), the pulse route and the CSV export); resolution of policy decisions (D-01c / D-03 / D-06); staging verification; production authorization.
