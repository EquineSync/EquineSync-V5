"""FF-28-R008 PR 1: an adult may block another member's conversational messages to them in a barn. Dormant.

Behind ``COMMS_FEATURES=contact_blocks``. With the switch off nothing here reads or refuses anything.

Founder CM-02r and the lead's rulings (#1701, 24 Nov 2026):

* A block stops **conversational** messages from the blocked person to the blocker, in that barn. Bell notices
  (core/in_app_notices.py) are not messages and still arrive, so urgent care alerts and task notices are unchanged.
* **Never blockable:** a barn owner or manager, and a trainer who has an active agreement with the blocker or is
  assigned to the blocker's horse's care or training. Anyone else can be blocked, staff assigned to the horse included.
* **The check runs at send time**, from the facts as they stand: an agreement that ends makes the trainer blockable on
  the next send, and a new one stops the block applying. A block row is never rewritten by either.
* **The blocked person sees only** the existing ``NO_ELIGIBLE_RECIPIENT`` refusal (core/provider_messaging.py). No
  reason is stored, and the refusal writes no audit row of its own.
* The guardian-to-minor rule (FD-2026-09-20-02) stays separate.
* Cedar interface A (#1817): ``contact_allowed(barn_id, sender_id, recipient_id)``. A block affects new contact only:
  messages already sent stay readable and reportable.

The stored facts (proposed on #1701, 6 Dec 2026, for the lead's confirmation):

* **Owner or manager:** the sender's current role in this barn (``facility_maintenance.barn_principal``) is one of
  ``barn_scope.BARN_MANAGEMENT_ROLES``. A self-serve barn creator is stored as ``barn_manager``.
* **Active agreement** (a trainer current here, ``trainer_authority.current_here``):
  - a live, active trainer-client link between the two (``trainer_authority.active_link``); or
  - a trainer billing agreement of this trainer's, active, with a version in force today
    (``trainer_billing_authority.version_at``) accepted by its own payer under its accepted terms, under an active
    program of the same trainer, whose beneficiary and payer still stand (``trainer_billing_authority.subject``), and
    which names the blocker: as its payer; as the person behind its student beneficiary (a profile linked to them, or
    the profile on their user row when it is linked to nobody else); as the person behind its rider beneficiary (a
    rider record of that profile, or of their own login). Read the way ``child_rider_trainers.agreements_in_force``
    reads it.
* **Assigned to the blocker's horse** (a horse in this barn whose ``deleted_at`` and ``archived_at`` are empty, as
  the other messaging reads count horses, that the blocker owns, is on the owner record of, or leases under an
  active lease, read with the role they hold in this barn):
  - the horse record's trainer (``community_help.assigned_trainer_id``: ``trainer_id``, or a legacy
    ``trainer_user_id`` when none is recorded, while that person is a current trainer here);
  - an accepted training enrollment covering today (``trainer_authority.is_enrolled``);
  - a live care grant from the horse's owner side (``trainer_authority._granted``, care changes or recommend, which
    reads horses by its own rule: ``archived_at`` absent);
  - an in-force secondary training grant (``training_secondary_grants._in_force``);
  - an agreement as above whose beneficiary is that horse, whoever pays.
  Care staff assigned through tasks give no ground. A guardian of a minor owner is not read as the owner here.
* **Group Messaging** is judged once, when a record is written (``withhold_from_blockers``): the people it is held
  back from are kept apart from the record, and the owner portal leaves it out for them (``visible_to_reader``).
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

from fastapi import HTTPException

from core import comms_features

GATE = "contact_blocks"
BLOCKS = "contact_blocks"
_ID_LIMIT = 100
_HORSE_LIMIT = 500


def enabled() -> bool:
    return comms_features.enabled(GATE)


def _id(value: Any) -> Optional[str]:
    return value if isinstance(value, str) and value and len(value) <= _ID_LIMIT else None


def _ids(values: Iterable[Any]) -> List[str]:
    return sorted({v for v in (x.strip() for x in (values or []) if isinstance(x, str)) if _id(v)})


async def record_block(db, *, barn_id: str, blocker_user_id: str, blocked_user_id: str,
                       at: Optional[str] = None) -> str:
    """Store that ``blocker_user_id`` blocks ``blocked_user_id`` in ``barn_id``: who and where, never why. One row per
    barn, blocker and blocked person; recording it again returns the same row. PR 2 adds the routes that call this."""
    barn, blocker, blocked = _id(barn_id), _id(blocker_user_id), _id(blocked_user_id)
    if not (barn and blocker and blocked) or blocker == blocked:
        raise HTTPException(422, "Choose someone else to block.")
    key = {"barn_id": barn, "blocker_user_id": blocker, "blocked_user_id": blocked}
    await db[BLOCKS].update_one(key, {"$setOnInsert": {
        "id": f"cb_{uuid.uuid4().hex}", "created_at": at or datetime.now(timezone.utc).isoformat()}}, upsert=True)
    row = await db[BLOCKS].find_one(key, {"_id": 0, "id": 1}, sort=[("_id", 1)])
    return row["id"]


# ---------------------------------------------------------------- who can never be blocked

async def _barn_today(db, barn_id: str) -> str:
    from core import lesson_openings  # call time: harnesses stub core modules
    return await lesson_openings._barn_today(db, barn_id)


async def _billing_agreement(db, barn_id: str, trainer_id: str, person_id: str, horse_ids: List[str]) -> bool:
    """An agreement of this trainer's in force today that names this person as its payer, as the person behind its
    beneficiary (their student profile, linked to them or named on their user row; a rider record of that profile;
    a rider record of their own login), or one of their horses as its beneficiary (whoever pays: the trainer is then
    assigned to that horse's training)."""
    from core import trainer_billing_authority as billing
    own = await db.users.find_one({"id": person_id}, {"_id": 0, "student_profile_id": 1}, sort=[("_id", 1)]) or {}
    linked: List[Dict[str, Any]] = [{"linked_user_id": person_id}]
    if _id(own.get("student_profile_id")):        # theirs only when linked to nobody else (own_lessons.visible_riders)
        linked.append({"id": own["student_profile_id"], "linked_user_id": {"$in": [None, "", person_id]}})
    profiles = sorted({p["id"] for p in await db.student_profiles.find(
        {"barn_id": barn_id, "$or": linked}, {"_id": 0, "id": 1}).to_list(50) if _id(p.get("id"))})
    by_rider: List[Dict[str, Any]] = [{"user_id": person_id}]
    if profiles:
        by_rider.append({"student_profile_id": {"$in": profiles}})
    riders = sorted({r["id"] for r in await db.riders.find(
        {"barn_id": barn_id, "$or": by_rider}, {"_id": 0, "id": 1}).to_list(50) if _id(r.get("id"))})
    named: List[Dict[str, Any]] = [{"payer_user_id": person_id}]
    if profiles:
        named.append({"beneficiary.kind": "student", "beneficiary.id": {"$in": profiles}})
    if riders:
        named.append({"beneficiary.kind": "rider", "beneficiary.id": {"$in": riders}})
    if horse_ids:
        named.append({"beneficiary.kind": "horse", "beneficiary.id": {"$in": horse_ids}})
    rows = await db[billing.AGREEMENTS].find(
        {"barn_id": barn_id, "status": "active", "trainer_user_id": trainer_id, "versions": {"$elemMatch": {"$or": named}}},
        {"_id": 0}).to_list(100)
    if not rows:
        return False
    today = await _barn_today(db, barn_id)
    for row in rows:
        try:
            version = billing.version_at(row, today)
        except (AttributeError, KeyError, TypeError, ValueError):
            continue                                                 # misshapen terms are not in force
        if not isinstance(version, dict):
            continue
        if not version.get("source_hash") or version.get("accepted_source_hash") != version.get("source_hash"):
            continue
        payer = version.get("payer_user_id")
        if not _id(payer) or version.get("accepted_by") != payer:
            continue
        beneficiary = version.get("beneficiary")
        if not isinstance(beneficiary, dict) or not _id(beneficiary.get("id")):
            continue
        kind, subject_id = beneficiary.get("kind"), beneficiary["id"]
        if not (payer == person_id or (kind == "student" and subject_id in profiles)
                or (kind == "rider" and subject_id in riders) or (kind == "horse" and subject_id in horse_ids)):
            continue                                                 # the version in force names someone else
        program = await db[billing.PROGRAMS].find_one(
            {"id": row.get("program_id"), "barn_id": barn_id, "status": "active", "trainer_user_id": trainer_id},
            {"_id": 0, "id": 1})
        if not program:
            continue
        try:
            await billing.subject(db, {"barn_id": barn_id}, payer, kind, subject_id)
        except (HTTPException, KeyError):
            continue                                                 # the beneficiary or its payer no longer stands
        return True
    return False


async def _agreement(db, barn_id: str, trainer_id: str, person_id: str, horse_ids: List[str]) -> bool:
    from core import trainer_authority
    if await trainer_authority.active_link(db, barn_id=barn_id, trainer_user_id=trainer_id, client_user_id=person_id):
        return True
    return await _billing_agreement(db, barn_id, trainer_id, person_id, horse_ids)


# A horse that still stands, as the other messaging reads count it (core/message_recipients.py, broadcast audiences).
_LIVE_HORSE = {"deleted_at": {"$in": [None, ""]}, "archived_at": {"$in": [None, ""]}}


async def _horses_of(db, barn_id: str, person_id: str) -> List[Dict[str, Any]]:
    """The horses in this barn this person owns, is on the owner record of, or leases under an active lease (read
    with the role they hold in this barn, which a second-barn membership may give)."""
    from core import leasee_grants as owners
    from core.facility_maintenance import barn_principal
    clauses = [*owners.owner_clause(person_id)["$or"], *await owners.owner_record_clauses(db, person_id)]
    live = {"barn_id": barn_id, **_LIVE_HORSE}
    found = {h["id"]: h for h in await db.horses.find({**live, "$or": clauses}, {"_id": 0}).to_list(_HORSE_LIMIT)
             if _id(h.get("id"))}
    here = await barn_principal(db, barn_id, person_id)
    person = {"id": person_id, "role": here.get("role")} if here else None
    leased = [h for h in (await owners.leased_horse_ids(db, person) if person else []) if h not in found]
    if leased:
        for horse in await db.horses.find({**live, "id": {"$in": leased}}, {"_id": 0}).to_list(_HORSE_LIMIT):
            found[horse["id"]] = horse
    return [found[k] for k in sorted(found)]


async def _assigned(db, barn_id: str, trainer_id: str, horses: List[Dict[str, Any]]) -> bool:
    if not horses:
        return False
    from core import community_help, trainer_authority
    from core import training_secondary_grants as secondary
    for horse in horses:
        if await community_help.assigned_trainer_id(db, barn_id, horse) == trainer_id:
            return True
    ids = sorted(h["id"] for h in horses)
    for horse_id in ids:
        if await trainer_authority.is_enrolled(db, barn_id, trainer_id, horse_id):
            return True
    if set(ids) & await trainer_authority._granted(db, barn_id, trainer_id,
                                                   (trainer_authority.CARE_CHANGES, trainer_authority.RECOMMEND)):
        return True
    rows = await db[secondary.GRANTS].find(
        {"barn_id": barn_id, "trainer_user_id": trainer_id, "horse_id": {"$in": ids}, "state": secondary.ACTIVE},
        {"_id": 0}).to_list(100)
    if rows:
        by_id = {h["id"]: h for h in horses}
        today = await _barn_today(db, barn_id)
        for row in rows:
            horse = by_id.get(row.get("horse_id"))
            if horse and await secondary._in_force(db, row, horse, today):
                return True
    return False


async def unblockable(db, *, barn_id: str, sender_id: str, recipient_id: str) -> bool:
    """CM-02r: the sender can never be blocked by this recipient, from the facts as they stand now."""
    barn, sender, recipient = _id(barn_id), _id(sender_id), _id(recipient_id)
    if not (barn and sender and recipient):
        return False
    from core.barn_scope import BARN_MANAGEMENT_ROLES
    from core.facility_maintenance import barn_principal
    person = await barn_principal(db, barn, sender)
    if not person:
        return False                                                 # not a current member here: nothing protects them
    if str(person.get("role") or "").strip().lower() in BARN_MANAGEMENT_ROLES:
        return True
    from core import trainer_authority
    if not await trainer_authority.current_here(db, barn, sender):
        return False
    horses = await _horses_of(db, barn, recipient)
    return (await _agreement(db, barn, sender, recipient, [h["id"] for h in horses])
            or await _assigned(db, barn, sender, horses))


# ---------------------------------------------------------------- the check at send

async def blocked_among(db, *, barn_id: Any, sender_id: Any, recipient_ids: Iterable[Any]) -> List[str]:
    """Of these recipients, those who have blocked this sender in this barn, where the block applies now. Empty, with
    nothing read, while the switch is off."""
    if not enabled():
        return []
    barn, sender = _id(barn_id), _id(sender_id)
    ids = [uid for uid in _ids(recipient_ids) if uid != sender]
    if not (barn and sender and ids):
        return []
    rows = await db[BLOCKS].find({"barn_id": barn, "blocked_user_id": sender, "blocker_user_id": {"$in": ids}},
                                 {"_id": 0, "blocker_user_id": 1}).to_list(None)
    blockers = sorted({r["blocker_user_id"] for r in rows if r.get("blocker_user_id") in ids})
    return [uid for uid in blockers if not await unblockable(db, barn_id=barn, sender_id=sender, recipient_id=uid)]


async def contact_allowed(db, *, barn_id: str, sender_id: str, recipient_id: str) -> bool:
    """Cedar interface A: may this sender start new conversational contact with this recipient in this barn now?"""
    return not await blocked_among(db, barn_id=barn_id, sender_id=sender_id, recipient_ids=[recipient_id])


def refusal() -> HTTPException:
    """The one answer a blocked sender gets: the existing HLF-115 words, which never say why."""
    from core.provider_messaging import NO_ELIGIBLE_RECIPIENT  # call time: provider_messaging imports this module
    return HTTPException(status_code=422, detail=dict(NO_ELIGIBLE_RECIPIENT))


async def refuse_if_blocked(db, *, barn_id: Any, sender_id: Any, recipient_ids: Iterable[Any]) -> None:
    """Refuse a send that would reach anyone who has blocked the sender. Nothing about the block is written. (Reading
    a grant may end one that has lapsed, as every read of grants does: trainer_authority, training_secondary_grants.)"""
    if await blocked_among(db, barn_id=barn_id, sender_id=sender_id, recipient_ids=recipient_ids):
        raise refusal()


WITHHOLDS = "contact_block_withholds"
# A one-to-many record's people it is held back from, decided when it is written, kept apart from the record so no read
# of the record (its sender's, a reader's, an export) can show them.
_CONTENT_FIELDS = ("subject", "body", "audience", "status", "recipient_user_id", "recipient_user_ids", "owner_user_id",
                   "owner_user_ids", "guardian_user_id", "guardian_user_ids", "parent_user_id", "parent_user_ids")


def changes_what_is_sent(before: Dict[str, Any], after: Dict[str, Any]) -> bool:
    """A save that changes the words, the audience, who is named or whether it is sent: what the saver sends."""
    return any((before or {}).get(f) != (after or {}).get(f) for f in _CONTENT_FIELDS)


async def withhold_from_blockers(db, *, barn_id: Any, record_id: Any, writer_id: Any) -> None:
    """Send time for a one-to-many record: everyone who has blocked its writer in this barn, where the block applies
    now, is added to the people it is held back from. Later changes to who is protected don't move it either way.
    Nothing is read or written while the switch is off."""
    if not enabled():
        return
    barn, record, writer = _id(barn_id), _id(record_id), _id(writer_id)
    if not (barn and record and writer):
        return
    rows = await db[BLOCKS].find({"barn_id": barn, "blocked_user_id": writer},
                                 {"_id": 0, "blocker_user_id": 1}).to_list(None)
    blockers = sorted({r["blocker_user_id"] for r in rows if _id(r.get("blocker_user_id"))} - {writer})
    held = [uid for uid in blockers if not await unblockable(db, barn_id=barn, sender_id=writer, recipient_id=uid)]
    if held:
        await db[WITHHOLDS].update_one({"_id": f"{barn}:{record}"},
                                       {"$setOnInsert": {"barn_id": barn, "record_id": record},
                                        "$addToSet": {"withheld_user_ids": {"$each": held}}}, upsert=True)


async def visible_to_reader(db, *, barn_id: Any, reader_id: Any, rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The records this reader may be shown: those held back from them when written are left out. Unchanged, with
    nothing read, while the switch is off."""
    if not enabled() or not rows:
        return rows
    barn, reader = _id(barn_id), _id(reader_id)
    ids = [r.get("id") for r in rows if _id(r.get("id"))]
    if not (barn and reader and ids):
        return rows
    held = {w["record_id"] for w in await db[WITHHOLDS].find(
        {"barn_id": barn, "record_id": {"$in": ids}, "withheld_user_ids": reader},
        {"_id": 0, "record_id": 1}).to_list(None)}
    return [r for r in rows if r.get("id") not in held]
