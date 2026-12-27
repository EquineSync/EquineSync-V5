"""FF-28-R008 PR 1: an adult may block another member's conversational messages to them in a barn. Dormant.

Behind ``COMMS_FEATURES=contact_blocks``. With the switch off nothing here reads or refuses anything.

Founder CM-02r and the lead's rulings (#1701, 24 Nov 2026):

* A block stops **conversational** messages from the blocked person to the blocker, in that barn. Bell notices
  (core/in_app_notices.py) are not messages and still arrive, so urgent care alerts and task notices are unchanged.
* **Never blockable:** a barn owner or manager, and a trainer who has an active agreement with the blocker or is
  assigned to the blocker's horse's care or training. Anyone else can be blocked, staff assigned to the horse included.
* **A service provider** who wrote about the blocker's horse can be blocked like any member (decided 25 Dec 2026).
  Their messages to the blocker stop; a minor owner's guardian, who reads for them, may block too. Their messages to
  the barn's admins and managers never stop. Their visit, invoice, care-reminder and document handoff notices still
  arrive: those are records of the horse's care, not conversation. A provider who is also a current trainer here with
  an agreement or an assignment can't be blocked, as for any trainer.
* **The check runs at send time**, from the facts as they stand: an agreement that ends makes the trainer blockable on
  the next send, and a new one stops the block applying. A block row is never rewritten by either.
* **The blocked person sees only** the existing ``NO_ELIGIBLE_RECIPIENT`` refusal (core/provider_messaging.py). A
  blocked service provider's own send is also told the barn's managers can still be written to (``BLOCKED_PROVIDER``,
  the same code). No reason is stored, and the refusal writes no audit row of its own.
* The guardian-to-minor rule (FD-2026-09-20-02) stays separate.
* Cedar interface A (#1817): ``contact_allowed(barn_id, sender_id, recipient_id)``. A block affects new contact only:
  messages already sent stay readable and reportable.
* PR 2, the acting lead's Cedar decision (#1817, 7 Dec 2026):
  - ``block`` and ``unblock`` change the row inside the caller's transaction, and write both people's contact gates
    (core/contact_gates.py);
  - the check takes a send's ``session`` and reads every fact through it (``reads_in``);
  - the routes are in core/contact_block_routes.py.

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
    reads it, with one stricter step: for a minor beneficiary, the guardian payer's link as of now (not expired,
    suspended or disputed, and not restricted from payment), as ``subject``'s ``current_guardian`` reads it.
* **Assigned to the blocker's horse** (a horse in this barn whose ``deleted_at`` and ``archived_at`` are empty, as
  the other messaging reads count horses, that the blocker owns, is on the owner record of, or leases under an
  active lease, read with the role they hold in this barn):
  - the horse record's trainer (``community_help.assigned_trainer_id``: ``trainer_id``, or a legacy
    ``trainer_user_id`` when none is recorded, while that person is a current trainer here);
  - an accepted training enrollment covering today (``trainer_authority.is_enrolled``'s rule, read once for the
    blocker's horses);
  - a live care grant from the horse's owner side (``trainer_authority._granted``'s rule, care changes or recommend,
    on a horse whose ``archived_at`` is absent and that isn't deleted), read only;
  - an in-force secondary training grant (``training_secondary_grants._in_force``'s rule), read only;
  - an agreement as above whose beneficiary is that horse, whoever pays.
  A grant, an enrollment or the horse record's trainer is judged against the horse as read after it, and only while
  the horse is still the blocker's.
  Care staff assigned through tasks give no ground. A guardian of a minor owner is not read as the owner here.
* **Group Messaging** (the feature-module records any staff member may edit) is not wired in PR 1: who sends an
  announcement several people have saved, and whether a delivered one may be hidden, wait for the lead's ruling.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

from fastapi import HTTPException

from core import comms_features, contact_gates

GATE = "contact_blocks"
BLOCKS = "contact_blocks"
_ID_LIMIT = 100
# A row the check can't read gives no ground, so the block applies. Nothing is logged: the check runs only where
# someone has blocked the sender, so a log line (the request's sender and path ride on every record) would record that
# a block exists.
_MISSHAPEN = (KeyError, TypeError, ValueError, AttributeError)


def enabled() -> bool:
    return comms_features.enabled(GATE)


def _id(value: Any) -> Optional[str]:
    """An id as stored: a non-empty string of at most 100 characters, with no surrounding spaces (one that has them is
    no id, so recording and checking a block apply the same rule)."""
    ok = isinstance(value, str) and value and value == value.strip() and len(value) <= _ID_LIMIT
    return value if ok else None


def _ids(values: Iterable[Any]) -> List[str]:
    return sorted({v for v in (values or []) if _id(v)})


def _who(barn_id: Any, blocker_user_id: Any, blocked_user_id: Any):
    barn, blocker, blocked = _id(barn_id), _id(blocker_user_id), _id(blocked_user_id)
    if not (barn and blocker and blocked) or blocker == blocked:
        raise HTTPException(422, "Choose someone else to block.")
    return barn, blocker, blocked


INDEX_NAME = "contact_blocks_once"


async def ensure_indexes(db) -> None:
    """The gate's index and the block record's (one row per barn, blocker and blocked person), made before any
    transaction that writes either (review 1). Nothing is remembered (review 2), so a collection dropped since is made
    again here, with its index. Raises ``GateUnavailable`` if they can't be made."""
    await contact_gates.ensure_indexes(db)
    try:
        await db[BLOCKS].create_index([("barn_id", 1), ("blocker_user_id", 1), ("blocked_user_id", 1)], unique=True,
                                      name=INDEX_NAME)
    except Exception as error:  # noqa: BLE001 - no index means no writer; the caller answers unavailable
        raise contact_gates.GateUnavailable("The block record's index isn't available.") from error


