"""The requester is told when their restock request is declined or cancelled (FF-24-R003).

Behind ``FACILITY_FEATURES=restock_requests``, the restock list's own switch. When a purchaser declines a request or
cancels an approved or ordered one, the person who raised it gets one notice in the app and by email, with the
reason as it was written. Nobody is told about a decision they made themselves.

The notice is one notification event, sent by the dispatcher (``notifications._dispatch_event``): the bell row goes
through ``core.in_app_notices`` and the email through ``minor_communication.resolve_delivery_recipients`` and the
configured mailer, as every dispatcher event does. So the person's email setting, quiet hours and the minor rules
apply: the email under the full rules (``EMAIL_TEMPLATE``), the bell row as every bell row is written. The
event's id is fixed by the request, the outcome and the requester, so a repeat adds nothing.

Three more rules:
- A guardian's contact restriction on the person who decided holds the bell as it holds the email
  (``bell_restricted``); with the delivery ledger on, the ledger records why.
- The decider is never told, as the requester's guardian either: they get no copy, but they count as a guardian
  who was told, so a 13 to 17 requester keeps their own bell and email (``decider``, passed to
  ``in_app_notices.told_already`` for the bell and as ``already_told`` to ``resolve_delivery_recipients`` for the
  email).
- A guardian's email copy says whose request it was, as their bell copy does (``for_guardian``).

The decision is saved first. Writing the notice never changes it or the reply: a failure is logged and the decision
stands.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from pymongo.errors import DuplicateKeyError

logger = logging.getLogger(__name__)

PREFIX = "restock_request."
EVENT_TYPES = {"decline": PREFIX + "declined", "cancel": PREFIX + "cancelled"}
CATEGORY = "inventory"
# Not on the allowlist of schedule and system notices (minor_communication.NOTICE_TEMPLATE_ALLOWLIST):
# the email carries words a manager wrote to the requester, so the minor rules apply in full, as for an owner update.
EMAIL_TEMPLATE = "restock_request_notice"
# Kept apart from the task engine's tenant, as message and owner-update notices are, so staff activity and the task
# analytics (which read task_engine.DEFAULT_TENANT_ID) never list these events. The barn is barn_id.
TENANT = "restock_notices"
STATUS = {"decline": "declined", "cancel": "cancelled"}
TITLES = {"decline": "Restock Request Declined", "cancel": "Restock Request Cancelled"}
NO_REASON = "No reason was recorded."
# The roles App.js lets open /inventory (BN17D_DIRECT_ROUTE_ROLES.inventoryWorkflow), where the restock list is.
INVENTORY_PAGE_ROLES = frozenset({"admin", "barn_owner", "barn_manager"})


def is_restock_event(event_type: Any) -> bool:
    return isinstance(event_type, str) and event_type in EVENT_TYPES.values()


def event_id(request_id: str, action: str, requester_id: str) -> str:
    return "rstn_" + hashlib.sha256(json.dumps([request_id, action, requester_id]).encode()).hexdigest()[:32]


def _one_line(value: Any) -> str:
    """The words on one line: a reason written over several lines reads the same in the bell and an email subject."""
    return re.sub(r"\s+", " ", value).strip() if isinstance(value, str) else ""


def summary(action: str, item_label: Any, reason: Any) -> str:
    item = _one_line(item_label) or "an item"
    why = _one_line(reason)
    said = "declined" if action == "decline" else "cancelled"
    return f"Your request for {item} was {said}. " + (f"Reason: {why}" if why else NO_REASON)


async def current_recipients(db, event: Dict[str, Any]) -> List[str]:
    """The requester, while they are still a current member of the request's barn who may raise requests there."""
    from core.facility_maintenance import barn_principal
    from core.permissions import can
    from core.restock_requests import RAISE_CAP
    out = []
    for uid in event.get("recipient_user_ids") or []:
        person = await barn_principal(db, event.get("barn_id"), uid)
        if person and can(person, RAISE_CAP):
            out.append(person["id"])
    return out


