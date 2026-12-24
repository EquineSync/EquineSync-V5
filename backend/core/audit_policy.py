"""core/audit_policy.py — the explicit audit-failure classification (P01-E, ADM-005, D-08).

Decision D-08 (Founder, 15 Oct 2026, accepted with amendments) names three
behaviours and requires every classification to be explicit:

* **FAIL_CLOSED_READS** — Assist customer-data reads: the audit row must be
  acknowledged before anything is disclosed (``audit.record_required``).
  D-08a (Founder, 18 Oct 2026) adds the reads its table classes
  FAIL_CLOSED_READ: the portal reads that return per-customer rows or the
  audit trail, the admin editor sources, billing and retention reads, and the
  admin editor-command receipts. The G1e ruling (14 Dec 2026) adds six admin
  billing reads main added after that table, and the G1f ruling (15 Dec 2026)
  the barn list by name. ``core/audit_route.AuditedRoute``
  writes their acknowledged access row (``GENERIC_ACCESS_ROWS`` below).
* **FAIL_CLOSED_ACTIONS** — explicitly identified money, messaging and
  critical actions: an intent row must be acknowledged before the action
  starts; an outcome row is linked by ``action_id`` (``audit.required_action``).
  The D-08a actions (``_D08A_ACTION_SUBTYPE``) join it one change at a time, each
  also under a durable identity (``core/admin_action_claims.py``).
* **ROUTINE_READS** — the only routes allowed to fail open. Each one was
  checked against its real payload: aggregates, platform configuration, the
  operator's own identity, or the platform staff list; no per-customer record
  (R-420-05 moved ``alerts`` out of this set because its payload names
  customers and facilities). The portal shows the audit-degraded indication
  and failure count from ``/admin/portal/health`` when their rows are lost.
  Being a list or a report does not make a route routine.
* **UNRESOLVED** — every other privileged route. Behaviour is unchanged by
  P01-E (fail-open, counted in ``audit.health``). The Founder classified the 77
  routes P01-E left here on 18 Oct 2026 (D-08a); a route stays in this set, with
  P01-E's behaviour, until the change that implements its class moves it out.
  The list is kept here so the gap is visible, not implied.

Paths are the full mounted paths. The tested boundary (AD-19) is: **every**
route the admin-portal router mounts, whatever its URL (so the #406 editor
adapters under ``/api/editor-sources/admin_*`` and ``/api/editor-commands/admin_*``
cannot escape the inventory), plus ``/api/admin/*`` on the other wired
routers. The customer-tier routes those routers also carry (care
schedules, reminders, provider reminder editors) are outside this inventory by
rule; they are not privileged routes.
"""
from __future__ import annotations

_ASSIST_READS = frozenset({
    ("GET", "/api/admin/portal/assist/search"),
    ("GET", "/api/admin/portal/assist/accounts/{user_id}"),
    ("GET", "/api/admin/portal/assist/horses/{horse_id}"),
    ("GET", "/api/admin/portal/assist/facilities/{barn_id}"),
})

