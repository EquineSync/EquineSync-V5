# Pilot Support Runbook

Status: `IN FORCE` — written 11 September 2026 for the EquineSync closed production pilot (FD-2026-09-11-01). Owner: Founder / Rian Ray. Pinned by `backend/tests/test_gate7_pilot_support_runbook.py`; rubric item `pilot_support_runbook` in `backend/core/readiness_rubric.py`. Privacy rules for anything a ticket touches are in `docs/PILOT_EVIDENCE_PRIVACY_PROTOCOL.md`.

## 1. Who owns support

- The support owner is the Founder / Rian Ray. The founder is the escalation point for every `urgent` ticket and for any ticket that touches safety, privacy, payment, legal sends, or an access boundary.
- Tickets may be owned by the EquineSync platform roles `super_admin`, `platform_admin`, and `support_admin`. "Admin" means an EquineSync employee; a client's Barn Admin owns nothing on this surface.
- `billing_admin` and `read_only_auditor` may not own support tickets. `billing_admin` may be consulted on a billing ticket; `read_only_auditor` reads the audit trail only.
- Ownership is recorded by assignment on the portal (`POST /admin/portal/support/{ticket_ref}/assign`); an unassigned ticket belongs to the founder.

## 1a. The pilot cohort (FD-2026-09-20-17)

Three invited facilities, about 12 to 20 active users, three weeks, on web Stripe, using EquineSync for daily work. Support knows each by name and by what it will raise:

| Facility | Kind | Roles support will hear from | Likely ticket categories |
| --- | --- | --- | --- |
| Abby Road Eventing | boarding facility | barn admin/manager, staff, owners/boarders | billing (barn invoices), workflow (daily care, tasks), access (owner portal, leasee grants) |
| Bridget Mason Eventing | individual trainer with a training and riding program | trainer, riders, guardians | billing (trainer packages, lesson credits, the first trainer Connect onboarding), access (rider and guardian paths) |
| LVM Riding | boutique riding program | Program Director (Barn Admin role), instructors, riders, guardians | access and data involving minors: guardian consent, guardian-copy messaging, stop-contact requests, the email and SMS delivery guard; every one of these is `urgent` under section 3 |

No cohort provider is required; outside-provider payments are proven separately under FD-2026-09-19-01. The open date is TBD under FD-2026-09-20-26 (the pilot opens only when G1 to G7 are closed or deferred in writing). Close-of-pilot criteria are set now, in section 6a, so a ticket can be classified as a hard-launch blocker or not on the day it arrives.

## 2. Channels

- The supported in-app channel is `/support`. A participant opens a ticket there with a category (`bug`, `billing`, `access`, `data`, `workflow`, `feedback`, `other`), a severity, a subject, a message, and optionally the page and device context. They see their own tickets and nothing else.
- Platform roles work tickets on `/admin/portal/support` and `/admin/portal/support/{ticket_ref}`: status changes, assignment, and internal notes, each audited.
- Email to the founder is a fallback for participants who cannot log in. The founder or an owner creates the ticket on the participant's behalf and notes the source.
- No support is given over social media, text message, or a participant's own messaging channels. A request that arrives there is acknowledged with a pointer to `/support`.
- The EquineSync Admin assist surface (`/admin/portal/assist`) is the tool for looking into an account, horse, or facility while working a ticket. Every read requires the ticket as its stated reason and is audited.

## 3. Severity ladder

Coverage (D-09, Founder, 19 Oct 2026): support is Founder-only with no backup currently named; coverage is **Monday to Sunday, 8:00 am to 7:00 pm Central Time**. Response commitments: **urgent requests within 2 hours; every other severity within 24 hours.** A request that arrives outside coverage hours (Founder, 19 Oct 2026, verbatim): "Urgent requests outside coverage hours: respond within 2 hours of 8am, and non-urgent during the following business day." — that is, an urgent request is answered by 10:00 am Central on the next coverage day, a non-urgent one during the following business day, which the Founder defines as the next coverage day including weekends. This is not a 24/7 service. The Founder intends to hire a support team after launch, after which faster responses are expected; that is an intent, not a commitment.

