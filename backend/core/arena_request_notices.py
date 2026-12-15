"""In-app notice to the requester when an arena request is decided (FF-19-R008).

Behind ``FACILITY_FEATURES=arena_notices``. One inbox row per request and
decision (a deterministic id), only while the requester is still a current
member of the barn. Delivery never changes the decision: a failure is logged
and the decision stands. No SMS or email.
"""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone
from typing import Any, Dict

from pymongo.errors import DuplicateKeyError

from core import facility_features
from core.account_memberships import PRINCIPAL_STATUS_PROJECTION, principal_is_current

FEATURE = "arena_notices"
logger = logging.getLogger(__name__)


def notice_id(request_id: str, decision: str) -> str:
    return "arenareq_" + hashlib.sha256(json.dumps([request_id, decision]).encode()).hexdigest()[:32]


def _summary(row: Dict[str, Any]) -> str:
    when = " ".join(part for part in (row.get("requested_date"), row.get("requested_time")) if part)
    return f"{row.get('arena_name') or 'Arena'}{(' · ' + when) if when else ''}"[:200]


async def notify_decision(db, row: Dict[str, Any], decision: str) -> str:
    """Returns the delivery state: off, not_sent, delivered or failed."""
    if not facility_features.enabled(FEATURE) or row.get("type") != "arena_use":
        return "off"
    if row.get("status") != decision:  # e.g. held for reservation review: nothing decided yet
        return "not_sent"
    try:
        requester = await db.users.find_one({"id": row.get("requested_by")},
                                            {**PRINCIPAL_STATUS_PROJECTION, "barn_id": 1})
        if not requester or not principal_is_current(requester) or requester.get("barn_id") != row.get("barn_id"):
            return "not_sent"
        from core import service_request_fence  # FD-27 (lead, #1700, 29 Nov 01:38Z): never an author the owner removed
        if await service_request_fence.author_is_fenced(db, requester, row):
            return "not_sent"
        nid = notice_id(row["id"], decision)
        declined = decision == "declined"
        reason = (row.get("decline_reason") or "").strip()
        ts = datetime.now(timezone.utc).isoformat()
        from core import in_app_notices  # C47: the one in-app notice writer (call time)
        await in_app_notices.insert_one(db, {
            "_id": nid, "id": nid, "user_id": requester["id"], "event_id": row["id"],
            "event_type": f"service_request.arena_{decision}", "category": "arena",
            "title": "Your arena request was declined" if declined else "Your arena request was approved",
            "summary": (_summary(row) + (f" · Note: {reason}" if declined and reason else ""))[:200],
            "link": "/owner-portal", "link_label": "Open requests",
            "occurred_at": ts, "read_at": None, "created_at": ts,
        })
        return "delivered"
    except DuplicateKeyError:
        return "delivered"
    except Exception:  # the decision stands; the notice is reported, not raised
        logger.exception("arena request notice failed for %s", row.get("id"))
        return "failed"
