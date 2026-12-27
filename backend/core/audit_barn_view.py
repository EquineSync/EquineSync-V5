"""What a barn reader of the audit log sees (the lead, 12 Nov 2026, ruling on #1405's review and on #1428's; the
founder, 21i, 15 Nov 2026).

``GET /api/audit-logs`` returns a barn's audit rows to its admins and managers. Rows are never rewritten (audit is
append-only): what changes is what a barn reader is shown. A platform reader (any platform role, support included)
still sees the full record.

For a barn reader:

- The dormancy revoke reasons read as written (founder, 21i: "guardian's reason may be shown"). A guardian ending a
  dormant provider's access for a minor owner records ``guardian_revoked_dormant_provider`` on
  ``ledger_grant.revoked``, filed in the grant's barn (core/horse_ledger_grants.revoke): the horse's barn when the
  grant was made, which a later facility move does not change. (Ending a grant from the access route or a removal
  approval is filed under the horse's barn now instead, #1500; ``reason_rows_outside_barn_clause`` still withholds such
  a row from a barn that did not write the grant.) Only that barn's admins and managers read its audit
  log (``audit:read`` is not delegable, core/delegation.DELEGABLE_CAPABILITIES). A barn reader is served such a row
  only when its grant's barn is the reader's own (``reason_rows_outside_barn_clause``). #1428 showed both codes as "Removed";
  that is reversed here only. The ledger views (core/provider_dormancy.shown_reasons) still mask them for barn staff,
  share holders and co-owners.
- ``MINOR_ID_KEYS`` are dropped: ``on_behalf_of`` on ``provider_dormancy.owner_revoked`` maps each horse to the minor
  a guardian acted for.
- ``HIDDEN_BY_ACTION`` keys are dropped from that action's metadata. ``provider_client_request.created`` is recorded
  in the sending provider's workspace with ``owner_user_id`` and ``awaiting_signup`` (and, before P2, the
  ``mail_status`` that read "not_sent" for a held minor); a provider's own practice staff must not learn from them
  whether a client's address has an account, or its id (P2, the lead, 12 Nov 2026). ``ROWS_HIDDEN_FROM_BARN`` are
  left out of a barn reader's query altogether.

For the guardian flows, that is the whole claim: the minor's id. A barn's own
managers may still learn from other fields that a horse's owner is a minor and that a guardian acted (the actor fields
on a guardian's rows and ``acting_for_minor`` on ``provider_visit.words_shared``). The barn already holds that: its
staff set riders' minor status, and its shared-words views show ``acting_for_minor`` by design (the lead, 12 Nov 2026).
tests/test_audit_barn_view.py drives the guardian flows and pins exactly what a barn reader is served, those known
limits included.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List

from core.permissions import is_platform_admin

MINOR_ID_KEYS = frozenset({"on_behalf_of"})

HIDDEN_BY_ACTION = {"provider_client_request.created": frozenset({"owner_user_id", "awaiting_signup", "mail_status"}),
                    # R1(b): whether the person who accepted an invitation already had an account (lead, 13 Nov 2026).
                    "invite.accepted": frozenset({"existing_user"})}

# Rows a barn reader is not served at all. Before P2 a minor's delivery_resolved row for a client request was filed
# in the provider's workspace; its existence said the address was a minor's account. New ones are filed with the
# platform; these are the ones already written (audit rows are never rewritten).
ROWS_HIDDEN_FROM_BARN = (
    {"action": "minor_communication.delivery_resolved", "resource_type": "provider_client_request"},
    # A request the server closed: for platform readers (the lead, 15 Dec 2026). Covers the rows already written.
    {"action": "provider_visit_request.closed"},
    {"action": "provider_service_menu.request_closed"},
    # A person's own answer to the AI assistant's notice (core/assistant/permission): the account's, not the barn's.
    {"action": "assistant.permission_given"},
    {"action": "assistant.permission_withdrawn"},
)

# Actions that only a request that passed a platform gate writes (core/permissions.require_platform_role, or a gate
# that calls core.logging_config.mark_platform_gated), each with no barn named. Such a row is filed with the platform
# now (core.audit.build_entry); one written before that was filed in the barn of the account that acted, and is left
# out of a barn reader's query. Exact names only: a name that any other route also writes is not listed. Two are not:
# testimonial_consent.revoked (written by staff and by the person it names) and notifications.push.proof_send (a barn
# admin or manager may send the proof to their own device without a platform role).
_PLATFORM_ONLY_NAMES = frozenset({
    # Admin portal reads.
    "admin.portal.me", "admin.platform_roles.listed",
    *("admin.portal.read." + name for name in (
        "alerts", "audit_logs", "audit_log_detail", "billing_events", "payments", "dunning", "kpis",
        "subscription_health", "activity", "facilities", "facility_detail", "horses", "horse_ledger_summary",
        "integrations", "integration_detail", "reports.usage", "reports.subscriptions", "reports.facilities",
        "reports.export", "settings", "subscriptions", "subscription_detail", "support", "support_detail", "users",
        "user_detail", "approvals")),
    # Assist's reads: core/platform_assist.record_access, called only by routes/admin_portal/assist.py after its gate.
    *("admin.assist.read." + scope for scope in ("search", "account", "horse", "facility", "features")),
    # Platform operations.
    "admin.break_glass.opened", "admin.break_glass.closed", "admin.break_glass.reviewed",
    *("identity_duplicate." + name for name in (
        "queue_read", "opened", "viewed", "evidence_added", "keep_separate", "plan_alias", "uphold", "reverse",
        "challenged", "withdrawn")),
    *("provider_credential." + name for name in (
        "verify", "reject", "suspend", "revoke", "reinstate", "restrict", "reopened")),
    "provider_directory.version_published", "provider_directory.version_rejected", "provider_directory.restricted",
    "provider_directory.restriction_lifted",
    "testimonial_consent.requested", "testimonial_consent.withdrawn",
    "owner_digest.pass", "owner_weekly_recap.pass", "provider_dormancy.pass", "referral.trigger_pass",
    "provider_succession.handover_pass",
    "notifications.sms.proof_send",
    "admin.docusign.sign_in_checked", "admin.pilot_close_scorecard.read",
    *("admin.user." + name for name in ("approve", "reject", "request_info", "suspend", "reactivate")),
    # Written behind the platform gates written by hand.
    *("admin.billing." + name for name in (
        "refund", "void", "credit", "provider_invoice.refund", "provider_invoice.void", "dunning.tick",
        "barn_credit.application_given_back", "kyc.reminders.manual_run", "comp.grant", "comp.end",
        "free_period.grant", "free_period.set_up", "free_period.set_up_link", "free_period.end",
        "trainer_package_purchase.resync")),
    "admin.provider_invoices.automation_run", "admin.care_reminders.run",
    "invoice.dispute_review_read", "invoice.dispute_closed_by_platform",
    # Names a gate passes to the action-claims runner (core/admin_action_claims.run, whose callers are all platform
    # gates; it writes the intent, outcome and resolution rows under the caller's name).
    *("admin.billing." + name for name in (
        "payouts_backfilled", "resync", "webhook_event_note", "fee_tier.assign", "kyc.review", "kyc.override.hold",
        "kyc.override.lift", "kyc.resync", "barn_platform_fee.assign")),
    "admin.facility.updated", "admin.facility.disabled", "admin.facility.reenabled",
    "admin.portal.support.status_change", "admin.portal.support.assign", "admin.portal.support.add_note",
    "admin.retention.recovery.rewrap",
    # Names a gate builds, or a helper writes whose only callers are platform gates.
    *("admin.billing." + op + ".reconcile" for op in (
        "refund", "void", "credit", "provider_invoice.void", "provider_invoice.refund")),
    *("admin.billing." + name for name in (
        "invoice.checkout_lookup", "invoice.checkout_lookup.receipt_marked", "provider_invoice.checkout_lookup",
        "invoice.checkout_settle", "provider_invoice.checkout_settle", "invoice.checkout_release",
        "provider_invoice.checkout_release", "free_period.reopen", "free_period.extend", "free_period.shorten")),
    "admin.retention.run", "admin.retention.legal_hold.place", "admin.retention.legal_hold.lift",
    "retention.legal_hold.placed", "retention.legal_hold.lifted",
    "admin.subscriptions.email_pass", "account.birthdate_corrected", "rider.age_corrected_by_support",
    "rider.age_corrected_by_support.notice",
})
# core.audit.required_action writes an intent row, "<action>.intent", before each outcome row. The intent row has the
# outcome's writers, so it is left out with it.
PLATFORM_ONLY_ACTIONS = _PLATFORM_ONLY_NAMES | frozenset(name + ".intent" for name in _PLATFORM_ONLY_NAMES)


async def reason_rows_outside_barn_clause(db, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The ``$nor`` entry that serves a barn reader a dormancy revoke row only when its grant's barn is the reader's own
    barn (the lead, 15 Nov 2026: a row whose barn can't be decided is shown to no barn reader). An allowlist: a grant
    with no barn (its row is filed by ``core/audit.record``'s fallback under the acting guardian's own barn, or
    ``primary``), a grant since deleted or changed, or one that can't be read, all leave the row out. Decided from the
    grants, so rows already written are covered; bounded by one barn's dormancy revocations; in the query, so the
    total counts only what is served. An empty list for a platform reader."""
    if is_platform_admin(user):
        return []
    from core import horse_ledger_grants as hlg
    from core.provider_dormancy import DORMANCY_REASONS
    from core.tenancy import barn_filter
    reasons = {"$in": list(DORMANCY_REASONS)}
    try:
        placed = await db[hlg.COLLECTION].distinct(
            "id", {"barn_id": barn_filter(user)["barn_id"], "revoke_reason": reasons})
    except Exception:  # noqa: BLE001 - fail closed: no barn reader reads a reason whose grant can't be read
        logging.getLogger(__name__).warning("audit barn view: grants unreadable; dormancy reasons left out", exc_info=True)
        placed = []
    return [{"action": "ledger_grant.revoked", "metadata.reason": reasons, "resource_id": {"$nin": placed}}]