# D-08a fail-closed reads: all 45 of the table's FAIL_CLOSED_READ routes (the 19 portal
# reads, the four admin editor sources, the 11 billing and retention reads, and the 11
# admin editor-command receipts). A sanitised access row is acknowledged before any customer, financial,
# support or security data leaves the server. core/audit_route.AuditedRoute
# writes that row (``admin.read.access``) for every route in GENERIC_ACCESS_ROWS
# once the handler has produced its response and before it is sent; a store that
# does not acknowledge turns the read into a 503 with nothing disclosed. The
# aggregate CSV export is included under the stricter export rule. Each handler
# keeps its own fail-open row; the access row is a second row, not a replacement.
_D08A_FAIL_CLOSED_READS = frozenset({
    ("GET", "/api/admin/portal/activity"),
    ("GET", "/api/admin/portal/alerts"),                  # R-420-05: names customers (admin_ref), facilities, actor emails
    ("GET", "/api/admin/portal/approvals"),
    ("GET", "/api/admin/portal/audit-logs"),
    ("GET", "/api/admin/portal/audit-logs/{audit_ref}"),
    ("GET", "/api/admin/portal/billing-events"),
    ("GET", "/api/admin/portal/dunning"),
    ("GET", "/api/admin/portal/facilities"),
    ("GET", "/api/admin/portal/facilities/{barn_id}"),
    ("GET", "/api/admin/portal/horses"),
    ("GET", "/api/admin/portal/horses/{horse_id}/ledger-summary"),
    ("GET", "/api/admin/portal/payments"),
    ("GET", "/api/admin/portal/reports/export.csv"),
    ("GET", "/api/admin/portal/subscriptions"),
    ("GET", "/api/admin/portal/subscriptions/{admin_ref}"),
    ("GET", "/api/admin/portal/support"),
    ("GET", "/api/admin/portal/support/{ticket_ref}"),
    ("GET", "/api/admin/portal/users"),
    ("GET", "/api/admin/portal/users/{user_id}"),
    # G1b: the four admin editor sources return the current record for review (a
    # person's email, support text, internal notes). Their record is named by the
    # `subject_id` query value; core/audit_route._QUERY_RESOURCES labels the row by it.
    ("GET", "/api/editor-sources/admin_facility_editor"),
    ("GET", "/api/editor-sources/admin_facility_status_editor"),
    ("GET", "/api/editor-sources/admin_support_editor"),
    ("GET", "/api/editor-sources/admin_user_action_editor"),
    # G1c: the billing and retention reads. Each returns a customer's or a provider's money,
    # payout, KYC or retention record. Their rows are labelled by core/audit_route's tables: a
    # path id by _RESOURCE_TYPES, the KYC account by _KIND_RESOURCES, the revenue report's
    # barn by _QUERY_RESOURCES; the five lists name no record.
    ("GET", "/api/admin/billing/barn-platform-fee/revenue"),
    ("GET", "/api/admin/billing/barns/{barn_id}/platform-fee"),
    ("GET", "/api/admin/billing/kyc/accounts"),
    ("GET", "/api/admin/billing/kyc/accounts/{kind}/{account_id}"),
    ("GET", "/api/admin/billing/operations/{operation_id}"),
    ("GET", "/api/admin/billing/practices/{practice_id}/fee-tier"),
    ("GET", "/api/admin/billing/provider-invoices"),
    ("GET", "/api/admin/billing/providers/{user_id}/fee-tier"),
    ("GET", "/api/admin/retention/legal-holds"),
    ("GET", "/api/admin/retention/recovery/inventory"),
    ("GET", "/api/admin/retention/runs"),
    # G1d: the admin editor-command receipts return the stored acknowledgement of an
    # approval, suspension, support change or facility change. Their row names the
    # request by its `request_id` path value, labelled by core/audit_route._TEMPLATE_RESOURCES
    # for these 11 templates only.
    ("GET", "/api/editor-commands/admin_facility_editor/edit/{request_id}"),
    ("GET", "/api/editor-commands/admin_facility_status_editor/disable/{request_id}"),
    ("GET", "/api/editor-commands/admin_facility_status_editor/reenable/{request_id}"),
    ("GET", "/api/editor-commands/admin_support_editor/assign/{request_id}"),
    ("GET", "/api/editor-commands/admin_support_editor/notes/{request_id}"),
    ("GET", "/api/editor-commands/admin_support_editor/status/{request_id}"),
    ("GET", "/api/editor-commands/admin_user_action_editor/approve/{request_id}"),
    ("GET", "/api/editor-commands/admin_user_action_editor/reactivate/{request_id}"),
    ("GET", "/api/editor-commands/admin_user_action_editor/reject/{request_id}"),
    ("GET", "/api/editor-commands/admin_user_action_editor/request-info/{request_id}"),
    ("GET", "/api/editor-commands/admin_user_action_editor/suspend/{request_id}"),
})

# G1e (approved 14 Dec 2026, the classification of the admin billing reads main added after
# the 18 Oct table; see "the routes main added after D-08a" above UNRESOLVED). Each returns
# subscriptions, whole billing_events rows, failed subscription emails with their recipients,
# or free periods (comped subscription rows with an end), so each is a fail-closed read as the
# table's billing reads are. The two that open one record name it by `subscription_id`
# (core/audit_route._RESOURCE_TYPES); the four lists name none, as the table's lists do.
_G1E_FAIL_CLOSED_READS = frozenset({
    ("GET", "/api/admin/billing/subscriptions"),
    ("GET", "/api/admin/billing/subscriptions/{subscription_id}"),
    ("GET", "/api/admin/billing/stuck-events"),
    ("GET", "/api/admin/billing/stuck-emails"),
    ("GET", "/api/admin/billing/free-periods"),
    ("GET", "/api/admin/billing/free-periods/{subscription_id}"),
})
# G1f (approved 15 Dec 2026): the barn list by name returns the ids and names of customers' barns, so
# it is a fail-closed read as the portal's facilities list is. It names no record; its handler writes a
# second, fail-open row with the number returned, as that list's does.
_G1F_FAIL_CLOSED_READS = frozenset({
    ("GET", "/api/admin/barns"),
})
GENERIC_ACCESS_ROWS = _D08A_FAIL_CLOSED_READS | _G1E_FAIL_CLOSED_READS | _G1F_FAIL_CLOSED_READS

