"""Which trainers can open a child rider's signed agreement, and on what footing: for the management of the request's
barn (#1747), behind COMMS_FEATURES=docusign_signed_copies + signature_webhook_gate, the switch of the rule it
explains. There is no switch of its own, so signed copies are never on with this off (lead, 28 Nov 2026).

Founder SC-3t (saved 2026-11-28T12:01:27Z): "SC-3t yes: it counts as approved". The option's text: "Each lesson and
place is recorded with who made it, so it can be checked afterwards. Nothing stops it at the time". A trainer can make
a lesson, a standing place and a rider record alone, and each of those can be what lets that trainer open a child's
signed agreement (core/child_rider_trainers). This is where the barn's management checks it afterwards. Lead, 28 Nov
2026: "for each ground a trainer qualifies on, management should see three things: the ground (lesson, standing place
or billing agreement), who made it, and who made the rider record or lesson field that ties it to this child."

**One rule.** Nothing here decides who qualifies. ``child_rider_trainers.footing`` hands back, for each current
trainer of the barn, the records its own grounds rest on; this module only says what those records keep:

* a lesson: when it starts, who rides, who made it (``created_by_user_id``, kept since #1745) and how. How follows the
  record and says no more than it does: an import names the importer, a place filled from the waiting list names
  whoever put the rider on the list, an approved request names the approver. And what was done to it since, where
  the row keeps it: a substitution (the rule gives the lesson to the substitute rider and trainer, so a substitution
  can be what made the ground), a change of time (a lesson that took place can be moved into the future), a
  completion undone;
* a standing place: the opening's weekday and time, held from, and who made the place;
* a training agreement: in force from and until, who proposed it, who accepted it. No money and none of its terms;
* the tie: the rider record (who added it, and when), or the lesson itself, or the agreement naming the child.

Where a record keeps no maker (a lesson made before makers were kept, an imported rider record) the answer says
``recorded: False``. It never guesses from the trainer field.

Names are read from the user rows by id. Someone who has left the barn is still named, with ``here: False``; an
account that no longer exists has no name. No user id is returned.

Only the management of the request's barn reads it (``signed_copy_readers.manages``: the same test the reader rule
makes). Everyone else, and the switch being off, get ``NotFound``: the one 404 that names nothing.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

LIMIT = 5                                                            # of each kind of ground, per trainer
NOT_KEPT, ADULT, LEASE = "not_kept", "adult", "lease"                # why the child's grounds do not decide it
BOOKED, APPROVED_REQUEST, WAITING_LIST, CALENDAR_IMPORT, PLACED = (
    "booked", "approved_request", "waiting_list", "calendar_import", "placed")


async def _people(db, barn_id: str, ids: Iterable[Any]) -> Dict[str, Dict[str, Any]]:
    """{user id: {"name", "here"}} for the people these records name: the name on the user row (None when the account
    is gone), and whether they are a current member of this barn now."""
    from core import barn_members
    wanted = sorted({uid for uid in ids if isinstance(uid, str) and uid})
    if not wanted:
        return {}
    rows = await db.users.find({"id": {"$in": wanted}}, {"_id": 0, "id": 1, "full_name": 1, "name": 1}).to_list(len(wanted))
    names = {row["id"]: str(row.get("full_name") or "").strip() or str(row.get("name") or "").strip() for row in rows}
    here = await barn_members.members(db, barn_id, barn_members.ANY_ROLE, only=wanted)
    return {uid: {"name": names.get(uid) or None, "here": uid in here} for uid in wanted}


def _who(people: Dict[str, Dict[str, Any]], user_id: Any, at: Any) -> Dict[str, Any]:
    """Who did it and when, as the record keeps them. No maker on the record is ``recorded: False``, never a guess."""
    recorded = isinstance(user_id, str) and bool(user_id)
    return {"by": people.get(user_id) if recorded else None, "at": at if isinstance(at, str) and at else None,
            "recorded": recorded}


async def _how(db, barn_id: str, lesson: Dict[str, Any]) -> str:
    """How this lesson was made, from what its own row and the booking requests keep. An approved booking request
    holds the id of the lesson it booked; an approved move holds an id of its own that names no lesson
    (lesson_move_requests.settled_lesson_id), so it is never found here."""
    from core import lesson_booking_requests as requests
    if lesson.get("imported_from") == "calendar":
        return CALENDAR_IMPORT
    if lesson.get("group_waitlist_entry_id"):
        return WAITING_LIST
    approved = await db[requests.REQUESTS].find_one(
        {"barn_id": barn_id, "lesson_id": lesson.get("id"), "status": requests.APPROVED}, {"_id": 0, "id": 1})
    return APPROVED_REQUEST if approved else BOOKED


def _last_move(lesson: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The last change of this lesson's time, as its reschedule history keeps it."""
    history = lesson.get("reschedule_history")
    last = history[-1] if isinstance(history, list) and history else None
    return last if isinstance(last, dict) else None


def _ids(fact: Dict[str, Any]) -> List[Any]:
    """The user ids one of the rule's records names as a maker, or as who changed it since."""
    from core import child_rider_trainers as rule
    record, tie = fact["record"], fact["tie"]
    found = [(tie.get("rider") or {}).get("created_by")] if tie["kind"] == rule.BY_RIDER_RECORD else []
    if fact["kind"] == rule.AGREEMENT:
        return found + [fact["version"].get("reviewed_by"), fact["version"].get("accepted_by")]
    if fact["kind"] == rule.LESSON:
        found += [record.get("substituted_by_user_id"), (_last_move(record) or {}).get("by_user_id"),
                  record.get("reopened_by_user_id")]
    return found + [record.get("created_by_user_id")]


