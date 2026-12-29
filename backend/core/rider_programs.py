"""FF-16-R001. Trainer-owned curricula and pinned rider enrollments."""

from datetime import datetime, timezone
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator
from pymongo.errors import PyMongoError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from core import (
    minor_contact_restrictions,
    minor_safety,
    rider_access,
    rider_billing,
    rider_profile,
    rider_program_starters,
    student_reach,
    training_features,
)
from core.barn_members import person_is_current
from core.billing_responsibility import member_in_context
from core.communication_commands import fingerprint, request_key
from core.permissions import require_permission
from core.student_contact_authority import Store, current_actor, fence
from core.tenancy import barn_filter, resolve_barn_id

Key = Annotated[str, StringConstraints(strict=True, pattern=r"^[a-zA-Z0-9_-]{1,100}$")]
Name = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=160)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Step(Input):
    id: Key
    name: Name
    category: Literal["riding", "care", "grooming", "tack_management"]


class Level(Input):
    id: Key
    name: Name
    steps: list[Step] = Field(min_length=1, max_length=40)


class Definition(Input):
    name: Name
    discipline: Name
    details: str = Field(default="", max_length=2000)
    levels: list[Level] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def check_structure(self):
        steps = [s for level in self.levels for s in level.steps]
        if (
            len({level.id for level in self.levels}) != len(self.levels)
            or len({s.id for s in steps}) != len(steps)
            or not {"care", "grooming", "tack_management"} <= {s.category for s in steps}
        ):
            raise ValueError("Invalid program structure")
        return self


class Command(Input):
    request_id: Key
    expected_version: int = Field(ge=0)


class SaveDefinition(Command):
    definition: Definition


class CopyStarter(Command):
    starter_id: Key
    starter_version: int = Field(ge=1)


class Enroll(Command):
    enrollment_id: Key | None = None
    program_id: Key
    revision: int = Field(ge=1)
    level_id: Key


class Mark(Command):
    enrollment_id: Key
    step_id: Key


class Advance(Command):
    enrollment_id: Key
    level_id: Key


def enabled():
    return training_features.enabled(training_features.PRACTICE) and training_features.enabled(
        training_features.RIDER_PROGRAMS
    )


def denied():
    raise HTTPException(404, "Not found", headers={"Cache-Control": "private, no-store"})


def changed():
    raise HTTPException(409, "This record changed. Refresh before saving.")


def _stamp():
    return datetime.now(timezone.utc).isoformat()


async def _principal(store, user, *, writing=False):
    """Check both active-barn role resolution and the durable facility membership."""
    try:
        person = await member_in_context(store, user, user["id"])
        if (
            person["role"] != user["role"]
            or not person_is_current(person)
            or not rider_profile._active_person(person)
            or person.get("deleted_at")
        ):
            denied()
        witnesses = await current_actor(store, user, resolve_barn_id(user), "facility")
        if writing:
            if person["role"] != "trainer":
                denied()
            require_permission(person, "training:write")
            for collection, row in witnesses:
                await fence(store, collection, row)
        return person
    except HTTPException:
        denied()


async def _rider(store, user, rider_id):
    rows = await store.riders.find(barn_filter(user, {"id": rider_id})).to_list(2)
    if len(rows) != 1 or not rider_access.is_live_record(rows[0]):
        denied()
    return rows[0]


async def _student(store, rider):
    sid = rider.get("student_profile_id")
    if not sid:
        return None
    # Never route an old enrollment through an ambiguous or moved profile link.
    rows = await store.student_profiles.find({"id": sid}).to_list(2)
    if (
        len(rows) != 1
        or rows[0].get("barn_id") != rider["barn_id"]
        or not rider_access.is_live_record(rows[0])
    ):
        denied()
    return rows[0]


async def _trainer_contact(store, trainer, rider, student):
    if student and not await rider_access.adult_on_every_record(store, rider):
        violations = await minor_contact_restrictions.find_violations(
            store,
            actor_user=trainer,
            resolved=[{"student_profile_id": student["id"], "user_id": student.get("linked_user_id")}],
        )
        if violations:
            denied()


def _owns_profile(person, student):
    if not student:
        return False
    linked = student.get("linked_user_id")
    return linked == person["id"] or (not linked and person.get("student_profile_id") == student["id"])


