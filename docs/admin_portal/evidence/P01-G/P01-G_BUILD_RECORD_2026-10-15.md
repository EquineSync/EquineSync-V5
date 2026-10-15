# P01-G build record: unavailable is not zero; configured is not observed (ADM-009)

Builder: Claude Code. Reviewer: Codex. Technical review is not Founder acceptance. Built 15 Oct 2026 on a branch from `main` `353c200` under `PACKET_P01-G_ADM-009.md` and the Founder's instruction of 15 Oct.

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

Backend (`backend/tests/test_admin_portal_observed_vs_zero_p01g.py`, the real admin-portal router over a fake database whose named reads can be made to fail): OZ-1..OZ-14b, **22 passed**. Frontend (Jest, CI command): `AdminKpiCards.unavailable.test.jsx` 3, `AdminReports.unavailable.test.jsx` 1, `AdminIntegrations.observed.test.jsx` 1, **5 passed**.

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
| KPI cards: full result; null metric reads unavailable with the notice (names, coverage, "Unavailable is not zero"); a genuine 0 is 0 | PASS |
| Reports: null stats and a null distribution read unavailable; per-card notice | PASS |
| Integrations: `unavailable` and `configured_unobserved` pills, Observed row, "unknown" configured | PASS |

## Regression

| Suite | Result |
|---|---|
| `test_admin_portal_*.py`, the P01-G file, `test_equinesync_admin_console.py`, guards, role isolation (`-m "not live"`) | 133 passed |
| whole frontend component suite (`CI=true npm test -- --watchAll=false --ci`) | 74 suites, 289 tests passed |
| flake8 `--extend-ignore=E501` on the four backend files | no findings beyond those already on `main` (`_observations.py` clean) |
| `CI=true craco build` (lint warnings are errors) | compiled, rc 0; 133 third-party source-map notices, none for `src/` |
| Browser preview of this branch's build (`serve -s`, no API reachable; the portal's calls answered by an in-page XHR stub after a stubbed sign-in) | dashboard: `horses` and `mrr` values read "unavailable" (marked `data-unavailable`), `users` 12, notice "Partial data: 3 of 11 metrics unavailable (horses_new_7d, horses_total, mrr_cents). Coverage 8/11; data through …. Unavailable is not zero."; integrations: pills Unavailable / Configured, unobserved / Healthy / Configured, unobserved, Observed rows "unavailable (last_successful_event_at, stale_count, recent_summaries)", "none recorded", "last valid …". Screenshots `P01-G_PREVIEW_KPI_PARTIAL_2026-10-15.jpg`, `P01-G_PREVIEW_INTEGRATIONS_2026-10-15.jpg` |

**Mutation check** (files restored and `cmp`-verified): KPI failed metric → 0 (old behaviour): 2 fail; configured ⇒ healthy (old rule): 6 fail; partial results cached: 1 fails; report distribution failure → `{}`: 1 fails.

## Limits

- Counts still include every row (staff, seeds, tombstones; E-07-1): population exclusion is D-01c, not this packet. MRR is still a plain sum of `amount_cents` (ADM-008 / D-06).
- "Observed" for Resend and Jobs cannot be more than "nothing recorded here" until a delivery record or a job heartbeat exists (later packets); until then they are never "healthy".
- `data_through` for counts is the generation time; a count has no later observation to report.
- The pulse route (F-06-15) is untouched.
- No staging run; the browser preview used stubbed responses.

## Not implied

Founder acceptance of P01-G, ADM-009 completion, APG-01 closure, D-01c / D-06 / D-03, staging verification, production promotion.
