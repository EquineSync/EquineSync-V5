"""What a barn reader of the audit log sees (the lead, 12 Nov 2026, ruling on #1405's review).

``GET /api/audit-logs`` returns a barn's audit rows to its admins and managers. Rows are never rewritten (audit is
append-only): what changes is what a barn reader is shown. A platform reader (any platform role, support included)
still sees the full record.

- ``MASKED_REASONS`` read "Removed". A guardian ending a dormant provider's access for a minor owner records
  ``guardian_revoked_dormant_provider``, which would tell barn staff the horse has a minor owner; the adult owner's
  ``owner_revoked_dormant_provider`` is masked alongside it, or "Removed" alone would mark the minor's horse (as the
  ledger views do since #1405).
- ``MINOR_ID_KEYS`` are dropped: ``on_behalf_of`` maps each horse to the minor a guardian acted for.
- ``REVIEWED_REASONS`` are guardian-named codes a barn reader keeps, each with why. A source scan
  (tests/test_audit_barn_view.py) requires every guardian-named reason code in the backend to be masked here or
  reviewed here, and every minor-id key in audit metadata to be dropped here, so a new one can't slip in unnoticed.
"""
from __future__ import annotations

from typing import Any, Dict

from core.permissions import is_platform_admin

REMOVED = "Removed"

MASKED_REASONS = frozenset({"guardian_revoked_dormant_provider", "owner_revoked_dormant_provider"})

MINOR_ID_KEYS = frozenset({"on_behalf_of"})

# Guardian-named reason codes about the minor's or the guardian's own account, link or messages: the row concerns a
# person the barn already administers as a minor or a guardian, not a horse's owners, so it tells a barn reader
# nothing it doesn't hold.
_OWN_ACCOUNT = "about the minor's or guardian's own account, which the barn administers"
REVIEWED_REASONS: Dict[str, str] = {
    "minor_requires_guardian_action": _OWN_ACCOUNT + " (account deletion refused for a minor)",
    "sole_active_guardian": _OWN_ACCOUNT + " (a guardian's deletion refused while they are a minor's only guardian)",
    "guardian_account_deleted": _OWN_ACCOUNT + " (a guardian link ended with the guardian's account)",
    "minor_without_guardian": _OWN_ACCOUNT + " (who an invoice notice to a minor account holder reached)",
    "minor_guardian_only": _OWN_ACCOUNT + " (who an invoice notice to a minor account holder reached)",
    "guardian_asks": _OWN_ACCOUNT + " (a minor rider's lesson preparation)",
    "active_guardian_included": _OWN_ACCOUNT + " (a message to a minor reaching their guardian)",
    "active_guardian_required": _OWN_ACCOUNT + " (a message to a minor refused without a guardian)",
    "last_guardian_removal_blocked": _OWN_ACCOUNT + " (a minor's last guardian link kept)",
    "guardian_contact_restriction": _OWN_ACCOUNT + " (a contact restriction a guardian set on a minor)",
    "guardian_managed": _OWN_ACCOUNT + " (a guardian-managed minor's sign-in, link or invite refused)",
}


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
    masked reasons reading "Removed" and the minor-id keys dropped. A copy: the stored row is unchanged."""
    if is_platform_admin(user) or not isinstance(item.get("metadata"), (dict, list)):
        return item
    return {**item, "metadata": _shown(item["metadata"])}
