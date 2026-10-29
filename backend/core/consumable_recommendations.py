"""Recurring consumables: recommendations to horse owners and the owner's Recurring orders (founder B7, 28 Oct, phase 4).

Behind ``FACILITY_FEATURES=consumable_recommendations``; off by default.

Founder, 28 Oct 2026 (facilities-B7-slice-plan.md): inventory applies "only if a
consumable is needed ex: horse needs supplement or medication or specialized feed
on a reoccurring basis. trainers and barn staff also need to be able to send
recommendations for such items to horse owners." When the owner buys one it goes
to "an inventory list in a section titled reoccurring orders, and also to horse's
care info/ care instructions."

* Who recommends: the horse's trainer (on that trainer's roster), barn
  management, or other staff for a horse in their care (an open care task linked
  to it: the horses Communications lets them message about).
* The recommendation is this module's own record, and its notice is the same
  horse-care message as a tack recommendation (core/tack_recommendations
  ``_send_notice``: Communications' minor-safe path, sent once, a minor reached
  only through a verified guardian). The record is seen and answered only by the
  people that message reached, exactly as for tack.
* Someone in the audience marks it bought or not needed. Bought puts the item on
  the owner's Recurring orders list, once. Nothing is ordered, charged or reserved.
* Recurring orders is the owner's own list, stored by owner, not by barn, so it
  moves with them. The owner adds, edits and archives it; nobody else reads it.
* The care-instruction half: a bought item becomes a PENDING care-instruction
  change that barn staff confirm, never a direct write (lead, 28 Oct; Care owns
  those records). Care's entry point is not available yet, so a bought record
  keeps ``care_change_id`` None until it is; the proposal is then made once.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from core.tenancy import resolve_barn_id

logger = logging.getLogger(__name__)

FEATURE = "consumable_recommendations"
COLLECTION = "consumable_recommendations"
ORDERS = "recurring_orders"
KINDS = ("supplement", "medication", "feed")
MAX_HISTORY = 50
_REQUEST_ID = re.compile(r"^[A-Za-z0-9_-]{6,128}$")
_indexed: set = set()


def enabled() -> bool:
    from core import facility_features
    return facility_features.enabled(FEATURE)


def _tr():
    from core import tack_recommendations
    return tack_recommendations


def _request_id(body: Dict[str, Any]) -> str:
    request_id = body.get("request_id")
    if not isinstance(request_id, str) or not _REQUEST_ID.match(request_id):
        raise HTTPException(422, "request_id is 6 to 128 letters, digits, '-' or '_'.")
    return request_id


def _kind(value: Any) -> str:
    if value not in KINDS:
        raise HTTPException(422, f"kind must be one of: {', '.join(KINDS)}.")
    return value


def _fingerprint(body: Dict[str, Any], fields) -> str:
    keep = {k: body.get(k) for k in fields}
    return hashlib.sha256(json.dumps(keep, sort_keys=True, default=str).encode()).hexdigest()


def _conflict(code: str, message: str, **extra) -> HTTPException:
    return HTTPException(409, {"code": code, "message": message, **extra})


async def _ensure_indexes(db) -> None:
    if id(db) in _indexed:
        return
    await db[COLLECTION].create_index([("from_user_id", 1), ("create_request_id", 1)], unique=True, name="consumable_rec_request")
    await db[ORDERS].create_index([("owner_user_id", 1), ("create_request_id", 1)], unique=True, name="recurring_order_request")
    _indexed.add(id(db))


# ---- recommendations ----

async def _advisor(db, user: Dict[str, Any], horse_id: Any) -> str:
    """The horse's trainer (on their roster) or the barn's other staff; returns the barn id."""
    if not isinstance(horse_id, str) or not horse_id.strip():
        raise HTTPException(422, "horse_id is required.")
    barn_id = resolve_barn_id(user)
    from core.horse_scope import horse_read_filter
    # The same fence as the horse ledger: a removed custodian is told the horse does not exist (FD-2026-09-09-27).
    horse = await db.horses.find_one(horse_read_filter(user, {"id": horse_id, "archived_at": {"$exists": False}}), {"_id": 0, "id": 1})
    if not horse:
        raise HTTPException(404, "Horse not found")
    from core import barn_scope
    if _tr()._role(user) == "trainer":
        from core import community_help as ch
        if horse_id in await ch.trainer_roster_horse_ids(db, barn_id, user.get("id")):
            return barn_id
    elif barn_scope.is_barn_management(user):
        return barn_id
    elif barn_scope.is_barn_staff(user):
        # Other staff, for a horse in their care: the same horses Communications lets them message about.
        from core.message_recipients import authorized_horses
        horses, _ = await authorized_horses(db, user, horse_id=horse_id)
        if horses:
            return barn_id
    raise HTTPException(403, "Only this horse's trainer, barn management, or staff caring for it recommend supplies for it.")


def may_advise(user: Dict[str, Any]) -> bool:
    from core import barn_scope
    return barn_scope.is_barn_staff(user)


async def owners(db, user: Dict[str, Any], horse_id: str) -> Dict[str, Any]:
    """Whom this person can recommend to for the horse: its owners the horse-care message path would reach."""
    await _advisor(db, user, horse_id)
    from core.horse_documents import owner_user_ids
    scope, reachable = await _tr()._owner_contacts(db, user, horse_id)
    horse = await db.horses.find_one({"id": horse_id}, {"_id": 0})
    shown = {o["user_id"] for o in reachable}
    return {"horse": scope["horse"], "owners": [{"user_id": o["user_id"], "name": o.get("name")} for o in reachable],
            # Owners the path would not reach (a minor without a verified guardian, a restriction): counted, not named.
            "owners_not_shown": len([u for u in owner_user_ids(horse or {}) if u not in shown])}


def view(row: Dict[str, Any]) -> Dict[str, Any]:
    return {k: row.get(k) for k in ("id", "horse_id", "horse_name", "owner_user_id", "owner_name", "from_user_id", "from_name",
                                    "item_name", "kind", "how_often", "note", "purchase_url", "purchase_site", "status",
                                    "recurring_order_id", "care_change_id", "notice", "created_at", "updated_at", "version",
                                    "decided_by")}


_REC_FIELDS = ("horse_id", "owner_user_id", "item_name", "kind", "how_often", "note", "purchase_url")


async def recommend(db, user: Dict[str, Any], body: Dict[str, Any], request=None) -> Dict[str, Any]:
    await _ensure_indexes(db)
    tr = _tr()
    horse_id = body.get("horse_id")
    barn_id = await _advisor(db, user, horse_id)
    request_id = _request_id(body)
    fingerprint = _fingerprint(body, _REC_FIELDS)
    prior = await db[COLLECTION].find_one({"from_user_id": user.get("id"), "create_request_id": request_id}, {"_id": 0})
    if prior:
        if prior.get("create_fingerprint") != fingerprint:
            raise _conflict("request_id_reused", "That request id was already used for a different recommendation.")
        resolved = await tr.resolve_notice(db, user, prior, collection=COLLECTION)
        return {**view(resolved or prior), "replayed": True, "resolved": bool(resolved)}
    item_name = tr._text(body.get("item_name"), "item_name", 120, required=True)
    kind = _kind(body.get("kind"))
    how_often = tr._text(body.get("how_often"), "how_often", 120, required=True)
    note = tr._text(body.get("note"), "note", 1000)
    link = tr.purchase_link(body.get("purchase_url"))
    scope, owners = await tr._owner_contacts(db, user, horse_id)
    owner = next((o for o in owners if o["user_id"] == body.get("owner_user_id")), None)
    if owner is None:
        raise _conflict("no_eligible_contact",
                        "That owner cannot be reached about this horse (for example a minor without a verified guardian).")
    now = tr._now()
    rec = {"id": f"crec_{uuid.uuid4().hex}", "barn_id": barn_id, "horse_id": horse_id,
           "horse_name": scope["horse"].get("name"), "owner_user_id": owner["user_id"], "owner_name": owner.get("name"),
           "from_user_id": user.get("id"), "from_name": user.get("full_name") or "Your barn",
           "item_name": item_name, "kind": kind, "how_often": how_often, "note": note,
           "purchase_url": (link or {}).get("url"), "purchase_site": (link or {}).get("site"),
           "status": "open", "recurring_order_id": None, "care_change_id": None, "notice": None, "audience_user_ids": [],
           "version": 1, "created_at": now, "updated_at": now, "create_request_id": request_id, "create_fingerprint": fingerprint}
    try:
        await db[COLLECTION].insert_one(dict(rec))
    except DuplicateKeyError:
        return await recommend(db, user, body, request)
    horse_name = scope["horse"].get("name") or "your horse"
    lines = [f"{rec['from_name']} recommends {item_name} ({kind}, {how_often}) for {horse_name}."]
    if note:
        lines.append(note)
    if rec["purchase_url"]:
        lines.append(f"Outside site ({rec['purchase_site']}): {rec['purchase_url']}")
    lines.append("Mark it bought or not needed in Recurring orders. Nothing has been ordered.")
    notice = await tr._send_notice(db, user, rec, scope, request, subject=f"Supplies recommendation for {horse_name}", lines=lines)
    audience = await tr._audience(db, notice.get("message_id"), rec) if notice.get("outcome") == "sent" else []
    saved = await db[COLLECTION].find_one_and_update({"id": rec["id"]}, {"$set": {"notice": notice, "audience_user_ids": audience}},
                                                     projection={"_id": 0}, return_document=ReturnDocument.AFTER)
    return {**view(saved or {**rec, "notice": notice}), "replayed": False, "resolved": False}


async def list_for(db, user: Dict[str, Any], sent: bool = False) -> List[Dict[str, Any]]:
    if sent:
        # What this person sent from the barn they are working in now.
        query = {"from_user_id": user.get("id"), "barn_id": resolve_barn_id(user)}
    else:
        # Only what the message path actually delivered to this person.
        query = {"audience_user_ids": user.get("id"), "notice.outcome": "sent"}
    rows = await db[COLLECTION].find(query, {"_id": 0}).sort("created_at", -1).to_list(200)
    if not sent:
        # A bought answer whose order could not be added at the time is finished on the next look.
        rows = [await _add_bought_quietly(db, r) for r in rows]
    return [view(r) for r in rows]


async def decide(db, user: Dict[str, Any], rec_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """Someone the notice reached marks it bought (it joins the owner's Recurring orders, once) or not needed."""
    reached = {"id": rec_id, "audience_user_ids": user.get("id"), "notice.outcome": "sent"}
    rec = await db[COLLECTION].find_one(reached, {"_id": 0})
    if not rec:
        raise HTTPException(404, "Recommendation not found")
    from core import guardian_lists
    if await guardian_lists.is_minor(db, user):
        # Founder B7-5: a minor keeps read access; their verified guardian answers and manages the list.
        raise HTTPException(403, "Your guardian answers recommendations for you.")
    if rec.get("owner_user_id") != user.get("id"):
        # Someone answering for the owner must still be their verified guardian now, not only when the message went.
        await guardian_lists.list_owner(db, user, rec.get("owner_user_id"), write=True)
    status = body.get("status")
    if status not in ("bought", "not_needed"):
        raise HTTPException(422, "status is bought or not_needed.")
    if rec["status"] == status:
        return {**view(await _add_bought(db, rec)), "changed": False}  # a resend changes nothing (finishes a missed add)
    if rec["status"] != "open":
        raise _conflict("already_decided", "This recommendation was already answered.", current=view(rec))
    # Claim the answer first, so two people answering differently at once can never both act.
    now = _tr()._now()
    saved = await db[COLLECTION].find_one_and_update(
        {**reached, "status": "open"},
        {"$set": {"status": status, "decided_at": now, "updated_at": now,
                  "decided_by": {"id": user.get("id"), "name": user.get("full_name")}},
         "$inc": {"version": 1}}, projection={"_id": 0}, return_document=ReturnDocument.AFTER)
    if saved is None:
        current = await db[COLLECTION].find_one({"id": rec_id}, {"_id": 0})
        if current and current.get("status") == status:
            return {**view(await _add_bought(db, current)), "changed": False}
        raise _conflict("already_decided", "This recommendation was already answered.")
    # The answer is recorded (and audited) even if adding the order fails now; the next look adds it.
    return {**view(await _add_bought_quietly(db, saved)), "changed": True}


async def _add_bought_quietly(db, rec: Dict[str, Any]) -> Dict[str, Any]:
    try:
        return await _add_bought(db, rec)
    except Exception:
        logger.exception("consumable recommendation %s: recurring order not added yet; the next look retries", rec.get("id"))
        return rec


async def _add_bought(db, rec: Dict[str, Any]) -> Dict[str, Any]:
    """A bought recommendation joins the owner's Recurring orders, once (whoever in the audience answered).
    Idempotent: a retry after a failure here adds it then."""
    if rec.get("status") != "bought" or rec.get("recurring_order_id"):
        return rec
    owner = {"id": rec["owner_user_id"], "full_name": rec.get("owner_name")}
    made = await _create_order(db, owner, {
        "request_id": f"rec-{rec['id'][5:41]}", "item_name": rec["item_name"], "kind": rec["kind"],
        "how_often": rec["how_often"], "note": "Added from a recommendation", "purchase_url": rec.get("purchase_url")},
        horse={"id": rec["horse_id"], "name": rec.get("horse_name")}, source_recommendation_id=rec["id"])
    return await db[COLLECTION].find_one_and_update({"id": rec["id"]}, {"$set": {"recurring_order_id": made["id"]}},
                                                    projection={"_id": 0}, return_document=ReturnDocument.AFTER) or rec


# ---- the owner's Recurring orders ----

def order_view(row: Dict[str, Any]) -> Dict[str, Any]:
    return {k: row.get(k) for k in ("id", "horse_id", "horse_name", "item_name", "kind", "how_often", "note", "purchase_url",
                                    "purchase_site", "source_recommendation_id", "version", "created_at", "updated_at")}


_ORDER_FIELDS = ("horse_id", "item_name", "kind", "how_often", "note", "purchase_url")


async def _owned_horse(db, user: Dict[str, Any], horse_id: Any) -> Optional[Dict[str, Any]]:
    """None, or a horse this person owns (any barn: the list goes with them)."""
    if horse_id is None:
        return None
    if not isinstance(horse_id, str) or not horse_id.strip():
        raise HTTPException(422, "horse_id is a horse id or null.")
    from core.horse_documents import owner_user_ids
    horse = await db.horses.find_one({"id": horse_id, "archived_at": {"$exists": False}}, {"_id": 0})
    if not horse or user.get("id") not in owner_user_ids(horse):
        raise HTTPException(422, "A recurring order can name only a horse you own.")
    return {"id": horse["id"], "name": horse.get("name")}


async def list_orders(db, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows = await db[ORDERS].find({"owner_user_id": user.get("id"), "archived_at": {"$exists": False}},
                                 {"_id": 0}).sort([("horse_name", 1), ("item_name", 1)]).to_list(500)
    return [order_view(r) for r in rows]


async def create_order(db, user: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    horse = await _owned_horse(db, user, body.get("horse_id"))
    return await _create_order(db, user, body, horse=horse, source_recommendation_id=None)


async def _create_order(db, user: Dict[str, Any], body: Dict[str, Any], *, horse: Optional[Dict[str, Any]],
                        source_recommendation_id: Optional[str]) -> Dict[str, Any]:
    await _ensure_indexes(db)
    tr = _tr()
    uid = user.get("id")
    request_id = _request_id(body)
    fingerprint = _fingerprint({**body, "horse_id": (horse or {}).get("id")}, _ORDER_FIELDS)
    prior = await db[ORDERS].find_one({"owner_user_id": uid, "create_request_id": request_id}, {"_id": 0})
    if prior:
        if prior.get("create_fingerprint") != fingerprint:
            raise _conflict("request_id_reused", "That request id was already used for a different order.")
        return {**order_view(prior), "replayed": True}
    link = tr.purchase_link(body.get("purchase_url"))
    now = tr._now()
    doc = {"id": f"ro_{uuid.uuid4().hex}", "owner_user_id": uid, "owner_name": user.get("full_name") or "Owner",
           "horse_id": (horse or {}).get("id"), "horse_name": (horse or {}).get("name"),
           "item_name": tr._text(body.get("item_name"), "item_name", 120, required=True),
           "kind": _kind(body.get("kind")),
           "how_often": tr._text(body.get("how_often"), "how_often", 120, required=True),
           "note": tr._text(body.get("note"), "note", 1000),
           "purchase_url": (link or {}).get("url"), "purchase_site": (link or {}).get("site"),
           "source_recommendation_id": source_recommendation_id,
           "version": 1, "created_at": now, "updated_at": now,
           "create_request_id": request_id, "create_fingerprint": fingerprint,
           "history": [{"at": now, "event": "created"}]}
    try:
        await db[ORDERS].insert_one(dict(doc))
    except DuplicateKeyError:
        return await _create_order(db, user, body, horse=horse, source_recommendation_id=source_recommendation_id)
    return {**order_view(doc), "replayed": False}


async def _my_order(db, user: Dict[str, Any], order_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    current = await db[ORDERS].find_one({"id": order_id, "owner_user_id": user.get("id"), "archived_at": {"$exists": False}},
                                        {"_id": 0})
    if not current:
        raise HTTPException(404, "Recurring order not found")
    version = body.get("version")
    if type(version) is not int or version != current["version"]:
        raise _conflict("version_changed", "This order changed. Review it first.", current=order_view(current))
    return current


async def _fenced_write(db, user: Dict[str, Any], order_id: str, version: int, changes: Dict[str, Any], event: Dict[str, Any]):
    now = _tr()._now()
    saved = await db[ORDERS].find_one_and_update(
        {"id": order_id, "owner_user_id": user.get("id"), "version": version, "archived_at": {"$exists": False}},
        {"$set": {**changes, "updated_at": now, "version": version + 1},
         "$push": {"history": {"$each": [{"at": now, **event}], "$slice": -MAX_HISTORY}}},
        projection={"_id": 0}, return_document=ReturnDocument.AFTER)
    if saved is None:
        raise _conflict("version_changed", "This order changed. Review it first.")
    return saved


async def update_order(db, user: Dict[str, Any], order_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    tr = _tr()
    current = await _my_order(db, user, order_id, body)
    changes: Dict[str, Any] = {}
    if "item_name" in body:
        changes["item_name"] = tr._text(body["item_name"], "item_name", 120, required=True)
    if "kind" in body:
        changes["kind"] = _kind(body["kind"])
    if "how_often" in body:
        changes["how_often"] = tr._text(body["how_often"], "how_often", 120, required=True)
    if "note" in body:
        changes["note"] = tr._text(body["note"], "note", 1000)
    if "purchase_url" in body:
        link = tr.purchase_link(body["purchase_url"])
        changes["purchase_url"], changes["purchase_site"] = (link or {}).get("url"), (link or {}).get("site")
    if "horse_id" in body:
        horse = await _owned_horse(db, user, body["horse_id"])
        changes["horse_id"], changes["horse_name"] = (horse or {}).get("id"), (horse or {}).get("name")
    saved = await _fenced_write(db, user, order_id, current["version"], changes,
                                {"event": "updated", "fields": sorted(k for k in changes if k not in ("purchase_site", "horse_name"))})
    return order_view(saved)


async def archive_order(db, user: Dict[str, Any], order_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    current = await _my_order(db, user, order_id, body)
    await _fenced_write(db, user, order_id, current["version"], {"archived_at": _tr()._now()}, {"event": "archived"})
    return {"id": order_id, "archived": True}
