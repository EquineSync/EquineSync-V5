"""Training programs and horse enrollment (FF-13-R001), behind ``TRAINING_FEATURES=programs``.

A program is the trainer's offer, written once and reused: its name and
discipline, the weekly commitment (sessions per week, optionally which days),
the written-update cadence, and the exception policy (what happens when a
session is cancelled or missed). Editing a program creates a new terms
version; the old terms stay readable.

A horse is enrolled by choosing an existing program, never by copying it.
Enrollment freezes the program's current terms and starts as a proposal. It
becomes effective only when a current owner of the horse, who is a current
adult, accepts those exact terms. Enrollment is not ownership, and owning a
horse does not enroll it. Ending an enrollment keeps its history.

With ``TRAINING_FEATURES=enrollment_handover`` a running enrollment can be
handed over to another program (founder items 11a and 11c): see
``handover_enrollment``.

Nothing here charges, invoices or changes a fee: prices stay with Finance.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

logger = logging.getLogger("equinesync.training_programs")

PROGRAMS = "training_programs"
ENROLLMENTS = "training_enrollments"
CADENCES = ("after_each_session", "weekly", "none")
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
PROPOSED, ACCEPTED, DECLINED, ENDED = "proposed", "accepted", "declined", "ended"
TRAINER_ROLES = frozenset({"trainer", "barn_manager"})
# Barn-wide program authority. Any other training:write holder (a trainer, or
# someone training:write was delegated to) acts only on programs they train.
MANAGEMENT_ROLES = frozenset({"admin", "barn_manager"})  # the roles that hold training:write by role


def _manages(user) -> bool:
    return (user or {}).get("role") in MANAGEMENT_ROLES


def _require_program_actor(user, program: Optional[Dict[str, Any]] = None) -> None:
    """training:write, and either management or the program's own trainer (a current trainer login)."""
    from core.permissions import require_permission
    require_permission(user, "training:write")
    if _manages(user):
        return
    if user.get("role") != "trainer":
        raise HTTPException(403, "Only barn management or the program's trainer manage training programs.")
    if program is not None and program.get("trainer_user_id") != user.get("id"):
        raise HTTPException(403, "A trainer acts only on their own programs.")


async def _delegated_trainers(db, user) -> set:
    """Trainers who delegated training:write to this person, still current (founder row 19, 27 Oct 2026).

    A delegate may read those trainers' programs and enrollments and prepare
    drafts; publishing terms, proposing an enrollment and ending one stay with
    the trainer, because they commit the trainer to terms. A trainer or manager
    keeps their own authority, so a delegation to them adds nothing here.

    This reads as core/delegation.active_delegated_capabilities does (status,
    window) and fails closed, and also asks that the delegator is a trainer here
    now, which the session's read doesn't: an Identity helper naming the active
    delegators for a capability would replace it.
    """
    from core.permissions import CAPABILITIES
    if _manages(user) or user.get("role") in CAPABILITIES.get("training:write", ()) or \
            "training:write" not in (user.get("delegated_capabilities") or ()):
        return set()
    now = datetime.now(timezone.utc).isoformat()
    try:
        rows = await db.delegations.find({"to_user_id": user.get("id"), "barn_id": user.get("barn_id"), "status": "active",
                                          "capabilities": "training:write", "starts_at": {"$lte": now}, "ends_at": {"$gt": now}},
                                         {"_id": 0, "from_user_id": 1}).to_list(50)
        ids = sorted({r["from_user_id"] for r in rows if r.get("from_user_id")})
        from core.barn_members import members  # call time: harnesses stub core modules
        return set(await members(db, user.get("barn_id"), {"trainer"}, only=ids))
    except Exception:  # a store that cannot answer grants nothing
        return set()


async def _access(db, user, program: Optional[Dict[str, Any]] = None) -> str:
    """``actor`` (management or the program's trainer) or ``delegate`` (read and draft only); otherwise 403."""
    try:
        _require_program_actor(user, program)
        return "actor"
    except HTTPException:
        trainers = await _delegated_trainers(db, user)
        if trainers and (program is None or program.get("trainer_user_id") in trainers):
            return "delegate"
        raise


def _te():
    from core import training_events as te
    return te


def _date(value: Any, field: str, required: bool = False) -> Optional[str]:
    if value is None or value == "":
        if required:
            raise HTTPException(422, f"{field} is required.")
        return None
    try:
        if not isinstance(value, str):
            raise ValueError(value)
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise HTTPException(422, f"{field} must be a date (YYYY-MM-DD).") from None


def clean_terms(body: Dict[str, Any]) -> Dict[str, Any]:
    te = _te()
    commitment = body.get("commitment")
    if not isinstance(commitment, dict):
        raise HTTPException(422, "commitment is required: sessions_per_week, and optionally days.")
    per_week = commitment.get("sessions_per_week")
    if type(per_week) is not int or not 1 <= per_week <= 14:
        raise HTTPException(422, "sessions_per_week must be a whole number from 1 to 14.")
    days = commitment.get("days") or []
    if not isinstance(days, list) or any(d not in DAYS for d in days) or len(set(days)) != len(days):
        raise HTTPException(422, "days must be distinct values from mon to sun.")
    cadence = body.get("update_cadence")
    if cadence not in CADENCES:
        raise HTTPException(422, "update_cadence must be after_each_session, weekly or none.")
    policy = te._text(body.get("exception_policy"), "exception_policy", 2000, required=True)
    return {"name": te._text(body.get("name"), "name", 120, required=True),
            "discipline": te._text(body.get("discipline"), "discipline", 80),
            "commitment": {"sessions_per_week": per_week, "days": [d for d in DAYS if d in days]},
            "update_cadence": cadence, "exception_policy": policy}


async def _trainer(db, user, value: Any) -> str:
    """The program's trainer: a trainer may only offer their own; management may name a current trainer."""
    if not _manages(user):
        if value not in (None, user.get("id")):
            raise HTTPException(403, "A trainer offers their own programs.")
        return user["id"]
    if not isinstance(value, str) or not value:
        raise HTTPException(422, "Choose the program's trainer.")
    if not await _trainer_current(db, user, value):
        raise HTTPException(422, "Choose a current trainer of this barn.")
    return value


async def _trainer_current(db, user, trainer_id: str) -> bool:
    from core.barn_members import members  # call time: harnesses stub core modules
    from core.tenancy import resolve_barn_id
    return trainer_id in await members(db, resolve_barn_id(user), TRAINER_ROLES, only=[trainer_id])


def owner_ids_of(horse: Dict[str, Any]) -> List[str]:
    from core.leasee_grants import OWNER_FIELDS, OWNER_LIST_FIELDS
    ids = [horse.get(k) for k in OWNER_FIELDS]
    for k in OWNER_LIST_FIELDS:
        ids.extend(horse.get(k) or [])
    return sorted({i for i in ids if isinstance(i, str) and i})


async def _horse(db, user, horse_id: Any) -> Dict[str, Any]:
    from core.tenancy import barn_filter
    te = _te()
    horse = await db.horses.find_one(barn_filter(user, {"id": te._id(horse_id, "horse_id")}), {"_id": 0})
    if not horse:
        raise HTTPException(404, "Horse not found")
    return horse


async def _program(db, user, program_id: str) -> Dict[str, Any]:
    from core.tenancy import barn_filter
    te = _te()
    row = await db[PROGRAMS].find_one(barn_filter(user, {"id": te._id(program_id, "program_id")}), {"_id": 0})
    if not row:
        raise HTTPException(404, "Program not found")
    return row