UNAVAILABLE = {"code": "CONTACT_UNAVAILABLE", "message": "This can't be sent right now. Nothing was sent."}


async def prepare(db) -> None:
    """For a send path that writes contact gates in its own transaction: try to prepare the store before that
    transaction starts. Nothing while the switch is off. It never refuses by itself (review 2), so a completed send
    still replays: the send's own gate write (``gate_send``) refuses when the store isn't ready."""
    if not enabled():
        return
    try:
        await ensure_indexes(db)
    except contact_gates.GateUnavailable:
        pass


async def block(db, *, barn_id: Any, blocker_user_id: Any, blocked_user_id: Any, session,
                at: Optional[str] = None) -> Dict[str, Any]:
    """PR 2: store that ``blocker_user_id`` blocks ``blocked_user_id`` in ``barn_id``, inside the caller's transaction.
    It writes both people's contact gates first (core/contact_gates.py), then the row: who and where, never why. There is
    one row per barn, blocker and blocked person, and recording it again keeps the first."""
    contact_gates.require_transaction(session)
    barn, blocker, blocked = _who(barn_id, blocker_user_id, blocked_user_id)
    key = {"barn_id": barn, "blocker_user_id": blocker, "blocked_user_id": blocked}
    await db[BLOCKS].find_one(key, {"_id": 1}, session=session)      # hold the collection first, as touch does
    if not await contact_gates.has_unique_index(db[BLOCKS], INDEX_NAME):
        raise contact_gates.GateUnavailable("Prepare the store (ensure_indexes) before starting the transaction.")
    await contact_gates.touch(db, barn, [blocker, blocked], session=session)
    await db[BLOCKS].update_one(key, {"$setOnInsert": {
        "id": f"cb_{uuid.uuid4().hex}", "created_at": at or datetime.now(timezone.utc).isoformat()}},
        upsert=True, session=session)
    return await db[BLOCKS].find_one(key, {"_id": 0}, session=session)


async def unblock(db, *, barn_id: Any, blocker_user_id: Any, block_id: Any, session) -> bool:
    """PR 2: remove the blocker's own block in this barn, by its id, inside the caller's transaction. It writes both
    people's gates, then deletes the row. False, with nothing written, when this blocker has no such block here."""
    contact_gates.require_transaction(session)
    barn, blocker, ident = _id(barn_id), _id(blocker_user_id), _id(block_id)
    if not (barn and blocker and ident):
        return False
    key = {"id": ident, "barn_id": barn, "blocker_user_id": blocker}
    row = await db[BLOCKS].find_one(key, {"_id": 0, "blocked_user_id": 1}, session=session)
    blocked = _id((row or {}).get("blocked_user_id"))
    if not blocked:
        return False
    await contact_gates.touch(db, barn, [blocker, blocked], session=session)
    return (await db[BLOCKS].delete_one(key, session=session)).deleted_count == 1


