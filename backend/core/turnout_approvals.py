"""Who may change a horse's turnout, and the requests the owner approves (C72 slice b).

Dormant: only while both FACILITY_FEATURES=turnout_plans and FACILITY_FEATURES=trainer_authority are on.

Founder, Facilities session, 3 Nov 2026. 08:51Z: if a trainer changes a horse's turnout location or schedule where
the horse lives at a facility the trainer works in, "the change must first be approved by the horse's owner or the
facility's owner or manager assuming the horse's owner has granted the facility the right to make care
determinations without the owner's explicit approval for each decision". 08:58Z: "Facility owners and mangers who
have been granted approval to make care changes for horses by the horse's owner can apply changes directly but the
owner should be sent a notification of the change being made." 09:11Z (defaults accepted): that standing care
authority is per horse; trainer requests are one horse at a time. Lead rulings 3 Nov: an approved request changes the
horse record's own turnout fields (turnout_group, stall, turnout_schedule); pasture blocks stay management-run; the
request store is general (target, field, value, base) so Care's ledger fields can join it.

* Standing care authority: per horse, set by the owner side (never a minor's own account). A horse with no record
  has EXISTING_HORSES_START_GRANTED (C73, founder's answer pending; one line).
* Direct changes: barn management only, for horses with standing authority, and the owner side is notified after
  the write. Everyone else sends a request.
* Founder, 3 Nov ~10:03Z: "owner's can send requests for changes in turnout times, but cannot change turnout
  location". The owner side asks for a turnout_schedule change only, and barn management decides it.
* Founder via the lead, 11:33Z: "Turnout is the barn or trainer's decision." Location (turnout group, stall, pasture
  blocks, stall assignments) is never the owner side's: barn management changes it directly (the owner side is
  told) and decides a trainer's location request; a trainer with grounds changes it directly where the barn has no
  management besides them. Standing care authority governs turnout time only.
* Requests: one horse, one field. pending -> approved (applied, if the field still has the value the request saw) |
  declined (with a reason) | withdrawn (by its requester) | lapsed (the requester's grounds ended). A trainer's or
  the barn's request: the owner side decides, or barn management where the horse has standing authority. Nobody
  decides their own request.
"""
from __future__ import annotations

import logging
import uuid
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set

from fastapi import HTTPException

AUTHORITY = "horse_facility_care_authority"
REQUESTS = "turnout_change_requests"
# C73 (founder's answer pending; the lead recommends True): a horse with no record of the owner's choice starts with
# the facility holding standing care authority (each owner told once and able to withdraw), or without it.
EXISTING_HORSES_START_GRANTED = True
OPERATORS = frozenset({"admin", "barn_owner", "barn_manager"})
PENDING, APPROVED, DECLINED, WITHDRAWN, LAPSED = "pending", "approved", "declined", "withdrawn", "lapsed"
SCHEDULES = ("day", "night")
# Founder ~10:03Z: owners ask about turnout times, never location. Via the lead, 11:33Z: "Turnout is the barn or
# trainer's decision." Location is never the owner side's: barn management changes it directly and decides a
# trainer's location request; a trainer with grounds changes it directly where there is no barn management besides
# them (not a shared facility). Each request target declares which of its fields are location (register_target).
LOCATION_FIELDS = ("turnout_group", "stall")  # the horse record's
_NOTICES: ContextVar = ContextVar("turnout_owner_notices", default=None)
logger = logging.getLogger(__name__)


def enabled() -> bool:
    from core import trainer_authority, turnout_plans
    return turnout_plans.enabled() and trainer_authority.enabled()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _role(user: Dict[str, Any]) -> str:
    return str((user or {}).get("role") or "").strip().lower()


# --- the owner side -----------------------------------------------------------------

async def _speaks(db, user: Dict[str, Any], horse: Dict[str, Any], barn_id: str) -> bool:
    from core import care_item_instructions as ci
    return await ci.speaks_for_horse(db, user, horse, barn_id)


async def _acting_owner_side(db, user: Dict[str, Any], horse: Dict[str, Any], barn_id: str) -> bool:
    """The owner side acting for the horse: never a minor's own account (their guardian acts)."""
    if not await _speaks(db, user, horse, barn_id):
        return False
    from core.care_item_instructions import stopped_as_a_minor
    return not await stopped_as_a_minor(db, user, barn_id)


async def acting_owner_side(db, user: Dict[str, Any], horse: Dict[str, Any], barn_id: str) -> bool:
    """The same owner side, for another module that counts it as turnout does (FF-13-R002 C3: who plans a day off)."""
    return await _acting_owner_side(db, user, horse, barn_id)


async def owner_side_recipients(db, barn_id: str, horse: Dict[str, Any]) -> List[str]:
    """Who hears about the horse: the people named on it or on its owner records; a minor's verified guardians
    instead of the minor."""
    from core.leasee_grants import OWNER_FIELDS, OWNER_LIST_FIELDS
    named = {horse.get(f) for f in OWNER_FIELDS} | {v for f in OWNER_LIST_FIELDS for v in (horse.get(f) or [])}
    named.discard(None)
    people, account_links = set(named), {}
    async for rec in db.owners.find({"id": {"$in": sorted(n for n in named if isinstance(n, str))}}, {"_id": 0}):
        own = {rec.get(k) for k in ("user_id", "owner_user_id", "linked_user_id")} | set(rec.get("user_ids") or [])
        own.discard(None)
        people.update(own)
        if rec.get("account_user_id"):
            account_links.setdefault(rec["account_user_id"], []).append(own)
    from core.minor_communication import resolve_minor_recipients
    asked = sorted(p for p in people | set(account_links) if isinstance(p, str))
    minors = await resolve_minor_recipients(db, barn_id=barn_id, user_ids=asked)
    minor_ids = {m.get("user_id") for m in minors}
    # An account link on a minor's owner record (a payer) is not the owner side (founder B7-5); on an adult's it is,
    # and one on any adult's record counts. A minor account link is told through their guardians, like any minor.
    linked = {a for a, owns in account_links.items() if any(not own & minor_ids for own in owns)}
    people.update(linked)
    minors = [m for m in minors if m.get("user_id") in people]
    users = {u["id"] for u in await db.users.find({"id": {"$in": sorted(p for p in people if isinstance(p, str))}},
                                                  {"_id": 0, "id": 1}).to_list(None)}
    out = users - minor_ids
    for m in minors:
        out.update(g for g in (m.get("guardian_user_ids") or []) if g)
    return sorted(out)


