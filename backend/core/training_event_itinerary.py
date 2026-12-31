"""Group and personal itineraries (FF-17-R007), behind ``TRAINING_FEATURES=events``.

**Group itinerary**, for everyone who can see the event: its dates, place,
divisions, the duty sections in use, and the trips' labels, directions and
planned times. It holds no horse, rider, note, approval or private detail;
names appear only for entered adult riders when staff release the roster.

**Personal itinerary**, for each family: their own riders' entries, states
and ride times; their own horses' places on trips and stalls; their duties;
their documents as accepted or outstanding; and the guardian review of their
own requests. Other families' approvals are never included. It is computed
from the current riders the person may act for on every read, so a removed
relationship removes it.

Each person's itinerary carries a version. Acknowledging a version records
that they read it; if it changes later, the view says so.

Location sharing is optional and separate: a person may consent and later
withdraw; attendance never depends on it, and EquineSync does not collect a
location yet. A consent counts only while the event is live (not cancelled,
not past its last day in the barn's zone) and the person has an entered or
waitlisted rider they decide for: themselves as an adult rider, or a ward as a
verified guardian who is a current adult. A minor never consents for
themselves. A guardian goes on deciding for a ward who is 18 until the rider has
taken over the billing (core.rider_billing). Any future location code must read the
derived ``location_sharing.consented``, never the stored field. Before any
location is collected, a retention rule must be set. Nothing here sends a
notice.

Trip labels and duty section titles are free text shown in the group view:
staff should not type a horse's or a person's name into them.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set

from fastapi import HTTPException

ACKS = "training_event_itinerary_acks"
LOCATION = "training_event_location_consents"
LOCATION_NOTE = "Optional. Attendance never depends on it. EquineSync does not collect your location yet."


def _te():
    from core import training_events as te
    return te


async def _group(db, user, event, entries):
    from core import training_event_duties as duties
    from core import training_event_logistics as logistics
    te = _te()
    trips = await db[logistics.TRIPS].find({"event_id": event["id"], "barn_id": event["barn_id"]}, {"_id": 0}
                                           ).sort([("created_at", 1), ("id", 1)]).to_list(200)
    duty = await db[duties.DUTIES].find_one({"event_id": event["id"], "barn_id": event["barn_id"]}, {"_id": 0}) or duties.default_record(event)
    group = {
        "event": {k: event.get(k) for k in ("id", "title", "kind", "status", "start_date", "end_date", "location")},
        "divisions": [d["name"] for d in event.get("divisions") or []],
        "duty_sections": [s["title"] for s in duty["sections"] if s["enabled"]],
        "attendance_rule": duty["attendance_rule"],
        "trips": [{"label": t["label"], "direction": t["direction"], "planned_departure_at": t.get("planned_departure_at"),
                   "planned_arrival_at": t.get("planned_arrival_at"), "cancelled": bool(t.get("cancelled"))} for t in trips],
        "roster": None,
    }
    if event.get("roster_visibility") == te.NAMES_RELEASED:
        entered = [e for e in entries if e["state"] == te.ENTERED]
        adults = await te._adult_rider_ids(db, user, {e["rider_id"] for e in entered})
        shown = [e for e in entered if e["rider_id"] in adults]
        names = await te._subject_names(db, user, shown)
        divisions = {d["id"]: d["name"] for d in event.get("divisions") or []}
        group["roster"] = sorted(({"rider_name": names["riders"].get(e["rider_id"]), "division": divisions.get(e["division_id"])}
                                  for e in shown), key=lambda r: (str(r["division"]), str(r["rider_name"])))
    return group, trips, duty


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


async def _live(db, event) -> bool:
    """Not cancelled and not past its last day, in the barn's own zone."""
    from core import barn_clock
    if event["status"] == _te().CANCELLED:
        return False
    last = event.get("end_date") or event.get("start_date")
    if not last:
        return True
    today = _utcnow().astimezone(await barn_clock.barn_zone(db, event["barn_id"])).date().isoformat()
    return str(last)[:10] >= today


