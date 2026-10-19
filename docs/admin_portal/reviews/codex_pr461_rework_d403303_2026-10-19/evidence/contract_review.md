# PR #461 recurring-revenue contract review

Reviewed immutable source at `d40330357a17d1bcd233f32ed75ba798b42133ca`, base `9d6f2972effd4c02c215e8f4c012ec774c60c539`. Scope: `backend/core/recurring_revenue.py`, accepted D-06/D-01/D-01c, packet and fixture/identity documentation. No repository changes, no provider/staging calls. Pure probes ran with the repository virtualenv and imported the exact source, recorded in `contract_probe.py` / `contract_probe.json`.

## Blocking recommendations to parent reviewer

### C1 [P1] Unclassified rows become included customer revenue

Location: `backend/core/recurring_revenue.py:146-150` (especially 150).

`derive_population` falls back to `{state: included, basis: derived, kind: customer}` whenever no explicit population/marker/platform role exists. An otherwise live, active USD row with 9999 cents and no population evidence then adds 9999 to actual revenue. D-01c's controlling approved record says missing/unverified classification is unknown and absence of a marker or live payment cannot establish a customer. A provisional label does not grant the opposite rule. The new entity map line 85 and fixture FX-S-DERIVED explicitly codify the same unauthorized default, despite the accepted rule immediately above at line 83.

Required repair: keep no-evidence rows unknown, exclude their value from customer subtotals, retain properly separated reconciliation value/coverage; adjust fixtures and expected totals and derived-rule prose accordingly. Prove that a normal live payment with no classification remains unknown.

### C2 [P1] First-explicit-wins conflates people and their business populations

Location: `backend/core/recurring_revenue.py:133-145`.

The first explicit value wins in subscription → owner person → workspace order. Confirmed probes:

* owner person `founder`, workspace `customer`, subscription unclassified → excluded founder, losing genuine external customer revenue;
* subscription `customer`, workspace `founder` → included classified customer;
* owner person `customer`, workspace `founder`, subscription unclassified → included classified customer.

This violates the separately classified person/business rule and bypasses conflicting/excluded business evidence. It is a separate repair from changing the final default: a one-line default fix leaves all these explicit cases wrong. The entity map itself identifies `owner_user_id` as purchaser, not customer account.

Required repair: determine population at the billing-workspace/account grain, treat person status independently, detect conflicting business classification instead of taking the first value, and preserve proven fixture exclusion. Tests should include all three directions, missing/unresolved workspace, and owner seed versus independently classified external business. No customer should be included solely from purchaser identity.

### C3 [P2] Unknown population erases independent live/value uncertainties and merges different money buckets

Locations: `backend/core/recurring_revenue.py:249-259`, `313-317`.

Population-unknown returns before applying live-unknown, and the summariser immediately continues before value-unknown reason counting. The separate unknown-population value is a single currency sum with no active/past-due or actual/estimated distinction. A five-row pure probe combines USD 9000 active actual, 5000 past-due actual, 4999 catalog estimate and 3000 with missing live-mode evidence into `population_unknown_value.usd = 21999`; the fifth row has missing amount/no plan. The summary reports `unknown.active=0`, `unknown.past_due=0`, `unknown.reasons={}`. The lost live-mode and plan-missing facts are not visible at either aggregate surface; both render the one undifferentiated value.

Required repair: preserve independent population, live-mode and value uncertainty; keep active/past-due and actual/catalog-estimate reconciliation values separate, with unavailable amounts/reasons counted. Unknown-population money may remain visible without pretending that population is its only unknown or that an estimate is actual recurring value. Cross-product tests should exercise population unknown plus each missing live/value field and mixed buckets/bases.

### C4 [P2] Fixed `to_list` caps silently present partial inventories as complete

Location: `backend/core/recurring_revenue.py:370-383` (subscription cap at 371); plan cap at 359 is analogous.

The function promises every subscription but reads the first 100000, without checking overflow or marking incomplete. A length-faithful local fake with 100001 eligible rows returns 100000 and actual cents 999900000 rather than 999909999. `subscriptions_total` says 100000 and the response has no partial/truncation disclosure. This regresses the KPI's former aggregation completeness once the limit is crossed. Owner/workspace scans and the 1000-plan read also have silent caps; missing joined evidence can change population interpretation.

Required repair: exhaust/paginate scans or detect overflow and fail explicitly so callers render unavailable/partial, rather than publishing a complete-looking subtotal. Test exactly-at-limit and limit+1. If intentionally bounding MVP scale, expose and enforce the refusal boundary.

## Other observations

* Per-subscription Decimal half-up and per-currency sums are correct for covered known integer-cent inputs.
* Trial/cancelled and explicit false live-mode exclusions, active/past-due separation for included rows, and the explicit zero no-fallback rule behave as described.
* `_value` has additional policy exceptions for zero rows (no currency/cycle/discount reasons) and catalog estimates (catalog currency even when row currency absent). The draft and tests assert those exceptions. These warrant keeping missing evidence explicit, but I am not elevating them over the concrete blockers above without parent adjudication, since the monetary zero/fallback decision has some interpretive scope.
* This review does not validate provider projection semantics; another reviewer handles that layer.
