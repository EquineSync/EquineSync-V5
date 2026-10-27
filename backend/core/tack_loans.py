"""Tack and equipment loans: who may lend, one holder at a time, and a return
recorded as its own fact (FF-25-R004/R005).

Behind ``FACILITY_FEATURES=tack_loans``. Equipment and tack are G9-deferred
(FD-2026-09-18-03), so this ships dormant.

QR-085 (accepted), TE-R05..R07:
"Support optional checkout/return tracking for selected loanable/shared tack
and equipment ... Require appropriate item-owner or authorized-custodian
permission, including owner permission for client-owned property. A barn
role, setup visibility or assignment alone does not grant loan authority."
"Record actual return and returned condition separately from the
expectation ... a return does not clear maintenance restrictions or trigger
a charge." "Do not report one physical item as available for two
conflicting active loans".

* An equipment item is lendable only once its loan profile says so. A
  barn-owned item: barn management decides and may name custodians. A
  client-owned item: only its owner decides (management records the owner,
  and the item starts not lendable), and only the owner may release it to
  the barn.
* Lending: the item's owner side (management for barn items, the owner for
  client items) or a named custodian, to a current member of this barn. An
  item out of service on a maintenance issue, or in repair or retired, is
  not lent. One active loan per item (a unique index).
* Return: recorded by the lender or a current lending authority, with the
  actual time and condition. It never changes the item's condition, a
  maintenance restriction or any charge. Anything but "as lent" needs a
  review: the item is not lent again until its owner side records it ready
  (TE-R07: return and review for safe reuse are distinct outcomes).
* An item with no loan settings counts as barn-owned. Client property is
  protected only once management records its owner.

TE-R06 leaves exact state names, recipient rules and correction paths to be
finalized: only out and returned are built; corrections and notices are not.
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set

from fastapi import HTTPException
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from core.tenancy import resolve_barn_id

FEATURE = "tack_loans"
PROFILES = "tack_loan_items"
LOANS = "tack_loans"
MANAGERS = {"admin", "barn_owner", "barn_manager"}
OWNERSHIP = ("barn", "client")
RETURN_CONDITIONS = ("as_lent", "needs_review", "damaged", "incomplete", "unknown")
NOT_LENT_CONDITIONS = ("repair", "retired")
MAX_CUSTODIANS = 10
MAX_HISTORY = 100
_REQUEST_ID = re.compile(r"^[A-Za-z0-9_-]{6,128}$")
UNAVAILABLE = {
    "corrections": "Correcting a recorded checkout or return is not available yet.",
    "notices": "Loan notices and overdue reminders are not available yet.",
    "reservations": "Reserving an item ahead of a loan is not available yet; a setup never reserves an item.",
    "charges": "Loans never charge anyone.",
}
_indexed: set = set()


def enabled() -> bool:
    from core import facility_features
    return facility_features.enabled(FEATURE)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _role(user: Dict[str, Any]) -> str:
    return str((user or {}).get("role") or "").strip().lower()


def _actor(user: Dict[str, Any]) -> Dict[str, Any]:
    return {"id": user.get("id"), "name": user.get("full_name") or "Barn member"}


def _id(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 100:
        raise HTTPException(422, f"{field} must be an id.")
    return value


def _text(value: Any, field: str, limit: int) -> Optional[str]:
    if value is None or (isinstance(value, str) and not value.strip()):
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


def _instant(value: Any, field: str, *, future: bool) -> str:
    if not isinstance(value, str) or len(value) > 64:
        raise HTTPException(422, f"{field} must be a date and time with a timezone offset.")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(422, f"{field} must be a date and time with a timezone offset.")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise HTTPException(422, f"{field} must say its timezone offset.")
    now = datetime.now(timezone.utc)
    if future and parsed <= now:
        raise HTTPException(422, f"{field} must be in the future.")
    if not future and parsed > now:
        raise HTTPException(422, f"{field} cannot be in the future.")
    return parsed.astimezone(timezone.utc).isoformat()


def _conflict(code: str, message: str, **extra: Any) -> HTTPException:
    return HTTPException(409, {"code": code, "message": message, **extra})


async def _ensure_indexes(db) -> None:
    if id(db) in _indexed:
        return
    await db[PROFILES].create_index([("barn_id", 1), ("item_id", 1)], unique=True, name="tack_loan_item")
    await db[LOANS].create_index([("barn_id", 1), ("create_request_id", 1)], unique=True, name="tack_loan_request")
    # TE-R07: one physical item is never in two active loans.
    await db[LOANS].create_index([("barn_id", 1), ("item_id", 1)], unique=True, name="tack_loan_one_active",
                                 partialFilterExpression={"state": "out"})
    await db[LOANS].create_index([("barn_id", 1), ("checked_out_at", -1)], name="tack_loan_recent")
    await db[LOANS].create_index([("barn_id", 1), ("item_id", 1)], name="tack_loan_review_pending",
                                 partialFilterExpression={"review_pending": True})
    _indexed.add(id(db))


async def barn_members(db, barn_id: str) -> Dict[str, str]:
    """Current accounts of this barn (home or by active membership), id -> name."""
    from core.account_memberships import PRINCIPAL_STATUS_PROJECTION, principal_is_current
    linked = {r["user_id"] for r in await db.account_memberships.find(
        {"membership_status": "active", "account_type": "facility",
         "$or": [{"barn_id": barn_id}, {"account_id": barn_id}]}, {"_id": 0, "user_id": 1}).to_list(2000) if r.get("user_id")}
    rows = await db.users.find({"$or": [{"barn_id": barn_id}, {"id": {"$in": sorted(linked)}}]},
                               {**PRINCIPAL_STATUS_PROJECTION, "id": 1, "full_name": 1}).to_list(2000)
    return {r["id"]: r.get("full_name") or "Barn member" for r in rows if principal_is_current(r)}


async def _member(db, barn_id: str, user_id: Any, field: str) -> Dict[str, str]:
    uid = _id(user_id, field)
    members = await barn_members(db, barn_id)
    if uid not in members:
        raise HTTPException(422, f"{field} must be a current member of this barn.")
    return {"id": uid, "name": members[uid]}


async def _item(db, barn_id: str, item_id: Any) -> Dict[str, Any]:
    item = await db.equipment_items.find_one({"id": _id(item_id, "item_id"), "barn_id": barn_id,
                                              "archived_at": {"$exists": False}}, {"_id": 0})
    if not item:
        raise HTTPException(404, "Equipment item not found")
    return item


def _item_name(item: Dict[str, Any]) -> str:
    return str((item.get("data") or {}).get("name") or "Equipment item")


def _default_profile(barn_id: str, item: Dict[str, Any]) -> Dict[str, Any]:
    return {"barn_id": barn_id, "item_id": item["id"], "item_name": _item_name(item), "ownership": "barn",
            "owner": None, "custodians": [], "loanable": False, "version": 0, "history": []}


async def _profile(db, barn_id: str, item: Dict[str, Any]) -> Dict[str, Any]:
    row = await db[PROFILES].find_one({"barn_id": barn_id, "item_id": item["id"]}, {"_id": 0})
    return row or _default_profile(barn_id, item)


def may_lend(user: Dict[str, Any], profile: Dict[str, Any]) -> bool:
    """Item-owner or authorized-custodian permission (TE-R05); a role alone is not enough."""
    if not profile.get("loanable"):
        return False
    uid = user.get("id")
    if uid in {c.get("id") for c in profile.get("custodians") or []}:
        return True
    if profile.get("ownership") == "client":
        return uid == (profile.get("owner") or {}).get("id")
    return _role(user) in MANAGERS


def may_edit_profile(user: Dict[str, Any], profile: Dict[str, Any]) -> bool:
    if profile.get("ownership") == "client":
        return user.get("id") == (profile.get("owner") or {}).get("id")
    return _role(user) in MANAGERS


async def _restricted(db, barn_id: str, item_id: str) -> bool:
    return bool(await db.maintenance_issues.find_one(
        {"barn_id": barn_id, "target.kind": "equipment_item", "target.id": item_id, "service.restricted": True},
        {"_id": 0, "id": 1}))


async def active_loan(db, barn_id: str, item_id: str) -> Optional[Dict[str, Any]]:
    return await db[LOANS].find_one({"barn_id": barn_id, "item_id": item_id, "state": "out"}, {"_id": 0})


def _profile_view(row: Dict[str, Any]) -> Dict[str, Any]:
    return {k: row.get(k) for k in ("item_id", "item_name", "ownership", "owner", "custodians", "loanable", "version",
                                    "updated_at")}


def loan_view(row: Dict[str, Any]) -> Dict[str, Any]:
    out = {k: row.get(k) for k in ("id", "item_id", "item_name", "ownership", "lender", "holder", "use_location",
                                   "context", "expected_return_at", "checked_out_at", "state", "version")}
    ret = row.get("return")
    out["return"] = None if not ret else {k: ret.get(k) for k in ("returned_at", "condition", "notes", "recorded_by",
                                                                  "recorded_at")}
    review = row.get("review")
    out["review_needed"] = bool(row.get("review_pending"))
    out["review"] = None if not review else {k: review.get(k) for k in ("outcome", "notes", "by", "at")}
    return out


# ---------------- profiles ----------------

async def set_profile(db, user: Dict[str, Any], item_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    await _ensure_indexes(db)
    barn_id = resolve_barn_id(user)
    item = await _item(db, barn_id, item_id)
    current = await _profile(db, barn_id, item)
    if not may_edit_profile(user, current):
        raise HTTPException(403, "Only the item's owner side decides whether it is lent: barn management for a "
                                 "barn item, the owner for a client-owned item.")
    version = body.get("version")
    if type(version) is not int or version != current.get("version", 0):
        raise _conflict("profile_changed", "This item's loan settings changed. Review them first.",
                        current=_profile_view(current))
    ownership = body.get("ownership", current["ownership"])
    if ownership not in OWNERSHIP:
        raise HTTPException(422, "ownership must be barn or client.")
    owner = current.get("owner")
    if ownership == "client":
        owner_id = body.get("owner_user_id", (owner or {}).get("id"))
        owner = await _member(db, barn_id, owner_id, "owner_user_id")
    else:
        owner = None
    changing_owner = (ownership, (owner or {}).get("id")) != (current["ownership"], (current.get("owner") or {}).get("id"))
    if changing_owner and ownership == "client" and current["ownership"] == "client":
        raise HTTPException(403, "A client-owned item's owner can release it to the barn, not hand it to someone else.")
    if changing_owner and await active_loan(db, barn_id, item["id"]):
        raise _conflict("on_loan", "Record the return before changing who owns this item.")
    raw = body.get("custodian_user_ids", [c["id"] for c in current.get("custodians") or []])
    loanable = body.get("loanable", current.get("loanable", False))
    if changing_owner:
        # A new owner side decides afresh: no custodians carried over, not lendable until it says so.
        raw, loanable = [], False
    if not isinstance(raw, list) or len(raw) > MAX_CUSTODIANS:
        raise HTTPException(422, f"custodian_user_ids is a list of at most {MAX_CUSTODIANS} people.")
    if type(loanable) is not bool:
        raise HTTPException(422, "loanable is true or false.")
    # Only newly named custodians must be current members: removing someone who left always works.
    kept = {c["id"]: c for c in current.get("custodians") or []}
    custodians = [kept[uid] if uid in kept else await _member(db, barn_id, uid, "custodian_user_ids")
                  for uid in dict.fromkeys(_id(v, "custodian_user_ids") for v in raw)]
    if owner and owner["id"] in {c["id"] for c in custodians}:
        raise HTTPException(422, "The owner already decides; do not name them as a custodian.")
    now = _now()
    entry = {"at": now, "by": _actor(user), "ownership": ownership, "owner_id": (owner or {}).get("id"),
             "custodian_ids": [c["id"] for c in custodians], "loanable": loanable}
    doc = {"barn_id": barn_id, "item_id": item["id"], "item_name": _item_name(item), "ownership": ownership,
           "owner": owner, "custodians": custodians, "loanable": loanable, "version": current.get("version", 0) + 1,
           "updated_at": now, "history": [*(current.get("history") or []), entry][-MAX_HISTORY:]}
    try:
        if current.get("version"):
            saved = await db[PROFILES].find_one_and_update(
                {"barn_id": barn_id, "item_id": item["id"], "version": current["version"]}, {"$set": doc},
                projection={"_id": 0}, return_document=ReturnDocument.AFTER)
        else:
            await db[PROFILES].insert_one(dict(doc))
            saved = doc
    except DuplicateKeyError:
        saved = None
    if saved is None:
        raise _conflict("profile_changed", "This item's loan settings changed. Review them first.")
    return _profile_view(saved)


async def lendable_items(db, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Management: every current equipment item. Others: items they own or keep."""
    barn_id = resolve_barn_id(user)
    uid = user.get("id")
    profiles = {p["item_id"]: p for p in await db[PROFILES].find({"barn_id": barn_id}, {"_id": 0, "history": 0}).to_list(2000)}
    if _role(user) in MANAGERS:
        items = await db.equipment_items.find({"barn_id": barn_id, "archived_at": {"$exists": False}},
                                              {"_id": 0, "id": 1, "data": 1}).to_list(1000)
    else:
        mine = [i for i, p in profiles.items()
                if (p.get("owner") or {}).get("id") == uid or uid in {c.get("id") for c in p.get("custodians") or []}]
        items = await db.equipment_items.find({"barn_id": barn_id, "id": {"$in": mine}, "archived_at": {"$exists": False}},
                                              {"_id": 0, "id": 1, "data": 1}).to_list(1000)
    ids = [i["id"] for i in items]
    active = {r["item_id"]: r for r in await db[LOANS].find(
        {"barn_id": barn_id, "state": "out", "item_id": {"$in": ids}}, {"_id": 0}).to_list(1000)}
    restricted = {r["target"]["id"] for r in await db.maintenance_issues.find(
        {"barn_id": barn_id, "target.kind": "equipment_item", "target.id": {"$in": ids}, "service.restricted": True},
        {"_id": 0, "target.id": 1}).to_list(1000)}
    pending = {r["item_id"] for r in await db[LOANS].find(
        {"barn_id": barn_id, "item_id": {"$in": ids}, "review_pending": True}, {"_id": 0, "item_id": 1}).to_list(1000)}
    out = []
    for item in sorted(items, key=lambda i: _item_name(i).lower()):
        profile = profiles.get(item["id"]) or _default_profile(barn_id, item)
        condition = (item.get("data") or {}).get("condition")
        blocked = ("in repair or retired" if condition in NOT_LENT_CONDITIONS
                   else "out of service on a maintenance issue" if item["id"] in restricted
                   else "waiting for a review after its last return" if item["id"] in pending else None)
        out.append({**_profile_view(profile), "item_name": _item_name(item), "condition": condition,
                    "may_edit": may_edit_profile(user, profile), "may_lend": may_lend(user, profile),
                    "lend_blocked": blocked,
                    "active_loan": loan_view(active[item["id"]]) if item["id"] in active else None})
    return out