_RETRY_SECONDS = 120          # as pymongo's with_transaction


async def in_transaction(db, work):
    """Run ``work(session)`` as one transaction, after preparing the store. A transient error, the gate's conflict
    included, retries it whole, at the commit too. Motor 3.3.1's ``with_transaction`` commits inside its context
    manager, so a transient error at commit escapes it (review 1); this loop is pymongo's rule, written out."""
    import time
    from pymongo.client_session import _max_time_expired_error
    from pymongo.errors import PyMongoError
    from pymongo.read_concern import ReadConcern
    from pymongo.write_concern import WriteConcern
    await ensure_indexes(db)
    started = time.monotonic()

    def again(error) -> bool:
        return (isinstance(error, PyMongoError) and error.has_error_label("TransientTransactionError")
                and time.monotonic() - started < _RETRY_SECONDS)
    async with await db.client.start_session() as session:
        while True:
            session.start_transaction(read_concern=ReadConcern("snapshot"), write_concern=WriteConcern("majority"),
                                      max_commit_time_ms=10000)
            try:
                result = await work(session)
            except Exception as error:
                if session.in_transaction:
                    await session.abort_transaction()
                if again(error):
                    continue
                raise
            while True:
                try:
                    await session.commit_transaction()
                    return result
                except PyMongoError as error:
                    if (error.has_error_label("UnknownTransactionCommitResult")
                            and time.monotonic() - started < _RETRY_SECONDS
                            and not _max_time_expired_error(error)):          # pymongo's rule (review 2)
                        continue
                    if session.in_transaction:
                        await session.abort_transaction()
                    if again(error):
                        break
                    raise


async def record_block(db, *, barn_id: str, blocker_user_id: str, blocked_user_id: str,
                       at: Optional[str] = None) -> str:
    """The internal writer the tests use: ``block`` in a transaction of its own, so it goes through the gate too."""
    barn, blocker, blocked = _who(barn_id, blocker_user_id, blocked_user_id)
    row = await in_transaction(db, lambda session: block(db, barn_id=barn, blocker_user_id=blocker,
                                                         blocked_user_id=blocked, session=session, at=at))
    return row["id"]


async def gate_send(db, *, barn_id: Any, user_ids: Iterable[Any], session) -> None:
    """A send's share of the Cedar ordering, for a send path that already runs in one transaction. It writes the gate
    of everyone the send reaches, matched the way the check matches them (trimmed). A block of any of them then
    conflicts with the send. Nothing is written while the switch is off."""
    if not enabled():
        return
    people = _ids(v.strip() for v in (user_ids or []) if isinstance(v, str))
    if not _id(barn_id) or not people:
        return                    # a barn id that can't be a block's barn has no blocks, so no gate (review 1)
    try:
        await contact_gates.touch(db, barn_id, people, session=session)
    except contact_gates.GateUnavailable:
        # No gate, no new send: the same answer for every sender, so it says nothing about any block. A completed
        # send replays before it gets here (review 2).
        raise HTTPException(503, dict(UNAVAILABLE)) from None


# ---------------------------------------------------------------- reading inside the send's transaction

_READS = frozenset({"find", "find_one", "aggregate", "count_documents", "distinct"})


class _CollectionReads:
    __slots__ = ("_collection", "_session")

    def __init__(self, collection, session):
        self._collection, self._session = collection, session

    def __getattr__(self, name):
        if name not in _READS:
            raise RuntimeError(f"The contact check only reads ({name}).")
        method, session = getattr(self._collection, name), self._session

        def read(*args, **kwargs):
            kwargs["session"] = session
            return method(*args, **kwargs)
        return read


class _ReadsIn:
    __slots__ = ("_db", "_session")

    def __init__(self, db, session):
        self._db, self._session = db, session

    def __getitem__(self, name):
        return _CollectionReads(self._db[name], self._session)

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return self[name]


