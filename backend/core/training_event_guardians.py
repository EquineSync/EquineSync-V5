"""Guardian-first routing for training event entries (FF-17-R005).

Behind ``TRAINING_FEATURES=events``, with core/training_events.py.

Training owns only the entry's journey. Every guardian question is answered
by Identity's existing guard, ``core.minor_safety.guardian_minor_workflow_gate``
for ``WORKFLOW_EVENT_SIGNUP``, read fresh from the current guardian links and
workflow consents each time:

* A rider aged 13 to 17 may draft an entry request; it waits in ``requested``
  until a guardian who currently holds EVENT_SIGNUP authority for that rider
  reviews it. The guardian may change the division, approve or decline.
* A rider under 13 cannot draft; their guardian drafts, which is the review.
* An adult rider (or the adult's linked account) drafts for themselves. Turning 18 doesn't end what their guardian
  does here: one with current EVENT_SIGNUP authority still drafts for them, and reviews a request that was waiting when
  they turned 18, until the rider has taken over the billing and that guardian pays nothing for them
  (``core.rider_billing``). A request still waiting when nobody may review it any longer is the adult rider's own: it
  reads as waiting for the trainer, who may admit it (``past_review``). What is stored doesn't change.
* Approved and adult requests wait in ``awaiting_trainer``; they hold no place.
* The trainer admits through the ordinary admission operation. For a minor
  that admission also needs the guardian's event-signup consent, recorded by
  staff through Identity's ``POST /students/{id}/guardian-consents`` with
  ``scope_reference = training_event:<event id>`` and ``policy_version =
  event-signup-v1`` (the existing event-signup convention). A guardian link or
  consent withdrawn while the request waits blocks the admission.
* An unknown age is never treated as adult or as a particular minor band.

This module never writes guardian links or consents and sends no message.

The guard is read just before the admission transaction, not inside it:
Identity's link and consent writers do not touch the event document, so a
revocation committing in the milliseconds between that read and the commit
is not fenced. Staff views re-check every entered or waitlisted minor
(``guardian_authority_current``) so a later withdrawal is visible.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Set

from fastapi import HTTPException

from core.minor_safety import (
    DECISION_ALLOW, MINOR_STATUS_ADULT, MINOR_STATUS_MINOR_13_TO_17, MINOR_STATUS_UNDER_13, MINOR_STATUS_UNKNOWN,
    STUDENT_PROFILE_COLLECTION, WORKFLOW_EVENT_SIGNUP, guardian_minor_workflow_gate,
    load_guardian_minor_authority_rows, minor_status_for_student, normalize_minor_status,
)
from core.tenancy import barn_filter, resolve_barn_id

POLICY_VERSION = "event-signup-v1"
SELF, GUARDIAN, ACCOUNT = "self", "guardian", "account"


def scope_reference(event_id: str) -> str:
    return f"training_event:{event_id}"


async def student_for_rider(db, user: Dict[str, Any], rider: Dict[str, Any]) -> Dict[str, Any]:
    """The canonical student for a rider, as the lesson guard resolves it.

    A rider without a profile still yields a student row (``rider:<id>``) so
    the guard sees the minor and fails closed instead of finding no minor.
    """
    barn_id = rider.get("barn_id") or resolve_barn_id(user)
    linked_id = rider.get("student_profile_id")
    if linked_id:
        linked = await db[STUDENT_PROFILE_COLLECTION].find_one(barn_filter(user, {"id": linked_id}), {"_id": 0})
        return linked or {"id": linked_id, "barn_id": barn_id, "minor_status": MINOR_STATUS_UNKNOWN}
    status = normalize_minor_status(rider.get("minor_status") or MINOR_STATUS_UNKNOWN)
    if status == MINOR_STATUS_UNKNOWN and rider.get("age") is not None:
        status = _status_from_age(rider.get("age"))  # legacy riders carry only an age, as the lesson guard reads it
    student = {"id": f"rider:{rider.get('id')}", "barn_id": barn_id, "birthdate": rider.get("birthdate"), "minor_status": status}
    student["minor_status"] = minor_status_for_student(student)
    return student


def _status_from_age(age: Any) -> str:
    try:
        years = int(age)
    except (TypeError, ValueError):
        return MINOR_STATUS_UNKNOWN
    if years < 13:
        return MINOR_STATUS_UNDER_13
    if years < 18:
        return MINOR_STATUS_MINOR_13_TO_17
    return MINOR_STATUS_ADULT


def band(student: Dict[str, Any]) -> str:
    return minor_status_for_student(student)


async def gate(db, user, event_id: str, student: Dict[str, Any], *, guardian_user_id: Optional[str] = None,
               consent_required: Optional[bool] = None, action: str = "write") -> Dict[str, Any]:
    barn_id = resolve_barn_id(user)
    links, consents = await load_guardian_minor_authority_rows(
        db, barn_id=barn_id, student_profile_ids=[student.get("id")], workflow=WORKFLOW_EVENT_SIGNUP)
    return guardian_minor_workflow_gate(
        workflow=WORKFLOW_EVENT_SIGNUP, students=[student], guardian_links=links, workflow_consents=consents,
        barn_id=barn_id, guardian_user_ids=[guardian_user_id] if guardian_user_id else None,
        scope_reference=scope_reference(event_id), policy_version=POLICY_VERSION,
        consent_required=consent_required, require_guardian_participant=bool(guardian_user_id), action=action)


def _refused(code: str, message: str, gate_result: Optional[Dict[str, Any]] = None) -> HTTPException:
    detail = {"code": code, "message": message}
    if gate_result is not None:
        detail["public_code"] = gate_result.get("public_code")  # disclosure-safe by design
    return HTTPException(409, detail)


async def require_entry_authority(db, user, event_id: str, rider: Dict[str, Any]) -> None:
    """Before a minor holds a place: current guardian authority and consent."""
    student = await student_for_rider(db, user, rider)
    if band(student) == MINOR_STATUS_ADULT:
        return
    result = await gate(db, user, event_id, student, action="training_event.entry_admit")
    if result.get("decision") != DECISION_ALLOW:
        raise _refused("guardian_consent_required",
                       "This rider is a minor. Entering needs a current guardian with event-signup authority and that "
                       "guardian's consent for this event, recorded on the rider's guardian page.", result)


async def adult_rider_ids(db, user, rider_ids: Iterable[str]) -> Set[str]:
    """Riders the guard treats as adults (profile, birthdate and age considered)."""
    wanted = sorted({r for r in rider_ids if isinstance(r, str)})
    if not wanted:
        return set()
    riders = await db.riders.find(barn_filter(user, {"id": {"$in": wanted}}), {"_id": 0}).to_list(len(wanted))
    return {r["id"] for r in riders if band(await student_for_rider(db, user, r)) == MINOR_STATUS_ADULT}


async def admissible_rider_ids(db, user, event_id: str, rider_ids: Iterable[str]) -> Set[str]:
    """Riders who could be admitted now: adults, and minors whose guard allows."""
    wanted = sorted({r for r in rider_ids if isinstance(r, str)})
    if not wanted:
        return set()
    riders = await db.riders.find(barn_filter(user, {"id": {"$in": wanted}}), {"_id": 0}).to_list(len(wanted))
    out = set()
    for rider in riders:
        student = await student_for_rider(db, user, rider)
        if band(student) == MINOR_STATUS_ADULT:
            out.add(rider["id"])
        elif (await gate(db, user, event_id, student, action="training_event.queue_check")).get("decision") == DECISION_ALLOW:
            out.add(rider["id"])
    return out


async def relation(db, user, rider: Dict[str, Any], student: Dict[str, Any], event_id: str) -> Optional[str]:
    """How the signed-in person may act for this rider, if at all."""
    uid = user.get("id")
    if not uid:
        return None
    if user.get("student_profile_id") and user.get("student_profile_id") == student.get("id"):
        return SELF
    if student.get("linked_user_id") == uid:
        return SELF
    if band(student) != MINOR_STATUS_ADULT:
        result = await gate(db, user, event_id, student, guardian_user_id=uid, consent_required=False,
                            action="training_event.guardian_review")
        if result.get("decision") == DECISION_ALLOW:
            return GUARDIAN
        return None
    if rider.get("account_user_id") == uid:
        return ACCOUNT
    return GUARDIAN if await _still_acts(db, user, event_id, student, uid) else None


async def _still_acts(db, user, event_id: str, student: Dict[str, Any], uid: str) -> bool:
    """Whether this person is an adult rider's guardian who still acts for them. When who pays can't be read the
    signed-in person is refused (``rider_billing.WhoPaysUnreadable``), not told there is no such rider."""
    from core import rider_billing
    return await still_guarded(db, user, event_id, student, guardian_user_id=uid) and \
        await rider_billing.guardian_keeps(db, resolve_barn_id(user), student, uid)


async def may_review(db, user, rider: Dict[str, Any], student: Dict[str, Any], event_id: str) -> bool:
    """Whether the signed-in person reviews this rider's waiting requests as their guardian. A guardian the barn bills for
    an adult rider relates to them as the account; they are still the rider's guardian."""
    how = await relation(db, user, rider, student, event_id)
    return how == GUARDIAN or (how == ACCOUNT and await _still_acts(db, user, event_id, student, user["id"]))


