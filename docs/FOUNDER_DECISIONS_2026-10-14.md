# Founder decisions — 14 October 2026

## FD-2026-10-14-01 — Trainer-agreement invoice pricing

**Status:** Approved by the Founder in the active Item 2 conversation on 14 October 2026.

**Source:** Founder response to the question about the unclassified fee treatment for trainer-issued monthly training and lesson-agreement invoices: “Use the existing trainer fee calculation (Recommended).” The question expressly specified the calculation and boundaries below.

Trainer-agreement invoices have their own fee surface, `trainer_agreement_invoices`. Apply the existing trainer calculation: 7% of the trainer's stated proceeds, rounded up to the cent, a $2 minimum, no cap, included in the displayed total. Apply the existing bank-transfer discount and zero-saving rules from `core/platform_service_fee.py`; the trainer's proceeds remain unchanged between supported payment rails. Payment goes to the trainer's authorized connected account.

These invoices remain separate from prepaid lesson-package purchases. Paying an agreement invoice must not create, transfer, redeem or restore prepaid-package credits. Current accepted agreement version, named adult payer authority, trainer payee, currency, period, invoice balance and payment status must be verified independently.

This decision resolves the fee classification. Implementation, automated checks, provider configuration, matched deployment, real payment/refund acceptance and launch authorization remain separate evidence requirements. No production activation, real charge, payout or retention deletion is authorized by this decision alone.

Existing package, provider-invoice and barn-invoice doctrine remains in force. This decision adds the missing trainer-agreement invoice category without changing those categories.