async def _protect_minor_self(store, person, rider, student):
    if _owns_profile(person, student) and (
        minor_safety.minor_status_for_student(person) in {"under_13", "minor_13_to_17"}
        or not await rider_access.adult_on_every_record(store, rider)
    ):
        denied()


async def _family(store, person, rider, student):
    if not student:
        return False
    if _owns_profile(person, student):
        return True  # _protect_minor_self already resolved age on the current records.
    # A minor's guardian, and an adult rider's until the rider has taken over the billing (core.rider_billing): turning
    # 18 changes only the rider's messages with their trainer. An age that can't be read is refused, as before.
    if minor_safety.minor_status_for_student(student) not in {"minor_13_to_17", "under_13", "adult"}:
        return False
    now = datetime.now(timezone.utc)
    pairs = await minor_safety.load_verified_guardian_linked_students(
        store, barn_id=rider["barn_id"], guardian_user_id=person["id"], authority_as_of=now
    )
    for pair in pairs:
        link = pair["guardian_link"]
        if (
            pair["student"]["id"] == student["id"]
            and link.get("consent_status") == "granted"
            and not link.get("revoked_at")
            and not minor_safety._link_failure_reason(
                link,
                student=student,
                barn_id=rider["barn_id"],
                workflow=minor_safety.WORKFLOW_LESSON_READY,
                required_scope=minor_safety.AUTHORITY_SCOPE_LESSON_PARTICIPATION,
                as_of=now,
            )
        ):
            return await rider_billing.guardian_keeps(store, rider["barn_id"], student, person["id"])
    return False


def _subject(rider):
    return {
        "barn_id": rider["barn_id"],
        "rider_id": rider["id"],
        "student_id": rider.get("student_profile_id"),
        "owner_id": rider.get("trainer_id"),
    }


async def _current(store, rider):
    pointer = await store.rider_program_current.find_one(
        {"_id": fingerprint([rider["barn_id"], rider["id"]])}
    )
    if not pointer:
        return None
    row = await store.rider_program_enrollments.find_one(
        {
            "_id": pointer["enrollment_id"],
            "barn_id": rider["barn_id"],
            "rider_id": rider["id"],
            "ended_at": None,
        }
    )
    if not row:
        denied()
    return row


async def _view(store, row):
    rev = await store.rider_program_revisions.find_one(
        {
            "_id": fingerprint([row["program_id"], row["revision"]]),
            "barn_id": row["barn_id"],
            "owner_id": row["owner_id"],
        }
    )
    if not rev:
        denied()
    return {
        **{
            k: row[k]
            for k in (
                "program_id",
                "revision",
                "level_id",
                "version",
                "marks",
                "events",
                "ended_at",
                "previous_id",
                "trainer_name",
            )
        },
        "id": row["_id"],
        "definition": rev["definition"],
    }


async def progress(db, user, rider_id, *, previous=None):
    if not enabled():
        denied()
    async with await db.client.start_session(snapshot=True) as session:
        store = Store(db, session)
        person = await _principal(store, user)
        # Match the profile entry boundary, then independently test the actual relationship.
        try:
            await rider_profile._reader_rider(
                store, person, rider_id, staff_roles=rider_access.RIDER_MANAGE_ROLES
            )
        except HTTPException as error:
            if error.status_code == 503:  # it couldn't be checked, which isn't "not found"
                raise
            denied()
        rider = await _rider(store, person, rider_id)
        student = await _student(store, rider)
        await _protect_minor_self(store, person, rider, student)
        manages = person["role"] == "trainer" and person["id"] == rider.get("trainer_id")
        if manages:
            require_permission(person, "training:write")
        elif not await _family(store, person, rider, student):
            denied()
        subject = _subject(rider)
        if previous:
            row = await store.rider_program_enrollments.find_one(
                {"_id": previous, **subject, "ended_at": {"$ne": None}}
            )
            if not row:
                denied()
        else:
            row = await _current(store, rider)
            if row and any(row.get(k) != v for k, v in subject.items()):
                row = None
        if row or manages:
            trainer = (
                person
                if manages
                else await _principal(
                    store, {"barn_id": rider["barn_id"], "id": rider["trainer_id"], "role": "trainer"}
                )
            )
            await _trainer_contact(store, trainer, rider, student)
            if row:
                await _owned_program(store, trainer, row["program_id"])
        if previous:
            return await _view(store, row)
        return {"can_manage": manages, "current": await _view(store, row) if row else None}