def reads_in(db, session) -> _ReadsIn:
    """The database as ``session``'s transaction reads it. Every read the check makes passes the session, including
    the reads of the shared helpers it calls (billing, leases, grants, roles), so they all see one snapshot. This is
    the pattern ``participant_replies`` uses. Anything but a read raises."""
    return _ReadsIn(db, session)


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
        linked.append({"id": own["student_profile_id"], "linked_user_id": {"$in": [None, person_id]}})
    profiles = sorted({p["id"] for p in await db.student_profiles.find(
        {"barn_id": barn_id, "$or": linked}, {"_id": 0, "id": 1}).to_list(None) if _id(p.get("id"))})
    by_rider: List[Dict[str, Any]] = [{"user_id": person_id}]
    if profiles:
        by_rider.append({"student_profile_id": {"$in": profiles}})
    riders = sorted({r["id"] for r in await db.riders.find(
        {"barn_id": barn_id, "$or": by_rider}, {"_id": 0, "id": 1}).to_list(None) if _id(r.get("id"))})
    named: List[Dict[str, Any]] = [{"payer_user_id": person_id}]
    if profiles:
        named.append({"beneficiary.kind": "student", "beneficiary.id": {"$in": profiles}})
    if riders:
        named.append({"beneficiary.kind": "rider", "beneficiary.id": {"$in": riders}})
    if horse_ids:
        named.append({"beneficiary.kind": "horse", "beneficiary.id": {"$in": horse_ids}})
    # Streamed with no cap, so superseded agreements never hide the one in force, and reading stops at the first.
    cursor = db[billing.AGREEMENTS].find(
        {"barn_id": barn_id, "status": "active", "trainer_user_id": trainer_id, "versions": {"$elemMatch": {"$or": named}}},
        {"_id": 0})
    try:
        return await _any_in_force(db, cursor, barn_id, trainer_id, person_id, profiles, riders, horse_ids)
    finally:
        await cursor.close()


async def _any_in_force(db, cursor, barn_id: str, trainer_id: str, person_id: str, profiles: List[str],
                        riders: List[str], horse_ids: List[str]) -> bool:
    from core import trainer_billing_authority as billing
    today = None
    async for row in cursor:
        today = today or await _barn_today(db, barn_id)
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
        if not _id(row.get("program_id")):
            continue                                                 # no program id, or one that isn't an id
        program = await db[billing.PROGRAMS].find_one(
            {"id": row["program_id"], "barn_id": barn_id, "status": "active", "trainer_user_id": trainer_id},
            {"_id": 0, "id": 1})
        if not program:
            continue
        try:
            named = await billing.subject(db, {"barn_id": barn_id}, payer, kind, subject_id)
        except HTTPException:
            continue                                                 # the beneficiary or its payer no longer stands
        except _MISSHAPEN:
            continue                                                 # misshapen: no ground
        if not await _guardian_payer_now(db, barn_id, payer, kind, named):
            continue                                                 # a guardian payer's link no longer stands now
        return True
    return False


async def _guardian_payer_now(db, barn_id: str, payer: str, kind: str, named: Dict[str, Any]) -> bool:
    """For a minor beneficiary, the payer's guardian link as ``billing.subject`` reads it with ``current_guardian``:
    as of now, not expired, suspended or disputed, and not restricted from payment. Only that: not current_guardian's
    other checks (a rider record's own age), which billing's own readers of an agreement in force don't make. A link
    this can't read, a rider whose profile pointer is set but isn't an id, or a profile it can't find, gives no
    ground."""
    from core import trainer_billing_authority as billing
    from core.minor_safety import WORKFLOW_PAYMENT, load_verified_guardian_linked_students, minor_status_for_student
    student = named if kind == "student" else None
    if kind == "rider" and named.get("student_profile_id"):          # empty or missing: no profile, as billing reads it
        if not _id(named["student_profile_id"]):
            return False                                             # a pointer that isn't an id says nobody
        student = await billing._subject_record(db, {"barn_id": barn_id}, "student_profiles",
                                                named["student_profile_id"], {"_id": 0}, current_guardian=False)
        if not student:
            return False
    if not student or minor_status_for_student(student) == "adult":
        return True
    try:
        links = await load_verified_guardian_linked_students(
            db, barn_id=barn_id, guardian_user_id=payer, authority_as_of=datetime.now(timezone.utc),
            unrestricted_workflow=WORKFLOW_PAYMENT)
    except (TypeError, ValueError, AttributeError):
        return False                                                 # malformed link data: it doesn't stand
    return any((link.get("student") or {}).get("id") == student.get("id") for link in links)