| Severity | Meaning | First response | Founder told |
| --- | --- | --- | --- |
| `urgent` | Safety, privacy, payment, legal-send, access-boundary, or data-loss impact; a participant cannot use the platform at all; a minor's or guardian's data may be exposed | within 2 hours (D-09; the pilot wording was "within 1 hour during the pilot day; the same evening otherwise") | immediately |
| `high` | A core workflow (sign-in, horse ledger, tasks, invoices, roster) fails for a facility or role with no workaround | within 24 hours (D-09; was "within 4 hours") | same day |
| `medium` | A workflow fails with a workaround, or a non-core feature fails | within 24 hours (D-09; was "within 1 business day") | in the weekly report |
| `low` | Cosmetic, copy, or a feature request | within 24 hours (D-09; was "within 3 business days") | in the weekly report |

Amended 19 Oct 2026 by Founder decision D-09 (`docs/admin_portal/APG_DECISION_LOG.md`, section A2); the previous pilot targets are kept in the table for the record and no longer apply.

When in doubt, classify up to the safer severity. A participant's chosen severity is a starting point; the owner re-classifies on triage and notes why. Safety, privacy, payment, legal-send, access-boundary, and minors' data are always `urgent` regardless of how the participant filed them.

## 4. Triage and status transitions

Ticket statuses are `new`, `in_progress`, `waiting`, and `resolved` (`routes/admin_portal/support.py`).

1. **Read and classify.** Confirm the category and severity; assign an owner. If the ticket touches safety, privacy, payment, a legal send, or an access boundary, tell the founder before doing anything else.
2. **Change status to `in_progress`** when work starts. Add an internal note with what was checked and what the assist surface showed, in routing-only terms.
3. **Reproduce** on a test account where possible. Capture evidence per the privacy protocol (redacted screenshots, status codes, sanitized shapes, console text).
4. **Hand off to engineering** with the issue record in section 8. Engineering fixes ship through a pull request; the ticket stays open until the participant confirms.
5. **Mark `waiting`** when the next step is with the participant (a question, a retry after a fix) or with the founder (a decision). Say in the note who the ticket is waiting on.
6. **Mark `resolved`** when the participant confirms, or after two unanswered follow-ups seven days apart. The resolution note says what changed. `resolved_at` is set by the portal.
7. A resolved ticket that comes back is reopened as `in_progress`, not duplicated.

## 5. What may and may not go into a ticket or its evidence

Allowed in a ticket, an internal note, or an engineering hand-off:

- Redacted screenshots and recordings.
- HTTP status codes and sanitized response shapes.
- Console error text and log lines with identifiers replaced.
- The participant's role, facility, device, and platform.
- Steps to reproduce on a test account.

Never in a ticket note, an engineering hand-off, an issue title, a PR description, or audit metadata:

- Passwords, refresh tokens, access tokens, API keys, webhook secrets, connection strings.
- Full card numbers, bank details, tax identifiers, or Stripe identifiers.
- Unredacted DocuSign or Adobe Sign envelope identifiers or signed documents.
- Minor/guardian private details: names, birthdates, addresses, schools, photographs, medical or behavioural notes, household relationships.
- Horse medical details tied to an identifiable horse or owner, owner-hidden barn notes, staff performance details, private schedules, facility security patterns.

Where the sensitive text lives: Free-text ticket bodies and internal notes may live in `support_tickets`, because a participant describing a problem will name people and horses. That is the one place. Support audit metadata should remain routing-only: ticket reference, category, severity, status transition, assignee role, timestamps. Reads of accounts, horses, and facilities made while working the ticket are audited as `admin.assist.read.<scope>` with the ticket reference as the reason.

## 6. Pilot conditions and activation stop rules

Under FD-2026-09-11-01 the pilot runs on production with live web Stripe billing (its opening is now sequenced by FD-2026-09-20-26: after G1 to G7 close or are deferred in writing); store subscriptions (FD-2026-09-11-03) run in sandbox during the pilot (FD-2026-09-11-04), and a store-sourced subscription is cancelled or refunded through the store that sold it, never through Stripe. One account holds one active subscription from one source: when the store webhook records a `store_subscription.source_conflict` audit entry (a store purchase landed on an account with an active Stripe subscription), the Stripe subscription stays in force, the store purchase grants nothing, and support asks the participant to request the refund from the store that sold it, then closes the ticket with the store's refund reference, never a transaction identifier. A store subscription is never in dunning: the store runs its own grace period and retries, the backend shows `past_due` while it does and `canceled` when the store expires it, and the dunning view, the reinstatement fee, and the access restriction do not apply to it. When an account that held a store subscription is deleted, the deletion result carries `revenuecat_customer_deletion_required: true`; support deletes that customer in the RevenueCat dashboard (Customers › the user id › Delete) and notes the ticket, and reminds the participant that the store subscription itself is cancelled through the store. The admin portal names the source on every subscription row and detail (Web (Stripe), App Store, Google Play, Manual), the assist facility view carries `subscription_source`, and the platform's refund, void, and credit actions answer 409 `store_managed` for a store-bought subscription; support never attempts them there. Support never turns a surface on to satisfy a ticket; a ticket asking for one of these is `waiting` on the founder.

