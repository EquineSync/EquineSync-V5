"""Service-visit requests with preferred timing and a response deadline (FF-26-R003),
behind PROVIDER_FEATURES=visit_requests (accepting also needs provider_visits).

A visit request is never an access request (core/provider_client_requests.py
handles those): the provider must already hold a grant on every requested
horse. The horse's owner side (a direct owner or an owner-record person; a
minor owner's guardian through a standing link that grants ``GUARDIAN_VISIT_REQUEST_SCOPE``, while
``PROVIDER_FEATURES`` names ``guardian_visit_requests``: founder C20, 8 Nov 2026), or
the barn's management in the horse's barn, asks a provider for a service, with preferred timing (the visit timing shapes:
exact, window or day) and a date by which to answer. The provider accepts,
which plans the visit (core/provider_visits.plan, once, under the operation id
``visit-request-<id>``, optionally with adjusted timing), or declines with a
reason. An unanswered request expires at its deadline; the requester may
withdraw while it is open. Nothing is booked or charged by a request.

Planning needs the provider's Premium capability, as a directly planned visit
does (routes/provider_visits.py). A request comes from an adult; when the
provider's grant hides the owner's identity, the requester's name is withheld.
A visit planned by an accept that never finished is cancelled when the request
is withdrawn or declined, or when a retried accept finds it closed (expired
included), or when a guardian's request is closed because its asker no longer
speaks for its horses (``closed``, below); nothing cancels it on expiry alone.

**A guardian's request** (founder C20, 8 Nov 2026; behind ``guardian_visit_requests``). A minor owner's guardian
asks as the owner side through a standing link granting ``GUARDIAN_VISIT_REQUEST_SCOPE``, for a ward known to be
a minor. The row records ``requested_through`` ``guardian``. It stays theirs only while they still speak for every
horse on it; once they don't (a link suspended, disputed, expired or restricted since, a horse moved, or the
switch off), it ends the next time the provider lists or answers it (stored as ``closed``, served as ``withdrawn``;
audited, and any unfinished planned visit cancelled). Closing is final: a guardian standing again asks again.

**A barn's request** (Care's grouped provider visits, FF-10; contract agreed by
Providers, Care and the lead, 1 Nov 2026). A request made by the barn's
management (``requested_as`` ``management``) belongs to the barn's management:
only current barn management of its barn reads it (``get``), retries it or
withdraws it, the manager who sent it included; an owner's own request (one
whose requester is the owner side of every horse on it, ``is_owner_request``,
as asking reads it; or one made before ``requested_as`` was recorded) stays the
owner's alone. ``create`` takes an optional
``operation_id``, scoped to the barn for a management request and to the
requester for an owner's (the same id returns the same request; another
request under it is refused) and, for a management request, a ``source``
naming where it came from (``{"kind": "care_group_visit", "id": ...}``), stored and shown to the
provider.

**The owner side hears about a group visit** (``tell_owner_side``; lead and Care,
1 Nov 2026, under the founder's 15:21Z transparency rule). On a request from a
barn's group visit, each horse's owner side is told when the visit is planned
(accepted), rescheduled, cancelled or declined: the horse's deciders
(``provider_dormancy.deciders``: current adult owners, owner-record people, a
minor owner's verified guardians) and its active leasees, resolved when the
notice is written. In-app only, one notice per person, horse and event, linked
to the horse's page, with none of the provider's words (no reasons, no notes).
Providers is the one sender of visit notices; Care sends none about the visit.
"""
from __future__ import annotations

import hashlib
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from core import provider_features
from core import provider_visits as pv
from core.account_memberships import PRINCIPAL_STATUS_PROJECTION, principal_is_current
from core.care_item_instructions import stopped_as_a_minor
from core.provider_access import grant_redactions, is_provider_user, provider_grants, require_provider_horse_access
from core.tenancy import resolve_barn_id

FEATURE = "visit_requests"
COLLECTION = "provider_visit_requests"
MANAGEMENT_ROLES = ("admin", "barn_owner", "barn_manager")
MAX_RESPOND_DAYS = 30
OPEN, ACCEPTED, DECLINED, WITHDRAWN, EXPIRED = "open", "accepted", "declined", "withdrawn", "expired"
CLOSED = "closed"   # a guardian's open request whose asker no longer speaks for its horses (C20; fails closed)
DELETED_NAME = "Deleted User"
CANCEL_DUE = "visit_cancel_due"   # on a request a deletion withdrew, until the visit planned for it is dealt with
PERSON_FIELDS = ("requested_by",)
SYSTEM_ACTOR = {"id": None, "full_name": "EquineSync", "role": "system"}   # as core/account_lifecycle.py
OWNER, MANAGEMENT = "owner", "management"   # requested_as
SOURCE_KINDS = ("care_group_visit",)
# The minor_safety authority scope that lets a minor owner's guardian ask a provider for a visit: a care decision,
# not messaging (lead, 1 Nov 2026, R1). Founder C20 (8 Nov 2026): a guardian may ask. It is the scope a guardian
# already acts as the owner under for grants (leasee_grants.GUARDIAN_GRANT_AUTHORITY_SCOPE, founder C104), and it
# counts only while PROVIDER_FEATURES names guardian_visit_requests; off, a guardian cannot ask, and the barn or an
# adult owner can.
GUARDIAN_FEATURE = "guardian_visit_requests"
GUARDIAN_VISIT_REQUEST_SCOPE = "RELATIONSHIP_ADMINISTRATION"


