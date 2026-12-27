"""Service-specific openings, interest queues and accountable offers
(FF-46-R003, FF-46-R004). Behind ``PROVIDER_FEATURES=service_openings``.

Ownership note: the barn's existing waitlist is the generic feature module in
``routes/backlog.py`` (``waitlist_entries``, free-text client and horse). This
module is a separate, structured record beside it and does not change it.

**Openings** (R003) belong to one barn and one service: ``board``,
``training``, ``lesson``, ``rehab`` or ``other``, each with its own capacity
and its own interest queue. Who may manage them follows action grants, not a
broad operations role: the barn's admin, owner and managers for every service;
a trainer only for training and lesson openings. Grooms and working students
do not manage openings.

**Interests** record who is interested, the desired dates, an optional link
to a horse and to a rider *in this barn* by id, and their needs in their own
words. Nothing here claims the horse or rider is suitable.

**Offers** (R004) are made to one interest at a time:

* The queue order is priority (high, normal, low), then first come. Offering
  to anyone but the next waiting interest needs a recorded exception reason.
* An offer may carry an explicit deadline; with none, it stays open until
  answered or withdrawn. A passed deadline reads ``expired`` and frees the place.
* Capacity is never double-allocated: an offer is made in one transaction that
  counts the opening's live offers and accepted places and fences the opening
  row, so two staff offering the last place at once cannot both succeed.
* Acceptance runs in the same fenced transaction as offers and rechecks the
  deadline at commit, so an offer that lapses while it is being accepted
  cannot also be given to someone else. A closed opening accepts nothing.
* Acceptance moves the interest to ``accepted_pending_steps`` with the steps
  that remain: the agreement and the payer always, and a guardian unless the
  linked rider and any linked person are recorded adults (the canonical
  ``rider_access.minor_status_for_rider_fields``, where a birthdate wins over
  a typed age). With no rider linked the guardian step stays until someone
  confirms it is not needed: it fails closed. Those steps belong to their own
  workflows; nothing here signs, charges or enrols.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from pymongo import ReturnDocument

from core import provider_features
from core.permissions import can

FEATURE = "service_openings"
OPENINGS = "service_openings"
INTERESTS = "service_opening_interests"
SERVICES = ("board", "training", "lesson", "rehab", "other")
TRAINER_SERVICES = ("training", "lesson")
PRIORITIES = ("high", "normal", "low")
_RANK = {p: i for i, p in enumerate(PRIORITIES)}
MANAGER_ROLES = ("admin", "barn_owner", "barn_manager")


def enabled(env=None) -> bool:
    return provider_features.enabled(FEATURE, env)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def _role(user: Dict[str, Any]) -> str:
    return (user.get("role") or "").strip().lower()


def may_manage(user: Dict[str, Any], service: str) -> bool:
    role = _role(user)
    if role in MANAGER_ROLES and can(user, "barn:manage"):
        return True
    return role == "trainer" and service in TRAINER_SERVICES


def require_manage(user: Dict[str, Any], service: str) -> None:
    if not may_manage(user, service):
        raise HTTPException(403, "Managing this opening needs a barn manager, or a trainer for training and lessons.")


def _barn(user: Dict[str, Any]) -> str:
    from core.tenancy import resolve_barn_id
    barn_id = resolve_barn_id(user)
    if not barn_id:
        raise HTTPException(403, "An active barn is required.")
    return barn_id


def _instant(value: Optional[str], field: str) -> Optional[str]:
    if value in (None, ""):
        return None
    try:
        parsed = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError
        if not 2000 <= parsed.year < 2100:
            raise ValueError
        return _iso(parsed)
    except (ValueError, OverflowError):
        raise HTTPException(422, f"{field} must be an ISO 8601 time with its offset, 2000 to 2099") from None


def _date(value: Optional[str], field: str) -> Optional[str]:
    if value in (None, ""):
        return None
    try:
        parsed = datetime.fromisoformat(str(value).strip()).date()
        if not 2000 <= parsed.year < 2100:
            raise ValueError
        return parsed.isoformat()
    except (ValueError, TypeError):
        raise HTTPException(422, f"{field} must be a date (YYYY-MM-DD), 2000 to 2099") from None


def interest_state(row: Dict[str, Any], now: Optional[datetime] = None) -> str:
    status = row.get("status")
    if status == "offered":
        deadline = (row.get("offer") or {}).get("deadline")
        if deadline and (now or _now()) >= datetime.fromisoformat(deadline):
            return "expired"
    return status


def _holds_place(row: Dict[str, Any], now: datetime) -> bool:
    return interest_state(row, now) in ("offered", "accepted_pending_steps")


async def _opening(db, user: Dict[str, Any], opening_id: str, *, session=None) -> Dict[str, Any]:
    row = await db[OPENINGS].find_one({"id": opening_id, "barn_id": _barn(user)}, {"_id": 0}, session=session)
    if not row:
        raise HTTPException(404, "Opening not found")
    return row


def opening_view(row: Dict[str, Any], interests: List[Dict[str, Any]], now: datetime) -> Dict[str, Any]:
    held = [i for i in interests if _holds_place(i, now)]
    waiting = sorted((i for i in interests if interest_state(i, now) == "waiting"),
                     key=lambda i: (_RANK.get(i.get("priority"), 1), i.get("created_at") or "", i.get("id")))
    return {
        **{k: row.get(k) for k in ("id", "barn_id", "service", "label", "capacity", "starts_on", "status",
                                   "created_at", "created_by")},
        "places_held": len(held), "places_free": max(0, int(row.get("capacity") or 0) - len(held)),
        "queue": [interest_view(i, now) for i in waiting],
        "others": [interest_view(i, now) for i in interests if interest_state(i, now) != "waiting"],
    }


def interest_view(row: Dict[str, Any], now: Optional[datetime] = None) -> Dict[str, Any]:
    out = {k: row.get(k) for k in ("id", "opening_id", "contact_name", "contact_email", "user_id", "horse_id",
                                   "rider_id", "desired_start", "desired_end", "needs", "priority", "offer",
                                   "acceptance", "created_at", "history")}
    out["state"] = interest_state(row, now)
    # How long a live offer has left on this server's clock, so a screen counts it down from the read rather than from
    # its own clock: a device set ahead would read an offer that is still live here as lapsed. None with no deadline.
    deadline = (row.get("offer") or {}).get("deadline") if out["state"] == "offered" else None
    out["offer_seconds_left"] = (
        max(0.0, (datetime.fromisoformat(deadline) - (now or _now())).total_seconds()) if deadline else None)
    return out


async def create_opening(db, user, *, service: str, label: str, capacity: int, starts_on: Optional[str]):
    if service not in SERVICES:
        raise HTTPException(422, f"service must be one of: {', '.join(SERVICES)}")
    require_manage(user, service)
    if not isinstance(capacity, int) or not 1 <= capacity <= 500:
        raise HTTPException(422, "capacity must be 1 to 500")
    ts = _iso(_now())
    row = {"id": f"sopen_{uuid.uuid4().hex[:24]}", "barn_id": _barn(user), "service": service,
           "label": (label or "").strip()[:120] or service.title(), "capacity": capacity,
           "starts_on": _date(starts_on, "starts_on"), "status": "open", "offer_fence": 0,
           "created_at": ts, "created_by": user.get("id")}
    await db[OPENINGS].insert_one(dict(row))
    return row


async def _interests(db, opening_id: str, *, session=None) -> List[Dict[str, Any]]:
    return await db[INTERESTS].find({"opening_id": opening_id}, {"_id": 0}, session=session).to_list(5000)


async def list_openings(db, user) -> List[Dict[str, Any]]:
    rows = await db[OPENINGS].find({"barn_id": _barn(user)}, {"_id": 0}).sort("created_at", -1).to_list(200)
    now = _now()
    out = []
    for row in rows:
        if may_manage(user, row["service"]):
            out.append(opening_view(row, await _interests(db, row["id"]), now))
    return out


async def get_opening(db, user, opening_id: str) -> Dict[str, Any]:
    row = await _opening(db, user, opening_id)
    require_manage(user, row["service"])
    return opening_view(row, await _interests(db, opening_id), _now())


async def add_interest(db, user, opening_id: str, *, contact_name: str, contact_email: Optional[str],
                       user_id: Optional[str], horse_id: Optional[str], rider_id: Optional[str],
                       desired_start: Optional[str], desired_end: Optional[str], needs: Optional[str],
                       priority: str) -> Dict[str, Any]:
    opening = await _opening(db, user, opening_id)
    require_manage(user, opening["service"])
    if opening.get("status") != "open":
        raise HTTPException(409, "This opening is closed.")
    if priority not in PRIORITIES:
        raise HTTPException(422, f"priority must be one of: {', '.join(PRIORITIES)}")
    name = (contact_name or "").strip()
    if not name:
        raise HTTPException(422, "Record who is interested.")
    barn = opening["barn_id"]
    # Canonical links only to records in this barn; never a cross-barn lookup.
    if horse_id and not await db.horses.find_one({"id": horse_id, "barn_id": barn}, {"_id": 1}):
        raise HTTPException(404, "Horse not found in this barn")
    if rider_id and not await db.riders.find_one({"id": rider_id, "barn_id": barn}, {"_id": 1}):
        raise HTTPException(404, "Rider not found in this barn")
    # A deleted account reads as no such person: its interests were cleared, and nothing here says it was deleted.
    if user_id and not await db.users.find_one({"id": user_id, "barn_id": barn, "account_status": {"$ne": "deleted"}},
                                               {"_id": 1}):
        raise HTTPException(404, "Person not found in this barn")
    start, end = _date(desired_start, "desired_start"), _date(desired_end, "desired_end")
    if start and end and end < start:
        raise HTTPException(422, "desired_end must not be before desired_start")
    ts = _iso(_now())
    row = {"id": f"sint_{uuid.uuid4().hex[:24]}", "opening_id": opening_id, "barn_id": barn,
           "contact_name": name[:120], "contact_email": (contact_email or "").strip().lower()[:200] or None,
           "user_id": user_id or None, "horse_id": horse_id, "rider_id": rider_id,
           "desired_start": start, "desired_end": end, "needs": (needs or "").strip()[:2000] or None,
           "priority": priority, "status": "waiting", "offer": None, "acceptance": None, "created_at": ts,
           "history": [{"at": ts, "event": "recorded", "by": user.get("id")}]}
    await db[INTERESTS].insert_one(dict(row))
    return interest_view(row)


# What a deleted person's own interest reads afterwards. The dates, the place in the queue, the offer and its history
# are the barn's record and stay, its own notes and reasons included.
CLEARED = {"contact_name": "Deleted User", "contact_email": None, "needs": None}


def own_interests(uid: str, address: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The interests that are this person's: linked to their account, or linked to nobody and giving their address
    (``address``: a filter on it, or None when the account has none)."""
    linked = {"user_id": uid}
    return {"$or": [linked, {"user_id": {"$in": [None, ""]}, "contact_email": address}]} if address else linked


