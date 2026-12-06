"""Which trainer is a child rider's own trainer, for opening the child's signed agreement that is not a lease
(FF-30-R006), behind COMMS_FEATURES=docusign_signed_copies + signature_webhook_gate like the rest of the reader rule.

Founder SC-3 (first read 2026-11-27T22:41:48Z): "C, lesson on record" (the option: "Only a trainer who has a lesson or
enrolment on record for that child."). SC-3r (first read 2026-11-27T22:44:54Z): "SC-3r: A" (the option: "no, only a
current enrolment or a lesson still to come"). SC-3s (27 Nov 2026): "Yes, it counts" (a stored training agreement in
force between a trainer and a family that names the child).

A trainer who is a current member of the barn qualifies on any one of these grounds (the lead's rulings, 27 and 28 Nov
2026). Each is read again at every open, from the module that owns the fact; nothing is kept:

* **a lesson still to come** with that child as its rider, live by core/rider_profile's own rule (not cancelled, not a
  late cancel in either of its stored forms, not completed), where this trainer is the one who takes it
  (core/schedule_participant_availability.effective_participants: a substitute, else the lesson's trainer);
* **a standing place that has not ended**: the child's rider record holds a lesson_standing_commitments row in an
  opening whose trainer is this trainer, by core/lesson_openings._holding (its end date is empty, or today or later),
  in an opening that still runs (the opening's own last date is empty, or today or later);
* **a trainer billing agreement version in force** that names the child, by core/trainer_billing_authority
  (``version_at`` and ``subject``), on an agreement that is still active, accepted by its own payer.

A lesson that has taken place, a cancelled lesson, an ended place, a package purchase and a group opening's eligible
list give no ground. Nor does a client link to the child's parent or guardian.

**The tie to the child is a stored id, never a name.** The agreement names a student profile
(``subject_student_profile_id``). A rider record is the child's when its own ``student_profile_id`` is that id
(barn management can set it when adding the rider or through the rider profile link editor). A lesson may also carry its own
``student_profile_id``. If a lesson's and its rider record's ids are both set and differ, there is no tie. A rider
record without the id gives no trainer a ground through it. And the id ties only while a student profile with that
id exists in the agreement's barn and has not ended. Both routes check a new tie against the current profiles in the barn.

``FINDERS`` is the whole list: a further ground is one more entry, with its yes or no beside it in ``GROUNDS``.
``qualifies`` is ``first_record``'s yes or no, so the reader rule and the panel ask the one list (#1747 PR 2).

**Each ground hands back the records it rests on** (#1747). ``lessons_to_come``, ``standing_places`` and
``agreements_in_force`` return those records, each with what ties it to the child; the yes or no of a ground is
"is there one". ``footing`` gives the same records for every current trainer of the barn, for the management
panel (core/signed_copy_footing). So what the panel shows is what the rule opens: no condition is written twice.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

LESSON, PLACE, AGREEMENT = "lesson", "standing_place", "agreement"            # the kinds of ground
BY_RIDER_RECORD, BY_LESSON, BY_AGREEMENT = "rider_record", "lesson", "agreement"   # what ties one to the child


async def profile_stands(db, barn_id: str, student_profile_id: str) -> bool:
    """The agreement's student profile exists in the agreement's barn and has not ended. Without it no id ties."""
    from core import rider_access
    profile = await db.student_profiles.find_one({"id": student_profile_id, "barn_id": barn_id}, {"_id": 0})
    return bool(profile) and rider_access.is_live_record(profile)


async def rider_rows(db, barn_id: str, student_profile_id: str) -> Dict[str, Dict[str, Any]]:
    """The child's rider records in this barn, by id: the live ones whose own student_profile_id is the child's."""
    from core import rider_access
    rows = await db.riders.find({"barn_id": barn_id, "student_profile_id": student_profile_id}, {"_id": 0}).to_list(50)
    return {row["id"]: row for row in rows if row.get("id") and rider_access.is_live_record(row)}


async def _lesson_tie(db, lesson: Dict[str, Any], rider_id: Optional[str], riders: Dict[str, Dict[str, Any]],
                      student_profile_id: str) -> Optional[Dict[str, Any]]:
    """The stored tie between a lesson and the child, or None. The rider who takes the lesson must have a live rider
    record. That record's student profile and the lesson's own must name this child: one of them at least, and not
    two different ones. Once a substitute rider takes the lesson, the lesson's own id (written for the rider it was
    booked for) says nothing about who rides it. A "substitute" who is the booked rider is none: the Lessons screen
    sends the booked rider unless another is picked, and the app reads that as no substitute (core/lesson_outcome,
    core/lesson_move_requests). What is handed back says which id ties it: the rider record when that record names
    the child, else the lesson itself."""
    from core import rider_access
    if not rider_id:
        return None
    rider = riders.get(rider_id) or await db.riders.find_one({"id": rider_id, "barn_id": lesson.get("barn_id")}, {"_id": 0})
    if not rider or not rider_access.is_live_record(rider):
        return None
    named = {rider.get("student_profile_id")}
    if lesson.get("substitute_rider_id") in (None, "", lesson.get("rider_id")):
        named.add(lesson.get("student_profile_id"))
    named.discard(None)
    named.discard("")
    if named != {student_profile_id}:
        return None
    if rider.get("student_profile_id") == student_profile_id:
        return {"kind": BY_RIDER_RECORD, "rider": rider}
    return {"kind": BY_LESSON}


async def lessons_to_come(db, *, barn_id: str, student_profile_id: str, riders: Dict[str, Dict[str, Any]],
                          trainer_id: str, limit: int = 1) -> List[Dict[str, Any]]:
    """The live lessons still to come, with this child as their rider, that this trainer takes: the nearest first, up
    to ``limit``, each with what ties it to the child."""
    from core import barn_clock, rider_profile
    from core.schedule_participant_availability import effective_participants
    named = [{"student_profile_id": student_profile_id}]
    if riders:
        named += [{"rider_id": {"$in": sorted(riders)}}, {"substitute_rider_id": {"$in": sorted(riders)}}]
    zone = await barn_clock.barn_zone(db, barn_id)
    now = datetime.now(timezone.utc)
    # The read is narrowed the way core/rider_profile narrows its own: start_time is an ISO string, so a date two
    # days back is a safe floor for "still to come" in any zone. It is also narrowed to lessons that name this
    # trainer at all. Neither is the rule: who takes the lesson, and when it starts, are decided below.
    floor = (now - timedelta(days=2)).date().isoformat()
    names_trainer = [{"substitute_trainer_id": trainer_id}, {"trainer_id": trainer_id}, {"trainer_user_id": trainer_id}]
    found: List[Dict[str, Any]] = []
    async for lesson in db.lessons.find(
            {"barn_id": barn_id, "start_time": {"$gte": floor}, "$and": [{"$or": named}, {"$or": names_trainer}]},
            {"_id": 0}).sort([("start_time", 1), ("id", 1)]):
        taking = effective_participants(lesson)
        if taking["trainer"] != trainer_id or not rider_profile._live(lesson) or lesson.get("completed"):
            continue
        start = rider_profile._instant(lesson.get("start_time"), zone)
        tie = await _lesson_tie(db, lesson, taking["rider"], riders, student_profile_id) if start and start >= now else None
        if tie:
            found.append({"kind": LESSON, "record": lesson, "tie": tie})
            if len(found) >= limit:
                break
    return found


async def lesson_to_come(db, *, barn_id: str, student_profile_id: str, riders: Dict[str, Dict[str, Any]],
                         trainer_id: str) -> bool:
    """A live lesson still to come, with this child as its rider, that this trainer takes."""
    return bool(await lessons_to_come(db, barn_id=barn_id, student_profile_id=student_profile_id, riders=riders,
                                      trainer_id=trainer_id))


async def standing_places(db, *, barn_id: str, student_profile_id: str, riders: Dict[str, Dict[str, Any]],
                          trainer_id: str, limit: int = 1) -> List[Dict[str, Any]]:
    """The standing places, not ended, that the child's rider records hold in openings this trainer teaches that
    still run: up to ``limit``, each with its opening and the rider record that ties it. A place is made
    open-ended; once its opening's last date has passed none of its weeks run."""
    from core import lesson_openings
    if not riders:
        return []
    today = await lesson_openings._barn_today(db, barn_id)
    placed = await db[lesson_openings.COMMITMENTS].find(
        {"barn_id": barn_id, "rider_id": {"$in": sorted(riders)}}, {"_id": 0, "opening_id": 1}).to_list(None)
    found: List[Dict[str, Any]] = []
    for opening_id in sorted({row["opening_id"] for row in placed if row.get("opening_id")}):
        opening = await db[lesson_openings.OPENINGS].find_one(
            {"id": opening_id, "barn_id": barn_id, "trainer_user_id": trainer_id}, {"_id": 0})
        if opening and opening.get("valid_to") and opening["valid_to"] < today:
            continue                                                 # its last date has passed: none of its weeks run
        for held in (await lesson_openings._holding(db, opening, today) if opening else []):
            if held.get("rider_id") in riders:
                found.append({"kind": PLACE, "record": held, "opening": opening,
                              "tie": {"kind": BY_RIDER_RECORD, "rider": riders.get(held.get("rider_id"))}})
                if len(found) >= limit:
                    return found
    return found


