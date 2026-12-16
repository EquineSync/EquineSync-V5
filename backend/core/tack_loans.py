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

Notices and corrections (founder, 27 Oct, FOUNDER_ROW_DECISIONS_2026-10-27 B16):
"In-app notices only, to the item's owner (or custodian) and the borrower, at
checkout, at return, and once when overdue. A wrong return record is
corrected by a new correcting entry from the owner, custodian or the person
who recorded it; the original stays in history." Plus: "email per
notification settings, and the recorder may correct a return within 24 hours;
after that only the owner or custodian can."
* Each notice is written once per loan and event, never to the person who
  acted. Email goes only where the person's notification settings ask for
  ``tack_loan.*`` events, and only through the minor-communication chokepoint.
* Overdue notices come from ``run_overdue_tick``: a default-off background job
  (ENABLE_TACK_LOAN_OVERDUE_NOTICES) or management's "run now".
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Set

from fastapi import HTTPException
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

import email_look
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
    "checkout_corrections": "Correcting a recorded checkout is not available yet; returns can be corrected.",
    "reservations": "Reserving an item ahead of a loan is not available yet; a setup never reserves an item.",
    "charges": "Loans never charge anyone.",
}
NOTICE_CATEGORY = "tack_loan"
RECORDER_CORRECTION_WINDOW = timedelta(hours=24)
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
    """Current accounts of this barn (home or by active membership, core/barn_members.py), id -> name."""
    from core.barn_members import ANY_ROLE, members  # call time: harnesses stub core modules
    here = await members(db, barn_id, ANY_ROLE)
    rows = await db.users.find({"id": {"$in": sorted(here)}}, {"_id": 0, "id": 1, "full_name": 1}).to_list(None)
    return {r["id"]: r.get("full_name") or "Barn member" for r in rows}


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
    from core import equipment_ownership
    row = await db[PROFILES].find_one({"barn_id": barn_id, "item_id": item["id"]}, {"_id": 0})
    return equipment_ownership.apply_to_profile(row or _default_profile(barn_id, item), item)


async def _settings(db, barn_id: str, item_id: str) -> Optional[Dict[str, Any]]:
    """An item's stored loan settings as they apply now (None when it has none). With
    equipment_owner on, the owner comes from the item's own record (B7)."""
    from core import equipment_ownership
    row = await db[PROFILES].find_one({"barn_id": barn_id, "item_id": item_id}, {"_id": 0})
    if not row or not equipment_ownership.enabled():
        return row
    item = await db.equipment_items.find_one({"id": item_id, "barn_id": barn_id},
                                             {"_id": 0, "id": 1, "data.name": 1, "ownership": 1})
    return equipment_ownership.apply_to_profile(row, item or {"id": item_id})


def may_lend(user: Dict[str, Any], profile: Dict[str, Any]) -> bool:
    """Item-owner or authorized-custodian permission (TE-R05); a role alone is not enough."""
    if not profile.get("loanable") or profile.get("ownership_unresolved"):
        return False
    uid = user.get("id")
    if uid in {c.get("id") for c in profile.get("custodians") or []}:
        return True
    if profile.get("ownership") == "client":
        return uid == (profile.get("owner") or {}).get("id")
    return _role(user) in MANAGERS


def may_receive(user: Dict[str, Any], profile: Dict[str, Any]) -> bool:
    """Taking an item back needs lending authority, not loanable: an item taken off the
    lendable list still comes back. An unresolved item (B7) still comes back to the
    client its settings name or to a custodian; only lending it is withheld."""
    if profile.get("ownership_unresolved"):
        uid = user.get("id")
        return uid == (profile.get("owner") or {}).get("id") or uid in {c.get("id") for c in profile.get("custodians") or []}
    return may_lend(user, {**profile, "loanable": True})