async def forget_person(db, uid: str, address: Optional[Dict[str, Any]]) -> None:
    """Clear a person whose account is being deleted, whether or not the feature is on. Where an interest is linked to
    someone else and only gives this person's address, only the address goes: the name and needs are the other
    person's."""
    await db[INTERESTS].update_many(own_interests(uid, address), {"$set": CLEARED})
    if address:
        await db[INTERESTS].update_many({"contact_email": address}, {"$set": {"contact_email": None}})


async def make_offer(db, user, opening_id: str, interest_id: str, *, deadline: Optional[str],
                     exception_reason: Optional[str]) -> Dict[str, Any]:
    from core.provider_client_decisions import _transaction
    due = _instant(deadline, "deadline")
    if due and datetime.fromisoformat(due) <= _now():
        raise HTTPException(422, "The deadline must be in the future.")
    reason = (exception_reason or "").strip()[:500] or None

    async def run(session):
        opening = await _opening(db, user, opening_id, session=session)
        require_manage(user, opening["service"])
        if opening.get("status") != "open":
            raise HTTPException(409, "This opening is closed.")
        now = _now()
        interests = await _interests(db, opening_id, session=session)
        target = next((i for i in interests if i["id"] == interest_id), None)
        if not target:
            raise HTTPException(404, "Interest not found")
        if interest_state(target, now) not in ("waiting", "expired"):
            raise HTTPException(409, f"This interest is {interest_state(target, now)}.")
        held = sum(1 for i in interests if _holds_place(i, now))
        if held >= int(opening.get("capacity") or 0):
            raise HTTPException(409, "No place is free: every place is offered or accepted.")
        queue = sorted((i for i in interests if interest_state(i, now) == "waiting"),
                       key=lambda i: (_RANK.get(i.get("priority"), 1), i.get("created_at") or "", i.get("id")))
        out_of_order = not queue or queue[0]["id"] != interest_id
        if out_of_order and not reason:
            raise HTTPException(422, "This is not the next interest in the queue; record why you are offering it.")
        # Writing the opening row inside this snapshot transaction is the fence:
        # a concurrent offer on the same opening hits a write conflict, retries,
        # and then sees this offer when it counts the places.
        fenced = await db[OPENINGS].update_one({"id": opening_id}, {"$inc": {"offer_fence": 1}}, session=session)
        if fenced.matched_count != 1:
            raise HTTPException(409, "This opening changed. Reload it and try again.")
        ts = _iso(now)
        offer = {"offered_at": ts, "offered_by": user.get("id"), "deadline": due,
                 "exception_reason": reason if out_of_order else None}
        result = await db[INTERESTS].update_one(
            {"id": interest_id, "status": target["status"], "offer": target.get("offer")},
            {"$set": {"status": "offered", "offer": offer},
             "$push": {"history": {"at": ts, "event": "offered", "by": user.get("id"),
                                   "exception_reason": offer["exception_reason"], "deadline": due}}},
            session=session)
        if result.matched_count != 1:
            raise HTTPException(409, "This interest changed. Reload it and try again.")
        return await db[INTERESTS].find_one({"id": interest_id}, {"_id": 0}, session=session)

    return interest_view(await _transaction(db, run))


