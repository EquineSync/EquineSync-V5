"""Inventory expiry and holds, purchase orders and receiving, usage and a
usage forecast (FF-24-R002/R003/R004/R005/R007).

Inventory is G9-deferred (FD-2026-09-18-03), so each lane ships dormant behind
its own ``FACILITY_FEATURES`` token: ``inventory_expiry``, ``inventory_purchasing``
and ``inventory_usage``.

Founder decisions, 27 Oct, final (FOUNDER_ROW_DECISIONS_2026-10-27 Part C, B5, B6):
  "Expiry date only with a warning (no lot model). The owner or manager can
  mark suspect stock (recall, damage) as held. Usage reduces stock from a
  completed care record or a manual usage entry. Forecast over 14 days, shown
  after 7+ days, as an estimate."
  "A barn owner, manager or designated purchaser approves POs. Vendor records
  are kept per barn, in the barn's currency. Receiving records what actually
  arrived on each line; only received quantity adds stock. Short, extra,
  damaged or wrong items open a discrepancy the purchaser resolves. An order
  never marks itself received."

* Stock changes (a receipt, a usage) move the item's confirmed quantity and
  its count version together, in one write, so a counted correction made at
  the same time is refused as stale rather than overwritten. An unknown
  quantity stays unknown. A usage never takes stock below zero: count first.
* Expiry is one optional date per item, shown as a warning; nothing holds an
  item because it expired. The owner or manager holds suspect stock (recall,
  damage) and releases it; a use recorded while an item is held is kept and
  marked, because it happened.
* Purchasers: the barn owner and managers, plus anyone they designate. They
  keep the barn's vendors, approve, mark ordered or cancel an order, resolve
  its discrepancies and finally mark it received; receiving never does.
* Receiving records, per line, what arrived in good order (only that adds
  stock), what arrived damaged and what was the wrong item. Damaged, wrong,
  extra and (once nothing more is coming) short each open a discrepancy.
* The forecast is average recorded daily use over the last 14 days, shown
  only once at least 7 days of use history exist, always as an estimate.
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

EXPIRY, PURCHASING, USAGE = "inventory_expiry", "inventory_purchasing", "inventory_usage"
PO_COLLECTION = "inventory_purchase_orders"
VENDORS = "inventory_vendors"
PURCHASERS = "inventory_purchasers"
# Every recorded use, for the forecast (the item keeps only its latest stock changes).
USAGE_LEDGER = "inventory_usage_entries"
STAFF_CAP = "operations:write"
REVIEWERS = {"admin", "barn_owner", "barn_manager"}
# A designated purchaser is staff who can record operations here (operations:write).
PURCHASER_STAFF_ROLES = REVIEWERS | {"trainer", "groom"}
HOLD_KINDS = ("recall", "damage", "other")
MAX_EVENTS = 500
MAX_LINES = 50
MAX_HOLD_HISTORY = 100
FORECAST_DAYS = 14
FORECAST_MIN_HISTORY_DAYS = 7
EXPIRY_WARNING_DAYS = 14
_REQUEST_ID = re.compile(r"^[A-Za-z0-9_-]{6,128}$")
_indexed: set = set()
PO_MOVES = {
    "approve": (("awaiting_approval",), "approved"),
    "order": (("approved",), "ordered"),
    "cancel": (("awaiting_approval", "approved", "ordered"), "cancelled"),
    "mark_received": (("receiving",), "received"),
}
UNAVAILABLE = {
    "lots": "Lots are not tracked: each item has one optional expiry date, shown as a warning.",
    "waste": "Waste and spoilage records are not available yet: releasing or keeping held stock changes no stock.",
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
    await db[VENDORS].create_index([("barn_id", 1), ("name_key", 1)], unique=True, name="vendor_name",
                                   partialFilterExpression={"archived_at": None})
    await db[PURCHASERS].create_index("barn_id", unique=True, name="inventory_purchasers_barn")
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
    held = (await _item(db, barn_id, item_id)).get("hold")
    if held:
        ref["while_held"] = {"kind": held.get("kind"), "reason": held.get("reason")}  # it happened, so it is kept, marked
    event = await apply_stock_change(db, user, barn_id, item_id, -quantity, "usage", ref, f"use:{request_id}",
                                     effective_at=used_at)
    # The forecast's ledger; written again on a replay, so a crash between the two writes heals on retry.
    await db[USAGE_LEDGER].update_one(
        {"barn_id": barn_id, "request_id": request_id},
        {"$setOnInsert": {"barn_id": barn_id, "request_id": request_id, "item_id": item_id, "quantity": quantity,
                          "used_at": event["ref"]["used_at"], "task_id": event["ref"].get("task_id"),
                          "by": event["by"], "recorded_at": event["at"]}}, upsert=True)
    return event



def forecast(entries: List[Dict[str, Any]], first_use_at: Optional[str], quantity: Optional[float],
             now: Optional[datetime] = None) -> Dict[str, Any]:
    """Average recorded daily use over the last 14 days, beside confirmed stock (QR-058), shown only
    once at least 7 days of use history exist. ``entries`` are the item's uses in that window."""
    now = now or datetime.now(timezone.utc)
    history_days = (now - datetime.fromisoformat(first_use_at)).total_seconds() / 86400 if first_use_at else 0
    if history_days < FORECAST_MIN_HISTORY_DAYS:
        return {"estimate": True, "shown": False, "window_days": FORECAST_DAYS, "usage_entries": len(entries),
                "average_daily_use": None, "days_of_supply": None,
                "note": f"A forecast shows once {FORECAST_MIN_HISTORY_DAYS} days of recorded use exist."}
    window = min(FORECAST_DAYS, history_days)
    average = sum(float(e.get("quantity") or 0) for e in entries) / window
    days = round(quantity / average, 1) if quantity is not None and average > 0 else None
    return {"estimate": True, "shown": True, "window_days": FORECAST_DAYS, "usage_entries": len(entries),
            "average_daily_use": round(average, 3), "days_of_supply": days,
            "note": "Estimate from recorded use in the last 14 days. It never changes stock or places an order."}


