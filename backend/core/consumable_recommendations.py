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
* Care instructions (founder B7-4, final, 28 Oct): "Instructions travel with the
  recommendation and show pending until then"; "Delivery can be confirmed by the
  owner or staff for supplements and specialized feed. A medication instruction
  takes effect only when management or the care lead confirms, so nothing is
  given on the owner's word alone."
  - The recommendation carries its instructions from the moment it is sent.
  - Care owns the instruction and its state (core/care_item_instructions.py).
    Facilities records each fact first: sent, bought or not needed, delivered,
    and for a medication the barn lead's confirmation. It then tells Care once
    per event, through Care's calls.
  - A Care answer never blocks the Facilities step. Each event's outcome is kept
    on the record, and a missed one is replayed in order on a later read.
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
        if horse_id in await ch.trainer_roster_horse_ids(db, barn_id, user.get("id"), "recommend"):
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
                                    "item_name", "kind", "how_often", "instructions", "note", "purchase_url", "purchase_site",
                                    "status", "recurring_order_id", "notice", "created_at", "updated_at", "version",
                                    "decided_by", "delivered_at", "delivered_by", "lead_confirmed_by", "care")}


_REC_FIELDS = ("horse_id", "owner_user_id", "item_name", "kind", "how_often", "instructions", "note", "purchase_url")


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
        synced = await _sync_care(db, resolved or prior, actors={user.get("id"): user}, request=request)
        return {**view(synced), "replayed": True, "resolved": bool(resolved)}
    item_name = tr._text(body.get("item_name"), "item_name", 120, required=True)
    kind = _kind(body.get("kind"))
    how_often = tr._text(body.get("how_often"), "how_often", 120, required=True)
    instructions = tr._text(body.get("instructions"), "instructions", 2000, required=True)  # B7-4: they travel with it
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
           "from_user_id": user.get("id"), "from_name": user.get("full_name") or "Your barn", "from_role": user.get("role"),
           "item_name": item_name, "kind": kind, "how_often": how_often, "instructions": instructions, "note": note,
           "purchase_url": (link or {}).get("url"), "purchase_site": (link or {}).get("site"),
           "status": "open", "recurring_order_id": None, "notice": None, "audience_user_ids": [],
           "delivered_at": None, "delivered_by": None, "lead_confirmed_by": None, "care": None, "care_events": {},
           "version": 1, "created_at": now, "updated_at": now, "create_request_id": request_id, "create_fingerprint": fingerprint}
    try:
        await db[COLLECTION].insert_one(dict(rec))
    except DuplicateKeyError:
        return await recommend(db, user, body, request)
    horse_name = scope["horse"].get("name") or "your horse"
    lines = [f"{rec['from_name']} recommends {item_name} ({kind}, {how_often}) for {horse_name}.",
             f"Care instructions: {instructions}"]
    if note:
        lines.append(note)
    if rec["purchase_url"]:
        lines.append(f"Outside site ({rec['purchase_site']}): {rec['purchase_url']}")
    lines.append("Mark it bought or not needed in Recurring orders. Nothing has been ordered.")
    notice = await tr._send_notice(db, user, rec, scope, request, subject=f"Supplies recommendation for {horse_name}", lines=lines)
    audience = await tr._audience(db, notice.get("message_id"), rec) if notice.get("outcome") == "sent" else []
    saved = await db[COLLECTION].find_one_and_update({"id": rec["id"]}, {"$set": {"notice": notice, "audience_user_ids": audience}},
                                                     projection={"_id": 0}, return_document=ReturnDocument.AFTER)
    saved = await _sync_care(db, saved or {**rec, "notice": notice}, actors={user.get("id"): user}, request=request)
    return {**view(saved), "replayed": False, "resolved": False}


async def list_for(db, user: Dict[str, Any], sent: bool = False, horse_id: Optional[str] = None) -> List[Dict[str, Any]]:
    if horse_id:
        # Staff who may recommend for this horse see what was recommended for it here, to confirm deliveries.
        barn_id = await _advisor(db, user, horse_id)
        query = {"barn_id": barn_id, "horse_id": horse_id}
    elif sent:
        # What this person sent from the barn they are working in now.
        query = {"from_user_id": user.get("id"), "barn_id": resolve_barn_id(user)}
    else:
        # Only what the message path actually delivered to this person.
        query = {"audience_user_ids": user.get("id"), "notice.outcome": "sent"}
    rows = await db[COLLECTION].find(query, {"_id": 0}).sort("created_at", -1).to_list(200)
    if not sent and not horse_id:
        # A bought answer whose order could not be added at the time is finished on the next look.
        rows = [await _add_bought_quietly(db, r) for r in rows]
    # A Care event missed at the time is replayed, in order, on the next look.
    rows = [await _sync_care(db, r) for r in rows]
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
    if rec["status"] == status:  # a resend changes nothing (finishes a missed add or Care event)
        return {**view(await _sync_care(db, await _add_bought(db, rec), actors={user.get("id"): user})), "changed": False}
    if rec["status"] != "open":
        raise _conflict("already_decided", "This recommendation was already answered.", current=view(rec))
    # Claim the answer first, so two people answering differently at once can never both act.
    now = _tr()._now()
    saved = await db[COLLECTION].find_one_and_update(
        {**reached, "status": "open"},
        {"$set": {"status": status, "decided_at": now, "updated_at": now,
                  "decided_by": _who(user, rec["barn_id"])},
         "$inc": {"version": 1}}, projection={"_id": 0}, return_document=ReturnDocument.AFTER)
    if saved is None:
        current = await db[COLLECTION].find_one({"id": rec_id}, {"_id": 0})
        if current and current.get("status") == status:
            return {**view(await _sync_care(db, await _add_bought(db, current), actors={user.get("id"): user})), "changed": False}
        raise _conflict("already_decided", "This recommendation was already answered.")
    # The answer is recorded (and audited) even if adding the order or telling Care fails now; the next look does it.
    saved = await _add_bought_quietly(db, saved)
    return {**view(await _sync_care(db, saved, actors={user.get("id"): user})), "changed": True}