async def _can_consent(db, user, event, mine) -> bool:
    """A live event and a placed rider this person decides for: themselves as an adult, or a ward as an adult guardian. A
    guardian goes on deciding for a ward who is 18 until the rider has taken over the billing (core.rider_billing)."""
    from core import billing_age, rider_billing
    from core.minor_safety import load_verified_guardian_linked_students
    te = _te()
    placed = sorted({e["rider_id"] for e in mine if e["state"] in (te.ENTERED, te.WAITLISTED)})
    if not placed or not await _live(db, event):
        return False
    uid = str(user.get("id") or "")
    own_students = {str(user["student_profile_id"])} if user.get("student_profile_id") else set()
    own_students |= {str(s["id"]) for s in await db.student_profiles.find(
        {"barn_id": event["barn_id"], "linked_user_id": uid}, {"_id": 0, "id": 1}).to_list(50) if s.get("id")}
    riders = await db.riders.find({"barn_id": event["barn_id"], "id": {"$in": placed}},
                                  {"_id": 0, "id": 1, "account_user_id": 1, "student_profile_id": 1}).to_list(len(placed))
    adults = await te._adult_rider_ids(db, user, set(placed))
    # An adult rider decides for themselves.
    if any(r["id"] in adults and (r.get("account_user_id") == uid or str(r.get("student_profile_id") or "") in own_students)
           for r in riders):
        return True
    # A minor never decides alone: only a verified guardian who is a current adult, never the minor's own account.
    students = {str(item["student"]["id"]): item["student"] for item in await load_verified_guardian_linked_students(
        db, barn_id=event["barn_id"], guardian_user_id=uid) if (item.get("student") or {}).get("id")}
    wards = set(students) - own_students
    decides = False
    for r in riders:
        sid = str(r.get("student_profile_id") or "")
        if sid in wards and (r["id"] not in adults
                             or await rider_billing.guardian_keeps(db, event["barn_id"], students[sid], uid)):
            decides = True
            break
    return decides and await billing_age.eligible(db, user)


async def _personal(db, user, event, entries, trips, duty, own: Set[str]) -> Dict[str, Any]:
    from core import training_event_documents as tdocs
    from core import training_event_logistics as logistics
    te = _te()
    mine = await te.as_now(db, user, event["id"], [e for e in entries if e["rider_id"] in own])
    names = await te._subject_names(db, user, mine)
    horses = {e["horse_id"] for e in mine if e.get("horse_id")}
    divisions = {d["id"]: d["name"] for d in event.get("divisions") or []}
    stabling = await db[logistics.STABLING].find({"event_id": event["id"], "barn_id": event["barn_id"],
                                                  "horse_id": {"$in": sorted(horses)}}, {"_id": 0}).sort("horse_id", 1).to_list(100)
    readiness = await tdocs.readiness_view(db, event, mine, user, staff=False)
    entry_rows = []
    for entry in mine:
        review = entry.get("guardian_review") or {}
        entry_rows.append({
            "entry_id": entry["id"],
            "rider_name": names["riders"].get(entry["rider_id"]),
            "horse_name": names["horses"].get(entry.get("horse_id")) if entry.get("horse_id") else None,
            "division": divisions.get(entry["division_id"]), "state": entry["state"],
            "ride_time": {k: (entry.get("ride_time") or {}).get(k) for k in ("at", "ring", "source_version")} if entry.get("ride_time") else None,
            # Only this family's own request: who decided and what, never another family's.
            "guardian_review": "drafted_by_guardian" if review.get("drafted") else review.get("decision"),
        })
    my_trips = []
    for trip in trips:
        seats = [row for row in trip.get("load") or [] if row["horse_id"] in horses]
        if seats:
            my_trips.append({"label": trip["label"], "direction": trip["direction"], "planned_departure_at": trip.get("planned_departure_at"),
                             "planned_arrival_at": trip.get("planned_arrival_at"), "cancelled": bool(trip.get("cancelled")),
                             "my_horses": [{"horse_name": names["horses"].get(row["horse_id"]), "order": row["order"]} for row in seats]})
    my_duties = [{"section": s["title"], "label": item["label"], "status": item["status"]}
                 for s in duty["sections"] if s["enabled"] for item in s["items"]
                 if (item.get("assignee") or {}).get("rider_id") in own]
    return {
        "entries": entry_rows,
        "trips": my_trips,
        "stabling": [{"horse_name": names["horses"].get(row["horse_id"]), "stall": row.get("stall"), "nights": row.get("nights")} for row in stabling],
        "duties": my_duties,
        # The family's own requirements by key and state, so a swapped requirement changes the version.
        "documents": readiness,
    }


