"""Whether a notification still asks something of its reader (FF-29-R001).

"All / Unread / Action needed use independent read marker and domain action
state." Read is a marker on the notification alone (routes/notification_reads).
Action needed is the state of the record the notification is about, asked of
that record's own domain when the list is read: nothing is stored, a record
handled elsewhere stops needing action at once, and reading a notification
never settles it.

Each resolver answers for one event type, from the record named by the
notification's ``event_id``, and only for this reader. A type with no resolver
is never shown as needing action (rather than guessed), and a resolver that
cannot read its record answers no. The Action needed view considers the
reader's 200 most recent tracked notifications.
"""
from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

Resolver = Callable[[Any, Dict[str, Any], Dict[str, Any]], Awaitable[bool]]


async def _document_requested(db, n, user) -> bool:
    """An owner asked for a horse document: until the request is fulfilled,
    for a reader who still owns the horse (core/horse_documents)."""
    from core import horse_documents as docs
    row = await db[docs.REQUESTS_COLLECTION].find_one({"id": n.get("event_id")}, {"_id": 0, "status": 1, "horse_id": 1})
    if not row or row.get("status") != "open":
        return False
    horse = await db.horses.find_one({"id": row.get("horse_id")}, {"_id": 0}) or {}
    return user.get("id") in docs.owner_user_ids(horse)


async def _care_help_requested(db, n, user) -> bool:
    """Someone asked for help: until someone says they are handling it or it is
    closed, for a reader it was sent to (core/care_help). "Seen" is a separate
    fact there and does not stand in for either: the first recipient's
    acknowledgement leaves it waiting for everyone it was sent to."""
    from core import care_help
    row = await db[care_help.REQUESTS].find_one({"_id": n.get("event_id")}, {"_id": 0})
    if not row or row.get("responsibility") or row.get("closure"):
        return False
    return any((r or {}).get("user_id") == user.get("id") for r in row.get("recipients") or [])


async def _trainer_refund_due(db, n, user) -> bool:
    """Expired package credits to return as cash: until that entry is no longer
    due, for the package's trainer (core/trainer_package_expiry). An
    account-credit entry cannot be confirmed yet (routes/trainer_billing_packages),
    so it is not claimed as something the trainer can act on."""
    purchase = await db.trainer_package_purchases.find_one(
        {"refund_due.id": n.get("event_id"), "trainer_user_id": user.get("id")}, {"_id": 0, "refund_due": 1})
    entry = next((e for e in (purchase or {}).get("refund_due") or [] if e.get("id") == n.get("event_id")), None)
    return bool(entry) and entry.get("state") == "due" and entry.get("refund_form") == "cash"


async def _break_glass_review_overdue(db, n, user) -> bool:
    """An emergency access needs its review: while the review is pending, for a
    reader who still holds the operator role (core/break_glass)."""
    from core import break_glass
    if user.get("platform_role") != break_glass.OPERATOR_ROLE:
        return False
    row = await db[break_glass.COLLECTION].find_one({"id": n.get("event_id")}, {"_id": 0, "review_status": 1})
    return bool(row) and row.get("review_status") == break_glass.REVIEW_PENDING


async def _provider_succession_requested(db, n, user) -> bool:
    """A provider is handing over: one notice per horse (all share the
    succession id), so this one waits while its own horse's request is pending
    and the reader still owns that horse, as decide() requires
    (core/provider_succession: a sale ends the request)."""
    from core import provider_succession as ps
    from core.leasee_grants import is_owner_of
    query = {"succession_id": n.get("event_id"), "owner_user_id": user.get("id")}
    horses = [h for h in n.get("subject_horse_ids") or [] if h]
    if horses:
        query["horse_id"] = {"$in": horses}
    for row in await db[ps.REQUESTS].find(query, {"_id": 0}).to_list(100):
        if ps.request_status(row) != ps.PENDING:
            continue
        horse = await db.horses.find_one({"id": row.get("horse_id")}, {"_id": 0})
        if horse and is_owner_of(user, horse):
            return True
    return False


RESOLVERS: Dict[str, Resolver] = {
    "document.requested": _document_requested,
    "care.help_requested": _care_help_requested,
    "trainer_package.expiry_refund_due": _trainer_refund_due,
    "break_glass_review_overdue": _break_glass_review_overdue,
    "provider_succession.requested": _provider_succession_requested,
}
TRACKED = frozenset(RESOLVERS)


async def action_needed(db, notification: Dict[str, Any], user: Optional[Dict[str, Any]]) -> Optional[bool]:
    """True or False for a tracked type; None when its domain is not tracked."""
    resolver = RESOLVERS.get(str(notification.get("event_type") or ""))
    if resolver is None:
        return None
    try:
        return bool(await resolver(db, notification, user or {}))
    except Exception:
        logger.exception("action state unreadable for notification=%s", notification.get("id"))
        return False


async def annotate(db, items: List[Dict[str, Any]], user: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Each tracked notification gains ``action_needed``; others are unchanged."""
    out = []
    for item in items:
        needed = await action_needed(db, item, user)
        out.append(item if needed is None else {**item, "action_needed": needed})
    return out