async def riders_to_review(db, user, event_id: str, rider_ids: Iterable[str]) -> Set[str]:
    """For a page: of these riders, those whose waiting request the signed-in person may review, whatever their login's
    role (``may_review``, which the review itself asks again). A rider whose payer can't be read is kept: only someone
    with event-signup authority for them gets that far, and their review is refused with a reason, not hidden."""
    from core.rider_billing import WhoPaysUnreadable
    out = set()
    async for rider in db.riders.find(barn_filter(user, {"id": {"$in": sorted(rider_ids)}}), {"_id": 0}):
        try:
            if await may_review(db, user, rider, await student_for_rider(db, user, rider), event_id):
                out.add(rider["id"])
        except WhoPaysUnreadable:
            out.add(rider["id"])
    return out


async def past_review(db, user, event_id: str, student: Dict[str, Any]) -> bool:
    """Whether a request waiting for this rider's guardian has nobody left to review it: the rider is an adult, and no
    linked guardian who is a current member of this barn still acts for them (``may_review``'s own check, asked of
    each). A guardian whose account has moved to another barn can't open this event, though their link here stands.
    Raises ``rider_billing.WhoPaysUnreadable`` when who pays can't be read. A minor's request always waits for a
    guardian."""
    from core.facility_maintenance import barn_principals
    if band(student) != MINOR_STATUS_ADULT:
        return False
    barn = resolve_barn_id(user)
    links, _consents = await load_guardian_minor_authority_rows(
        db, barn_id=barn, student_profile_ids=[student.get("id")], workflow=WORKFLOW_EVENT_SIGNUP)
    linked = sorted({link["guardian_user_id"] for link in links if isinstance(link.get("guardian_user_id"), str)})
    for uid in await barn_principals(db, barn, linked):
        if await _still_acts(db, user, event_id, student, uid):
            return False
    return True