def decider(event: Dict[str, Any]) -> List[str]:
    """The person who made the decision this event reports: told already, so never a guardian copy."""
    actor = event.get("actor_user_id")
    return [actor] if is_restock_event(event.get("event_type")) and isinstance(actor, str) and actor else []


def at_request_barn(actor: Optional[Dict[str, Any]], event: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The decider as a sender at the request's barn, where they decided: an organization-wide contact restriction is
    that barn's (``minor_contact_restrictions.find_violations`` matches it on the sender's ``barn_id``), whichever
    barn is the decider's home."""
    if not actor or not event.get("barn_id"):
        return actor
    return {**actor, "barn_id": event["barn_id"]}


async def bell_restricted(db, event: Dict[str, Any], user_id: str) -> bool:
    """Whether a guardian's contact restriction on the decider covers this reader. It is the check the email makes
    (``minor_communication.resolve_delivery_recipients``, with the same sender), so the bell and the email agree."""
    from core import minor_contact_restrictions as mcr
    from core.minor_communication import resolve_minor_recipients
    actor_id = event.get("actor_user_id")
    if not actor_id:
        return False
    actor = at_request_barn(await db.users.find_one(
        {"id": actor_id}, {"_id": 0, "id": 1, "barn_id": 1, "role": 1, "minor_status": 1}), event)
    if not actor:
        return False
    resolved = await resolve_minor_recipients(db, barn_id=actor.get("barn_id") or "primary", user_ids=[user_id])
    return bool(await mcr.find_violations(db, actor_user=actor, resolved=resolved))


async def for_guardian(db, summary: str, stands_for: Any, recipient_id: str) -> str:
    """A guardian's email copy starts with whose request it was, as their bell copy's title does; the requester's own
    email reads as given. ``stands_for`` is the young people the delivery stands for (``notifications._EMAIL_SCOPE``)."""
    if not stands_for or list(stands_for) == [recipient_id]:
        return summary
    from core import in_app_notices
    return f"For {await in_app_notices._first_name(db, str(stands_for[0]))}: {summary}"   # the bell copy's own words


async def emit_closed(db, saved: Dict[str, Any], action: str, actor: Dict[str, Any]) -> Optional[str]:
    """One notice event for a declined or cancelled request. Returns its id (the dispatcher then decides who is
    still told), or None when no event is written: the switch is off, the request is not in that state, it names no
    requester, the requester made the decision, or the write failed (logged). It never raises."""
    try:
        from core import restock_requests
        if not restock_requests.enabled() or action not in EVENT_TYPES or saved.get("status") != STATUS[action]:
            return None
        requester = (saved.get("requested_by") or {}).get("user_id")
        if not isinstance(requester, str) or not requester or requester == actor.get("id"):
            return None
        reason = saved.get(f"{action}_reason")
        eid = event_id(saved["id"], action, requester)
        event = {
            "_id": eid, "id": eid, "tenant_id": TENANT, "barn_id": saved.get("barn_id"),
            "event_type": EVENT_TYPES[action], "category": CATEGORY,
            "occurred_at": saved.get("updated_at") or datetime.now(timezone.utc).isoformat(),
            "actor_user_id": actor.get("id"), "subject_horse_ids": [], "recipient_user_ids": [requester],
            "payload_snapshot": {"title": TITLES[action], "summary": summary(action, saved.get("item_label"), reason),
                                 "restock_request_id": saved["id"], "item_label": saved.get("item_label"),
                                 "reason": reason, "priority": "routine"},
        }
        try:
            await db.task_events.update_one({"_id": eid}, {"$setOnInsert": event}, upsert=True)
        except DuplicateKeyError:
            pass   # the same decision's notice, written at the same moment by another call
        return eid
    except Exception:
        logger.exception("restock notice not written for %s", saved.get("id"))
        return None
