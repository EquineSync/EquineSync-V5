"""FF-11-R005 (#1615; lead CQ10, #1700, 24 Nov 2026; the lead's ruling of 6 Dec 2026, #1700 and #1864): to whom a
care owner update is published.

FF11-1 (founder, 15 Nov 2026, "frozen at publish"): "The owners and lessees at the time it was sent, as training
updates work; a later owner doesn't read earlier ones." Publishing stores them on the update. The app's reads and
every delivery go only to those people, and only while they can still read the horse at all, as before.

An update published before the audience was recorded (no ``audience_user_ids``) reaches a reader only with reliable,
dated evidence that they qualified when it was published (the lead, 6 Dec 2026: "If that evidence is missing, withhold
the update from an unverified reader. Do not infer the old audience from today's membership."). The evidence read:

- ownership: by the recorded changes of hands (``ownership_period.cut_for``), their present ownership began at or
  before the publication, and the change of hands in effect at the publication names them as its new owner. Every
  change of hands leaves its new owner the horse's sole owner, so the owners at any moment are the new owner of the
  change then in effect and whoever was added since, with no date. The change in effect is the last one (stamped on
  the horse) for an update published since it, and otherwise the newest change dated at or before the publication.
  A change recorded without its new owner names nobody. A horse never transferred has no such date, and a horse
  merged from two profiles has no history that speaks for both, so neither proves anything;
- a lease: a lessee grant for the horse, issued in the update's barn (a lease reads the horse only there), activated
  at or before the publication, that had not ended or been revoked by then, nor was held for a new owner's review
  then (a hold the new owner lifted, by keeping the lease, before the publication no longer counts).

The update's delivery record (the each-update email event, ``owner_update_email.emit_care_update``) is not evidence
(the acting lead's B12 ruling, #1700, 8 Dec 2026). It was written just after the update was saved, from the owners and
lessees of that later moment. An ownership edit with no date (someone added behind an owner record the horse names, or
to an owner field outside a change of hands) could land in between, and the record would name them with nothing to
date them after the update. So a reader it names reads the update only with the dated evidence above, which proves
them on its own.

Each source is read on its own, so one that cannot be read leaves the others to decide. Any unreadable date or record
proves nothing, so with no source that proves the reader the update is withheld. One decision for every reader and
delivery path; a guardian is judged as the minors they read for.
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional

from core import leasee_grants as fd08

logger = logging.getLogger(__name__)

AUDIENCE = "audience_user_ids"
# Lease history events (core/leasee_grants, core/transfer_grant_review): after an ending the lessee never read the
# horse again under that grant; a hold stops their reading until the new owner keeps the lease.
LEASE_ENDINGS = frozenset({"revoked", "expired"})
LEASE_HELD = "held_for_new_owner_review"
LEASE_KEPT = "kept_by_new_owner"
_LEASE_END_FIELDS = ("ends_at", "revoked_at", "held_at")

Cache = Dict[Any, Any]


async def audience_at_publish(db, horse: Dict[str, Any], published_at: Optional[str] = None) -> List[str]:
    """The horse's owners (every owner field, a co-owner as any owner), the people behind an owner record it names
    (FF-07-R001: a record is its own people) and its lessees (by the lease itself), all as they are at publication:
    someone added to the record or the lease later is never among them.

    ``published_at`` is the publication's time, taken a moment before this read (a preview passes none). Each lease is
    judged at that time (the B12 correction on #1864): one that began, or was kept by a new owner, after it did not make
    them a lessee when the update was published, and one active then still did, even if it has ended since."""
    # Every owner field is read one way, as core/ownership_period reads it: a list names its ids, one id stored alone is
    # that owner, and anything that is not an id names nobody.
    named = {uid for field in (*fd08.OWNER_FIELDS, *fd08.OWNER_LIST_FIELDS) for value in [horse.get(field)]
             for uid in (value if isinstance(value, list) else [value]) if isinstance(uid, str) and uid}
    # #1888 (owner-record recipients): an owner record is the people linked to it now, in the horse's own barn, and
    # never its own id; a record of another barn names no one here. Every reader of the update reads them this way.
    named = set(await fd08.people_named_here(db, sorted(named), horse.get("barn_id")))
    if published_at is None:
        named.update(await fd08.active_lessee_ids(db, horse))
    else:
        at = fd08.parse_iso(published_at)
        if at is not None:   # a publication time that cannot be read shows no lessee of that time
            named.update(await fd08.active_lessee_ids(db, horse, as_of=at))
    return sorted(named)


async def readers_now(db, doc: Dict[str, Any], audience: Iterable[str]) -> List[Dict[str, str]]:
    """#1888 (the lead's review of 93696836, item 3; the B12 recheck of it, correction 3): who of an update's readers
    can read it today, named, for the screens that publish it (its preview and the publication's answer, on both
    surfaces). ``audience`` is the update's recorded readers (or, before it is published, those it would be published
    to); they stay its audience and its historical evidence. Named here are only the people the app shows it to now:
    an account of this barn, current (not suspended, closed or pending), whose role reads owner updates (horse_owner;
    a lessee whose role is rider or parent reads none); and, for a minor it is hidden from, the current guardians who
    read it in their place, as every delivery decides (core/owner_update_readers.email_audience). It never widens the
    audience: no one is named who is not a recorded reader or a guardian standing in for one. ``doc`` gives the barn,
    the horse and the author (its sender stamp, when it has one). Each is named by their account's full name.

    The fresh review of this successor (finding 1): a recorded reader is named only while they still read this
    horse's updates, as the app judges it (core/owner_update_email.care_update_audience): named on the horse now (an
    owner, directly or through an owner record of this barn, or an active lessee), and, for a fenced kind (a billing or
    incident note, or legacy media), past the previous owner's fence (FF-31-R009), which counts an owner record linked
    to them towards their owning it now wherever it is decided (core/ownership_period.cut_for)."""
    from core import barn_members, owner_update_readers, ownership_period
    ids = sorted({uid for uid in (audience or []) if isinstance(uid, str) and uid})
    barn_id = doc.get("barn_id")
    if not ids or not isinstance(barn_id, str) or not barn_id:
        return []
    horse = await db.horses.find_one({"id": doc.get("horse_id"), "barn_id": barn_id}, {"_id": 0})
    if not horse:
        return []
    on_horse = set(await audience_at_publish(db, horse))   # named on the horse now: owners, record people, lessees
    ids = [uid for uid in ids if uid in on_horse]
    if not ids:
        return []
    reading = await barn_members.members(db, barn_id, {"horse_owner"}, only=ids)
    if ownership_period.fenced_kind(doc):
        cuts: ownership_period.Cache = {}
        kept = set()
        for uid in sorted(reading):
            if await ownership_period.owner_update_readable(db, doc, reader_ids=[uid], cache=cuts):
                kept.add(uid)
        reading = kept
    told = await owner_update_readers.email_audience(db, doc, sorted(reading), author_field="author_user_id", care=True)
    if not told:
        return []
    rows = await db.users.find({"id": {"$in": sorted(set(told))}},
                               {**barn_members.PERSON_PROJECTION, "_id": 0, "id": 1, "full_name": 1}).to_list(None)
    people = {row["id"]: row for row in rows if isinstance(row.get("id"), str)}
    # A recorded reader was found current above; a guardian standing in for a minor is checked here.
    current = [uid for uid in sorted(set(told)) if uid in people
               and (uid in reading or barn_members.person_is_current(people[uid]))]
    return [{"id": uid, "name": str(people[uid].get("full_name") or "").strip() or "Owner"} for uid in current]


def may_publish(user: Dict[str, Any], horse: Dict[str, Any]) -> None:
    """FF-11-R005, FF11-2 (founder, 15 Nov 2026: "The horse's own trainers and barn management"): only they publish an
    update about the horse. Raises 403 for anyone else; the horse itself is read through the FD-27 fence by the caller."""
    from fastapi import HTTPException
    from core import barn_scope
    if barn_scope.role_of(user) not in barn_scope.BARN_MANAGEMENT_ROLES and not fd08.is_assigned_trainer(user, horse):
        raise HTTPException(403, "Only the horse's own trainers and barn management publish its updates")


# The care-plan save's "Tell the owner" (routes/horse_ledger): barn management who may change the whole plan. Anyone
# else who may save the plan (plan authority for the horse, QR-094) changes only its fields and tells no owner.
TELL_THE_OWNER_ROLES = frozenset({"admin", "barn_manager"})
PLAN_FIELDS_ONLY = {"code": "plan_fields_only", "message": "Ask a barn manager to tell the owner about this change."}


def may_tell_the_owner(user: Dict[str, Any], horse: Dict[str, Any]) -> None:
    """Whether the person saving a care-plan change may tell the owner about it: raises the plan-only editor's 403
    otherwise. The horse is read through the FD-27 fence by the caller."""
    from fastapi import HTTPException
    if (user.get("role") or "").strip().lower() not in TELL_THE_OWNER_ROLES:
        raise HTTPException(403, dict(PLAN_FIELDS_ONLY))


HOLD = "_owner_update_publication_hold"   # set and unset inside one commit: never left on what it holds


async def _hold(db, collection: str, query: Dict[str, Any], session) -> None:
    """Hold one row the commit read for the rest of its transaction: a write that leaves it exactly as it was (the field
    is set and taken off again), so the row, and an editor's source that includes it, are unchanged afterwards. Any
    other write to it after the commit read it (an owner removing someone from the horse, a trainer reassigned, the
    publisher's role changed or their membership ended, a delegation revoked) conflicts with this one, and the
    transaction runs again on the rows as they are then."""
    import uuid
    token = uuid.uuid4().hex
    await db[collection].update_one(query, {"$set": {HOLD: token}}, session=session)
    await db[collection].update_one({**query, HOLD: token}, {"$unset": {HOLD: ""}}, session=session)


async def _membership_here(db, user_id: str, barn_id: str, session):
    """The membership that decides for the person in a barn not their home one, as the request path picks it
    (core/active_barn, core/barn_members.first_rows): their oldest active facility row placed there that does not mirror
    the home barn and whose role is active. None when there is none, or when it carries no role (a role-less row is no
    membership the person can act in). Returned with the ``_id`` of every row read up to the one that decides: an
    older row skipped because its role was not active would decide if it became active, so the commit holds them all."""
    from core import barn_members
    from core.account_memberships import MEMBERSHIP_STATUS_ACTIVE, SOURCE_USERS_MIRROR
    rows = await db[barn_members.MEMBERSHIPS].find(
        {"user_id": user_id, "membership_status": MEMBERSHIP_STATUS_ACTIVE, "account_type": "facility",
         "source": {"$ne": SOURCE_USERS_MIRROR}, **barn_members.placed_at(barn_id)},
        {"_id": 1, "role": 1, "role_status": 1}, session=session).sort("_id", 1).to_list(None)
    read: List[Any] = []
    for row in rows:
        read.append(row["_id"])
        if str(row.get("role_status") or "active").strip().lower() == "active":
            role = row.get("role")
            return ({**row, "role": role.strip()} if isinstance(role, str) and role.strip() else None), read
    return None, read


async def _delegation_here(db, user_id: str, barn_id: str, capability: str, session) -> List[Any]:
    """A delegation that gives the person ``capability`` in this barn now, as the request path reads delegations
    (core/delegation.active_delegated_capabilities): active, in its window, and from a delegator who is a current
    member here. Returned as the rows the commit holds for it: the delegation, and the delegator's account and, when
    they work here by membership, their membership rows here (the review of round D: a delegator who leaves, or is
    suspended, while the commit runs ends the delegation). Empty when there is none."""
    from core import barn_members, delegation
    from core.tenancy import resolve_barn_id
    if capability not in delegation.DELEGABLE_CAPABILITIES:
        return []
    now = delegation._now().isoformat()
    rows = await db[delegation.COLLECTION].find(
        {"to_user_id": user_id, "barn_id": barn_id, "status": "active", "starts_at": {"$lte": now},
         "ends_at": {"$gt": now}, "capabilities": capability},
        {"_id": 1, "from_user_id": 1}, session=session).sort("_id", 1).to_list(50)
    delegators = {r.get("from_user_id") for r in rows if r.get("from_user_id")}
    current = await barn_members.members(db, barn_id, barn_members.ANY_ROLE, only=delegators,
                                         session=session) if delegators else {}
    for row in rows:
        delegator = row.get("from_user_id")
        if delegator not in current:
            continue
        held = [(delegation.COLLECTION, {"_id": row["_id"]}), ("users", {"id": delegator})]
        person = await db.users.find_one({"id": delegator}, {"_id": 0, "barn_id": 1}, session=session) or {}
        if resolve_barn_id(person) != barn_id:
            _deciding, read = await _membership_here(db, delegator, barn_id, session)
            held += [(barn_members.MEMBERSHIPS, {"_id": row_id}) for row_id in read]
        return held
    return []


async def _publisher_now(db, user: Dict[str, Any], capability: Optional[str], session):
    """Who the publisher is now, read in the commit's transaction as the request path reads them (core/auth,
    core/active_barn, core/delegation): their account, current (as the barn's member list reads a person,
    core/barn_members.person_is_current, which also refuses a closed account and a suspended role); in their home barn,
    their role there, and in another barn, the role of the membership that decides for them there; and, when
    ``capability`` is given, holding it now by that role or by a delegation standing now. Raises the refusal any request by them gets now: 403 "You are not a
    member of that barn", or the capability's own 403. Returns the request's user with the role (and delegated
    capability) they hold now, and the rows read for it, for the commit to hold."""
    from fastapi import HTTPException
    from core import active_barn, barn_members
    from core.permissions import has_capability, require
    from core.tenancy import resolve_barn_id
    user_id, barn_id = user.get("id"), resolve_barn_id(user)
    person = await db.users.find_one({"id": user_id}, barn_members.PERSON_PROJECTION, session=session) \
        if isinstance(user_id, str) and user_id else None
    if not person or not barn_members.person_is_current(person):
        raise HTTPException(403, active_barn.NOT_A_MEMBER)
    rows = [("users", {"id": user_id})]
    if resolve_barn_id(person) == barn_id:
        role = person.get("role")
    else:
        membership, read = await _membership_here(db, user_id, barn_id, session)
        if membership is None:
            raise HTTPException(403, active_barn.NOT_A_MEMBER)
        role = membership["role"]
        rows += [(barn_members.MEMBERSHIPS, {"_id": row_id}) for row_id in read]
    now = {**user, "role": role, "delegated_capabilities": []}
    if capability is not None:
        if not has_capability(now, capability):
            granted = await _delegation_here(db, user_id, barn_id, capability, session)
            if granted:
                now["delegated_capabilities"] = [capability]
                rows += granted
        require(now, capability)
    return now, rows


async def _as_publisher_now(db, user: Dict[str, Any], horse_id: str, write, *, may, capability, hold=True):
    """The one transaction ``commit_as_publisher`` and ``confirm_publisher`` run (see the first). ``hold=False`` (a
    receipt read, which writes nothing, #1888): the same reads and refusals, and no row held."""
    from fastapi import HTTPException
    from pymongo.read_concern import ReadConcern
    from pymongo.write_concern import WriteConcern
    from core import horse_scope

    async def attempt(session):
        horse = await db.horses.find_one(horse_scope.horse_read_filter(user, {"id": horse_id}), {"_id": 0},
                                         session=session)
        if horse is None:
            raise HTTPException(404, horse_scope.HORSE_NOT_FOUND)
        now, rows = await _publisher_now(db, user, capability, session)
        if may is not None:
            may(now, horse)
        if hold:
            for collection, query in [*rows, ("horses", {"id": horse_id})]:
                await _hold(db, collection, query, session)
        return await write(session)

    async with await db.client.start_session() as session:
        return await session.with_transaction(attempt, read_concern=ReadConcern("snapshot"),
                                              write_concern=WriteConcern("majority"))


async def confirm_publisher(db, user: Dict[str, Any], horse_id: str, *, may=None, capability=None,
                            hold: bool = True) -> None:
    """Replay authority (#1888): before a retry answers with a publication already made, or queues its email, the
    person retrying is read as ``commit_as_publisher`` reads a publisher, in the same transaction and with the same
    refusals: their account, the role their home barn or their membership here gives them now, ``capability`` (the
    original action's) by that role or a delegation standing now, the horse through the FD-27 fence, and ``may``.
    Nothing is written: the rows are held and left as they were, or with ``hold=False`` (a receipt read, #1888) only
    read. Raises the refusal any publication by them gets now."""
    async def nothing(_session):
        return None
    await _as_publisher_now(db, user, horse_id, nothing, may=may, capability=capability, hold=hold)


async def commit_as_publisher(db, user: Dict[str, Any], horse_id: str, write, *, may=None, capability=None):
    """FF-11-R005, the B12 correction and round D (#1864): an owner update is published only while its publisher may
    publish it.

    In one snapshot transaction the horse is read as the publisher reads it (their barn, and the FD-27 fence: a
    custodian its owner removed gets the horse's own 404); the publisher is read as they are now (``_publisher_now``:
    their account, the role their home barn or their membership here gives them, and ``capability`` by that role or a
    delegation standing now); ``may`` decides, with that role, what else their authority needs for this horse (raising
    its refusal); every row read for it is held (``_hold``: the publisher's account, their membership here, the
    delegation, the horse); and ``write(session)`` commits the publication. Authority lost before those reads is refused
    there; lost after them, the change conflicts with a hold and the transaction runs again on the rows as they are
    then, refused the same way. Nothing is published or sent on a refusal: the caller sends only after this returns.
    Returns what ``write`` returns."""
    return await _as_publisher_now(db, user, horse_id, write, may=may, capability=capability)


def changed_hands_after(horse: Optional[Dict[str, Any]], at: Any) -> bool:
    """Whether the horse's last recorded change of hands is dated after ``at``, an update's publication time. Its owners
    now were then not yet its owners, so the readers read now are not the update's: the publishing paths take the time
    first, read the readers after it, and refuse when this holds. A date that cannot be read shows no later change.
    This sees a change of hands written before the readers are read. One whose time is taken before the publication's
    and written after the readers are read is not seen: the update then names the seller, who no longer reads the horse,
    so no owner reads it (it fails closed). A lessee of that moment named on it still reads it while their lease still
    reads the horse."""
    stamp = fd08.parse_iso((horse or {}).get("ownership_transfer_last_at"))
    published = fd08.parse_iso(at)
    return bool(stamp and published and stamp > published)


def recorded(doc: Dict[str, Any]) -> Optional[List[str]]:
    """The audience stored at publish, or None for a row published before it was recorded."""
    audience = doc.get(AUDIENCE)
    return list(audience) if isinstance(audience, list) else None


def audience_clause(reader_ids: Iterable[str]) -> Dict[str, Any]:
    """A query clause for updates that may reach ``reader_ids``: a recorded audience naming one of them, or none recorded
    (decided by evidence). It only narrows what is read: ``reaches`` still decides every row."""
    ids = sorted({uid for uid in reader_ids if isinstance(uid, str) and uid})
    return {"$or": [{AUDIENCE: {"$in": ids}}, {AUDIENCE: None}]}


async def reaches(db, doc: Dict[str, Any], reader_ids: Iterable[str], cache: Optional[Cache] = None) -> bool:
    """Whether the update was published to any of ``reader_ids``: a reader, or the minors a guardian reads for. A
    recorded audience decides by membership; an older update, by evidence that one of them qualified when it was
    published. ``cache`` (any dict, one per request) saves repeated reads across rows and readers."""
    ids = [uid for uid in reader_ids if isinstance(uid, str) and uid]
    if not ids or not doc:
        return False
    audience = recorded(doc)
    if audience is not None:
        return any(uid in audience for uid in ids)
    if doc.get(AUDIENCE) is not None:
        return False   # an audience field that is not a list: unreadable, so nobody is shown to be in it
    cache = {} if cache is None else cache
    for uid in ids:
        if await _qualified_at_publication(db, doc, uid, cache):
            return True
    return False


async def _qualified_at_publication(db, doc: Dict[str, Any], uid: str, cache: Cache) -> bool:
    key = ("qualified", doc.get("id"), uid)
    if key in cache:
        return cache[key]
    proven = False
    try:
        published = fd08.parse_iso(doc.get("published_at"))
        readable = bool(published and doc.get("id") and doc.get("horse_id") and doc.get("barn_id"))
    except Exception:  # noqa: BLE001 - fail closed: an unreadable update withholds, never shows
        logger.exception("publication time unreadable for owner update %s", doc.get("id"))
        readable = False
    if readable:
        for source in (_owner_since, _lessee_then):
            try:
                if await source(db, doc, uid, published, cache):
                    proven = True
                    break
            except Exception:  # noqa: BLE001 - this source proves nothing; the others still decide
                logger.exception("publication evidence (%s) unreadable for owner update %s", source.__name__, doc.get("id"))
    cache[key] = proven
    return proven


async def _horse(db, doc: Dict[str, Any], cache: Cache) -> Optional[Dict[str, Any]]:
    from core import ownership_period   # read when used: harnesses stub core modules
    key = ("horse", doc["horse_id"])
    if key not in cache:
        cache[key] = await db.horses.find_one(
            {"id": doc["horse_id"]},
            {"_id": 0, ownership_period.MERGE_FENCE: 1, "ownership_transfer_last_at": 1, "ownership_transfer_last_id": 1,
             **{field: 1 for field in ownership_period.OWNER_FIELDS}})
    return cache[key]


async def _owner_since(db, doc: Dict[str, Any], uid: str, published: datetime, cache: Cache) -> bool:
    """Their present ownership began, by the recorded changes of hands, at or before the publication, and the change of
    hands in effect at the publication names them as its new owner (``_new_owner_then``). Evidence for an owner named
    on the horse's owner fields only: the previous owner's fence also counts someone who owns through an owner record
    (#1888, the lead's ruling on 4015cd75), and that is not taken here as evidence that an update reached them (the
    fresh review of ed8b7a82: unchanged by that ruling)."""
    from core import ownership_period   # read when used: harnesses stub core modules
    horse = await _horse(db, doc, cache)
    if horse is None or horse.get(ownership_period.MERGE_FENCE):
        return False   # unreadable, or merged from two profiles whose histories cannot both be spoken for
    if not _owns_now(horse, uid, ownership_period.OWNER_FIELDS):
        return False
    cut = await ownership_period.cut_for(db, [uid], doc["horse_id"], cache.setdefault(("cuts",), {}))
    if cut == ownership_period.EVERY_ROW:
        return False   # no usable record
    if not cut:
        # Not an owner now, never transferred, or named among the owners before every recorded change. Only the last
        # is evidence: an owner now, and before the last change of hands, was one at it, so from then on.
        stamp = horse.get("ownership_transfer_last_at")
        if not stamp:
            return False
        cut = stamp
    began = fd08.parse_iso(cut)
    if began is None or began > published:
        return False
    return await _new_owner_then(db, doc, horse, uid, published, cache)


def _new_owner(change: Dict[str, Any]) -> Optional[str]:
    """Whom a change of hands names as its new owner: ``to_owner_user_id`` on a transfer request, ``to_owner_id`` on a
    management note (routes/horses.py, core/horse_ownership_transfers)."""
    for field in ("to_owner_user_id", "to_owner_id"):
        value = change.get(field)
        if isinstance(value, str) and value:
            return value
    return None


async def _new_owner_then(db, doc: Dict[str, Any], horse: Dict[str, Any], uid: str, published: datetime,
                          cache: Cache) -> bool:
    """The B12 ruling: dated evidence that they owned the horse when the update was published. Every change of hands
    leaves its new owner the horse's sole owner, so they must be the new owner of the change in effect then: the last
    change (the one stamped on the horse) for an update published since it, and otherwise the newest change dated at or
    before the publication (each of them, if several share that date). A change that cannot be found, read or dated
    names nobody."""
    stamp = fd08.parse_iso(horse.get("ownership_transfer_last_at"))
    if stamp is None:
        return False
    if published >= stamp:
        last = await _last_change(db, horse, cache)
        return last is not None and _new_owner(last) == uid
    then = [(at, change) for at, change in await _changes(db, doc["horse_id"], cache) if at is None or at <= published]
    if not then or any(at is None for at, _change in then):
        return False   # no change in effect then, or one whose date cannot be read
    latest = max(at for at, _change in then)
    return all(_new_owner(change) == uid for at, change in then if at == latest)


async def _last_change(db, horse: Dict[str, Any], cache: Cache) -> Optional[Dict[str, Any]]:
    """The change of hands stamped on the horse (``ownership_transfer_last_id``), or None. Remembered for the request
    only once read: a read that fails is tried again for the next reader."""
    from core import ownership_period   # read when used: harnesses stub core modules
    last_id = horse.get("ownership_transfer_last_id")
    if not isinstance(last_id, str) or not last_id:
        return None
    key = ("change", last_id)
    if key not in cache:
        found = None
        for collection in ownership_period.TRANSFER_COLLECTIONS:
            found = await db[collection].find_one({"id": last_id}, {"_id": 0, "to_owner_user_id": 1, "to_owner_id": 1})
            if found is not None:
                break
        cache[key] = found
    return cache[key]


async def _changes(db, horse_id: str, cache: Cache) -> List[Any]:
    """The horse's finished changes of hands, each with its date (None when unreadable), read as core/ownership_period
    reads them, and no more of them than it reads."""
    from core import ownership_period   # read when used: harnesses stub core modules
    key = ("changes", horse_id)
    if key not in cache:
        out = []
        for collection, status, at_field in ownership_period.HISTORY:
            rows = await db[collection].find({"horse_id": horse_id, "status": status},
                                             {"_id": 0, at_field: 1, "to_owner_user_id": 1, "to_owner_id": 1}
                                             ).to_list(ownership_period.HISTORY_CAP + 1)
            out.extend((fd08.parse_iso(row.get(at_field)), row) for row in rows)
        cache[key] = out
    return cache[key]


def _owns_now(horse: Dict[str, Any], uid: str, fields: Iterable[str]) -> bool:
    """Named on the horse's owner fields now (a list, or one id stored alone), as core/ownership_period reads them."""
    for field in fields:
        value = horse.get(field)
        if uid in (value if isinstance(value, list) else [value]):
            return True
    return False


async def _lessee_then(db, doc: Dict[str, Any], uid: str, published: datetime, cache: Cache) -> bool:
    """A lessee grant for the horse that was active at the publication."""
    return any(_lease_active_at(grant, published) for grant in await _leases(db, doc, uid, cache))


async def _leases(db, doc: Dict[str, Any], uid: str, cache: Cache) -> List[Dict[str, Any]]:
    """All their lessee grants for the horse, issued in the update's barn (a lease reads the horse only there), however
    many ended before: the one that proves them may be any of them."""
    key = ("leases", doc["horse_id"], doc["barn_id"], uid)
    if key not in cache:
        cache[key] = await db[fd08.COLLECTION].find(
            {"horse_id": doc["horse_id"], "barn_id": doc["barn_id"], "grant_type": fd08.GRANT_TYPE, "grantee_user_id": uid},
            {"_id": 0, "activated_at": 1, "history": 1, **{field: 1 for field in _LEASE_END_FIELDS}}).to_list(None)
    return cache[key]


def _lease_active_at(grant: Dict[str, Any], at: datetime) -> bool:
    """Activated at or before ``at``; no end or revocation at or before it, and not held then, by the grant's fields
    and its history. A date that cannot be read proves nothing."""
    activated = fd08.parse_iso(grant.get("activated_at"))
    if activated is None or activated > at:
        return False
    for field in _LEASE_END_FIELDS:
        value = grant.get(field)
        if value in (None, ""):
            continue
        ended = fd08.parse_iso(value)
        if ended is None or ended <= at:
            return False
    history = grant.get("history")
    if not isinstance(history, list):
        return False
    before = []   # the endings, holds and keeps at or before ``at``, in the order the history records them
    for entry in history:
        if not isinstance(entry, dict):
            return False
        event = entry.get("event")
        if event not in LEASE_ENDINGS and event not in (LEASE_HELD, LEASE_KEPT):
            continue
        when = fd08.parse_iso(entry.get("at"))
        if when is None:
            return False
        if when <= at:
            before.append((when, event))
    held = False
    for _when, event in sorted(before, key=lambda change: change[0]):
        if event in LEASE_ENDINGS:
            return False
        held = event == LEASE_HELD
    return not held
