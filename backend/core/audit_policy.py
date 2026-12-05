"""core/audit_policy.py — the explicit audit-failure classification (P01-E, ADM-005, D-08).

Decision D-08 (Founder, 15 Oct 2026, accepted with amendments) names three
behaviours and requires every classification to be explicit:

* **FAIL_CLOSED_READS** — Assist customer-data reads: the audit row must be
  acknowledged before anything is disclosed (``audit.record_required``).
* **FAIL_CLOSED_ACTIONS** — explicitly identified money, messaging and
  critical actions: an intent row must be acknowledged before the action
  starts; an outcome row is linked by ``action_id`` (``audit.required_action``).
* **ROUTINE_READS** — the only routes allowed to fail open. Each one was
  checked against its real payload: aggregates, platform configuration, the
  operator's own identity, or the platform staff list; no per-customer record
  (R-420-05 moved ``alerts`` out of this set because its payload names
  customers and facilities). The portal shows the audit-degraded indication
  and failure count from ``/admin/portal/health`` when their rows are lost.
  Being a list or a report does not make a route routine.
* **UNRESOLVED** — every other privileged route. P01-E left 77 here, fail-open
  and counted in ``audit.health``; the Founder classified all 77 on 18 Oct 2026
  (D-08a) and P01-E2 implements them (the D-08a sets below), so the set is
  empty. ``UNCOVERED_PLATFORM_ROUTES`` names the platform-gated routes no
  P01-E router carries (F-PM-4); they are not classified here.

Paths are the full mounted paths. The tested boundary (AD-19) is: **every**
route the admin-portal router mounts, whatever its URL (so the #406 editor
adapters under ``/api/editor-sources/admin_*`` and ``/api/editor-commands/admin_*``
cannot escape the inventory), plus ``/api/admin/*`` and ``/api/seed`` on the
five other wired routers. The customer-tier routes those five routers also
carry (care schedules, reminders, provider reminder editors) are outside this
inventory by rule; they are not privileged routes.
"""
from __future__ import annotations

_ASSIST_READS = frozenset({
    ("GET", "/api/admin/portal/assist/search"),
    ("GET", "/api/admin/portal/assist/accounts/{user_id}"),
    ("GET", "/api/admin/portal/assist/horses/{horse_id}"),
    ("GET", "/api/admin/portal/assist/facilities/{barn_id}"),
})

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
    ("POST", "/api/admin/tenant-reset"),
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
}
_P01E_FAIL_CLOSED_ACTIONS = frozenset(_MONEY | _MESSAGING | _CRITICAL)
_P01E_ACTION_CLASS = {**{p: "money" for p in _MONEY}, **{p: "messaging" for p in _MESSAGING},
                      **{p: "critical" for p in _CRITICAL}}

_P01E_ROUTINE_READS = frozenset({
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
})


# ---------------------------------------------------------------------------
# P01-E2 (ADM-005 part 2): the 77 classes the Founder approved on 18 Oct 2026
# (D-08a; decisions/founder_decisions_2026-10-18/audit_route_classifications_approved.csv).
# Named here route by route, in the table's words, so the inventory test can hold
# this module to the approved table. The permission side of each route is the
# APG-01 permission matrix (APG-01_PERMISSION_MATRIX_D02_D05.csv); an audit
# class is not a permission.

# D-08a fail-closed reads (45): a sanitised access row is acknowledged before any
# customer, financial, support, security or operational receipt data leaves the
# server. core/audit_route.AuditedRoute writes that row (``admin.read.access``)
# for every route in GENERIC_ACCESS_ROWS once the handler has produced its
# response and before it is sent; a store that does not acknowledge turns the
# read into a 503 with nothing disclosed. The aggregate CSV export is included
# under the stricter export rule. Receipt GETs may reconcile stored
# acknowledgements or audit metadata, never replay the domain effect.
_D08A_FAIL_CLOSED_READS = frozenset({
    ("GET", "/api/admin/billing/barn-platform-fee/revenue"),
    ("GET", "/api/admin/billing/barns/{barn_id}/platform-fee"),
    ("GET", "/api/admin/billing/kyc/accounts"),
    ("GET", "/api/admin/billing/kyc/accounts/{kind}/{account_id}"),
    ("GET", "/api/admin/billing/operations/{operation_id}"),
    ("GET", "/api/admin/billing/practices/{practice_id}/fee-tier"),
    ("GET", "/api/admin/billing/provider-invoices"),
    ("GET", "/api/admin/billing/providers/{user_id}/fee-tier"),
    ("GET", "/api/admin/portal/activity"),
    ("GET", "/api/admin/portal/alerts"),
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
    ("GET", "/api/admin/retention/legal-holds"),
    ("GET", "/api/admin/retention/recovery/inventory"),
    ("GET", "/api/admin/retention/runs"),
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
    ("GET", "/api/editor-sources/admin_facility_editor"),
    ("GET", "/api/editor-sources/admin_facility_status_editor"),
    ("GET", "/api/editor-sources/admin_support_editor"),
    ("GET", "/api/editor-sources/admin_user_action_editor"),
})
GENERIC_ACCESS_ROWS = _D08A_FAIL_CLOSED_READS