async def _notify(db, user_ids: List[str], *, event_id: str, event_type: str, title: str, summary: str,
                  link: Optional[str] = None, category: str = "turnout", barn_id: Optional[str] = None) -> List[str]:
    """Write each person's notice (once: the id is per event and person). Returns those whose notice is written."""
    ts = _now()
    written: List[str] = []
    for uid in user_ids:
        nid = f"{event_type}:{event_id}:{uid}"
        try:
            from core import in_app_notices  # C47: the one in-app notice writer (call time)
            await in_app_notices.update_one(db, {"_id": nid}, {"$setOnInsert": {
                "id": nid, "user_id": uid, "event_id": event_id, "event_type": event_type, "category": category,
                **({"barn_id": barn_id} if barn_id else {}),
                "title": title, "summary": summary[:200], "link": link, "occurred_at": ts, "read_at": None,
                "created_at": ts}}, upsert=True)
            written.append(uid)
        except Exception:  # the change stands; a lost notice is not raised
            pass
    return written


# --- standing care authority -----------------------------------------------------------

async def ensure_authority_index(db):
    await db[AUTHORITY].create_index([("barn_id", 1), ("horse_id", 1)], unique=True,
                                     name="facility_care_authority_horse")


async def lock_authority(db, barn_id, horse_id, session):
    """Order this placement with the owner's choice, preserving an undecided version zero."""
    from pymongo import ReturnDocument
    key = {"barn_id": barn_id, "horse_id": horse_id}
    previous = await db[AUTHORITY].find_one_and_update(
        key, {"$inc": {"placement_fence": 1}}, upsert=True, session=session,
        return_document=ReturnDocument.BEFORE, projection={"granted": 1})
    if previous is not None:
        return bool(previous.get("granted"))
    # The unique key remains write-locked until commit. Leave no choice row:
    # the C73 notice and horse merge both distinguish absence from an owner's answer.
    await db[AUTHORITY].delete_one(key, session=session)
    return EXISTING_HORSES_START_GRANTED


async def has_authority(db, barn_id: str, horse_id: str, session=None) -> bool:
    """The owner side's standing permission for barn management to change this horse's care directly. ``session``:
    read in a caller's transaction (core/care_hay_change_paths, for a hay instruction change)."""
    row = await db[AUTHORITY].find_one({"barn_id": barn_id, "horse_id": horse_id}, {"_id": 0, "granted": 1},
                                       session=session)
    return EXISTING_HORSES_START_GRANTED if row is None else bool(row.get("granted"))


async def _horse(db, barn_id: str, horse_id: Any) -> Dict[str, Any]:
    if not isinstance(horse_id, str) or not horse_id:
        raise HTTPException(422, "Choose a horse.")
    horse = await db.horses.find_one({"id": horse_id, "barn_id": barn_id, "archived_at": {"$exists": False}}, {"_id": 0})
    if not horse:
        raise HTTPException(404, "Horse not found")
    return horse


async def authority_view(db, barn_id: str, user: Dict[str, Any], horse_id: str) -> Dict[str, Any]:
    from core import barn_scope
    horse = await _horse(db, barn_id, horse_id)
    if not (await _speaks(db, user, horse, barn_id) or barn_scope.is_barn_management(user)):
        raise HTTPException(403, "Only the horse's owner or barn management sees this.")
    row = await db[AUTHORITY].find_one({"barn_id": barn_id, "horse_id": horse["id"]}, {"_id": 0})
    return {"horse_id": horse["id"], "granted": EXISTING_HORSES_START_GRANTED if row is None else bool(row.get("granted")),
            "by_default": row is None, "version": (row or {}).get("version", 0),
            "set_at": (row or {}).get("set_at")}


