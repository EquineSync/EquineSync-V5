"""Shared restock requests and purchasing progress (FF-24-R008).

Behind ``FACILITY_FEATURES=restock_requests``. Inventory stays G9-deferred
(FD-2026-09-18-03), so this ships dormant.

QR-059 (accepted): "Provide a shared restock-request list where eligible
staff or explicitly configured thresholds can raise a need. ... An authorized
purchaser reviews requests, combines genuine duplicates, assigns
responsibility and tracks Requested → Approved → Ordered → Received. A request
does not place an order or charge a client, and an Ordered status is not
receipt or actual stock. Map Received and any stock posting to the original
inventory/receiving contract before implementation."

* Staff who work operations raise a request by hand, for a supply or a
  replacement piece of equipment, with or without a linked inventory item.
* An item's reorder level is a configured threshold only when it is above
  zero; a threshold raises a request only from a confirmed count at or below
  it (an unknown quantity never does), and never twice while one is open.
* Barn management is the authorized purchaser: it approves, declines with a
  reason, combines a duplicate into another open request, assigns who is
  responsible, and moves Approved → Ordered → Received.
* Received changes no stock: posting stock needs the receiving contract,
  which does not exist yet (FF-24-R004), and capabilities says so.
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from core.inventory_stock import confirmed_quantity, stock_is_low
from core.permissions import can, require_permission
from core.tenancy import barn_filter, resolve_barn_id

FEATURE = "restock_requests"
COLLECTION = "restock_requests"
RAISE_CAP = "operations:write"
PURCHASE_CAP = "barn:manage"
KINDS = ("supply", "equipment")
OPEN = ("requested", "approved", "ordered")
MOVES = {
    "approve": (("requested",), "approved"),
    "decline": (("requested",), "declined"),
    "order": (("approved",), "ordered"),
    "receive": (("ordered",), "received"),
    # An approved or ordered need that falls through (a backorder, say) closes with a reason.
    "cancel": (("approved", "ordered"), "cancelled"),
}
_ID = re.compile(r"^[A-Za-z0-9_-]{1,100}$")
_REQUEST_ID = re.compile(r"^[A-Za-z0-9_-]{6,128}$")
UNAVAILABLE = {
    "stock_posting": "Received does not change stock: receiving against an order is not available yet.",
    "orders": "A request places no order and charges no one.",
}
_indexed: set = set()


def enabled() -> bool:
    from core import facility_features
    return facility_features.enabled(FEATURE)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def _text(value: Any, field: str, limit: int, required: bool = False) -> Optional[str]:
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise HTTPException(422, f"{field} is required.")
        return None
    if not isinstance(value, str) or len(value.strip()) > limit:
        raise HTTPException(422, f"{field} is text of at most {limit} characters.")
    return value.strip()


def _actor(user: Dict[str, Any]) -> Dict[str, Any]:
    return {"user_id": user.get("id"), "name": user.get("full_name") or user.get("name") or "Staff"}


def _view(row: Dict[str, Any]) -> Dict[str, Any]:
    return {k: row.get(k) for k in ("id", "item_label", "inventory_item_id", "kind", "quantity_text", "note", "status",
                                    "source", "requested_by", "assignee", "combined_into", "decline_reason",
                                    "cancel_reason", "history", "version", "created_at", "updated_at")}


def _an_id(value: Any, field: str) -> str:
    if not isinstance(value, str) or not _ID.match(value):
        raise HTTPException(422, f"{field} must be an id.")
    return value


async def _ensure_indexes(db) -> None:
    if id(db) in _indexed:
        return
    await db[COLLECTION].create_index([("barn_id", 1), ("create_request_id", 1)], unique=True, name="restock_request_id",
                                      partialFilterExpression={"create_request_id": {"$type": "string"}})
    # A threshold raises one open request per item.
    await db[COLLECTION].create_index([("barn_id", 1), ("threshold_item_id", 1)], unique=True, name="restock_open_threshold",
                                      partialFilterExpression={"threshold_item_id": {"$type": "string"}})
    _indexed.add(id(db))


def _no_count_since_receipt(prior: Dict[str, Any], item: Dict[str, Any]) -> bool:
    if prior.get("received_counts") is not None:
        return prior["received_counts"] == len(item.get("count_history") or [])
    return prior.get("received_count_version") == int(item.get("count_version") or 0)  # recorded before counts were tracked


def capabilities(user) -> Dict[str, Any]:
    on = enabled()
    return {"enabled": on, "can_raise": on and can(user, RAISE_CAP), "can_purchase": on and can(user, PURCHASE_CAP),
            "kinds": list(KINDS), "unavailable": _unavailable() if on else {}}


def _unavailable() -> Dict[str, str]:
    out = dict(UNAVAILABLE)
    from core import inventory_operations
    if inventory_operations.enabled(inventory_operations.PURCHASING):
        # FF-24-R004 is on: stock posts when a purchase order is received, not from a request.
        out["stock_posting"] = "A request's Received changes no stock; stock is added when a purchase order is received."
    return out


async def list_requests(db, user, scope: str = "open") -> List[Dict[str, Any]]:
    require_permission(user, RAISE_CAP)
    query = barn_filter(user, {"status": {"$in": list(OPEN)}} if scope == "open" else {})
    rows = await db[COLLECTION].find(query, {"_id": 0}).sort("created_at", -1).to_list(500)
    return [_view(r) for r in rows]


async def raise_request(db, user, body: Dict[str, Any]) -> Dict[str, Any]:
    require_permission(user, RAISE_CAP)
    await _ensure_indexes(db)
    barn_id = resolve_barn_id(user)
    request_id = body.get("request_id")
    if not isinstance(request_id, str) or not _REQUEST_ID.match(request_id):
        raise HTTPException(422, "request_id must be 6 to 128 letters, digits, '-' or '_'.")
    submitted = {k: body.get(k) for k in ("kind", "item_label", "inventory_item_id", "quantity_text", "note")}
    fingerprint = _digest(submitted)  # what was sent, so a resend matches even if the item changed since
    prior = await db[COLLECTION].find_one({"barn_id": barn_id, "create_request_id": request_id}, {"_id": 0})
    if prior:
        if prior.get("create_fingerprint") != fingerprint:
            raise HTTPException(409, {"code": "request_id_reused", "message": "That request id was used for a different request."})
        return {**_view(prior), "replayed": True}
    kind = body.get("kind")
    if kind not in KINDS:
        raise HTTPException(422, "kind must be supply or equipment.")
    item_id = body.get("inventory_item_id")
    label = _text(body.get("item_label"), "item_label", 120, required=item_id is None)
    if item_id is not None:
        item = await db.inventory.find_one({"id": _an_id(item_id, "inventory_item_id"), "barn_id": barn_id,
                                            "archived_at": {"$exists": False}}, {"_id": 0, "name": 1})
        if not item:
            raise HTTPException(422, "That inventory item is not current in this barn.")
        label = label or item.get("name")
    fields = {"item_label": label, "inventory_item_id": item_id, "kind": kind,
              "quantity_text": _text(body.get("quantity_text"), "quantity_text", 60),
              "note": _text(body.get("note"), "note", 1000)}
    now = _now()
    doc = {"id": "rst_" + uuid.uuid4().hex[:20], "barn_id": barn_id, **fields, "status": "requested", "source": "manual",
           "requested_by": _actor(user), "assignee": None, "combined_into": None, "decline_reason": None,
           "history": [{"action": "requested", "by": _actor(user), "at": now}], "version": 1,
           "create_request_id": request_id, "create_fingerprint": fingerprint, "created_at": now, "updated_at": now}
    try:
        await db[COLLECTION].insert_one(dict(doc))
    except DuplicateKeyError:
        return await raise_request(db, user, body)
    return {**_view(doc), "replayed": False}


async def raise_from_thresholds(db, user) -> Dict[str, Any]:
    """Raise one request per item whose confirmed count is at or below its
    configured reorder level, unless one is already open for it."""
    require_permission(user, RAISE_CAP)
    await _ensure_indexes(db)
    barn_id = resolve_barn_id(user)
    items = await db.inventory.find({"barn_id": barn_id, "archived_at": {"$exists": False}},
                                    {"_id": 0, "id": 1, "name": 1, "quantity": 1, "reorder_at": 1, "count_version": 1,
                                     "count_history": 1}).to_list(2000)
    # Any open request for an item (manual or from a threshold) already covers it, and a
    # received request covers it until a newer count is recorded (receiving posts no stock).
    covered = {row["inventory_item_id"]: row for row in await db[COLLECTION].find(
        {"barn_id": barn_id, "inventory_item_id": {"$type": "string"},
         "$or": [{"status": {"$in": list(OPEN)}}, {"status": "received"}]},
        {"_id": 0, "inventory_item_id": 1, "status": 1, "received_count_version": 1, "received_counts": 1}).to_list(5000)
        if row["status"] in OPEN or row.get("received_count_version") is not None or row.get("received_counts") is not None}
    raised, skipped_unknown = [], 0
    now = _now()
    for item in items:
        level = confirmed_quantity(item.get("reorder_at"))
        if level is None or level <= 0:
            continue  # no threshold configured
        low = stock_is_low(item)
        if low is None:
            skipped_unknown += 1  # an unknown count raises nothing
            continue
        if not low:
            continue
        prior = covered.get(item["id"])
        if prior and (prior["status"] in OPEN or _no_count_since_receipt(prior, item)):
            continue
        quantity = confirmed_quantity(item.get("quantity"))
        doc = {"id": "rst_" + uuid.uuid4().hex[:20], "barn_id": barn_id, "item_label": item.get("name") or "Item",
               "inventory_item_id": item["id"], "kind": "supply", "quantity_text": None,
               "note": f"Confirmed count {quantity:g} is at or below the reorder level {level:g}.",
               "status": "requested", "source": "threshold", "threshold_item_id": item["id"],
               "requested_by": _actor(user), "assignee": None, "combined_into": None, "decline_reason": None,
               "history": [{"action": "requested", "by": _actor(user), "at": now, "source": "threshold"}],
               "version": 1, "created_at": now, "updated_at": now}
        try:
            await db[COLLECTION].insert_one(dict(doc))
            raised.append(doc["id"])
        except DuplicateKeyError:
            pass  # one is already open for this item
    return {"raised": raised, "skipped_unknown_quantity": skipped_unknown}


async def _staff(db, barn_id: str, user_id: Any) -> Dict[str, Any]:
    """A current staff member of this barn, home or by membership (the
    maintenance module's rule, core/facility_maintenance.py)."""
    from core.facility_maintenance import _staff_member
    try:
        return await _staff_member(db, barn_id, user_id, "assignee_id")
    except HTTPException:
        raise HTTPException(422, "assignee_id names a current staff member of this barn.")


async def people(db, user) -> List[Dict[str, Any]]:
    """Who a purchaser can make responsible: current staff of this barn."""
    require_permission(user, PURCHASE_CAP)
    from core.account_memberships import PRINCIPAL_STATUS_PROJECTION, principal_is_current
    from core.permissions import STAFF_ASSIGNMENT_TARGET_ROLES
    rows = await db.users.find({"barn_id": resolve_barn_id(user), "role": {"$in": sorted(STAFF_ASSIGNMENT_TARGET_ROLES)}},
                               {**PRINCIPAL_STATUS_PROJECTION, "id": 1, "full_name": 1}).to_list(500)
    return [{"id": r["id"], "name": r.get("full_name") or "Staff"} for r in rows if principal_is_current(r)]


async def act(db, user, request_id_: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """An authorized purchaser moves, declines, combines or assigns a request, by version."""
    require_permission(user, PURCHASE_CAP)
    barn_id = resolve_barn_id(user)
    current = await db[COLLECTION].find_one({"id": str(request_id_)[:100], "barn_id": barn_id}, {"_id": 0})
    if not current:
        raise HTTPException(404, "Restock request not found")
    version = body.get("version")
    if type(version) is not int:
        raise HTTPException(422, "version must be the whole-number version you last read.")
    if version != current["version"]:
        raise HTTPException(409, {"code": "request_changed", "message": "This request changed. Review it first.", "current": _view(current)})
    action = body.get("action")
    now = _now()
    sets: Dict[str, Any] = {}
    entry: Dict[str, Any] = {"action": action, "by": _actor(user), "at": now}
    if action in MOVES:
        before, after = MOVES[action]
        if current["status"] not in before:
            raise HTTPException(409, {"code": "wrong_state", "message": f"Only a {' or '.join(before)} request can be marked {after}."})
        sets["status"] = after
        if action in ("decline", "cancel"):
            sets[f"{action}_reason"] = entry["reason"] = _text(body.get("reason"), "reason", 500, required=True)
        if action == "receive" and current.get("inventory_item_id"):
            item = await db.inventory.find_one({"id": current["inventory_item_id"], "barn_id": barn_id},
                                               {"_id": 0, "count_version": 1, "count_history": 1})
            # The item is covered until a count newer than this receipt is recorded. Counts are
            # the count history (a usage or a receipt also moves count_version, but is not a count).
            sets["received_counts"] = len((item or {}).get("count_history") or [])
    elif action == "combine":
        if current["status"] not in ("requested", "approved"):
            raise HTTPException(409, {"code": "wrong_state", "message": "Only a requested or approved request can be combined."})
        target = await db[COLLECTION].find_one({"id": _an_id(body.get("into_id"), "into_id"), "barn_id": barn_id,
                                                "status": {"$in": list(OPEN)}}, {"_id": 0, "id": 1})
        if not target or target["id"] == current["id"]:
            raise HTTPException(422, "Combine into another open request in this barn.")
        sets.update(status="combined", combined_into=target["id"])
        entry["into_id"] = target["id"]
    elif action == "assign":
        if current["status"] not in OPEN:
            raise HTTPException(409, {"code": "wrong_state", "message": "Only an open request takes an assignee."})
        sets["assignee"] = await _staff(db, barn_id, body.get("assignee_id"))
        entry["assignee_id"] = sets["assignee"]["user_id"]
    else:
        raise HTTPException(422, "action must be approve, decline, order, receive, cancel, combine or assign.")
    unset = {"threshold_item_id": ""} if sets.get("status") in ("declined", "combined", "received", "cancelled") else {}
    update: Dict[str, Any] = {"$set": {**sets, "updated_at": now, "updated_by": user.get("id")},
                              "$inc": {"version": 1}, "$push": {"history": entry}}
    if unset:
        update["$unset"] = unset  # a closed request frees its item's threshold slot
    saved = await db[COLLECTION].find_one_and_update({"id": current["id"], "barn_id": barn_id, "version": version}, update,
                                                     projection={"_id": 0}, return_document=ReturnDocument.AFTER)
    if saved is None:
        latest = await db[COLLECTION].find_one({"id": current["id"], "barn_id": barn_id}, {"_id": 0}) or current
        raise HTTPException(409, {"code": "request_changed", "message": "This request changed. Review it first.", "current": _view(latest)})
    if action == "combine":
        target = await db[COLLECTION].find_one({"id": sets["combined_into"], "barn_id": barn_id}, {"_id": 0, "status": 1, "combined_into": 1})
        if not target or target.get("status") not in OPEN:
            # The target closed meanwhile (two combined into each other): undo ours.
            await db[COLLECTION].update_one({"id": current["id"], "barn_id": barn_id, "version": saved["version"]},
                                            {"$set": {"status": current["status"], "combined_into": None,
                                                      **({"threshold_item_id": current["threshold_item_id"]} if current.get("threshold_item_id") else {})},
                                             "$inc": {"version": 1},
                                             "$push": {"history": {"action": "combine_undone", "by": _actor(user), "at": _now()}}})
            raise HTTPException(409, {"code": "combine_target_closed", "message": "The other request closed meanwhile. Nothing was combined."})
    if action in ("decline", "cancel"):
        # FF-24-R003: the requester is told, after the decision is saved; the notice never changes it or the reply.
        from core import restock_notices
        await restock_notices.emit_closed(db, saved, action, user)
    return _view(saved)