# D-08a fail-closed actions (29, by the table's action subtype): an intent row is
# acknowledged before the mutation, the outcome is linked by action_id, before /
# after evidence is safe, uncertainty is reconciled; an alias shares the handler's
# contract; a retry never repeats an effect.
_D08A_ACTION_SUBTYPE = {
    ("PUT", "/api/admin/billing/barns/{barn_id}/platform-fee"): "financial_configuration",
    ("POST", "/api/admin/billing/kyc/accounts/{kind}/{account_id}/override"): "eligibility_override",
    ("POST", "/api/admin/billing/kyc/accounts/{kind}/{account_id}/review"): "administrative_mutation",
    ("POST", "/api/admin/billing/payouts/backfill"): "financial_reconciliation",
    ("PUT", "/api/admin/billing/practices/{practice_id}/fee-tier"): "financial_configuration",
    ("PUT", "/api/admin/billing/providers/{user_id}/fee-tier"): "financial_configuration",
    ("POST", "/api/admin/billing/resync"): "financial_reconciliation",
    ("POST", "/api/admin/billing/subscriptions/{subscription_id}/resync"): "financial_reconciliation",
    ("POST", "/api/admin/billing/webhook-events/{admin_ref}/note"): "administrative_mutation",
    ("PATCH", "/api/admin/portal/facilities/{barn_id}"): "administrative_mutation",
    ("POST", "/api/admin/portal/facilities/{barn_id}/reenable"): "access_change",
    ("POST", "/api/admin/portal/support/{ticket_ref}/assign"): "administrative_mutation",
    ("POST", "/api/admin/portal/support/{ticket_ref}/notes"): "administrative_mutation",
    ("POST", "/api/admin/portal/support/{ticket_ref}/status"): "administrative_mutation",
    ("POST", "/api/admin/portal/users/{user_id}/approve"): "access_change",
    ("POST", "/api/admin/portal/users/{user_id}/reactivate"): "access_change",
    ("POST", "/api/admin/portal/users/{user_id}/reject"): "access_change",
    ("POST", "/api/admin/portal/users/{user_id}/request-info"): "administrative_mutation",
    ("POST", "/api/admin/retention/recovery/rewrap"): "cryptographic_custody",
    ("POST", "/api/editor-commands/admin_facility_editor/edit"): "administrative_mutation",
    ("POST", "/api/editor-commands/admin_facility_status_editor/reenable"): "access_change",
    ("POST", "/api/editor-commands/admin_support_editor/assign"): "administrative_mutation",
    ("POST", "/api/editor-commands/admin_support_editor/notes"): "administrative_mutation",
    ("POST", "/api/editor-commands/admin_support_editor/status"): "administrative_mutation",
    ("POST", "/api/editor-commands/admin_user_action_editor/approve"): "access_change",
    ("POST", "/api/editor-commands/admin_user_action_editor/reactivate"): "access_change",
    ("POST", "/api/editor-commands/admin_user_action_editor/reject"): "access_change",
    ("POST", "/api/editor-commands/admin_user_action_editor/request-info"): "administrative_mutation",
    ("POST", "/api/seed"): "destructive_maintenance",
}
_D08A_FAIL_CLOSED_ACTIONS = frozenset(_D08A_ACTION_SUBTYPE)

# D-08a routine reads (3): static / default configuration with no customer
# record; they answer during an audit-write failure behind the existing degraded
# indication and failure count (the route class writes their fail-open access row).
_D08A_ROUTINE_READS = frozenset({
    ("GET", "/api/admin/billing/barn-platform-fee"),
    ("GET", "/api/admin/billing/fee-tiers"),
    ("GET", "/api/admin/retention/policy"),
})

FAIL_CLOSED_READS = _ASSIST_READS | _D08A_FAIL_CLOSED_READS
FAIL_CLOSED_ACTIONS = _P01E_FAIL_CLOSED_ACTIONS | _D08A_FAIL_CLOSED_ACTIONS
ACTION_CLASS = {**_P01E_ACTION_CLASS, **_D08A_ACTION_SUBTYPE}
ROUTINE_READS = _P01E_ROUTINE_READS | _D08A_ROUTINE_READS