# D-08a routine reads: static or default configuration with no customer record.
# AuditedRoute writes the same access row for them fail-open (G1c): a lost row is
# counted in audit.health and the configuration is still shown. They are part of
# ROUTINE_READS below.
_D08A_ROUTINE_READS = frozenset({
    ("GET", "/api/admin/billing/barn-platform-fee"),
    ("GET", "/api/admin/billing/fee-tiers"),
    ("GET", "/api/admin/retention/policy"),
})

# G1e (approved 14 Dec 2026): the billing overview returns counts and totals only (its recurring
# revenue is summarised and the rows dropped; trials ending is a count), so it is a routine read
# with the same fail-open access row.
_G1E_ROUTINE_READS = frozenset({
    ("GET", "/api/admin/billing/overview"),
})
# The routine reads AuditedRoute writes a fail-open access row for.
ROUTINE_ACCESS_ROWS = _D08A_ROUTINE_READS | _G1E_ROUTINE_READS

FAIL_CLOSED_READS = _ASSIST_READS | GENERIC_ACCESS_ROWS

# money
_MONEY = {
    ("POST", "/api/admin/billing/subscriptions/{subscription_id}/refund"),
    ("POST", "/api/admin/billing/subscriptions/{subscription_id}/void"),
    ("POST", "/api/admin/billing/subscriptions/{subscription_id}/credit"),
    ("POST", "/api/admin/billing/provider-invoices/{invoice_id}/void"),
    ("POST", "/api/admin/billing/provider-invoices/{invoice_id}/refund"),
    ("POST", "/api/admin/billing/dunning/tick"),          # may charge a reinstatement fee (F-06-1)
}
# messaging
_MESSAGING = {
    ("POST", "/api/admin/subscriptions/email-pass"),       # sends customer mail (F-06-1)
    ("POST", "/api/admin/care-reminders/run"),
    ("POST", "/api/admin/billing/kyc/reminders/run"),
}
# critical (permission gates unchanged; D-02 / D-05 are separate decisions)
_CRITICAL = {
    ("POST", "/api/admin/retention/run"),                 # apply runs; dry runs are AC-06-10b (unresolved)
    ("POST", "/api/admin/retention/legal-holds"),
    ("POST", "/api/admin/retention/legal-holds/{hold_id}/lift"),
    ("POST", "/api/admin/portal/users/{user_id}/suspend"),
    ("POST", "/api/admin/portal/facilities/{barn_id}/disable"),
    # the #406 editor-command aliases of the two critical portal actions: the adapter
    # calls the same wrapped handler, so the intent/outcome rows and refusal apply
    ("POST", "/api/editor-commands/admin_user_action_editor/suspend"),
    ("POST", "/api/editor-commands/admin_facility_status_editor/disable"),
    # reconciliation of an uncertain money operation writes the ledger (no new provider effect)
    ("POST", "/api/admin/billing/operations/{operation_id}/reconcile"),
    # a comped plan gives a workspace a paid plan free of charge, or takes it away (core/comped_plans.py)
    ("POST", "/api/admin/billing/comps"),
    ("POST", "/api/admin/billing/comps/{subscription_id}/end"),
    # a free period is a comp with an end (core/free_periods.py): giving one, moving its end, ending it
    ("POST", "/api/admin/billing/free-periods"),
    ("POST", "/api/admin/billing/free-periods/{subscription_id}/end-date"),
    ("POST", "/api/admin/billing/free-periods/{subscription_id}/end"),
    # an account set up with a free period, and its set-password link sent again (free-period slice 2)
    ("POST", "/api/admin/billing/free-periods/set-up"),
    ("POST", "/api/admin/billing/free-periods/{subscription_id}/set-up-link"),
}
_P01E_FAIL_CLOSED_ACTIONS = frozenset(_MONEY | _MESSAGING | _CRITICAL)
_P01E_ACTION_CLASS = {**{p: "money" for p in _MONEY}, **{p: "messaging" for p in _MESSAGING},
                      **{p: "critical" for p in _CRITICAL}}

