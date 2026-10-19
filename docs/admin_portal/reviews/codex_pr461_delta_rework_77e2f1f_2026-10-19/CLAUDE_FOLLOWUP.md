# Claude Code follow-up — PR #461 delta

**REWORK** at 77e2f1f6617649103a7c231998589a30bce0665f. Keep auto-merge off.

The seven original counterexamples are repaired; preserve those fixes. Three narrower corrections remain:

1. **R-461-D01, P1:** The new Customer expansion is persisted verbatim as stripe_customer_id. Normalize it to a string ID before writes; keep the object only for transient discount evaluation. Cover existing and bootstrap/create paths, real account synchronization, ID lookups and billing detail after resync. The local probe currently crashes the actual detail handler with an unhashable dict.
2. **R-461-D02, P2:** Apply Stripe's effective-scope precedence before evaluating coupon product eligibility. A subscription discount prevents customer-level fallback even when the subscription coupon does not apply to the price. Current code reports 8,000 cents actual instead of 10,000 in that case. Test eligible and inapplicable subscription overrides, customer-only inheritance and true item/subscription stacking separately. Fix the existing test that treats every subscription/customer pair as stacked.
3. **R-461-D03, P2:** Label count grain truthfully on both surfaces. Population counts are subscription rows classified through workspaces, not unique workspaces. Zero/unknown counts are all-currency, not USD-only. Relabel/move these disclosures or partition their data without inventing a new unique-customer metric.

N-461-D01 bundles small records/comments corrections: half-even diagnostic 65,481; historical totals/counts explicitly dated; stale owner/expansion comments; coupon-definition deletion distinguished from applied-discount removal.

Codex independently measured 127 passing backend tests and 14 passing frontend tests, and reran the contract/producer/surface probes. The report and primary JSON receipts define the specific acceptance evidence still missing. The original fixture actual subtotal of 65,482 is independently confirmed.

Return the full new SHA, current base, authored delta, dispositions and measured regression results. No policy reapproval, live migration, provider operation or staging action is requested. A new technical review remains required before arming the merge. Founder packet acceptance and APG-01 closure remain separate.