# ---------------- expiry and holds (FF-24-R002) ----------------

def expiry_state(expires_on: Optional[str], today: date) -> Optional[str]:
    if not expires_on:
        return None
    day = date.fromisoformat(expires_on)
    if day < today:
        return "expired"
    return "expiring" if (day - today).days <= EXPIRY_WARNING_DAYS else "ok"


async def set_expiry(db, user: Dict[str, Any], item_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """Staff record the item's expiry date (or clear it), naming the date they last saw."""
    require_permission(user, STAFF_CAP)
    barn_id = resolve_barn_id(user)
    item = await _item(db, barn_id, item_id)
    expires = _date(body.get("expires_on"), "expires_on")
    if body.get("previous") != item.get("expires_on"):
        raise _conflict("expiry_changed", "This item's expiry date changed. Review it first.",
                        current=item.get("expires_on"))
    saved = await db.inventory.find_one_and_update(
        {"id": item["id"], "barn_id": barn_id, "expires_on": item.get("expires_on")},
        {"$set": {"expires_on": expires, "expiry_set_by": _actor(user), "expiry_set_at": _now()}},
        projection={"_id": 0, "id": 1, "expires_on": 1}, return_document=ReturnDocument.AFTER)
    if saved is None:
        raise _conflict("expiry_changed", "This item's expiry date changed. Review it first.")
    return {"id": saved["id"], "expires_on": saved.get("expires_on"),
            "expiry": expiry_state(saved.get("expires_on"), await barn_today(db, barn_id))}


async def hold(db, user: Dict[str, Any], item_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """The owner or manager holds suspect stock (recall, damage) or releases it. Stock is unchanged."""
    if _role(user) not in REVIEWERS:
        raise HTTPException(403, "The barn owner or manager holds or releases suspect stock.")
    barn_id = resolve_barn_id(user)
    item = await _item(db, barn_id, item_id)
    action = body.get("action")
    current = item.get("hold")
    now = _now()
    if action == "hold":
        if current:
            raise _conflict("already_held", "This item is already held.")
        kind = body.get("kind")
        if kind not in HOLD_KINDS:
            raise HTTPException(422, "kind is recall, damage or other.")
        entry = {"action": "held", "kind": kind, "reason": _text(body.get("reason"), "reason", 300, required=True),
                 "by": _actor(user), "at": now}
        fence, update = {"hold": None}, {"$set": {"hold": entry}}
    elif action == "release":
        if not current:
            raise _conflict("not_held", "This item is not held.")
        entry = {"action": "released", "note": _text(body.get("note"), "note", 300, required=True), "by": _actor(user),
                 "at": now}
        fence, update = {"hold.at": current["at"]}, {"$set": {"hold": None}}
    else:
        raise HTTPException(422, "action is hold or release.")
    update["$push"] = {"hold_history": {"$each": [entry], "$slice": -MAX_HOLD_HISTORY}}
    saved = await db.inventory.find_one_and_update({"id": item["id"], "barn_id": barn_id, **fence}, update,
                                                   projection={"_id": 0, "id": 1, "hold": 1},
                                                   return_document=ReturnDocument.AFTER)
    if saved is None:
        raise _conflict("hold_changed", "This item's hold changed meanwhile. Review it first.")
    return {"id": saved["id"], "hold": saved.get("hold")}


# ---------------- purchasers and vendors (FF-24-R003) ----------------

async def _role_here(db, barn_id: str, user_id: str) -> Optional[str]:
    """The role this current person holds in this barn (home barn, or an active membership here)."""
    from core.facility_maintenance import barn_principal
    person = await barn_principal(db, barn_id, user_id)
    return (person or {}).get("role")


async def purchaser_ids(db, barn_id: str) -> List[str]:
    """Current owners and managers of this barn, and designated purchasers who are still staff here."""
    from core.account_memberships import PRINCIPAL_STATUS_PROJECTION, principal_is_current
    roles = sorted(REVIEWERS)
    linked = {r["user_id"] for r in await db.account_memberships.find(
        {"membership_status": "active", "account_type": "facility", "role": {"$in": roles},
         "$or": [{"barn_id": barn_id}, {"account_id": barn_id}]}, {"_id": 0, "user_id": 1}).to_list(500) if r.get("user_id")}
    rows = await db.users.find({"$or": [{"barn_id": barn_id, "role": {"$in": roles}}, {"id": {"$in": sorted(linked)}}]},
                               {**PRINCIPAL_STATUS_PROJECTION, "id": 1}).to_list(500)
    out = {r["id"] for r in rows if principal_is_current(r) and await _role_here(db, barn_id, r["id"]) in REVIEWERS}
    designated = (await db[PURCHASERS].find_one({"barn_id": barn_id}, {"_id": 0}) or {}).get("user_ids") or []
    for uid in designated:  # re-checked every time: a designation ends with the person's staff role here
        if await _role_here(db, barn_id, uid) in PURCHASER_STAFF_ROLES:
            out.add(uid)
    return sorted(out)


async def may_purchase(db, user: Dict[str, Any]) -> bool:
    return user.get("id") in await purchaser_ids(db, resolve_barn_id(user))


async def holds_purchase_orders(db, user: Dict[str, Any]) -> bool:
    """A trainer or groom named as a purchaser here: the menu entry for /purchase-orders. Management has /inventory."""
    return enabled(PURCHASING) and _role(user) in PURCHASER_STAFF_ROLES - REVIEWERS and await may_purchase(db, user)


async def require_purchaser(db, user: Dict[str, Any]) -> None:
    if not await may_purchase(db, user):
        raise HTTPException(403, "The barn owner, a manager or a designated purchaser does that.")


async def purchaser_people(db, user: Dict[str, Any], barn_id: str, designated: List[str]) -> List[Dict[str, Any]]:
    """Whom management can designate, by the check set_purchasers makes: staff here at home or by membership, which the
    staff directory can't offer. Owners and managers purchase anyway, so they're listed only if already designated.
    Names go to those who designate, not to everyone who can read the list."""
    if _role(user) not in REVIEWERS:
        return []
    from core.barn_members import members  # call time: harnesses stub core modules
    from core.facility_maintenance import barn_principals
    staff = await members(db, barn_id, PURCHASER_STAFF_ROLES - REVIEWERS)
    people = await barn_principals(db, barn_id, [*staff, *designated])
    return sorted(({"id": p["id"], "name": p["name"], "role": p["role"]} for p in people.values()
                   if p.get("role") in PURCHASER_STAFF_ROLES), key=lambda p: (str(p["name"]).lower(), p["id"]))


async def set_purchasers(db, user: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    """The owner or a manager designates purchasers among current staff of this barn."""
    if _role(user) not in REVIEWERS:
        raise HTTPException(403, "The barn owner or a manager designates purchasers.")
    barn_id = resolve_barn_id(user)
    raw = body.get("user_ids")
    if not isinstance(raw, list) or len(raw) > 20:
        raise HTTPException(422, "user_ids is a list of at most 20 people.")
    ids = sorted({_id(v, "user_ids") for v in raw})
    for uid in ids:  # the role each person holds in this barn, not their home barn's
        if await _role_here(db, barn_id, uid) not in PURCHASER_STAFF_ROLES:
            raise HTTPException(422, "Designate current staff of this barn who record operations.")
    await _ensure_indexes(db)
    current = await db[PURCHASERS].find_one({"barn_id": barn_id}, {"_id": 0}) or {"version": 0}
    if body.get("version") != current.get("version", 0):
        raise _conflict("purchasers_changed", "The purchaser list changed. Review it first.")
    doc = {"barn_id": barn_id, "user_ids": ids, "version": current.get("version", 0) + 1, "updated_at": _now(),
           "updated_by": _actor(user)}
    fence = {"barn_id": barn_id, "version": current["version"]} if current.get("version") else {
        "barn_id": barn_id, "version": {"$exists": False}}
    try:
        result = await db[PURCHASERS].update_one(fence, {"$set": doc}, upsert=not current.get("version"))
    except DuplicateKeyError:
        raise _conflict("purchasers_changed", "The purchaser list changed. Review it first.")
    if getattr(result, "matched_count", 0) == 0 and not getattr(result, "upserted_id", None):
        raise _conflict("purchasers_changed", "The purchaser list changed. Review it first.")
    return doc


async def barn_currency(db, barn_id: str) -> str:
    barn = await db.barns.find_one({"id": barn_id}, {"_id": 0, "currency": 1}) or {}
    value = str(barn.get("currency") or "usd").lower()
    return value if re.fullmatch(r"[a-z]{3}", value) else "usd"


def _vendor_view(row: Dict[str, Any]) -> Dict[str, Any]:
    return {k: row.get(k) for k in ("id", "name", "contact", "notes", "currency", "archived_at", "version")}


async def save_vendor(db, user: Dict[str, Any], body: Dict[str, Any], vendor_id: Optional[str] = None) -> Dict[str, Any]:
    """Purchasers keep the barn's vendor records, in the barn's currency."""
    await require_purchaser(db, user)
    await _ensure_indexes(db)
    barn_id = resolve_barn_id(user)
    fields = {"name": _text(body.get("name"), "name", 120, required=True), "contact": _text(body.get("contact"), "contact", 200),
              "notes": _text(body.get("notes"), "notes", 500)}
    fields["name_key"] = " ".join(fields["name"].lower().split())
    try:
        if vendor_id is None:
            doc = {"id": "vnd_" + uuid.uuid4().hex[:20], "barn_id": barn_id, **fields,
                   "currency": await barn_currency(db, barn_id), "archived_at": None, "version": 1,
                   "created_by": _actor(user), "created_at": _now()}
            await db[VENDORS].insert_one(dict(doc))
            return _vendor_view(doc)
        current = await db[VENDORS].find_one({"id": _id(vendor_id, "vendor_id"), "barn_id": barn_id}, {"_id": 0})
        if not current:
            raise HTTPException(404, "Vendor not found")
        if body.get("version") != current.get("version"):
            raise _conflict("vendor_changed", "This vendor changed. Review it first.")
        sets = {**fields}
        if body.get("archive") is True:
            sets["archived_at"] = _now()
        saved = await db[VENDORS].find_one_and_update({"id": current["id"], "barn_id": barn_id, "version": current["version"]},
                                                      {"$set": sets, "$inc": {"version": 1}}, projection={"_id": 0},
                                                      return_document=ReturnDocument.AFTER)
    except DuplicateKeyError:
        raise _conflict("vendor_exists", "This barn already has a vendor with that name.")
    if saved is None:
        raise _conflict("vendor_changed", "This vendor changed. Review it first.")
    return _vendor_view(saved)


async def list_vendors(db, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    require_permission(user, STAFF_CAP)
    rows = await db[VENDORS].find({"barn_id": resolve_barn_id(user)}, {"_id": 0}).sort("name_key", 1).to_list(500)
    return [_vendor_view(r) for r in rows]


# ---------------- purchase orders and receiving (FF-24-R003, R004) ----------------

def _po_view(po: Dict[str, Any], user: Dict[str, Any]) -> Dict[str, Any]:
    """Staff outside management see an order's total, not what each thing costs (lead, FF-24-R003), wherever it's returned."""
    view = {k: po.get(k) for k in ("id", "vendor", "lines", "status", "discrepancies", "note", "created_by", "created_at",
                                   "version", "history", "receipts", "currency", "total")}
    if _role(user) not in REVIEWERS:
        view["lines"] = [{k: v for k, v in line.items() if k != "unit_price"} for line in view.get("lines") or []]
    return view


async def create_po(db, user: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    require_permission(user, STAFF_CAP)
    barn_id = resolve_barn_id(user)
    await _ensure_indexes(db)
    request_id = _request_id(body.get("request_id"))
    fingerprint = _digest({k: body.get(k) for k in ("vendor_id", "lines", "note")})
    prior = await db[PO_COLLECTION].find_one({"barn_id": barn_id, "create_request_id": request_id}, {"_id": 0})
    if prior:
        if prior.get("create_fingerprint") != fingerprint:
            raise _conflict("request_id_reused", "That request id was used for a different order.")
        return {**_po_view(prior, user), "replayed": True}
    vendor = await db[VENDORS].find_one({"id": _id(body.get("vendor_id"), "vendor_id"), "barn_id": barn_id,
                                         "archived_at": None}, {"_id": 0})
    if not vendor:
        raise HTTPException(422, "Choose a current vendor of this barn.")
    raw = body.get("lines")
    if not isinstance(raw, list) or not raw or len(raw) > MAX_LINES:
        raise HTTPException(422, f"lines is a list of 1 to {MAX_LINES} order lines.")
    lines = []
    for row in raw:
        if not isinstance(row, dict):
            raise HTTPException(422, "Each line names an item and a quantity.")
        item = await _item(db, barn_id, row["item_id"]) if row.get("item_id") is not None else None
        label = _text(row.get("label"), "label", 120, required=item is None) or (item or {}).get("name")
        price = row.get("unit_price")
        lines.append({"id": "pol_" + uuid.uuid4().hex[:12], "item_id": (item or {}).get("id"), "label": label,
                      "quantity": _positive(row.get("quantity"), "quantity"),
                      "unit": _text(row.get("unit"), "unit", 30) or (item or {}).get("unit"),
                      "unit_price": None if price is None else _positive(price, "unit_price", zero=True),
                      "received": 0.0, "damaged": 0.0, "wrong": 0.0})
    total = sum(l["quantity"] * l["unit_price"] for l in lines if l["unit_price"] is not None)
    now = _now()
    doc = {"id": "po_" + uuid.uuid4().hex[:20], "barn_id": barn_id, "vendor": _vendor_view(vendor),
           "currency": vendor["currency"], "total": round(total, 2) if any(l["unit_price"] is not None for l in lines) else None,
           "note": _text(body.get("note"), "note", 1000), "lines": lines, "status": "awaiting_approval", "discrepancies": [],
           "receipts": [], "history": [{"action": "created", "by": _actor(user), "at": now}], "version": 1,
           "created_by": _actor(user), "created_at": now, "create_request_id": request_id,
           "create_fingerprint": fingerprint}
    try:
        await db[PO_COLLECTION].insert_one(dict(doc))
    except DuplicateKeyError:
        prior = await db[PO_COLLECTION].find_one({"barn_id": barn_id, "create_request_id": request_id}, {"_id": 0})
        if prior and prior.get("create_fingerprint") == fingerprint:
            return {**_po_view(prior, user), "replayed": True}
        raise _conflict("request_id_reused", "That request id was used for a different order.")
    return {**_po_view(doc, user), "replayed": False}


async def _po(db, barn_id: str, po_id: str) -> Dict[str, Any]:
    po = await db[PO_COLLECTION].find_one({"id": _id(po_id, "order_id"), "barn_id": barn_id}, {"_id": 0})
    if not po:
        raise HTTPException(404, "Purchase order not found")
    return po


async def act_on_po(db, user: Dict[str, Any], po_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """A purchaser approves, marks ordered, cancels, or, once its discrepancies are resolved,
    marks a received order received. Nothing else ever marks it received."""
    await require_purchaser(db, user)
    barn_id = resolve_barn_id(user)
    po = await _po(db, barn_id, po_id)
    action = body.get("action")
    if action not in PO_MOVES:
        raise HTTPException(422, "action is approve, order, cancel or mark_received.")
    if body.get("version") != po["version"]:
        raise _conflict("order_changed", "This order changed. Review it first.", current=_po_view(po, user))
    allowed, target = PO_MOVES[action]
    if po["status"] not in allowed:
        raise _conflict("order_state", f"An order that is {po['status'].replace('_', ' ')} cannot be "
                                       f"{action.replace('_', ' ')}{'' if action.endswith('ed') else 'd'}.")
    if action == "mark_received" and any(d["state"] == "open" for d in po.get("discrepancies") or []):
        raise _conflict("discrepancies_open", "Resolve this order's discrepancies before marking it received.")
    if action == "mark_received" and _unflagged_shortfalls(po):
        raise _conflict("short_not_recorded", "Some lines are short: record a delivery saying nothing more is coming, "
                                              "so the shortfall is opened and resolved, before marking it received.")
    entry = {"action": action, "by": _actor(user), "at": _now()}
    if action == "cancel":
        entry["reason"] = _text(body.get("reason"), "reason", 300, required=True)
    saved = await db[PO_COLLECTION].find_one_and_update(
        {"id": po["id"], "barn_id": barn_id, "version": po["version"]},
        {"$set": {"status": target}, "$inc": {"version": 1}, "$push": {"history": entry}},
        projection={"_id": 0}, return_document=ReturnDocument.AFTER)
    if saved is None:
        raise _conflict("order_changed", "This order changed. Review it first.")
    return _po_view(saved, user)


async def resolve_discrepancy(db, user: Dict[str, Any], po_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    await require_purchaser(db, user)
    barn_id = resolve_barn_id(user)
    po = await _po(db, barn_id, po_id)
    if body.get("version") != po["version"]:
        raise _conflict("order_changed", "This order changed. Review it first.", current=_po_view(po, user))
    did = body.get("discrepancy_id")
    found = next((d for d in po.get("discrepancies") or [] if d["id"] == did), None)
    if not found or found["state"] != "open":
        raise _conflict("not_open", "That discrepancy is not open.")
    resolution = _text(body.get("resolution"), "resolution", 500, required=True)
    now = _now()
    saved = await db[PO_COLLECTION].find_one_and_update(
        {"id": po["id"], "barn_id": barn_id, "version": po["version"], "discrepancies.id": did},
        {"$set": {"discrepancies.$.state": "resolved", "discrepancies.$.resolution": resolution,
                  "discrepancies.$.resolved_by": _actor(user), "discrepancies.$.resolved_at": now},
         "$inc": {"version": 1}, "$push": {"history": {"action": "discrepancy_resolved", "by": _actor(user), "at": now}}},
        projection={"_id": 0}, return_document=ReturnDocument.AFTER)
    if saved is None:
        raise _conflict("order_changed", "This order changed. Review it first.")
    return _po_view(saved, user)


def _discrepancies_after(lines: List[Dict[str, Any]], entries: List[Dict[str, Any]], receipt_id: str, final: bool,
                         existing: List[Dict[str, Any]], user: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """The order's discrepancies after this delivery, and the ones newly opened.
    * damaged and wrong items open per delivery;
    * extra opens for good stock past the order not already flagged as extra;
    * short opens on a final delivery for the shortfall not already flagged; an open short that a
      later delivery filled or changed is resolved as superseded, never left stale."""
    now = _now()
    out = [dict(d) for d in existing]
    fresh: List[Dict[str, Any]] = []
    by_line = {line["id"]: line for line in lines}

    def add(line, kind, quantity):
        row = {"id": "dsc_" + uuid.uuid4().hex[:12], "line_id": line["id"], "label": line["label"], "kind": kind,
               "quantity": round(quantity, 6), "ordered": line["quantity"], "receipt": receipt_id, "state": "open"}
        out.append(row)
        fresh.append(row)
    for entry in entries:
        line = by_line[entry["line_id"]]
        if entry["damaged"] > 0:
            add(line, "damaged", entry["damaged"])
        if entry["wrong"] > 0:
            add(line, "wrong", entry["wrong"])
    for line in lines:
        flagged_extra = sum(d["quantity"] for d in out if d["line_id"] == line["id"] and d["kind"] == "extra")
        extra = round(line["received"] - line["quantity"] - flagged_extra, 6)
        if extra > 0:
            add(line, "extra", extra)
        shortfall = round(line["quantity"] - line["received"], 6)
        for d in out:
            if d["line_id"] == line["id"] and d["kind"] == "short" and d["state"] == "open" and d["quantity"] != max(shortfall, 0):
                d.update(state="resolved", resolution="Superseded: a later delivery changed what is short.",
                         resolved_by={"id": user.get("id"), "name": "Receiving"}, resolved_at=now)
        current_short = [d for d in out if d["line_id"] == line["id"] and d["kind"] == "short" and d["quantity"] == shortfall]
        if final and shortfall > 0 and not current_short:
            add(line, "short", shortfall)
    return out, fresh


def _unflagged_shortfalls(po: Dict[str, Any]) -> List[str]:
    """Lines still short with no short discrepancy recorded for that shortfall."""
    out = []
    for line in po["lines"]:
        shortfall = round(line["quantity"] - line["received"], 6)
        if shortfall > 0 and not any(d["line_id"] == line["id"] and d["kind"] == "short" and d["quantity"] == shortfall
                                     for d in po.get("discrepancies") or []):
            out.append(line["label"])
    return out


async def receive(db, user: Dict[str, Any], po_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """Record what arrived on each line. Only what arrived in good order adds stock; damaged, wrong,
    extra and short open discrepancies for a purchaser. Receiving never marks the order received."""
    require_permission(user, STAFF_CAP)
    barn_id = resolve_barn_id(user)
    request_id = _request_id(body.get("request_id"))
    po = await _po(db, barn_id, po_id)
    receipt = next((r for r in po.get("receipts") or [] if r["request_id"] == request_id), None)
    fingerprint = _digest({k: body.get(k) for k in ("lines", "final")})
    if receipt is not None and body.get("lines") and receipt.get("fingerprint") not in (None, fingerprint):
        # Sending the same id again with no lines finishes posting; with different lines it is a different delivery.
        raise _conflict("request_id_reused", "That request id was used for a different delivery.")
    if receipt is None:
        if po["status"] not in ("ordered", "receiving"):
            raise _conflict("order_state", "Only an ordered purchase order is received.")
        if body.get("version") != po["version"]:
            raise _conflict("order_changed", "This order changed. Review it first.", current=_po_view(po, user))
        raw = body.get("lines")
        final = body.get("final") is True
        # A final delivery may bring nothing: "nothing more is coming" alone opens the shortfalls.
        if not isinstance(raw, list) or (not raw and not final) or len(raw) > MAX_LINES:
            raise HTTPException(422, "lines lists what arrived for each order line.")
        by_id = {line["id"]: line for line in po["lines"]}
        entries: List[Dict[str, Any]] = []
        for row in raw:
            if not isinstance(row, dict) or row.get("line_id") not in by_id or row["line_id"] in {e["line_id"] for e in entries}:
                raise HTTPException(422, "Each received line names one line of this order, once.")
            entries.append({"line_id": row["line_id"],
                            "quantity": _positive(row.get("quantity", 0), "quantity", zero=True),
                            "damaged": _positive(row.get("damaged", 0), "damaged", zero=True),
                            "wrong": _positive(row.get("wrong", 0), "wrong", zero=True),
                            "note": _text(row.get("note"), "note", 300), "stock_posted": False})
        lines = [dict(line) for line in po["lines"]]
        for entry in entries:
            line = next(x for x in lines if x["id"] == entry["line_id"])
            for key in ("received", "damaged", "wrong"):
                line[key] = round(line.get(key, 0.0) + entry["quantity" if key == "received" else key], 6)
        discrepancies, fresh = _discrepancies_after(lines, entries, request_id, final, po.get("discrepancies") or [], user)
        now = _now()
        receipt = {"request_id": request_id, "by": _actor(user), "at": now, "lines": entries, "final": final,
                   "fingerprint": fingerprint}
        saved = await db[PO_COLLECTION].find_one_and_update(
            {"id": po["id"], "barn_id": barn_id, "version": po["version"]},
            {"$set": {"lines": lines, "status": "receiving", "discrepancies": discrepancies}, "$inc": {"version": 1},
             "$push": {"receipts": receipt,
                       "history": {"action": "received", "by": _actor(user), "at": now, "final": final}}},
            projection={"_id": 0}, return_document=ReturnDocument.AFTER)
        if saved is None:
            raise _conflict("order_changed", "This order changed. Review it first.")
        po = saved
        if fresh:
            await _notify_purchasers(db, barn_id, po, fresh)
    # Post stock for what arrived in good order; a retry with the same request id finishes any line left.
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
        if posted:
            await db[PO_COLLECTION].update_one({"id": po["id"], "barn_id": barn_id, "receipts.request_id": request_id},
                                               {"$set": {f"receipts.$.lines.{index}.stock_posted": True}})
    latest = await _po(db, barn_id, po["id"])
    return {**_po_view(latest, user), "stock_problems": problems}


async def _notify_purchasers(db, barn_id: str, po: Dict[str, Any], discrepancies: List[Dict[str, Any]]) -> None:
    ids = await purchaser_ids(db, barn_id)
    summary = "; ".join(f"{d['label']}: {d['kind']} {d['quantity']:g}" for d in discrepancies[:5])
    for uid in ids:
        from core import in_app_notices  # C47: the one in-app notice writer (call time)
        await in_app_notices.insert_one(db, {
            "id": "ntf_" + uuid.uuid4().hex[:20], "user_id": uid, "barn_id": barn_id, "event_id": po["id"], "event_type": "purchase_order_discrepancy",
            "category": "inventory", "title": f"Delivery from {po['vendor']['name']} needs a decision",
            "summary": summary, "task_id": None, "subject_horse_ids": [], "occurred_at": _now(), "read_at": None,
            "created_at": _now()})


async def list_pos(db, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    require_permission(user, STAFF_CAP)
    barn_id = resolve_barn_id(user)
    rows = await db[PO_COLLECTION].find({"barn_id": barn_id}, {"_id": 0}).sort("created_at", -1).to_list(200)
    return [_po_view(r, user) for r in rows]


# ---------------- reads ----------------

async def capabilities(db, user: Dict[str, Any]) -> Dict[str, Any]:
    lanes = {"expiry": enabled(EXPIRY), "purchasing": enabled(PURCHASING), "usage": enabled(USAGE)}
    on = any(lanes.values())
    return {**lanes, "enabled": on, "can_record": on and can(user, STAFF_CAP),
            "can_purchase": lanes["purchasing"] and await may_purchase(db, user),
            "can_hold": lanes["expiry"] and _role(user) in REVIEWERS,
            "can_designate": lanes["purchasing"] and _role(user) in REVIEWERS,
            "unavailable": dict(UNAVAILABLE) if on else {}}


async def items_overview(db, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    require_permission(user, STAFF_CAP)
    barn_id = resolve_barn_id(user)
    rows = await db.inventory.find({"barn_id": barn_id, "archived_at": {"$exists": False}},
                                   {"_id": 0, "id": 1, "name": 1, "unit": 1, "quantity": 1, "stock_events": 1,
                                    "expires_on": 1, "hold": 1}).to_list(1000)
    now = datetime.now(timezone.utc)
    today = await barn_today(db, barn_id)
    window = await db[USAGE_LEDGER].find(
        {"barn_id": barn_id, "used_at": {"$gte": (now - timedelta(days=FORECAST_DAYS)).isoformat(), "$lte": now.isoformat()}},
        {"_id": 0, "item_id": 1, "quantity": 1}).to_list(None)
    firsts = {r["_id"]: r["first"] for r in await db[USAGE_LEDGER].aggregate([
        {"$match": {"barn_id": barn_id}}, {"$group": {"_id": "$item_id", "first": {"$min": "$used_at"}}}]).to_list(None)}
    by_item: Dict[str, List[Dict[str, Any]]] = {}
    for entry in window:
        by_item.setdefault(entry["item_id"], []).append(entry)
    out = []
    for row in sorted(rows, key=lambda r: str(r.get("name") or "").lower()):
        events = row.get("stock_events") or []
        quantity = confirmed_quantity(row.get("quantity"))
        out.append({"id": row["id"], "name": row.get("name"), "unit": row.get("unit"), "quantity": quantity,
                    "expires_on": row.get("expires_on"), "expiry": expiry_state(row.get("expires_on"), today),
                    "hold": row.get("hold"),
                    "forecast": forecast(by_item.get(row["id"], []), firsts.get(row["id"]), quantity, now),
                    "recent_changes": [{k: e.get(k) for k in ("kind", "delta", "quantity", "quantity_known", "counted_after",
                                                              "at", "by", "ref")}
                                       for e in events[-5:]][::-1]})
    return out


def unavailable_for_counts() -> Tuple[str, ...]:
    """The not-built notes on the inventory page that a switched-on lane replaces."""
    gone: List[str] = []
    if enabled(EXPIRY):
        gone.append("lots_and_expiry")
    if enabled(PURCHASING):
        gone += ["purchasing", "receiving"]
    if enabled(USAGE):
        gone += ["usage", "forecast"]
    return tuple(gone)