# ---------------- checkout and return ----------------

async def checkout(db, user: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    await _ensure_indexes(db)
    barn_id = resolve_barn_id(user)
    request_id = _request_id(body.get("request_id"))
    fields = ("item_id", "holder_user_id", "use_location", "context", "expected_return_at")
    body_hash = _digest({k: body.get(k) for k in fields})
    existing = await db[LOANS].find_one({"barn_id": barn_id, "create_request_id": request_id}, {"_id": 0})
    if existing:
        if existing.get("create_body_hash") != body_hash or (existing.get("lender") or {}).get("id") != user.get("id"):
            raise _conflict("request_id_reused", "That request id was already used for a different loan.")
        return {**loan_view(existing), "replayed": True}
    item = await _item(db, barn_id, body.get("item_id"))
    profile = await _profile(db, barn_id, item)
    if not may_lend(user, profile):
        raise HTTPException(403, "Lending needs the item owner's or a named custodian's permission, and the item "
                                 "must be marked lendable.")
    holder = await _member(db, barn_id, body.get("holder_user_id"), "holder_user_id")
    if holder["id"] == user.get("id"):
        raise HTTPException(422, "Lend to someone else; keeping an item is an assignment, not a loan.")
    if (item.get("data") or {}).get("condition") in NOT_LENT_CONDITIONS:
        raise _conflict("not_lendable_condition", "This item is in repair or retired.")
    if await _restricted(db, barn_id, item["id"]):
        raise _conflict("out_of_service", "This item is out of service on a maintenance issue. Verify it safe first.")
    if await db[LOANS].find_one({"barn_id": barn_id, "item_id": item["id"], "review_pending": True}, {"_id": 0, "id": 1}):
        raise _conflict("review_pending", "This item came back needing review. Record it ready before lending it again.")
    expected = body.get("expected_return_at")
    expected = None if expected is None else _instant(expected, "expected_return_at", future=True)
    use_location = _text(body.get("use_location"), "use_location", 120)
    context = _text(body.get("context"), "context", 300)
    # Fence on the settings read: a concurrent "stop lending", custodian removal or owner
    # change wins or loses as a whole, never overtaken by this checkout.
    fenced = await db[PROFILES].update_one({"barn_id": barn_id, "item_id": item["id"], "version": profile["version"]},
                                           {"$inc": {"version": 1}})
    if not fenced.modified_count:
        raise _conflict("profile_changed", "This item's loan settings changed. Review them first.")
    now = _now()
    doc = {"id": f"tln_{uuid.uuid4().hex}", "barn_id": barn_id, "item_id": item["id"], "item_name": _item_name(item),
           "ownership": profile["ownership"], "owner_id": (profile.get("owner") or {}).get("id"),
           "lender": _actor(user), "holder": holder,
           "use_location": use_location, "context": context, "expected_return_at": expected,
           "checked_out_at": now, "state": "out", "return": None, "review": None, "review_pending": False, "version": 1,
           "create_request_id": request_id, "create_body_hash": body_hash,
           "history": [{"event": "checked_out", "at": now, "by": _actor(user)}]}
    try:
        await db[LOANS].insert_one(dict(doc))
    except DuplicateKeyError:
        again = await db[LOANS].find_one({"barn_id": barn_id, "create_request_id": request_id}, {"_id": 0})
        if again and again.get("create_body_hash") == body_hash and (again.get("lender") or {}).get("id") == user.get("id"):
            return {**loan_view(again), "replayed": True}
        if again:
            raise _conflict("request_id_reused", "That request id was already used for a different loan.")
        current = await active_loan(db, barn_id, item["id"])
        raise _conflict("on_loan", "This item is already out on loan. Record its return first.",
                        current=loan_view(current) if current else None)
    # Written first, checked after: a racing archive (which also checks after writing) or a
    # damaged return of the previous loan (which sets returned and pending in one write, so
    # this insert could only succeed after it) is always seen by one side.
    if not await db.equipment_items.find_one({"id": item["id"], "barn_id": barn_id, "archived_at": {"$exists": False}},
                                             {"_id": 0, "id": 1}):
        await db[LOANS].delete_one({"id": doc["id"], "barn_id": barn_id, "state": "out"})
        raise HTTPException(404, "Equipment item not found")
    if await db[LOANS].find_one({"barn_id": barn_id, "item_id": item["id"], "review_pending": True}, {"_id": 0, "id": 1}):
        await db[LOANS].delete_one({"id": doc["id"], "barn_id": barn_id, "state": "out"})
        raise _conflict("review_pending", "This item came back needing review. Record it ready before lending it again.")
    return {**loan_view(doc), "replayed": False}


async def _may_record_return(db, user: Dict[str, Any], barn_id: str, loan: Dict[str, Any]) -> bool:
    if (loan.get("lender") or {}).get("id") == user.get("id"):
        return True
    profile = await db[PROFILES].find_one({"barn_id": barn_id, "item_id": loan["item_id"]}, {"_id": 0})
    # Receiving an item back needs lending authority, not loanable: an item taken off
    # the lendable list still comes back.
    return bool(profile) and may_lend(user, {**profile, "loanable": True})


async def record_return(db, user: Dict[str, Any], loan_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    barn_id = resolve_barn_id(user)
    request_id = _request_id(body.get("request_id"))
    loan = await db[LOANS].find_one({"id": _id(loan_id, "loan_id"), "barn_id": barn_id}, {"_id": 0})
    if not loan or not await _may_record_return(db, user, barn_id, loan):
        raise HTTPException(404, "Loan not found")
    fields = ("returned_at", "condition", "notes")
    body_hash = _digest({k: body.get(k) for k in fields})
    if loan["state"] != "out":
        ret = loan.get("return") or {}
        if ret.get("request_id") == request_id and ret.get("body_hash") == body_hash:
            return {**loan_view(loan), "replayed": True}
        raise _conflict("already_returned", "This loan's return is already recorded.", current=loan_view(loan))
    now = _now()
    returned_at = now if body.get("returned_at") is None else _instant(body.get("returned_at"), "returned_at", future=False)
    if returned_at < loan["checked_out_at"]:
        raise HTTPException(422, "returned_at cannot be before the checkout.")
    condition = body.get("condition")
    if condition not in RETURN_CONDITIONS:
        raise HTTPException(422, "condition must be as_lent, needs_review, damaged, incomplete or unknown.")
    ret = {"returned_at": returned_at, "condition": condition, "notes": _text(body.get("notes"), "notes", 1000),
           "recorded_by": _actor(user), "recorded_at": now, "request_id": request_id, "body_hash": body_hash}
    updated = await db[LOANS].find_one_and_update(
        {"id": loan["id"], "barn_id": barn_id, "state": "out"},
        {"$set": {"state": "returned", "return": ret, "review_pending": condition != "as_lent"}, "$inc": {"version": 1},
         "$push": {"history": {"event": "returned", "at": now, "by": _actor(user), "condition": condition}}},
        projection={"_id": 0}, return_document=ReturnDocument.AFTER)
    if updated is None:
        latest = await db[LOANS].find_one({"id": loan["id"], "barn_id": barn_id}, {"_id": 0})
        latest_ret = (latest or {}).get("return") or {}
        if latest_ret.get("request_id") == request_id and latest_ret.get("body_hash") == body_hash:
            return {**loan_view(latest), "replayed": True}
        raise _conflict("already_returned", "This loan's return is already recorded.",
                        current=loan_view(latest) if latest else None)
    return {**loan_view(updated), "replayed": False}


async def record_review(db, user: Dict[str, Any], loan_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """The owner side records a returned item ready to lend again (TE-R07). Not ready stays
    pending: put the item in repair or report a problem instead."""
    barn_id = resolve_barn_id(user)
    loan = await db[LOANS].find_one({"id": _id(loan_id, "loan_id"), "barn_id": barn_id}, {"_id": 0})
    profile = loan and await db[PROFILES].find_one({"barn_id": barn_id, "item_id": loan["item_id"]}, {"_id": 0})
    if not loan or not profile or not may_edit_profile(user, profile):
        raise HTTPException(404, "Loan not found")
    if not loan.get("review_pending"):
        raise _conflict("no_review_pending", "This return does not need a review.", current=loan_view(loan))
    if body.get("outcome") != "ready":
        raise HTTPException(422, "outcome must be ready. If it is not ready, put the item in repair or report a problem.")
    now = _now()
    review = {"outcome": "ready", "notes": _text(body.get("notes"), "notes", 1000), "by": _actor(user), "at": now}
    updated = await db[LOANS].find_one_and_update(
        {"id": loan["id"], "barn_id": barn_id, "review_pending": True},
        {"$set": {"review": review, "review_pending": False}, "$inc": {"version": 1},
         "$push": {"history": {"event": "reviewed", "at": now, "by": _actor(user), "outcome": "ready"}}},
        projection={"_id": 0}, return_document=ReturnDocument.AFTER)
    if updated is None:
        raise _conflict("no_review_pending", "This return was already reviewed.")
    return loan_view(updated)


async def list_loans(db, user: Dict[str, Any], state: str = "all") -> List[Dict[str, Any]]:
    barn_id = resolve_barn_id(user)
    if state not in ("out", "returned", "all"):
        raise HTTPException(422, "state must be out, returned or all.")
    query: Dict[str, Any] = {"barn_id": barn_id}
    if state != "all":
        query["state"] = state
    if _role(user) not in MANAGERS:
        uid = user.get("id")
        kept: Set[str] = {p["item_id"] for p in await db[PROFILES].find(
            {"barn_id": barn_id, "$or": [{"owner.id": uid}, {"custodians.id": uid}]}, {"_id": 0, "item_id": 1}).to_list(2000)}
        query["$or"] = [{"lender.id": uid}, {"holder.id": uid}, {"item_id": {"$in": sorted(kept)}}]
    # Every loan still out is listed (its return must stay recordable), then the latest others.
    out_rows = [] if state == "returned" else await db[LOANS].find({**query, "state": "out"}, {"_id": 0}).sort(
        "checked_out_at", -1).to_list(1000)
    done_rows = [] if state == "out" else await db[LOANS].find({**query, "state": "returned"}, {"_id": 0}).sort(
        "checked_out_at", -1).to_list(200)
    rows = out_rows + done_rows
    item_ids = sorted({r["item_id"] for r in rows})
    profiles = {p["item_id"]: p for p in await db[PROFILES].find(
        {"barn_id": barn_id, "item_id": {"$in": item_ids}}, {"_id": 0, "history": 0}).to_list(len(item_ids) or 1)}
    out = []
    for row in rows:
        profile = profiles.get(row["item_id"])
        receive = (row.get("lender") or {}).get("id") == user.get("id") or (
            bool(profile) and may_lend(user, {**profile, "loanable": True}))
        out.append({**loan_view(row), "may_record_return": row["state"] == "out" and receive,
                    "may_review": bool(row.get("review_pending") and profile and may_edit_profile(user, profile))})
    return out


async def may_pick_members(db, user: Dict[str, Any]) -> bool:
    """Only someone who keeps an item's loan settings or may lend one sees the member list."""
    if _role(user) in MANAGERS:
        return True
    barn_id = resolve_barn_id(user)
    uid = user.get("id")
    return bool(await db[PROFILES].find_one({"barn_id": barn_id, "$or": [{"owner.id": uid}, {"custodians.id": uid}]},
                                            {"_id": 0, "item_id": 1}))


async def undo_archive_if_on_loan(db, existing: Dict[str, Any], fields: Dict[str, Any], module_key: str) -> None:
    """After archiving: a checkout that raced the archive wins, and the archive is undone
    exactly (the record's version is a hash of its fields)."""
    if module_key != "equipment" or not enabled() or not await active_loan(db, existing["barn_id"], existing["id"]):
        return
    restore: Dict[str, Any] = {"$unset": {"archived_at": ""}}
    keep = {k: existing[k] for k in fields if k != "archived_at" and k in existing}
    gone = {k: "" for k in fields if k != "archived_at" and k not in existing}
    if keep:
        restore["$set"] = keep
    restore["$unset"].update(gone)
    await db.equipment_items.update_one({"id": existing["id"], "barn_id": existing["barn_id"],
                                         "archived_at": fields["archived_at"]}, restore)
    raise HTTPException(409, "This item is out on loan. Record its return before archiving it.")


async def check_archive(db, barn_id: str, module_key: str, record_id: str) -> None:
    """An equipment item out on loan is not archived until its return is recorded."""
    if module_key != "equipment" or not enabled():
        return
    if await active_loan(db, barn_id, record_id):
        raise HTTPException(409, "This item is out on loan. Record its return before archiving it.")