async def _agreement(db, barn_id: str, trainer_id: str, person_id: str, horse_ids: List[str]) -> bool:
    from core import trainer_authority
    if await trainer_authority.active_link(db, barn_id=barn_id, trainer_user_id=trainer_id, client_user_id=person_id):
        return True
    return await _billing_agreement(db, barn_id, trainer_id, person_id, horse_ids)


# A horse that still stands, as the other messaging reads count it (core/message_recipients.py, broadcast audiences).
_LIVE_HORSE = {"deleted_at": {"$in": [None, ""]}, "archived_at": {"$in": [None, ""]}}


async def _owned(db, barn_id: str, person_id: str) -> Dict[str, Any]:
    """A horse filter: those this person owns, is on the owner record of, or leases under an active lease (read with
    the role they hold in this barn, which a second-barn membership may give)."""
    from core import leasee_grants as owners
    from core.facility_maintenance import barn_principal
    clauses = [*owners.owner_clause(person_id)["$or"], *await owners.owner_record_clauses(db, person_id)]
    here = await barn_principal(db, barn_id, person_id)
    person = {"id": person_id, "role": here.get("role")} if here else None
    try:
        leased_ids = await owners.leased_horse_ids(db, person) if person else []
    except _MISSHAPEN:
        # That helper raises on any malformed horse or lease row of the person's, in any barn. The check answers
        # instead (an error would tell the sender a block exists), and none of their leases gives ground: fail closed.
        leased_ids = []
    leased = sorted({h for h in leased_ids if _id(h)})
    if leased:
        clauses.append({"id": {"$in": leased}})
    return {"$or": clauses}


async def _horses_of(db, barn_id: str, person_id: str) -> List[Dict[str, Any]]:
    """The live horses in this barn that are this person's (``_owned``)."""
    query = {"barn_id": barn_id, **_LIVE_HORSE, **await _owned(db, barn_id, person_id)}
    found = {h["id"]: h for h in await db.horses.find(query, {"_id": 0}).to_list(None) if _id(h.get("id"))}
    return [found[k] for k in sorted(found)]


async def _assigned(db, barn_id: str, trainer_id: str, person_id: str, horses: List[Dict[str, Any]]) -> bool:
    """Whether this trainer is assigned to one of these horses of this person's. The horse-record trainer and the
    enrollments read once however many horses there are; grants are judged one by one."""
    if not horses:
        return False
    from core import community_help, trainer_authority
    from core import training_secondary_grants as secondary
    naming = [h["id"] for h in horses if (h.get("trainer_id") or h.get("trainer_user_id")) == trainer_id]
    if naming:                # community_help.assigned_trainer_id, on those horses as they are now and still the blocker's
        for horse in (await _horses_now(db, barn_id, person_id, naming, _LIVE_HORSE)).values():
            if (horse.get("trainer_id") or horse.get("trainer_user_id")) == trainer_id and (
                    await community_help.assigned_trainer_id(db, barn_id, horse) == trainer_id):
                return True
    ids = sorted(h["id"] for h in horses)
    enrolled = await _enrolled_horses(db, barn_id, trainer_id, ids)
    if enrolled and await trainer_authority.current_here(db, barn_id, trainer_id) and (
            await _horses_now(db, barn_id, person_id, enrolled, _LIVE_HORSE)):   # still the blocker's, read after
        return True
    if await _care_granted(db, barn_id, trainer_id, person_id, ids):
        return True
    rows = [r for r in await db[secondary.GRANTS].find(
        {"barn_id": barn_id, "trainer_user_id": trainer_id, "horse_id": {"$in": ids}, "state": secondary.ACTIVE},
        {"_id": 0}).to_list(None) if _id(r.get("horse_id"))]          # a misshapen row gives no ground
    if rows:
        today = await _barn_today(db, barn_id)
        now = await _horses_now(db, barn_id, person_id, {r["horse_id"] for r in rows}, _LIVE_HORSE)
        for row in rows:
            horse = now.get(row.get("horse_id"))
            try:
                if horse and await _secondary_in_force(db, row, horse, today):
                    return True
            except _MISSHAPEN:
                continue                                             # misshapen: no ground
    return False