def guardian_scope(env=None) -> Optional[str]:
    """The scope a guardian's link must grant to ask, or None while guardians can't ask (the switch is off)."""
    return GUARDIAN_VISIT_REQUEST_SCOPE if provider_features.enabled(GUARDIAN_FEATURE, env) else None


THROUGH_GUARDIAN = "guardian"   # requested_through: an owner's request made as a minor owner's guardian


_OPERATION = re.compile(r"^[A-Za-z0-9_-]{8,120}$")


def enabled(env=None) -> bool:
    return provider_features.enabled(FEATURE, env)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _text(value: Any, limit: int, field: str, *, required: bool = False) -> Optional[str]:
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise HTTPException(422, f"{field} is required.")
        return None
    if not isinstance(value, str) or len(value.strip()) > limit:
        raise HTTPException(422, f"{field} is text of at most {limit} characters.")
    return value.strip()


async def ensure_indexes(db) -> None:
    await db[COLLECTION].create_index("id", unique=True, name="provider_visit_requests_id")
    await db[COLLECTION].create_index([("provider_user_id", 1), ("created_at", -1)],
                                      name="provider_visit_requests_by_provider")
    await db[COLLECTION].create_index([("requested_by", 1), ("created_at", -1)],
                                      name="provider_visit_requests_by_requester")
    # An operation id is the barn's for a management request and the requester's for an owner's, so no one in
    # another barn (or another owner) can take an id the barn will use.
    await db[COLLECTION].create_index([("operation_scope", 1), ("operation_id", 1)], unique=True,
                                      name="provider_visit_requests_operation_scope",
                                      partialFilterExpression={"operation_id": {"$type": "string"}})


def status_of(row: Dict[str, Any], now: Optional[datetime] = None) -> str:
    if row.get("status") == OPEN and row.get("respond_by") and (now or _now()).isoformat() > row["respond_by"]:
        return EXPIRED
    return row.get("status")


def _view(row: Dict[str, Any]) -> Dict[str, Any]:
    keys = ("id", "provider_user_id", "provider_name", "barn_id", "horse_ids", "horse_names", "category",
            "service", "preferred_timing", "respond_by", "note", "requested_by_name", "visit_id",
            "decision_reason", "decided_at", "created_at", "source")
    status = status_of(row)   # one served status for a request that ended without an answer; the row keeps its own
    return {**{k: row.get(k) for k in keys}, "status": WITHDRAWN if status == CLOSED else status}


def _is_management(user: Dict[str, Any], barn_id: Any) -> bool:
    role = (user.get("role") or "").strip().lower()
    return bool(barn_id) and role in MANAGEMENT_ROLES and resolve_barn_id(user) == barn_id


async def _basis(db, user: Dict[str, Any], horse: Dict[str, Any]) -> Optional[str]:
    """How this person is on the horse's owner side for asking (founder, 31 Oct 2026; lead, 1 Nov), or None: a direct
    owner or an owner-record person (core/care_item_instructions.owner_side_basis); a minor owner's guardian only
    through a link that stands and grants GUARDIAN_VISIT_REQUEST_SCOPE, for a ward known to be a minor, as a guardian
    grants access (leasee_grants.owner_standing, known_only), and not at all while the switch is off (lead R1; C20)."""
    from core import care_item_instructions as cii   # at call time: test harnesses stub core modules
    scope = guardian_scope()
    barn_id = horse.get("barn_id") or ""
    basis = await cii.owner_side_basis(db, user, horse, barn_id, guardian_scope=scope)
    if basis in (cii.OWNER_SIDE_OWNER, cii.OWNER_SIDE_RECORD):
        return basis
    if basis == cii.OWNER_SIDE_GUARDIAN and scope is not None and await cii.guardian_of_minor_owner(
            db, user, horse, barn_id, guardian_scope=scope, known_only=True):
        return basis
    return None


async def _speaks(db, user: Dict[str, Any], horse: Dict[str, Any]) -> bool:
    return await _basis(db, user, horse) is not None


async def _through_guardian(db, user: Dict[str, Any], horses: List[Dict[str, Any]]) -> bool:
    from core import care_item_instructions as cii
    if guardian_scope() is None:   # off, no one asks as a guardian
        return False
    return any([await _basis(db, user, horse) == cii.OWNER_SIDE_GUARDIAN for horse in horses])


async def _still_speaks(db, user: Dict[str, Any], row: Dict[str, Any]) -> bool:
    """A request made as a guardian stays theirs only while they still speak for every horse on it: a link that is
    suspended, disputed, expired or restricted since, or the switch turned off, ends what it lets them read or do
    (fails closed, lead 2 Nov 2026)."""
    if row.get("requested_through") != THROUGH_GUARDIAN:
        return True
    for horse_id in row.get("horse_ids") or []:
        horse = await db.horses.find_one({"id": horse_id}, {"_id": 0})
        if not horse or horse.get("barn_id") != row.get("barn_id") or not await _speaks(db, user, horse):
            return False
    return True