def _changes(people: Dict[str, Dict[str, Any]], lesson: Dict[str, Any]) -> List[Dict[str, Any]]:
    """What was done to a lesson since it was made, where its row keeps who did it."""
    found: List[Dict[str, Any]] = []
    rider, trainer = bool(lesson.get("substitute_rider_id")), bool(lesson.get("substitute_trainer_id"))
    if rider or trainer:                                             # the row keeps the last substitution only
        found.append({"kind": "substituted", "rider": rider, "trainer": trainer,
                      **_who(people, lesson.get("substituted_by_user_id"), lesson.get("substituted_at"))})
    moved = _last_move(lesson)
    if moved is not None:
        found.append({"kind": "moved", "times": len(lesson["reschedule_history"]),
                      **_who(people, moved.get("by_user_id"), moved.get("at"))})
    if lesson.get("reopened_by_user_id") or lesson.get("reopened_at"):
        found.append({"kind": "reopened", **_who(people, lesson.get("reopened_by_user_id"), lesson.get("reopened_at"))})
    return found


def _tie(people: Dict[str, Dict[str, Any]], tie: Dict[str, Any]) -> Dict[str, Any]:
    from core import child_rider_trainers as rule
    if tie["kind"] != rule.BY_RIDER_RECORD:
        return {"kind": tie["kind"]}                                 # the lesson itself, or the agreement, names the child
    rider = tie.get("rider") or {}
    return {"kind": rule.BY_RIDER_RECORD, "rider_name": rider.get("full_name") or None,
            **_who(people, rider.get("created_by"), rider.get("created_at"))}


async def _ground(db, barn_id: str, people: Dict[str, Dict[str, Any]], fact: Dict[str, Any]) -> Dict[str, Any]:
    from core import child_rider_trainers as rule
    record, tie = fact["record"], _tie(people, fact["tie"])
    if fact["kind"] == rule.LESSON:
        # Who rides: the tying rider record's name; else the name the row keeps for the rider it now has (with a
        # substitute, the substitute's, never the rider it was booked for).
        kept = record.get("substitute_rider_name") if record.get("substitute_rider_id") else record.get("rider_name")
        rider = (fact["tie"].get("rider") or {}).get("full_name") or kept or None
        made = {"how": await _how(db, barn_id, record),
                **_who(people, record.get("created_by_user_id"), record.get("created_at"))}
        return {"kind": rule.LESSON, "starts_at": record.get("start_time"), "rider_name": rider, "made": made,
                "changed": _changes(people, record), "tie": tie}
    if fact["kind"] == rule.PLACE:
        opening = fact["opening"]
        made = {"how": PLACED, **_who(people, record.get("created_by_user_id"), record.get("created_at"))}
        return {"kind": rule.PLACE, "weekday": opening.get("weekday"), "start": opening.get("start"),
                "held_from": record.get("starts_on"), "made": made, "tie": tie}
    version = fact["version"]                                        # dates and people only: no money, none of its terms
    return {"kind": rule.AGREEMENT, "in_force_from": version.get("effective_from"),
            "in_force_until": version.get("effective_through") or None,
            "proposed": _who(people, version.get("reviewed_by"), version.get("reviewed_at")),
            "accepted": _who(people, version.get("accepted_by"), version.get("responded_at")), "tie": tie}


async def panel(db, *, request: Optional[Dict[str, Any]], user: Dict[str, Any]) -> Dict[str, Any]:
    """What the Documents page shows the barn's management under a child's kept agreement: each trainer who can open
    it now and what each rests on. Raises signed_copy_readers.NotFound for anyone else and while the switch is off."""
    from core import child_rider_trainers as rule
    from core import docusign_signed_copies as copies
    from core import guardian_envelopes, signed_copy_readers
    if not request or not copies.enabled() or not signed_copy_readers.manages(user, request):
        raise signed_copy_readers.NotFound()
    # The order own_trainer decides in: a kept copy; a minor's (a guardian's copy counts); one that names no horse.
    copy = await signed_copy_readers.kept_copy(db, request)
    if not copy:
        return {"applies": False, "why": NOT_KEPT}
    if not copy.get(guardian_envelopes.PARENT_FIELD):
        return {"applies": False, "why": ADULT}
    if request.get("horse_id"):
        return {"applies": False, "why": LEASE}
    barn_id = request.get("barn_id")
    found = await rule.footing(db, barn_id=barn_id, student_profile_id=request.get("subject_student_profile_id"),
                               limit=LIMIT)
    people = await _people(db, barn_id, [row["trainer_id"] for row in found]
                           + [uid for row in found for fact in row["facts"] for uid in _ids(fact)])
    trainers = []
    for row in found:
        grounds: List[Dict[str, Any]] = []
        more: List[str] = []
        for kind in (rule.LESSON, rule.PLACE, rule.AGREEMENT):
            facts = [fact for fact in row["facts"] if fact["kind"] == kind]
            if len(facts) > LIMIT:
                more.append(kind)
            grounds += [await _ground(db, barn_id, people, fact) for fact in facts[:LIMIT]]
        who = people.get(row["trainer_id"]) or {"name": None, "here": True}
        trainers.append({"name": who["name"], "here": who["here"], "grounds": grounds, "more": more})
    trainers.sort(key=lambda trainer: (trainer["name"] or "").lower())
    return {"applies": True, "limit": LIMIT, "trainers": trainers}