def _recorded_adult(record: Optional[Dict[str, Any]]) -> bool:
    """True only when the record says adult; a birthdate overrides the rest."""
    from core.rider_access import minor_status_for_rider_fields
    if not record:
        return False
    if record.get("birthdate"):
        return minor_status_for_rider_fields(None, record["birthdate"]) == "adult"
    status = str(record.get("minor_status") or "").strip().lower()
    if status:
        return status == "adult"
    return minor_status_for_rider_fields(record.get("age"), None) == "adult"


async def _required_steps(db, row: Dict[str, Any], *, session=None) -> List[str]:
    fields = {"_id": 0, "minor_status": 1, "age": 1, "birthdate": 1}
    rider = await db.riders.find_one({"id": row["rider_id"]}, fields, session=session) if row.get("rider_id") else None
    person = await db.users.find_one({"id": row["user_id"]}, fields, session=session) if row.get("user_id") else None
    adult = _recorded_adult(rider) and (person is None or _recorded_adult(person))
    return ["agreement", "payer"] if adult else ["agreement", "guardian", "payer"]


async def record_answer(db, user, opening_id: str, interest_id: str, *, accepted: bool,
                        note: Optional[str]) -> Dict[str, Any]:
    from core.provider_client_decisions import _transaction

    async def run(session):
        opening = await _opening(db, user, opening_id, session=session)
        require_manage(user, opening["service"])
        if accepted and opening.get("status") != "open":
            raise HTTPException(409, "This opening is closed.")
        row = await db[INTERESTS].find_one({"id": interest_id, "opening_id": opening_id}, {"_id": 0},
                                           session=session)
        if not row:
            raise HTTPException(404, "Interest not found")
        now = _now()
        state = interest_state(row, now)
        if state != "offered":
            raise HTTPException(409, f"This interest is {state}; only a live offer can be answered.")
        ts = _iso(now)
        if accepted:
            update = {"status": "accepted_pending_steps",
                      "acceptance": {"at": ts, "recorded_by": user.get("id"),
                                     "note": (note or "").strip()[:500] or None,
                                     "pending_steps": await _required_steps(db, row, session=session)}}
            event = "accepted"
        else:
            update = {"status": "declined"}
            event = "declined"
        # The same fence as offers: an accept and a new offer on this opening
        # cannot both commit on one place.
        await db[OPENINGS].update_one({"id": opening_id}, {"$inc": {"offer_fence": 1}}, session=session)
        result = await db[INTERESTS].update_one(
            {"id": interest_id, "status": "offered", "offer.offered_at": row["offer"]["offered_at"]},
            {"$set": update, "$push": {"history": {"at": ts, "event": event, "by": user.get("id")}}},
            session=session)
        if result.matched_count != 1:
            raise HTTPException(409, "This interest changed. Reload it and try again.")
        return await db[INTERESTS].find_one({"id": interest_id}, {"_id": 0}, session=session)

    return interest_view(await _transaction(db, run))