async def riders_past_review(db, user, event_id: str, rider_ids: Iterable[str]) -> Set[str]:
    """For a page: of these riders, those whose waiting request is now their own. One whose payer can't be read is left
    out, so their request goes on reading as it is stored and the rest of the page still loads. Admitting it asks
    again and is refused."""
    from core.rider_billing import WhoPaysUnreadable
    out = set()
    async for rider in db.riders.find(barn_filter(user, {"id": {"$in": sorted(rider_ids)}}), {"_id": 0}):
        try:
            if await past_review(db, user, event_id, await student_for_rider(db, user, rider)):
                out.add(rider["id"])
        except WhoPaysUnreadable:
            continue
    return out


async def event_signup_riders(db, user) -> List[Dict[str, Any]]:
    """The riders at this barn whose events the signed-in person may decide as their guardian now: a current link with
    event-signup authority for that rider (``still_guarded``), held by a current member of the barn. It asks nothing of
    their login's role. A link's authority covers every event at the barn; only a consent names one."""
    from core.facility_maintenance import barn_principals
    from core.minor_safety import load_verified_guardian_linked_students
    barn, uid = resolve_barn_id(user), user.get("id")
    linked = {row["student"]["id"]: row["student"]
              for row in await load_verified_guardian_linked_students(db, barn_id=barn, guardian_user_id=uid)}
    if not linked or uid not in await barn_principals(db, barn, [uid]):
        return []
    theirs = [sid for sid, student in linked.items() if await still_guarded(db, user, "", student, guardian_user_id=uid)]
    riders = db.riders.find(barn_filter(user, {"student_profile_id": {"$in": theirs}}), {"_id": 0, "id": 1, "full_name": 1})
    return [rider async for rider in riders.sort([("full_name", 1), ("id", 1)]) if rider.get("id")]


async def still_guarded(db, user, event_id: str, student: Dict[str, Any], *, guardian_user_id: Optional[str] = None) -> bool:
    """The guardian check for a rider under 18, asked of one who is now an adult: turning 18 doesn't end a guardian's
    authority or widen it. With ``guardian_user_id``, whether that person holds it; without, whether anyone does."""
    result = await gate(db, user, event_id, {**student, "minor_status": MINOR_STATUS_MINOR_13_TO_17},
                        guardian_user_id=guardian_user_id, consent_required=False, action="training_event.guardian_review")
    return result.get("decision") == DECISION_ALLOW


def request_state(student_band: str, how: str) -> str:
    """Where a new request starts, or a refusal."""
    from core.training_events import AWAITING_TRAINER, REQUESTED
    if student_band == MINOR_STATUS_ADULT and how in {SELF, ACCOUNT, GUARDIAN}:
        return AWAITING_TRAINER
    if student_band == MINOR_STATUS_MINOR_13_TO_17:
        if how == SELF:
            return REQUESTED
        if how == GUARDIAN:
            return AWAITING_TRAINER
    if student_band == MINOR_STATUS_UNDER_13 and how == GUARDIAN:
        return AWAITING_TRAINER
    if student_band == MINOR_STATUS_UNDER_13 and how == SELF:
        raise HTTPException(403, "Entries for riders under 13 are made by their guardian.")
    if student_band == MINOR_STATUS_UNKNOWN:
        raise _refused("minor_status_unknown", "This rider's age is not recorded, so the entry cannot be routed. "
                                               "Ask the barn to record the rider's age.")
    raise HTTPException(404, "Rider not found")