async def _still_acts(db, user: Dict[str, Any], row: Dict[str, Any]) -> bool:
    return _may_act(user, row) and await _still_speaks(db, user, row)


async def _asker_stands(db, row: Dict[str, Any]) -> bool:
    if row.get("requested_through") != THROUGH_GUARDIAN:
        return True
    me = await db.users.find_one({"id": row.get("requested_by")}, {"_id": 0}) if row.get("requested_by") else None
    return bool(me) and principal_is_current(me) and await _still_speaks(db, me, row)


async def _close_if_lapsed(db, row: Dict[str, Any]) -> Dict[str, Any]:
    """A guardian's open request whose asker no longer speaks for its horses (the link suspended, disputed, expired or
    restricted since, or the switch off) is closed when the provider reads or answers it: no one may still act for
    the minor's horse through it, and nobody else can withdraw an owner's request (fails closed, lead 2 Nov 2026)."""
    if status_of(row) != OPEN or await _asker_stands(db, row):
        return row
    now = _now().isoformat()
    done = await db[COLLECTION].update_one({"id": row["id"], "status": OPEN, "version": row.get("version")},
                                           {"$set": {"status": CLOSED, "decided_at": now,
                                                     "closed_reason": "asker_no_longer_speaks"}, "$inc": {"version": 1}})
    row = await db[COLLECTION].find_one({"id": row["id"]}, {"_id": 0})
    if done.modified_count == 1:   # this call closed it: say so once, and end what an unfinished accept planned
        await _tell_provider_it_ended(db, row)
        cancelled = await _cancel_unfinished(db, row)
        from core import audit   # at call time: test harnesses stub core modules
        await audit.record(action="provider_visit_request.closed", user=SYSTEM_ACTOR, barn_id=row.get("barn_id"),
                           resource_type="provider_visit_request", resource_id=row["id"],
                           metadata={"reason": "asker_no_longer_speaks", "requested_by": row.get("requested_by"),
                                     "horse_ids": row.get("horse_ids"), "visit_cancelled": cancelled})
    return row


async def _may_request(db, user: Dict[str, Any], horse: Dict[str, Any]) -> bool:
    return _is_management(user, horse.get("barn_id")) or await _speaks(db, user, horse)


async def is_owner_request(db, user: Dict[str, Any], horses: List[Dict[str, Any]], barn_id: Any = None) -> bool:
    """Whether a request about these horses is the user's own (an owner's): they are on the owner side of every one.
    It classifies a request; it does not authorise one (``create`` checks who may ask, and refuses a minor, on its
    own). A minor is never making an owner's request here. ``create`` decides with this, and Care's group visits
    are to call it before sending (FF-10, not yet built), so the two never disagree.
    ``user`` is the request's user as core/auth leaves it (its barn and role put in place by active_barn); ``horses``
    are the full horse documents; ``barn_id`` is accepted for the caller's clarity and must be the horses' barn."""
    if not horses or (barn_id is not None and any(h.get("barn_id") != barn_id for h in horses)):
        return False
    if await stopped_as_a_minor(db, user, horses[0].get("barn_id") or ""):
        return False
    for horse in horses:
        if not await _speaks(db, user, horse):
            return False
    return True


def _may_act(user: Dict[str, Any], row: Dict[str, Any]) -> bool:
    """A request the barn's management made is the barn's: only its current management acts on it, the manager who
    sent it included (one who has left the barn or the role no longer does). An owner's own request (and one made
    before ``requested_as`` was recorded) is only the requester's."""
    if row.get("requested_as") == MANAGEMENT:
        return _is_management(user, row.get("barn_id"))
    return bool(user.get("id")) and row.get("requested_by") == user.get("id")


def _scope(requested_as: str, barn_id: Any, user: Dict[str, Any]) -> str:
    return f"barn:{barn_id}" if requested_as == MANAGEMENT else f"user:{user.get('id')}"


def _scopes(user: Dict[str, Any], barn_id: Any, first: str) -> List[str]:
    """Every scope this user's earlier request under an id can be in, the one this request computes first: their
    own, and their barn's while they are its management (so a retry after the horses' ownership changed finds the
    request instead of making a second)."""
    every = [f"user:{user.get('id')}"] + ([f"barn:{barn_id}"] if _is_management(user, barn_id) else [])
    return [first] + [s for s in every if s != first]


def _source(value: Any) -> Optional[Dict[str, str]]:
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != {"kind", "id"} or value.get("kind") not in SOURCE_KINDS \
            or not isinstance(value.get("id"), str) or not 1 <= len(value["id"].strip()) <= 120:
        raise HTTPException(422, f"source is {{kind, id}} with kind one of: {', '.join(SOURCE_KINDS)}.")
    return {"kind": value["kind"], "id": value["id"].strip()}


def _same_request(row: Dict[str, Any], body: Dict[str, Any], ids: List[str], timing: Dict[str, Any],
                  source: Optional[Dict[str, str]]) -> bool:
    return (row.get("provider_user_id") == body.get("provider_user_id")
            and sorted(row.get("horse_ids") or []) == sorted(ids) and row.get("category") == body.get("category")
            and row.get("service") == (body.get("service") or "").strip()
            and row.get("preferred_timing") == timing and row.get("source") == source
            and row.get("note") == _text(body.get("note"), 2000, "note"))


