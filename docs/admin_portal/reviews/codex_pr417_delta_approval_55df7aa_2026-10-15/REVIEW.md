# Codex delta review — PR #417 at 55df7aa

**Verdict: APPROVED for the correction content at `55df7aaae07fbadb73a48d8cccdeb724f1c26cf9`.** R-417-01 through R-417-04 are resolved. No blocking findings remain in this delta. The subscription-health false-zero fallback in N-417-01 is also corrected; the Jobs configuration limitation is recorded.

**Keep auto-merge off.** The agreed sequence still applies: review and merge #416 first, then rebase #417, reconcile the shared records and return the new head for Codex review before arming anything. This approval does not carry to that future head and does not review or approve #416.

Technical review only: no Founder acceptance of P01-G, ADM-009 completion, APG-01 closure, D-03 decision, staging verification, provider verification or production authorization.

## Identity and scope

| Item | Verified value |
|---|---|
| PR | https://github.com/rianray2012-coder/EquineSync-V5/pull/417 |
| Reviewed head | `55df7aaae07fbadb73a48d8cccdeb724f1c26cf9` |
| Base | `353c20005d5664adb0d462a5310ad194e2ce3951` |
| Earlier reviewed head | `6af0294ba1f31c49629b1347c0404abae04a4937` |
| Delta | 18 authored files plus 34 files in the archived review pack; 52 total |
| Checkout | `/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00`; clean before and after review |
| GitHub | Head matches; PR open; auto-merge null; required review pending; reported checks successful at final read |
| #416 coordination reference | Open at `6c65ce6216026c1bbc3793a38497c1cae91d0cba`, same base, no merge commit, auto-merge null |

Reviewed the full correction diff, the affected existing functions and consumers, tests, maintained records and stored evidence. No repository source or Git state was changed. No GitHub approval/comment/merge action was taken.

## Findings disposition

| Finding | Disposition and independent evidence |
|---|---|
| **R-417-01: producer success status** | **Resolved.** Both Stripe and Webhooks import the producer's `STATUS_OK` and `REPLAY_STATUSES`. Last-success queries select `ok` and sort by handler `processed_at`. `observed.last_valid_observation_at` and `last_processed_at` report completion time; `last_successful_event_at` retains the separately documented Stripe event-created time. Tests call the actual `_finalize`, and independent probes exercised reversed event-created/completion ordering, all eight producer statuses and read failures. Genuine `ok` rows yield healthy; a fabricated `processed` row is not counted as a success. Sources: `backend/routes/admin_portal/integrations.py:100,123-145,175-201`. |
| **R-417-02: blank integration counters** | **Resolved for the API's nullable-count contract.** List stale/pending counters and drawer stale/retry/pending counters render explicit `unavailable` for null; genuine zeros remain `0`. Browser checks exercised list, Stripe drawer, Resend drawer and a refresh from failure to valid zeros. Sources: `frontend/src/pages/admin/AdminIntegrations.jsx:53-59,133-142`; `AdminIntegrationDrawer.jsx:20-26,123-138`. |
| **R-417-03: invented freshness after total failure** | **Resolved.** `MetricSet.meta()` returns null data-through when observed count is zero while retaining generation/attempt time. Partial results describe surviving successful reads. Independent probes covered all-failed and genuine-empty results for KPIs, three report endpoints and subscription health. Cache checks confirmed original timestamps on valid hits, an expired failure is exposed rather than hidden by old data, a partial result does not replace the good cache, and recovery recomputes. Source: `backend/routes/admin_portal/_observations.py:70-90`. |
| **R-417-04: report freshness/complete coverage missing** | **Resolved for the original KPI/report surfaces.** KPI metadata is always rendered; each of the three report cards renders its own coverage and data-through for complete or partial responses. Null freshness says `unknown (no valid observation)`; it is not replaced by the client clock. Jest pins distinct card timestamps. Browser checks verified all-failed unknown states and complete zero responses with coverage. Sources: `AdminKpiCards.jsx:174-176`; `AdminReports.jsx:64-79,267,284,305`. |
| **N-417-01: inherited subscription-health zero fallback and Jobs limitation** | **False-zero correction verified.** All twelve subscription-health reads now use `MetricSet`; failures produce named nulls, accurate coverage and null data-through on total failure. Every displayed failed count says unavailable, with a partial notice. Independent probes include subscription-only, individual-provider and total failure. Jobs text now explicitly describes `SCHEDULER_ENABLED` as stated intent, while loops use their own `DISABLE_*` flags. No heartbeat or effective-worker-state verification is claimed. See the remaining UI limitation below. |

## Non-blocking notes for the next substantive records touch

**N-417-D01 — bound the “every card” statement.** The ADM-009 backlog wording and packet status say freshness/coverage is on every card. The implemented guarantee is currently KPI and report cards. `AdminSubscriptionHealth.jsx:73-83` shows coverage only in the partial notice and never renders its new `_data_through`; the complete card shows neither. The packet's detailed subscription-health scope correctly promises null rendering and a partial notice. Keep that precise limit in the records; do not treat technical approval as proof that all ADM-009 freshness presentation is complete. Track or resolve the remaining presentation scope before any broader completion claim. This is not a reopening of the original KPI/report finding, and does not require an isolated follow-up commit.

**N-417-D02 — stale acceptance-case count.** `PACKET_P01-G_ADM-009.md:89` still says 22 backend cases; the maintained results and actual suite contain 29. Change that heading to 29 with the next substantive records update. No pack-only or count-only commit is needed.