async def standing_place(db, *, barn_id: str, student_profile_id: str, riders: Dict[str, Dict[str, Any]],
                         trainer_id: str) -> bool:
    """One of the child's rider records holds a standing place, not ended, in an opening this trainer teaches that
    still runs."""
    return bool(await standing_places(db, barn_id=barn_id, student_profile_id=student_profile_id, riders=riders,
                                      trainer_id=trainer_id))


async def agreements_in_force(db, *, barn_id: str, student_profile_id: str, riders: Dict[str, Dict[str, Any]],
                              trainer_id: str, limit: int = 1) -> List[Dict[str, Any]]:
    """This trainer's active agreements with a version in force today whose beneficiary is the child (the student
    profile itself, or one of the child's rider records): up to ``limit``, each with that version and what ties it
    to the child. In force is core/trainer_billing_authority's answer
    (``version_at``, then ``subject`` for the beneficiary and its payer as they stand now), read the way My Lessons
    reads it (core/own_lessons): accepted by its own payer, with the terms that were accepted, under an active
    program of the same trainer."""
    from fastapi import HTTPException

    from core import lesson_openings
    from core import trainer_billing_authority as billing
    named = [{"beneficiary.kind": "student", "beneficiary.id": student_profile_id}]
    if riders:
        named.append({"beneficiary.kind": "rider", "beneficiary.id": {"$in": sorted(riders)}})
    today = await lesson_openings._barn_today(db, barn_id)
    here = {"barn_id": barn_id}                                      # the barn this read is in, for billing's own scoping
    rows = await db[billing.AGREEMENTS].find(
        {"barn_id": barn_id, "status": "active", "trainer_user_id": trainer_id, "versions": {"$elemMatch": {"$or": named}}},
        {"_id": 0}).to_list(100)
    found: List[Dict[str, Any]] = []
    for row in rows:
        try:
            version = billing.version_at(row, today)
        except (AttributeError, KeyError, TypeError, ValueError):
            logger.warning("child_rider_trainers: agreement %s has terms that cannot be read; it gives no ground",
                           row.get("id"))
            continue                                                 # incomplete or misshapen terms are not in force
        if not isinstance(version, dict):
            continue
        if not version.get("source_hash") or version.get("accepted_source_hash") != version.get("source_hash"):
            continue
        payer = version.get("payer_user_id")
        if not payer or version.get("accepted_by") != payer:
            continue
        beneficiary = version.get("beneficiary")
        if not isinstance(beneficiary, dict):
            continue                                                 # not a record: it names nobody
        kind, named_id = beneficiary.get("kind"), beneficiary.get("id")
        if not isinstance(named_id, str):
            continue                                                 # not an id: it names nobody
        if not ((kind == "student" and named_id == student_profile_id) or (kind == "rider" and named_id in riders)):
            continue                                                 # the version in force names someone else
        program = await db[billing.PROGRAMS].find_one(
            {"id": row.get("program_id"), "barn_id": barn_id, "status": "active", "trainer_user_id": trainer_id}, {"_id": 0})
        if not program:
            continue
        try:
            await billing.subject(db, here, payer, kind, named_id)
        except HTTPException:
            continue                                                 # the beneficiary or its payer no longer stands
        tie = {"kind": BY_AGREEMENT} if kind == "student" else {"kind": BY_RIDER_RECORD, "rider": riders.get(named_id)}
        found.append({"kind": AGREEMENT, "record": row, "version": version, "tie": tie})
        if len(found) >= limit:
            break
    return found