# Emptied by P01-E2: the 77 routes P01-E named here were classified by the
# Founder (D-08a) and are implemented above. Kept as a name so a route that
# loses its class is a visible regression, never a silent one.
UNRESOLVED: frozenset = frozenset({
    # Added on main after D-08a (9 Nov 2026), each already on the D-03 step-up
    # inventory (core/privileged_session.py). Their audit class is a Founder
    # decision (D-08); until it is made they stay unresolved, as main has them.
    ("POST", "/api/admin/billing/kyc/accounts/{kind}/{account_id}/resync"),                # FF-33-R004, FINANCE_FEATURES=connect_resync
    ("POST", "/api/admin/billing/barn-credit/applications/{entry_id}/give-back"),          # FU-FIN-05, FINANCE_FEATURES=barn_credit
    # FF-33-R001 (added on main after D-08a): barn invoices (FINANCE_FEATURES=checkout_lookup) and provider
    # invoices (FINANCE_FEATURES=provider_checkout_lookup). Their writes already run under
    # audit.required_action; their Stripe reads and refusals come before the intent and write nothing.
    ("POST", "/api/admin/billing/invoices/{invoice_id}/checkout-lookup"),
    ("POST", "/api/admin/billing/provider-invoices/{invoice_id}/checkout-lookup"),
    # FF-33-R001, Q33 on #1670 (added on main after D-08a): the settle step for a checkout either lookup
    # bound, behind that lookup's switch. It records its intent and outcome once it has usable evidence.
    ("POST", "/api/admin/billing/invoices/{invoice_id}/checkout-settle"),
    ("POST", "/api/admin/billing/provider-invoices/{invoice_id}/checkout-settle"),
})

# The five routes outside the routers P01-E wires. Their routers carry neither
# the denial route class nor the fail-closed contract; the Founder assigned each
# its own packet on 19 Oct 2026 (D-08b): P01-E3 provider-invoices run (platform
# batch; Founder-only execution and a D-05 batch procedure enforced by P01-H
# first), P01-E4 Pulse visibility policy (a customer-domain gate: active
# facility-manager authority), P01-E5 trainer-package resync (Founder-only
# financial repair, P01-H first), P01-E6 guardian restriction create + withdraw
# (active-guardian authority; D-08b's atomic creation and stricter withdrawal
# contracts). Not changed by P01-E2.
OUTSIDE_P01E_ROUTERS = frozenset({
    ("POST", "/api/admin/provider-invoices/run"),           # routes/service_provider_payments.py: P01-E3
    ("PUT", "/api/pulse/visibility-policy"),                 # routes/pulse.py: P01-E4
    ("POST", "/api/admin/billing/trainer-package-purchases/{purchase_id}/resync"),  # routes/trainer_billing_packages.py: P01-E5
    ("POST", "/api/minor-contact-restrictions"),             # routes/minor_contact_restrictions.py: P01-E6
    ("POST", "/api/minor-contact-restrictions/{restriction_id}/withdraw"),           # P01-E6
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

# F-PM-4 (APG-01 permission matrix, 22 Oct 2026): platform-gated routes, or the
# platform branch of a product route, that no router P01-E wires carries. They
# are privileged (their gates are platform roles) but have no Founder audit
# class yet; behaviour unchanged, named so the coverage gap is visible. Their
# classification is a Founder decision (D-08 makes every class explicit) and is
# proposed in PACKET_P01-E2_ADM-005.md, not assumed here.
UNCOVERED_PLATFORM_ROUTES = frozenset({
    ("GET", "/api/admin/billing/overview"),                 # routes/admin_billing.py (legacy observability reads)
    ("GET", "/api/admin/billing/subscriptions"),
    ("GET", "/api/admin/billing/subscriptions/{subscription_id}"),
    ("GET", "/api/admin/billing/stuck-events"),
    ("GET", "/api/admin/billing/stuck-emails"),
    ("GET", "/api/admin/barns"),                            # routes/admin_billing.py
    ("POST", "/api/admin/users/{user_id}/grant-facility-access"),  # routes/admin_billing.py (critical access change)
    ("GET", "/api/admin/review-queue"),                     # routes/admin_review.py
    ("GET", "/api/admin/review-queue/history"),
    ("POST", "/api/admin/review-queue/{user_id}/approve"),  # the portal approve on a second path (F-06-10)
    ("POST", "/api/admin/review-queue/{user_id}/reject"),
    ("GET", "/api/minor-contact-restrictions"),             # platform branch only (existence; case reason)
    ("GET", "/api/pulse/today"),                             # platform branch only (global counts)
    ("POST", "/api/notifications/sms/proof-send"),          # notifications.py; on the D-03 step-up inventory (R-465-M01)
    ("POST", "/api/notifications/drain"),
    ("POST", "/api/editor-commands/notification_sms_proof/send"),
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
    if key in UNCOVERED_PLATFORM_ROUTES:
        return "uncovered"
    return "unclassified"