The existing undefined-field guards still omit counters absent from a slug's schema; failure responses in this contract use explicit null. This does not undermine the verified nullable-count correction.

## Independent validation

| Check | Result and limits |
|---|---|
| Backend focused/regression suites | **140 passed, 315 deselected, 4 warnings**. Includes 29 P01-G cases, portal tests, admin-console guards, service-register checks and platform-role isolation. `-m 'not live'`. This is local test evidence, not a live API result. |
| Whole frontend suite | **76 suites / 295 tests passed**, zero failed or pending. Existing dependencies; no installation. |
| Production frontend build | **PASS**, CI mode. Existing Node deprecation and bundle-size advisories remain; no build failure. |
| Independent real-router backend probe | **31 cases passed**, synthetic in-memory data, actual finalizer/producer constants, socket connections blocked. Covers timestamp ordering, statuses, failure isolation, all-failed endpoints and cache recovery. |
| Additional exact-source integration probe | **12 cases passed**, actual finalizer over fake storage; no app boot or network. Includes success, empty ledger, failed count, retry attention, invalid `processed` fixture and Jobs intent/effective-condition distinction. |
| Additional exact-source metric probe | **10 endpoint cases passed**, all-failed versus genuine-empty across five surfaces, plus cache transitions. Count failures and deferred aggregation failures are simulated. |
| Rendered browser scenarios | **4 passed**, actual production frontend/router/AuthContext with intercepted synthetic responses. Desktop 1440×1000 and mobile 390×844. No page or console errors; no mobile horizontal overflow. |
| Archived earlier review pack | **33/33 checksums pass** from stored Git blobs. Stored REVIEW.md matches the originally delivered Markdown. Original ZIP bytes were not compared because the local ZIP is dataless. |
| Authored-file whitespace check | **PASS** with `core.whitespace=cr-at-eol`; archived review files excluded so their original log bytes stay intact. |
| Source identity after checks | Head unchanged and checkout clean. |

The backend runner uses a sanitized synthetic test environment, disables background/provider activity and removes its isolated local MongoDB database. Many route cases intentionally use fakes; the presence of local MongoDB is not a claim that every case exercised a real server. Builder mutation-check claims were not independently rerun during this delta review.

## Rendered QA

Flow: admin dashboard/reports/integrations receive a failed read → show unavailable values and unknown freshness → refresh/reload with valid zero results → show zeros and response-derived metadata. Drawer open/close and refresh controls were exercised.

Environment: `http://127.0.0.1:4315`, production frontend archived from the exact reviewed head. Browser plugin not available; installed Playwright was used under the frontend-testing-debugging skill's fallback. API calls were intercepted, external requests were blocked/fulfilled locally, and no real backend, credentials, staging or provider service was used. Most fixtures are captured outputs of the independent offline backend probes; the Resend null counter fixture is explicitly synthetic.

| Required browser check | Result |
|---|---|
| Page identity and meaningful content | PASS: expected admin URLs, title and layout |
| Framework overlay | PASS: absent |
| Console/page health | PASS: zero captured errors |
| Interaction loop | PASS: drawer open/close, refresh from failed counters to zero, report refresh and dashboard reload |
| Screenshot evidence | PASS: corrected drawer counters, unknown report/dashboard state, complete report freshness and mobile KPI unknown state captured; drawer, complete report and mobile screenshots visually inspected |
| Responsive check | PASS: mobile KPI state readable, no horizontal overflow at 390×844 |

Screenshots are included in the ZIP. They establish rendered behavior with synthetic responses, not a live deployment or provider-health result. Other browsers, live authentication and provider outcomes were not exercised. For future UI work, the Browser plugin would provide the in-app browser validation workflow; it is not required for this review's result.

## Merge and acceptance boundary

1. Complete #416's own review/approval/merge sequence first. This report does not confer approval on #416.
2. Rebase #417 on the resulting main. Preserve #416's D-19 records and P01-C state while retaining P01-G's own status; reconcile HANDOFF.md and the backlog.
3. Return the full rebased head and delta for Codex review. Do not carry this approval forward automatically or arm auto-merge before that review.
4. Store this review pack with the next substantive records touch. No pack-only commit is requested.
5. Record Founder acceptance separately if and when the Founder gives it. ADM-009 and APG-01 are not completed by this technical verdict.

Local ledger observations are not current live provider availability; no persistent last-good metric history was added. The documented pulse, CSV, MRR normalization, population-exclusion and heartbeat/delivery-evidence limits remain.

## Screenshots

![Synthetic local validation: integration drawer unavailable](/Users/rianray/Documents/Codex/2026-10-13/hel/outputs/PR417_Delta_55df7aa_Evidence/integration_drawer_unavailable.png)

![Synthetic local validation: reports unavailable unknown](/Users/rianray/Documents/Codex/2026-10-13/hel/outputs/PR417_Delta_55df7aa_Evidence/reports_unavailable_unknown.png)

![Synthetic local validation: reports complete freshness](/Users/rianray/Documents/Codex/2026-10-13/hel/outputs/PR417_Delta_55df7aa_Evidence/reports_complete_freshness.png)

![Synthetic local validation: dashboard unavailable unknown](/Users/rianray/Documents/Codex/2026-10-13/hel/outputs/PR417_Delta_55df7aa_Evidence/dashboard_unavailable_unknown.png)

![Synthetic local validation: mobile kpi unavailable unknown](/Users/rianray/Documents/Codex/2026-10-13/hel/outputs/PR417_Delta_55df7aa_Evidence/mobile_kpi_unavailable_unknown.png)

