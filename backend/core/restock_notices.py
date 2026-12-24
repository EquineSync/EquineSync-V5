"""The requester is told when their restock request is declined or cancelled (FF-24-R003).

Behind ``FACILITY_FEATURES=restock_requests``, the restock list's own switch. When a purchaser declines a request or
cancels an approved or ordered one, the person who raised it gets one notice in the app and by email, with the
reason as it was written. Nobody is told about a decision they made themselves.

The notice is one notification event, sent by the dispatcher (``notifications._dispatch_event``): the bell row goes
through ``core.in_app_notices`` and the email through ``minor_communication.resolve_delivery_recipients`` and the
configured mailer, as every dispatcher event does. So the person's email setting, quiet hours and the minor rules
apply: the email under the full rules (``EMAIL_TEMPLATE``), the bell row as every bell row is written. The
event's id is fixed by the request, the outcome and the requester, so a repeat adds nothing.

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
# Not on the founder's allowlist of schedule and system notices (minor_communication.NOTICE_TEMPLATE_ALLOWLIST):
# the email carries words a manager wrote to the requester, so the minor rules apply in full, as for an owner update.
EMAIL_TEMPLATE = "restock_request_notice"
TENANT = "default"   # task_engine.DEFAULT_TENANT_ID: every dispatcher event carries it; the barn is barn_id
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


async def emit_closed(db, saved: Dict[str, Any], action: str, actor: Dict[str, Any]) -> Optional[str]:
    """One notice event for a declined or cancelled request. Returns its id, or None when no one is told: the
    switch is off, the request is not in that state, it names no requester, or the requester made the decision.
    It never raises."""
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
