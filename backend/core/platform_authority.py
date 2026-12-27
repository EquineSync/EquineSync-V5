"""Who may run each platform route: APG-01's P01-H in one table (FF-42-R001, design note #1673).

Each entry is keyed ``METHOD path`` exactly as in
``docs/admin_portal/APG-01_PERMISSION_MATRIX_D02_D05.csv`` and records that
matrix's target, before any D-04 delegation:

- ``execute``: the platform roles that may run the route once P01-H enforces it.
  For the 68 rows the matrix lists as changes, that is not today's gate;
- ``apply``: where the matrix gives a route's apply step roles of its own (the
  retention run), the roles that may apply;
- ``eligible``: the roles a later recorded D-04 delegation may add (ADM-031), as
  each row records them. This grants nothing: no delegation exists, so these
  roles do not run the route. Three repair rows record none;
- ``scoped``: roles that pass but see a narrower scope, which the route applies;
- ``section``: for a read, the ``SECTION_CAPABILITIES`` key it follows, so the map
  the portal shows will be the map the server enforces;
- ``non_production_only``: the matrix keeps the route out of production. No
  route is marked so today: the two that were, the seed and the tenant reset,
  are retired.

Conditions the matrix adds beyond roles stay with each route: a step-up, a
hold's own release authority, a case reason, a dry run with no apply authority.

It covers every route P01-H gates. P01-H's product routes, which it doesn't
gate, the retired routes and rows other packets own are not in it.

``backend/tests/test_platform_authority_records.py`` holds this table, the matrix
and its companion document to one another.

Enforcement, group by group, behind ``IDENTITY_FEATURES=platform_role_matrix``:

- H1 (``H1``): the 26 read and double-gate rows. Each of those routes asks
  ``roles(key, today)`` for the roles its own gate checks. With the switch on,
  that is the entry's ``execute`` set; with it off, it is ``today``, the route's
  own set, unchanged. With the switch on, the legacy routes' barn-role gate
  (``admin:access``) no longer applies (``barn_role_gate_applies``), so the
  platform role alone decides.
- H2 (``H2``): the 15 critical-access, editor-alias and retention-run rows, the
  same way. The retention run's apply asks ``roles(key, today, step="apply")``
  for the entry's ``apply`` set. An editor alias's command gate asks with its
  own row (``core.admin_editor_commands.command_roles``), which records the same
  roles as its canonical handler's (F-PM-2; a test holds the two rows equal);
  its source and receipt reads keep the adapter's roles, as their rows record.
- H3 (``H3``): the 27 money-action, financial-repair, financial-policy-and-batch
  and KYC-and-reminder rows, the same way. Each asks only for its ``execute``
  set: a role the row records as ``eligible`` runs nothing, as above.
- ``ENFORCED`` is H1, H2 and H3: every one of the change table's 68 rows. A
  route outside it keeps the gate it has, and may not ask ``roles``.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from types import MappingProxyType
from typing import Mapping, Optional, Sequence, Tuple

from fastapi import Depends

from core.permissions import PLATFORM_ROLES as _PLATFORM_ROLES
from core.permissions import require

ENV_VAR = "IDENTITY_FEATURES"
FEATURE = "platform_role_matrix"

PLATFORM_ROLES = frozenset(_PLATFORM_ROLES)

# The matrix's role codes.
_CODES = {"SA": "super_admin", "PA": "platform_admin", "SUP": "support_admin",
          "BA": "billing_admin", "AUD": "read_only_auditor"}


@dataclass(frozen=True)
class Authority:
    execute: frozenset
    apply: Optional[frozenset] = None
    eligible: frozenset = frozenset()
    scoped: frozenset = frozenset()
    section: Optional[str] = None
    non_production_only: bool = False


def _roles(codes: str) -> frozenset:
    return frozenset(_CODES[c] for c in codes.split())


def _a(execute: str, *, apply: Optional[str] = None, eligible: str = "", scoped: str = "",
       section: Optional[str] = None, non_production_only: bool = False) -> Authority:
    return Authority(execute=_roles(execute), apply=None if apply is None else _roles(apply),
                     eligible=_roles(eligible), scoped=_roles(scoped), section=section,
                     non_production_only=non_production_only)


# In the matrix's row order.
AUTHORITY: Mapping[str, Authority] = MappingProxyType({
    "GET /api/admin/portal/me": _a("SA PA SUP BA AUD", section="dashboard"),
    "GET /api/admin/portal/health": _a("SA PA SUP BA AUD", section="dashboard"),
    "GET /api/admin/portal/kpis": _a("SA PA SUP BA AUD", section="dashboard"),
    "GET /api/admin/portal/subscription-health": _a("SA PA SUP BA AUD", section="dashboard"),
    "GET /api/admin/portal/activity": _a("SA PA SUP BA AUD", section="dashboard"),
    "GET /api/admin/portal/platform-roles": _a("SA AUD", section="platform_roles"),
    "GET /api/admin/portal/users": _a("SA PA SUP AUD", section="users"),
    "GET /api/admin/portal/users/{user_id}": _a("SA PA SUP AUD", section="users"),
    "GET /api/admin/portal/approvals": _a("SA PA", section="approvals"),
    "POST /api/admin/portal/users/{user_id}/approve": _a("SA"),
    "POST /api/admin/portal/users/{user_id}/reject": _a("SA"),
    "POST /api/admin/portal/users/{user_id}/request-info": _a("SA PA SUP"),
    "POST /api/admin/portal/users/{user_id}/suspend": _a("SA"),
    "POST /api/admin/portal/users/{user_id}/reactivate": _a("SA"),
    "GET /api/admin/portal/facilities": _a("SA PA SUP", section="facilities"),
    "GET /api/admin/portal/facilities/{barn_id}": _a("SA PA SUP", section="facilities"),
    "PATCH /api/admin/portal/facilities/{barn_id}": _a("SA PA"),
    "POST /api/admin/portal/facilities/{barn_id}/disable": _a("SA"),
    "POST /api/admin/portal/facilities/{barn_id}/reenable": _a("SA"),
    "GET /api/admin/portal/horses": _a("SA PA SUP", section="horses"),
    "GET /api/admin/portal/horses/{horse_id}/ledger-summary": _a("SA PA SUP", section="horses"),
    "GET /api/admin/portal/subscriptions": _a("SA PA SUP BA AUD", section="subscriptions"),
    "GET /api/admin/portal/subscriptions/{admin_ref}": _a("SA PA SUP BA AUD", section="subscriptions"),
    "GET /api/admin/portal/billing-events": _a("SA PA BA AUD", section="billing"),
    "GET /api/admin/portal/payments": _a("SA PA BA AUD", section="billing"),
    "GET /api/admin/portal/dunning": _a("SA PA BA AUD", section="billing"),
    "GET /api/admin/portal/audit-logs": _a("SA PA SUP BA AUD", scoped="BA", section="audit_logs"),
    "GET /api/admin/portal/audit-logs/{audit_ref}": _a("SA PA SUP BA AUD", scoped="BA", section="audit_logs"),
    "GET /api/admin/portal/support": _a("SA PA SUP", section="support"),
    "GET /api/admin/portal/support/{ticket_ref}": _a("SA PA SUP", section="support"),
    "POST /api/admin/portal/support/{ticket_ref}/status": _a("SA PA SUP"),
    "POST /api/admin/portal/support/{ticket_ref}/assign": _a("SA PA SUP"),
    "POST /api/admin/portal/support/{ticket_ref}/notes": _a("SA PA SUP"),
    "GET /api/admin/portal/alerts": _a("SA PA SUP BA", scoped="BA", section="alerts"),
    "GET /api/admin/portal/reports/usage": _a("SA PA SUP BA AUD", section="reports"),
    "GET /api/admin/portal/reports/subscriptions": _a("SA PA SUP BA AUD", section="reports"),
    "GET /api/admin/portal/reports/facilities": _a("SA PA SUP BA AUD", section="reports"),
    "GET /api/admin/portal/reports/export.csv": _a("SA PA BA AUD"),
    "GET /api/admin/portal/integrations": _a("SA PA BA AUD", section="integrations"),
    "GET /api/admin/portal/integrations/{slug}": _a("SA PA BA AUD", section="integrations"),
    "GET /api/admin/portal/settings": _a("SA PA", section="settings"),
    "GET /api/admin/portal/assist/search": _a("SA PA SUP", section="assist"),
    "GET /api/admin/portal/assist/accounts/{user_id}": _a("SA PA SUP", section="assist"),
    "GET /api/admin/portal/assist/horses/{horse_id}": _a("SA PA SUP", section="assist"),
    "GET /api/admin/portal/assist/facilities/{barn_id}": _a("SA PA SUP", section="assist"),
    "GET /api/admin/portal/assist/features": _a("SA PA SUP BA AUD", section="features"),
    "GET /api/admin/portal/assist/naming": _a("SA PA SUP BA AUD", section="features"),
    "GET /api/admin/billing/overview": _a("SA PA BA AUD", section="billing"),
    "GET /api/admin/billing/subscriptions": _a("SA PA BA AUD", section="billing"),
    "GET /api/admin/billing/subscriptions/{subscription_id}": _a("SA PA BA AUD", section="billing"),
    "GET /api/admin/billing/stuck-events": _a("SA PA BA AUD", section="billing"),
    "GET /api/admin/billing/stuck-emails": _a("SA PA BA AUD", section="billing"),
    "GET /api/admin/barns": _a("SA PA SUP"),
    "POST /api/admin/subscriptions/email-pass": _a("SA PA BA"),
    "GET /api/admin/review-queue": _a("SA PA SUP"),
    "GET /api/admin/review-queue/history": _a("SA PA SUP"),
    "POST /api/admin/review-queue/{user_id}/approve": _a("SA"),
    "POST /api/admin/review-queue/{user_id}/reject": _a("SA"),
    "GET /api/admin/retention/policy": _a("SA PA SUP BA AUD"),
    "GET /api/admin/retention/runs": _a("SA PA AUD"),
    "POST /api/admin/retention/run": _a("SA PA", apply="SA"),
    "GET /api/admin/retention/legal-holds": _a("SA PA SUP AUD"),
    "POST /api/admin/retention/legal-holds": _a("SA"),
    "POST /api/admin/retention/legal-holds/{hold_id}/lift": _a("SA"),
    "POST /api/admin/billing/payouts/backfill": _a("SA"),
    "POST /api/admin/billing/resync": _a("SA", eligible="PA BA"),
    "POST /api/admin/billing/webhook-events/{admin_ref}/note": _a("SA PA BA"),
    "POST /api/admin/billing/subscriptions/{subscription_id}/resync": _a("SA", eligible="PA BA"),
    "POST /api/admin/billing/subscriptions/{subscription_id}/refund": _a("SA", eligible="BA"),
    "POST /api/admin/billing/subscriptions/{subscription_id}/void": _a("SA", eligible="BA"),
    "POST /api/admin/billing/subscriptions/{subscription_id}/credit": _a("SA", eligible="BA"),
    "POST /api/admin/billing/provider-invoices/{invoice_id}/void": _a("SA", eligible="BA"),
    "POST /api/admin/billing/provider-invoices/{invoice_id}/refund": _a("SA", eligible="BA"),
    "GET /api/admin/billing/provider-invoices": _a("SA PA BA AUD", section="billing"),
    "POST /api/admin/billing/dunning/tick": _a("SA"),
    "GET /api/admin/billing/fee-tiers": _a("SA PA BA AUD", section="billing"),
    "GET /api/admin/billing/providers/{user_id}/fee-tier": _a("SA PA BA AUD", section="billing"),
    "PUT /api/admin/billing/providers/{user_id}/fee-tier": _a("SA"),
    "GET /api/admin/billing/practices/{practice_id}/fee-tier": _a("SA PA BA AUD", section="billing"),
    "PUT /api/admin/billing/practices/{practice_id}/fee-tier": _a("SA"),
    "GET /api/admin/billing/kyc/accounts": _a("SA PA BA AUD", section="billing"),
    "GET /api/admin/billing/kyc/accounts/{kind}/{account_id}": _a("SA PA BA AUD", section="billing"),
    "POST /api/admin/billing/kyc/accounts/{kind}/{account_id}/review": _a("SA BA"),
    "POST /api/admin/billing/kyc/accounts/{kind}/{account_id}/override": _a("SA"),
    "POST /api/admin/billing/kyc/accounts/{kind}/{account_id}/resync": _a("SA", eligible="PA BA"),
    "POST /api/admin/billing/invoices/{invoice_id}/checkout-lookup": _a("SA", eligible="PA BA"),
    # FF-33-R001 PR 3, behind its own switch, FINANCE_FEATURES=provider_checkout_lookup (Q36 on #1714).
    "POST /api/admin/billing/provider-invoices/{invoice_id}/checkout-lookup": _a("SA", eligible="PA BA"),
    # FF-33-R001, Q33 on #1670: the settle step for a checkout each lookup bound, behind that lookup's own switch.
    "POST /api/admin/billing/invoices/{invoice_id}/checkout-settle": _a("SA", eligible="PA BA"),
    "POST /api/admin/billing/provider-invoices/{invoice_id}/checkout-settle": _a("SA", eligible="PA BA"),
    # FF-33-R001 PR 5 (Q4 on #1670): the release step on Stripe's complete negative answer, behind each lookup's switch.
    "POST /api/admin/billing/invoices/{invoice_id}/checkout-release": _a("SA", eligible="PA BA"),
    "POST /api/admin/billing/provider-invoices/{invoice_id}/checkout-release": _a("SA", eligible="PA BA"),
    "POST /api/admin/billing/barn-credit/applications/{entry_id}/give-back": _a("SA", eligible="PA BA"),
    "POST /api/admin/billing/kyc/reminders/run": _a("SA BA"),
    "GET /api/admin/billing/barn-platform-fee": _a("SA PA BA AUD", section="billing"),
    "GET /api/admin/billing/barn-platform-fee/revenue": _a("SA PA BA AUD", section="billing"),
    "GET /api/admin/billing/barns/{barn_id}/platform-fee": _a("SA PA BA AUD", section="billing"),
    "PUT /api/admin/billing/barns/{barn_id}/platform-fee": _a("SA"),
    "POST /api/admin/billing/comps": _a("SA"),
    "POST /api/admin/billing/comps/{subscription_id}/end": _a("SA"),
    # A free period (core/free_periods.py, FINANCE_FEATURES=free_period): a comp with an end, the comps' authority; its
    # two reads are the billing section's, as the reads beside them.
    "POST /api/admin/billing/free-periods": _a("SA"),
    "POST /api/admin/billing/free-periods/{subscription_id}/end-date": _a("SA"),
    "POST /api/admin/billing/free-periods/{subscription_id}/end": _a("SA"),
    "POST /api/admin/billing/free-periods/set-up": _a("SA"),
    "POST /api/admin/billing/free-periods/{subscription_id}/set-up-link": _a("SA"),
    "GET /api/admin/billing/free-periods": _a("SA PA BA AUD", section="billing"),
    "GET /api/admin/billing/free-periods/{subscription_id}": _a("SA PA BA AUD", section="billing"),
    "POST /api/admin/care-reminders/run": _a("SA PA"),
    "POST /api/admin/provider-invoices/run": _a("SA"),
    "POST /api/admin/billing/trainer-package-purchases/{purchase_id}/resync": _a("SA"),
    "GET /api/admin/billing/operations/{operation_id}": _a("SA PA BA AUD", section="billing"),
    "GET /api/admin/retention/recovery/inventory": _a("SA"),
    "POST /api/admin/retention/recovery/rewrap": _a("SA"),
    "POST /api/editor-commands/admin_facility_editor/edit": _a("SA PA"),
    "GET /api/editor-commands/admin_facility_editor/edit/{request_id}": _a("SA PA"),
    "GET /api/editor-commands/admin_facility_status_editor/disable/{request_id}": _a("SA PA"),
    "POST /api/editor-commands/admin_facility_status_editor/reenable": _a("SA"),
    "GET /api/editor-commands/admin_facility_status_editor/reenable/{request_id}": _a("SA PA"),
    "POST /api/editor-commands/admin_support_editor/assign": _a("SA PA SUP"),
    "GET /api/editor-commands/admin_support_editor/assign/{request_id}": _a("SA PA SUP"),
    "POST /api/editor-commands/admin_support_editor/notes": _a("SA PA SUP"),
    "GET /api/editor-commands/admin_support_editor/notes/{request_id}": _a("SA PA SUP"),
    "POST /api/editor-commands/admin_support_editor/status": _a("SA PA SUP"),
    "GET /api/editor-commands/admin_support_editor/status/{request_id}": _a("SA PA SUP"),
    "POST /api/editor-commands/admin_user_action_editor/approve": _a("SA"),
    "GET /api/editor-commands/admin_user_action_editor/approve/{request_id}": _a("SA PA SUP"),
    "POST /api/editor-commands/admin_user_action_editor/reactivate": _a("SA"),
    "GET /api/editor-commands/admin_user_action_editor/reactivate/{request_id}": _a("SA PA SUP"),
    "POST /api/editor-commands/admin_user_action_editor/reject": _a("SA"),
    "GET /api/editor-commands/admin_user_action_editor/reject/{request_id}": _a("SA PA SUP"),
    "POST /api/editor-commands/admin_user_action_editor/request-info": _a("SA PA SUP"),
    "GET /api/editor-commands/admin_user_action_editor/request-info/{request_id}": _a("SA PA SUP"),
    "GET /api/editor-commands/admin_user_action_editor/suspend/{request_id}": _a("SA PA SUP"),
    "GET /api/editor-sources/admin_facility_editor": _a("SA PA"),
    "GET /api/editor-sources/admin_facility_status_editor": _a("SA PA"),
    "GET /api/editor-sources/admin_support_editor": _a("SA PA SUP"),
    "GET /api/editor-sources/admin_user_action_editor": _a("SA PA SUP"),
    "POST /api/admin/billing/operations/{operation_id}/reconcile": _a("SA", eligible="BA"),
    "POST /api/editor-commands/admin_facility_status_editor/disable": _a("SA"),
    "POST /api/editor-commands/admin_user_action_editor/suspend": _a("SA"),
    "POST /api/editor-commands/notification_sms_proof/send": _a("SA PA"),
    "POST /api/notifications/drain": _a("SA PA"),
    "POST /api/notifications/sms/proof-send": _a("SA PA"),
})

# H1: the rows the design note's first enforcement PR decides (the section reads, the reads the auditor gains, and
# the barn-role double gate), listed in the companion document's change table under those three groups.
H1 = frozenset({
    # Section reads (rule 1)
    "GET /api/admin/portal/users", "GET /api/admin/portal/users/{user_id}", "GET /api/admin/portal/approvals",
    "GET /api/admin/portal/facilities", "GET /api/admin/portal/facilities/{barn_id}",
    "GET /api/admin/retention/runs", "GET /api/admin/retention/legal-holds",
    # Reads the auditor gains (rule 9)
    "GET /api/admin/billing/provider-invoices", "GET /api/admin/billing/fee-tiers",
    "GET /api/admin/billing/providers/{user_id}/fee-tier", "GET /api/admin/billing/practices/{practice_id}/fee-tier",
    "GET /api/admin/billing/kyc/accounts", "GET /api/admin/billing/kyc/accounts/{kind}/{account_id}",
    "GET /api/admin/billing/barn-platform-fee", "GET /api/admin/billing/barn-platform-fee/revenue",
    "GET /api/admin/billing/barns/{barn_id}/platform-fee", "GET /api/admin/billing/operations/{operation_id}",
    "GET /api/admin/billing/free-periods", "GET /api/admin/billing/free-periods/{subscription_id}",  # born enforced
    # The barn-role double gate (rule 2)
    "GET /api/admin/billing/overview", "GET /api/admin/billing/subscriptions",
    "GET /api/admin/billing/subscriptions/{subscription_id}", "GET /api/admin/billing/stuck-events",
    "GET /api/admin/billing/stuck-emails", "GET /api/admin/barns", "POST /api/admin/subscriptions/email-pass",
})

# H2: the critical access actions, their editor aliases (each alias's row records the same roles as its canonical
# handler's, F-PM-2, and test_platform_authority_h2 holds them equal) and the retention run: the companion document's
# critical-access, editor-alias and retention-apply groups.
H2 = frozenset({
    # Critical access (rule 5)
    "POST /api/admin/portal/users/{user_id}/approve", "POST /api/admin/portal/users/{user_id}/reject",
    "POST /api/admin/portal/users/{user_id}/suspend", "POST /api/admin/portal/users/{user_id}/reactivate",
    "POST /api/admin/portal/facilities/{barn_id}/disable", "POST /api/admin/portal/facilities/{barn_id}/reenable",
    "POST /api/admin/review-queue/{user_id}/approve", "POST /api/admin/review-queue/{user_id}/reject",
    # Editor aliases (rule 8)
    "POST /api/editor-commands/admin_user_action_editor/approve", "POST /api/editor-commands/admin_user_action_editor/reject",
    "POST /api/editor-commands/admin_user_action_editor/suspend",
    "POST /api/editor-commands/admin_user_action_editor/reactivate",
    "POST /api/editor-commands/admin_facility_status_editor/disable",
    "POST /api/editor-commands/admin_facility_status_editor/reenable",
    # Retention apply (rule 5): its dry run runs for ``execute``, its apply for ``apply``
    "POST /api/admin/retention/run",
})

# H3: the companion document's money-action, financial-repair, financial-policy-and-batch and KYC-and-reminder
# groups. A row's ``eligible`` roles (BA on the money actions; PA BA on eight repairs) run nothing: only ``execute``
# is asked, until a recorded D-04 delegation exists (ADM-031).
H3 = frozenset({
    # Money actions (rule 3, F-PM-3)
    "POST /api/admin/billing/subscriptions/{subscription_id}/refund",
    "POST /api/admin/billing/subscriptions/{subscription_id}/void",
    "POST /api/admin/billing/subscriptions/{subscription_id}/credit",
    "POST /api/admin/billing/provider-invoices/{invoice_id}/void",
    "POST /api/admin/billing/provider-invoices/{invoice_id}/refund",
    "POST /api/admin/billing/operations/{operation_id}/reconcile",
    # Financial repair (rule 4)
    "POST /api/admin/billing/payouts/backfill", "POST /api/admin/billing/resync",
    "POST /api/admin/billing/subscriptions/{subscription_id}/resync",
    "POST /api/admin/billing/kyc/accounts/{kind}/{account_id}/resync",
    "POST /api/admin/billing/invoices/{invoice_id}/checkout-lookup",
    "POST /api/admin/billing/provider-invoices/{invoice_id}/checkout-lookup",  # FF-33-R001 PR 3, born enforced
    "POST /api/admin/billing/invoices/{invoice_id}/checkout-settle",  # FF-33-R001, Q33 on #1670: born enforced
    "POST /api/admin/billing/provider-invoices/{invoice_id}/checkout-settle",  # FF-33-R001, Q33: born enforced
    "POST /api/admin/billing/invoices/{invoice_id}/checkout-release",  # FF-33-R001 PR 5, Q4 on #1670: born enforced
    "POST /api/admin/billing/provider-invoices/{invoice_id}/checkout-release",  # FF-33-R001 PR 5, Q4: born enforced
    "POST /api/admin/billing/barn-credit/applications/{entry_id}/give-back",
    "POST /api/admin/provider-invoices/run",
    "POST /api/admin/billing/trainer-package-purchases/{purchase_id}/resync",
    # Financial policy and batches (rules 5, 6)
    "POST /api/admin/billing/dunning/tick", "PUT /api/admin/billing/providers/{user_id}/fee-tier",
    "PUT /api/admin/billing/practices/{practice_id}/fee-tier", "PUT /api/admin/billing/barns/{barn_id}/platform-fee",
    "POST /api/admin/billing/kyc/accounts/{kind}/{account_id}/override",
    # KYC and reminders (rule 7)
    "POST /api/admin/billing/kyc/accounts/{kind}/{account_id}/review", "POST /api/admin/billing/kyc/reminders/run",
    "POST /api/admin/care-reminders/run",
})

# Every row the switch decides: all 68 of the change table's.
ENFORCED = H1 | H2 | H3


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    """Whether ``IDENTITY_FEATURES`` names ``platform_role_matrix``."""
    raw = (env if env is not None else os.environ).get(ENV_VAR) or ""
    return FEATURE in {part.strip().lower() for part in raw.split(",") if part.strip()}


def target(key: str, step: str = "execute") -> Tuple[str, ...]:
    """The matrix's roles for a route the switch decides, whatever the switch
    says: for a caller that has already read it. ``step`` is ``execute`` (who
    runs the route) or ``apply`` (who applies, for a row that records an apply
    step of its own: the retention run). Any other key, or an ``apply`` the row
    doesn't record, raises ``KeyError``."""
    if key not in ENFORCED:
        raise KeyError(key)
    entry = AUTHORITY[key]
    if step == "apply":
        if not entry.apply:
            raise KeyError(f"{key} records no apply step")
        return tuple(sorted(entry.apply))
    if step != "execute":
        raise ValueError(step)
    return tuple(sorted(entry.execute))