async def set_authority(db, barn_id: str, user: Dict[str, Any], horse_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    horse = await _horse(db, barn_id, horse_id)
    if not await _acting_owner_side(db, user, horse, barn_id):
        raise HTTPException(403, "Only the horse's owner (or a minor owner's guardian) decides this.")
    granted = body.get("granted")
    if not isinstance(granted, bool):
        raise HTTPException(422, "granted is true or false.")
    row = await db[AUTHORITY].find_one({"barn_id": barn_id, "horse_id": horse["id"]}, {"_id": 0}) or {}
    if body.get("version") != row.get("version", 0):
        raise HTTPException(409, {"code": "authority_changed", "message": "This changed since you opened it. Reload and try again."})
    doc = {"barn_id": barn_id, "horse_id": horse["id"], "granted": granted, "version": row.get("version", 0) + 1,
           "set_by_user_id": user["id"], "set_at": _now()}
    await ensure_authority_index(db)
    from pymongo.errors import DuplicateKeyError
    try:
        if row:
            done = await db[AUTHORITY].update_one({"barn_id": barn_id, "horse_id": horse["id"], "version": row["version"]},
                                                  {"$set": doc})
            if not done.matched_count:
                raise DuplicateKeyError("changed")
        else:
            await db[AUTHORITY].insert_one(dict(doc))
    except DuplicateKeyError:
        raise HTTPException(409, {"code": "authority_changed", "message": "This changed since you opened it. Reload and try again."})
    return await authority_view(db, barn_id, user, horse["id"])


async def management_ids(db, barn_id: str) -> List[str]:
    """Current barn management here (admin, barn owner, barn manager), second-barn members included."""
    from core.facility_maintenance import MEMBERSHIPS, barn_principals
    from core.tenancy import PRIMARY_BARN_ID
    home = {"barn_id": barn_id} if barn_id != PRIMARY_BARN_ID else {  # missing/empty barn_id resolves to primary
        "$or": [{"barn_id": barn_id}, {"barn_id": {"$in": [None, ""]}}, {"barn_id": {"$exists": False}}]}
    ids = {u["id"] for u in await db.users.find({**home, "role": {"$in": sorted(OPERATORS)}},
                                               {"_id": 0, "id": 1}).to_list(500) if u.get("id")}
    async for m in db[MEMBERSHIPS].find({"membership_status": "active", "account_type": "facility",
                                         "role": {"$in": sorted(OPERATORS)}, "$or": [{"barn_id": barn_id}, {"account_id": barn_id}]},
                                        {"_id": 0, "user_id": 1}).limit(500):
        if m.get("user_id"):
            ids.add(m["user_id"])
    people = await barn_principals(db, barn_id, sorted(ids))
    return sorted(uid for uid, p in people.items() if _role(p) in OPERATORS)


async def shared_facility(db, barn_id: str, user_id: Optional[str]) -> bool:
    """A facility this trainer shares with barn management: someone else manages the barn."""
    return any(m != user_id for m in await management_ids(db, barn_id))


async def _trainer_grounds(db, user: Dict[str, Any], barn_id: str, horse_ids: Set[str]) -> bool:
    from core import community_help as ch
    return bool(horse_ids) and horse_ids <= set(await ch.trainer_roster_horse_ids(db, barn_id, user.get("id")))


# --- direct changes (turnout_plans.check / check_horse_record) ---------------------------------

async def sets_location_directly(db, user: Dict[str, Any], barn_id: str) -> bool:
    """Whether this person sets turnout location without a request: barn management, or a trainer where no one else
    manages the barn (founder 11:33Z). Used for a new horse, which has no owner grant or enrollment yet."""
    role = _role(user)
    if role in OPERATORS:
        return True
    return role == "trainer" and not await shared_facility(db, barn_id, user.get("id"))


def _filled(value: Any) -> bool:
    return bool(value.strip()) if isinstance(value, str) else value is not None


def authority_choice(value: Any) -> Optional[bool]:
    """The owner's answer at onboarding (C73: "new horses ask the owner at onboarding"): True, False, or no answer."""
    if value in (None, ""):
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in ("true", "false"):
        return value.strip().lower() == "true"
    raise HTTPException(422, "facility_care_authority is true or false.")


async def chooses_authority_at_creation(db, user: Dict[str, Any], barn_id: str) -> bool:
    """An owner adding their own horse answers the C73 question; never a minor's own account (their guardian does,
    on the horse's page), and never barn management or a trainer on the owner's behalf."""
    if _role(user) != "horse_owner":
        return False
    from core.care_item_instructions import stopped_as_a_minor
    return not await stopped_as_a_minor(db, user, barn_id)


async def check_new_horse(db, user: Dict[str, Any], barn_id: str, doc: Dict[str, Any]) -> None:
    """A new horse's stall and turnout group are turnout location: the barn's (or a trainer's off a shared facility),
    never the owner side's (lead, 3 Nov). Turnout time may be set by whoever adds the horse. The standing care
    authority answer is the adding owner's only. Runs before any receipt is claimed, so a refusal releases the input."""
    given = [f for f in LOCATION_FIELDS if _filled(doc.get(f))]
    if given and not await sets_location_directly(db, user, barn_id):
        raise HTTPException(403, {"code": "turnout_location_is_the_barns", "fields": given,
                                  "message": "The barn sets a new horse's stall and turnout group. Leave them blank."})
    if authority_choice(doc.get("facility_care_authority")) is not None \
            and not await chooses_authority_at_creation(db, user, barn_id):
        raise HTTPException(403, {"code": "owner_decides_authority",
                                  "message": "Only the horse's owner answers this, as they add their horse."})


async def record_new_horse_authority(db, barn_id: str, horse_id: str, user: Dict[str, Any], granted: bool) -> None:
    """The adding owner's answer, recorded as the horse's first standing care authority choice."""
    from pymongo.errors import DuplicateKeyError
    await ensure_authority_index(db)
    try:
        await db[AUTHORITY].insert_one({"barn_id": barn_id, "horse_id": horse_id, "granted": granted, "version": 1,
                                        "set_by_user_id": user["id"], "set_at": _now(), "set_when": "horse_added"})
    except DuplicateKeyError:
        pass


def _stash_notice(barn_id: str, horse_ids: Set[str], user: Dict[str, Any], what: str, under_authority: bool) -> None:
    pending = list(_NOTICES.get() or [])
    item = {"barn_id": barn_id, "horse_ids": sorted(horse_ids), "by": user.get("full_name") or "Barn management", "what": what,
            "under_authority": under_authority}
    if item not in pending:  # a preflight and its write both check the same change
        pending.append(item)
    _NOTICES.set(pending)


async def send_owner_notices(db) -> None:
    """After a direct turnout change was written (barn management, or a trainer off a shared facility): tell each
    horse's owner side.
    Called by the write's own route after a successful write; nothing is sent for a write that failed."""
    pending = _NOTICES.get() or []
    _NOTICES.set(None)
    for item in pending:
        for horse_id in item["horse_ids"]:
            horse = await db.horses.find_one({"id": horse_id, "barn_id": item["barn_id"]}, {"_id": 0})
            if not horse:
                continue
            await _notify(db, await owner_side_recipients(db, item["barn_id"], horse),
                          barn_id=horse.get("barn_id"), event_id=f"{horse_id}:{uuid.uuid4().hex[:12]}", event_type="turnout.changed_by_facility",
                          link=f"/horses/{horse_id}",
                          title=f"{horse.get('name') or 'Your horse'}'s turnout was changed",
                          summary=f"{item['by']} changed {item['what']}."
                                  + (" Turnout time changes are made under the care authority you gave the barn."
                                     if item.get("under_authority") else ""))


async def gate(db, user: Dict[str, Any], barn_id: str, horse_ids: Set[str], *, what: str,
               names_given: bool, time_change: bool = False, all_known: bool = True) -> None:
    """Refuse a direct turnout change this person may not make; stash an owner notice for one they may.
    time_change: the change touches turnout time (the owner's say); otherwise it is location only (founder 11:33Z).
    all_known: every horse name in it matched a horse on record."""
    role = _role(user)
    if role in OPERATORS:
        if not names_given or not horse_ids:
            return  # names matching no horse on record (free text, a renamed horse) touch no owner's horse
        if time_change:
            missing = sorted([h for h in horse_ids if not await has_authority(db, barn_id, h)])
            if missing:
                raise HTTPException(403, {"code": "owner_approval_required", "horse_ids": missing,
                                          "message": "These horses' owners decide their turnout time. Send each owner a turnout request."})
        _stash_notice(barn_id, horse_ids, user, what, time_change)
        return
    if (role == "trainer" and not time_change and all_known and await _trainer_grounds(db, user, barn_id, horse_ids)
            and not await shared_facility(db, barn_id, user.get("id"))):
        _stash_notice(barn_id, horse_ids, user, what, False)  # a trainer's own facility: location is theirs (11:33Z)
        return
    raise HTTPException(403, {"code": "turnout_request_required",  # owners too (founder ~10:03Z)
                              "message": "Turnout changes go through a turnout request, which applies once approved."})


# --- requests ------------------------------------------------------------------------

def _horse_value(field: str, value: Any) -> Any:
    if value in (None, ""):
        return None
    if not isinstance(value, str) or len(value) > 200:
        raise HTTPException(422, f"{field} is a short text.")
    value = value.strip()
    if field == "turnout_schedule" and value not in SCHEDULES:
        raise HTTPException(422, "turnout_schedule is day or night.")
    return value or None


async def _read_horse_field(db, barn_id: str, horse: Dict[str, Any], field: str) -> Any:
    return horse.get(field)


async def _apply_horse_field(db, barn_id: str, horse: Dict[str, Any], field: str, base: Any, value: Any) -> bool:
    """Write the value only if the field still holds what the request saw (no lost update), and never on a profile
    merged since decide() checked it (FF-06-R005): the condition is in the write, so a merge that commits between the
    check and this write leaves it matching nothing."""
    query: Dict[str, Any] = {"id": horse["id"], "barn_id": barn_id, "lifecycle_state": {"$ne": "merged"}}
    query[field] = base if base is not None else None
    done = await db.horses.update_one(query, {"$set": {field: value, "updated_at": _now()}})
    if done.matched_count:
        from core import care_ledger_turnout  # Care: a changed stall or group clears its "Care Ledger had" note
        await care_ledger_turnout.horse_record_written(db, horse["id"], {**horse, field: base}, {field: value})
    return bool(done.matched_count)


# Targets a request can change. Care adds its ledger fields here (its own PR): same store, same flow.
TARGETS: Dict[str, Dict[str, Any]] = {
    "horse": {"fields": ("turnout_group", "stall", "turnout_schedule"), "location": LOCATION_FIELDS,
              "clean": _horse_value, "read": _read_horse_field, "apply": _apply_horse_field},
}


def register_target(name: str, *, fields: tuple, location_fields: tuple, clean: Callable,
                    read: Callable[..., Awaitable[Any]], apply: Callable[..., Awaitable[bool]]) -> None:
    """A request target: its fields, which of them are turnout location (the barn's or a trainer's decision; the
    owner side never asks for or approves them) and which are turnout time (the owner's say, or the barn's under the
    owner's standing care authority), and how to validate, read and conditionally apply a value.
    clean(field, value) -> value (raise HTTPException 422); read(db, barn_id, horse, field) -> current value;
    apply(db, barn_id, horse, field, base, value) -> True if written (only while the field still equals base)."""
    if not set(location_fields) <= set(fields):
        raise ValueError("location_fields must be among fields")
    TARGETS[name] = {"fields": tuple(fields), "location": tuple(location_fields), "clean": clean, "read": read,
                     "apply": apply}


def is_location(target: str, field: str) -> bool:
    return field in (TARGETS.get(target) or {}).get("location", ())


def _register_care_targets() -> None:
    """Care's ledger turnout fields (core/care_ledger_turnout), registered when first needed."""
    from core import care_ledger_turnout
    care_ledger_turnout.register()


async def _requester_kind(db, user: Dict[str, Any], barn_id: str, horse: Dict[str, Any]) -> str:
    """"facility" (barn management), "trainer" (grounds for the horse, core/trainer_authority), "owner" (the owner
    side, asking about turnout times only), or "" (may not ask)."""
    role = _role(user)
    if role in OPERATORS:
        return "facility"
    if role == "trainer":
        from core import community_help as ch
        if horse["id"] in await ch.trainer_roster_horse_ids(db, barn_id, user.get("id")):
            return "trainer"
    if await _acting_owner_side(db, user, horse, barn_id):
        return "owner"
    return ""


def _kind_may_ask(kind: str, target: str, field: str) -> bool:
    return bool(kind) and (kind != "owner" or not is_location(target, field))


async def _asks_for(db, kind: str, user: Dict[str, Any], barn_id: str, target: str, field: str) -> bool:
    """May ask for this field. Location is asked for only by a trainer at a shared facility: barn management, and a
    trainer with no other management in the barn, change it directly (nobody else would decide it)."""
    if not _kind_may_ask(kind, target, field):
        return False
    if not is_location(target, field):
        return True
    return kind == "trainer" and await shared_facility(db, barn_id, user.get("id"))


async def _may_decide(db, user: Dict[str, Any], barn_id: str, horse: Dict[str, Any], row: Dict[str, Any],
                      memo: Optional[Dict[Any, bool]] = None) -> str:
    """memo: per-horse answers reused across many rows (the inbox)."""
    memo = {} if memo is None else memo

    async def once(key, fn):
        if key not in memo:
            memo[key] = await fn()
        return memo[key]
    if user.get("id") == row["requested_by_user_id"]:
        return ""  # nobody decides their own request
    if row.get("target") not in TARGETS:
        return ""  # a target not registered in this process cannot be classified, so nobody decides it here
    if is_location(row["target"], row["field"]):  # location is the barn's decision, never the owner side's (11:33Z)
        return "facility" if _role(user) in OPERATORS else ""
    if not row.get("owner_side_request") and await once(("owner", horse["id"]),
                                                        lambda: _acting_owner_side(db, user, horse, barn_id)):
        return "owner"
    if _role(user) in OPERATORS and (row.get("owner_side_request") or await once(
            ("authority", horse["id"]), lambda: has_authority(db, barn_id, horse["id"]))):
        return "facility"  # the owner's own request is the barn's to decide (founder ~10:03Z)
    return ""


def _view(row: Dict[str, Any]) -> Dict[str, Any]:
    return {k: row.get(k) for k in ("id", "horse_id", "horse_name", "target", "field", "value", "base", "state",
                                     "requested_by_user_id", "requested_by_name", "requested_at", "decided_by_user_id",
                                     "decided_at", "reason", "owner_side_request", "version")}


async def create(db, barn_id: str, user: Dict[str, Any], horse_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    horse = await _horse(db, barn_id, horse_id)
    _register_care_targets()
    target = body.get("target") or "horse"
    spec = TARGETS.get(target) if isinstance(target, str) else None
    field = body.get("field")
    if not spec or field not in spec["fields"]:
        raise HTTPException(422, "Choose a turnout field this request can change.")
    kind = await _requester_kind(db, user, barn_id, horse)
    if kind == "owner" and is_location(target, field):
        raise HTTPException(403, {"code": "turnout_location_is_the_barns",
                                  "message": "Owners can ask for a turnout time change; the barn sets turnout location."})
    if not _kind_may_ask(kind, target, field):
        raise HTTPException(403, "Only this horse's owner, trainer or barn management asks for a turnout change.")
    if not await _asks_for(db, kind, user, barn_id, target, field):
        raise HTTPException(409, {"code": "turnout_change_directly",
                                  "message": "Turnout location is yours to set here: change it directly."})
    # Asked by someone on the owner side (an owner, or a trainer who owns the horse): barn management decides.
    owner_side_request = kind == "owner" or await _speaks(db, user, horse, barn_id)
    value = spec["clean"](field, body.get("value"))
    rid = body.get("request_id")
    if rid is not None and (not isinstance(rid, str) or not 8 <= len(rid) <= 100):
        raise HTTPException(422, "request_id is 8-100 characters.")
    await db[REQUESTS].create_index([("barn_id", 1), ("request_id", 1)], unique=True, name="turnout_requests_once",
                                    partialFilterExpression={"request_id": {"$type": "string"}})
    if rid:  # a retry answers with the request it made, even once that request has been applied
        seen = await db[REQUESTS].find_one({"barn_id": barn_id, "request_id": rid}, {"_id": 0})
        if seen:
            if (seen["horse_id"], seen["target"], seen["field"], seen["value"], seen["requested_by_user_id"]) != (
                    horse["id"], target, field, value, user["id"]):
                raise HTTPException(409, {"code": "request_id_reused", "message": "That request id was used for something else."})
            return {**_view(seen), "replayed": True}
    # FF-06-R005: a new request on a merged profile is a new fact. Refused after the replay lookup, so a retry of a
    # request made before the merge still answers with that request.
    from core.horse_scope import refuse_merged
    await refuse_merged(db, user, horse, then="ask for the change there")
    base = await spec["read"](db, barn_id, horse, field)
    if value == base:
        raise HTTPException(422, "That is already the horse's turnout.")
    now = _now()
    row = {"id": f"tcr_{uuid.uuid4().hex}", "barn_id": barn_id, "horse_id": horse["id"], "horse_name": horse.get("name"),
           "target": target, "field": field, "value": value, "base": base, "state": PENDING, "version": 1,
           "requested_by_user_id": user["id"], "requested_by_name": user.get("full_name") or "Trainer",
           "requested_at": now, "decided_by_user_id": None, "decided_at": None, "reason": None,
           "owner_side_request": owner_side_request}
    if rid:
        row["request_id"] = rid
    from pymongo.errors import DuplicateKeyError
    try:
        await db[REQUESTS].insert_one(dict(row))
    except DuplicateKeyError:
        seen = await db[REQUESTS].find_one({"barn_id": barn_id, "request_id": rid}, {"_id": 0})
        return {**_view(seen), "replayed": True}
    if owner_side_request or is_location(target, field):
        approvers = await management_ids(db, barn_id)
    else:
        approvers = await owner_side_recipients(db, barn_id, horse)
        if await has_authority(db, barn_id, horse["id"]):
            approvers = sorted(set(approvers) | set(await management_ids(db, barn_id)))
    await _notify(db, [a for a in approvers if a != user["id"]], barn_id=horse.get("barn_id"), event_id=row["id"], event_type="turnout.request",
                  link="/turnout-requests",
                  title=f"Turnout change requested for {horse.get('name') or 'a horse'}",
                  summary=f"{row['requested_by_name']} asks to change {field.replace('_', ' ')}.")
    return {**_view(row), "replayed": False}


async def list_for_horse(db, barn_id: str, user: Dict[str, Any], horse_id: str) -> List[Dict[str, Any]]:
    from core import barn_scope
    horse = await _horse(db, barn_id, horse_id)
    query: Dict[str, Any] = {"barn_id": barn_id, "horse_id": horse["id"]}
    if not (await _speaks(db, user, horse, barn_id) or barn_scope.is_barn_management(user)):
        query["requested_by_user_id"] = user.get("id")  # a requester sees their own
    rows = await db[REQUESTS].find(query, {"_id": 0}).sort([("requested_at", -1), ("id", 1)]).to_list(200)
    return [_view(r) for r in rows]


async def _pending(db, barn_id: str, request_id: str, version: Any) -> Dict[str, Any]:
    row = await db[REQUESTS].find_one({"barn_id": barn_id, "id": request_id}, {"_id": 0})
    if not row:
        raise HTTPException(404, "Request not found")
    if row["state"] != PENDING:
        raise HTTPException(409, {"code": "request_decided", "message": f"This request is already {row['state']}."})
    if version != row["version"]:
        raise HTTPException(409, {"code": "request_changed", "message": "This request changed. Reload it."})
    return row


async def _close(db, row: Dict[str, Any], state: str, user: Optional[Dict[str, Any]], reason: Optional[str]) -> Dict[str, Any]:
    changes = {"state": state, "decided_by_user_id": (user or {}).get("id"), "decided_at": _now(), "reason": reason,
               "version": row["version"] + 1}
    done = await db[REQUESTS].update_one({"id": row["id"], "state": PENDING, "version": row["version"]}, {"$set": changes})
    if not done.matched_count:
        raise HTTPException(409, {"code": "request_changed", "message": "This request changed. Reload it."})
    return {**row, **changes}


async def decide(db, barn_id: str, user: Dict[str, Any], request_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    row = await _pending(db, barn_id, request_id, body.get("version"))
    horse = await _horse(db, barn_id, row["horse_id"])
    as_whom = await _may_decide(db, user, barn_id, horse, row)
    if not as_whom:
        raise HTTPException(403, "Only the horse's owner, or barn management where the owner allows it, decides this.")
    decision = body.get("decision")
    if decision not in ("approve", "decline"):
        raise HTTPException(422, "decision is approve or decline.")
    title_horse = horse.get("name") or "the horse"
    if decision == "decline":
        reason = body.get("reason").strip() if isinstance(body.get("reason"), str) else ""
        if not reason or len(reason) > 500:
            raise HTTPException(422, "Say why (up to 500 characters).")
        out = await _close(db, row, DECLINED, user, reason)
        await _notify(db, [row["requested_by_user_id"]], barn_id=horse.get("barn_id"), event_id=row["id"], event_type="turnout.request_declined",
                      link=f"/horses/{horse['id']}",
                      title=f"Turnout request for {title_horse} declined", summary=reason)
        return _view(out)
    requester = {"id": row["requested_by_user_id"], "role": await _role_here(db, barn_id, row["requested_by_user_id"])}
    if not _kind_may_ask(await _requester_kind(db, requester, barn_id, horse), row["target"], row["field"]):
        out = await _close(db, row, LAPSED, None, "The requester no longer has authority for this horse.")
        raise HTTPException(409, {"code": "request_lapsed", "message": out["reason"]})
    from core.horse_scope import refuse_merged   # FF-06-R005: approving writes a new turnout fact; declining is let through
    await refuse_merged(db, user, horse, then="decline this request and ask again there")
    _register_care_targets()
    spec = TARGETS[row["target"]]
    out = await _close(db, row, APPROVED, user, None)  # claim it first: a concurrent decline cannot follow an applied change
    if not await spec["apply"](db, barn_id, horse, row["field"], row["base"], row["value"]):
        await db[REQUESTS].update_one({"id": row["id"], "state": APPROVED, "version": out["version"]}, {"$set": {
            "state": PENDING, "decided_by_user_id": None, "decided_at": None, "version": out["version"] + 1}})
        # merged since the check above: the write matched nothing, and the answer says why. Read by id alone, so a
        # horse archived or moved meanwhile still gets turnout_changed below, not a 404.
        fresh = await db.horses.find_one({"id": horse["id"]}, {"_id": 0})
        if fresh:
            await refuse_merged(db, user, fresh, then="decline this request and ask again there")
        raise HTTPException(409, {"code": "turnout_changed",
                                  "message": "The horse's turnout changed since this was asked. Decline it, or ask again."})
    await _notify(db, [row["requested_by_user_id"]], barn_id=horse.get("barn_id"), event_id=row["id"], event_type="turnout.request_approved",
                  link=f"/horses/{horse['id']}",
                  title=f"Turnout request for {title_horse} approved", summary=f"{row['field'].replace('_', ' ')} changed.")
    if as_whom == "facility" and not row.get("owner_side_request"):  # the owner side is told (Q5; location: 11:33Z)
        authority = "" if is_location(row["target"], row["field"]) else " under the care authority you gave it"
        await _notify(db, await owner_side_recipients(db, barn_id, horse), barn_id=horse.get("barn_id"), event_id=row["id"], link=f"/horses/{horse['id']}",
                      event_type="turnout.changed_by_facility", title=f"{title_horse}'s turnout was changed",
                      summary=f"The barn approved a change to {row['field'].replace('_', ' ')}{authority}.")
    return _view(out)


async def _role_here(db, barn_id: str, user_id: str) -> Optional[str]:
    from core.facility_maintenance import barn_principal
    person = await barn_principal(db, barn_id, user_id)
    return (person or {}).get("role")


async def withdraw(db, barn_id: str, user: Dict[str, Any], request_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    row = await _pending(db, barn_id, request_id, body.get("version"))
    if row["requested_by_user_id"] != user.get("id"):
        raise HTTPException(403, "Only the person who asked withdraws a request.")
    return _view(await _close(db, row, WITHDRAWN, user, None))


# --- when the person who asked deletes their account (core/account_lifecycle._request_modules) ---

PERSON_FIELDS = ("requested_by_user_id",)
DELETED_NAME = "Deleted User"


def unforgotten(people: Any) -> Dict[str, Any]:
    """The requests still to clear for ``people``, a deleted account's id or a filter on one."""
    return {"requested_by_user_id": people,
            "$or": [{"state": PENDING}, {"requested_by_name": {"$nin": [None, DELETED_NAME]}}]}


async def forget_person(db, uid: str) -> None:
    """Clear a person whose account is being deleted: the name goes, and a waiting request is withdrawn in the same
    write, with nobody told. What was asked for stays with the horse. A decision closes the version it read
    (``_close``), so one made at that moment either wins or is refused."""
    await db[REQUESTS].update_many({"requested_by_user_id": uid, "state": PENDING}, {
        "$set": {"state": WITHDRAWN, "decided_by_user_id": None, "decided_at": _now(), "reason": None,
                 "requested_by_name": DELETED_NAME}, "$inc": {"version": 1}})
    await db[REQUESTS].update_many({"requested_by_user_id": uid, "requested_by_name": {"$nin": [None, DELETED_NAME]}},
                                   {"$set": {"requested_by_name": DELETED_NAME}})


# --- what the request UI reads ---------------------------------------------------------

FIELD_LABELS = {"turnout_group": "Turnout group", "stall": "Stall", "turnout_schedule": "Turnout time"}


async def _row_for(db, barn_id: str, user: Dict[str, Any], row: Dict[str, Any], horse: Optional[Dict[str, Any]],
                  memo: Optional[Dict[Any, bool]] = None) -> Dict[str, Any]:
    pending = row["state"] == PENDING
    return {**_view(row), "field_label": FIELD_LABELS.get(row["field"], row["field"]),
            "can_decide": bool(pending and horse and await _may_decide(db, user, barn_id, horse, row, memo)),
            "can_withdraw": pending and row["requested_by_user_id"] == user.get("id")}


async def horse_panel(db, barn_id: str, user: Dict[str, Any], horse_id: str) -> Dict[str, Any]:
    """One horse's turnout, for the horse page: what this person may ask for, its requests they may see (each saying
    what they may do with it), and the owner's standing care authority where they may see or set it."""
    from core import barn_scope
    horse = await _horse(db, barn_id, horse_id)
    kind = await _requester_kind(db, user, barn_id, horse)
    speaks = await _speaks(db, user, horse, barn_id)
    management = barn_scope.is_barn_management(user)
    if not (kind or speaks or management):
        raise HTTPException(403, "Only the horse's owner, its trainer or barn management sees its turnout requests.")
    fields = [f for f in TARGETS["horse"]["fields"] if await _asks_for(db, kind, user, barn_id, "horse", f)]
    rows = [await _row_for(db, barn_id, user, r, horse) for r in await list_for_horse(db, barn_id, user, horse["id"])]
    authority = await authority_view(db, barn_id, user, horse["id"]) if (speaks or management) else None
    return {"horse_id": horse["id"], "horse_name": horse.get("name"),
            "turnout": {f: horse.get(f) for f in TARGETS["horse"]["fields"]},
            "may_ask": [{"field": f, "label": FIELD_LABELS[f]} for f in fields], "schedules": list(SCHEDULES),
            "requests": rows, "authority": authority,
            "can_set_authority": await _acting_owner_side(db, user, horse, barn_id)}


async def inbox(db, barn_id: str, user: Dict[str, Any]) -> Dict[str, Any]:
    """Pending requests this person may decide (the barn's oldest 500 checked), and their own still pending."""
    own = await db[REQUESTS].find({"barn_id": barn_id, "state": PENDING, "requested_by_user_id": user.get("id")},
                                  {"_id": 0}).sort([("requested_at", 1), ("id", 1)]).to_list(200)
    rows = await db[REQUESTS].find({"barn_id": barn_id, "state": PENDING, "requested_by_user_id": {"$ne": user.get("id")}},
                                   {"_id": 0}).sort([("requested_at", 1), ("id", 1)]).to_list(500)
    horses = {h["id"]: h for h in await db.horses.find(
        {"barn_id": barn_id, "id": {"$in": sorted({r["horse_id"] for r in rows + own})}, "archived_at": {"$exists": False}},
        {"_id": 0}).to_list(None)}
    memo: Dict[Any, bool] = {}
    to_decide = [out for row in rows
                 if (out := await _row_for(db, barn_id, user, row, horses.get(row["horse_id"]), memo))["can_decide"]]
    mine = [await _row_for(db, barn_id, user, row, horses.get(row["horse_id"]), memo) for row in own]
    return {"to_decide": to_decide, "mine": mine, "truncated": len(rows) == 500}


# --- C73: each owner told once that the barn holds standing care authority by default ------------
# Founder via the lead, 3 Nov 11:33Z: "Yes" to (a): existing horses start with the barn holding standing care
# authority; each owner is told once and can withdraw it.

C73_NOTICES = "facility_care_authority_notices"
C73_RECHECK_HOURS = 24  # a horse already looked at is looked at again after this (new owners, new links, new guardians)


async def c73_notice_sweep(db, *, limit: int = 500) -> Dict[str, int]:
    """Tell each horse's owner side, once per person, that the barn holds standing care authority over the horse's
    turnout time because no choice is recorded, and where to change it. A new owner (a sale, a co-owner added) is
    told too; those already told are not. Each horse is looked at again C73_RECHECK_HOURS after it was last looked
    at (who speaks for a horse can change through its owner records, account links and guardians, not only its own
    fields), so the hourly sweep stays light and a new person is told within a day. A notice that could not be
    written is retried next sweep, after every other due horse (so failing horses cannot starve the rest). Never told: a horse whose owner side has chosen (a recorded choice), an
    archived or merged horse. A horse with no one to tell is simply passed over until someone is linked. The marker
    records who was told; the notice's id is per person, so a retry or a second worker never repeats it. One bad
    horse record is counted as failed and the sweep goes on. No-op unless the switches are on and the default is
    granted. At most `limit` horses are looked at per sweep; the rest on the next. Returns counts."""
    counts = {"told": 0, "no_owner": 0, "failed": 0}
    if not enabled() or not EXISTING_HORSES_START_GRANTED:
        return counts
    from core.leasee_grants import OWNER_FIELDS, OWNER_LIST_FIELDS
    await db[C73_NOTICES].create_index([("barn_id", 1), ("horse_id", 1)], unique=True, name="c73_notice_once")
    fields = {"_id": 0, "id": 1, "barn_id": 1, "name": 1, **{f: 1 for f in OWNER_FIELDS + OWNER_LIST_FIELDS}}
    from datetime import timedelta
    recheck_after = (datetime.now(timezone.utc) - timedelta(hours=C73_RECHECK_HOURS)).isoformat()
    cursor = db.horses.find({"archived_at": {"$exists": False}, "lifecycle_state": {"$ne": "merged"}}, fields).sort("_id", 1)

    looked = 0
    deferred: List[tuple] = []  # (failed_at, horse) for horses that failed last time: after every other due horse

    async def failed(key) -> None:
        counts["failed"] += 1
        try:
            await db[C73_NOTICES].update_one({"barn_id": key[0], "horse_id": key[1]}, {"$set": {"failed_at": _now()}},
                                             upsert=True)
        except Exception:  # the horse is still retried next sweep, only not moved behind the rest
            logger.exception("C73 notice: could not mark horse %s as failed", key[1])

    async def run(horses: List[Dict[str, Any]], retrying: bool = False) -> bool:
        nonlocal looked
        keys = [{"barn_id": h.get("barn_id"), "horse_id": h.get("id")} for h in horses]
        chosen = {(r["barn_id"], r["horse_id"]) async for r in db[AUTHORITY].find({"$or": keys}, {"_id": 0, "barn_id": 1, "horse_id": 1})}
        told = {(r["barn_id"], r["horse_id"]): r async for r in db[C73_NOTICES].find(
            {"$or": keys}, {"_id": 0, "barn_id": 1, "horse_id": 1, "told_user_ids": 1, "checked_at": 1, "failed_at": 1})}
        for horse in horses:
            key = (horse.get("barn_id"), horse.get("id"))
            if not all(key) or key in chosen:
                continue
            marker = told.get(key) or {}
            if str(marker.get("checked_at") or "") > recheck_after:
                continue  # looked at recently
            if marker.get("failed_at") and not retrying:
                deferred.append((str(marker["failed_at"]), horse))  # failed last time: after the rest
                continue
            # The limit bounds the horses looked at (a day's rechecks spread over sweeps), failures included.
            if looked >= limit:
                return False
            looked += 1
            try:
                people = await owner_side_recipients(db, key[0], horse)
                new = [p for p in people if p not in set(marker.get("told_user_ids") or [])]
                if not people:
                    counts["no_owner"] += 1
                if not new:  # no one to tell yet, or all told: look again after C73_RECHECK_HOURS
                    await db[C73_NOTICES].update_one({"barn_id": key[0], "horse_id": key[1]},
                                                     {"$set": {"checked_at": _now()}, "$unset": {"failed_at": ""}}, upsert=True)
                    continue
                name = horse.get("name") or "your horse"
                reached = await _notify(db, new, barn_id=horse.get("barn_id"), event_id=f"c73:{key[1]}", event_type="turnout.facility_authority_default",
                                        link=f"/horses/{key[1]}", title=f"The barn can set {name}'s turnout time",
                                        summary=("Until you choose, the barn can change this horse's turnout time (day or "
                                                 "night) without asking you first, and tells you each time. You can change "
                                                 "this on the horse's page."))
                whole = len(reached) == len(new)
                await db[C73_NOTICES].update_one({"barn_id": key[0], "horse_id": key[1]}, {
                    "$addToSet": {"told_user_ids": {"$each": reached}},
                    "$set": {"told_at": _now(), **({"checked_at": _now()} if whole else {})},
                    **({"$unset": {"failed_at": ""}} if whole else {})}, upsert=True)
                if not whole:  # a notice not written: that person is tried again next sweep
                    logger.warning("C73 notice: %d of %d notices not written for horse %s", len(new) - len(reached),
                                   len(new), key[1])
                    await failed(key)
                if not reached:
                    continue
            except Exception:  # one bad record must not stop every later horse, every hour
                logger.exception("C73 notice failed for horse %s", key[1])
                await failed(key)
                continue
            counts["told"] += 1
        return True

    batch: List[Dict[str, Any]] = []
    async for horse in cursor:
        batch.append(horse)
        if len(batch) == 200:
            if not await run(batch):
                return counts
            batch = []
    if batch and not await run(batch):
        return counts
    # Oldest failure first: each retry that fails again moves to the back, so retries rotate through them all.
    retries = [horse for _, horse in sorted(deferred, key=lambda d: d[0])]
    for i in range(0, len(retries), 200):
        if not await run(retries[i:i + 200], retrying=True):
            break
    return counts
