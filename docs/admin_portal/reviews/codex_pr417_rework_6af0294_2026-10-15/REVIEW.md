# Codex technical review — PR #417 — REWORK

Reviewed 15 October 2026. PR: https://github.com/rianray2012-coder/EquineSync-V5/pull/417

- Reviewed head: `6af0294ba1f31c49629b1347c0404abae04a4937`
- Base: `353c20005d5664adb0d462a5310ad194e2ce3951`
- Packet: P01-G / ADM-009.
- Verdict: **REWORK — four P2 corrections below.** Keep auto-merge off and return the corrected exact head for delta review.

## R-417-01 — Use the billing-event producer's actual success status

Locations: `backend/routes/admin_portal/integrations.py:94` and `:168`; success gate at `:132` and `:189`. Producer: `backend/routes/subscriptions_webhook_handlers.py:40` and `:355`. New success fixture: `backend/tests/test_admin_portal_observed_vs_zero_p01g.py:285`.

Both last-success queries select `processing_status="processed"`, but the subscription webhook handler records successful completion as `STATUS_OK`, whose value is `"ok"`. The new `has_observation=last_ok is not None` gate therefore labels real successful events `configured_unobserved` and loses their last-success timestamp. OZ-10 supplies `"processed"` rows, so it passes against a success state that the actual producer does not write.

**Independent reproduction:** the actual `_finalize(..., STATUS_OK)` function, extracted without application boot and run against an in-memory collection, produced an `ok` row. Both current readers returned `configured_unobserved` and null last-success timestamps. Changing only that synthetic row's status to `processed` made both return `healthy`. The browser displayed the same contradiction: recent processing contained `ok`, while the integration said unobserved. See `integration_probes.py/json` and `browser_probe.json`.

**Correction:** use the producer's defined success contract for both Stripe and webhooks, and document which producer timestamp is being reported. Build a regression fixture through the producer or its authoritative constants. Keep genuine-empty, failed-read, retry/attention and not-configured cases distinct. No live provider call is required.

## R-417-02 — Render newly nullable integration counts explicitly

Locations: `frontend/src/pages/admin/AdminIntegrations.jsx:125-135` and `AdminIntegrationDrawer.jsx:115-131`.

The backend now correctly returns null when stale/retry or pending-email counts cannot be read. These components still interpolate the values directly. React renders null as nothing, so the label is followed by a blank cell. The drawer's retry count does the same. An overall unavailable badge does not tell the user whether each blank counter means zero, absent data or failure.

**Reproduction:** the production frontend received the exact Stripe failed-count response captured by the independent backend probe. Both the list's stale count and the drawer's stale/retry counts were empty strings. A matching synthetic Resend failure also rendered an empty pending-email count. After refresh with genuine zero, the UI correctly showed `0`. Screenshots and DOM readings are in the browser receipt; a separate exact-component render probe agrees.

**Correction:** use an explicit unavailable presentation for null/undefined numeric metrics in both list and detail, preserving numeric zero. Add tests for both surfaces and for null versus zero, including pending-email and retry fields. Do not restore numeric fallbacks to make the cells nonblank.

## R-417-03 — Do not invent a data-through timestamp when no read succeeded

Location: `backend/routes/admin_portal/_observations.py:66-74`, especially `:73`.

`MetricSet.meta()` defaults `_data_through` to the current generation time even when every query failed. The independent all-failure probes returned coverage 0/11 (KPIs), 0/6 (usage), 0/4 (subscriptions) and 0/5 (facilities), each with a fresh `_data_through == _generated_at`. The dashboard then showed “Coverage 0/11; data through [current time]” alongside eight unavailable values. No successful data observation supports that freshness claim.

**Correction:** keep generation/attempt time separate. If nothing succeeded and no supported prior observation is available, return null/unknown data-through; only return a last-valid timestamp when it actually exists. A persistent history system is not required for this correction. Document the timestamp semantics and test all-failed, some-succeeded and genuinely empty-but-successful results. Keep cache-hit timestamps tied to the cached observation. See `metric_failure_probe.py/json`, `browser_probe.json`, and `dashboard_all_reads_failed.png`.

## R-417-04 — Display report freshness and complete coverage

Locations: `frontend/src/pages/admin/AdminReports.jsx:64-78` and its three report cards; complete KPI footer in `AdminKpiCards.jsx`.

The ADM-009 acceptance text requires card coverage and data-through information. Reports receive `_data_through` but never render it. Their only metadata component returns null for a complete result, so even coverage disappears when all reads succeed. The KPI section displays complete-result data-through but likewise omits complete coverage.

**Reproduction:** partial report cards displayed coverage but no freshness; after refresh with complete genuine-zero responses they displayed neither. The supplied report test already includes `_data_through` but never asserts it. The browser and independent component-render probe confirm the omission.