async def agreement_in_force(db, *, barn_id: str, student_profile_id: str, riders: Dict[str, Dict[str, Any]],
                             trainer_id: str) -> bool:
    """A version in force today, on an active agreement of this trainer's, whose beneficiary is the child."""
    return bool(await agreements_in_force(db, barn_id=barn_id, student_profile_id=student_profile_id, riders=riders,
                                          trainer_id=trainer_id))


GROUNDS = (lesson_to_come, standing_place, agreement_in_force)
FINDERS = (lessons_to_come, standing_places, agreements_in_force)    # the same three, handing back their records


async def _asked(db, barn_id: Any, student_profile_id: Any, trainer_id: Any) -> Optional[Dict[str, Dict[str, Any]]]:
    """What is asked before any ground: the ids are strings, the trainer is a current member of the barn, and the
    child's profile stands. The child's rider records ({} when there are none), or None where a check fails."""
    from core import trainer_authority
    if not all(isinstance(value, str) and value for value in (barn_id, student_profile_id, trainer_id)):
        return None
    if not await trainer_authority.current_here(db, barn_id, trainer_id):
        return None
    if not await profile_stands(db, barn_id, student_profile_id):
        return None
    return await rider_rows(db, barn_id, student_profile_id)


async def qualifies(db, *, barn_id: Any, student_profile_id: Any, trainer_id: Any) -> bool:
    """Whether this trainer is this child's own trainer now: a current member of the barn with one ground at least.
    The yes or no of ``first_record``: the same checks and the same grounds, in the same order."""
    return await first_record(db, barn_id=barn_id, student_profile_id=student_profile_id, trainer_id=trainer_id) is not None