# D-08a fail-closed actions, by the approved table's action subtype: an intent row is
# acknowledged before the mutation, the outcome is linked by action_id, and a retry under
# the same key never repeats the effect (core/admin_action_claims.py). A route joins this
# table in the change that puts its handler behind the runner; until then it stays in
# UNRESOLVED below.
_D08A_ACTION_SUBTYPE = {
    ("POST", "/api/admin/billing/webhook-events/{admin_ref}/note"): "administrative_mutation",
    ("PUT", "/api/admin/billing/providers/{user_id}/fee-tier"): "financial_configuration",
    ("PUT", "/api/admin/billing/practices/{practice_id}/fee-tier"): "financial_configuration",
    ("PUT", "/api/admin/billing/barns/{barn_id}/platform-fee"): "financial_configuration",
    ("POST", "/api/admin/billing/kyc/accounts/{kind}/{account_id}/review"): "administrative_mutation",
    ("POST", "/api/admin/billing/kyc/accounts/{kind}/{account_id}/override"): "eligibility_override",
    ("POST", "/api/admin/billing/payouts/backfill"): "financial_reconciliation",
    ("POST", "/api/admin/billing/resync"): "financial_reconciliation",
    ("POST", "/api/admin/billing/subscriptions/{subscription_id}/resync"): "financial_reconciliation",
    # P-a: the KYC account resync, classed by decision 3 of the 17 Dec 2026 admin plan (fail closed, with the blocked
    # message), not by the 18 Oct table, which has no row for it. Its subtype is that table's own: it reads Stripe and
    # writes local payout-eligibility records, with no provider write and no money movement, as the resyncs above.
    ("POST", "/api/admin/billing/kyc/accounts/{kind}/{account_id}/resync"): "financial_reconciliation",
    # G4: the three support ticket writes and their editor commands, which run the same handlers.
    ("POST", "/api/admin/portal/support/{ticket_ref}/status"): "administrative_mutation",
    ("POST", "/api/admin/portal/support/{ticket_ref}/assign"): "administrative_mutation",
    ("POST", "/api/admin/portal/support/{ticket_ref}/notes"): "administrative_mutation",
    ("POST", "/api/editor-commands/admin_support_editor/status"): "administrative_mutation",
    ("POST", "/api/editor-commands/admin_support_editor/assign"): "administrative_mutation",
    ("POST", "/api/editor-commands/admin_support_editor/notes"): "administrative_mutation",
    # G5: the facility edit and re-enable and their editor commands, which run the same handlers.
    # The disable and its command were already critical actions (above) and keep that class.
    ("PATCH", "/api/admin/portal/facilities/{barn_id}"): "administrative_mutation",
    ("POST", "/api/admin/portal/facilities/{barn_id}/reenable"): "access_change",
    ("POST", "/api/editor-commands/admin_facility_editor/edit"): "administrative_mutation",
    ("POST", "/api/editor-commands/admin_facility_status_editor/reenable"): "access_change",
    # G6: the reactivate and its editor command, which runs the same handler. The suspend and its
    # command were already critical actions (above) and keep that class.
    ("POST", "/api/admin/portal/users/{user_id}/reactivate"): "access_change",
    ("POST", "/api/editor-commands/admin_user_action_editor/reactivate"): "access_change",
    # G7: the private-recovery key rewrap, an apply run only (a dry run changes nothing and writes no
    # intent). Its class is the approved table's (docs/admin_portal/APG-01_PERMISSION_MATRIX_D02_D05.csv:123).
    ("POST", "/api/admin/retention/recovery/rewrap"): "cryptographic_custody",
}
FAIL_CLOSED_ACTIONS = _P01E_FAIL_CLOSED_ACTIONS | frozenset(_D08A_ACTION_SUBTYPE)
ACTION_CLASS = {**_P01E_ACTION_CLASS, **_D08A_ACTION_SUBTYPE}

