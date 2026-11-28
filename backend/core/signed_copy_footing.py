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
  whoever put the rider on the list, an approved request names the approver. And what was done to it since:
  each substitution that changed the rider or the trainer (the rule gives the lesson to the substitute, so a
  substitution can be what made the ground), from the lesson's own lesson.substituted events, and a line saying
  that not every substitution is on record where those events do not lead to what the lesson is now (the row says
  that); every change of its time (a lesson
  that took place can be moved into the future); the last completion undone. An id the lesson already uses is not a
  change (the Lessons screen sends the booked rider and horse unless another is picked), and a substitution that
  brings back the booked rider or trainer says so;
* a standing place: the opening's weekday and time, held from, who made the place, and each edit of the opening
  since the place was made, from the opening's request log (clearing or moving its last date can make a place in an
  opening that had run out count again). Making or ending a place also moves the opening's updated_by; that is not
  an edit and is not shown;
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

import logging
from typing import Any, Dict, Iterable, List, Optional

logger = logging.getLogger(__name__)

LIMIT = 5                                                            # of each kind of ground, per trainer
MOVES = 20                                                           # changes of time shown per lesson
OPENING_EDITS = 10                                                   # edits of an opening shown per place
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


def _moves(lesson: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Every change of this lesson's time, in order, as its reschedule history keeps them."""
    history = lesson.get("reschedule_history")
    return [entry for entry in history if isinstance(entry, dict)] if isinstance(history, list) else []


def _booked_trainer(lesson: Dict[str, Any]) -> Any:
    return lesson.get("trainer_id") or lesson.get("trainer_user_id")


def _substitute(lesson: Dict[str, Any], subject: str) -> bool:
    """Whether the lesson now has a substitute rider or trainer: an id other than the one it was booked with. The
    screen sends the booked rider unless another is picked; the app reads that as no substitute (core/lesson_outcome,
    core/lesson_move_requests)."""
    booked = lesson.get("rider_id") if subject == "rider" else _booked_trainer(lesson)
    return lesson.get(f"substitute_{subject}_id") not in (None, "", booked)


def _opening_edits(opening: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Each edit of the opening, in order, as its request log keeps them (the last 50; core/training_events)."""
    log = opening.get("request_log")
    return [entry for entry in log if isinstance(entry, dict) and entry.get("op") == "change_opening"] \
        if isinstance(log, list) else []


async def _index_substitutions(db) -> None:
    """The substitution events are read by lesson. An index on those keys is made only if none exists under any name
    (core/lifespan's own rule: MongoDB refuses a second index on the same keys under another name). One that exists is
    left as it is, whatever its options; a partial, sparse or hidden one may not serve this read. If the index cannot
    be made, the error's type and code are logged (never its message, which can name the database) and the read goes
    on without it."""
    try:
        from core.lifespan import _ensure_index_on_keys
        await _ensure_index_on_keys(db.lesson_training_events, [("record_id", 1), ("event_type", 1), ("created_at", 1)])
    except Exception as exc:  # noqa: BLE001 - an index is for speed; the panel answers without it
        code = getattr(exc, "code", None)
        logger.warning("signed_copy_footing: the substitution events index was not made: %s%s", type(exc).__name__,
                       f" (code {code})" if code is not None else "")


async def _substitutions(db, lesson: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The lesson's lesson.substituted events, in the order they were made: who sent each, and the ids sent. Read by
    lesson id, which no other record shares (a new uuid for every lesson)."""
    return await db.lesson_training_events.find(
        {"collection": "lessons", "record_id": lesson.get("id"), "event_type": "lesson.substituted"},
        {"_id": 0, "metadata": 1, "created_at": 1, "created_by_user_id": 1, "id": 1}).sort(
        [("created_at", 1), ("id", 1)]).to_list(100)


def _ids(fact: Dict[str, Any]) -> List[Any]:
    """The user ids one of the rule's records names as a maker, or as who changed it since."""
    from core import child_rider_trainers as rule
    record, tie = fact["record"], fact["tie"]
    found = [(tie.get("rider") or {}).get("created_by")] if tie["kind"] == rule.BY_RIDER_RECORD else []
    if fact["kind"] == rule.AGREEMENT:
        return found + [fact["version"].get("reviewed_by"), fact["version"].get("accepted_by")]
    if fact["kind"] == rule.LESSON:
        found += [record.get("substituted_by_user_id"), record.get("reopened_by_user_id")]
        found += [event.get("created_by_user_id") for event in fact.get("substitutions") or []]
        found += [move.get("by_user_id") for move in _moves(record)]
    if fact["kind"] == rule.PLACE:
        found += [edit.get("by_user_id") for edit in _opening_edits(fact["opening"])]
    return found + [record.get("created_by_user_id")]


def _changes(people: Dict[str, Dict[str, Any]], lesson: Dict[str, Any],
             substitutions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """What was done to a lesson since it was made, where it is on record with who did it."""
    found: List[Dict[str, Any]] = []
    # Each substitution that changed the rider or the trainer, replayed from the booked ones: an id the lesson
    # already uses is not a change; one that brings back the booked rider or trainer is said to.
    booked_rider, booked_trainer = lesson.get("rider_id"), _booked_trainer(lesson)
    rider, trainer = booked_rider, booked_trainer
    for event in substitutions:
        sent = event.get("metadata") if isinstance(event.get("metadata"), dict) else {}
        new_rider, new_trainer = sent.get("substitute_rider_id"), sent.get("substitute_trainer_id")
        changed_rider = isinstance(new_rider, str) and bool(new_rider) and new_rider != rider
        changed_trainer = isinstance(new_trainer, str) and bool(new_trainer) and new_trainer != trainer
        rider, trainer = (new_rider if changed_rider else rider), (new_trainer if changed_trainer else trainer)
        if changed_rider or changed_trainer:
            found.append({"kind": "substituted",
                          "rider": ("restored" if new_rider == booked_rider else "substituted") if changed_rider else None,
                          "trainer": (("restored" if new_trainer == booked_trainer else "substituted")
                                      if changed_trainer else None),
                          **_who(people, event.get("created_by_user_id"), event.get("created_at"))})
    # The row is what the lesson is now. Where the events do not lead to it, a substitution is missing from the record
    # (its event is written after the change commits): say so, what the lesson now has, and who made the last one.
    now = (lesson.get("substitute_rider_id") or booked_rider, lesson.get("substitute_trainer_id") or booked_trainer)
    if (rider, trainer) != now:
        found.append({"kind": "substitutions_incomplete",
                      "rider": "substituted" if _substitute(lesson, "rider") else None,
                      "trainer": "substituted" if _substitute(lesson, "trainer") else None,
                      **_who(people, lesson.get("substituted_by_user_id"), lesson.get("substituted_at"))})
    moves = _moves(lesson)
    if len(moves) > MOVES:
        found.append({"kind": "earlier_moves", "count": len(moves) - MOVES})
    for move in moves[-MOVES:]:
        found.append({"kind": "moved", "from": move.get("from"), "to": move.get("to"),
                      **_who(people, move.get("by_user_id"), move.get("at"))})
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
        kept = record.get("substitute_rider_name") if _substitute(record, "rider") else record.get("rider_name")
        rider = (fact["tie"].get("rider") or {}).get("full_name") or kept or None
        made = {"how": await _how(db, barn_id, record),
                **_who(people, record.get("created_by_user_id"), record.get("created_at"))}
        return {"kind": rule.LESSON, "starts_at": record.get("start_time"), "rider_name": rider, "made": made,
                "changed": _changes(people, record, fact.get("substitutions") or []), "tie": tie}
    if fact["kind"] == rule.PLACE:
        opening = fact["opening"]
        made = {"how": PLACED, **_who(people, record.get("created_by_user_id"), record.get("created_at"))}
        # Edits since the place was made: one before cannot have touched it (the place was made inside the opening's
        # dates as they then stood). Without a date on the place, every edit is shown.
        since = record.get("created_at")
        edits = [edit for edit in _opening_edits(opening)
                 if not (isinstance(since, str) and isinstance(edit.get("at"), str) and edit["at"] < since)]
        changed = ([{"kind": "earlier_opening_edits", "count": len(edits) - OPENING_EDITS}]
                   if len(edits) > OPENING_EDITS else [])
        changed += [{"kind": "opening_edited", **_who(people, edit.get("by_user_id"), edit.get("at"))}
                    for edit in edits[-OPENING_EDITS:]]
        return {"kind": rule.PLACE, "weekday": opening.get("weekday"), "start": opening.get("start"),
                "held_from": record.get("starts_on"), "made": made, "changed": changed, "tie": tie}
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
    shown = []                                                       # (trainer id, facts shown, kinds with more)
    for row in found:
        facts, more = [], []
        for kind in (rule.LESSON, rule.PLACE, rule.AGREEMENT):
            of_kind = [fact for fact in row["facts"] if fact["kind"] == kind]
            if len(of_kind) > LIMIT:
                more.append(kind)
            facts += of_kind[:LIMIT]
        shown.append((row["trainer_id"], facts, more))
    lessons_shown = [fact for _, facts, _ in shown for fact in facts if fact["kind"] == rule.LESSON]
    if lessons_shown:
        await _index_substitutions(db)
    for fact in lessons_shown:
        fact["substitutions"] = await _substitutions(db, fact["record"])
    people = await _people(db, barn_id, [trainer_id for trainer_id, _, _ in shown]
                           + [uid for _, facts, _ in shown for fact in facts for uid in _ids(fact)])
    trainers = []
    for trainer_id, facts, more in shown:
        grounds = [await _ground(db, barn_id, people, fact) for fact in facts]
        who = people.get(trainer_id) or {"name": None, "here": True}
        trainers.append({"name": who["name"], "here": who["here"], "grounds": grounds, "more": more})
    trainers.sort(key=lambda trainer: (trainer["name"] or "").lower())
    return {"applies": True, "limit": LIMIT, "trainers": trainers}
