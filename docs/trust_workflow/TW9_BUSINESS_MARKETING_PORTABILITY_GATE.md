# TW-9 Business, Marketing, And Portability Gate

Status: TW-9 FOUNDER APPROVED
Date: 2026-08-30
Founder approval recorded: 2026-08-30
Authority: Controlled implementation only. This gate does not authorize production launch, payment activation, billing expansion, document-signature activation, broad external messaging, AI live mutation, data export activation, or multi-facility expansion.

## Purpose

TW-9 turns the business, marketing, pricing, analytics, and portability recommendations into visible product structure:

- Plan-fit and billing surfaces must separate subscription status, billing records, payment provider processing, and plan limits.
- Public pages may explain the horse ledger/passport value and operating-system vision while clearly showing capability posture.
- Reporting surfaces may show activation and export posture without claiming live portability or production launch readiness.
- Marketing proof, screenshots, demos, testimonials, and founder scenarios must stay tied to verified behavior.

These changes improve buyer clarity and business operations without creating new checkout, payment, export, provider, signature, messaging, AI, or multi-facility authority.

## Implemented Scope

- Added `frontend/src/lib/businessWorkflow.js` as the shared source for business proof signals and the public capability matrix.
- Added `frontend/src/components/BusinessReadinessPanel.jsx` for plan-fit, billing, activation, portability, and public-proof status cards.
- Wired business readiness into `frontend/src/pages/SubscriptionBilling.jsx`.
- Wired reporting and portability proof into `frontend/src/pages/AdvancedReports.jsx`.
- Added a public capability matrix to `frontend/src/pages/Landing.jsx`.
- Updated the product-status registry for public landing, billing/payments, reporting/portability, and approved horse ledger/passport posture.
- Added `docs/trust_workflow/BUSINESS_MARKETING_REGISTRY.csv`.
- Added `backend/tests/test_trust_workflow_tw9.py`.

## Business Proof Contract

Every TW-9 business surface must answer:

1. What plan or operating model is this user evaluating?
2. What billing record is visible versus what provider processing is still required?
3. What activation signal is measured without implying launch authority?
4. What capability is available, pilot, provider-required, gated, planned, or unavailable?
5. What portability or export posture is visible without creating live export claims?
6. What public proof is allowed only after behavior is verified?

Current business proof signals:

- `plan_fit`
- `billing_clarity`
- `activation_metrics`
- `capability_matrix`
- `portability`
- `public_proof`

## Public Capability Contract

The landing capability matrix must distinguish:

- `Visible now`
- `Pilot`
- `Provider required`
- `Gated`
- `Planned`
- `Unavailable`

The horse ledger and horse passport may be positioned as a product hero and record foundation. Buyer transfer, ownership transfer, data export, payment collection, document signature, external messaging, AI mutation, and multi-facility claims remain blocked until separately approved and verified.

Superseded for public marketing copy on 2026-11-15 by the founder (answer 21e: "21e yes"). The question was whether the founder's direction of 2026-11-11 replaces this gate for marketing copy. That direction reads: "Marketing, landing page, content creation, and anything in this vein or subject should operate under the assumption that everything details in the build plan is fully operational and available to customers and clients". Public marketing copy, the landing capability matrix included, is written against the build plan. The matrix lists what the reader sets up (`Ready to use`, `Needs setup`) in place of the six build states above. The sentence above that begins "Buyer transfer, ownership transfer" and the first stop rule below no longer bind public marketing copy, and any other line of this document that limits what public marketing copy may say about a capability in the build plan is read the same way.

The limit on that answer, as the merge-queue lead proposed it with the question:

- Wording inside the signed-in product stays true of what is switched on today. The answer covers marketing copy only.
- "certified" remains forbidden.

Not changed by the answer, because each rests on something else:

- Marketing copy may not contradict the build plan itself. A horse's transfer is a reviewed, managed process in the product (`backend/routes/horse_transfers.py`: the owner approves, the barn approves when the barn changes, the new owner accepts), not an automatic one. So the last stop rule still bars copy that implies a transfer is automatic; its "before a later gate" condition is lifted for marketing copy with the rest.
- Demonstrations stay synthetic and labelled, and a testimonial needs a recorded permission (FF-45-R004, FF-45-R005).
- This change leaves the tests' lists of "... is live" phrases as they were. The list in `backend/tests/test_trust_workflow_tw9.py` scans six files together, three of them inside the product (the readiness panel, Subscription & Billing, the reports page), where it still applies. The list in `backend/tests/test_landing_horse_passport_copy.py` scans only the public landing files, so it rests on nothing but the August rule; it is kept for now as a guard on that exact wording, and whether it goes is the merge-queue lead's to say.

## Stop Rules

Stop before release if:

- Public copy claims production launch, live exports, live payments, live signatures, broad provider access, broad external messaging, AI mutation, or multi-facility switching. No longer binds public marketing copy since 2026-11-15; see the note under Public Capability Contract.
- Pricing or subscription copy implies payment collection without Stripe/provider proof.
- Reporting copy implies legal, accounting, medical, or operational completeness beyond the reviewed source data.
- Portability copy presents export as available before scope, formats, permissions, and audit evidence are approved.
- Marketing proof uses screenshots, testimonials, demos, or founder scenarios to imply unsupported live workflows.
- The horse ledger/passport story implies automatic ownership transfer or buyer transfer before a later gate.

## Out Of Scope

Not implemented in TW-9:

- No payment provider activation or new checkout behavior.
- No invoice collection expansion.
- No live data export or account portability workflow. Superseded on 2026-11-12 by the founder: "Yes, downloads and account cancelation should be functional". A person downloads their own account data, and deletes their account, at Settings, Your data (`frontend/src/pages/YourData.jsx`). A barn-wide export of everyone's records is still not offered.
- No document signature activation.
- No provider lifecycle activation.
- No external SMS, push, email, or broad messaging delivery.
- No production analytics event tracking expansion.
- No AI live mutation.
- No multi-facility switching.
- No production launch authority.

## Verification

Required verification for this gate:

- `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest backend/tests/test_trust_workflow_tw9.py -q`
- `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest backend/tests/test_trust_workflow_tw0_tw1.py backend/tests/test_trust_workflow_tw2_tw3.py backend/tests/test_trust_workflow_tw4_tw5.py backend/tests/test_trust_workflow_tw6_tw7.py backend/tests/test_trust_workflow_tw8.py backend/tests/test_trust_workflow_tw9.py backend/tests/test_landing_horse_passport_copy.py -q`
- JSX parser check for touched frontend files.
- CSV parse check for all trust-workflow registries.
- Copy scan for unsupported launch, payment, export, signature, messaging, AI, provider, horse-transfer, and multi-facility claims.

## Next Gate

TW-10 should handle design-system QA, visual regression screenshots, accessibility checks, mobile-first barn-context QA, data-loading standards, route metadata consolidation, and final launch-readiness evidence without expanding production authority.