ROUTINE_READS = frozenset({
    ("GET", "/api/admin/portal/me"),
    ("GET", "/api/admin/portal/health"),                  # no audit row by design
    ("GET", "/api/admin/portal/kpis"),
    ("GET", "/api/admin/portal/subscription-health"),
    ("GET", "/api/admin/portal/reports/usage"),
    ("GET", "/api/admin/portal/reports/subscriptions"),
    ("GET", "/api/admin/portal/reports/facilities"),
    ("GET", "/api/admin/portal/integrations"),
    ("GET", "/api/admin/portal/integrations/{slug}"),
    ("GET", "/api/admin/portal/settings"),
    ("GET", "/api/admin/portal/platform-roles"),
    ("GET", "/api/admin/portal/assist/features"),
    ("GET", "/api/admin/portal/assist/naming"),           # no audit row by design
}) | ROUTINE_ACCESS_ROWS

# Named, not implied. Unchanged by P01-E. The D-08a routes among them keep that behaviour until their
# class is implemented; the routes main added after D-08a need a Founder classification.
UNRESOLVED = frozenset({
    # (the portal reads that return per-customer rows or the audit trail are D-08a fail-closed reads, above)
    # portal mutations not in the critical list (user-state and configuration changes)
    ("POST", "/api/admin/portal/users/{user_id}/approve"),
    ("POST", "/api/admin/portal/users/{user_id}/reject"),
    ("POST", "/api/admin/portal/users/{user_id}/request-info"),
    # outside the portal: reads F-06-5 names, and mutations that are neither money, messaging nor critical
    # FF-33-R001: barn invoices (PR 1, FINANCE_FEATURES=checkout_lookup) and provider invoices (PR 3, its own switch,
    # FINANCE_FEATURES=provider_checkout_lookup).
    # Not in the Founder's D-08 classification, so listed here; each route is already fail-closed for its
    # writes (audit.required_action: no intent row, no write). Its reads of Stripe and its refusals come
    # before the intent and write nothing.
    ("POST", "/api/admin/billing/invoices/{invoice_id}/checkout-lookup"),
    ("POST", "/api/admin/billing/provider-invoices/{invoice_id}/checkout-lookup"),
    # FF-33-R001, Q33 on #1670: the settle step for a checkout either lookup bound, behind that lookup's switch.
    # A refused precondition or an unreadable initial Stripe record precedes the audit intent. A succeeded PaymentIntent
    # needs a readable latest charge. Once the step has usable evidence, it records its intent and outcome.
    # The final destination/charge read occurs inside that action. A refund, dispute or unreadable final charge
    # records a refused outcome and leaves the invoice, fee and claim unchanged.
    ("POST", "/api/admin/billing/invoices/{invoice_id}/checkout-settle"),
    ("POST", "/api/admin/billing/provider-invoices/{invoice_id}/checkout-settle"),
    # FF-33-R001 PR 5, Q4 on #1670: the release step on Stripe's complete negative answer, behind each lookup's switch.
    # Its refusals and its reads of Stripe come before the intent and write nothing; the release and its row are
    # written in one transaction inside the action, whose outcome is refused when the invoice moved meanwhile.
    ("POST", "/api/admin/billing/invoices/{invoice_id}/checkout-release"),
    ("POST", "/api/admin/billing/provider-invoices/{invoice_id}/checkout-release"),
    ("POST", "/api/admin/billing/barn-credit/applications/{entry_id}/give-back"),  # FU-FIN-05, FINANCE_FEATURES=barn_credit
    # (A free period's two reads are G1e fail-closed reads, above, as the subscription reads beside them are.)
    # #406 editor-command adapters on the portal router (R-420-04). The four source
    # reads (G1b) and the 11 receipts (G1d) are fail-closed reads now, above; the
    # command aliases below call the same portal handlers, which are themselves
    # unresolved (not money, messaging or critical).
    ("POST", "/api/editor-commands/admin_user_action_editor/approve"),
    ("POST", "/api/editor-commands/admin_user_action_editor/reject"),
    ("POST", "/api/editor-commands/admin_user_action_editor/request-info"),
})

