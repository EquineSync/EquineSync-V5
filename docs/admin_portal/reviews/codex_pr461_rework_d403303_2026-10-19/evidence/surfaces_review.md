# Independent surface/adaptor review — PR #461 at d403303

Scope: exact extracted tree `/tmp/equinesync-pr461-d403303/source`, compared with base `9d6f297`; admin billing overview/list/detail, portal KPI/report adapters, both changed frontend surfaces and their new tests. No live service calls, repository edits or approvals.

## Blocking finding recommended (P2)

**Render non-USD past-due amounts instead of silently omitting them.**

- `frontend/src/pages/admin/AdminKpiCards.jsx:66-68`
- `frontend/src/pages/AdminBillingDashboard.jsx:334-336`

D-06 requires currencies reported separately and past-due recurring value shown separately. Both adapters correctly return `currencies.<currency>.past_due`, but both user interfaces display only `.active.actual_cents`/`.active.actual_count` for non-USD currencies. With a fully evidenced, explicitly customer-classified EUR past-due subscription worth 12,345 cents per month, the shared contract returns EUR past_due actual 12,345 / count 1. The KPI displays `Past-due (separate): $0.00 actual (0)` and `Other currencies ... EUR active €0.00 (0)`; the billing dashboard likewise displays only EUR active 0.00. The EUR 123.45 / count 1 is nowhere in either overview disclosure. This drops a supported, policy-required bucket rather than merely choosing USD as the headline.

Expected correction: show every reported currency's active and past-due blocks, preserving actual versus estimate distinctions and excluding cross-currency sums. Add a non-USD past-due case (and mixed USD/EUR buckets) to both frontend regressions. Current tests carry EUR active > 0 but EUR past_due == 0 and cannot catch this.

Proof: `surfaces_currency_fixture.json` is produced by the exact core contract from one local in-memory row. `surfaces_currency_probe.cjs` extracts the actual KPI detail component, Babel-transforms JSX and server-renders it with React; it also executes the exact billing disclosure helpers. `surfaces_currency_probe.json` records the truthful summary and rendered text, with both `*_displays_eur_past_due` false. The billing money formatter is a minimal stub; the omitted EUR branch never uses it. This is a pure local rendering probe, not a browser or deployed-service observation.

## Core issues relayed for parent consolidation

- `derive_population` includes rows with no classification/marker as derived customer, contradicting D-01c's explicit missing-classification rule. Parent/core review owns this finding.
- The flat `population_unknown_value` map is rendered by both UIs as supplied. It is not omitted, but the core collapses active/past-due and actual/estimate distinctions, so the UI cannot recover them. Consolidate under the core finding rather than duplicate it as a surface bug.
- The contract's new 100,000 subscription read cap also affects the portal KPI which previously aggregated all active rows. Parent/core review owns completeness evaluation.

## Other checks

- The overview and KPI routes both delegate to the same core; there is no remaining application consumer of the removed `committed_monthly_cents` field in the searched backend/frontend source.
- The table's status/tier/search filters are confined to the paginated subscription table; the overview remains global as before. No new filter aggregation mismatch found.
- Portal query failures still reach MetricSet and produce null `mrr_cents`, null summary and an unavailable marker; billing overview failures fail the whole route as documented. The changed frontend handles unavailable/null recurring values without inventing a positive value.
- `plan_tier_code` report grouping agrees with the explicit subscription field.
- The per-subscription projection presents value basis, not population eligibility. Existing table header still says MRR while the drawer now says Monthly-equivalent; consider the matching label in the next substantive UI edit, but this is not a blocker on its own.
- No component-suite pass is claimed by this subreview; the parent runs the focused suites separately.
