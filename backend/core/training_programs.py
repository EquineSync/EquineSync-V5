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

from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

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
    if kind == "delegate" and not (decision == "discard" and row.get("draft_by_user_id") == user.get("id")):
        raise HTTPException(403, "Only the trainer applies draft terms; a delegate may discard their own draft.")
    if te._logged(row, te.request_id_of(body.get("request_id")), te._digest(["draft_terms", body])):
        return program_view(row)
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
            "handover_from_enrollment_id", "handed_over_to_enrollment_id", "handover_reason"]
    if staff:
        keys += ["trainer_user_id", "proposed_by_user_id", "decided_by_user_id", "ended_by_user_id"]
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


async def enrollments_view(db, user, horse_id: str) -> Dict[str, Any]:
    te = _te()
    horse = await _horse(db, user, horse_id)
    staff = te.is_staff(user)
    if not staff and not _is_owner(user, horse):
        raise HTTPException(404, "Horse not found")
    scope: Dict[str, Any] = {}
    delegators = await _delegated_trainers(db, user)
    if delegators and not _is_owner(user, horse):  # a trainer's delegate reads only that trainer's enrollments
        scope = {"trainer_user_id": {"$in": sorted(delegators)}}
    rows = await db[ENROLLMENTS].find({"barn_id": horse["barn_id"], "horse_id": horse["id"], **scope}, {"_id": 0}
                                      ).sort([("proposed_at", 1), ("id", 1)]).to_list(200)
    names = await _trainer_names(db, rows)
    return {"horse_id": horse["id"], "items": [enrollment_view(r, staff=staff, trainer_names=names) for r in rows],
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


async def decide_enrollment(db, user, enrollment_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """A current owner of the horse, who is a current adult, accepts or declines the exact frozen terms."""
    from core import billing_age
    te = _te()
    row = await _enrollment(db, user, enrollment_id)
    horse = await _horse(db, user, row["horse_id"])
    if not _is_owner(user, horse):
        raise HTTPException(403, "Only the horse's owner accepts or declines its training program.")
    decision = body.get("decision")
    if decision not in ("accept", "decline"):
        raise HTTPException(422, "decision must be accept or decline.")
    if not await billing_age.eligible(db, user):
        raise HTTPException(403, "Accepting or declining a training commitment needs a current adult account.")
    if te._logged(row, te.request_id_of(body.get("request_id")), te._digest(["decide", body])):
        return await _respond(db, user, enrollment_id)
    if row["state"] != PROPOSED:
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
    if state == ACCEPTED and row.get("handover_from_enrollment_id"):
        # A trainer's hand-over: accepting it ends the training it replaces the day before, in the same step. Read
        # from the row, not the switch, so a proposal sent while the switch was on never leaves two trainers.
        source = await db[ENROLLMENTS].find_one({"barn_id": row["barn_id"], "id": row["handover_from_enrollment_id"]}, {"_id": 0})
        if not source or source["state"] != ACCEPTED:
            raise te._changed("handover_source_ended",
                              "The training this hands over from has already ended. Ask the trainer for a new proposal.")
        ends = _handover_end(source, row["effective_from"])

        async def apply(session):
            await _versioned(db, ENROLLMENTS, row, body, "decide", user, changes, session=session)
            await _end_handed_over(db, source, row["id"], ends, row.get("handover_reason"), user,
                                   te.request_id_of(body.get("request_id")), te._digest(["handover_accept", body]), session)
        await _transaction(db, apply)
    else:
        await _versioned(db, ENROLLMENTS, row, body, "decide", user, changes)
    return await _respond(db, user, enrollment_id)


END_REFUSED = "Only the horse's owner or its current trainer can end this training."
# A named owner who is a known minor (the only one acts_as_owner refuses among those named on the horse).
END_MINOR = ("A minor can't end this as an owner. Ask your guardian, or ask the barn to correct the age on file if "
             "it's wrong.")


async def _may_end_owner_or_trainer(db, user, row: Dict[str, Any], horse: Dict[str, Any]) -> None:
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
    # As the trainer above: a suspended role or a closed account isn't current, whatever the owner standing says.
    current = person_is_current(user)
    if current and await leasee_grants.acts_as_owner(db, user, horse):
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
    await _versioned(db, ENROLLMENTS, row, body, "end", user, {
        "$set": {"state": ENDED, "ended_from_state": row["state"], "live_key": "closed", "effective_to": ended_on, "end_reason": reason,
                 "ended_at": te._now(), "ended_by_user_id": user.get("id")}})
    return await _respond(db, user, enrollment_id)


# ---------------------------------------------------------------- hand-over (founder items 11a and 11c)

HANDOVER_REFUSED = "Only the horse's owner or its current trainer can hand over this training."
HANDOVER_MINOR = ("A minor can't hand over this training as an owner. Ask your guardian, or ask the barn to correct the age "
                  "on file if it's wrong.")


async def _handover_sender(db, user, row: Dict[str, Any], horse: Dict[str, Any]) -> str:
    """``owner`` or ``trainer``: the same two people who may end it (``_may_end_owner_or_trainer``).

    The owner side is asked first: a trainer who also owns the horse chooses the new terms as its owner, so their
    hand-over is accepted at once (founder 11c: the owner accepts "unless originally the granted access was sent from
    owner")."""
    from core import leasee_grants
    from core.barn_members import person_is_current  # call time: harnesses stub core modules
    current = person_is_current(user)
    if current and await leasee_grants.acts_as_owner(db, user, horse):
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


async def handover_enrollment(db, user, enrollment_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """Hand a running enrollment over to another published program (founder item 11c, lead plan 8 Nov 2026).

    Sent by the owner side, the new enrollment is accepted at once and the old one ends the day before, in one
    transaction. Sent by the enrollment's trainer, the new one is a proposal naming the old one; the old one runs on
    until the owner accepts (``decide_enrollment`` ends it then, in the same step) or declines (nothing changes)."""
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
    ends = _handover_end(row, effective_from)
    await _refuse_overlap(db, horse, program["id"], effective_from, effective_to)
    await _enrollment_indexes(db)
    now = te._now()
    new = {"id": te._new("ten"), "barn_id": row["barn_id"], "version": 1, "horse_id": horse["id"], "program_id": program["id"],
           "terms_version": program["terms_version"], "terms": program["terms"], "trainer_user_id": program["trainer_user_id"],
           "state": ACCEPTED if sender == "owner" else PROPOSED, "live_key": "live",
           "effective_from": effective_from, "effective_to": effective_to, "proposed_at": now, "proposed_by_user_id": user.get("id"),
           "handover_from_enrollment_id": row["id"], "handover_reason": reason,
           "create_request_id": request_id, "create_body_hash": body_hash, "request_log": [],
           **({"decided_at": now, "decided_by_user_id": user.get("id")} if sender == "owner" else {})}
    from pymongo.errors import DuplicateKeyError
    try:
        if sender == "owner":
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
