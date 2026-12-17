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

from pymongo.errors import DuplicateKeyError, PyMongoError, WriteError

from core import facility_features
from core.account_memberships import PRINCIPAL_STATUS_PROJECTION, principal_is_current

FEATURE = "arena_notices"
logger = logging.getLogger(__name__)


def notice_id(request_id: str, decision: str) -> str:
    return "arenareq_" + hashlib.sha256(json.dumps([request_id, decision]).encode()).hexdigest()[:32]


def _operation_key(row):
    operation = row.get("recovery_decision")
    if not operation:
        return None
    return hashlib.sha256(json.dumps(operation, sort_keys=True).encode()).hexdigest()


def _summary(row: Dict[str, Any]) -> str:
    when = " ".join(part for part in (row.get("requested_date"), row.get("requested_time")) if part)
    return f"{row.get('arena_name') or 'Arena'}{(' · ' + when) if when else ''}"[:200]


async def eligible_requester(db, row):
    from core import service_request_fence
    requester = await db.users.find_one({"id": row.get("requested_by")},
                                        {**PRINCIPAL_STATUS_PROJECTION, "barn_id": 1})
    if (not requester or not principal_is_current(requester) or requester.get("barn_id") != row.get("barn_id")
            or await service_request_fence.author_is_fenced(db, requester, row)):
        return None
    return requester


async def notify_decision(db, row: Dict[str, Any], decision: str) -> str:
    """Returns the delivery state: off, not_sent, delivered or failed."""
    if not facility_features.enabled(FEATURE) or row.get("type") != "arena_use":
        return "off"
    if row.get("status") != decision:  # e.g. held for reservation review: nothing decided yet
        return "not_sent"
    try:
        requester = await eligible_requester(db, row)
        if not requester:
            return "not_sent"
        nid = notice_id(row["id"], decision)
        declined = decision == "declined"
        reason = (row.get("decline_reason") or "").strip()
        ts = datetime.now(timezone.utc).isoformat()
        from core import in_app_notices  # C47: the one in-app notice writer (call time)
        result = await in_app_notices.insert_one(db, {
            "barn_id": row["barn_id"], "arena_operation": _operation_key(row),
            "_id": nid, "id": nid, "user_id": requester["id"], "event_id": row["id"],
            "event_type": f"service_request.arena_{decision}", "category": "arena",
            "title": "Your arena request was declined" if declined else "Your arena request was approved",
            "summary": (_summary(row) + (f" · Note: {reason}" if declined and reason else ""))[:200],
            "link": "/owner-portal", "link_label": "Open requests",
            "occurred_at": ts, "read_at": None, "created_at": ts,
        })
        routed = in_app_notices.outcome(result)
        if routed == in_app_notices.HELD:
            return "not_sent"
        return routed or "delivered"
    except DuplicateKeyError:
        return await observed_delivery(db, row, decision)
    except WriteError:
        # A guardian copy might precede a failed primary insert under C47.
        from core import minor_sender_policy
        return "unknown" if minor_sender_policy.in_effect() else "failed"
    except Exception:
        logger.exception("arena request notice unconfirmed for %s", row.get("id"))
        return "unknown"


async def observed_delivery(db, row, decision, *, require_read=False):
    """Only an exact primary inbox row proves delivery to the original requester."""
    try:
        proof = await db.notifications.find_one({
            "_id": notice_id(row["id"], decision), "barn_id": row["barn_id"],
            "event_id": row["id"], "event_type": f"service_request.arena_{decision}",
            "user_id": row["requested_by"], "arena_operation": _operation_key(row),
        }, {"_id": 1})
    except PyMongoError:
        if require_read:
            raise
        return "unknown"
    return "delivered" if proof else "unknown"


async def finish_decision(db, row, decision, *, retried=False):
    # With notices off a decision is saved and answered as it was before notices existed: no receipt, no status.
    if not facility_features.enabled(FEATURE) or not row or row.get("type") != "arena_use" or row.get("status") != decision:
        return row
    outcome = "unknown"
    try:
        outcome = await notify_decision(db, row, decision)
        # Old decisions and other operations cannot inherit this attempt's outcome.
        matched = await db.service_requests.update_one({
            "barn_id": row["barn_id"], "id": row["id"], "status": decision,
            "requested_by": row["requested_by"], "recovery_decision": row.get("recovery_decision"),
        }, {"$set": {"arena_notice_receipt": {"status": outcome,
                    "recipient": row["requested_by"], "operation": row.get("recovery_decision"), "retried": retried}}})
        if not matched.matched_count:
            outcome = "unknown"
    except Exception:
        logger.exception("arena decision notice receipt unavailable for %s", row.get("id"))
        outcome = "unknown"
    return {**row, "notice_status": outcome}
