# AI invoice preparation recovery (FF-38-R004)

Code: `backend/core/ai_invoice_drafts.py` (`recovery_enabled`, `Bridge.reconcile`), `backend/routes/ai_invoice_drafts.py`, `frontend/src/components/AiInvoiceDraftPanel.jsx` (`RecoveryView`). Switch: `AI_FEATURES` must name `billing_recovery` (comma list, unset by default; `backend/core/ai_features.py`).

## What the two switches mean

| `AI_BILLING_DRAFTS_ENABLED` | `AI_FEATURES` has `billing_recovery` | Result |
|---|---|---|
| true | either | Lane on: prepare, review, confirm and every read. |
| false | yes | Generation off: existing preparations, their command receipts and the receipt check stay readable. Prepare, review, confirm and context are refused (403 `ai_invoice_lane_unavailable`). |
| false | no | Full suspension: every lane call is refused. This is the default. |

Turning generation off is not a security suspension. To suspend the lane for security or policy reasons, leave `billing_recovery` unset.

## What recovery can and cannot do

- Every read still checks the current actor, session, adult billing eligibility, issuer, payer and record scope. Another user's preparation is a 404.
- Reading a preparation may adopt the result of its own bound, already-retained generation job into **unreviewed** units. It never starts a provider call, and those units still need review, which is refused while generation is off.
- `GET /billing/ai-invoice-drafts/{id}/receipt-check` checks every confirm receipt of that preparation that still has a held (`pending` or `outcome_unknown`) outcome against the invoice owner's own create receipts. A completed owner receipt is published to the unit. A missing owner receipt stays held: absence is not proof that nothing was created. It creates no invoice, releases no source claim, and replays nothing.
- `capabilities` keeps `available` as the generation answer and adds `recovery_available`.
- The Billing panel shows a read-only list of existing preparations, with a per-preparation check and links to saved drafts. It has no review or confirm controls.
