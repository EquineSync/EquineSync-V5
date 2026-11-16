"""How a provider was brought in by an owner or a barn (founder 21m, 15 Nov 2026: "free by invitation only").

The free provider plan stays only for a provider an owner or a barn invites; Finance's gate asks a self-serve
provider to pay (finance-design-note-provider-free-by-invitation-2026-11-15.md). "Invited" has one definition,
``routes/subscriptions.provider_was_invited``, which reads ``invited_by_id`` on the user row (or ``via_invite_id``, or
an invite membership). A barn's invitation already leaves that mark. This module covers the ways a provider is
brought in through a horse instead (the lead's ruling, 15 Nov 2026):

* **A share sent to an email with no account** (FD-27): the share made the provider come, so when it binds to the
  account (``horse_ledger_grants.activate_pending_grants``) and the share is older than the account, the account is
  marked invited: ``invited_by_id`` is set to whoever issued the share, only if it holds nothing yet.
* **A share, or a handover, to an account that already existed** (``horse_ledger_grants.grant``): only recorded, in
  ``provider_brought_in`` (source, grant id, who, when). ``provider_was_invited`` does not read it, so an account whose
  own sign-up came first keeps today's trial rule. What such an account becomes is the founder's (PF-1, PF-2); once
  they answer, one line in ``provider_was_invited`` changes.

Both are for provider accounts only, and best effort: the share is saved by now, so a failed write is logged, never a
failed share."""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

FIELD = "provider_brought_in"
RECORDS = "provider_brought_in_records"   # one row per (provider, grant): "once" never depends on the capped list
HISTORY_LIMIT = 20
VIA_LEDGER_SHARE = "ledger_share"
VIA_SUCCESSION = "succession"
VIA_CLIENT_REQUEST = "client_request"   # an owner approving the provider's own request (founder question, open)


def _instant(value: Any) -> Optional[datetime]:
    """An instant, read as UTC when it carries no zone, so a stored naive time compares with an aware one."""
    parsed = value if isinstance(value, datetime) else None
    if isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if parsed is not None and parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


async def _provider(db, user_id: Optional[str]) -> Optional[Dict[str, Any]]:
    from core.provider_access import is_provider_user
    if not user_id:
        return None
    row = await db.users.find_one({"id": user_id}, {"_id": 0, "id": 1, "role": 1, "created_at": 1,
                                                     "account_status": 1})
    # A deleted account records nothing more: a write racing its deletion never puts the record back on it.
    return row if row and is_provider_user(row) and row.get("account_status") != "deleted" else None


async def record(db, *, provider_user_id: Optional[str], by_user_id: Optional[str], via: str,
                 grant_id: Optional[str], at: str) -> bool:
    """Record that an owner or a barn brought this provider in through a horse. Never read by the trial rule."""
    try:
        provider = await _provider(db, provider_user_id)
        if not provider or not grant_id:   # no grant, nothing to record once (and no shared "<id>:None" marker)
            return False
        entry = {"via": via, "grant_id": grant_id, "by_user_id": by_user_id, "at": at}
        # Once per grant, however long ago: a durable marker decides, so a replay after the account's list has
        # dropped an old entry records nothing and pushes out nothing newer.
        from pymongo.errors import DuplicateKeyError
        key = f"{provider['id']}:{grant_id}"
        try:
            # ``id`` repeats the key: a legal hold on one record names it by ``id`` (core/retention.hold_clauses), as
            # on every other collection, so a hold on this row is seen by account deletion and its hourly retry.
            await db[RECORDS].insert_one({"_id": key, "id": key, **entry, "provider_user_id": provider["id"]})
        except DuplicateKeyError:
            return False
        try:
            # Never onto a deleted account, even one deleted since _provider read it: the check is in the write.
            pushed = await db.users.update_one({"id": provider["id"], "account_status": {"$ne": "deleted"}},
                                               {"$push": {FIELD: {"$each": [entry], "$slice": -HISTORY_LIMIT}}})
        except Exception:
            # The entry didn't land: free the marker so a later replay can finish it, then report the failure.
            await db[RECORDS].delete_one({"_id": f"{provider['id']}:{grant_id}"})
            raise
        if not getattr(pushed, "matched_count", 0):
            # Deleted in between: keep no marker either (account deletion removes the person's markers).
            await db[RECORDS].delete_one({"_id": f"{provider['id']}:{grant_id}"})
            return False
        return True
    except Exception:  # noqa: BLE001 - best effort: the share is saved
        logger.exception("Provider brought-in record failed for %s", provider_user_id)
        return False


async def mark_invited_if_share_came_first(db, *, provider_user_id: Optional[str], grant_row: Dict[str, Any]) -> bool:
    """A share sent to an email before the account existed brought the provider in: mark the account invited by the
    share's issuer, only when nothing marks it yet. An account older than the share, or with no readable creation
    time, is left as it is (it may have signed up on its own: PF-1, PF-2)."""
    try:
        provider = await _provider(db, provider_user_id)
        issuer = grant_row.get("granted_by_user_id")
        if not provider or not issuer:
            return False
        shared, joined = _instant(grant_row.get("created_at")), _instant(provider.get("created_at"))
        if not shared or not joined or shared >= joined:
            return False
        # Nothing marks it yet: no invite acceptance (``via_invite_id``) and no invite membership either, so a barn's
        # invitation is never re-attributed to the share's issuer.
        if await db.account_memberships.find_one(
                {"user_id": provider["id"], "invited_by_id": {"$exists": True, "$ne": None}}, {"_id": 0, "id": 1}):
            return False
        result = await db.users.update_one(
            {"id": provider["id"], "via_invite_id": {"$in": [None]}, "account_status": {"$ne": "deleted"},
             "$or": [{"invited_by_id": {"$exists": False}}, {"invited_by_id": None}]},
            {"$set": {"invited_by_id": issuer, "invited_via_grant_id": grant_row.get("id")}})
        return bool(getattr(result, "modified_count", 0))
    except Exception:  # noqa: BLE001 - best effort: the share is active
        logger.exception("Provider invitation mark failed for %s", provider_user_id)
        return False