def may_correct_as_owner_side(user: Dict[str, Any], profile: Dict[str, Any]) -> bool:
    """The item's owner side or a custodian corrects a return at any time. For an unresolved
    item (B7) that includes the client its settings name; clearing a review stays the owner
    side's (may_edit_profile)."""
    uid = user.get("id")
    return may_edit_profile(user, profile) or uid in {c.get("id") for c in profile.get("custodians") or []} or bool(
        profile.get("ownership_unresolved") and uid == (profile.get("owner") or {}).get("id"))


def may_edit_profile(user: Dict[str, Any], profile: Dict[str, Any]) -> bool:
    if profile.get("ownership_unresolved"):
        return False  # B7: the barn does not take over a client claim the item's record does not carry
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
                                    "updated_at", "ownership_unresolved")}


def loan_view(row: Dict[str, Any]) -> Dict[str, Any]:
    out = {k: row.get(k) for k in ("id", "item_id", "item_name", "ownership", "lender", "holder", "use_location",
                                   "context", "expected_return_at", "checked_out_at", "state", "version")}
    ret = row.get("return")
    out["return"] = None if not ret else {k: ret.get(k) for k in ("returned_at", "condition", "notes", "recorded_by",
                                                                  "recorded_at")}
    review = row.get("review")
    out["corrections"] = [{k: c.get(k) for k in ("at", "by", "reason", "before", "after")} for c in row.get("corrections") or []]
    out["notices"] = [{k: n.get(k) for k in ("event", "at", "outcome", "recipients")} for n in row.get("notices") or []]
    out["review_needed"] = bool(row.get("review_pending"))
    out["review"] = None if not review else {k: review.get(k) for k in ("outcome", "notes", "by", "at")}
    return out


# ---------------- profiles ----------------

