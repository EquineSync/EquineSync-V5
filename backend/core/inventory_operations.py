"""Inventory lots and expiry review, purchase orders and receiving, usage and
a usage forecast (FF-24-R002/R003/R004/R005/R007).

Inventory is G9-deferred (FD-2026-09-18-03), so each lane ships dormant behind
its own ``FACILITY_FEATURES`` token: ``inventory_lots``, ``inventory_purchasing``
and ``inventory_usage``.

Founder decision, 27 Oct (FOUNDER_ROW_DECISIONS_2026-10-27 row 7, "Simple
defaults, dormant"):
  (1) The barn owner or manager reviews expired or suspect stock.
  (2) The authorized purchaser from QR-059 approves purchase orders.
  (3) Receiving records the quantity against each order line; a difference is
      flagged to the purchaser, never auto-adjusted.
  (4) Usage reduces stock only when recorded against a completed task or a
      manual usage entry.
  (5) The forecast is average daily use over the last 30 days, shown as an
      estimate.
  (6) The barn owns the equipment record.

* Stock changes (a receipt, a usage) move the item's confirmed quantity and
  its count version together, in one write, so a counted correction made at
  the same time is refused as stale rather than overwritten. An unknown
  quantity stays unknown: a receipt or usage is recorded against it, never
  turned into a number. Stock never goes below zero by a usage: count first.
* A lot is a label, an optional quantity and an optional expiry for one
  item. Staff flag a lot as suspect; an expired or flagged lot waits for the
  owner or manager to review it as usable or not usable. A review never
  changes stock (waste reasons are not decided: FF-24-R006).
* The purchaser (``barn:manage``, as for restock requests) approves, marks
  ordered or cancels a purchase order. Staff record what arrived per line;
  receiving adds it to stock; any difference from the order is flagged to the
  purchaser when the receiving is marked complete, and nothing is adjusted.
* No prices, currencies or vendor records: those are not decided.
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from core.inventory_stock import confirmed_quantity
from core.permissions import can, require_permission
from core.tenancy import resolve_barn_id

LOTS, PURCHASING, USAGE = "inventory_lots", "inventory_purchasing", "inventory_usage"
LOT_COLLECTION = "inventory_lots"
PO_COLLECTION = "inventory_purchase_orders"
# Every recorded use, for the forecast (the item keeps only its latest stock changes).
USAGE_LEDGER = "inventory_usage_entries"
STAFF_CAP = "operations:write"
PURCHASE_CAP = "barn:manage"
REVIEWERS = {"admin", "barn_owner", "barn_manager"}
MAX_EVENTS = 500
MAX_LINES = 50
FORECAST_DAYS = 30
_REQUEST_ID = re.compile(r"^[A-Za-z0-9_-]{6,128}$")
_indexed: set = set()
PO_MOVES = {
    "approve": (("awaiting_approval",), "approved"),
    "order": (("approved",), "ordered"),
    "cancel": (("awaiting_approval", "approved", "ordered"), "cancelled"),
}
UNAVAILABLE = {
    "prices": "Prices, currencies and vendor records are not available yet.",
    "waste": "Waste and spoilage records are not available yet: a lot reviewed as not usable changes no stock.",
}


def enabled(token: str) -> bool:
    from core import facility_features
    return facility_features.enabled(token)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _role(user: Dict[str, Any]) -> str:
    return str((user or {}).get("role") or "").strip().lower()


def _actor(user: Dict[str, Any]) -> Dict[str, Any]:
    return {"id": user.get("id"), "name": user.get("full_name") or "Staff member"}


def _id(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 100:
        raise HTTPException(422, f"{field} must be an id.")
    return value


def _text(value: Any, field: str, limit: int, required: bool = False) -> Optional[str]:
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise HTTPException(422, f"{field} is required.")
        return None
    if not isinstance(value, str) or len(value.strip()) > limit:
        raise HTTPException(422, f"{field} is text of at most {limit} characters.")
    return value.strip()


def _request_id(value: Any) -> str:
    if not isinstance(value, str) or not _REQUEST_ID.match(value):
        raise HTTPException(422, "request_id must be 6 to 128 letters, digits, '-' or '_'.")
    return value


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def _positive(value: Any, field: str, *, zero: bool = False) -> float:
    quantity = confirmed_quantity(value) if not isinstance(value, str) else None
    if quantity is None or quantity < 0 or (quantity == 0 and not zero) or quantity > 1_000_000:
        raise HTTPException(422, f"{field} must be a number {'of zero or more' if zero else 'above zero'}.")
    return quantity


def _instant(value: Any, field: str) -> str:
    if value is None:
        return _now()
    if not isinstance(value, str) or len(value) > 64:
        raise HTTPException(422, f"{field} must be a date and time with a timezone offset.")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(422, f"{field} must be a date and time with a timezone offset.")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise HTTPException(422, f"{field} must say its timezone offset.")
    if parsed > datetime.now(timezone.utc) + timedelta(minutes=5):
        raise HTTPException(422, f"{field} cannot be in the future.")
    return parsed.astimezone(timezone.utc).isoformat()


def _date(value: Any, field: str) -> Optional[str]:
    if value is None or value == "":
        return None
    if isinstance(value, str) and len(value) == 10:
        try:
            return date.fromisoformat(value).isoformat()
        except ValueError:
            pass
    raise HTTPException(422, f"{field} is a date, YYYY-MM-DD.")


async def barn_today(db, barn_id: str) -> date:
    from core.barn_clock import barn_zone
    return datetime.now(timezone.utc).astimezone(await barn_zone(db, barn_id)).date()


async def _item(db, barn_id: str, item_id: Any) -> Dict[str, Any]:
    item = await db.inventory.find_one({"id": _id(item_id, "item_id"), "barn_id": barn_id,
                                        "archived_at": {"$exists": False}}, {"_id": 0})
    if not item:
        raise HTTPException(404, "Inventory item not found")
    return item


def _conflict(code: str, message: str, **extra: Any) -> HTTPException:
    return HTTPException(409, {"code": code, "message": message, **extra})


async def _ensure_indexes(db) -> None:
    if id(db) in _indexed:
        return
    await db[PO_COLLECTION].create_index([("barn_id", 1), ("create_request_id", 1)], unique=True, name="po_request_id")
    await db[USAGE_LEDGER].create_index([("barn_id", 1), ("request_id", 1)], unique=True, name="usage_request_id")
    await db[USAGE_LEDGER].create_index([("barn_id", 1), ("used_at", -1)], name="usage_recent")
    await db[LOT_COLLECTION].create_index([("barn_id", 1), ("create_request_id", 1)], unique=True, name="lot_request_id",
                                          partialFilterExpression={"create_request_id": {"$type": "string"}})
    _indexed.add(id(db))


# ---------------- stock changes ----------------

async def apply_stock_change(db, user: Dict[str, Any], barn_id: str, item_id: str, delta: float, kind: str,
                             ref: Dict[str, Any], request_id: str, effective_at: Optional[str] = None) -> Dict[str, Any]:
    """Move confirmed stock by ``delta`` with the count version, once per request id (the item
    keeps its latest 500 changes, which is the replay window). A change that happened before
    the current count was observed is recorded but moves nothing: the count already shows it."""
    item = await _item(db, barn_id, item_id)
    for event in item.get("stock_events") or []:
        if event.get("request_id") == request_id:
            if (event.get("delta"), event.get("kind")) != (delta, kind):
                raise _conflict("request_id_reused", "That request id was already used for a different stock change.")
            return {**event, "replayed": True}
    known = confirmed_quantity(item.get("quantity"))
    observed = item.get("quantity_observed_at")
    counted_after = bool(effective_at and isinstance(observed, str) and effective_at < observed)
    after = known if counted_after or known is None else round(known + delta, 6)
    if after is not None and after < 0:
        raise _conflict("stock_below_zero", f"Recorded stock is {known:g}. Count it before recording more use than that.")
    version = int(item.get("count_version") or 0)
    event = {"id": "stk_" + uuid.uuid4().hex[:20], "request_id": request_id, "kind": kind, "delta": delta,
             "previous": known, "quantity": after, "quantity_known": known is not None, "ref": ref,
             "counted_after": counted_after,
             "by": _actor(user), "at": _now()}
    fence: Dict[str, Any] = {"id": item["id"], "barn_id": barn_id, "archived_at": {"$exists": False}}
    if version:
        fence["count_version"] = version
    else:
        fence["$or"] = [{"count_version": {"$exists": False}}, {"count_version": 0}]
    sets: Dict[str, Any] = {"updated_at": event["at"]}
    if after is not None and not counted_after:
        sets["quantity"] = after
    updated = await db.inventory.find_one_and_update(
        fence, {"$set": sets, "$inc": {"count_version": 1},
                "$push": {"stock_events": {"$each": [event], "$slice": -MAX_EVENTS}}},
        projection={"_id": 0, "id": 1}, return_document=ReturnDocument.AFTER)
    if updated is None:
        raise _conflict("stock_changed", "This item's stock changed meanwhile. Refresh and try again.")
    return {**event, "replayed": False}


# ---------------- usage and forecast (FF-24-R005, R007) ----------------

async def record_usage(db, user: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    require_permission(user, STAFF_CAP)
    barn_id = resolve_barn_id(user)
    request_id = _request_id(body.get("request_id"))
    quantity = _positive(body.get("quantity"), "quantity")
    used_at = _instant(body.get("used_at"), "used_at")
    note = _text(body.get("note"), "note", 300)
    task_id = body.get("task_id")
    ref: Dict[str, Any] = {"used_at": used_at, "note": note, "task_id": None}
    if task_id is not None:
        task = await db.tasks.find_one({"id": _id(task_id, "task_id"), "barn_id": barn_id}, {"_id": 0, "id": 1, "status": 1,
                                                                                              "title": 1})
        if not task:
            raise HTTPException(422, "That task is not in this barn.")
        if task.get("status") != "completed":
            raise HTTPException(422, "Usage is recorded against a completed task, or as a manual entry.")
        ref.update(task_id=task["id"], task_title=task.get("title"))
    elif not note:
        raise HTTPException(422, "A manual usage entry says what the stock was used for.")
    await _ensure_indexes(db)
    item_id = _id(body.get("item_id"), "item_id")
    prior = await db[USAGE_LEDGER].find_one({"barn_id": barn_id, "request_id": request_id}, {"_id": 0})
    if prior and (prior.get("item_id"), prior.get("quantity")) != (item_id, quantity):
        raise _conflict("request_id_reused", "That request id was already used for a different use.")
    event = await apply_stock_change(db, user, barn_id, item_id, -quantity, "usage", ref, f"use:{request_id}",
                                     effective_at=used_at)
    # The forecast's ledger; written again on a replay, so a crash between the two writes heals on retry.
    await db[USAGE_LEDGER].update_one(
        {"barn_id": barn_id, "request_id": request_id},
        {"$setOnInsert": {"barn_id": barn_id, "request_id": request_id, "item_id": item_id, "quantity": quantity,
                          "used_at": event["ref"]["used_at"], "task_id": event["ref"].get("task_id"),
                          "by": event["by"], "recorded_at": event["at"]}}, upsert=True)
    return event


def forecast(item: Dict[str, Any], entries: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Average daily use over the last 30 days, as an estimate beside confirmed stock (QR-058).
    ``entries`` are the item's recorded uses in that window, from the usage ledger."""
    used = sum(float(e.get("quantity") or 0) for e in entries)
    events = len(entries)
    average = used / FORECAST_DAYS
    known = confirmed_quantity(item.get("quantity"))
    days = round(known / average, 1) if known is not None and average > 0 else None
    return {"estimate": True, "window_days": FORECAST_DAYS, "usage_entries": events,
            "average_daily_use": round(average, 3), "days_of_supply": days,
            "note": "Estimate from recorded use in the last 30 days." if events else "No use recorded in the last 30 days."}