async def catalog(db, user):
    if not enabled() or user.get("role") != "trainer":
        denied()
    async with await db.client.start_session(snapshot=True) as session:
        store = Store(db, session)
        person = await _principal(store, user)
        require_permission(person, "training:write")
        return {
            "starters": rider_program_starters.available(),
            "programs": [
                row
                async for row in store.rider_program_definitions.find(
                    barn_filter(user, {"owner_id": user["id"]}),
                    {"_id": 0, "program_id": 1, "revision": 1, "definition": 1},
                ).sort("program_id", 1)
            ],
        }


async def _owned_program(store, owner, program_id):
    row = await store.rider_program_definitions.find_one(
        barn_filter(owner, {"_id": program_id, "owner_id": owner["id"]})
    )
    if not row:
        denied()
    return row


async def _definition(store, owner, pid, command, action, at):
    scope = barn_filter(owner, {"owner_id": owner["id"]})
    source = None
    if action in {"create", "copy"}:
        if command.expected_version != 0:
            changed()
    else:
        current = await _owned_program(store, owner, pid)
        if current["revision"] != command.expected_version:
            changed()
        source = current.get("starter_source")
    if action == "copy":
        snapshot = rider_program_starters.definition(command.starter_id, command.starter_version)
        if snapshot is None:
            denied()
        definition = Definition.model_validate(snapshot)
        source = {"id": command.starter_id, "version": command.starter_version}
    else:
        definition = command.definition
    number = command.expected_version + 1
    row = {
        **scope,
        "program_id": pid,
        "revision": number,
        "definition": definition.model_dump(),
        "starter_source": source,
        "by": owner["id"],
        "at": at,
    }
    await store.rider_program_revisions.insert_one({**row, "_id": fingerprint([pid, number])})
    if action == "revise":
        result = await store.rider_program_definitions.replace_one(
            {"_id": pid, **scope, "revision": command.expected_version}, {**row, "_id": pid}
        )
        if result.matched_count != 1:
            changed()
    else:
        await store.rider_program_definitions.insert_one({**row, "_id": pid})
    return {"program_id": pid, "revision": number}


async def _assignment(store, owner, rider, action, command, at, new_id):
    subject = _subject(rider)
    old = await _current(store, rider)
    current = old if old and all(old.get(k) == v for k, v in subject.items()) else None
    if (current["_id"] if current else None) != command.enrollment_id or (
        current["version"] if current else 0
    ) != command.expected_version:
        changed()
    event = {"at": at, "by": owner["id"], "trainer_name": owner.get("full_name") or "Trainer"}
    if action == "enroll":
        program = await _owned_program(store, owner, command.program_id)
        if command.revision != program["revision"]:
            changed()
        if command.level_id not in [level["id"] for level in program["definition"]["levels"]]:
            raise HTTPException(422, "Choose a level in this revision.")
        if old:
            await store.rider_program_enrollments.update_one(
                {"_id": old["_id"]},
                {"$set": {"ended_at": at}, "$push": {"events": {**event, "kind": "ended"}}},
            )
        row = {
            **subject,
            "_id": new_id,
            "program_id": command.program_id,
            "revision": command.revision,
            "level_id": command.level_id,
            "version": 1,
            "trainer_name": event["trainer_name"],
            "previous_id": current["_id"] if current else None,
            "ended_at": None,
            "marks": [],
            "events": [{**event, "kind": "enrolled", "level_id": command.level_id}],
        }
        await store.rider_program_enrollments.insert_one(row)
        await store.rider_program_current.update_one(
            {"_id": fingerprint([rider["barn_id"], rider["id"]])},
            {"$set": {"enrollment_id": new_id, "barn_id": rider["barn_id"], "rider_id": rider["id"]}},
            upsert=True,
        )
        return {"enrollment_id": new_id, "version": 1}

    if not current:
        changed()
    await _owned_program(store, owner, current["program_id"])
    levels = (await _view(store, current))["definition"]["levels"]
    index = next(i for i, level in enumerate(levels) if level["id"] == current["level_id"])
    if action == "mark":
        if command.step_id not in {s["id"] for s in levels[index]["steps"]}:
            raise HTTPException(422, "Choose a step in the current level.")
        if any(mark["step_id"] == command.step_id for mark in current["marks"]):
            changed()
        mark = {**event, "step_id": command.step_id, "level_id": current["level_id"]}
        update = {"$push": {"marks": mark, "events": {**mark, "kind": "marked"}}}
    else:
        if index + 1 >= len(levels) or command.level_id != levels[index + 1]["id"]:
            raise HTTPException(422, "Choose the next level in the assigned revision.")
        update = {
            "$set": {"level_id": command.level_id},
            "$push": {
                "events": {
                    **event,
                    "kind": "advanced",
                    "from_level_id": current["level_id"],
                    "level_id": command.level_id,
                }
            },
        }
    result = await store.rider_program_enrollments.update_one(
        {"_id": current["_id"], **subject, "ended_at": None, "version": command.expected_version},
        {**update, "$inc": {"version": 1}},
    )
    if result.matched_count != 1:
        changed()
    return {"enrollment_id": current["_id"], "version": current["version"] + 1}