async def set_profile(db, user: Dict[str, Any], item_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    await _ensure_indexes(db)
    barn_id = resolve_barn_id(user)
    item = await _item(db, barn_id, item_id)
    current = await _profile(db, barn_id, item)
    from core import equipment_ownership
    if current.get("ownership_unresolved"):
        raise _conflict("ownership_unresolved", equipment_ownership.UNRESOLVED)
    if equipment_ownership.enabled() and (body.get("ownership", current["ownership"]) != current["ownership"]
                                          or "owner_user_id" in body):
        raise _conflict("ownership_on_record", "Who owns this item is recorded on the item itself, not in its loan "
                        "settings. " + equipment_ownership.CLIENT_UNDECIDED)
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
        # Only a newly named owner must be a current member: an owner who left can still change their own item.
        if not owner or owner_id != owner["id"]:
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
    from core import equipment_ownership
    if _role(user) in MANAGERS:
        items = await db.equipment_items.find({"barn_id": barn_id, "archived_at": {"$exists": False}},
                                              {"_id": 0, "id": 1, "data": 1, "ownership": 1}).to_list(1000)
    else:
        # A client named only in the loan settings still sees the item (read-only once unresolved).
        mine = [i for i, p in profiles.items()
                if (p.get("owner") or {}).get("id") == uid or uid in {c.get("id") for c in p.get("custodians") or []}]
        if equipment_ownership.enabled():  # B7: the owner is the one the item's record carries
            mine += [r["id"] for r in await db.equipment_items.find(
                {"barn_id": barn_id, "ownership.kind": "client", "ownership.owner.id": uid}, {"_id": 0, "id": 1}).to_list(1000)]
        items = await db.equipment_items.find({"barn_id": barn_id, "id": {"$in": sorted(set(mine))}, "archived_at": {"$exists": False}},
                                              {"_id": 0, "id": 1, "data": 1, "ownership": 1}).to_list(1000)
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
        profile = equipment_ownership.apply_to_profile(profiles.get(item["id"]) or _default_profile(barn_id, item), item)
        condition = (item.get("data") or {}).get("condition")
        blocked = ("its owner is not recorded on the item" if profile.get("ownership_unresolved")
                   else "in repair or retired" if condition in NOT_LENT_CONDITIONS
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
    await notify(db, doc, "checked_out", user)
    return {**loan_view(doc), "replayed": False}


async def _may_record_return(db, user: Dict[str, Any], barn_id: str, loan: Dict[str, Any]) -> bool:
    if (loan.get("lender") or {}).get("id") == user.get("id"):
        return True
    profile = await _settings(db, barn_id, loan["item_id"])
    return bool(profile) and may_receive(user, profile)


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
    await notify(db, updated, "returned", user)
    return {**loan_view(updated), "replayed": False}


async def record_review(db, user: Dict[str, Any], loan_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """The owner side records a returned item ready to lend again (TE-R07). Not ready stays
    pending: put the item in repair or report a problem instead."""
    barn_id = resolve_barn_id(user)
    loan = await db[LOANS].find_one({"id": _id(loan_id, "loan_id"), "barn_id": barn_id}, {"_id": 0})
    profile = loan and await _settings(db, barn_id, loan["item_id"])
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
    from core import equipment_ownership
    if _role(user) not in MANAGERS:
        uid = user.get("id")
        kept = await _kept_item_ids(db, barn_id, uid)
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
    on = equipment_ownership.enabled()
    current = await equipment_ownership.current_items(db, barn_id, item_ids) if on else {}
    out = []
    for row in rows:
        profile = profiles.get(row["item_id"])
        if profile and on:
            profile = equipment_ownership.apply_to_profile(profile, current.get(row["item_id"]) or {"id": row["item_id"]})
        receive = (row.get("lender") or {}).get("id") == user.get("id") or (
            bool(profile) and may_receive(user, profile))
        ret = row.get("return") or {}
        own = bool(profile) and may_correct_as_owner_side(user, profile)
        recorder = (ret.get("recorded_by") or {}).get("id") == user.get("id") and bool(ret.get("recorded_at")) and \
            datetime.now(timezone.utc) - datetime.fromisoformat(ret["recorded_at"]) <= RECORDER_CORRECTION_WINDOW
        view = loan_view(row)
        if on:  # B7: the item's current name and owner; the loan keeps what it recorded at checkout
            view["item"] = equipment_ownership.linked_view(current.get(row["item_id"]))
            view["item_name"] = (view["item"] or {}).get("name") or view["item_name"]
        out.append({**view, "may_record_return": row["state"] == "out" and receive,
                    "may_correct": row["state"] == "returned" and (own or recorder),
                    "may_review": bool(row.get("review_pending") and profile and may_edit_profile(user, profile))})
    return out


async def may_pick_members(db, user: Dict[str, Any]) -> bool:
    """Only someone who keeps an item's loan settings or may lend one sees the member list."""
    if _role(user) in MANAGERS:
        return True
    return bool(await _kept_item_ids(db, resolve_barn_id(user), user.get("id")))


async def _kept_item_ids(db, barn_id: str, uid: Any) -> Set[str]:
    """Items someone owns or keeps. With equipment_owner on, ownership is the item record's (B7)."""
    from core import equipment_ownership
    # A client named only in the loan settings keeps seeing it (read-only once unresolved).
    kept = {p["item_id"] for p in await db[PROFILES].find(
        {"barn_id": barn_id, "$or": [{"owner.id": uid}, {"custodians.id": uid}]}, {"_id": 0, "item_id": 1}).to_list(2000)}
    if not equipment_ownership.enabled():
        return kept
    kept |= {r["id"] for r in await db.equipment_items.find(
        {"barn_id": barn_id, "ownership.kind": "client", "ownership.owner.id": uid}, {"_id": 0, "id": 1}).to_list(2000)}
    return kept


class ArchiveUndone(HTTPException):
    """This archive was written and then put back whole, so nothing of it is saved. Raised only once the restore has
    matched the record; the workspace editor releases the person's held action on it."""

    def __init__(self):
        super().__init__(409, "This item is out on loan. Record its return before archiving it.")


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
    restored = await db.equipment_items.update_one({"id": existing["id"], "barn_id": existing["barn_id"],
                                                    "archived_at": fields["archived_at"]}, restore)
    if restored.matched_count == 1:
        raise ArchiveUndone()
    raise HTTPException(409, "This item is out on loan. Record its return before archiving it.")  # not put back


async def check_archive(db, barn_id: str, module_key: str, record_id: str) -> None:
    """An equipment item out on loan is not archived until its return is recorded."""
    if module_key != "equipment" or not enabled():
        return
    if await active_loan(db, barn_id, record_id):
        raise HTTPException(409, "This item is out on loan. Record its return before archiving it.")


# ---------------- notices and corrections (FF-25-R008) ----------------

_EVENTS = {
    "checked_out": ("{item} lent to {holder}", "Out with {holder}{until}."),
    "returned": ("{item} returned", "Back from {holder}: {condition}."),
    "overdue": ("{item} is overdue", "Expected back {expected}; still out with {holder}."),
}
NOTICE_RETRY_AFTER = timedelta(minutes=5)
NOTICE_MAX_ATTEMPTS = 5


async def _owner_side(db, loan: Dict[str, Any]) -> List[str]:
    """The item's owner (a client) and its custodians; for a barn item with no custodian, the lender."""
    profile = await _settings(db, loan["barn_id"], loan["item_id"]) or {}
    # An unresolved item (B7) keeps the client its settings name, so they are still told.
    ids = [(profile.get("owner") or {}).get("id") or loan.get("owner_id")] if profile.get("ownership") == "client" else []
    ids += [c.get("id") for c in profile.get("custodians") or []]
    ids = [i for i in ids if i]
    return ids or [(loan.get("lender") or {}).get("id")]


def _when(value: Optional[str]) -> str:
    return (str(value or "")[:16].replace("T", " ") + " UTC") if value else ""


async def notify(db, loan: Dict[str, Any], event: str, actor: Optional[Dict[str, Any]]) -> str:
    """One notice per loan and event to the current owner side and borrower, never the person who
    acted. The entry is recorded on the loan first; one left pending or failed is finished by the
    next overdue tick after a grace period (in-app notices are idempotent by id, and each email is
    marked per recipient). A notice can never fail the loan change it describes."""
    import logging
    log = logging.getLogger(__name__)
    now = _now()
    entry = {"event": event, "at": now, "outcome": "pending", "recipients": 0, "emailed_to": [],
             "actor": {"id": (actor or {}).get("id"), "barn_id": loan["barn_id"], "role": (actor or {}).get("role")} if actor else None}
    base = {"id": loan["id"], "barn_id": loan["barn_id"]}
    if event == "overdue":
        base["state"] = "out"  # never an overdue notice for a loan returned meanwhile
    try:
        pushed = await db[LOANS].update_one({**base, "notices.event": {"$ne": event}}, {"$push": {"notices": entry}})
        if pushed.matched_count != 1:
            # Already recorded: take it over only if it was left pending or failed long enough ago.
            cutoff = (datetime.now(timezone.utc) - NOTICE_RETRY_AFTER).isoformat()
            claimed = await db[LOANS].find_one_and_update(
                {**base, "notices": {"$elemMatch": {"event": event, "outcome": {"$in": ["pending", "failed"]},
                                                    "at": {"$lt": cutoff}}}},
                {"$set": {"notices.$.at": now, "notices.$.outcome": "pending"}, "$inc": {"notices.$.attempts": 1}},
                projection={"_id": 0, "notices": 1}, return_document=ReturnDocument.AFTER)
            if claimed is None:
                return "already_sent"
            entry = next(n for n in claimed["notices"] if n["event"] == event)
            # A retry acts for whoever acted first: they are still never told about their own action.
            actor = actor or entry.get("actor")
        members = await barn_members(db, loan["barn_id"])
        recipients = [uid for uid in dict.fromkeys([*await _owner_side(db, loan), (loan.get("holder") or {}).get("id")])
                      if uid and uid != (actor or {}).get("id") and uid in members]
        title_t, summary_t = _EVENTS[event]
        ret = loan.get("return") or {}
        words = {"item": loan.get("item_name") or "An item", "holder": (loan.get("holder") or {}).get("name") or "a member",
                 "until": f", expected back {_when(loan.get('expected_return_at'))}" if loan.get("expected_return_at") else "",
                 "condition": str(ret.get("condition") or "").replace("_", " "),
                 "expected": _when(loan.get("expected_return_at"))}
        title, summary = title_t.format(**words)[:200], summary_t.format(**words)[:300]
        event_type = f"{NOTICE_CATEGORY}.{event}"
        for uid in recipients:
            notice_id = "ntf_" + uuid.uuid5(uuid.NAMESPACE_URL, f"{loan['id']}|{event}|{uid}").hex
            from core import in_app_notices  # C47: the one in-app notice writer (call time)
            await in_app_notices.update_one(db, {"id": notice_id}, {"$setOnInsert": {
                "id": notice_id, "user_id": uid, "event_id": loan["id"], "event_type": event_type,
                "barn_id": loan.get("barn_id"), "category": NOTICE_CATEGORY, "title": title, "summary": summary, "task_id": None,
                "subject_horse_ids": [], "occurred_at": now, "read_at": None, "created_at": now}}, upsert=True)
        emailed, email_failed = await _email(db, loan, event, recipients, set(entry.get("emailed_to") or []),
                                             event_type, title, summary, actor)
        # An email the provider refused is retried by the next tick (the in-app notices stand), up to
        # NOTICE_MAX_ATTEMPTS; after that it is recorded as finally failed and left alone.
        if email_failed:
            outcome = "email_failed_final" if (entry.get("attempts") or 0) + 1 >= NOTICE_MAX_ATTEMPTS else "failed"
        else:
            outcome = "sent" if recipients else "no_current_recipient"
    except Exception:  # noqa: BLE001 - the loan change stands; the outcome below shows what is missing
        log.exception("tack loan notice %s for %s failed", event, loan.get("id"))
        final = (entry.get("attempts") or 0) + 1 >= NOTICE_MAX_ATTEMPTS
        outcome, recipients, emailed = ("failed_final" if final else "failed"), [], 0
    try:
        await db[LOANS].update_one({"id": loan["id"], "barn_id": loan["barn_id"], "notices.event": event},
                                   {"$set": {"notices.$.outcome": outcome, "notices.$.recipients": len(recipients),
                                             "notices.$.emailed": emailed}})
    except Exception:  # noqa: BLE001 - an entry left pending already says it is unconfirmed
        log.exception("recording tack loan notice outcome for %s failed", loan.get("id"))
    return outcome


async def _email(db, loan: Dict[str, Any], event: str, recipients: List[str], already: set, event_type: str, title: str,
                 summary: str, actor: Optional[Dict[str, Any]]) -> tuple:
    """Email only to people whose notification settings ask for this event, through the
    minor-communication chokepoint (a minor's copy goes as its rules say). Each person emailed is
    marked on the notice, so a retry never emails them twice."""
    import html
    from notifications import _get_user_prefs, _rule_matches
    wanted = []
    for uid in recipients:
        prefs = await _get_user_prefs(db, uid)
        if prefs.get("email_enabled") and _rule_matches(prefs.get("email_rules"), event_type, NOTICE_CATEGORY):
            wanted.append(uid)
    if not wanted:
        return 0, False
    from core.minor_communication import resolve_delivery_recipients
    from mailer import send as send_email
    resolution = await resolve_delivery_recipients(db, channel="email", recipient_user_ids=wanted,
                                                   source={"kind": "tack_loan", "id": loan["id"]}, actor_user=actor)
    sent, failed = 0, False
    for delivery in resolution["deliveries"]:
        if delivery["user_id"] in already:
            continue  # emailed on an earlier attempt (a guardian copy is marked by the guardian's id)
        result = await send_email(to=delivery["address"], subject=f"EquineSync · {title}", text=f"{summary}\n\n— EquineSync",
                                  html=email_look.message(f"<p>{html.escape(summary)}</p><p>— EquineSync</p>"),
                                  preserve_ambiguity=True)  # a timeout after acceptance is "unknown", not resent
        status = (result or {}).get("status", "sent")
        if status == "error":
            failed = True  # the provider refused it: not marked, so a retry sends it
            continue
        # "unknown" may already have gone out, so it is marked rather than risk a second email.
        sent += status == "sent"
        await db[LOANS].update_one({"id": loan["id"], "barn_id": loan["barn_id"], "notices.event": event},
                                   {"$addToSet": {"notices.$.emailed_to": delivery["user_id"]}})
    return sent, failed


async def run_overdue_tick(db, *, barn_id: Optional[str] = None) -> Dict[str, Any]:
    """Tell the owner side and the borrower, once, about each loan past its expected return; and
    finish any notice left pending or failed. ``failed`` counts what could not be sent."""
    if not enabled():
        return {"stats": {"overdue_noticed": 0, "retried": 0, "failed": 0, "skipped": "off"}}
    scope = {"barn_id": barn_id} if barn_id else {}
    noticed = retried = failed = 0
    due = {**scope, "state": "out", "expected_return_at": {"$ne": None, "$lt": _now()}, "notices.event": {"$ne": "overdue"}}
    for loan in await db[LOANS].find(due, {"_id": 0, "history": 0}).to_list(1000):
        system = {"id": None, "barn_id": loan["barn_id"], "role": "system"}  # contact rules still apply
        outcome = await notify(db, loan, "overdue", system)
        noticed += outcome == "sent"
        failed += outcome == "failed"
    cutoff = (datetime.now(timezone.utc) - NOTICE_RETRY_AFTER).isoformat()
    stuck = {**scope, "notices": {"$elemMatch": {"outcome": {"$in": ["pending", "failed"]}, "at": {"$lt": cutoff}}}}
    for loan in await db[LOANS].find(stuck, {"_id": 0, "history": 0}).to_list(1000):
        for entry in loan.get("notices") or []:
            if entry.get("outcome") in ("pending", "failed") and entry.get("at", "") < cutoff:
                if entry["event"] == "overdue" and loan.get("state") != "out":
                    # Returned meanwhile: an overdue notice no longer applies; stop matching it.
                    await db[LOANS].update_one({"id": loan["id"], "barn_id": loan["barn_id"], "notices.event": "overdue"},
                                               {"$set": {"notices.$.outcome": "skipped_returned"}})
                    continue
                outcome = await notify(db, loan, entry["event"],
                                       entry.get("actor") or {"id": None, "barn_id": loan["barn_id"], "role": "system"})
                retried += outcome == "sent"
                failed += outcome == "failed"
    return {"stats": {"overdue_noticed": noticed, "retried": retried, "failed": failed}}


def _correction_fingerprint(body: Dict[str, Any]) -> str:
    return _digest({k: body.get(k) for k in ("returned_at", "condition", "notes", "reason")})


async def correct_return(db, user: Dict[str, Any], loan_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """A new correcting entry on a recorded return; the original stays in the loan's history.
    The person who recorded the return may correct it within 24 hours; the item's owner side or
    a custodian at any time (founder, 27 Oct, B16). The borrower never corrects their own return,
    and only the owner side can clear a waiting review by correcting to "as lent"."""
    barn_id = resolve_barn_id(user)
    loan = await db[LOANS].find_one({"id": _id(loan_id, "loan_id"), "barn_id": barn_id}, {"_id": 0})
    if not loan:
        raise HTTPException(404, "Loan not found")
    ret = loan.get("return")
    if loan.get("state") != "returned" or not ret:
        raise _conflict("not_returned", "Only a recorded return can be corrected.")
    request_id = _request_id(body.get("request_id"))
    profile = await _settings(db, barn_id, loan["item_id"]) or {}
    owner = may_edit_profile(user, profile)  # only the owner side clears a waiting review
    owner_side = may_correct_as_owner_side(user, profile)
    recorded = datetime.fromisoformat(ret["recorded_at"])
    recorder = (ret.get("recorded_by") or {}).get("id") == user.get("id") and \
        datetime.now(timezone.utc) - recorded <= RECORDER_CORRECTION_WINDOW
    if (loan.get("holder") or {}).get("id") == user.get("id"):
        raise HTTPException(403, "The borrower cannot correct their own return.")
    if not owner_side and not recorder:
        if (ret.get("recorded_by") or {}).get("id") == user.get("id"):
            raise HTTPException(403, "The 24 hours to correct your own return have passed; the item's owner or a "
                                     "custodian can correct it.")
        raise HTTPException(404, "Loan not found")
    fingerprint = _correction_fingerprint(body)

    def replay(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        for prior in row.get("corrections") or []:
            if prior.get("request_id") == request_id:
                if prior.get("fingerprint") not in (None, fingerprint) or (prior.get("by") or {}).get("id") != user.get("id"):
                    raise _conflict("request_id_reused", "That request id was already used for a different correction.")
                return {**loan_view(row), "replayed": True}
        return None
    done = replay(loan)
    if done:
        return done
    if body.get("version") != loan.get("version"):
        raise _conflict("loan_changed", "This loan changed. Review it first.", current=loan_view(loan))
    reason = _text(body.get("reason"), "reason", 500)
    if not reason:
        raise HTTPException(422, "Say why the return is being corrected.")
    after = {"returned_at": ret["returned_at"], "condition": ret["condition"], "notes": ret.get("notes")}
    if "returned_at" in body:
        after["returned_at"] = _instant(body.get("returned_at"), "returned_at", future=False)
        if after["returned_at"] < loan["checked_out_at"]:
            raise HTTPException(422, "returned_at cannot be before the checkout.")
    if "condition" in body:
        if body.get("condition") not in RETURN_CONDITIONS:
            raise HTTPException(422, "condition must be as_lent, needs_review, damaged, incomplete or unknown.")
        after["condition"] = body["condition"]
    if "notes" in body:
        after["notes"] = _text(body.get("notes"), "notes", 1000)
    before = {k: ret.get(k) for k in ("returned_at", "condition", "notes")}
    if after == before:
        raise HTTPException(422, "The correction changes nothing.")
    now = _now()
    correction = {"request_id": request_id, "fingerprint": fingerprint, "at": now, "by": _actor(user), "reason": reason,
                  "before": before, "after": after}
    if after["condition"] == "as_lent":
        # Clearing a waiting review is the owner side's decision (TE-R07), as recording it ready is.
        pending = bool(loan.get("review_pending")) and not owner
    else:
        # A review already recorded for the same condition stands; any other condition needs one again.
        pending = not (loan.get("review") and before["condition"] == after["condition"])
    updated = await db[LOANS].find_one_and_update(
        {"id": loan["id"], "barn_id": barn_id, "version": loan["version"], "state": "returned"},
        {"$set": {"return.returned_at": after["returned_at"], "return.condition": after["condition"],
                  "return.notes": after["notes"], "review_pending": pending,
                  **({"review": None} if pending and not loan.get("review_pending") else {})},
         "$inc": {"version": 1}, "$push": {"corrections": correction,
                                           "history": {"event": "return_corrected", "at": now, "by": _actor(user)}}},
        projection={"_id": 0}, return_document=ReturnDocument.AFTER)
    if updated is None:
        latest = await db[LOANS].find_one({"id": loan["id"], "barn_id": barn_id}, {"_id": 0})
        done = replay(latest or {})
        if done:
            return done
        raise _conflict("loan_changed", "This loan changed. Review it first.")
    return {**loan_view(updated), "replayed": False}