def hidden_rows_clause(user: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The ``$nor`` entries that leave out ROWS_HIDDEN_FROM_BARN and PLATFORM_ONLY_ACTIONS for a barn reader; none for a
    platform reader. In the query, so the total counts only what the reader is served."""
    if is_platform_admin(user):
        return []
    return [dict(row) for row in ROWS_HIDDEN_FROM_BARN] + [{"action": {"$in": sorted(PLATFORM_ONLY_ACTIONS)}}]


def _shown(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _shown(v) for k, v in value.items() if k not in MINOR_ID_KEYS}
    if isinstance(value, list):
        return [_shown(v) for v in value]
    return value


# FF-43-R004 (IDENTITY_FEATURES=audit_context): who acted, on what authority, why, and which record changed. A barn
# reader is shown neither field until the audit drawer decides what it may see (the lead, #1672, 19 Dec 2026).
# tests/test_audit_context.py pins the exact top-level keys a barn reader receives, so the next new field cannot reach
# barn readers unnoticed.
TOP_LEVEL_HIDDEN_FROM_BARN = ("context", "context_invalid")


def shown(item: Dict[str, Any], user: Dict[str, Any]) -> Dict[str, Any]:
    """An audit row as this reader may see it: whole for a platform reader; for a barn reader, without
    ``TOP_LEVEL_HIDDEN_FROM_BARN`` and with its metadata's minor-id keys and the action's hidden keys dropped. A copy:
    the stored row is unchanged."""
    if is_platform_admin(user):
        return item
    item = {k: v for k, v in item.items() if k not in TOP_LEVEL_HIDDEN_FROM_BARN}
    if not isinstance(item.get("metadata"), (dict, list)):
        return item
    metadata = _shown(item["metadata"])
    hidden = HIDDEN_BY_ACTION.get(item.get("action"))
    if hidden and isinstance(metadata, dict):
        metadata = {k: v for k, v in metadata.items() if k not in hidden}
    return {**item, "metadata": metadata}