def roles(key: str, today: Sequence[str] = (), step: str = "execute") -> Tuple[str, ...]:
    """The platform roles the route ``key``'s own gate checks.

    With the switch on, the matrix's roles for ``step``; with it off, ``today``,
    the route's own set, exactly as it passed it (empty means any platform role,
    as ``require_platform_role`` reads it). Only a route the switch decides may
    ask: any other key raises ``KeyError``, so a route can't be wired to the
    table by mistake."""
    matrix = target(key, step)
    return matrix if enabled() else tuple(today)


def barn_role_gate_applies() -> bool:
    """Whether the legacy routes still require the barn role ``admin:access`` as
    well as a platform role: only while the switch is off."""
    return not enabled()


def barn_role_double_gate(get_current_user):
    """The legacy routes' router dependency (``routes/admin_billing.py``,
    ``routes/subscription_emails.py``): the barn role ``admin:access`` while the
    switch is off, as ``require_capability`` checks it; nothing while it is on,
    when the route's platform gate alone decides (D-02 rule 2, F-06-3).

    This dependency and the route's own gate each read the switch. Nothing in
    the app changes ``IDENTITY_FEATURES`` while it runs (a service restarts when
    its environment changes), so one request sees one setting."""

    async def _barn_role_double_gate(user=Depends(get_current_user)):
        if barn_role_gate_applies():
            require(user, "admin:access")
        return user

    return _barn_role_double_gate
