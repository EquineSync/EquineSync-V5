# Trainer program and reviewed agreement bindings

14 October 2026. This is a bounded implementation of the accepted BIL-R004–008, R041, R046–049/R067 and BA-AC008 authority contract. It does not activate trainer invoice issuance, scheduled billing, a payment rail, historical disclosure or a legal signing ceremony.

## Supported path

Billing and My bills link to Trainer agreements. A current explicitly adult trainer can record a separately identified program and reviewed source agreement with one exact horse/rider/student beneficiary, adult payer, source reference/version, substantive terms, exact price/currency/cadence, allowance/period and effective dates. A guardian payer must have the existing verified link for a minor student. Riders need no horse. The recorded agreement remains pending until that exact adult reviews and explicitly accepts its immutable version. Source review is not a DocuSign claim, and an intake profile, package name, signature flag or invoice creator is never used as the authority proof.

The form has protected private recovery and a stable create request. Recovery restores raw input and a pending receipt identifier, never the confirmation checkbox. Account/barn changes and lifecycle lock clear the display and fence late responses. Unknown saves check the original receipt; they do not repeat proposal creation. The server preserves commands with uncertain outcomes for reconciliation.

Each agreement has immutable proposed/accepted versions and an atomic revision. An accepted amendment selects its stated current/future effective boundary; a pending amendment does not replace existing accepted terms. A service period crossing accepted versions is held for explicit calculation review. Expired later terms do not resurrect an older indefinite version. This is a version resolver, not proration, invoice creation, lesson balance consumption or month-to-month renewal automation. Complex shared/mixed lesson allowances remain in the reviewed terms until their full operational contract adapter exists.

## Authority and concurrency

`trainer_billing_programs` gives the issuing program a stable ID separate from the host facility. `trainer_billing_agreements` records exact versions. `trainer_billing_action_grants` supports exact actions, issuer, current active program version, current adult staff membership, source-review attestation and effective/revoked status. It grants no host-facility permissions. Program owners have only this program's supported actions. The grant/revoke APIs are foundational controls; a full delegation authoring UI and regrant/amendment workflow remain open. Duplicate grants cannot create parallel active authority.

The single-effect proposal writer works with standalone Mongo as well as a replica set. A unique deterministic command is claimed before writing. A new program remains `pending_binding` until its atomic agreement document is known written; amendment append compares the current agreement revision/status. The authoritative version embeds its command key. Receipt lookup can recognize a completed version even if the final command receipt update was lost, without a write. A crash before proof leaves an inactive/unknown state; replay returns that state and does not create or append again. An operational reconciler for such incomplete commands remains open.

Current actor membership, trainer identity, adult payer and beneficiary/guardian authority are rechecked by the resolver. Revoked/invalid sources withhold terms from the workspace. No consequential financial writer consumes this resolver yet: `effect_ready` is always false. A future writer must coordinate these authority versions at its commit boundary; this checkpoint does not claim revoke-versus-issue execution proof.

## Explicit runtime holds and remaining work

New program-bound records are excluded from current facility/personal invoice lists and are refused by facility invoice actions, recurring materialization and facility payment callbacks. New trainer agreement IDs cannot be passed through facility invoice/recurring creates. This avoids paying a trainer program into the facility's Connect account. The current facility rail and trainer-package rail remain separate.

The legacy review list uses invoice creator attribution only to select a content-free, paginated review inventory. It never assigns a program/agreement or returns client names, amounts or notes. A reviewed legacy mapping writer, full trainer invoice/payee/recurrence adapter, separate historical-disclosure resolver and action-grant UI remain open. Earlier unbound legacy invoice authorization behavior is not claimed fixed by this slice; its old creator/role shortcuts remain explicitly outside this new authority path.

Agreement revocation retains immutable accepted source evidence and changes no issued invoice, payment or receipt. All original BILL/BA/matched acceptance scenarios remain **Not run on this build** until their complete specified fixtures execute. Focused tests are implementation evidence only.