Pilot conditions, each enabled one at a time with the founder's proof and reversible by flag:

- Customer-facing live Checkout (`STRIPE_LIVE_CHECKOUT_ENABLED`).
- Live payment collection through the enabled surfaces.
- Stripe Customer Portal (`STRIPE_LIVE_PORTAL_ENABLED`).

Stop rules that hold for the whole pilot:

- Live `automatic_tax` stays off (`STRIPE_LIVE_AUTOMATIC_TAX_ENABLED` unset).
- DocuSign production envelopes are not sent; sandbox only.
- Adobe Sign remains deferred and inactive.
- No official AI save authority for pilot users (`AI_OFFICIAL_SAVE_ALLOWED_ROLES` empty); every draft job carries `official_records_written=false`.
- No AI autonomous mutation; a person saves.
- Do not expand provider-live activation beyond the verified capability set, and do not change public provider directory behavior.

## 6a. Close-of-pilot criteria (FD-2026-09-20-19)

Every ticket carries one of three classifications at triage, recorded in the internal note, using the list in `docs/PILOT_EVIDENCE_PRIVACY_PROTOCOL.md` and `CLOSE_OF_PILOT_CRITERIA` in the RF19 collector:

- **hard-launch blocker**: a P0 or P1 security defect; cross-tenant, role or permission leakage; wrong or missing money movement; data loss or corruption; a lost or duplicated medication, care or incident record; a core horse-care journey that cannot be completed; a pilot role that cannot onboard, authenticate or use its permissions; an unresolved legal or privacy launch blocker; a repeatable crash or failure on a core journey. Hard launch waits until it is closed.
- **non-blocking**: visual polish, terminology, low-frequency friction with a documented safe manual workaround, reporting and filter enhancements, convenience automation.
- **founder review**: anything that fits neither list.

The pilot closes only when every RF19 journey has passed with evidence, production observability is operating, pilot users are completing real workflows, and the founder records an explicit pilot-close decision. The two 14-day observations (first real provider, first real veterinarian) run on their own clocks and never hold the pilot close.

## 7. Suspension, revocation, and rollback

**Suspending a participant or access path** (a compromised account, a boundary crossed, a safeguarding concern):

1. Suspend or revoke the smallest affected access path: one grant, one membership, one session, one account, in that order of preference. Use the existing portal actions (`suspend`, `reject`, custodian removal, ledger-grant revoke) so the action is audited.
2. Keep read-only support/admin visibility available so the ticket can still be worked and the participant can still be helped.
3. Tell the participant what was suspended and why, in the ticket, without revealing another person's data.
4. Restore access only after the founder has reviewed the cause and the fix is confirmed; record the restoration in the ticket.

**Rolling back a change that is causing harm** (a release, a flag, a migration):

1. Stop the smallest unsafe action path first. Prefer a flag over a redeploy, a redeploy over a data change.
2. Disable live payment/signature/AI/provider entry points by flag if the harm touches them; they are all flag-controlled and default off.
3. Pause new charges: turn the affected live billing surface off by flag and keep affected pilot users on manual access while the rollback is in progress so no one is charged for a broken workflow.
4. Record the rollback action in the ticket and audit trail: what was disabled, when, by whom, and the participant impact.
5. Reverse a migration only with the founder's approval and only through the migration runner's documented reverse path; never by hand in the database.