async def _replay(db, user: Dict[str, Any], barn_id: Any, scope: str, operation_id: str, body: Dict[str, Any],
                  ids: List[str], timing: Dict[str, Any], source: Optional[Dict[str, str]]) -> Optional[Dict[str, Any]]:
    """The request already made under this operation id in a scope this user acts in (this request's own scope
    first, then their other), with the same content; another request under the id is refused."""
    row = None
    for where in _scopes(user, barn_id, scope):
        row = await db[COLLECTION].find_one({"operation_scope": where, "operation_id": operation_id}, {"_id": 0})
        if row:
            break
    if not row:
        return None
    if not await _still_acts(db, user, row) or not _same_request(row, body, ids, timing, source):
        raise HTTPException(409, "That operation_id names another visit request.")
    return {**_view(row), "replayed": True}


async def create(db, user: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    if is_provider_user(user):
        raise HTTPException(403, "A provider plans visits directly.")
    operation_id = body.get("operation_id")
    if operation_id is not None and (not isinstance(operation_id, str) or not _OPERATION.fullmatch(operation_id)):
        raise HTTPException(422, "operation_id is 8 to 120 letters, digits, _ or -")
    source = _source(body.get("source"))
    ids = list(dict.fromkeys(body.get("horse_ids") or []))
    if not 1 <= len(ids) <= pv.MAX_HORSES or not all(isinstance(h, str) for h in ids):
        raise HTTPException(422, f"Choose 1 to {pv.MAX_HORSES} horses.")
    horses = [await db.horses.find_one({"id": h}, {"_id": 0}) for h in ids]   # whole: the owner side reads owners
    for horse in horses:
        if not horse or not await _may_request(db, user, horse):
            raise HTTPException(404, "Horse not found")
    if len({h.get("barn_id") for h in horses}) != 1:
        raise HTTPException(422, "One visit covers horses in one barn.")
    if body.get("category") not in pv.CATEGORIES:
        raise HTTPException(422, f"category must be one of: {', '.join(pv.CATEGORIES)}")
    service = _text(body.get("service"), 200, "service", required=True)
    timing = pv.normalize_timing(body.get("preferred_timing"))
    barn_id = horses[0].get("barn_id")
    # A manager asking only about horses they are the owner side of asks as an owner; otherwise it is the barn's.
    own = await is_owner_request(db, user, horses, barn_id)
    requested_as = MANAGEMENT if _is_management(user, barn_id) and not own else OWNER
    scope = _scope(requested_as, barn_id, user)
    if source and requested_as != MANAGEMENT:
        raise HTTPException(422, "Only the barn's management names a source.")
    if operation_id:   # a retry returns what was made, without re-checking a deadline that has since moved on
        await ensure_indexes(db)
        replayed = await _replay(db, user, barn_id, scope, operation_id, body, ids, timing, source)
        if replayed:
            return replayed
    ends = await pv.timing_ends(db, timing, horses[0].get("barn_id"))
    if ends is not None and ends <= _now():
        raise HTTPException(422, "preferred_timing is in the past.")
    if await stopped_as_a_minor(db, user, horses[0].get("barn_id")):
        raise HTTPException(403, "A visit request comes from an adult owner or the barn's management.")
    try:
        respond_by = datetime.fromisoformat(body.get("respond_by")) if isinstance(body.get("respond_by"), str) else None
    except ValueError:
        respond_by = None
    now = _now()
    if not respond_by or respond_by.tzinfo is None or respond_by <= now \
            or respond_by > now + timedelta(days=MAX_RESPOND_DAYS):
        raise HTTPException(422, f"respond_by is a time with an offset, from now to {MAX_RESPOND_DAYS} days away.")
    fields = {**PRINCIPAL_STATUS_PROJECTION, "role": 1, "full_name": 1, "barn_id": 1, "email": 1,
              "email_verified": 1}   # provider_grants links a catalogue email only to a proven inbox
    provider = await db.users.find_one({"id": body.get("provider_user_id")}, fields) \
        if isinstance(body.get("provider_user_id"), str) else None
    if not provider or not principal_is_current(provider) or not is_provider_user(provider):
        raise HTTPException(404, "Provider not found")
    try:   # a visit request rides on an existing grant; it is never an access request
        for h in ids:
            await require_provider_horse_access(db, provider, h)
    except HTTPException:
        raise HTTPException(409, "That provider does not have access to every one of these horses; "
                                 "ask them to request access first.") from None
    grants = await provider_grants(db, provider)
    hidden = any("owner_identity" in grant_redactions(grants, h) for h in ids)   # the grant hides who owns it
    who = None if hidden else user.get("full_name")
    row = {"id": f"pvr_{uuid.uuid4().hex[:24]}", "provider_user_id": provider["id"],
           "provider_name": provider.get("full_name"), "barn_id": horses[0].get("barn_id"), "horse_ids": ids,
           "horse_names": [h.get("name") for h in horses], "category": body["category"], "service": service,
           "preferred_timing": timing, "respond_by": respond_by.astimezone(timezone.utc).isoformat(),
           "note": _text(body.get("note"), 2000, "note"), "requested_by": user["id"],
           "requested_by_name": who, "status": OPEN, "visit_id": None, "decision_reason": None,
           "decided_at": None, "created_at": now.isoformat(), "version": 1, "requested_as": requested_as,
           "operation_id": operation_id, "operation_scope": scope if operation_id else None, "source": source,
           # Made as a minor owner's guardian: kept, so it stays theirs only while that still holds (C20).
           "requested_through": THROUGH_GUARDIAN if requested_as == OWNER and await _through_guardian(db, user, horses)
           else None}
    await ensure_indexes(db)
    for_group = " for the barn's group visit" if source else ""
    from pymongo.errors import DuplicateKeyError
    try:
        await db[COLLECTION].insert_one(dict(row))
    except DuplicateKeyError:   # the same operation raced in
        replayed = await _replay(db, user, barn_id, scope, operation_id, body, ids, timing, source) \
            if operation_id else None
        if not replayed:
            raise
        return replayed
    await _notify(db, provider["id"], row, "provider_visit_request.created",
                  f"Visit request: {service}", f"{who or 'A client'} asks for {service}{for_group}; "
                  f"answer by {row['respond_by'][:10]}.", "/service-provider/visit-requests")
    return {**_view(row), "replayed": False}


async def _notify(db, user_id: str, row: Dict[str, Any], event: str, title: str, summary: str, link: str) -> None:
    now = _now().isoformat()
    from core import in_app_notices  # C47: the one in-app notice writer (call time)
    await in_app_notices.insert_one(db, {
        "id": str(uuid.uuid4()), "user_id": user_id, "event_id": row["id"], "event_type": event,
        "category": "providers", "title": title, "summary": summary, "link": link, "link_label": "Open",
        "task_id": None, "subject_horse_ids": list(row.get("horse_ids") or []), "occurred_at": now,
        "read_at": None, "created_at": now})


async def _tell_provider_it_ended(db, row: Dict[str, Any]) -> None:
    """The one notice a provider gets when a request ends without their answer, the same however it ended. Sent by the
    call that ended it, so once. The request has ended by then: a notice that can't be written is logged, not raised."""
    try:
        await _notify(db, row["provider_user_id"], row, "provider_visit_request.withdrawn",
                      f"Visit request no longer open: {row['service']}", "There's nothing for you to answer.",
                      "/service-provider/visit-requests")
    except Exception:
        logging.getLogger(__name__).exception("Could not tell the provider that visit request %s ended", row.get("id"))


GROUP_EVENTS = {
    "planned": ("{provider} will make the barn's group {category} visit for {horse}",
                "The visit is planned. Open the horse to see when."),
    "rescheduled": ("The barn's group {category} visit for {horse} has moved",
                    "{provider} changed when the visit happens. Open the horse to see the new time."),
    "cancelled": ("The barn's group {category} visit for {horse} is cancelled",
                  "{provider} cancelled the visit."),
    "declined": ("{provider} declined the barn's group {category} visit for {horse}",
                 "The barn's management will follow up."),
}


async def _owner_side(db, horse: Dict[str, Any]) -> List[str]:
    """Who hears about this horse's visit, now: its deciders and its active leasees (never the minor)."""
    from core import leasee_grants as fd08
    from core.provider_dormancy import deciders
    from core.provider_lessee_reads import is_active_lessee
    people = set(await deciders(db, horse))
    for uid in horse.get(fd08.HORSE_FIELD) or []:
        lessee = await db.users.find_one({"id": uid}, {"_id": 0, "id": 1, "role": 1}) if isinstance(uid, str) else None
        if lessee and uid not in people and await is_active_lessee(db, lessee, horse):
            people.add(uid)
    return sorted(people)


async def tell_owner_side(db, request: Dict[str, Any], event: str, *, revision: Any = 0,
                          flags: Optional[Dict[str, Any]] = None) -> int:
    """On a request from a barn's group visit: tell each horse's owner side that the visit was ``event``. One notice
    per person, horse, event and visit revision (a replay writes nothing new). Never raises; returns how many were
    written. ``flags``: fields each notice also carries (core/phone_notifications.flags)."""
    if (request.get("source") or {}).get("kind") != "care_group_visit" or event not in GROUP_EVENTS:
        return 0
    written = 0
    try:
        title_t, summary_t = GROUP_EVENTS[event]
        provider = request.get("provider_name") or "Your provider"
        # The provider never; the requester only where they get their own notice (accepted, declined).
        skip = {request.get("provider_user_id")} | ({request.get("requested_by")} if event in ("planned", "declined")
                                                    else set())
        now = _now().isoformat()
        from pymongo.errors import DuplicateKeyError
        for hid in request.get("horse_ids") or []:
            horse = await db.horses.find_one({"id": hid}, {"_id": 0})
            if not horse:
                continue
            words = {"provider": provider, "category": request.get("category") or "provider",
                     "horse": horse.get("name") or "your horse"}
            for uid in await _owner_side(db, horse):
                if uid in skip:
                    continue
                event_id = f"{request['id']}:{event}:{revision}"
                key = hashlib.sha256(f"{uid}|{hid}|{event_id}".encode()).hexdigest()[:32]
                try:
                    from core import in_app_notices  # C47: the one in-app notice writer (call time)
                    await in_app_notices.insert_one(db, {
                        "_id": f"pvr_group_{key}", "id": f"pvr_group_{key}", "user_id": uid, "event_id": event_id,
                        "event_type": f"provider_visit.group_{event}", "category": "providers",
                        "title": title_t.format(**words), "summary": summary_t.format(**words),
                        "task_id": None, "subject_horse_ids": [hid], "occurred_at": now, "read_at": None,
                        "created_at": now, **(flags or {})})
                    written += 1
                except DuplicateKeyError:
                    pass   # told already
    except Exception:   # the provider's action stands; a lost notice is logged, never a failed accept or change
        logging.getLogger(__name__).exception("Group-visit notice %s failed for %s", event, request.get("id"))
    return written


async def visit_changed(db, visit: Dict[str, Any], event: str) -> int:
    """After the provider reschedules or cancels a visit: if a barn's group-visit request planned it, tell the owner
    side. The visit names its request through the accept's operation id (``visit-request-<id>``)."""
    op = visit.get("operation_id") or ""
    if not enabled() or not isinstance(op, str) or not op.startswith("visit-request-"):
        return 0
    try:
        request = await db[COLLECTION].find_one({"id": op[len("visit-request-"):], "visit_id": visit.get("id")},
                                                {"_id": 0})
    except Exception:   # the provider's change is saved; a lost notice is logged, never a failed change
        logging.getLogger(__name__).exception("Group-visit lookup failed for visit %s", visit.get("id"))
        return 0
    if not request:
        return 0
    from core import phone_notifications   # call time: harnesses stub core modules
    flags = None
    if event == "rescheduled" and phone_notifications.enabled() and await pv.moved_later_today(db, visit):
        flags = phone_notifications.flags(moved_later_today=True)   # a same-day push (the lead's answer 2)
    return await tell_owner_side(db, request, event, revision=visit.get("revision"), flags=flags)


async def for_provider(db, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    if not is_provider_user(user):
        raise HTTPException(403, "Service provider account required")
    rows = await db[COLLECTION].find({"provider_user_id": user.get("id")}, {"_id": 0}) \
        .sort("created_at", -1).to_list(500)
    out = []
    for row in rows:
        try:
            row = await _close_if_lapsed(db, row)
        except Exception:   # shown as it is; answering it checks again and fails closed
            logging.getLogger(__name__).exception("Could not check a guardian's request %s", row.get("id"))
        out.append(_view(row))
    return out


async def mine(db, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The requests this user made that are still theirs to see: an owner's own, and a barn's while they are its
    management (one who has left the barn or the role no longer sees the barn's)."""
    rows = await db[COLLECTION].find({"requested_by": user.get("id")}, {"_id": 0}).sort("created_at", -1).to_list(500)
    return [_view(r) for r in rows if await _still_acts(db, user, r)]


async def _still_management(db, user_id: Any, barn_id: Any) -> bool:
    """Whether this person is, now, management of the barn, on exactly the basis a request of theirs would use: the
    stored account, put in that barn by core/active_barn.apply_active_barn (home barn, or an active facility
    membership there), then the same management check; a current account."""
    from core.active_barn import apply_active_barn
    me = await db.users.find_one({"id": user_id}, {"_id": 0}) if isinstance(user_id, str) else None
    if not barn_id or not principal_is_current(me):
        return False
    me["barn_id"] = resolve_barn_id(me)            # as core/auth does first: a legacy account's home is the primary
    try:
        await apply_active_barn(db, me, barn_id)   # on this copy only; refuses a barn they do not belong to
    except HTTPException:
        return False
    return _is_management(me, barn_id)


async def _tell_requester(db, row: Dict[str, Any], event: str, title: str, summary: str, link: str) -> None:
    """The requester hears the provider's answer while the request is still theirs: a barn's request is told to the
    manager who sent it only while they are its management (the barn reads the outcome with ``get``)."""
    if row.get("requested_as") == MANAGEMENT and not await _still_management(db, row.get("requested_by"),
                                                                             row.get("barn_id")):
        return
    try:   # the answer has landed; a failed check here tells no one rather than failing the provider's call
        if not await _asker_stands(db, row):
            return
    except Exception:
        logging.getLogger(__name__).exception("Could not check a guardian requester for %s", row.get("id"))
        return
    await _notify(db, row["requested_by"], row, event, title, summary, link)


async def get(db, user: Dict[str, Any], request_id: str) -> Dict[str, Any]:
    """One request, for its requester or, for a barn's request, any current management of its barn; 404 else."""
    row = await db[COLLECTION].find_one({"id": request_id}, {"_id": 0}) if isinstance(request_id, str) else None
    if not row or not await _still_acts(db, user, row):
        raise HTTPException(404, "Request not found")
    return _view(row)


async def get_by_operation(db, user: Dict[str, Any], barn_id: Any, operation_id: Any) -> Optional[Dict[str, Any]]:
    """The barn's request made under this operation id, for any current management of the barn; None when the barn
    has none under it. Care settles a group-visit send that stopped before it kept the request id from this, since a
    retried ``create`` checks who is asking and the horses before it finds the operation (Care, 2 Nov 2026)."""
    if not isinstance(operation_id, str) or not _OPERATION.fullmatch(operation_id):
        raise HTTPException(422, "operation_id is 8 to 120 letters, digits, _ or -")
    if not _is_management(user, barn_id):
        raise HTTPException(404, "Request not found")
    row = await db[COLLECTION].find_one({"operation_scope": f"barn:{barn_id}", "operation_id": operation_id},
                                        {"_id": 0})
    if not row or not _may_act(user, row):
        return None
    return _view(row)


async def _own_open(db, user: Dict[str, Any], request_id: str) -> Dict[str, Any]:
    if not is_provider_user(user):
        raise HTTPException(403, "Service provider account required")
    row = await db[COLLECTION].find_one({"id": request_id, "provider_user_id": user.get("id")}, {"_id": 0})
    if not row:
        raise HTTPException(404, "Request not found")
    return await _close_if_lapsed(db, row)


def _operation(row: Dict[str, Any]) -> str:
    return f"visit-request-{row['id']}"


async def _cancel_unfinished(db, row: Dict[str, Any]) -> bool:
    """Cancel a visit an accept planned for this request but never recorded (it crashed, or lost a race).
    One with results recorded on it is the provider's and is left alone, and so is one they change while this runs."""
    visit = await db[pv.COLLECTION].find_one({"provider_user_id": row["provider_user_id"],
                                              "operation_id": _operation(row)}, {"_id": 0})
    if not visit or visit.get("status") != "planned" or visit.get("results"):
        return False
    try:
        await pv.cancel(db, {"id": row["provider_user_id"]}, visit["id"], reason="The visit request closed.",
                        expected_revision=visit.get("revision", 0))
    except HTTPException:
        return False
    return True


async def accept(db, user: Dict[str, Any], request_id: str, *, timing: Optional[Dict[str, Any]] = None):
    """Plan the visit once (a retry or a second accept returns the same visit). Returns (view, newly accepted)."""
    row = await _own_open(db, user, request_id)
    if row.get("status") == ACCEPTED:
        # A retry heals an accept that stopped before telling the owner side (deduped), while the visit is still
        # planned and unfinished (no results recorded, the rule reschedule and cancel use): never a "planned" notice
        # for a visit since cancelled or done. (The requester's own notice is not re-sent: it is not keyed, so a
        # retry would repeat it.)
        if await db[pv.COLLECTION].find_one({"id": row.get("visit_id"), "status": "planned",
                                             "results.0": {"$exists": False}}, {"_id": 0, "id": 1}):
            await tell_owner_side(db, row, "planned")
        return _view(row), False
    if status_of(row) != OPEN:
        await _cancel_unfinished(db, row)
        raise HTTPException(409, "This request is no longer open.")
    if not pv.enabled():
        raise HTTPException(409, "Provider visits are not switched on.")
    visit, _ = await pv.plan(db, user, horse_ids=row["horse_ids"], category=row["category"],
                             service=row["service"], timing=timing or row["preferred_timing"],
                             operation_id=_operation(row))
    result = await db[COLLECTION].update_one(
        {"id": request_id, "status": OPEN},
        {"$set": {"status": ACCEPTED, "visit_id": visit["id"], "decided_at": _now().isoformat()},
         "$inc": {"version": 1}})
    if result.matched_count != 1:
        current = await db[COLLECTION].find_one({"id": request_id}, {"_id": 0})
        if (current or {}).get("status") != ACCEPTED:   # closed meanwhile: cancel the visit just planned
            await _cancel_unfinished(db, row)
            raise HTTPException(409, "This request closed before it was accepted.")
        return _view(current), False
    await _tell_requester(db, row, "provider_visit_request.accepted",
                  f"{row.get('provider_name') or 'Your provider'} accepted", f"{row['service']} is planned.",
                  "/providers/visit-requests")
    await tell_owner_side(db, row, "planned")
    return _view(await db[COLLECTION].find_one({"id": request_id}, {"_id": 0})), True


async def decline(db, user: Dict[str, Any], request_id: str, *, reason: Any) -> Dict[str, Any]:
    row = await _own_open(db, user, request_id)
    text = _text(reason, 1000, "reason", required=True)
    if status_of(row) != OPEN:
        raise HTTPException(409, "This request is no longer open.")
    result = await db[COLLECTION].update_one(
        {"id": request_id, "status": OPEN},
        {"$set": {"status": DECLINED, "decision_reason": text, "decided_at": _now().isoformat()},
         "$inc": {"version": 1}})
    if result.matched_count != 1:
        raise HTTPException(409, "This request is no longer open.")
    await _cancel_unfinished(db, row)
    await tell_owner_side(db, row, "declined")
    await _tell_requester(db, row, "provider_visit_request.declined",
                  f"{row.get('provider_name') or 'Your provider'} declined", text, "/providers/visit-requests")
    return _view(await db[COLLECTION].find_one({"id": request_id}, {"_id": 0}))


async def withdraw(db, user: Dict[str, Any], request_id: str) -> Dict[str, Any]:
    now = _now().isoformat()
    current = await db[COLLECTION].find_one({"id": request_id}, {"_id": 0, "requested_by": 1, "requested_as": 1,
                                                                 "barn_id": 1, "horse_ids": 1, "requested_through": 1}) \
        if isinstance(request_id, str) else None
    # The requester's own request, or a barn's request withdrawn by any current management of its barn (only them).
    if not current or not await _still_acts(db, user, current):
        raise HTTPException(409, "Only your own open request, or your barn's, can be withdrawn.")
    who = {"requested_as": MANAGEMENT, "barn_id": current.get("barn_id")} \
        if current.get("requested_as") == MANAGEMENT else {"requested_by": user.get("id"),
                                                           "requested_as": {"$ne": MANAGEMENT}}
    result = await db[COLLECTION].update_one(   # an expired request is already closed: its history stays
        {"id": request_id, **who, "status": OPEN, "respond_by": {"$gt": now}},
        {"$set": {"status": WITHDRAWN, "decided_at": now, "withdrawn_by": user.get("id")}, "$inc": {"version": 1}})
    if result.matched_count != 1:
        raise HTTPException(409, "Only your own open request, or your barn's, can be withdrawn.")
    row = await db[COLLECTION].find_one({"id": request_id}, {"_id": 0})
    await _tell_provider_it_ended(db, row)
    await _cancel_unfinished(db, row)
    return _view(row)


# ---- when the person who asked deletes their account -----------------------------------------------------------------

def _waiting(people: Any) -> Dict[str, Any]:
    """Their own requests a provider can still answer. One past its deadline has already ended, as for ``withdraw``."""
    return {"requested_by": people, "requested_as": {"$ne": MANAGEMENT}, "status": OPEN,
            "respond_by": {"$gt": _now().isoformat()}}


def unforgotten(people: Any) -> Dict[str, Any]:
    """The requests still to clear for ``people``, a deleted account's id or a filter on one. A name that was withheld
    from the provider (None) stays None, so a request can wait with no words of theirs on it."""
    return {"requested_by": people, "$or": [{"requested_by_name": {"$nin": [None, DELETED_NAME]}},
                                            {"requested_as": {"$ne": MANAGEMENT}, "note": {"$ne": None}},
                                            {CANCEL_DUE: True}, _waiting(people)]}


async def unfinished_visits(db, uid: str) -> Optional[Dict[str, Any]]:
    """The visits ``forget_person`` may cancel: planned by an accept that never finished, with nothing recorded on them
    (``_cancel_unfinished`` leaves one with results alone). A legal hold on one stops the deletion, as a hold on the
    request does. None when no request could have one."""
    rows = await db[COLLECTION].find({"$or": [_waiting(uid), {"requested_by": uid, CANCEL_DUE: True}]},
                                     {"_id": 0, "id": 1}).to_list(None)
    return {"operation_id": {"$in": [_operation(row) for row in rows]}, "status": "planned",
            "results.0": {"$exists": False}} if rows else None


COPIED_TO = (pv.COLLECTION,)   # the other collections ``copies`` names rows in


async def copies(db, uid: str) -> Dict[str, List[Dict[str, Any]]]:
    """Collection -> filters for the other rows ``forget_person`` may change."""
    visits = await unfinished_visits(db, uid)
    return {pv.COLLECTION: [visits]} if visits else {}


async def _finish_cancel(db, row: Dict[str, Any]) -> None:
    """Cancel the visit planned for a request a deletion withdrew, then take its mark off. The request is withdrawn
    either way: a failure leaves the mark, and the hourly pass tries again."""
    try:
        await _cancel_unfinished(db, row)
        await db[COLLECTION].update_one({"id": row["id"]}, {"$unset": {CANCEL_DUE: ""}})
    except Exception:
        logging.getLogger(__name__).exception("Could not cancel the visit planned for request %s", row["id"])


async def forget_person(db, uid: str) -> None:
    """Clear a person whose account is being deleted, whether or not the feature is on. Each of their own waiting
    requests is withdrawn in the same write, as ``withdraw`` does, and the provider is told. An accept at that moment
    either wins or finds it closed and cancels the visit it planned. A request made as a barn's management is the
    barn's (``_may_act``): only the name goes, and the note and the open request stay."""
    for row in await db[COLLECTION].find({"requested_by": uid, CANCEL_DUE: True}, {"_id": 0}).to_list(None):
        await _finish_cancel(db, row)   # left by an earlier try
    for row in await db[COLLECTION].find(_waiting(uid), {"_id": 0}).to_list(None):
        now = _now().isoformat()
        name = DELETED_NAME if row.get("requested_by_name") else None
        ended = await db[COLLECTION].update_one(
            {"id": row["id"], **_waiting(uid)},
            {"$set": {"status": WITHDRAWN, "decided_at": now, "withdrawn_by": uid, "requested_by_name": name,
                      "note": None, CANCEL_DUE: True}, "$inc": {"version": 1}})
        if ended.modified_count != 1:
            continue   # answered meanwhile: its words are cleared below
        await _tell_provider_it_ended(db, row)
        await _finish_cancel(db, row)
    await db[COLLECTION].update_many({"requested_by": uid, "requested_by_name": {"$nin": [None, DELETED_NAME]}},
                                     {"$set": {"requested_by_name": DELETED_NAME}})
    await db[COLLECTION].update_many({"requested_by": uid, "requested_as": {"$ne": MANAGEMENT}, "note": {"$ne": None}},
                                     {"$set": {"note": None}})