# Privileged routes on routers P01-E does not touch (their routers are not
# wired for the denial route class and their actions are not wrapped). Named
# so the gap is explicit; each needs a Founder classification and a packet.
OUTSIDE_P01E_ROUTERS = frozenset({
    ("POST", "/api/admin/provider-invoices/run"),           # routes/service_provider_payments.py (messaging?)
    ("PUT", "/api/pulse/visibility-policy"),                 # routes/pulse.py (configuration)
    ("POST", "/api/admin/billing/trainer-package-purchases/{purchase_id}/resync"),  # routes/trainer_billing_packages.py
    ("POST", "/api/minor-contact-restrictions"),             # routes/minor_contact_restrictions.py (platform or barn admin)
    ("POST", "/api/minor-contact-restrictions/{restriction_id}/withdraw"),
    # routes/provider_credentials.py (#546, FF-27-R002), behind PROVIDER_FEATURES=credentials.
    # The queue and item reads name providers; the decision changes a provider's
    # verified standing; it is on the D-03 step-up inventory (access_change,
    # Founder decision 25 Oct 2026) and steps up in its handler too. Its audit
    # row is the plain fail-open audit.record after the write.
    # routes/digests.py (#1152): a pass emails every barn's owners, for super_admin and platform_admin, with a step-up
    # (D-03, lead, 4 Nov 2026). Its audit row is the plain fail-open audit.record after the pass.
    ("POST", "/api/admin/digest/run-now"),
    ("POST", "/api/admin/weekly-recap/run-now"),
    ("GET", "/api/admin/provider-credentials"),
    ("GET", "/api/admin/provider-credentials/{credential_id}"),
    ("POST", "/api/admin/provider-credentials/{credential_id}/decision"),
    # Q24-3 (the lead, 15 Nov 2026): a super admin reopens a final decline. It is on the D-03 step-up inventory
    # (access_change; the lead's ruling, 24 Nov 2026) and steps up in its handler too. Its audit row is the plain
    # fail-open audit.record after the write.
    ("POST", "/api/admin/provider-credentials/{credential_id}/reopen"),
    # routes/identity_duplicates.py (FF-02-R008), behind IDENTITY_FEATURES=duplicate_review.
    # Reads name candidate accounts; the decision records keep-separate or an alias
    # plan (no account is changed) and steps up in its handler. The D-02 role set
    # and a D-03 step-up inventory entry await a Founder classification. Audit rows
    # are the plain fail-open audit.record after each write.
    ("GET", "/api/admin/identity/duplicate-cases"),
    ("POST", "/api/admin/identity/duplicate-cases"),
    ("GET", "/api/admin/identity/duplicate-cases/{case_id}"),
    ("POST", "/api/admin/identity/duplicate-cases/{case_id}/evidence"),
    ("POST", "/api/admin/identity/duplicate-cases/{case_id}/decision"),
    ("POST", "/api/admin/identity/duplicate-cases/{case_id}/challenge"),
    ("POST", "/api/admin/identity/duplicate-cases/{case_id}/withdraw"),
    # routes/birthdate_corrections.py (lead, 9 Nov 2026), behind IDENTITY_FEATURES=birthdate_required.
    # Platform admins; steps up in its handler before any read and writes a required audit row
    # (audit.record_required, the change put back if it fails) with the old and new date, the
    # reason and any evidence note. The D-02 class and a D-03 inventory entry await a Founder
    # classification, as for break-glass below.
    ("POST", "/api/admin/identity/birthdate-corrections/{user_id}"),
    # Its rider-record sibling (founder 23-1, #1504's follow-up): unswitched, the same roles, step-up and required
    # audit row (old and new date and band, reason, evidence note).
    ("POST", "/api/admin/identity/birthdate-corrections/riders/{rider_id}"),
    # routes/break_glass.py (FF-42-R006), behind IDENTITY_FEATURES=break_glass. Super_admin
    # only; opening a grant steps up in its handler and writes a required audit row
    # (audit.record_required) before it returns. The D-02 class and a D-03 inventory
    # entry await a Founder classification, as for the duplicate-review routes.
    ("GET", "/api/admin/break-glass/grants"),
    ("POST", "/api/admin/break-glass/grants"),
    ("POST", "/api/admin/break-glass/grants/{grant_id}/close"),
    ("POST", "/api/admin/break-glass/grants/{grant_id}/review"),
    # routes/provider_directory.py (FF-27-R003/R005/R011), behind PROVIDER_FEATURES=directory
    # (reviews also need directory_reviews); off through the pilot. The queue names
    # providers; held-review reads show review text and author ids; the decision,
    # restrict and lift change a provider's public standing and step up in their
    # handlers. Roles (founder, Q24-1, 15 Nov 2026): super_admin, platform_admin and
    # support_admin read the queue; only super_admin and platform_admin decide. A
    # D-03 step-up inventory entry awaits a Founder classification. Audit rows are the
    # plain fail-open audit.record after each write.
    ("GET", "/api/admin/provider-directory/queue"),
    ("POST", "/api/admin/provider-directory/versions/{version_id}/decision"),
    ("POST", "/api/admin/provider-directory/listings/{listing_id}/restrict"),
    ("POST", "/api/admin/provider-directory/listings/{listing_id}/lift"),
    ("GET", "/api/admin/provider-directory/listings/{listing_id}/reviews"),
    # FF-27-R005: publishing or rejecting a held review changes what search shows of a provider; it steps up in
    # its handler, like the decisions above, and awaits the same Founder classification.
    ("POST", "/api/admin/provider-directory/reviews/{review_id}/decision"),
    # FF-27-R011: deciding an appeal can lift a restriction or publish a review; it steps up in its handler too.
    ("POST", "/api/admin/provider-directory/appeals/{appeal_id}/decision"),
    # routes/pilot_close_scorecard.py (FF-45-R006), behind PROVIDER_FEATURES=pilot_scorecard.
    # A read-only scorecard for super_admin and platform_admin over the FD-2026-09-20-19
    # close-of-pilot criteria; it lists open support tickets (admin_ref, scrubbed subject,
    # severity, never their bodies). Nothing is written but its audit row, the plain
    # fail-open audit.record (counts only). The D-02 role set awaits a Founder
    # classification.
    ("GET", "/api/admin/pilot-close-scorecard"),
    # routes/provider_referrals.py (FF-27-R006), behind PROVIDER_FEATURES=referrals. One trigger
    # pass over waiting referrals for super_admin and platform_admin: it asks Finance to grant
    # each side of a referral that qualified (core/referral_credit.grant, itself behind
    # FINANCE_FEATURES=referral_credit). Its audit row is the plain fail-open audit.record with
    # the pass counts. The D-02 role set awaits a Founder classification.
    ("POST", "/api/admin/referrals/run"),
    # routes/provider_succession.py (FF-46-R009, section C.4), behind PROVIDER_FEATURES=succession.
    # One pass for super_admin and platform_admin that ends each departing provider's own grants
    # once their handover date has come (ledger revokes write their own audit rows); the plain
    # fail-open audit.record holds the pass counts. The D-02 role set awaits a Founder
    # classification.
    ("POST", "/api/admin/provider-successions/run"),
    # routes/provider_dormancy.py (FF-46-R009, section A), behind PROVIDER_FEATURES=dormancy.
    # One pass for super_admin and platform_admin (the daily job, on demand): it marks providers
    # quiet for 365 days dormant, withdraws their listing, closes openings they made and tells
    # owners; it revokes nothing. The plain fail-open audit.record holds the pass counts. The
    # D-02 role set awaits a Founder classification.
    ("POST", "/api/admin/provider-dormancy/run"),
    # routes/testimonial_consents.py (FF-45-R005), behind PROVIDER_FEATURES=testimonial_consents.
    # Super_admin and platform_admin record a testimonial consent request for one person,
    # read them, check whether a use is covered, withdraw an unsigned request and record a
    # revocation given elsewhere. Reads name the person, the testimonial and a minor's
    # guardians. No step-up (nothing changes access or standing). The D-02 role set and any
    # D-03 entry await a Founder classification. Audit rows are the plain fail-open
    # audit.record after each write.
    ("POST", "/api/admin/testimonial-consents"),
    ("GET", "/api/admin/testimonial-consents"),
    ("GET", "/api/admin/testimonial-consents/{consent_id}"),
    ("GET", "/api/admin/testimonial-consents/{consent_id}/usable"),
    ("POST", "/api/admin/testimonial-consents/{consent_id}/withdraw"),
    ("POST", "/api/admin/testimonial-consents/{consent_id}/revoke"),
})

ALL_CLASSIFIED = FAIL_CLOSED_READS | FAIL_CLOSED_ACTIONS | ROUTINE_READS | UNRESOLVED


def classify(method: str, path: str) -> str:
    key = (method.upper(), path)
    if key in FAIL_CLOSED_READS:
        return "fail_closed_read"
    if key in FAIL_CLOSED_ACTIONS:
        return f"fail_closed_action:{ACTION_CLASS[key]}"
    if key in ROUTINE_READS:
        return "routine_read"
    if key in UNRESOLVED:
        return "unresolved"
    if key in OUTSIDE_P01E_ROUTERS:
        return "outside_p01e"
    return "unclassified"
