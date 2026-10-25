# PR #461 delta-2: independent surface review

Exact extracted source: `9c7a108ccfdf061668b7fa902d51ffb5c876c36c`.
Comparison: `77e2f1f`.

## Disposition

**R-461-D03 is resolved; no blocking surface finding.** Both surfaces label population coverage as subscription rows classified through the billing workspace and explicitly distinguish that count from workspaces/customers. KPI zero and unknown counts have their own all-currencies-and-missing-currency line; billing tiles explicitly separate USD actual/estimated counts from all-currency subscription-row zero/unknown counts. This is the narrow repair requested by the prior review and does not add unique-customer counting.

The independent probe uses the real Python contract to generate six summaries, then the real `RecurringDetail` React component through ReactDOMServer and the billing page's real `recurringSubtext` / `recurringCoverage` functions. It is not a browser, live API, or staging test. The four earlier cases were reproduced, a missing-currency case was added, and an unknown-population EUR past-due case was added to pin conditional disclosure. All six scenario assertions passed:

- Two subscriptions on one workspace: count 2, explicitly subscription rows, not workspaces/customers.
- EUR-only unknown discount: 1 unknown in all-currency coverage; USD actual count remains 0.
- EUR-only explicit zero: 1 zero in all-currency coverage; USD actual count remains 0.
- Missing currency: 1 unknown in all-currency coverage; `currency_missing 1` remains visible.
- EUR-only past-due: 123.45 EUR actual remains visible on both surfaces.
- Unknown-population EUR past-due: 123.45 EUR appears in the explicitly not-counted conditional disclosure; no actual subtotal is emitted.

Relevant source locations: `AdminKpiCards.jsx:76-101`, `AdminBillingDashboard.jsx:323-358`. The monetary formatting and currency blocks are unchanged from the reviewed correction.

## Records notes

The requested N-461-D01 changes are applied: fixture half-even counterexample 65,481; original build sections explicitly historical; stale purchaser/workspace and expansion comments corrected; F-P01F-4 distinguishes applied-discount changes from Coupon-definition deletion.

One non-blocking carry-forward wording cleanup: `docs/admin_portal/APG-00_FIXTURES.md:127` still calls its population count `(all 27 rows, at the workspace grain)`. The values are subscription-row counts classified through workspaces; update that label on the next substantive records touch. The actual interfaces and new packet disposition already state the correct grain. No separate commit needed for this wording alone.

Evidence: `d2_surfaces_fixture.py/json`, `d2_surfaces_probe.cjs/json`, `d2_surfaces_assert.py`, `d2_surfaces_assertions.json`. Root owns the focused Jest results and artifact integrity checks; they are not repeated or claimed here.
