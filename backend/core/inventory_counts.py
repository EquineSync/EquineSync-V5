"""Counted stock corrections with history (FF-24-R001/R006).

Behind ``FACILITY_FEATURES=inventory_counts``. A count records what someone
saw on the shelf, when, and why the number changed. The previous figure
stays in ``count_history``; nothing is ever overwritten silently. A count of
"unknown" is allowed and stays unknown, never zero. This is not usage,
receiving or waste: those lanes are not built (docs/G9_DEFERRED_CATALOG_ROWS.md).
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Dict

from fastapi import HTTPException
from pymongo import ReturnDocument

from core.inventory_stock import confirmed_quantity, inventory_read_projection
from core.tenancy import barn_filter

MAX_HISTORY = 200
_REQUEST_ID = re.compile(r"^[A-Za-z0-9_-]{6,128}$")

# What the inventory pages may not do yet, and why. Shown, not hidden.
UNAVAILABLE = {
    "lots_and_expiry": "Lots and expiry dates are not tracked yet.",
    "purchasing": "Purchase orders and vendor approvals are not available yet.",
    "receiving": "Receiving deliveries against an order is not available yet.",
    "usage": "Usage is not recorded against stock yet; a feed plan is not consumption.",
    "waste": "Waste and spoilage records are not available yet.",
    "forecast": "Stock forecasts are not available yet.",
    "restock_requests": "Restock requests are not available yet. The reorder level is a threshold only.",
}


def capabilities(counts_enabled: bool) -> Dict[str, Any]:
    from core import restock_requests
    unavailable = dict(UNAVAILABLE)
    if restock_requests.enabled():
        unavailable.pop("restock_requests", None)  # FF-24-R008 is on: requests live beside the inventory list
    from core import inventory_operations
    for key in inventory_operations.unavailable_for_counts():  # FF-24-R002/R003/R004/R005/R007 lanes that are on
        unavailable.pop(key, None)
    return {"counts": counts_enabled, "restock_requests": restock_requests.enabled(), "unavailable": unavailable}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _instant(value: Any) -> str:
    if not isinstance(value, str) or len(value) > 64:
        raise HTTPException(422, "observed_at must be a date and time with a timezone offset.")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(422, "observed_at must be a date and time with a timezone offset.")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise HTTPException(422, "observed_at must say its timezone offset.")
    if parsed > datetime.now(timezone.utc):
        raise HTTPException(422, "observed_at cannot be in the future.")
    return parsed.astimezone(timezone.utc).isoformat()


async def record_count(db, user, item_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(item_id, str) or not item_id or len(item_id) > 100:
        raise HTTPException(404, "Inventory item not found")
    request_id = body.get("request_id")
    if not isinstance(request_id, str) or not _REQUEST_ID.match(request_id):
        raise HTTPException(422, "request_id must be 6 to 128 letters, digits, '-' or '_'.")
    version = body.get("count_version")
    if type(version) is not int or version < 0:
        raise HTTPException(422, "count_version must be the whole-number count version you last read (0 if never counted).")
    raw = body.get("quantity")
    quantity = None if raw is None else confirmed_quantity(raw)
    if raw is not None and (quantity is None or quantity < 0):
        raise HTTPException(422, "quantity must be a finite number of zero or more, or null for unknown.")
    reason = body.get("reason")
    if not isinstance(reason, str) or not reason.strip() or len(reason.strip()) > 500:
        raise HTTPException(422, "reason is required (at most 500 characters).")
    observed_at = _instant(body.get("observed_at"))

    query = barn_filter(user, {"id": item_id, "archived_at": {"$exists": False}})
    current = await db.inventory.find_one(query, {"_id": 0})
    if not current:
        raise HTTPException(404, "Inventory item not found")
    for entry in current.get("count_history") or []:
        if entry.get("request_id") == request_id:
            same = (entry.get("quantity"), entry.get("reason"), entry.get("observed_at")) == (quantity, reason.strip(), observed_at)
            if not same:
                raise HTTPException(409, {"code": "request_id_reused", "message": "That request id was already used for a different count."})
            return {"item": inventory_read_projection(current), "replayed": True}
    stored = int(current.get("count_version") or 0)
    if version != stored:
        raise HTTPException(409, {"code": "count_changed", "message": "Someone recorded a newer count. Review it first.",
                                  "current": inventory_read_projection(current)})
    if len(current.get("count_history") or []) >= MAX_HISTORY:
        raise HTTPException(422, "This item's count history is full.")
    entry = {"request_id": request_id, "previous": confirmed_quantity(current.get("quantity")), "quantity": quantity,
             "unit": current.get("unit"), "reason": reason.strip(), "observed_at": observed_at,
             "by_user_id": user.get("id"), "by_name": user.get("full_name") or "Staff member", "at": _now()}
    fence = {**query, "count_version": stored} if stored else {**query, "$or": [{"count_version": {"$exists": False}}, {"count_version": 0}]}
    updated = await db.inventory.find_one_and_update(
        fence, {"$set": {"quantity": quantity, "quantity_observed_at": observed_at, "updated_at": entry["at"]},
                "$inc": {"count_version": 1}, "$push": {"count_history": entry}},
        projection={"_id": 0}, return_document=ReturnDocument.AFTER)
    if updated is None:
        latest = await db.inventory.find_one(query, {"_id": 0})
        # The same request sent twice at once: the second gets the first's result.
        if latest and any(e.get("request_id") == request_id for e in latest.get("count_history") or []):
            return {"item": inventory_read_projection(latest), "replayed": True}
        raise HTTPException(409, {"code": "count_changed", "message": "Someone recorded a newer count. Review it first.",
                                  "current": inventory_read_projection(latest) if latest else None})
    return {"item": inventory_read_projection(updated), "replayed": False}
