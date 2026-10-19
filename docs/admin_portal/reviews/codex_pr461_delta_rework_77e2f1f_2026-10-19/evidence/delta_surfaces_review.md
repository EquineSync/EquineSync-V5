# PR #461 delta surfaces and record review

Reviewed immutable source `77e2f1f6617649103a7c231998589a30bce0665f` against `d40330357a17d1bcd233f32ed75ba798b42133ca`. No repository or source changes; no provider, staging, or production calls. Root reviewer runs the test suites; this report does not duplicate or claim those results.

## Resolution evidence

- **R-461-06's original defect resolves.** A summary produced by the actual contract for one classified, live EUR past-due subscription at 12,345 cents is rendered by the exact KPI `RecurringDetail` JSX (React DOM server) and by the exact billing disclosure helpers as EUR past-due 123.45, with count 1 and active 0. Both actual and estimated blocks exist for active/past-due and conditional values.
- Both overview adapters still use the same `compute_recurring_revenue` contract. Billing overview now calls exhaustive `load_subscriptions`, and the contract loads plans and workspaces exhaustively; KPI read failure still propagates to the P01-G unavailable path.
- The new KPI tests include EUR-only past-due plus mixed USD/EUR, estimates and conditional value. Billing's new test pins EUR-only past-due; its test title also mentions mixed-currency estimates, but its body only supplies EUR actual past-due. The existing first billing test includes USD and EUR actual plus USD estimates. There is no standalone billing mixed-EUR-estimate/conditional regression equivalent to the KPI case.

## Actionable disclosure issue (suggested one P2 finding)

**Name the actual count grain instead of attaching subscription-wide counters to workspace or USD labels.**

Locations:
- `frontend/src/pages/admin/AdminKpiCards.jsx:76-79` and `:98`
- `frontend/src/pages/AdminBillingDashboard.jsx:323-328` and `:358`
- Supporting source: `backend/core/recurring_revenue.py` `summarise` increments `population` and `zero`/`unknown` once per subscription; they are not unique workspaces or USD-only counts.

Two independently generated counterexamples:

1. One workspace `{id: 'only-workspace', population: 'customer'}` with two subscription rows (one active, one past-due) produces `population.included == 2`. Both interfaces say **"Population coverage (billing workspaces): 2 classified customer"**. This is a subscription-row coverage count incorrectly labelled as a workspace/customer count. D-01 explicitly separates accounts and subscriptions, and the packet disclaims unique-customer counting. Safest narrow repair: label these as **subscription rows classified using the billing workspace**, rather than expanding scope into unique-customer counting.
2. A single EUR subscription with unknown discount produces global `unknown.active == 1`, no USD rows, and no `currencies` entry because value is unknown. KPI says **"USD active (counted) ... 1 unknown"**; billing attaches **"1 unknown"** to the Active recurring (USD, actual) tile. A single explicit-zero EUR subscription similarly appears as **"1 at zero"** under the USD KPI line and **"1 zero"** under the USD billing tile. These counters aggregate all currencies, including absent currency. A narrow repair can move zero/unknown counts into an explicit **all-currency subscription coverage** sentence; alternatively partition them by known currency with a missing-currency bucket.

Regression coverage should pin: one workspace with multiple subscriptions, EUR-only unknown discount, EUR-only zero, and absent-currency unknown; both surfaces must preserve truthful grain without changing monetary totals.

Reproductions: `delta_surfaces_fixture.py` produces all four summaries using the real contract; `delta_surfaces_probe.cjs` renders exact source snippets. Output `delta_surfaces_probe.json` contains all contract outputs and visible text. This is source-level rendering, not browser or deployed evidence.

## Record nits (non-blocking)

- `P01-F_BUILD_RECORD_2026-10-19.md:18-32` still presents superseded 75,481 / 7 fixture totals, `discounts` expansion, 53 cases, and 4+3 frontend cases as the unqualified "Change set", although the later correction section supplies current facts. Mark that section explicitly historical at `d403303`, or reconcile it; preserve actual old run counts under a historical heading.
- `backend/routes/admin_billing.py:215-217` still says population comes from "owner and workspace", despite the owner read being intentionally removed.
- Build record line 61 says re-runs are "listed below", but the enumerated run table is above. The handoff carries 170+1 and 128 live-API claims; this report only verifies the source/test structure and does not attest historical runs without logs.

No other independent surface/adapter blocker found in this pass. Producer correctness and population resolution are separately assigned to other reviewers.