def program_view(row: Dict[str, Any]) -> Dict[str, Any]:
    keys = ("id", "version", "terms_version", "terms", "trainer_user_id", "status", "draft_terms", "draft_by_user_id",
            "created_at", "updated_at")
    return {k: row.get(k) for k in keys} | {
        "earlier_terms": [{"terms_version": h["terms_version"], "terms": h["terms"], "replaced_at": h["replaced_at"]}
                          for h in row.get("terms_history") or []]}


async def list_programs(db, user) -> Dict[str, Any]:
    from core.tenancy import barn_filter
    kind = await _access(db, user)
    if kind == "delegate":
        scope = {"trainer_user_id": {"$in": sorted(await _delegated_trainers(db, user))}}
    else:
        scope = {} if _manages(user) else {"trainer_user_id": user.get("id")}
    rows = await db[PROGRAMS].find(barn_filter(user, scope), {"_id": 0}).sort([("created_at", 1), ("id", 1)]).to_list(500)
    return {"items": [program_view(r) for r in rows]}


async def create_program(db, user, body: Dict[str, Any]) -> Dict[str, Any]:
    from core.tenancy import resolve_barn_id
    te = _te()
    kind = await _access(db, user)
    request_id = te.request_id_of(body.get("request_id"))
    terms = clean_terms(body)
    barn_id = resolve_barn_id(user)
    body_hash = te._digest(["create_program", body])
    await db[PROGRAMS].create_index([("barn_id", 1), ("create_request_id", 1)], unique=True, name="training_programs_create_once")
    prior = await db[PROGRAMS].find_one({"barn_id": barn_id, "create_request_id": request_id}, {"_id": 0})
    if prior:
        if prior.get("create_body_hash") != body_hash:
            raise te._changed("request_id_reused", "This request id was already used for a different program.")
        return program_view(prior)
    if kind == "delegate":  # a draft under one of the trainers who delegated; only that trainer publishes it
        delegators = sorted(await _delegated_trainers(db, user))
        trainer = body.get("trainer_user_id") or (delegators[0] if len(delegators) == 1 else None)
        if trainer not in delegators:
            raise HTTPException(422, "Name the trainer this draft is for: one who delegated training to you.")
    else:
        trainer = await _trainer(db, user, body.get("trainer_user_id"))
    now = te._now()
    row = {"id": te._new("tpg"), "barn_id": barn_id, "version": 1, "terms_version": 1, "terms": terms, "terms_history": [],
           "trainer_user_id": trainer, "status": "draft" if kind == "delegate" else "active", "created_at": now, "updated_at": now,
           "created_by_user_id": user.get("id"), "create_request_id": request_id, "create_body_hash": body_hash, "request_log": []}
    from pymongo.errors import DuplicateKeyError
    try:
        await db[PROGRAMS].insert_one(dict(row))
    except DuplicateKeyError:
        winner = await db[PROGRAMS].find_one({"barn_id": barn_id, "create_request_id": request_id}, {"_id": 0})
        if not winner or winner.get("create_body_hash") != body_hash:
            raise te._changed("request_id_reused", "This request id was already used for a different program.") from None
        return program_view(winner)
    return program_view(row)


async def _versioned(db, collection: str, row: Dict[str, Any], body: Dict[str, Any], op: str, user, changes,
                     session=None) -> bool:
    """Apply ``changes`` once at ``row``'s version; False when this exact request already applied."""
    te = _te()
    request_id = te.request_id_of(body.get("request_id"))
    version = te._version(body)
    body_hash = te._digest([op, body])
    if te._logged(row, request_id, body_hash):
        return False
    if version != row["version"]:
        raise te._changed("changed", "This record changed. Review it again.")
    update = changes() if callable(changes) else changes
    update.setdefault("$set", {}).update({"updated_at": te._now(), "updated_by_user_id": user.get("id")})
    update["$inc"] = {**update.get("$inc", {}), "version": 1}
    update["$push"] = {**update.get("$push", {}), **te._push_log(te._log_entry(request_id, op, user, body_hash))}
    result = await db[collection].update_one({"id": row["id"], "barn_id": row["barn_id"], "version": row["version"]}, update,
                                             session=session)
    if result.modified_count != 1:
        raise te._changed("changed", "This record changed. Review it again.")
    return True