**Correction:** show each report payload's own coverage and data-through/last-valid observation information for complete and partial results, plus an explicit unknown/no-valid-observation state for R-417-03. Show full KPI coverage consistently. Test distinct per-card timestamps, partial and complete coverage, and unknown timestamps. Use response observations, not a new client-side “now” value.

## Existing limits that must remain visible

**N-417-01 — Outstanding ADM-009 work:** the untouched `/admin/portal/subscription-health` path still converts all twelve failed reads into zeros without a partial/unavailable marker (`dashboard.py:233-238`, `:279-286`). The dashboard consumes that response and shows muted zero webhook-error counts. Independent failure and true-zero responses are identical except generation time. This is a pre-existing adjacent acceptance gap, not a regression introduced by the changed KPI code. Either include its bounded correction or explicitly retain it as outstanding ADM-009 work before claiming that task complete. The original P01-G row broadly covers failed dashboard queries; the new packet excludes CSV and pulse but does not name this remaining health panel. This review does not expand the packet to the explicitly excluded CSV or pulse routes.

**Existing jobs limit:** `SCHEDULER_ENABLED` is not the switch used by actual lifespan loops; those use individual `DISABLE_*` flags. The revised row is correctly no longer healthy from a flag, but its configured/enabled value still cannot establish effective worker configuration or operation. Preserve that limitation in records; real job observation is deferred. The isolated probe evaluates both opposite-flag combinations. This is inherited behavior, not a newly introduced job-control regression.

**Minor records note:** the new handoff's remaining-packets list omits P01-H while the D-02 → P01-H dependency remains immediately below. Reconcile it at the next substantive records touch; no standalone tidy-up commit is requested.

## Independent verification

| Check | Result |
|---|---|
| Exact source | Clean checkout at reviewed full head; 19 changed files |
| Backend portal/console/guards | **133 passed, 315 deselected**, 4 warnings, with `-m "not live"`; isolated local MongoDB configuration and primary synthetic database removed |
| Frontend | **74 suites / 289 tests passed**, no failed/skipped tests |
| Production frontend build | Passed, CI mode, localhost API URL, source maps disabled; existing dependencies, no installation |
| Integration probes | 12 offline cases using exact-source readers and producer finalization; producer mismatch reproduced; failure→unavailable/null and retry→attention cases behave as recorded |
| Metric probes | Four all-fail surfaces plus genuine-zero controls; old-full cache→hit→expired failure→recovery verified |
| Browser | Four desktop/mobile scenarios with real production frontend/router/AuthContext and synthetic API transport; screenshots inspected; zero page or console errors; mobile KPI section has no horizontal overflow |
| Component-render probe | Independently confirms blank counters and omitted report metadata; not browser/provider evidence |
| Evidence hashes | Both submitted screenshot checksums match |
| Whitespace | Authored delta clean with CRLF allowance; archived review paths excluded |
| Scope preserved | Access restrictions and mutation controls unchanged; ADM-009 in progress, Founder acceptance absent, APG-01 open |

Passing existing tests does not resolve the four findings: their fixtures/assertions miss the producer contract, new null rendering and freshness cases. Builder mutation counts were not independently rerun. Exact-function/AST probes retain the relevant source computations but stub routing/auth/audit and use in-memory data; they do not establish application boot, Mongo query integration, durable audit or provider success. The supplied backend suite does exercise the real router with fake collections.

## Merge coordination and authority

#416 was separately observed open at `6c65ce6216026c1bbc3793a38497c1cae91d0cba`, from the same base, with auto-merge off. It and #417 edit the handoff and different backlog rows. Prefer completing #416's separate review/merge first, then rebasing the corrected #417 onto that main and returning the rebased exact head. If the opposite order is used, the second PR still needs rebase reconciliation and review before arming. This review gives **no approval to #416** and does not arm or merge either PR.

No staging/provider/production action was performed. Synthetic browser API replies mostly reuse captured offline backend probe responses; the Resend null fixture is explicitly synthetic. Outside browser requests were intercepted, including web fonts, so screenshots use fallback fonts. The Browser plugin was unavailable; installed Playwright provided local rendered verification. Installing the Browser plugin would enable the preferred integrated UI-review path in future.

This technical review is not Founder acceptance of P01-G, ADM-009 completion, APG-01 closure, release authorization, or production verification. Source and Git state were not modified.

## Reproduction assets

`source_identity.json`, GitHub snapshots, `validation_summary.json`, and the specialist receipts carry identity/scope. `run_frontend_checks.py` expects an adjacent exact `git archive 6af0294 frontend` with existing node_modules linked in; it builds/tests outside the repository. `run_guards.py` records the backend commands and sanitized environment. `integration_probes.py` runs under the existing project Python environment; `metric_failure_probe.py` is an offline standard-library probe. Their recorded local checkout paths must point to the reviewed source when rerunning. `browser_probe.cjs` expects the adjacent production build and both probe JSON files, uses installed Playwright and localhost port 4315, intercepts external traffic, and writes screenshots/DOM receipts. Probe assertions describe this head's defects; they are not corrected-head acceptance tests.
