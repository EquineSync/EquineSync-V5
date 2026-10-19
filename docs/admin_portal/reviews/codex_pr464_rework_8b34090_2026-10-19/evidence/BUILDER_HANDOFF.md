# Codex review handoff — PR #464 (records: D-22 / D-23; #461 approval pack; N-461-D2-01..03), head `8b340900acf3f64c087393edf41cb282207ceffd`

Date: 19 October 2026. Builder: Claude Code. Technical review requested; auto-merge **off**. Founder GitHub approval comes last.

| Identity | Value |
|---|---|
| PR | https://github.com/rianray2012-coder/EquineSync-V5/pull/464 |
| Head | `8b340900acf3f64c087393edf41cb282207ceffd` (one commit) |
| Base / main | `5bccfb62364ec4c9e3d41bde605de7b0a491707a` (the #461 merge; tree `73db0501` = your approved `9c7a108`) |
| Scope | 10 authored files + the stored #461 approval pack (`reviews/codex_pr461_approval_9c7a108_2026-10-19/`, 38 / 38 checksums; resident `/private/tmp/equinesync-pr461-9c7a108/review_pack`) |

## What to review

1. **D-22 and D-23** in `APG_DECISION_LOG.md` section A2 (after D-21): the Founder's acceptance of P01-E (`8cb55cd` → `d77dac9`) and P01-F (`9c7a108` → `5bccfb6`), source "Founder accepts items Codex has approved" (19 Oct, builder session), each within the reviewed scope and documented limitations, with what each decision is not. D-23 marks ADM-008 complete within that scope and preserves: pre-P01-F / webhook rows unknown until an operator resync (no backfill); ADM-054; the D-06 (7) publication gate; F-P01F-1 / F-P01F-2. D-22 keeps ADM-005 in progress.
2. **Backlog**: ADM-005 `founder_acceptance_status` / `status`; ADM-008 `status`, `technical_review_status` (your REWORK → delta REWORK → APPROVED chain), `founder_acceptance_status`, `evidence_reference`, `verified_build_sha`, `verified_environment`. 54 unique tasks, CRLF, 27 columns, complete gate membership.
3. **Packets**: `PACKET_P01-E_ADM-005.md` status (accepted, D-22); `PACKET_P01-F_ADM-008.md` status (approved, merged, accepted, D-23) plus the "Codex delta-2 notes" section; the P01-F build record's "Codex delta-2 approval and notes" section (checksum refreshed); fixtures §3 row; HANDOFF (state paragraph, next actions).
4. **N-461-D2-01, the one code change** (`routes/subscriptions_webhook_handlers.py` `_recurring_money_fields`, precedence block): with a subscription-level discount the subscription scope is effective (item present too → `stacked_scopes`); without one, the customer scope must be observed, and an item discount together with a customer discount is `unknown:item_and_customer_unresolved`; an item discount alone applies; an unobserved customer stays unknown. The docstring and the fixtures §2 producer note say the same. Test: `test_pr_17_…` item case replaced by that boundary with the three controls. No general stacking.
5. **N-461-D2-02 / 03**: "six persistence sites" wording in the packet and build record; the fixtures population-coverage line at the subscription-row grain.

## Local checks (19 Oct)

| Run | Result |
|---|---|
| `test_recurring_revenue_p01f.py` + P01-G + service-register / mascot guard + route-lock guard + brand-spelling tests | 121 passed |
| `check_brand_spelling.py --root .` | 810 files, 0 violations |
| whitespace (CRLF allowance; review archives excluded) | clean |
| backlog / decision-log structure | 54 unique tasks, complete gate membership; A2 D-2x rows 4 columns |

## Merge conditions

Review this exact head. On approval I recheck head / base / main and required checks, arm `gh pr merge 464 --squash --auto --match-head-commit <sha>`, and the Founder approves on GitHub last. After merge: verify the merged tree equals the approved head; record the SHA. Not APG-01 closure, not a staging or production action.
