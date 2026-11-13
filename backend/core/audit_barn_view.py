"""What a barn reader of the audit log sees (the lead, 12 Nov 2026, ruling on #1405's review and on #1428's).

``GET /api/audit-logs`` returns a barn's audit rows to its admins and managers. Rows are never rewritten (audit is
append-only): what changes is what a barn reader is shown. A platform reader (any platform role, support included)
still sees the full record.

For a barn reader:

- ``MASKED_REASONS`` read "Removed". A guardian ending a dormant provider's access for a minor owner records
  ``guardian_revoked_dormant_provider`` as the reason on ``ledger_grant.revoked``; the adult owner's
  ``owner_revoked_dormant_provider`` is masked alongside it, or "Removed" alone would mark the minor's horse (as the
  ledger views do since #1405).
- ``MINOR_ID_KEYS`` are dropped: ``on_behalf_of`` on ``provider_dormancy.owner_revoked`` maps each horse to the minor
  a guardian acted for.
- ``HIDDEN_BY_ACTION`` keys are dropped from that action's metadata. ``provider_client_request.created`` is recorded
  in the sending provider's workspace with ``owner_user_id`` and ``awaiting_signup`` (and, before P2, the
  ``mail_status`` that read "not_sent" for a held minor); a provider's own practice staff must not learn from them
  whether a client's address has an account, or its id (P2, the lead, 12 Nov 2026). ``ROWS_HIDDEN_FROM_BARN`` are
  left out of a barn reader's query altogether.

For the guardian flows, that is the whole claim: the guardian's stated reason and the minor's id. A barn's own
managers may still learn from other fields that a horse's owner is a minor and that a guardian acted (the actor fields
on a guardian's rows, ``acting_for_minor`` on ``provider_visit.words_shared``, the ``asker_no_longer_speaks`` reason
on a guardian's closed visit request). The barn already holds that: its staff set riders' minor status, and its
shared-words views show ``acting_for_minor`` by design (the lead, 12 Nov 2026). tests/test_audit_barn_view.py drives
the guardian flows and pins exactly what a barn reader is served, those known limits included.
"""
from __future__ import annotations

from typing import Any, Dict, List

from core.permissions import is_platform_admin

REMOVED = "Removed"

MASKED_REASONS = frozenset({"guardian_revoked_dormant_provider", "owner_revoked_dormant_provider"})

MINOR_ID_KEYS = frozenset({"on_behalf_of"})

HIDDEN_BY_ACTION = {"provider_client_request.created": frozenset({"owner_user_id", "awaiting_signup", "mail_status"}),
                    # R1(b): whether the person who accepted an invitation already had an account (lead, 13 Nov 2026).
                    "invite.accepted": frozenset({"existing_user", "filed_under"})}

# Rows a barn reader is not served at all. Before P2 a minor's delivery_resolved row for a client request was filed
# in the provider's workspace; its existence said the address was a minor's account. New ones are filed with the
# platform; these are the ones already written (audit rows are never rewritten).
ROWS_HIDDEN_FROM_BARN = (
    {"action": "minor_communication.delivery_resolved", "resource_type": "provider_client_request"},
    # Before #1464 an invite.accepted row was filed under the accepting person's HOME barn, with their home role: it
    # told those managers their member had joined another barn. New rows are filed under the inviting barn and marked
    # filed_under; the older ones are left out (lead, 13 Nov 2026), except those known to be a new account's, which
    # were always filed under the inviting barn (the account was made there) and say nothing about anyone's home.
    {"action": "invite.accepted", "metadata.filed_under": {"$ne": "inviting_barn"},
     "metadata.existing_user": {"$ne": False}},
)


def hidden_rows_clause(user: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The ``$nor`` entries that leave out ROWS_HIDDEN_FROM_BARN for a barn reader; none for a platform reader. In
    the query, so the total counts only what the reader is served."""
    return [] if is_platform_admin(user) else [dict(row) for row in ROWS_HIDDEN_FROM_BARN]


def _shown(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _shown(v) for k, v in value.items() if k not in MINOR_ID_KEYS}
    if isinstance(value, list):
        return [_shown(v) for v in value]
    if isinstance(value, str) and value in MASKED_REASONS:
        return REMOVED
    return value


def shown(item: Dict[str, Any], user: Dict[str, Any]) -> Dict[str, Any]:
    """An audit row as this reader may see it: whole for a platform reader; for a barn reader, its metadata with the
    masked reasons reading "Removed", the minor-id keys and the action's hidden keys dropped. A copy: the stored row
    is unchanged."""
    if is_platform_admin(user) or not isinstance(item.get("metadata"), (dict, list)):
        return item
    metadata = _shown(item["metadata"])
    hidden = HIDDEN_BY_ACTION.get(item.get("action"))
    if hidden and isinstance(metadata, dict):
        metadata = {k: v for k, v in metadata.items() if k not in hidden}
    return {**item, "metadata": metadata}