async def update_terms(db, user, program_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    te = _te()
    row = await _program(db, user, program_id)
    kind = await _access(db, user, row)
    terms = clean_terms(body)
    if te._logged(row, te.request_id_of(body.get("request_id")), te._digest(["terms", body])):
        return program_view(row)  # an exact replay
    if row["status"] == "archived":
        raise te._changed("program_archived", "This program is archived.")
    if terms == row["terms"]:
        raise te._changed("no_change", "These are already the program's terms.")
    if kind == "delegate" and row["status"] == "active":
        # A delegate's edit to live terms is a draft the trainer applies or discards.
        await _versioned(db, PROGRAMS, row, body, "terms", user, {
            "$set": {"draft_terms": terms, "draft_by_user_id": user.get("id"), "draft_at": te._now(),
                     "draft_base_terms_version": row["terms_version"]}})
        return program_view(await _program(db, user, program_id))
    if row["status"] == "draft":  # an unpublished program: no history of terms nobody was offered
        await _versioned(db, PROGRAMS, row, body, "terms", user, {"$set": {"terms": terms}})
        return program_view(await _program(db, user, program_id))
    await _versioned(db, PROGRAMS, row, body, "terms", user, {
        "$set": {"terms": terms}, "$inc": {"terms_version": 1},
        "$push": {"terms_history": {"terms_version": row["terms_version"], "terms": row["terms"], "replaced_at": te._now()}}})
    return program_view(await _program(db, user, program_id))


async def publish_program(db, user, program_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """The trainer (or management) publishes a draft program so horses can be enrolled in it."""
    te = _te()
    row = await _program(db, user, program_id)
    _require_program_actor(user, row)
    if te._logged(row, te.request_id_of(body.get("request_id")), te._digest(["publish", body])):
        return program_view(row)
    if row["status"] != "draft":
        raise te._changed("not_draft", "Only a draft program is published.")
    await _versioned(db, PROGRAMS, row, body, "publish", user, {"$set": {"status": "active"}})
    return program_view(await _program(db, user, program_id))


async def decide_draft_terms(db, user, program_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """The trainer (or management) applies a delegate's draft terms as a new terms version, or discards them."""
    te = _te()
    row = await _program(db, user, program_id)
    decision = body.get("decision")
    if decision not in ("apply", "discard"):
        raise HTTPException(422, "decision must be apply or discard.")
    kind = await _access(db, user, row)
    # An exact replay answers before the delegate's check, which reads the draft's author: a discard clears it, so the
    # same discard sent again (a Check Again after a lost answer) would otherwise be refused as if it had not landed.
    if te._logged(row, te.request_id_of(body.get("request_id")), te._digest(["draft_terms", body])):
        return program_view(row)
    if kind == "delegate" and not (decision == "discard" and row.get("draft_by_user_id") == user.get("id")):
        raise HTTPException(403, "Only the trainer applies draft terms; a delegate may discard their own draft.")
    if not row.get("draft_terms"):
        raise te._changed("no_draft", "There are no draft terms to decide.")
    if row["status"] == "archived":
        raise te._changed("program_archived", "This program is archived.")
    if decision == "apply" and row.get("draft_base_terms_version") != row["terms_version"]:
        raise te._changed("draft_stale", "The terms changed after this draft was written. Discard it or ask for a new draft.")
    if decision == "discard":
        await _versioned(db, PROGRAMS, row, body, "draft_terms", user,
                         {"$set": {"draft_terms": None, "draft_by_user_id": None, "draft_at": None, "draft_base_terms_version": None}})
    else:
        await _versioned(db, PROGRAMS, row, body, "draft_terms", user, {
            "$set": {"terms": row["draft_terms"], "draft_terms": None, "draft_by_user_id": None, "draft_at": None,
                     "draft_base_terms_version": None},
            "$inc": {"terms_version": 1},
            "$push": {"terms_history": {"terms_version": row["terms_version"], "terms": row["terms"], "replaced_at": te._now()}}})
    return program_view(await _program(db, user, program_id))


async def archive_program(db, user, program_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    row = await _program(db, user, program_id)
    _require_program_actor(user, row)
    if row["status"] != "archived":
        await _versioned(db, PROGRAMS, row, body, "archive", user, {"$set": {
            "status": "archived", "draft_terms": None, "draft_by_user_id": None, "draft_at": None, "draft_base_terms_version": None}})
    return program_view(await _program(db, user, program_id))


# ---------------------------------------------------------------- enrollment

def _is_owner(user, horse) -> bool:
    return bool(user.get("id")) and user["id"] in owner_ids_of(horse)


async def _enrollment(db, user, enrollment_id: str) -> Dict[str, Any]:
    from core.tenancy import barn_filter
    te = _te()
    row = await db[ENROLLMENTS].find_one(barn_filter(user, {"id": te._id(enrollment_id, "enrollment_id")}), {"_id": 0})
    if not row:
        raise HTTPException(404, "Enrollment not found")
    return row


def enrollment_view(row: Dict[str, Any], *, staff: bool, trainer_names: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    keys = ["id", "version", "horse_id", "program_id", "terms_version", "terms", "state",
            "effective_from", "effective_to", "proposed_at", "decided_at", "ended_at", "end_reason",
            "handover_from_enrollment_id", "handed_over_to_enrollment_id", "handover_reason",
            "owner_accepted_at", "trainer_accepted_at"]
    if staff:
        keys += ["trainer_user_id", "proposed_by_user_id", "decided_by_user_id", "ended_by_user_id",
                 "owner_accepted_by_user_id", "trainer_accepted_by_user_id"]
    view = {k: row.get(k) for k in keys}
    view["trainer_name"] = (trainer_names or {}).get(row.get("trainer_user_id"))
    return view


async def _trainer_names(db, rows: List[Dict[str, Any]]) -> Dict[str, str]:
    ids = sorted({r["trainer_user_id"] for r in rows if r.get("trainer_user_id")})
    users = await db.users.find({"id": {"$in": ids}}, {"_id": 0, "id": 1, "full_name": 1, "name": 1}).to_list(len(ids) or 1)
    return {u["id"]: u.get("full_name") or u.get("name") for u in users}


async def _respond(db, user, enrollment_id: str) -> Dict[str, Any]:
    row = await _enrollment(db, user, enrollment_id)
    return enrollment_view(row, staff=_te().is_staff(user), trainer_names=await _trainer_names(db, [row]))


async def _reads_as_owner_side(db, user, horse: Dict[str, Any]) -> bool:
    """Reads the horse's enrollments as its owner side. With ``TRAINING_FEATURES=enrollment_handover`` on, everyone
    who may decide one (D1) may see it: anyone current here who reads as the horse's owner, as other owner-side reads
    are decided (leasee_grants.reads_as_owner: named, on its owner record, a paying account linked to that record, a
    minor owner, or a minor owner's guardian through a link that stands). They read the owner view, never staff
    fields, and act only where ``acts_as_owner`` lets them. Otherwise the named owner."""
    from core import leasee_grants, training_features
    from core.barn_members import person_is_current  # call time: harnesses stub core modules
    if _is_owner(user, horse):
        return True
    return (training_features.enabled(training_features.ENROLLMENT_HANDOVER) and person_is_current(user)
            and await leasee_grants.reads_as_owner(db, user, horse))


async def _may_end(db, user, row: Dict[str, Any], horse: Dict[str, Any], agrees: bool) -> bool:
    from core import training_features
    try:
        if training_features.enabled(training_features.ENROLLMENT_HANDOVER):
            await _may_end_owner_or_trainer(db, user, row, horse, agrees=agrees)
        else:
            await _may_end_staff_or_owner(db, user, row, horse)
    except HTTPException:
        return False
    return True


async def enrollments_view(db, user, horse_id: str) -> Dict[str, Any]:
    """The horse's enrollments, each with what this viewer may do with it now (``can``: accept, decline, end), by the
    rules the routes apply on who may act, so a screen offers no one an action that isn't theirs. Whether this viewer
    acts as the horse's owner is read once for the request. ``accept`` can still be refused for what has changed since
    (the program archived, its trainer gone, the period over, a hand-over's start passed); the refusal says which.
    ``handover``, ``trainer_accept`` and ``trainer_decline`` follow the hand-over routes the same way (D2)."""
    from core import training_features
    te = _te()
    horse = await _horse(db, user, horse_id)
    staff = te.is_staff(user)
    owner_side = await _reads_as_owner_side(db, user, horse)
    agrees = await _owner_agrees(db, user, horse)
    if not staff and not owner_side:
        raise HTTPException(404, "Horse not found")
    scope: Dict[str, Any] = {}
    delegators = await _delegated_trainers(db, user)
    if delegators and not owner_side:  # a trainer's delegate reads only that trainer's enrollments
        scope = {"trainer_user_id": {"$in": sorted(delegators)}}
    rows = await db[ENROLLMENTS].find({"barn_id": horse["barn_id"], "horse_id": horse["id"], **scope}, {"_id": 0}
                                      ).sort([("proposed_at", 1), ("id", 1)]).to_list(200)
    names = await _trainer_names(db, rows)
    uid = user.get("id")
    trainer_here = bool(uid) and await _trainer_current(db, user, uid)   # read once, as ``agrees`` is
    handovers_on = training_features.enabled(training_features.ENROLLMENT_HANDOVER)
    hand_today = None   # the barn's date, read only when something running could be handed over
    if handovers_on and any(r["state"] == ACCEPTED for r in rows):
        try:
            hand_today = await _today(db, horse["barn_id"])
        except HTTPException:   # sending would be refused for the same unread date, so nothing is offered
            hand_today = None
    items = []
    for r in rows:
        decides = r["state"] == PROPOSED and await _decide_refusal(db, user, r, horse, agrees=agrees) is None
        # A hand-over the owner side has agreed to already (the owner side's own sending counts) waits for the trainer:
        # its owner side may still decline, but accepting again is refused (already_accepted), so it isn't offered.
        agreed = bool(r.get("handover_from_enrollment_id") and r.get("owner_accepted_at"))
        # The trainer of the program a hand-over moves to answers for their side (trainer_decide_handover), as long as
        # they are a current trainer here; once they have agreed, accepting again is refused, so it isn't offered.
        receiving = (bool(r.get("handover_from_enrollment_id")) and r["state"] == PROPOSED and bool(uid)
                     and uid == r.get("trainer_user_id") and trainer_here)
        # Running training may be handed over by the owner side or its own current trainer (_handover_sender).
        # Not once its own end is too far back for any hand-over to end it inside its dates (_still_hands_over).
        hands_over = (handovers_on and r["state"] == ACCEPTED and _still_hands_over(r, hand_today)
                      and (agrees or (bool(uid) and uid == r.get("trainer_user_id") and trainer_here)))
        can = {"accept": decides and not agreed, "decline": decides,
               "end": r["state"] in (PROPOSED, ACCEPTED) and await _may_end(db, user, r, horse, agrees),
               "handover": hands_over,
               "trainer_accept": receiving and not r.get("trainer_accepted_at"), "trainer_decline": receiving}
        items.append({**enrollment_view(r, staff=staff, trainer_names=names), "can": can})
    return {"horse_id": horse["id"], "items": items,
            "note": "Enrollment is not ownership. Nothing here charges or changes a fee."}


def _terms_version(body: Dict[str, Any]) -> int:
    value = body.get("terms_version")
    if type(value) is not int:
        raise HTTPException(422, "terms_version must be the whole-number terms version you were shown.")
    return value


def _period(body: Dict[str, Any]) -> tuple:
    effective_from = _date(body.get("effective_from"), "effective_from", required=True)
    effective_to = _date(body.get("effective_to"), "effective_to")
    if effective_to and effective_to < effective_from:
        raise HTTPException(422, "effective_to cannot be before effective_from.")
    return effective_from, effective_to


async def _refuse_overlap(db, horse: Dict[str, Any], program_id: str, effective_from: str, effective_to: Optional[str]) -> None:
    """A horse's enrollments in one program never overlap; an ended one still runs to its end date."""
    overlapping = await db[ENROLLMENTS].find_one({
        "barn_id": horse["barn_id"], "horse_id": horse["id"], "program_id": program_id,
        # A proposal withdrawn before acceptance never ran, so it blocks nothing.
        "$and": [{"$or": [{"state": {"$in": [ACCEPTED, PROPOSED]}}, {"state": ENDED, "ended_from_state": ACCEPTED}]}],
        "effective_from": {"$lte": effective_to or "9999-12-31"},
        "$or": [{"effective_to": None}, {"effective_to": {"$gte": effective_from}}]}, {"_id": 0, "id": 1})
    if overlapping:
        raise _te()._changed("already_enrolled", "This horse already has an enrollment in this program for those dates.")


async def _enrollment_indexes(db) -> None:
    # One live enrollment of a horse in a program: the program is chosen, never duplicated.
    await db[ENROLLMENTS].create_index([("barn_id", 1), ("horse_id", 1), ("program_id", 1), ("live_key", 1)], unique=True,
                                       name="training_enrollments_one_live", partialFilterExpression={"live_key": "live"})
    await db[ENROLLMENTS].create_index([("barn_id", 1), ("create_request_id", 1)], unique=True, name="training_enrollments_create_once")


async def propose_enrollment(db, user, body: Dict[str, Any]) -> Dict[str, Any]:
    te = _te()
    request_id = te.request_id_of(body.get("request_id"))
    program = await _program(db, user, body.get("program_id"))
    _require_program_actor(user, program)
    body_hash = te._digest(["enroll", body])
    prior = await db[ENROLLMENTS].find_one({"barn_id": program["barn_id"], "create_request_id": request_id}, {"_id": 0})
    if prior:  # an exact replay returns what the first call created, whatever changed since
        if prior.get("create_body_hash") != body_hash:
            raise te._changed("request_id_reused", "This request id was already used for a different enrollment.")
        return await _respond(db, user, prior["id"])
    if program["status"] != "active":
        raise te._changed("program_not_active", "This program is a draft or archived. Choose a published program.")
    if not await _trainer_current(db, user, program["trainer_user_id"]):
        raise te._changed("trainer_not_current", "This program's trainer is no longer a current trainer here.")
    horse = await _horse(db, user, body.get("horse_id"))
    if _terms_version(body) != program["terms_version"]:
        raise te._changed("terms_changed", "The program's terms changed. Review them again.", program_view(program))
    effective_from, effective_to = _period(body)
    await _close_passed_handovers(db, horse, program["id"], await _today(db, horse["barn_id"]), user.get("id"))
    await _refuse_overlap(db, horse, program["id"], effective_from, effective_to)
    await _enrollment_indexes(db)
    now = te._now()
    row = {"id": te._new("ten"), "barn_id": horse["barn_id"], "version": 1, "horse_id": horse["id"], "program_id": program["id"],
           "terms_version": program["terms_version"], "terms": program["terms"], "trainer_user_id": program["trainer_user_id"],
           "state": PROPOSED, "live_key": "live", "effective_from": effective_from, "effective_to": effective_to,
           "proposed_at": now, "proposed_by_user_id": user.get("id"), "create_request_id": request_id,
           "create_body_hash": body_hash, "request_log": []}
    from pymongo.errors import DuplicateKeyError
    try:
        await db[ENROLLMENTS].insert_one(dict(row))
    except DuplicateKeyError:
        again = await db[ENROLLMENTS].find_one({"barn_id": horse["barn_id"], "create_request_id": request_id}, {"_id": 0})
        if again and again.get("create_body_hash") == body_hash:
            return await _respond(db, user, again["id"])
        if again:
            raise te._changed("request_id_reused", "This request id was already used for a different enrollment.") from None
        raise te._changed("already_enrolled", "This horse already has a proposed or accepted enrollment in this program.") from None
    return await _respond(db, user, row["id"])


async def _decide_refusal(db, user, row: Dict[str, Any], horse: Dict[str, Any],
                          agrees: Optional[bool] = None) -> Optional[HTTPException]:
    """Why this person may not accept or decline ``row``, or None when they may (see ``decide_enrollment``). One rule
    for the decision route and for what the enrollment list offers them. ``agrees``: ``_owner_agrees`` already read
    for this request (the list reads it once, as leasee_grants.owner_standing asks)."""
    from core import billing_age, training_features
    from core.barn_members import person_is_current  # call time: harnesses stub core modules
    if row.get("handover_from_enrollment_id") or training_features.enabled(training_features.ENROLLMENT_HANDOVER):
        if not (agrees if agrees is not None else await _owner_agrees(db, user, horse)):
            return HTTPException(403, DECIDE_MINOR if person_is_current(user) and _is_owner(user, horse) else DECIDE_REFUSED)
        return None
    if not _is_owner(user, horse):
        return HTTPException(403, DECIDE_REFUSED)
    if not await billing_age.eligible(db, user):
        return HTTPException(403, "Accepting or declining a training commitment needs a current adult account.")
    return None


DECIDE_REFUSED = "Only the horse's owner accepts or declines its training program."
DECIDE_MINOR = ("A minor can't accept or decline training as an owner. Ask your guardian, or ask the barn to correct the "
                "age on file if it's wrong.")


async def decide_enrollment(db, user, enrollment_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """Whoever acts as the horse's owner accepts or declines the exact frozen terms.

    With ``TRAINING_FEATURES=enrollment_handover`` on (lead, 9 Nov 2026, with D1), any proposal is decided as a
    hand-over's owner side is: by someone current here who acts as the horse's owner (``_owner_agrees``: named on it,
    a person on its owner record, or a minor owner's verified guardian; known minors only, founder C26), as ending one
    asks. A lessee never decides. With it off, a hand-over still follows that rule (one sent while it was on can
    finish), and any other proposal the earlier one: a named owner who is a current adult (billing_age)."""
    te = _te()
    row = await _enrollment(db, user, enrollment_id)
    horse = await _horse(db, user, row["horse_id"])
    handover = bool(row.get("handover_from_enrollment_id"))
    refusal = await _decide_refusal(db, user, row, horse)
    if refusal:
        raise refusal
    decision = body.get("decision")
    if decision not in ("accept", "decline"):
        raise HTTPException(422, "decision must be accept or decline.")
    if te._logged(row, te.request_id_of(body.get("request_id")), te._digest(["decide", body])):
        return await _respond(db, user, enrollment_id)
    if row["state"] != PROPOSED:
        await _refuse_closed_handover(db, user, row)
        raise te._changed("not_proposed", "This enrollment was already decided.")
    if decision == "accept":
        if _terms_version(body) != row["terms_version"]:
            raise te._changed("terms_changed", "These are not the terms you were shown. Review them again.")
        program = await _program(db, user, row["program_id"])
        if program["status"] != "active":
            raise te._changed("program_archived", "This program was archived. Ask the trainer for a current one.")
        if not await _trainer_current(db, user, row["trainer_user_id"]):
            raise te._changed("trainer_not_current", "This program's trainer is no longer a current trainer here.")
        if row.get("effective_to") and row["effective_to"] < date.today().isoformat():
            raise te._changed("period_over", "This enrollment's period has already ended.")
    state = ACCEPTED if decision == "accept" else DECLINED
    changes = {"$set": {"state": state, "decided_at": te._now(), "decided_by_user_id": user.get("id"),
                        **({"live_key": "closed"} if state == DECLINED else {})}}
    if state == DECLINED and handover:   # owed with the decline (core.handover_notices)
        from core import handover_notices
        changes["$push"] = handover_notices.owe(handover_notices.DECLINED, row["id"], user.get("id"))
    if state == ACCEPTED and handover:
        # The owner's half of a hand-over (``_handover_accept``). Read from the row, not the switch, so a hand-over
        # sent while the switch was on can still finish, and never leaves two trainers.
        await _handover_accept(db, user, row, body, "owner", "decide")
    else:
        await _versioned(db, ENROLLMENTS, row, body, "decide", user, changes)
    return await _respond(db, user, enrollment_id)


END_REFUSED = "Only the horse's owner or its current trainer can end this training."
# A named owner who is a known minor (the only one acts_as_owner refuses among those named on the horse).
END_MINOR = ("A minor can't end this as an owner. Ask your guardian, or ask the barn to correct the age on file if "
             "it's wrong.")


async def _withdraws_handover(db, user, row: Dict[str, Any]) -> bool:
    """The trainer who sent a hand-over may withdraw it while it waits (lead, 9 Nov 2026, L4): the person who sent it,
    being the trainer of the training it moves from, while a current trainer here. Someone who sent it as the owner side
    withdraws as the owner side, only while they still are one; the receiving trainer as that row's trainer."""
    if not (row.get("state") == PROPOSED and row.get("handover_from_enrollment_id") and user.get("id")
            and user["id"] == row.get("proposed_by_user_id")):
        return False
    source = await db[ENROLLMENTS].find_one({"id": row["handover_from_enrollment_id"], "barn_id": row["barn_id"]},
                                            {"_id": 0, "trainer_user_id": 1})
    return bool(source) and source.get("trainer_user_id") == user["id"] and await _trainer_current(db, user, user["id"])


def _still_hands_over(row: Dict[str, Any], today: Optional[str]) -> bool:
    """Running training can still be handed over on the barn's ``today``: a start from today on can end it inside its
    own dates (``_handover_end``), which holds unless it ended before yesterday. No date read, nothing offered."""
    from datetime import timedelta
    if not today:
        return False
    yesterday = (date.fromisoformat(today) - timedelta(days=1)).isoformat()
    return not row.get("effective_to") or row["effective_to"] >= yesterday


async def _may_end_owner_or_trainer(db, user, row: Dict[str, Any], horse: Dict[str, Any],
                                    agrees: Optional[bool] = None) -> None:
    """Founder item 11a (lead session, 8 Nov 2026 ~22:29Z): "only an owner or trainer currently assigned".

    The enrollment's own trainer while they are a current trainer here (TRAINER_ROLES, so a manager who is the
    program's trainer counts). Or whoever acts as the horse's owner (leasee_grants.acts_as_owner: named
    on it, a person on its owner record, or a minor owner's guardian through a link that stands). That check refuses
    known minors only (founder C26, 2 Nov 2026), so an adult whose age isn't on file acts. Billing's self-declared age
    (billing_age.eligible) is not asked here: signup records no age for staff roles and only owners and parents can
    declare one, so it would refuse a barn owner or manager ending training on a horse they own. Barn owners,
    managers and admins are refused otherwise."""
    from core import leasee_grants
    from core.barn_members import person_is_current  # call time: harnesses stub core modules
    if user.get("id") and user["id"] == row.get("trainer_user_id") and await _trainer_current(db, user, user["id"]):
        return
    if await _withdraws_handover(db, user, row):
        return
    # As the trainer above: a suspended role or a closed account isn't current, whatever the owner standing says.
    # ``agrees``: the same question (_owner_agrees: current, and acting as owner), when the caller has asked it already.
    current = person_is_current(user)
    if (agrees if agrees is not None else current and await leasee_grants.acts_as_owner(db, user, horse)):
        return
    raise HTTPException(403, END_MINOR if current and _is_owner(user, horse) else END_REFUSED)


async def _may_end_staff_or_owner(db, user, row: Dict[str, Any], horse: Dict[str, Any]) -> None:
    """The rule with the switch off: management, the program's trainer, or the horse's owner as a current adult."""
    from core import billing_age
    try:
        _require_program_actor(user, {"trainer_user_id": row["trainer_user_id"]})
    except HTTPException:
        # Not management or this program's trainer: the horse's owner, as a current adult, may still end it.
        if not _is_owner(user, horse):
            raise
        if not await billing_age.eligible(db, user):
            raise HTTPException(403, "Ending a training commitment needs a current adult account.") from None


async def end_enrollment(db, user, enrollment_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """An enrollment ends from a date; its history stays. Who may end it: see ``_may_end_owner_or_trainer`` with
    TRAINING_FEATURES=enrollment_handover on; otherwise staff or the horse's owner."""
    from core import training_features
    te = _te()
    row = await _enrollment(db, user, enrollment_id)
    horse = await _horse(db, user, row["horse_id"])
    if training_features.enabled(training_features.ENROLLMENT_HANDOVER):
        await _may_end_owner_or_trainer(db, user, row, horse)
    else:
        await _may_end_staff_or_owner(db, user, row, horse)
    reason = te._text(body.get("reason"), "reason", 500, required=True)
    ended_on = _date(body.get("effective_to"), "effective_to", required=True)
    if te._logged(row, te.request_id_of(body.get("request_id")), te._digest(["end", body])):
        return await _respond(db, user, enrollment_id)
    if row["state"] not in (PROPOSED, ACCEPTED):
        raise te._changed("not_live", "This enrollment has already ended or was declined.")
    if ended_on < row["effective_from"]:
        raise HTTPException(422, "An enrollment cannot end before it starts.")
    if row.get("effective_to") and ended_on > row["effective_to"]:
        raise HTTPException(422, "An enrollment cannot be extended by ending it; propose a new one.")
    withdrawn = {}
    if row.get("handover_from_enrollment_id") and row["state"] == PROPOSED:   # a waiting hand-over, withdrawn
        from core import handover_notices
        withdrawn = {"$push": handover_notices.owe(handover_notices.CLOSED, handover_notices.WITHDRAWN, user.get("id"))}
    await _versioned(db, ENROLLMENTS, row, body, "end", user, {
        "$set": {"state": ENDED, "ended_from_state": row["state"], "live_key": "closed", "effective_to": ended_on, "end_reason": reason,
                 "ended_at": te._now(), "ended_by_user_id": user.get("id")}, **withdrawn})
    if row["state"] == ACCEPTED:
        await _close_pending_handovers(db, row, user.get("id"))
    return await _respond(db, user, enrollment_id)


# ---------------------------------------------------------------- hand-over (founder items 11a and 11c)

HANDOVER_REFUSED = "Only the horse's owner or its current trainer can hand over this training."
HANDOVER_MINOR = ("A minor can't hand over this training as an owner. Ask your guardian, or ask the barn to correct the age "
                  "on file if it's wrong.")


async def _owner_agrees(db, user, horse: Dict[str, Any]) -> bool:
    """May agree to a hand-over as the horse's owner now: current here, and acting as its owner (named, owner record,
    or a minor owner's guardian; known minors only, founder C26), as ending asks (``_may_end_owner_or_trainer``)."""
    from core import leasee_grants
    from core.barn_members import person_is_current  # call time: harnesses stub core modules
    return bool(user) and person_is_current(user) and await leasee_grants.acts_as_owner(db, user, horse)


async def _handover_sender(db, user, row: Dict[str, Any], horse: Dict[str, Any]) -> str:
    """``owner`` or ``trainer``: the same two people who may end it (``_may_end_owner_or_trainer``).

    The owner side is asked first: a trainer who also owns the horse chooses the new terms as its owner, so their
    hand-over needs no further owner acceptance (founder 11c: the owner accepts "unless originally the granted access
    was sent from owner")."""
    from core.barn_members import person_is_current  # call time: harnesses stub core modules
    current = person_is_current(user)
    if await _owner_agrees(db, user, horse):
        return "owner"
    if user.get("id") and user["id"] == row.get("trainer_user_id") and await _trainer_current(db, user, user["id"]):
        return "trainer"
    raise HTTPException(403, HANDOVER_MINOR if current and _is_owner(user, horse) else HANDOVER_REFUSED)


def _handover_end(source: Dict[str, Any], effective_from: str) -> str:
    """The day the replaced training ends: the day before the new one starts, inside the old one's own dates."""
    from datetime import timedelta
    ends = (date.fromisoformat(effective_from) - timedelta(days=1)).isoformat()
    if ends < source["effective_from"]:
        raise HTTPException(422, "A hand-over starts at least a day after the current training began.")
    if source.get("effective_to") and ends > source["effective_to"]:
        raise HTTPException(422, "A hand-over starts no later than the day after the current training ends.")
    return ends


async def _end_handed_over(db, source: Dict[str, Any], to_id: str, ends: str, reason: Optional[str], user,
                           request_id: str, body_hash: str, session) -> None:
    """End ``source`` at ``ends`` as handed over to ``to_id``, only if it is still running at the version read."""
    te = _te()
    now = te._now()
    result = await db[ENROLLMENTS].update_one(
        {"id": source["id"], "barn_id": source["barn_id"], "version": source["version"], "state": ACCEPTED},
        {"$set": {"state": ENDED, "ended_from_state": ACCEPTED, "live_key": "closed", "effective_to": ends, "end_reason": reason,
                  "ended_at": now, "ended_by_user_id": user.get("id"), "handed_over_to_enrollment_id": to_id,
                  "updated_at": now, "updated_by_user_id": user.get("id")},
         "$inc": {"version": 1}, "$push": te._push_log(te._log_entry(request_id, "handover", user, body_hash))},
        session=session)
    if result.modified_count != 1:
        raise te._changed("changed", "The training being handed over changed. Review it again.")
    await _close_pending_handovers(db, source, user.get("id"), session=session)   # the finished one is accepted, so it stays


HANDOVER_STALE = "The training it would hand over from has ended."
# Lead, 9 Nov 2026 (L3): a hand-over never back-dates the old enrollment's end. Once its start date has passed it
# can't finish, so it is closed, which frees the horse's place in the program for one sent again with a new date.
START_PASSED = "This hand-over's start date has passed. Send it again with a new date."
# Lead, 9 Nov 2026: a refusal must name someone who can act, and a receiving trainer can't send a hand-over (only
# the owner side or the current trainer can), so they read who may.
START_PASSED_RECEIVING = ("This hand-over's start date has passed. Ask the owner or current trainer to send it again "
                          "with a new date.")
HANDOVER_START_PASSED = "The hand-over's start date passed before both sides agreed."


async def _start_passed(db, user, row: Dict[str, Any]) -> HTTPException:
    """The refusal in words for whoever reads it: "send it again" for someone who may send this hand-over (as
    ``_handover_sender`` decides: the owner side, or the current trainer of the training it moves from, who may also be
    the trainer it moves to), "ask the owner or current trainer" for anyone else."""
    source = await db[ENROLLMENTS].find_one({"barn_id": row["barn_id"], "id": row.get("handover_from_enrollment_id")}, {"_id": 0})
    if not source or source["state"] != ACCEPTED:
        # Its training has ended since (a later hand-over, or someone ended it): nothing can be sent again from it, so
        # a retry reads what a fresh acceptance would.
        return _te()._changed("handover_source_ended", "The training this hands over from has already ended.")
    horse = await db.horses.find_one({"id": row.get("horse_id"), "barn_id": row["barn_id"]}, {"_id": 0})
    may_send = False
    if horse:
        try:
            await _handover_sender(db, user, source, horse)
            may_send = True
        except HTTPException:
            pass
        except Exception:   # a read that failed: the words that send no one to act on a guess, never a 500
            logger.exception("hand-over %s: who may send it again could not be read", row.get("id"))
    return _te()._changed("start_passed", START_PASSED if may_send else START_PASSED_RECEIVING)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


async def _barn_doc(db, barn_id: Optional[str]) -> Optional[Dict[str, Any]]:
    from core.tenancy import find_barn_doc  # call time: harnesses stub core modules
    return await find_barn_doc(db, barn_id)


async def _today(db, barn_id: Optional[str]) -> str:
    """The barn's date (its time zone, default America/New_York), the day its people read a start date by.

    The barn is read here, not through barn_clock.barn_settings, which answers {} when the read fails: the default
    zone would then make "today" a day early for a barn east of it, and a passed start could still finish."""
    from core import barn_clock
    try:
        barn = await _barn_doc(db, barn_id) or {}
    except Exception:
        logger.exception("barn %s: its date could not be read; the hand-over or enrollment change is refused", barn_id)
        raise HTTPException(503, {"code": "barn_date_unavailable",
                                  "message": "The barn's date can't be read right now. Try again in a moment."}) from None
    return _utc_now().astimezone(barn_clock.zone_for(barn.get("timezone"))).date().isoformat()


async def _close_passed_handovers(db, horse: Dict[str, Any], program_id: str, today: str, by: Optional[str]) -> None:
    """Hand-overs of this horse into this program still waiting with a start already passed can't finish (L3); close
    them, so the place they hold there doesn't refuse a new hand-over or proposal. They never ran, so closing one
    before a later refusal in the same request loses nothing. ``by``: whoever's request closed them."""
    await db[ENROLLMENTS].update_many({"barn_id": horse["barn_id"], "horse_id": horse["id"], "program_id": program_id,
                                       "handover_from_enrollment_id": {"$ne": None}, "state": PROPOSED,
                                       "effective_from": {"$lt": today}}, _passed_close(by))


def _passed_close(by: Optional[str]) -> Dict[str, Any]:
    """Close a hand-over whose start has passed, owing the notice that says so (core.handover_notices)."""
    from core import handover_notices
    return {**_stale_update(HANDOVER_START_PASSED, "start_passed"),
            "$push": handover_notices.owe(handover_notices.CLOSED, handover_notices.START, by)}


def _source_close(by: Optional[str]) -> Dict[str, Any]:
    """Close a hand-over whose old training has stopped running, owing the notice that says so."""
    from core import handover_notices
    return {**_stale_update(), "$push": handover_notices.owe(handover_notices.CLOSED, handover_notices.SOURCE, by)}


async def _refuse_closed_handover(db, user, row: Dict[str, Any]) -> None:
    """A hand-over closed because its start passed says so again on a retry, not "already decided": no one decided it.
    Read from ``closed_code``, which only the hand-over closes write (an end reason is text a person may type)."""
    if row.get("closed_code") == "start_passed":
        raise await _start_passed(db, user, row)


async def _close_pending_handovers(db, source: Dict[str, Any], by: Optional[str], session=None) -> None:
    """Close the hand-overs still waiting on ``source``, which has just stopped running: none can finish now, and
    each would otherwise keep the horse's live place in its program. ``by``: whoever's request stopped it."""
    query = {"barn_id": source["barn_id"], "handover_from_enrollment_id": source["id"], "state": PROPOSED}
    await db[ENROLLMENTS].update_many(query, _source_close(by), session=session)


def _stale_update(reason: str = HANDOVER_STALE, code: str = "handover_source_ended") -> Dict[str, Any]:
    now = _te()._now()
    return {"$set": {"state": ENDED, "ended_from_state": PROPOSED, "live_key": "closed", "end_reason": reason,
                     "closed_code": code, "ended_at": now, "updated_at": now}, "$inc": {"version": 1}}


async def _handover_accept(db, user, row: Dict[str, Any], body: Dict[str, Any], side: str, op: str) -> None:
    """One side's acceptance of a hand-over (lead ruling 9 Nov 2026): ``owner`` (11c) or ``trainer`` (the trainer of
    the program it moves to). The second acceptance finishes it: the new enrollment is accepted and the old one ends
    the day before, in one transaction. Callers have checked who, the decision, the terms and the dates."""
    te = _te()
    source = await db[ENROLLMENTS].find_one({"barn_id": row["barn_id"], "id": row["handover_from_enrollment_id"]}, {"_id": 0})
    if not source or source["state"] != ACCEPTED:
        # It can never finish now; close it so it stops holding the horse's live place in its program. Asked before
        # "already accepted", so a side that agreed earlier closes it too.
        await db[ENROLLMENTS].update_one({"id": row["id"], "barn_id": row["barn_id"], "version": row["version"], "state": PROPOSED},
                                         _source_close(user.get("id")))
        raise te._changed("handover_source_ended", "The training this hands over from has already ended.")
    today = await _today(db, row["barn_id"])
    if row["effective_from"] < today:
        # Either side: once the start has passed, the second acceptance would be refused, so none can finish it. Closed
        # here as above, and asked before "already accepted" for the same reason. Not tied to the version read: at any
        # version a proposal whose start has passed is closed.
        await db[ENROLLMENTS].update_one({"id": row["id"], "barn_id": row["barn_id"], "state": PROPOSED,
                                          "effective_from": {"$lt": today}}, _passed_close(user.get("id")))
        raise await _start_passed(db, user, row)
    if row.get(f"{side}_accepted_at"):
        raise te._changed("already_accepted", "This side has already accepted the hand-over. It waits for the other side.")
    ends = _handover_end(source, row["effective_from"])
    now = te._now()
    sets = {f"{side}_accepted_at": now, f"{side}_accepted_by_user_id": user.get("id")}
    finishes = bool(row.get(("trainer" if side == "owner" else "owner") + "_accepted_at"))
    lapsed = False
    if finishes and side == "trainer":
        # The owner's agreement stands only while whoever gave it still may: the horse may have been sold, their
        # account closed or a guardian link lapsed. If not, the trainer's agreement is kept and it waits for the owner.
        # (The other way round, the owner's acceptance asks that the receiving trainer is still current.) The users row
        # shows their home barn only, so membership here is asked too: someone who reached this barn by a facility
        # membership that has since been suspended or ended can't make a request here, so their agreement lapses.
        from core.barn_members import ANY_ROLE, members  # call time: harnesses stub core modules
        agreed_id = row.get("owner_accepted_by_user_id")
        agreed_by = await db.users.find_one({"id": agreed_id}, {"_id": 0}) if agreed_id else None
        horse = await db.horses.find_one({"id": row["horse_id"], "barn_id": row["barn_id"]}, {"_id": 0})
        here = bool(agreed_by) and agreed_id in await members(db, row["barn_id"], ANY_ROLE, only=[agreed_id])
        if not (here and horse and await _owner_agrees(db, agreed_by, horse)):
            sets.update({"owner_accepted_at": None, "owner_accepted_by_user_id": None})
            finishes = False
            lapsed = True
    from core import handover_notices
    if not finishes:
        # Whoever owns the horse now is asked, since the agreement it held no longer stands (core.handover_notices).
        await _versioned(db, ENROLLMENTS, row, body, op, user, {"$set": sets, **({"$push": handover_notices.owe(
            handover_notices.OWNER_NEEDED, f"v{row['version']}", user.get("id"), ("owner",))} if lapsed else {})})
        return
    sets.update({"state": ACCEPTED, "decided_at": now, "decided_by_user_id": user.get("id")})
    finished = handover_notices.owe(handover_notices.HANDED_OVER, row["id"], user.get("id"))

    async def apply(session):
        await _versioned(db, ENROLLMENTS, row, body, op, user, {"$set": sets, "$push": dict(finished)}, session=session)
        await _end_handed_over(db, source, row["id"], ends, row.get("handover_reason"), user,
                               te.request_id_of(body.get("request_id")), te._digest([op, "handover", body]), session)
    await _transaction(db, apply)


HANDOVER_TRAINER_ONLY = "Only the trainer of the program it moves to accepts or declines this hand-over."


async def trainer_decide_handover(db, user, enrollment_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """The receiving program's trainer accepts or declines a hand-over into their program (lead ruling 9 Nov 2026:
    no trainer is handed a horse without agreeing). Read from the row, not the switch, as the owner's half is."""
    te = _te()
    row = await _enrollment(db, user, enrollment_id)
    if not (row.get("handover_from_enrollment_id") and user.get("id") and user["id"] == row.get("trainer_user_id")
            and await _trainer_current(db, user, user["id"])):
        raise HTTPException(403, HANDOVER_TRAINER_ONLY)
    decision = body.get("decision")
    if decision not in ("accept", "decline"):
        raise HTTPException(422, "decision must be accept or decline.")
    if te._logged(row, te.request_id_of(body.get("request_id")), te._digest(["handover_decide", body])):
        return await _respond(db, user, enrollment_id)
    if row["state"] != PROPOSED:
        await _refuse_closed_handover(db, user, row)
        raise te._changed("not_proposed", "This hand-over was already decided.")
    if decision == "decline":
        from core import handover_notices
        await _versioned(db, ENROLLMENTS, row, body, "handover_decide", user, {"$set": {
            "state": DECLINED, "live_key": "closed", "decided_at": te._now(), "decided_by_user_id": user.get("id")},
            "$push": handover_notices.owe(handover_notices.DECLINED, row["id"], user.get("id"))})
        return await _respond(db, user, enrollment_id)
    if _terms_version(body) != row["terms_version"]:
        raise te._changed("terms_changed", "These are not the terms you were shown. Review them again.")
    program = await _program(db, user, row["program_id"])
    if program["status"] != "active":
        raise te._changed("program_archived", "This program was archived.")
    if row.get("effective_to") and row["effective_to"] < date.today().isoformat():
        raise te._changed("period_over", "This enrollment's period has already ended.")
    await _handover_accept(db, user, row, body, "trainer", "handover_decide")
    return await _respond(db, user, enrollment_id)


async def _transaction(db, callback):
    """Run ``callback(session)`` in one transaction; refusals pass through."""
    from pymongo.errors import DuplicateKeyError, PyMongoError
    from pymongo.read_concern import ReadConcern
    from pymongo.write_concern import WriteConcern
    try:
        async with await db.client.start_session() as session:
            return await session.with_transaction(callback, read_concern=ReadConcern("snapshot"),
                                                  write_concern=WriteConcern("majority"), max_commit_time_ms=10000)
    except (HTTPException, DuplicateKeyError):
        raise
    except PyMongoError:
        raise HTTPException(503, {"code": "handover_unavailable", "message": (
            "The hand-over needs checking. Reload the horse's training, then retry with the same request id.")}) from None


async def _handover_response(db, user, from_id: str, to_id: str) -> Dict[str, Any]:
    return {"from": await _respond(db, user, from_id), "to": await _respond(db, user, to_id)}


async def handover_options(db, user, enrollment_id: str) -> Dict[str, Any]:
    """The programs this running training could be handed over to (D2), for someone who may send that hand-over
    (``_handover_sender``): published programs here other than its own, whose trainer is a current trainer here, that
    the horse holds no live place in. Each with its terms, as the sender chooses them and the owner side agrees to
    them. Sending still checks everything again."""
    from core.barn_members import members
    te = _te()
    row = await _enrollment(db, user, enrollment_id)
    horse = await _horse(db, user, row["horse_id"])
    await _handover_sender(db, user, row, horse)
    if row["state"] != ACCEPTED:
        raise te._changed("not_running", "Only training that is running can be handed over.")
    today = await _today(db, row["barn_id"])
    if not _still_hands_over(row, today):
        raise te._changed("period_over", "This training has already ended, so it can't be handed over.")
    programs = await db[PROGRAMS].find({"barn_id": row["barn_id"], "status": "active", "id": {"$ne": row["program_id"]}},
                                       {"_id": 0}).sort([("created_at", 1), ("id", 1)]).to_list(200)
    # A waiting hand-over whose start has passed holds no place: sending closes it first (_close_passed_handovers).
    held = {r["program_id"] for r in await db[ENROLLMENTS].find(
        {"barn_id": row["barn_id"], "horse_id": row["horse_id"], "live_key": "live"},
        {"_id": 0, "program_id": 1, "state": 1, "handover_from_enrollment_id": 1, "effective_from": 1}).to_list(200)
        if not (r["state"] == PROPOSED and r.get("handover_from_enrollment_id") and r["effective_from"] < today)}
    trainers = await members(db, row["barn_id"], TRAINER_ROLES, only=sorted({p["trainer_user_id"] for p in programs}))
    names = await _trainer_names(db, programs)
    return {"enrollment_id": row["id"], "items": [
        {"id": p["id"], "terms_version": p["terms_version"], "terms": p["terms"], "trainer_name": names.get(p["trainer_user_id"])}
        for p in programs if p["trainer_user_id"] in trainers and p["id"] not in held]}


async def handover_enrollment(db, user, enrollment_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """Hand a running enrollment over to another published program (founder item 11c; lead ruling 9 Nov 2026).

    Two sides must agree: the owner (11c) and the trainer of the program it moves to. The sender's own side counts
    as agreed: the owner side when it sends, the receiving trainer when they send (a trainer moving the horse to
    another of their own programs). The new enrollment is a proposal naming the old one until both have agreed, in
    either order (``decide_enrollment`` for the owner, ``trainer_decide_handover`` for the trainer). Then it is
    accepted and the old one ends the day before, in one transaction. A decline by either side changes nothing.
    Until then the old one runs untouched; like any enrollment proposal, a hand-over has no expiry, but once its start
    date has passed it can't finish (lead, 9 Nov 2026, L3: never back-date the old end) and is closed."""
    te = _te()
    row = await _enrollment(db, user, enrollment_id)
    horse = await _horse(db, user, row["horse_id"])
    sender = await _handover_sender(db, user, row, horse)
    request_id = te.request_id_of(body.get("request_id"))
    body_hash = te._digest(["handover", row["id"], body])
    prior = await db[ENROLLMENTS].find_one({"barn_id": row["barn_id"], "create_request_id": request_id}, {"_id": 0})
    if prior:  # an exact replay returns what the first call made, whatever changed since
        if prior.get("create_body_hash") != body_hash:
            raise te._changed("request_id_reused", "This request id was already used for a different change.")
        return await _handover_response(db, user, row["id"], prior["id"])
    version = te._version(body)
    reason = te._text(body.get("reason"), "reason", 500, required=True)
    program = await _program(db, user, body.get("program_id"))
    if row["state"] != ACCEPTED:
        raise te._changed("not_running", "Only training that is running can be handed over.")
    if version != row["version"]:
        raise te._changed("changed", "This record changed. Review it again.")
    if program["id"] == row["program_id"]:
        raise HTTPException(422, "Choose another program to hand over to.")
    if program["status"] != "active":
        raise te._changed("program_not_active", "This program is a draft or archived. Choose a published program.")
    if not await _trainer_current(db, user, program["trainer_user_id"]):
        raise te._changed("trainer_not_current", "This program's trainer is no longer a current trainer here.")
    if _terms_version(body) != program["terms_version"]:
        raise te._changed("terms_changed", "The program's terms changed. Review them again.", program_view(program))
    effective_from, effective_to = _period(body)
    if effective_to and effective_to < date.today().isoformat():
        raise te._changed("period_over", "This period has already ended.")
    today = await _today(db, row["barn_id"])
    if effective_from < today:   # a hand-over both sides agree to at once would back-date the old end (L3)
        raise HTTPException(422, "A hand-over starts today or later, by the barn's date.")
    ends = _handover_end(row, effective_from)
    await _close_passed_handovers(db, horse, program["id"], today, user.get("id"))
    await _refuse_overlap(db, horse, program["id"], effective_from, effective_to)
    await _enrollment_indexes(db)
    now = te._now()
    # The sender's own agreement counts: the owner side's (11c), or the receiving trainer's when they send it.
    accepted = {side: {f"{side}_accepted_at": now, f"{side}_accepted_by_user_id": user.get("id")}
                for side, agrees in (("owner", sender == "owner"), ("trainer", user.get("id") == program["trainer_user_id"]))
                if agrees}
    both = len(accepted) == 2
    from core import handover_notices
    new_id = te._new("ten")
    # Owed with the insert (core.handover_notices): finished at once, or sent, asking the sides yet to agree.
    owed = (handover_notices.entry(handover_notices.HANDED_OVER, new_id, user.get("id")) if both else
            handover_notices.entry(handover_notices.SENT, new_id, user.get("id"),
                                   tuple(side for side in ("owner", "trainer") if side not in accepted)))
    new = {"id": new_id, "barn_id": row["barn_id"], "version": 1, "horse_id": horse["id"], "program_id": program["id"],
           "terms_version": program["terms_version"], "terms": program["terms"], "trainer_user_id": program["trainer_user_id"],
           "state": ACCEPTED if both else PROPOSED, "live_key": "live",
           "effective_from": effective_from, "effective_to": effective_to, "proposed_at": now, "proposed_by_user_id": user.get("id"),
           "handover_from_enrollment_id": row["id"], "handover_reason": reason,
           "create_request_id": request_id, "create_body_hash": body_hash, "request_log": [], "notice_outbox": [owed],
           **accepted.get("owner", {}), **accepted.get("trainer", {}),
           **({"decided_at": now, "decided_by_user_id": user.get("id")} if both else {})}
    from pymongo.errors import DuplicateKeyError
    try:
        if both:
            async def apply(session):
                await db[ENROLLMENTS].insert_one(dict(new), session=session)
                await _end_handed_over(db, row, new["id"], ends, reason, user, request_id, body_hash, session)
            await _transaction(db, apply)
        else:
            await db[ENROLLMENTS].insert_one(dict(new))
    except DuplicateKeyError:
        again = await db[ENROLLMENTS].find_one({"barn_id": row["barn_id"], "create_request_id": request_id}, {"_id": 0})
        if again and again.get("create_body_hash") == body_hash:
            return await _handover_response(db, user, row["id"], again["id"])
        if again:
            raise te._changed("request_id_reused", "This request id was already used for a different change.") from None
        raise te._changed("already_enrolled", "This horse already has a proposed or accepted enrollment in that program.") from None
    return await _handover_response(db, user, row["id"], new["id"])