async def first_record(db, *, barn_id: Any, student_profile_id: Any, trainer_id: Any) -> Optional[Dict[str, Any]]:
    """The record this trainer is this child's own trainer on now, or None: the checks ``_asked`` makes, then the
    grounds in their order (a lesson still to come, a standing place, an agreement in force), the first record found,
    with what ties it to the child. A trainer's open records it (#1747 PR 2), so the open and its record are one
    answer; ``qualifies`` is its yes or no."""
    riders = await _asked(db, barn_id, student_profile_id, trainer_id)
    if riders is None:
        return None
    for finder in FINDERS:
        found = await finder(db, barn_id=barn_id, student_profile_id=student_profile_id, riders=riders,
                             trainer_id=trainer_id, limit=1)
        if found:
            return found[0]
    return None


async def records_now(db, *, barn_id: Any, student_profile_id: Any, trainer_id: Any, limit: int) -> List[Dict[str, Any]]:
    """Every record this trainer is this child's own trainer on now, up to ``limit`` of each kind: the checks
    ``_asked`` makes, then each ground. For the barn's management, to say whether a footing recorded at an open still
    holds."""
    riders = await _asked(db, barn_id, student_profile_id, trainer_id)
    if riders is None:
        return []
    facts: List[Dict[str, Any]] = []
    for finder in FINDERS:
        facts += await finder(db, barn_id=barn_id, student_profile_id=student_profile_id, riders=riders,
                              trainer_id=trainer_id, limit=limit)
    return facts


async def footing(db, *, barn_id: Any, student_profile_id: Any, limit: int = 5) -> List[Dict[str, Any]]:
    """For the barn's management (core/signed_copy_footing): every current trainer of the barn this child's agreement
    opens for now, each with the records the grounds rest on: up to ``limit`` + 1 of each kind, so the caller can say
    that there are more. The checks ``qualifies`` makes, in its order, asked once for the child and then of each
    trainer. The barn's trainers are read from core/barn_members, which ``trainer_authority.current_here`` reads too;
    only the role "trainer" is asked for, the one the reader rule opens for."""
    from core import barn_members
    if not all(isinstance(value, str) and value for value in (barn_id, student_profile_id)):
        return []
    if not await profile_stands(db, barn_id, student_profile_id):
        return []
    riders = await rider_rows(db, barn_id, student_profile_id)
    found: List[Dict[str, Any]] = []
    for trainer_id in sorted(await barn_members.members(db, barn_id, ("trainer",))):
        facts: List[Dict[str, Any]] = []
        for finder in FINDERS:
            facts += await finder(db, barn_id=barn_id, student_profile_id=student_profile_id, riders=riders,
                                  trainer_id=trainer_id, limit=limit + 1)
        if facts:
            found.append({"trainer_id": trainer_id, "facts": facts})
    return found