async def _enrolled_horses(db, barn_id: str, trainer_id: str, ids: List[str]) -> List[str]:
    """Of these horses, those with an enrollment by trainer_authority._enrolled's rule (an accepted enrollment with
    this trainer covering today, UTC), read once for these horses only, so a misshapen enrollment of someone else's
    horse hides nothing. A row is checked again here as stored: one whose horse id isn't an id, or whose barn, trainer,
    state or dates aren't single values (a list would match the query's equality), gives no ground."""
    from core import training_programs as tp
    today = datetime.now(timezone.utc).date().isoformat()
    rows = await db[tp.ENROLLMENTS].find(
        {"barn_id": barn_id, "trainer_user_id": trainer_id, "effective_from": {"$lte": today}, "horse_id": {"$in": ids},
         "$and": [{"$or": [{"state": tp.ACCEPTED}, {"state": tp.ENDED, "ended_from_state": tp.ACCEPTED}]},
                  {"$or": [{"effective_to": None}, {"effective_to": {"$gte": today}}]}]},
        {"_id": 0, "barn_id": 1, "trainer_user_id": 1, "horse_id": 1, "state": 1, "ended_from_state": 1,
         "effective_from": 1, "effective_to": 1}
    ).to_list(None)
    wanted = set(ids)

    def holds(r: Dict[str, Any]) -> bool:
        state, start, end = r.get("state"), r.get("effective_from"), r.get("effective_to")
        return (_id(r.get("horse_id")) in wanted and r.get("barn_id") == barn_id and r.get("trainer_user_id") == trainer_id
                and (state == tp.ACCEPTED or (state == tp.ENDED and r.get("ended_from_state") == tp.ACCEPTED))
                and isinstance(start, str) and start <= today and (end is None or (isinstance(end, str) and end >= today)))
    return sorted({r["horse_id"] for r in rows if holds(r)})


async def _horses_now(db, barn_id: str, person_id: str, ids: Iterable[Any],
                      rule: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """These horses as they are now, read after the grants that name them, under the reading module's own rule for a
    live horse, and only while they are still this person's: a horse archived or sold since the person's horses were
    read gives no ground, whoever granted it."""
    wanted = sorted({i for i in ids if _id(i)})
    if not wanted:
        return {}
    query = {"barn_id": barn_id, **rule, "id": {"$in": wanted}, **await _owned(db, barn_id, person_id)}
    return {h["id"]: h for h in await db.horses.find(query, {"_id": 0}).to_list(None) if _id(h.get("id"))}


async def _care_granted(db, barn_id: str, trainer_id: str, person_id: str, horse_ids: List[str]) -> bool:
    """trainer_authority._granted's rule (a live care-changes or recommend grant whose granter's account hasn't ended
    and who still speaks for the horse, on a horse not archived or deleted), read only: a grant whose granter's account ended
    gives no ground here, and is left for trainer_authority's own reads to end."""
    from core import care_item_instructions as ci
    from core import trainer_authority as ta
    from core.account_memberships import (MEMBERSHIP_STATUS_ENDED, PRINCIPAL_STATUS_PROJECTION,
                                          membership_status_for_user)
    rows = [r for r in await db[ta.GRANTS].find(
        {"barn_id": barn_id, "trainer_user_id": trainer_id, "kind": {"$in": [ta.CARE_CHANGES, ta.RECOMMEND]},
         "active": True, "horse_id": {"$in": sorted(horse_ids)}},
        {"_id": 0, "horse_id": 1, "granted_by_user_id": 1}).to_list(None)
            if _id(r.get("horse_id")) and isinstance(r.get("granted_by_user_id"), (str, type(None)))]  # misshapen: none
    granter_ids = sorted({r["granted_by_user_id"] for r in rows if r.get("granted_by_user_id")})
    granters = {u["id"]: u for u in await db.users.find({"id": {"$in": granter_ids}},
                                                         PRINCIPAL_STATUS_PROJECTION).to_list(None)} if granter_ids else {}
    # trainer_authority._granted's horse rule (archived_at absent), and not deleted: the blocker's horses are live ones.
    now = await _horses_now(db, barn_id, person_id, {r["horse_id"] for r in rows},
                            {"archived_at": {"$exists": False}, "deleted_at": {"$in": [None, ""]}})
    for row in rows:
        granter, horse = granters.get(row.get("granted_by_user_id")), now.get(row.get("horse_id"))
        if not granter or membership_status_for_user(granter) == MEMBERSHIP_STATUS_ENDED:
            continue
        if horse and await ci.speaks_for_horse(db, {"id": granter["id"]}, horse, barn_id):
            return True
    return False


async def _secondary_in_force(db, row: Dict[str, Any], horse: Dict[str, Any], today: str) -> bool:
    """training_secondary_grants._in_force's rule, read only: a grant that can never count again (its sessions used
    or its window passed) gives no ground here, and is left for that module's own reads to retire."""
    from core import training_secondary_grants as secondary
    if row.get("state") != secondary.ACTIVE or secondary._spent(row, today):
        return False
    trainer = row.get("trainer_user_id")
    return (await secondary._grantee_here(db, horse["barn_id"], trainer)
            and trainer not in await secondary.lead_trainers(db, horse, today)
            and await secondary._granter_stands(db, row, horse, today))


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
            or await _assigned(db, barn, sender, recipient, horses))