async def command(db, user, action, target, body):
    if not enabled() or user.get("role") != "trainer":
        denied()
    schemas = {
        "create": SaveDefinition,
        "copy": CopyStarter,
        "revise": SaveDefinition,
        "enroll": Enroll,
        "mark": Mark,
        "advance": Advance,
    }
    try:
        cmd = schemas[action].model_validate(body)
    except ValidationError:
        raise HTTPException(
            422, "Check the command, levels and steps. Include care, grooming and tack management."
        ) from None
    if action == "copy":
        target = f"{cmd.starter_id}/{cmd.starter_version}"
    key = request_key(user, cmd.request_id, f"rider_program/{action}/{target}")
    digest = fingerprint(cmd.model_dump())
    new_id = uuid4().hex
    withheld = await student_reach.withheld_from(db, user_id=user.get("id"), unread=student_reach.RIDER_UNREAD)

    async def execute(session):
        store = Store(db, session)
        owner = await _principal(store, user, writing=True)
        rider = None
        if action in {"enroll", "mark", "advance"}:
            rider = await _rider(store, owner, target)
            if rider.get("trainer_id") != owner["id"] or withheld.holds_rider(rider):
                denied()
            await fence(store, "riders", rider)
            student = await _student(store, rider)
            await _protect_minor_self(store, owner, rider, student)
            if student:
                await fence(store, "student_profiles", student)
            await _trainer_contact(store, owner, rider, student)
        previous = await store.rider_program_receipts.find_one({"_id": key})
        if previous:
            if rider and previous["subject"] != _subject(rider):
                denied()
            if rider:
                enrolled = await store.rider_program_enrollments.find_one(
                    {"_id": previous["result"]["enrollment_id"], **_subject(rider)}
                )
                if not enrolled:
                    denied()
                await _owned_program(store, owner, enrolled["program_id"])
            else:
                await _owned_program(store, owner, previous["result"]["program_id"])
            if previous["digest"] != digest:
                changed()
            return previous["result"]
        at = _stamp()
        if rider:
            result = await _assignment(store, owner, rider, action, cmd, at, new_id)
        else:
            result = await _definition(
                store, owner, new_id if action in {"create", "copy"} else target, cmd, action, at
            )
        await store.rider_program_receipts.insert_one(
            {
                "_id": key,
                "barn_id": resolve_barn_id(owner),
                "by": owner["id"],
                "action": action,
                "target": target,
                "at": at,
                "digest": digest,
                "subject": _subject(rider) if rider else None,
                "result": result,
            }
        )
        return result

    try:
        async with await db.client.start_session() as session:
            return await session.with_transaction(
                execute,
                read_concern=ReadConcern("snapshot"),
                write_concern=WriteConcern("majority"),
                max_commit_time_ms=10000,
            )
    except PyMongoError:
        raise HTTPException(503, "Save could not be confirmed. Retry the same command.") from None