def _who(user: Dict[str, Any], barn_id: str) -> Dict[str, Any]:
    """Who acted, for the record. Their role is kept only when they acted in this record's barn: a role held in
    another barn (an owner who trains elsewhere) must never be replayed here as staff or a barn lead; which other
    barn it was is not kept, so this barn's staff never learn it."""
    here = resolve_barn_id(user) == barn_id
    return {"id": user.get("id"), "name": user.get("full_name"), "role": user.get("role") if here else None}


def _is_lead(user: Dict[str, Any], barn_id: str) -> bool:
    from core import barn_scope
    return barn_scope.is_barn_lead(user) and resolve_barn_id(user) == barn_id


async def confirm_delivered(db, user: Dict[str, Any], rec_id: str, request=None) -> Dict[str, Any]:
    """A bought item has arrived (founder B7-4). The owner's side (owner or verified guardian) or the horse's barn staff
    record it once. For a medication that is a report: only barn management or the care lead's confirmation makes the
    instruction take effect, so a lead's later confirmation is recorded too. Care decides the instruction's state."""
    rec = await db[COLLECTION].find_one({"id": rec_id, "notice.outcome": "sent"}, {"_id": 0})
    if not rec:
        raise HTTPException(404, "Recommendation not found")
    from core import barn_scope, guardian_lists
    staff_here = barn_scope.is_barn_staff(user) and resolve_barn_id(user) == rec["barn_id"]
    if staff_here:
        from core.horse_scope import horse_read_filter
        # The horse ledger's fence: a removed custodian is told it does not exist (FD-2026-09-09-27).
        if not await db.horses.find_one(horse_read_filter(user, {"id": rec["horse_id"]}), {"_id": 0, "id": 1}):
            raise HTTPException(404, "Recommendation not found")
    else:
        if user.get("id") not in (rec.get("audience_user_ids") or []):
            raise HTTPException(404, "Recommendation not found")
        if await guardian_lists.is_minor(db, user):
            raise HTTPException(403, "Your guardian confirms deliveries for you.")
        if rec.get("owner_user_id") != user.get("id"):
            await guardian_lists.list_owner(db, user, rec.get("owner_user_id"), write=True)
    if rec.get("status") != "bought":
        raise _conflict("not_bought", "Only a bought item can be delivered.")
    who = _who(user, rec["barn_id"])
    now = _tr()._now()
    changed = None
    if not rec.get("delivered_by"):
        changed = await db[COLLECTION].find_one_and_update(
            {"id": rec_id, "delivered_by": None},
            {"$set": {"delivered_at": now, "delivered_by": who, "updated_at": now}, "$inc": {"version": 1}},
            projection={"_id": 0}, return_document=ReturnDocument.AFTER)
    reported_by_someone_else = (rec.get("delivered_by") or {}).get("id") not in (None, user.get("id"))
    if (changed is None and rec.get("kind") == "medication" and not rec.get("lead_confirmed_by")
            and reported_by_someone_else and _is_lead(user, rec["barn_id"])):
        # Delivery was already reported by someone else: the lead's confirmation is its own fact.
        changed = await db[COLLECTION].find_one_and_update(
            {"id": rec_id, "lead_confirmed_by": None, "delivered_by": {"$ne": None},
             "delivered_by.id": {"$ne": user.get("id")}},
            {"$set": {"lead_confirmed_by": {**who, "at": now}, "updated_at": now}, "$inc": {"version": 1}},
            projection={"_id": 0}, return_document=ReturnDocument.AFTER)
    current = changed or await db[COLLECTION].find_one({"id": rec_id}, {"_id": 0})
    return {**view(await _sync_care(db, current, actors={user.get("id"): user}, request=request)), "changed": changed is not None}


# ---- telling Care (core/care_item_instructions.py), once per event, in order ----

_CARE_KIND = {"supplement": "supplement", "medication": "medication", "feed": "specialized_feed"}
_CARE_PERMANENT = {"care_instruction_recommendation_reused"}  # never resolves by retrying