# ---------------------------------------------------------------- the check at send

async def blocked_among(db, *, barn_id: Any, sender_id: Any, recipient_ids: Iterable[Any],
                        session=None) -> List[str]:
    """Of these recipients, those who have blocked this sender in this barn, where the block applies now. Empty, with
    nothing read, while the switch is off. Given the send's ``session`` (PR 2, the Cedar decision), every read goes
    through its transaction, and a session outside a transaction is refused."""
    if not enabled():
        return []
    if session is not None:
        contact_gates.require_transaction(session)
        db = reads_in(db, session)
    barn, sender = _id(barn_id), _id(sender_id)
    # A recipient is matched by its trimmed form (no stored id has surrounding spaces), so a caller that trims an id
    # after asking can't get past a block; the caller gets back the spelling it gave.
    given = sorted({v for v in (recipient_ids or []) if isinstance(v, str)})
    ids = [uid for uid in _ids(v.strip() for v in given) if uid != sender]
    if not (barn and sender and ids):
        return []
    rows = await db[BLOCKS].find({"barn_id": barn, "blocked_user_id": sender, "blocker_user_id": {"$in": ids}},
                                 {"_id": 0, "blocker_user_id": 1}).to_list(None)
    blockers = sorted({r["blocker_user_id"] for r in rows if r.get("blocker_user_id") in ids})
    applies = {uid for uid in blockers if not await unblockable(db, barn_id=barn, sender_id=sender, recipient_id=uid)}
    return [v for v in given if v.strip() in applies]


async def contact_allowed(db, *, barn_id: str, sender_id: str, recipient_id: str, session=None) -> bool:
    """Cedar interface A: may this sender start new conversational contact with this recipient in this barn now?
    While the switch is on, an id this can't read (see ``_id``) is never allowed, so a caller that trims an id after
    asking can't reach a blocker through it. A send passes its ``session`` after writing both people's gates
    (core/contact_gates.py), so the answer is read inside its transaction."""
    if enabled() and not (_id(barn_id) and _id(sender_id) and _id(recipient_id)):
        return False
    return not await blocked_among(db, barn_id=barn_id, sender_id=sender_id, recipient_ids=[recipient_id],
                                   session=session)


def refusal() -> HTTPException:
    """The one answer a blocked sender gets: the existing HLF-115 words, which never say why."""
    from core.provider_messaging import NO_ELIGIBLE_RECIPIENT  # call time: provider_messaging imports this module
    return HTTPException(status_code=422, detail=dict(NO_ELIGIBLE_RECIPIENT))


async def refuse_if_blocked(db, *, barn_id: Any, sender_id: Any, recipient_ids: Iterable[Any],
                            session=None) -> None:
    """Refuse a send that would reach anyone who has blocked the sender. The check only reads."""
    if await blocked_among(db, barn_id=barn_id, sender_id=sender_id, recipient_ids=recipient_ids, session=session):
        raise refusal()