async def withdraw_offer(db, user, opening_id: str, interest_id: str, *, reason: Optional[str]) -> Dict[str, Any]:
    from core.provider_client_decisions import _transaction

    async def run(session):
        opening = await _opening(db, user, opening_id, session=session)
        require_manage(user, opening["service"])
        target = {"id": interest_id, "opening_id": opening_id, "status": "offered"}
        row = await db[INTERESTS].find_one(target, {"_id": 0}, session=session)
        if row is None:
            raise HTTPException(409, "There is no live offer to withdraw.")
        now = _now()
        if interest_state(row, now) == "expired":
            raise HTTPException(409, "This offer has expired.")
        event = {"at": _iso(now), "event": "offer_withdrawn", "by": user.get("id"),
                 "reason": (reason or "").strip()[:500] or None}
        return await db[INTERESTS].find_one_and_update(
            target, {"$set": {"status": "waiting", "offer": None}, "$push": {"history": event}},
            projection={"_id": 0}, return_document=ReturnDocument.AFTER, session=session)

    return interest_view(await _transaction(db, run))


async def close_opening(db, user, opening_id: str) -> Dict[str, Any]:
    opening = await _opening(db, user, opening_id)
    require_manage(user, opening["service"])
    await db[OPENINGS].update_one({"id": opening_id}, {"$set": {"status": "closed", "closed_at": _iso(_now()),
                                                                "closed_by": user.get("id")}})
    return await get_opening(db, user, opening_id)