# ---------------- lots and expiry review (FF-24-R002) ----------------

def _lot_view(lot: Dict[str, Any], today: date) -> Dict[str, Any]:
    expires = lot.get("expires_on")
    expired = bool(expires and date.fromisoformat(expires) < today)
    review = lot.get("review")
    # A review counts for the condition it saw: one made before the lot expired or was flagged does not clear it.
    reviewed_after = (review or {}).get("at") or ""
    # Expiry is cleared only by a review on a barn day after the lot expired (it is first
    # expired the day after its date); a flag only by a review made after the flag.
    needs = (lot.get("flagged") and (lot["flagged"][-1]["at"] > reviewed_after)) or (
        expired and (not review or (review.get("local_date") or "") <= expires))
    return {**{k: lot.get(k) for k in ("id", "item_id", "item_name", "label", "quantity", "expires_on", "received_on",
                                       "source", "flagged", "review", "version")},
            "expired": expired, "needs_review": bool(needs),
            "usable": None if needs else (review or {}).get("outcome", "usable") == "usable"}


async def create_lot(db, user: Dict[str, Any], body: Dict[str, Any], *, source: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Once per request id (a lot from a receipt uses the receipt and line as its id)."""
    require_permission(user, STAFF_CAP)
    barn_id = resolve_barn_id(user)
    await _ensure_indexes(db)
    request_id = _request_id(body.get("request_id"))
    prior = await db[LOT_COLLECTION].find_one({"barn_id": barn_id, "create_request_id": request_id}, {"_id": 0})
    if prior:
        if (prior.get("item_id"), prior.get("label"), prior.get("expires_on")) != (
                body.get("item_id"), _text(body.get("label"), "label", 80), _date(body.get("expires_on"), "expires_on")):
            raise _conflict("request_id_reused", "That request id was already used for a different lot.")
        return _lot_view(prior, await barn_today(db, barn_id))
    item = await _item(db, barn_id, body.get("item_id"))
    quantity = body.get("quantity")
    doc = {"id": "lot_" + uuid.uuid4().hex[:20], "barn_id": barn_id, "item_id": item["id"], "item_name": item.get("name"),
           "label": _text(body.get("label"), "label", 80), "expires_on": _date(body.get("expires_on"), "expires_on"),
           "quantity": None if quantity is None else _positive(quantity, "quantity", zero=True),
           "received_on": (await barn_today(db, barn_id)).isoformat(), "source": source, "flagged": [], "review": None,
           "version": 1, "created_by": _actor(user), "created_at": _now(), "create_request_id": request_id}
    if not doc["label"] and not doc["expires_on"]:
        raise HTTPException(422, "A lot has a label, an expiry date, or both.")
    try:
        await db[LOT_COLLECTION].insert_one(dict(doc))
    except DuplicateKeyError:
        doc = await db[LOT_COLLECTION].find_one({"barn_id": barn_id, "create_request_id": request_id}, {"_id": 0})
    return _lot_view(doc, await barn_today(db, barn_id))


async def act_on_lot(db, user: Dict[str, Any], lot_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    barn_id = resolve_barn_id(user)
    lot = await db[LOT_COLLECTION].find_one({"id": _id(lot_id, "lot_id"), "barn_id": barn_id}, {"_id": 0})
    if not lot:
        raise HTTPException(404, "Lot not found")
    if body.get("version") != lot.get("version"):
        raise _conflict("lot_changed", "This lot changed. Review it first.")
    action = body.get("action")
    now = _now()
    if action == "flag":
        require_permission(user, STAFF_CAP)
        reason = _text(body.get("reason"), "reason", 300, required=True)
        update = {"$push": {"flagged": {"by": _actor(user), "at": now, "reason": reason}}}
    elif action == "review":
        if _role(user) not in REVIEWERS:
            raise HTTPException(403, "The barn owner or manager reviews expired or suspect stock.")
        outcome = body.get("outcome")
        if outcome not in ("usable", "not_usable"):
            raise HTTPException(422, "outcome is usable or not_usable.")
        note = _text(body.get("note"), "note", 300, required=outcome == "not_usable")
        local_date = (await barn_today(db, barn_id)).isoformat()
        update = {"$set": {"review": {"outcome": outcome, "note": note, "by": _actor(user), "at": now, "local_date": local_date}}}
    else:
        raise HTTPException(422, "action is flag or review.")
    update["$inc"] = {"version": 1}
    saved = await db[LOT_COLLECTION].find_one_and_update({"id": lot["id"], "barn_id": barn_id, "version": lot["version"]},
                                                         update, projection={"_id": 0}, return_document=ReturnDocument.AFTER)
    if saved is None:
        raise _conflict("lot_changed", "This lot changed. Review it first.")
    return _lot_view(saved, await barn_today(db, barn_id))


async def list_lots(db, user: Dict[str, Any], item_id: Optional[str] = None) -> List[Dict[str, Any]]:
    require_permission(user, STAFF_CAP)
    barn_id = resolve_barn_id(user)
    query: Dict[str, Any] = {"barn_id": barn_id}
    if item_id:
        query["item_id"] = _id(item_id, "item_id")
    today = await barn_today(db, barn_id)
    rows = await db[LOT_COLLECTION].find(query, {"_id": 0}).sort("received_on", -1).to_list(1000)
    views = [_lot_view(r, today) for r in rows]
    return sorted(views, key=lambda v: (not v["needs_review"], v.get("expires_on") or "9999"))


# ---------------- purchase orders and receiving (FF-24-R003, R004) ----------------

def _po_view(po: Dict[str, Any]) -> Dict[str, Any]:
    return {k: po.get(k) for k in ("id", "vendor", "lines", "status", "discrepancies", "note", "created_by", "created_at",
                                   "version", "history", "receipts")}


async def create_po(db, user: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    require_permission(user, STAFF_CAP)
    barn_id = resolve_barn_id(user)
    request_id = _request_id(body.get("request_id"))
    fingerprint = _digest({k: body.get(k) for k in ("vendor", "lines", "note")})
    prior = await db[PO_COLLECTION].find_one({"barn_id": barn_id, "create_request_id": request_id}, {"_id": 0})
    if prior:
        if prior.get("create_fingerprint") != fingerprint:
            raise _conflict("request_id_reused", "That request id was used for a different order.")
        return {**_po_view(prior), "replayed": True}
    raw = body.get("lines")
    if not isinstance(raw, list) or not raw or len(raw) > MAX_LINES:
        raise HTTPException(422, f"lines is a list of 1 to {MAX_LINES} order lines.")
    lines = []
    for row in raw:
        if not isinstance(row, dict):
            raise HTTPException(422, "Each line names an item and a quantity.")
        item = await _item(db, barn_id, row["item_id"]) if row.get("item_id") is not None else None
        label = _text(row.get("label"), "label", 120, required=item is None) or (item or {}).get("name")
        lines.append({"id": "pol_" + uuid.uuid4().hex[:12], "item_id": (item or {}).get("id"), "label": label,
                      "quantity": _positive(row.get("quantity"), "quantity"),
                      "unit": _text(row.get("unit"), "unit", 30) or (item or {}).get("unit"), "received": 0.0})
    now = _now()
    doc = {"id": "po_" + uuid.uuid4().hex[:20], "barn_id": barn_id, "vendor": _text(body.get("vendor"), "vendor", 120, required=True),
           "note": _text(body.get("note"), "note", 1000), "lines": lines, "status": "awaiting_approval", "discrepancies": [],
           "receipts": [], "history": [{"action": "created", "by": _actor(user), "at": now}], "version": 1,
           "created_by": _actor(user), "created_at": now, "create_request_id": request_id,
           "create_fingerprint": fingerprint}
    await _ensure_indexes(db)
    try:
        await db[PO_COLLECTION].insert_one(dict(doc))
    except DuplicateKeyError:
        prior = await db[PO_COLLECTION].find_one({"barn_id": barn_id, "create_request_id": request_id}, {"_id": 0})
        if prior and prior.get("create_fingerprint") == fingerprint:
            return {**_po_view(prior), "replayed": True}
        raise _conflict("request_id_reused", "That request id was used for a different order.")
    return {**_po_view(doc), "replayed": False}


async def _po(db, barn_id: str, po_id: str) -> Dict[str, Any]:
    po = await db[PO_COLLECTION].find_one({"id": _id(po_id, "order_id"), "barn_id": barn_id}, {"_id": 0})
    if not po:
        raise HTTPException(404, "Purchase order not found")
    return po


async def act_on_po(db, user: Dict[str, Any], po_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """The purchaser approves, marks ordered or cancels an order, by version."""
    require_permission(user, PURCHASE_CAP)
    barn_id = resolve_barn_id(user)
    po = await _po(db, barn_id, po_id)
    action = body.get("action")
    if action not in PO_MOVES:
        raise HTTPException(422, "action is approve, order or cancel.")
    if body.get("version") != po["version"]:
        raise _conflict("order_changed", "This order changed. Review it first.", current=_po_view(po))
    allowed, target = PO_MOVES[action]
    if po["status"] not in allowed:
        raise _conflict("order_state", f"An order that is {po['status'].replace('_', ' ')} cannot be {action}d.")
    entry = {"action": action, "by": _actor(user), "at": _now()}
    if action == "cancel":
        entry["reason"] = _text(body.get("reason"), "reason", 300, required=True)
    saved = await db[PO_COLLECTION].find_one_and_update(
        {"id": po["id"], "barn_id": barn_id, "version": po["version"]},
        {"$set": {"status": target}, "$inc": {"version": 1}, "$push": {"history": entry}},
        projection={"_id": 0}, return_document=ReturnDocument.AFTER)
    if saved is None:
        raise _conflict("order_changed", "This order changed. Review it first.")
    return _po_view(saved)


def _discrepancies(lines: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [{"line_id": line["id"], "label": line["label"], "ordered": line["quantity"], "received": line["received"]}
            for line in lines if round(line["received"], 6) != round(line["quantity"], 6)]


async def receive(db, user: Dict[str, Any], po_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """Record what arrived against each line. Linked items gain the received quantity; a difference
    from the order is flagged to the purchaser when receiving is marked complete, never adjusted."""
    require_permission(user, STAFF_CAP)
    barn_id = resolve_barn_id(user)
    request_id = _request_id(body.get("request_id"))
    po = await _po(db, barn_id, po_id)
    receipt = next((r for r in po.get("receipts") or [] if r["request_id"] == request_id), None)
    fingerprint = _digest({k: body.get(k) for k in ("lines", "complete")})
    if receipt is not None and body.get("lines") and receipt.get("fingerprint") not in (None, fingerprint):
        # Sending the same id again with no lines finishes posting; with different lines it is a different delivery.
        raise _conflict("request_id_reused", "That request id was used for a different delivery.")
    if receipt is None:
        if po["status"] not in ("ordered", "partially_received"):
            raise _conflict("order_state", "Only an ordered purchase order is received.")
        if body.get("version") != po["version"]:
            raise _conflict("order_changed", "This order changed. Review it first.", current=_po_view(po))
        raw = body.get("lines")
        if not isinstance(raw, list) or not raw or len(raw) > MAX_LINES:
            raise HTTPException(422, "lines lists what arrived for each order line.")
        by_id = {line["id"]: line for line in po["lines"]}
        entries: List[Dict[str, Any]] = []
        for row in raw:
            if not isinstance(row, dict) or row.get("line_id") not in by_id or row["line_id"] in {e["line_id"] for e in entries}:
                raise HTTPException(422, "Each received line names one line of this order, once.")
            entries.append({"line_id": row["line_id"], "quantity": _positive(row.get("quantity"), "quantity", zero=True),
                            "lot_label": _text(row.get("lot_label"), "lot_label", 80),
                            "expires_on": _date(row.get("expires_on"), "expires_on"), "stock_posted": False})
        complete = body.get("complete") is True
        lines = [dict(line) for line in po["lines"]]
        for entry in entries:
            line = next(x for x in lines if x["id"] == entry["line_id"])
            line["received"] = round(line["received"] + entry["quantity"], 6)
        discrepancies = _discrepancies(lines) if complete else [
            d for d in _discrepancies(lines) if d["received"] > d["ordered"]]  # over-delivery shows at once
        status = "received" if complete or not _discrepancies(lines) else "partially_received"
        now = _now()
        receipt = {"request_id": request_id, "by": _actor(user), "at": now, "lines": entries, "complete": complete,
                   "fingerprint": fingerprint}
        previous = {(d["line_id"], d["received"]) for d in po.get("discrepancies") or []}
        saved = await db[PO_COLLECTION].find_one_and_update(
            {"id": po["id"], "barn_id": barn_id, "version": po["version"]},
            {"$set": {"lines": lines, "status": status, "discrepancies": discrepancies}, "$inc": {"version": 1},
             "$push": {"receipts": receipt, "history": {"action": "received", "by": _actor(user), "at": now,
                                                        "complete": complete}}},
            projection={"_id": 0}, return_document=ReturnDocument.AFTER)
        if saved is None:
            raise _conflict("order_changed", "This order changed. Review it first.")
        po = saved
        fresh = [d for d in discrepancies if (d["line_id"], d["received"]) not in previous]
        if fresh:  # each difference is told once, not again with every later delivery
            await _notify_purchasers(db, barn_id, po, fresh)
    # Post stock for each received line; a retry with the same request id finishes any left unposted.
    problems = []
    for index, entry in enumerate(receipt["lines"]):
        if entry.get("stock_posted"):
            continue
        line = next(x for x in po["lines"] if x["id"] == entry["line_id"])
        posted = True
        if line.get("item_id") and entry["quantity"] > 0:
            try:
                await apply_stock_change(db, user, barn_id, line["item_id"], entry["quantity"], "receipt",
                                         {"order_id": po["id"], "line_id": line["id"]}, f"rcv:{request_id}:{line['id']}")
            except HTTPException as error:
                posted = False
                problems.append({"line_id": line["id"], "detail": error.detail})
            if posted and enabled(LOTS) and (entry.get("lot_label") or entry.get("expires_on")):
                await create_lot(db, user, {"item_id": line["item_id"], "label": entry.get("lot_label"),
                                            "expires_on": entry.get("expires_on"), "quantity": entry["quantity"],
                                            "request_id": f"lot-{_digest([request_id, line['id']])[:40]}"},
                                 source={"order_id": po["id"], "line_id": line["id"], "receipt": request_id})
        if posted:
            await db[PO_COLLECTION].update_one({"id": po["id"], "barn_id": barn_id, "receipts.request_id": request_id},
                                               {"$set": {f"receipts.$.lines.{index}.stock_posted": True}})
    latest = await _po(db, barn_id, po["id"])
    return {**_po_view(latest), "stock_problems": problems}


async def _purchaser_ids(db, barn_id: str) -> List[str]:
    """Current owners and managers of this barn, by home barn or an active membership here."""
    from core.account_memberships import PRINCIPAL_STATUS_PROJECTION, principal_is_current
    from core.permissions import SETUP_ROLES
    roles = sorted(SETUP_ROLES)
    linked = {r["user_id"] for r in await db.account_memberships.find(
        {"membership_status": "active", "account_type": "facility", "role": {"$in": roles},
         "$or": [{"barn_id": barn_id}, {"account_id": barn_id}]}, {"_id": 0, "user_id": 1}).to_list(500) if r.get("user_id")}
    rows = await db.users.find({"$or": [{"barn_id": barn_id, "role": {"$in": roles}}, {"id": {"$in": sorted(linked)}}]},
                               {**PRINCIPAL_STATUS_PROJECTION, "id": 1}).to_list(500)
    return [r["id"] for r in rows if principal_is_current(r)]


async def _notify_purchasers(db, barn_id: str, po: Dict[str, Any], discrepancies: List[Dict[str, Any]]) -> None:
    ids = await _purchaser_ids(db, barn_id)
    summary = "; ".join(f"{d['label']}: ordered {d['ordered']:g}, received {d['received']:g}" for d in discrepancies[:5])
    for uid in ids:
        await db.notifications.insert_one({
            "id": "ntf_" + uuid.uuid4().hex[:20], "user_id": uid, "event_id": po["id"], "event_type": "purchase_order_discrepancy",
            "category": "inventory", "title": f"Order from {po['vendor']} arrived different from what was ordered",
            "summary": summary, "task_id": None, "subject_horse_ids": [], "occurred_at": _now(), "read_at": None,
            "created_at": _now()})


async def list_pos(db, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    require_permission(user, STAFF_CAP)
    barn_id = resolve_barn_id(user)
    rows = await db[PO_COLLECTION].find({"barn_id": barn_id}, {"_id": 0}).sort("created_at", -1).to_list(200)
    return [_po_view(r) for r in rows]


# ---------------- reads ----------------

def capabilities(user: Dict[str, Any]) -> Dict[str, Any]:
    lanes = {"lots": enabled(LOTS), "purchasing": enabled(PURCHASING), "usage": enabled(USAGE)}
    return {**lanes, "enabled": any(lanes.values()), "can_record": any(lanes.values()) and can(user, STAFF_CAP),
            "can_purchase": lanes["purchasing"] and can(user, PURCHASE_CAP),
            "can_review": lanes["lots"] and _role(user) in REVIEWERS,
            "unavailable": dict(UNAVAILABLE) if any(lanes.values()) else {}}


async def items_with_forecast(db, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    require_permission(user, STAFF_CAP)
    barn_id = resolve_barn_id(user)
    rows = await db.inventory.find({"barn_id": barn_id, "archived_at": {"$exists": False}},
                                   {"_id": 0, "id": 1, "name": 1, "unit": 1, "quantity": 1, "stock_events": 1}).to_list(1000)
    now = datetime.now(timezone.utc)
    window = await db[USAGE_LEDGER].find(
        {"barn_id": barn_id, "used_at": {"$gte": (now - timedelta(days=FORECAST_DAYS)).isoformat(), "$lte": now.isoformat()}},
        {"_id": 0, "item_id": 1, "quantity": 1}).to_list(None)
    by_item: Dict[str, List[Dict[str, Any]]] = {}
    for entry in window:
        by_item.setdefault(entry["item_id"], []).append(entry)
    out = []
    for row in sorted(rows, key=lambda r: str(r.get("name") or "").lower()):
        events = row.get("stock_events") or []
        out.append({"id": row["id"], "name": row.get("name"), "unit": row.get("unit"),
                    "quantity": confirmed_quantity(row.get("quantity")), "forecast": forecast(row, by_item.get(row["id"], [])),
                    "recent_changes": [{k: e.get(k) for k in ("kind", "delta", "quantity", "quantity_known", "counted_after",
                                                              "at", "by", "ref")}
                                       for e in events[-5:]][::-1]})
    return out


def unavailable_for_counts() -> Tuple[str, ...]:
    """The not-built notes on the inventory page that a switched-on lane replaces."""
    gone: List[str] = []
    if enabled(LOTS):
        gone.append("lots_and_expiry")
    if enabled(PURCHASING):
        gone += ["purchasing", "receiving"]
    if enabled(USAGE):
        gone += ["usage", "forecast"]
    return tuple(gone)
