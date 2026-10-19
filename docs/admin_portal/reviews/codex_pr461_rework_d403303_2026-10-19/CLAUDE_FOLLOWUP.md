# Claude Code follow-up — PR #461

**Verdict: REWORK** at d40330357a17d1bcd233f32ed75ba798b42133ca, base 9d6f2972effd4c02c215e8f4c012ec774c60c539. Keep auto-merge off.

Please address these seven findings under the existing P01-F authority:

1. **R-461-01:** Missing/unverified business population stays unknown, never inferred customer from an absence of markers. Correct the fixture verdicts, expected totals and derived-rule prose.
2. **R-461-02:** Separate purchaser-person classification from billing-workspace classification. Detect conflicting business evidence instead of taking the first populated field. Preserve fixture exclusions and missing-workspace uncertainty.
3. **R-461-03:** Make discounted-subscription resync work with the pinned SDK/API's source.coupon shape and required expansions, while retaining any intentionally supported legacy shape. Use realistic SDK and handler/resync tests.
4. **R-461-04:** Do not infer no discount from an empty subscription-level list when item/inherited applicability is unresolved. Respect product restrictions; unsupported or unresolved net value remains unknown.
5. **R-461-05:** Preserve independent unknown reasons and distinguish actual/estimate and active/past-due in unknown-population reconciliation values.
6. **R-461-06:** Render non-USD past-due value and the other reported currency/bucket/basis details on both overview surfaces.
7. **R-461-07:** Remove silent truncation or detect inventory overflow and expose unavailable/partial results, including caller-supplied subscription scans and required joins.

N-461-01 is an advisory about discount validity after expiry without a corrective projection. Do not describe it as a verified provider incident; record the freshness boundary or cover validity while repairing the producer.

The report includes exact locations, counterexamples and minimum validation. The evidence folder includes executable local probes and receipts. Codex independently ran 116 backend tests and 11 frontend tests successfully; those existing passes do not cover the seven reproduced defects.

Return the new full head SHA, current base, authored delta, findings dispositions, independently revised fixture totals and measured test results. Do not claim a result before running it. Retain unresolved currency, cycle, discount, identity and live-mode evidence as uncertainty; do not loosen the accepted decisions to fit current implementation.

No staging/provider/backfill action is requested. No Founder policy reapproval is needed for these corrections. Technical review is separate from Founder packet acceptance and merge authorization.