def _care_plan(rec: Dict[str, Any]) -> List[tuple]:
    """The Care events this record's facts call for, in order, each with who did it and in what role."""
    plan = []
    if (rec.get("notice") or {}).get("outcome") != "sent":
        return plan  # nobody was told, so nothing travels to the care plan
    plan.append(("recommended", {"id": rec.get("from_user_id"), "role": rec.get("from_role")}))
    decided = rec.get("decided_by") or {}
    if rec.get("status") == "not_needed":
        plan.append(("withdrawn", decided))
    elif rec.get("status") == "bought":
        plan.append(("purchased", decided))
        if rec.get("delivered_by"):
            plan.append(("delivered", rec["delivered_by"]))
        if rec.get("lead_confirmed_by"):
            plan.append(("lead_confirmed", rec["lead_confirmed_by"]))
    return plan


async def _acting(db, rec: Dict[str, Any], who: Dict[str, Any], live: Dict[str, Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The person as they acted: the live signed-in user, or for a replay their account in this record's barn
    with the role they had there at the time (a later promotion never turns a report into a lead's confirmation).
    With no role recorded for this barn they replay as an owner, never with their account's current role."""
    if not who.get("id"):
        return None
    if who["id"] in live:
        return live[who["id"]]
    user = await db.users.find_one({"id": who["id"]}, {"_id": 0})
    if not user:
        return None
    return {**user, "barn_id": rec["barn_id"], "role": who.get("role") or "horse_owner"}


async def _care_call(db, event: str, rec: Dict[str, Any], actor: Dict[str, Any]) -> Dict[str, Any]:
    from core import care_item_instructions as cip
    common = {"barn_id": rec["barn_id"], "facilities_recommendation_id": rec["id"]}
    if event == "recommended":
        return await cip.record_recommendation(db, recommender=actor, horse_id=rec["horse_id"], kind=_CARE_KIND[rec["kind"]],
                                               item_name=rec["item_name"], instructions=rec.get("instructions") or "",
                                               frequency=rec.get("how_often"), **common)
    if event == "purchased":
        return await cip.mark_purchased(db, actor=actor, **common)
    if event in ("delivered", "lead_confirmed"):
        return await cip.confirm_delivery(db, actor=actor, **common)
    return await cip.withdraw(db, actor=actor, reason="Not needed (answered on the recommendation)", **common)


async def _sync_care(db, rec: Dict[str, Any], *, actors: Optional[Dict[str, Dict[str, Any]]] = None,
                     request=None) -> Dict[str, Any]:
    """Tell Care each event it has not had yet, in order. Never raises: Care's answer is kept on the record."""
    from core import care_item_instructions as cip
    if not rec or not rec.get("instructions") or not cip.enabled():
        return rec  # Care off (or a record from before instructions): replayed once Care is on
    events = dict(rec.get("care_events") or {})
    care = rec.get("care")
    changed = False
    for event, who in _care_plan(rec):
        actor_id = who.get("id")
        if (events.get(event) or {}).get("outcome") == "done":
            continue
        if (events.get(event) or {}).get("outcome") == "refused":
            if event == "delivered":
                continue  # a refused delivery report never stops a barn lead's own confirmation
            break  # a permanent refusal: later events cannot follow it
        actor = await _acting(db, rec, who, actors or {})
        if not actor:
            break
        try:
            result = await _care_call(db, event, rec, actor)
        except HTTPException as exc:
            code = exc.detail.get("code") if isinstance(exc.detail, dict) else None
            permanent = exc.status_code in (403, 404, 422) or code in _CARE_PERMANENT
            events[event] = {"outcome": "refused" if permanent else "pending", "status": exc.status_code, "code": code,
                             "at": _tr()._now()}
            changed = True
            if permanent and event == "delivered":
                continue
            break
        except Exception:
            logger.exception("consumable recommendation %s: Care event %s not recorded yet; the next look retries",
                             rec.get("id"), event)
            break
        if result.get("care") == "off":
            break
        instruction = result.get("instruction") or {}
        events[event] = {"outcome": "done", "at": _tr()._now(), "by": actor_id}
        care = {"instruction_id": instruction.get("id"), "state": instruction.get("state"),
                "held_reason": instruction.get("held_reason")}
        changed = True
        if (event in ("delivered", "lead_confirmed") and not result.get("replayed")
                and instruction.get("kind") == "medication" and instruction.get("state") == "active"):
            # Care's own route audits this; the Facilities path does it for Care's call (Care, 28 Oct).
            from core import audit
            await audit.record(action="care.item_instruction.medication_confirmed", user=actor, request=request,
                               barn_id=rec["barn_id"],
                               resource_type="care_item_instruction", resource_id=instruction.get("id"),
                               outcome="success", status_code=200, metadata={"horse_id": rec.get("horse_id")}, _db=db)
    if not changed:
        return rec
    return await db[COLLECTION].find_one_and_update({"id": rec["id"]}, {"$set": {"care_events": events, "care": care}},
                                                    projection={"_id": 0}, return_document=ReturnDocument.AFTER) or rec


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
    from core.horse_ledger_grants import owns_in_own_right
    horse = await db.horses.find_one({"id": horse_id, "archived_at": {"$exists": False}}, {"_id": 0})
    if not horse or not await owns_in_own_right(db, user, horse):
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