**A reinstatement fee paid and later refunded or charged back does not reopen the debt.** The barn stays lifted and nothing re-restricts it (#960, lead rulings; the founder may change either). What the ledger does depends on how the fee was paid:

- **On a fee-only Checkout:** the reversal is recorded without counting against continuous membership.
- **On any invoice it shares with the plan** (a plan Checkout, or a pending fee billed on a renewal): the fee shares one charge with the plan, so the reversal can't be told from the plan's own. It counts against continuous membership, even a refund of only the fee. A chargeback there really is a membership reversal.

## 7b. Barn credit: a returned overpayment (`FINANCE_FEATURES=barn_credit`)

Off unless the switch names it. When a payment whose excess became the payer's barn credit comes back unpaid, a billing person records the return with `POST /api/invoices/{id}/barn-credit-surplus-returned`. There is no screen for barn credit yet.

1. **The return holds the credit first.** From then on nothing but that return can spend, refund or move it. It then undoes each use of that credit on the payer's other invoices, newest first (those invoices are open again), takes the credit, and records the return. If it stops partway, repeating the same request finishes it; another billing person may repeat it too.
2. **It is refused, changing nothing,** when some of that credit has already left the payer's wallet: refunded to the payer, or transferred to another person. Credit that has left the wallet is never taken back from anyone. Tell the founder; how to recover it is a founder decision that hasn't been made yet.
3. **"An application of this credit is still being recorded."** Someone used this credit on another invoice and the use was never finished or given back: the invoice was busy and the request was never repeated, or the request stopped. Only the person who made that use can repeat their same request (the same request id): it then either finishes or gives the credit back. Then repeat the return. The credit stays held meanwhile. If that person can't (they have left the barn, no longer hold its billing authority, or their account is suspended, deleted or disabled), a platform billing operator gives that use back: `POST /api/admin/billing/barn-credit/applications/{entry_id}/give-back`, with a reason and a record (the ticket). The entry id is in the return's refusal message ("entry …, invoice …"). It needs the step-up, is never done by the payer, and is refused, naming the person, while they can still repeat it themselves; ask them first. It also refuses a use that was recorded on its invoice, and refuses while that invoice is being updated; if that doesn't clear, hand it to engineering (section 8). The credit goes back to the payer's wallet; then repeat the return.
4. **Releasing a hold** (`POST /api/invoices/{id}/barn-credit-surplus-returned/release`): only when the payment did not come back after all (the bank cancelled its return and the payment stands), or the return can't be finished here. Never release a hold on a payment that really came back: the payer could then spend, move or refund that credit, and the return could no longer be recorded. A billing person, never the payer, gives a reason and a record. It is allowed only once no attempt has run for 15 minutes, and never after the credit was taken. Uses already undone stay undone and are listed in the answer and the audit row (one still being undone at that moment may be missing from the list). Repeating the return later holds the credit again.
5. **Known limit.** The 15 minutes aren't renewed while an attempt runs, so an attempt running longer than that can be released partway. Its next step then stops. Once the credit has been taken, release is always refused.

## 8. Engineering hand-off record

Every hand-off carries exactly these fields, nothing more:

- Ticket reference and severity.
- Reporter's role and facility (placeholder names).
- Device, platform, app version or web build.
- What they did, what happened, what they expected.
- Redacted evidence references.
- Suspected area (page, route, or feature module).

Engineering reports back on the ticket with the PR link and what changed; support tells the participant.

## 9. Weekly review

Each Friday the support owner gives the founder: tickets opened and resolved by severity, the oldest open ticket and why, the tickets waiting on the founder, any privacy incident, and the feature requests gathered. The feature usability report on the EquineSync Admin portal supplies the activity and failure counts per module.

## Staging mail and verification (21 Sep 2026)

Staging runs with `APP_ENV=production`, so it enforces email verification exactly as production does. Since Directive 21 it also sends real mail through its own Resend key (`RESEND_API_KEY_STAGING` in the vault, sender `EquineSync Staging <hello@equine-sync.com>`), so a tester who registers on staging receives the confirmation link. Consequences for support: any real address placed on a staging account receives mail from staging, so pilot participants' real addresses belong on production accounts only; the UAT mailboxes (`uat.*@equine-sync.com`) do not exist and are suppressed in Resend. If a verification mail is lost on production, the operator path is `backend/scripts/mark_email_verified.py --email <address> --reason "<why>"` run by the founder with the production connection string, which writes an `auth.email_verified.operator` audit entry. The mailer logs `[mailer] sent` or `[mailer] send failed` per message with the address masked; a message with neither line was never attempted.
