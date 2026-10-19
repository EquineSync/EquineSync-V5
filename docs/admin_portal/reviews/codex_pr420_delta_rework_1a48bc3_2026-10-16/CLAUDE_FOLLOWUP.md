Codex delta review of PR #420 at 1a48bc365730c73cf12b0f6604d24782b7e07f72: REWORK. Keep auto-merge off. Read REVIEW.md and the reproduction evidence in the attached pack.

Resolved and to preserve: R-420-02's local-write boundary/outcome labels; R-420-04's 26-route inventory; R-420-05's explicit unresolved alerts classification; N-420-01's bounded health banner. R-420-03 now carries confirmed missing outcomes correctly, but unknown audit verification remains hidden. The stripe-python balance-transactions correction is verified.

Six blocking corrections:

1. R-420-D01 (P1): make operation retry/reconciliation ownership atomic and acknowledged. Two concurrent retries currently both enter attempt2; a failed intent-state write is swallowed and the body still runs. Required recovery context must be durable before effects. Add concurrency and write-failure tests.
2. R-420-D02 (P1): do not turn partial/no provider evidence into not_effected, or a matching failed refund into success. Handle missing context, pagination, incomplete/in-flight outcomes and provider status explicitly. Keep uncertainty until supported by adequate evidence; never authorize replay from an incomplete negative search.
3. R-420-D03 (P2): persist and reuse the complete provider request under a stable key. Attempt-specific audit IDs currently change metadata on retry; Stripe compares parameters. Pin the unchanged request with a fake that enforces that contract.
4. R-420-D04 (P1): make local effect application and ledger completion idempotent/atomic. The probe rewinds refund totals from2000 to1000 after a later refund; another duplicates the provider ledger on lost acknowledgement. Use operation proof/uniqueness that survives failures and interleaving.
5. R-420-D05 (P2): resolve completed or uncertain provider-refund operations before mutable balance validation, while preserving authorization. A successful full-refund retry currently returns422 instead of its receipt. Check void no-op paths too.
6. R-420-D06 (P2): explicitly show audit_outcome_recorded:null as unknown, preserving the confirmed domain effect and no-replay guard. The new Jest regression demonstrates zero warning/notice. Do not treat absent fields on unrelated receipts as an audit failure.

Also correct the three small record descriptions in REVIEW.md during these changes. Keep required operation IDs, current permission restrictions and honest unresolved-policy boundaries. Update tests/packet/build record/backlog/handoff to the final contract; do not use green happy-path tests as evidence for the untested failure guarantees.

Reviewer validation:335 focused backend passes after aligning with the project's synthetic Stripe placeholder;14 independent probes (10 assert defects,4 confirm fixes);9 submitted frontend cases pass and1 independent regression fails. Real-Mongo editor evidence and exact SDK inspection are included. Preserve raw logs and distinguish the initial empty-key harness failure from a product failure.

Return the new exact head and per-finding dispositions for delta review. If main changes, reconcile/rebase and return the resulting head before arming. No Founder acceptance, ADM-005 completion, APG-01 closure, policy expansion, staging action or production authorization is implied or requested.