async def itinerary_view(db, user, event_id: str) -> Dict[str, Any]:
    te = _te()
    await te.require_family_read(db, user)
    event = await te._event(db, user, te._id(event_id, "event_id"))
    staff = te.is_staff(user)
    if event["status"] == te.DRAFT and not staff:
        raise HTTPException(404, "Event not found")
    entries = await db[te.ENTRIES].find({"event_id": event["id"], "barn_id": event["barn_id"], "active": True}, {"_id": 0}
                                        ).sort("id", 1).to_list(5000)
    group, trips, duty = await _group(db, user, event, entries)
    own = set() if staff else await te._own_rider_ids(db, user)
    personal = None if staff else await _personal(db, user, event, entries, trips, duty, own)
    version = te._digest([group, personal])
    ack = await db[ACKS].find_one({"event_id": event["id"], "user_id": user.get("id")}, {"_id": 0})
    consent = await db[LOCATION].find_one({"event_id": event["id"], "user_id": user.get("id")}, {"_id": 0})
    participating = (not staff) and await _can_consent(db, user, event, [e for e in entries if e["rider_id"] in own])
    return {"group": group, "personal": personal, "itinerary_version": version,
            "acknowledged_version": (ack or {}).get("version"),
            "changed_since_acknowledged": bool(ack) and ack.get("version") != version,
            # A stored consent counts only while the person may consent for a placed rider in a live event.
            "location_sharing": {"consented": bool(consent and consent.get("consented")) and participating, "note": LOCATION_NOTE,
                                 "can_consent": participating, "history": (consent or {}).get("history", [])[-5:]}}


async def _ensure_indexes(db) -> None:
    await db[ACKS].create_index([("event_id", 1), ("user_id", 1)], unique=True, name="itinerary_acks_one_per_person")
    await db[LOCATION].create_index([("event_id", 1), ("user_id", 1)], unique=True, name="location_consents_one_per_person")


async def acknowledge(db, user, event_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """Record that this person read this exact version of their itinerary."""
    te = _te()
    view = await itinerary_view(db, user, event_id)
    version = body.get("version")
    if version != view["itinerary_version"]:
        raise te._changed("itinerary_changed", "Your itinerary changed since you opened it. Read it again.", view)
    await _ensure_indexes(db)
    view_barn = (await te._event(db, user, view["group"]["event"]["id"]))["barn_id"]
    from pymongo.errors import DuplicateKeyError
    try:
        await db[ACKS].update_one({"event_id": view["group"]["event"]["id"], "user_id": user.get("id")},
                                  {"$set": {"version": version, "at": te._now(), "barn_id": view_barn}}, upsert=True)
    except DuplicateKeyError:  # a concurrent first acknowledgement: retry as an update
        await db[ACKS].update_one({"event_id": view["group"]["event"]["id"], "user_id": user.get("id")},
                                  {"$set": {"version": version, "at": te._now()}})
    return await itinerary_view(db, user, event_id)


async def set_location_consent(db, user, event_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    te = _te()
    consented = body.get("consented")
    if type(consented) is not bool:
        raise HTTPException(422, "consented must be true or false.")
    view = await itinerary_view(db, user, event_id)
    if consented and not view["location_sharing"]["can_consent"]:
        raise te._changed("not_participating", "Location sharing is offered only for an entered or waitlisted rider in a live event, "
                                              "and a minor's guardian decides it.")
    now = te._now()
    await _ensure_indexes(db)
    view_barn = (await te._event(db, user, view["group"]["event"]["id"]))["barn_id"]
    from pymongo.errors import DuplicateKeyError
    change = {"$set": {"consented": consented, "updated_at": now, "barn_id": view_barn},
              "$push": {"history": {"$each": [{"consented": consented, "at": now}], "$slice": -20}}}
    try:
        await db[LOCATION].update_one({"event_id": view["group"]["event"]["id"], "user_id": user.get("id")}, change, upsert=True)
    except DuplicateKeyError:
        await db[LOCATION].update_one({"event_id": view["group"]["event"]["id"], "user_id": user.get("id")}, change)
    return await itinerary_view(db, user, event_id)
