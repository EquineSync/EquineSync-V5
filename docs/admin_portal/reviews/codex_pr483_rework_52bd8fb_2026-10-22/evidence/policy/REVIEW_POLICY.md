# Independent permission-policy review, PR #483 at 52bd8fb

Read-only review of exact source `52bd8fb7e73691cffb3a1ff9e8a3aafb8863ce9d`. No runtime or GitHub mutation, application tests, providers, staging or production used. Companion JSON files preserve the selected rows and source excerpts.

## P2: D-04 was narrowed from financial writes to money movement

`APG-01_PERMISSION_MATRIX_D02_D05.csv:70,72` keeps SA/PA/BA for both billing resync routes, marks D-04 `n/a`, and says no money movement means the refund/credit/void exclusion does not apply. The MD rule 6 at line 31 repeats it. This does address D-02's named money prohibitions but omits the broader, independently applicable D-04: only the named Founder SA may perform financial writes initially, every other role zero until recorded delegation (controlling record lines 45–53). Generic resync rewrites invoices/payment statuses and subscription data through webhook handlers (`admin_billing_actions.py:815–836`; `subscriptions_webhook_handlers.py:1243–1269`), and subscription resync rewrites the local subscription (`admin_billing_actions.py:865–882`; webhook module1273–1294). Provider read-only does not make these local financial writes read-only. D-08b's separate trainer resync explicitly demonstrates the same Founder-only restriction without any new provider charge.

Repair: distinguish future capability eligibility from present execution authority, retain Founder-only execution/zero for everyone else on financial repair, and preserve the target/reason/identity/reconciliation conditions. Do not invent delegation. Carry this into the P01-H change list. The related F-PM-3 at MD57 should not offer deferring the effective zero restriction until ADM-031/APG-05 as an equivalent option: P01-H must deny execution until an actual enforceable delegated limit exists; monetary-control implementation can remain ADM-031.

## P2: legal-hold creation gets an unsupported critical-action exception

CSV67 classifies POST `/api/admin/retention/legal-holds` as administrative mutation, keeps SA/PA/SUP and no D-05 procedure, while explaining that it is critical for audit but creation is protective. D-02's controlling line43 requires all critical/destructive operations SA-only under D-05. This route is explicitly critical in `core/audit_policy.py:54–69`, `core/privileged_session.py:129–137`, and its handler `routes/retention.py:124–143`. The old APG-00 target predates the accepted D-02. No approved legal-hold creation exception was found. D-08b's protective exception belongs solely to active-guardian minor-contact restrictions, not retention holds, and does not relax role authority.

Repair: reconcile this route under the critical SA/D-05 target and update P01-H's counted changes, or explicitly leave the permission classification unresolved/blocked if a separate Founder exception is needed. Do not present the old role set as reconciled through a new builder-created protective rationale. This is a records-policy finding, not a claim that audit class itself grants permission or that the current implementation newly changed.

## P2: outside-router rows use superseded policy and remove P01-H prerequisites

CSV95–96 says both provider invoice automation and trainer-package resync have D-04/D-05 `n/a`, no P01-H change, and generic domain authority by owning packet. The provider route and trainer route are also labelled `not a privileged route` merely because outside the audit inventory. The already accepted D-08b controlling table36/38 and packet E3/E5 explicitly require Founder-only initial execution (E3 also named D-05 batch procedure), with **P01-H runtime enforcement as a prerequisite**. P01-H cannot be discharged with `none here` while E3/E5 require it first.

CSV130 likewise imports the superseded 18Oct `SEPARATE_DOMAIN_REVIEW` recommendation and an unfinished creation sentence, rather than D-08b's now-approved atomic commit, central-delivery exception, uncertainty and distinct withdrawal contract. MD61 calls this domain review unresolved. This is not a new decision waiting on the Founder; implementation/evidence remains pending. The same paragraph falsely calls D-09 coverage unresolved even though the decision log52 resolves it.

Repair: retain the historical permission-note column if desired but reconcile all five target rows to D-08b and the actual E3–E6 packets; explicitly split E3/E5 P01-H platform denials from their later audit implementation, and E4/E6 customer-domain authority. Name E3's Founder-only/D-05 prerequisites and E5's Founder-only restriction. Mark outside the wired audit inventory without inferring absence of privilege. Replace the stale protective-review summary with accepted policy/implementation pending, and remove the D-09 unresolved claim. No runtime scope expansion or new Founder decision is needed.

## Checks / positive observations

- The D-08a note columns identify audit classification independently from permission.
- Access-restoration, destructive operations, financial-policy changes, and their editor aliases are generally narrowed to SA and D-05 rather than silently retaining APG-00 SA+PA.
- Facility-manager and active-guardian authority are not made platform overrides.
- The controlling decision files and earlier packets remain unchanged by this PR; these findings concern the newly generated matrix and its implementation guidance.
- No additional policy findings asserted about ordinary billing notes, KYC-review recording, or protective holds beyond the explicit mismatch above.
