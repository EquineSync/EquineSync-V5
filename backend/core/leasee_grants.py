"""core/leasee_grants.py — leasee access grants with revocation and audit history (FD-08).

Founder decision FD-2026-09-09-08 (docs/FOUNDER_DECISIONS_2026-09-09.md):
the leasee grant and revocation model is launch scope for any leasee-access
claim. Owner or trainer invites remain allowed, owner oversight is retained,
and revocation/audit history must be built before leasee access is marketed
or piloted. RF5 and RF7 recorded the rule ("leasee access is invite-only
from the horse owner or the horse's assigned trainer, while the owner keeps
oversight access") without a data model; this is the model.

Shape
-----
``horse_access_grants`` rows (``grant_type: "lessee"``):

    id, barn_id, horse_id, grant_type, grantee_user_id | grantee_email,
    granted_by_user_id, granted_by_role (owner | trainer | admin | barn_manager),
    status (pending | active | revoked | expired), scope ["read", "request"],
    starts_at, ends_at, note, history[], created_at, updated_at,
    activated_at, revoked_at, revoked_by_user_id, revoke_reason,
    lease_terms, lease_terms_version

``lease_terms`` (FF-07-R002, interim) records the lease the access serves, as
the grantor entered it: an agreement reference, the lease's start, the
permitted uses (a fixed list plus a note) and its proposed end. EquineSync
records these terms; it does not hold, sign or enforce the lease contract,
and nothing here means the lessee accepted them. Access still starts and
ends by the grant's own status and ``ends_at``.

Enforcement is by denormalisation, so every existing owner-safe read keeps
its shape: an active grant puts the lessee's user id into the horse's
``lessee_user_ids`` list, and the owner-safe clause lists (horse ledger,
owner updates, owner-portal feeds) match on that field exactly as they
match ``owner_user_ids``. Revoking or expiring the grant removes the id.
The owner keeps oversight: the owner sees every grant on their horse and
may revoke any of them, including one a trainer issued.

A lessee who has no account yet is invited by email: the grant is
``pending`` until a user with that email exists in the horse's barn, which
the sign-up and invite-acceptance paths check through
``activate_pending_grants``.
"""
from __future__ import annotations

from core.access_editor_commands import update_one as access_update, insert_grant_pending, finalize_grant

import uuid
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException

from core import audit

COLLECTION = "horse_access_grants"
GRANT_TYPE = "lessee"
HORSE_FIELD = "lessee_user_ids"

STATUS_PENDING = "pending"
STATUS_ACTIVE = "active"
STATUS_REVOKED = "revoked"
STATUS_EXPIRED = "expired"
# FF-07-R004 gap 3: paused by a transfer until the new owner keeps or ends it
# (core/transfer_grant_review.py). Not active, so it gives nothing. Set only by
# that module, so it is outside STATUSES (the statuses a grant is issued and
# expires through).
STATUS_HELD = "held_for_new_owner_review"
STATUSES = (STATUS_PENDING, STATUS_ACTIVE, STATUS_REVOKED, STATUS_EXPIRED)

SCOPE = ["read", "request"]
# Roles a lessee account may hold: the client roles the owner portal serves.
LESSEE_ROLES = ("horse_owner", "parent", "rider")
# Facility roles that carry oversight: they may view and revoke, and may
# grant on the owner's behalf.
OVERSIGHT_ROLES = ("admin", "barn_manager")

# FF-07-R002: the founder's fixed list of permitted uses (31 Oct 2026, 05:08Z),
# plus a free-text note that is recorded, not enforced.
PERMITTED_USES = ("riding", "lessons", "shows", "turnout_and_handling", "care_decisions")
PERMITTED_USE_LABELS = {
    "riding": "Riding",
    "lessons": "Lessons",
    "shows": "Shows",
    "turnout_and_handling": "Turnout and handling",
    "care_decisions": "Care decisions",
}
RECORD_ONLY_NOTICE = ("EquineSync records this access and the lease terms entered here. It does not hold, "
                      "sign or enforce the lease contract, and recording terms does not mean the lessee "
                      "accepted them.")
TERM_FIELDS = ("agreement_reference", "starts_on", "permitted_uses", "uses_note", "proposed_end_on")

OWNER_FIELDS = ("owner_id", "primary_owner_id", "owner_user_id")
OWNER_LIST_FIELDS = ("secondary_owner_ids", "owner_user_ids")
TRAINER_FIELDS = ("trainer_id", "trainer_user_id")


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def parse_iso(value: Any) -> Optional[datetime]:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def new_id() -> str:
    return f"hag_{uuid.uuid4().hex}"


# --- who may do what ---------------------------------------------------------------

def is_owner_of(user: Dict[str, Any], horse: Dict[str, Any]) -> bool:
    uid = user.get("id")
    if not uid:
        return False
    if any(horse.get(f) == uid for f in OWNER_FIELDS):
        return True
    return any(uid in (horse.get(f) or []) for f in OWNER_LIST_FIELDS)


def owner_clause(user_id: Optional[str]) -> Dict[str, Any]:
    """``is_owner_of`` as a query on the horses collection: every field a horse names an owner in, so a co-owner holds
    the same standing as a single owner (founder C91). Its ``$or`` stays alongside a barn filter and the fence's ``$and``.
    No id owns nothing: ``{field: None}`` would match every horse without that field."""
    if not user_id:
        return {"id": "__none__"}
    return {"$or": [{field: user_id} for field in (*OWNER_FIELDS, *OWNER_LIST_FIELDS)]}


def is_assigned_trainer(user: Dict[str, Any], horse: Dict[str, Any]) -> bool:
    uid = user.get("id")
    return bool(uid) and (user.get("role") or "").strip().lower() == "trainer" \
        and any(horse.get(f) == uid for f in TRAINER_FIELDS)


def has_oversight(user: Dict[str, Any]) -> bool:
    return (user.get("role") or "").strip().lower() in OVERSIGHT_ROLES


# FF-07-R001: the guardian link scope that lets a minor owner's guardian act as
# the owner for grants, revocations and approvals. Founder C104: horse actions
# are their guardian's acts, and a guardian may authorize and withdraw access.
GUARDIAN_GRANT_AUTHORITY_SCOPE: Optional[str] = "RELATIONSHIP_ADMINISTRATION"


# Founder C103 and C104: a minor is never an owner independently; horse actions are controlled by their guardian's acts.
MINOR_OWNER_MESSAGE = "A minor can't do this as an owner. Ask your guardian or the barn. If the age on file is wrong, ask the barn to correct it."
MINOR_OWNER_NAMED = "A minor can't be a horse's owner on their own. Set their guardian as the owner."


async def may_write_as_owner(db, user: Dict[str, Any], horse: Dict[str, Any]) -> bool:
    """The check for an owner's write: ``is_owner_of``, but never a known minor acting alone, or a minor owner's verified
    guardian, or the guardian of an adult owner whose link was kept past 18 (_acts_as_guardian). Reads keep
    ``is_owner_of``: a minor may read. Who is refused is ``known_minor``."""
    barn_id = horse.get("barn_id") or ""
    if is_owner_of(user, horse) and not await known_minor(db, user["id"], barn_id):
        return True
    return await _acts_as_guardian(db, user, horse, barn_id)


async def _acts_as_guardian(db, user: Dict[str, Any], horse: Dict[str, Any], barn_id: str, *,
                            adults: bool = True) -> bool:
    """A verified guardian of a known minor owner, who acts for them (founder C104), unless they're a known minor too: a
    link doesn't check its guardian's age, and a minor never acts as an owner (C103). Someone of unknown age may be an
    adult. With ``adults`` (the default), also the guardian of an adult owner whose link was kept past 18 (guardian access
    doesn't end at 18: the owner, 21 Dec 2026; the lead on #1672, 7907057020); the adult acts for themselves too."""
    from core import care_item_instructions as cii
    return await cii.guardian_of_minor_owner(db, user, horse, barn_id, known_only=True, adults=adults) \
        and not await a_minor_guardian(db, user.get("id"), barn_id)


async def a_minor_guardian(db, uid: Optional[str], barn_id: str) -> bool:
    """Founder (#1191, option C): a guardian account can never be a minor. With HLC_FEATURES=guardian_never_minor on, a
    known minor by an age record (``_known_minor``) is no guardian. Someone of unknown age may be an adult, so isn't refused."""
    from core import hlc_features  # read when used: harnesses stub core modules
    return bool(uid) and hlc_features.enabled(hlc_features.GUARDIAN_NEVER_MINOR) and await _known_minor(db, uid, barn_id)


async def require_owner_write(db, user: Dict[str, Any], horse: Dict[str, Any], not_owner: str) -> None:
    """``may_write_as_owner`` or 403, saying why when the person is an owner and a minor."""
    if not await may_write_as_owner(db, user, horse):
        raise HTTPException(403, MINOR_OWNER_MESSAGE if is_owner_of(user, horse) else not_owner)


async def refuse_a_minor(db, user: Dict[str, Any], barn_id: Optional[str]) -> None:
    """For an owner's step that has no horse to check against."""
    if await known_minor(db, user["id"], barn_id or ""):
        raise HTTPException(403, MINOR_OWNER_MESSAGE)


async def stands_for_owner(db, user: Dict[str, Any], owner_id: Optional[str], barn_id: Optional[str]) -> bool:
    """This person acts for that owner, who may not own the horse yet: an adult for themselves, a guardian for a minor.
    An adult's guardian doesn't accept a transfer for them: the lead keeps today's answer until a product answer (#1672,
    7907057020), though they read the transfer (routes/horse_transfers._guards_the_horse)."""
    if user.get("id") == owner_id:
        return not await known_minor(db, user["id"], barn_id or "")
    return await _acts_as_guardian(db, user, {"owner_id": owner_id}, barn_id or "", adults=False)


async def names_a_minor(db, owner_id: str, barn_id: Optional[str]) -> bool:
    """This owner id is a known minor, or an owner record with nobody but minors on it: an adult on the record stands,
    and an adult who only pays for it doesn't (founder B7-5)."""
    people = await people_behind(db, [owner_id])
    return bool(people) and all([await known_minor(db, person, barn_id or "") for person in people])


async def refuse_naming_a_minor(db, owner_id: str, barn_id: Optional[str]) -> None:
    """Founder C103: a minor is never an owner independently, so nothing but a guardian's act puts one on a horse."""
    if await names_a_minor(db, owner_id, barn_id):
        raise HTTPException(409, MINOR_OWNER_NAMED)


async def owner_guardians(db, owner_ids: List[Any], barn_id: Optional[str]) -> List[str]:
    """The verified guardians of any minor among these owners. A transfer or a move carries them so a sync read can find
    them; a write still rechecks the link, so one that has ended acts on nothing."""
    from core import hlc_notices
    return sorted(uid for uid, as_guardian in await hlc_notices.routed(db, barn_id=barn_id, user_ids=owner_ids) if as_guardian)


async def owner_standing(db, user: Dict[str, Any], horse: Optional[Dict[str, Any]]) -> Tuple[bool, bool]:
    """``(acts, reads)``: whether this person acts as the horse's owner for
    access grants, revocations, the listing and custodian approvals
    (FF-07-R001), and whether they read its access as the owner side. Read once
    per request; ``acts`` is passed to the sync checks below as ``owner=``.

    - reads: the owner, a person on an owner record the horse names
      (``care_item_instructions.owner_side_basis``, as #756 and #899), a minor
      owner, or a minor owner's guardian through a link that stands;
    - acts: the same, but never a known minor (under 13, or 13 to 17); an
      adult whose age is not recorded acts as an adult (founder C26, 2 Nov
      2026: "Known minors only"; messaging's unknown-age rule, FF-04-R008, is
      unchanged); on an owner record only its own people
      (``RECORD_PEOPLE_FIELDS``), never a paying-account link (founder C27,
      2 Nov 2026: "Owners only"); and a guardian only through a link that also
      grants ``GUARDIAN_GRANT_AUTHORITY_SCOPE``, and only for a known minor or
      an adult owner whose link was kept past 18 (#1672, 7907057020).
    """
    from core import care_item_instructions as cii
    uid = user.get("id")
    if not uid or not horse:
        return False, False
    barn_id = horse.get("barn_id") or ""
    basis = await cii.owner_side_basis(db, user, horse, barn_id)
    if basis is None:
        return False, False
    if basis == cii.OWNER_SIDE_GUARDIAN and not await cii.guardian_of_minor_owner(
            db, user, horse, barn_id, guardian_scope=GUARDIAN_GRANT_AUTHORITY_SCOPE, known_only=True):
        return False, True
    if basis == cii.OWNER_SIDE_RECORD and not await _on_owner_record(db, uid, horse):
        # A paying-account link reads; it is not the owner. It may still be a
        # minor co-owner's guardian, who acts only through the named scope.
        if not await cii.guardian_of_minor_owner(db, user, horse, barn_id, guardian_scope=GUARDIAN_GRANT_AUTHORITY_SCOPE, known_only=True):
            return False, True
    if await _known_minor(db, uid, barn_id):
        return False, True  # a minor owner reads; their guardian acts
    return True, True


async def known_minor(db, uid: str, barn_id: str) -> bool:
    """A known minor by any age record (founder C26), or an explicit unknown age, which fails closed as billing_access
    does. An account with no age at all is an adult's legacy access, so it still acts."""
    from core.billing_access import is_minor_account
    account = await db.users.find_one({"id": uid}, {"_id": 0, "minor_status": 1, "birthdate": 1})
    return is_minor_account(account) or await _known_minor(db, uid, barn_id)


async def _known_minor(db, uid: str, barn_id: str) -> bool:
    """A known minor (founder C26): any of this person's live age records says
    under 13 or 13 to 17, by an explicit status or a birthdate that parses.
    Each record is read on its own, so a minor is never turned into "unknown"
    by an unreadable birthdate or a profile that says "unknown" elsewhere. An
    ended record says nothing (the lead's Training ruling)."""
    from core import minor_communication as mc
    from core import minor_safety as ms
    from core.rider_access import is_live_record, minor_status_for_rider_fields
    known = (ms.MINOR_STATUS_UNDER_13, ms.MINOR_STATUS_MINOR_13_TO_17)

    def says_minor(row: Optional[Dict[str, Any]]) -> bool:
        if not row:
            return False
        if ms.normalize_minor_status(row.get("minor_status")) in known:
            return True
        return bool(row.get("birthdate")) and ms.minor_status_from_birthdate(row.get("birthdate")) in known

    def has_an_age(row: Dict[str, Any]) -> bool:
        return ms.normalize_minor_status(row.get("minor_status")) != ms.MINOR_STATUS_UNKNOWN \
            or ms.minor_status_from_birthdate(row.get("birthdate")) != ms.MINOR_STATUS_UNKNOWN

    account = await db.users.find_one({"id": uid}, {"_id": 0, "minor_status": 1, "birthdate": 1,
                                                     "student_profile_id": 1})
    rows: List[Optional[Dict[str, Any]]] = [account]
    if account and account.get("student_profile_id"):
        rows.append(await db[mc.STUDENT_PROFILE_COLLECTION].find_one(
            {"id": str(account["student_profile_id"])}, {"_id": 0}))
    for field in mc._STUDENT_USER_FIELDS:
        rows += await db[mc.STUDENT_PROFILE_COLLECTION].find({field: uid}, {"_id": 0}).to_list(20)
    riders = getattr(db, "riders", None)
    if riders is not None:
        for field in mc._RIDER_USER_FIELDS:
            for rider in await riders.find({field: uid}, {"_id": 0}).to_list(20):
                behind = None
                if rider.get("student_profile_id"):   # judged on its own: an ended rider doesn't end the profile behind it
                    behind = await db[mc.STUDENT_PROFILE_COLLECTION].find_one({"id": str(rider["student_profile_id"])}, {"_id": 0})
                    rows.append(behind)
                if is_live_record(rider):
                    rows += [rider, await mc._student_from_rider_row(db, barn_id=rider.get("barn_id") or barn_id, rider=rider)]
                    # A typed age speaks only where no live record has an age: the ended profile that used to carry it
                    # is gone, and a stale age beside a recorded one mustn't refuse an adult. An unreadable date says nothing.
                    if not has_an_age(rider) and not (behind and is_live_record(behind) and has_an_age(behind)):
                        rows.append({"minor_status": minor_status_for_rider_fields(rider.get("age"), None)})
    rows = [account, *[r for r in rows[1:] if r and is_live_record(r)]]
    if any(says_minor(r) for r in rows):
        return True
    # The message rules read ended records too, and protect by doing so. Here a record that's ended says nothing.
    for minor in await mc.resolve_minor_recipients(db, barn_id=barn_id, user_ids=[uid]):
        if minor.get("minor_status") in known and await _still_live(db, minor.get("student_profile_id")):
            return True
    return False


async def _still_live(db, student_profile_id: Optional[str]) -> bool:
    """A resolved minor's profile, read again. A stand-in with no profile came from the account or a rider row, read above."""
    from core import minor_communication as mc
    from core.rider_access import is_live_record
    profile = await db[mc.STUDENT_PROFILE_COLLECTION].find_one({"id": student_profile_id}, {"_id": 0}) if student_profile_id else None
    return bool(profile) and is_live_record(profile)


# FF-07-R001 (founder C27): who on an owner record acts as the horse's owner.
RECORD_PEOPLE_FIELDS = ("user_id", "owner_user_id", "linked_user_id", "user_ids")


def record_people(record: Dict[str, Any], *, require_valid=False) -> set:
    """The owner's own account links; billing contacts and guardians are separate."""
    people = set()
    for field in RECORD_PEOPLE_FIELDS:
        value = record.get(field)
        if require_valid and value is not None:
            expected = list if field == "user_ids" else str
            if not isinstance(value, expected):
                return set()
        values = value if isinstance(value, list) else [value]
        if require_valid and value not in (None, "") and any(not isinstance(v, str) or not v for v in values):
            return set()
        people.update(v for v in values if isinstance(v, str) and v)
    return people


async def people_behind(db, owner_ids: List[Any]) -> List[str]:
    """The people these owner ids mean, for telling them: an owner record is its own people, never a payer or account
    linked to it (founder B7-5), and an id with no account behind it reaches nobody."""
    people = {i for i in owner_ids if isinstance(i, str) and i}
    for record in await db.owners.find({"id": {"$in": sorted(people)}}, {"_id": 0, "id": 1, **{f: 1 for f in RECORD_PEOPLE_FIELDS}}).to_list(50):
        people.discard(record.get("id"))
        people.update(record_people(record))
    rows = await db.users.find({"id": {"$in": sorted(people)}}, {"_id": 0, "id": 1}).to_list(200)
    return sorted(r["id"] for r in rows)


async def people_named_here(db, owner_ids: List[Any], barn_id: Optional[str]) -> List[str]:
    """#1888 (owner-record recipients): the people a horse's owner ids name in its barn, as every reader of an owner
    update reads them (the preview, the publication, the lists, the single read, each email and the digest). An id that
    is an owner record is the people linked to it now (``RECORD_PEOPLE_FIELDS``) who have an account, never the
    record's own id, and only for a record of ``barn_id``: a record of another barn, or of none, names no one here.
    Any other id is that person, as before."""
    named = {i for i in owner_ids if isinstance(i, str) and i}
    if not named:
        return []
    behind: set = set()
    records = await db.owners.find({"id": {"$in": sorted(named)}},
                                   {"_id": 0, "id": 1, "barn_id": 1, **{f: 1 for f in RECORD_PEOPLE_FIELDS}}).to_list(None)
    for record in records:
        named.discard(record.get("id"))
        if not barn_id or record.get("barn_id") != barn_id:
            continue
        for field in RECORD_PEOPLE_FIELDS:
            value = record.get(field)
            behind.update(v for v in (value if isinstance(value, list) else [value]) if isinstance(v, str) and v)
    if behind:
        rows = await db.users.find({"id": {"$in": sorted(behind)}}, {"_id": 0, "id": 1}).to_list(None)
        named.update(r["id"] for r in rows)
    return sorted(named)


async def owner_record_horse_clauses(db, uid: Optional[str], barn_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """#1888: horse query clauses for the owner records linked to ``uid`` now (``people_named_here`` read the other
    way), on every owner field, each matching only a horse of the record's own barn; ``barn_id`` narrows them to one.
    Every linked record is read (#1888 item 4: a record past any count is still theirs), before any caller's limit."""
    if not isinstance(uid, str) or not uid:
        return []
    query: Dict[str, Any] = {"$or": [{f: uid} for f in RECORD_PEOPLE_FIELDS]}
    if barn_id is not None:
        query["barn_id"] = barn_id
    by_barn: Dict[str, set] = {}
    for record in await db.owners.find(query, {"_id": 0, "id": 1, "barn_id": 1}).to_list(None):
        rid, barn = record.get("id"), record.get("barn_id")
        if isinstance(rid, str) and rid and isinstance(barn, str) and barn:
            by_barn.setdefault(barn, set()).add(rid)
    return [{"barn_id": barn, field: {"$in": sorted(ids)}} for barn, ids in sorted(by_barn.items())
            for field in OWNER_FIELDS + OWNER_LIST_FIELDS]


async def _on_owner_record(db, uid: str, horse: Dict[str, Any]) -> bool:
    """This person is one of the record's own people, on an owner record the
    horse names (the fields ``care_item_instructions.owner_side_basis`` reads)."""
    named = sorted({i for i in (horse.get("owner_id"), horse.get("primary_owner_id"),
                                *(horse.get("secondary_owner_ids") or [])) if isinstance(i, str) and i})
    if not named:
        return False
    found = await db.owners.find_one({"id": {"$in": named}, "$or": [{f: uid} for f in RECORD_PEOPLE_FIELDS]},
                                     {"_id": 0, "id": 1})
    return bool(found)


async def owner_writes_closed(db, user: Dict[str, Any], horse: Dict[str, Any]) -> bool:
    """Founder C103: a lease stands by itself; an owner's request needs an adult. A verified guardian isn't an owner
    here. Someone on an owner record has no write through ``may_write_as_owner``, so an adult there is read by age."""
    from core import care_item_instructions as cii
    from core.provider_lessee_reads import is_active_lessee
    if await is_active_lessee(db, user, horse):
        return False
    if is_owner_of(user, horse):
        return not await may_write_as_owner(db, user, horse)
    barn_id = horse.get("barn_id") or ""
    from core import hlc_features  # read when used: harnesses stub core modules
    if not hlc_features.enabled(hlc_features.GUARDIAN_NEVER_MINOR):
        if not await _on_owner_record(db, user.get("id"), horse) or not await known_minor(db, user.get("id"), barn_id):
            return False
        # Someone of unknown age may be an adult, and a guardian acts for their ward. A known minor doesn't, for anyone.
        return await _known_minor(db, user.get("id"), barn_id) \
            or not await cii.guardian_of_minor_owner(db, user, horse, barn_id, known_only=True)
    on_record = await _on_owner_record(db, user.get("id"), horse)
    guards = await cii.guardian_of_minor_owner(db, user, horse, barn_id, known_only=True)
    if not on_record and not guards:
        return False
    # A known minor acts for nobody, a guardian link included. Someone of unknown age may be an adult, and a guardian acts
    # for their ward.
    return await _known_minor(db, user.get("id"), barn_id) \
        or (on_record and not guards and await known_minor(db, user.get("id"), barn_id))


async def asks_from_an_owner_record(db, user: Dict[str, Any], horse: Dict[str, Any], *,
                                    refuse_a_minor: bool = True) -> bool:
    """For a request gate that reads the horse's own fields: an adult on an owner record owns it too (FF-07-R001). A minor
    there is refused here, with the reason, so an editor refuses before it claims a receipt (C103). ``refuse_a_minor``
    False only answers whether they are on one."""
    if not await _on_owner_record(db, user.get("id"), horse):
        return False
    if refuse_a_minor and await known_minor(db, user.get("id"), horse.get("barn_id") or ""):
        raise HTTPException(403, MINOR_OWNER_MESSAGE)
    return True


async def owner_record_clauses(db, uid: Optional[str]) -> List[Dict[str, Any]]:
    """``_on_owner_record`` as a query on the horses collection, for a list that matches the page it opens."""
    if not uid:
        return []
    records = await db.owners.find({"$or": [{f: uid} for f in RECORD_PEOPLE_FIELDS]}, {"_id": 0, "id": 1}).to_list(100)
    ids = [r["id"] for r in records if r.get("id")]
    return [{f: {"$in": ids}} for f in ("owner_id", "primary_owner_id", "secondary_owner_ids")] if ids else []


async def acts_as_owner(db, user: Dict[str, Any], horse: Optional[Dict[str, Any]]) -> bool:
    return (await owner_standing(db, user, horse))[0]


async def reads_as_owner(db, user: Dict[str, Any], horse: Optional[Dict[str, Any]]) -> bool:
    return (await owner_standing(db, user, horse))[1]


def _owner(user: Dict[str, Any], horse: Dict[str, Any], owner: Optional[bool]) -> bool:
    """``owner`` as read by ``acts_as_owner``; the record fields alone when the caller has not read it."""
    return is_owner_of(user, horse) if owner is None else owner


def grantor_role(user: Dict[str, Any], horse: Dict[str, Any], *, owner: Optional[bool] = None) -> Optional[str]:
    """``owner``, ``trainer``, or the oversight role when the user may issue a
    grant on this horse; None otherwise."""
    if _owner(user, horse, owner):
        return "owner"
    if is_assigned_trainer(user, horse):
        return "trainer"
    if has_oversight(user):
        return (user.get("role") or "").strip().lower()
    return None


def may_revoke(user: Dict[str, Any], horse: Dict[str, Any], grant: Dict[str, Any], *,
               owner: Optional[bool] = None) -> bool:
    """The owner may revoke any grant on their horse (oversight); a trainer
    only the grants they issued; admins and managers any."""
    if _owner(user, horse, owner) or has_oversight(user):
        return True
    return is_assigned_trainer(user, horse) and grant.get("granted_by_user_id") == user.get("id")


def may_view(user: Dict[str, Any], horse: Dict[str, Any], *, owner: Optional[bool] = None) -> bool:
    return grantor_role(user, horse, owner=owner) is not None


def is_lessee_role(user: Dict[str, Any]) -> bool:
    return (user.get("role") or "").strip().lower() in LESSEE_ROLES


def lessee_clause(user: Dict[str, Any]) -> Dict[str, Any]:
    """Matches the horse's ``lessee_user_ids``, which keeps an expired lease
    until the expiry pass runs. Not for deciding a read (FF-07-R004): use
    ``leased_horse_ids`` / ``lessee_ids_clause``, or
    ``provider_lessee_reads.is_active_lessee`` for one horse."""
    return {HORSE_FIELD: user.get("id")}


# --- lease terms (FF-07-R002) -------------------------------------------------------

def _date_only(value: Any, field: str) -> Optional[str]:
    if value in (None, ""):
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a date (YYYY-MM-DD)")
    try:
        return date.fromisoformat(str(value)).isoformat()
    except ValueError:
        raise ValueError(f"{field} must be a date (YYYY-MM-DD)") from None


def clean_terms(raw: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The lease terms as stored, or None when nothing was entered. Raises
    ValueError on a use outside the fixed list or an end before the start."""
    raw = raw or {}
    if not isinstance(raw, dict):
        raise ValueError("The lease terms must be an object")

    def text(field: str, limit: int) -> Optional[str]:
        value = raw.get(field)
        if value is not None and not isinstance(value, str):
            raise ValueError(f"{field} must be text")
        value = (value or "").strip()
        if len(value) > limit:
            raise ValueError(f"{field} is longer than {limit} characters")
        return value or None

    reference = text("agreement_reference", 200)
    note = text("uses_note", 500)
    uses = raw.get("permitted_uses") or []
    if not isinstance(uses, list) or not all(isinstance(u, str) for u in uses):
        raise ValueError("permitted_uses must be a list of uses")
    unknown = sorted({u for u in uses if u not in PERMITTED_USES})
    if unknown:
        raise ValueError("Permitted uses must come from the list: " + ", ".join(PERMITTED_USE_LABELS.values()))
    starts_on = _date_only(raw.get("starts_on"), "starts_on")
    proposed_end_on = _date_only(raw.get("proposed_end_on"), "proposed_end_on")
    if starts_on and proposed_end_on and proposed_end_on < starts_on:
        raise ValueError("The proposed end cannot be before the lease starts")
    terms = {"agreement_reference": reference, "starts_on": starts_on,
             "permitted_uses": [u for u in PERMITTED_USES if u in uses], "uses_note": note,
             "proposed_end_on": proposed_end_on}
    return terms if any(terms.values()) else None


def _stamped_terms(terms: Optional[Dict[str, Any]], actor_id: Optional[str], now: datetime) -> Optional[Dict[str, Any]]:
    return {**terms, "recorded_at": iso(now), "recorded_by_user_id": actor_id} if terms else None


# --- documents ----------------------------------------------------------------------

def _history(entry_type: str, actor_id: Optional[str], now: datetime, **extra) -> Dict[str, Any]:
    return {"at": iso(now), "event": entry_type, "actor_user_id": actor_id, **extra}


def agreement_required() -> bool:
    """FF-07-R002 (founder, 31 Oct): with ``lease_agreement_activation`` on, a new lease starts when its
    agreement is signed (a completed DocuSign envelope, or a signed copy management marks in effect)."""
    from core import hlc_features
    return hlc_features.enabled(hlc_features.LEASE_AGREEMENT_ACTIVATION)


def new_grant(*, horse: Dict[str, Any], grantor: Dict[str, Any], grantor_kind: str,
              grantee_user_id: Optional[str], grantee_email: Optional[str], ends_at: Optional[str],
              note: Optional[str], now: datetime, terms: Optional[Dict[str, Any]] = None,
              awaiting_agreement: bool = False) -> Dict[str, Any]:
    ts = iso(now)
    # Awaiting its agreement, a lease stays pending (it gives nothing) even when the lessee has an account; every
    # check that treats a pending grant as open (offboarding, account end, transfers) keeps treating it so.
    status = STATUS_ACTIVE if grantee_user_id and not awaiting_agreement else STATUS_PENDING
    lease_terms = _stamped_terms(terms, grantor.get("id"), now)
    return {
        "id": new_id(),
        "barn_id": horse.get("barn_id"),
        "horse_id": horse.get("id"),
        "grant_type": GRANT_TYPE,
        "grantee_user_id": grantee_user_id,
        "grantee_email": (grantee_email or "").strip().lower() or None,
        "granted_by_user_id": grantor.get("id"),
        "granted_by_role": grantor_kind,
        "status": status,
        "scope": list(SCOPE),
        "starts_at": ts,
        "ends_at": ends_at,
        "note": (note or "").strip() or None,
        "history": [_history("granted", grantor.get("id"), now, granted_by_role=grantor_kind,
                             status=status, ends_at=ends_at,
                             **({"lease_terms": lease_terms} if lease_terms else {}))],
        "created_at": ts,
        "updated_at": ts,
        "activated_at": ts if status == STATUS_ACTIVE else None,
        "revoked_at": None,
        "revoked_by_user_id": None,
        "revoke_reason": None,
        "lease_terms": lease_terms,
        "lease_terms_version": 1 if lease_terms else 0,
        **({"awaiting_agreement": True, "agreement": None} if awaiting_agreement else {}),
    }


def effective_status(grant: Dict[str, Any], now: Optional[datetime] = None) -> str:
    """The stored status, except that an active grant past ``ends_at`` reads
    expired (the expiry pass makes that durable)."""
    status = grant.get("status") or STATUS_PENDING
    if status == STATUS_ACTIVE:
        ends = parse_iso(grant.get("ends_at"))
        if ends and ends <= (now or now_utc()):
            return STATUS_EXPIRED
    return status


async def lease_stood(db, uid: str, horse_id: str, moment: datetime) -> bool:
    """Whether the person had a lease on the horse at ``moment``, whatever their role is. This says whose the horse was
    and gives no access (provider_lessee_reads.is_active_lessee decides that). One revoked at ``moment`` or later
    counts, because deleting an account ends its leases, but not one that was held for the horse's new owner to
    review (core/transfer_grant_review.py) until it was revoked."""
    for lease in await db[COLLECTION].find(
            {"horse_id": horse_id, "grant_type": GRANT_TYPE, "grantee_user_id": uid}, {"_id": 0}).to_list(None):
        ends, revoked = parse_iso(lease.get("ends_at")), parse_iso(lease.get("revoked_at"))
        if ends and ends <= moment:
            continue
        status = lease.get("status")
        if status in (STATUS_ACTIVE, STATUS_EXPIRED) or (
                status == STATUS_REVOKED and lease.get("activated_at") and revoked and revoked >= moment
                and not lease.get("held_at")):
            return True
    return False


def view(grant: Dict[str, Any], now: Optional[datetime] = None) -> Dict[str, Any]:
    out = {k: grant.get(k) for k in (
        "id", "barn_id", "horse_id", "grant_type", "grantee_user_id", "grantee_email", "granted_by_user_id",
        "granted_by_role", "scope", "starts_at", "ends_at", "note", "created_at", "updated_at", "activated_at",
        "revoked_at", "revoked_by_user_id", "revoke_reason", "history", "lease_terms")}
    out["lease_terms_version"] = grant.get("lease_terms_version") or 0
    out["agreement"] = agreement_view(grant.get("agreement"))
    # FF-07-R002 slice B: the lease's own rights, requirements and the owner's show-organizer agreement.
    out["lease_terms_v2"] = grant.get("lease_terms_v2")
    out["lease_terms_v2_version"] = grant.get("lease_terms_v2_version") or 0
    # Founder (3 Nov): staff may draft the terms; the owner approves the exact version before the agreement goes out.
    out["lease_terms_v2_owner_approved"] = terms_v2_owner_approved(grant)
    disclosure = grant.get("show_disclosure") or {}
    out["show_disclosure"] = {k: disclosure.get(k) for k in ("agreed_at", "version")} if disclosure else None
    out["status"] = effective_status(grant, now)
    # Only a lease still pending awaits its agreement; a revoked one keeps the flag but no longer waits.
    out["awaiting_agreement"] = bool(grant.get("awaiting_agreement")) and out["status"] == STATUS_PENDING
    return out


# --- writes ------------------------------------------------------------------------------

async def _add_to_horse(db, horse_id: str, user_id: str) -> None:
    horse = await db.horses.find_one({"id": horse_id}, {"_id": 0, HORSE_FIELD: 1})
    current = list((horse or {}).get(HORSE_FIELD) or [])
    if user_id not in current:
        current.append(user_id)
        await access_update(db, "horses", {"id": horse_id}, {"$set": {HORSE_FIELD: current}})


async def _remove_from_horse(db, horse_id: str, user_id: Optional[str]) -> None:
    if not user_id:
        return
    # Another active LEASE for the same user keeps the id in place; a ledger
    # viewing grant on the same horse is not a lease.
    other = await db[COLLECTION].find_one(
        {"horse_id": horse_id, "grant_type": GRANT_TYPE, "grantee_user_id": user_id, "status": STATUS_ACTIVE},
        {"_id": 0, "id": 1})
    if other:
        return
    horse = await db.horses.find_one({"id": horse_id}, {"_id": 0, HORSE_FIELD: 1})
    current = [u for u in ((horse or {}).get(HORSE_FIELD) or []) if u != user_id]
    await access_update(db, "horses", {"id": horse_id}, {"$set": {HORSE_FIELD: current}})


async def stale_lessee_entries(db) -> List[Dict[str, Any]]:
    """Horse lessee ids no active, unexpired LEASE supports. Before the
    grant_type fix a revoked lessee who also held a ledger viewing grant on
    the same horse kept the id; this finds those. Read-only."""
    out: List[Dict[str, Any]] = []
    async for horse in db.horses.find({HORSE_FIELD: {"$exists": True, "$ne": []}}, {"_id": 0, "id": 1, HORSE_FIELD: 1}):
        # A lease held for a new owner's review (FF-07-R004) still supports its id: keeping it restores access.
        leases = await db[COLLECTION].find(
            {"horse_id": horse["id"], "grant_type": GRANT_TYPE, "status": {"$in": [STATUS_ACTIVE, STATUS_HELD]}},
            {"_id": 0, "grantee_user_id": 1, "status": 1, "ends_at": 1}).to_list(1000)
        valid = {r.get("grantee_user_id") for r in leases
                 if r.get("status") == STATUS_HELD or effective_status(r) == STATUS_ACTIVE}
        extra = [u for u in (horse.get(HORSE_FIELD) or []) if u not in valid]
        if extra:
            out.append({"horse_id": horse["id"], "unsupported_lessee_user_ids": extra})
    return out


async def repair_lessee_entry(db, horse_id: str, user_id: str) -> bool:
    """Remove one unsupported lessee id, rechecking support first."""
    leases = await db[COLLECTION].find(
        {"horse_id": horse_id, "grant_type": GRANT_TYPE, "grantee_user_id": user_id,
         "status": {"$in": [STATUS_ACTIVE, STATUS_HELD]}},
        {"_id": 0, "status": 1, "ends_at": 1}).to_list(50)
    if any(r.get("status") == STATUS_HELD or effective_status(r) == STATUS_ACTIVE for r in leases):
        return False
    horse = await db.horses.find_one({"id": horse_id}, {"_id": 0, HORSE_FIELD: 1})
    current = list((horse or {}).get(HORSE_FIELD) or [])
    if user_id not in current:
        return False
    await access_update(db, "horses", {"id": horse_id}, {"$set": {HORSE_FIELD: [u for u in current if u != user_id]}})
    return True


async def grant(db, *, horse: Dict[str, Any], grantor: Dict[str, Any], grantor_kind: str,
                grantee: Optional[Dict[str, Any]], grantee_email: Optional[str], ends_at: Optional[str],
                note: Optional[str], request=None, now: Optional[datetime] = None,
                terms: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    current = now or now_utc()
    doc = new_grant(horse=horse, grantor=grantor, grantor_kind=grantor_kind,
                    grantee_user_id=(grantee or {}).get("id"),
                    grantee_email=grantee_email or (grantee or {}).get("email"),
                    ends_at=ends_at, note=note, now=current, terms=terms, awaiting_agreement=agreement_required())
    staged = await insert_grant_pending(db, COLLECTION, doc)
    if doc["status"] == STATUS_ACTIVE:
        await _add_to_horse(db, horse["id"], doc["grantee_user_id"])
    if staged: await finalize_grant(db, COLLECTION, doc)
    await audit.record(
        action="leasee_grant.created", user=grantor, request=request, barn_id=horse.get("barn_id"),
        resource_type="horse_access_grant", resource_id=doc["id"],
        metadata={"horse_id": horse.get("id"), "grantee_user_id": doc["grantee_user_id"],
                  "grantee_email_domain": (doc["grantee_email"].split("@")[-1] if doc["grantee_email"] else None),
                  "granted_by_role": grantor_kind, "status": doc["status"], "ends_at": ends_at,
                  **({"awaiting_agreement": True} if doc.get("awaiting_agreement") else {}),
                  **_terms_audit(doc["lease_terms"])},
    )
    return doc


def _terms_audit(terms: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """What the audit row keeps of the terms: the shape, not the free text."""
    terms = terms or {}
    return {"lease_terms_recorded": bool(terms), "permitted_uses": list(terms.get("permitted_uses") or []),
            "starts_on": terms.get("starts_on"), "proposed_end_on": terms.get("proposed_end_on"),
            "has_agreement_reference": bool(terms.get("agreement_reference"))}


class TermsConflict(ValueError):
    """The grant changed (status or terms) since the editor read it."""


def check_terms_writable(grant_row: Dict[str, Any], expected_version: Optional[int] = None,
                         now: Optional[datetime] = None) -> None:
    """Terms are recorded only on a pending or current grant, and only over
    the version the editor opened. Raises TermsConflict otherwise."""
    if expected_version is not None and expected_version != (grant_row.get("lease_terms_version") or 0):
        raise TermsConflict("These lease terms changed since you opened them. Reload and try again.")
    if grant_row.get("status") not in (STATUS_PENDING, STATUS_ACTIVE) or \
            effective_status(grant_row, now) not in (STATUS_PENDING, STATUS_ACTIVE):
        raise TermsConflict("Lease terms can be recorded only on a pending or current grant.")


def lessee_view(grant: Dict[str, Any], now: Optional[datetime] = None) -> Dict[str, Any]:
    """The lessee's own view: the terms as they stand now, without earlier or
    cleared versions from the history (FF-07-R002)."""
    out = view(grant, now)
    out["history"] = [{k: v for k, v in h.items() if k not in ("lease_terms", "previous_lease_terms")}
                      for h in (out.get("history") or [])]
    if out.get("agreement"):
        out["agreement"] = {k: v for k, v in out["agreement"].items() if k != "marked_by_user_id"}
    if out.get("lease_terms_v2"):
        out["lease_terms_v2"] = {k: v for k, v in out["lease_terms_v2"].items() if k != "recorded_by_user_id"}
    return out


async def record_terms(db, *, grant_row: Dict[str, Any], actor: Dict[str, Any], terms: Optional[Dict[str, Any]],
                       expected_version: Optional[int] = None, request=None,
                       now: Optional[datetime] = None) -> Dict[str, Any]:
    """FF-07-R002: record (or clear, with None) the lease terms on a pending or
    current grant. Access is untouched: the terms are a record, not a rule.
    Compare-and-set on the status and the terms version, so a stale editor
    never overwrites terms someone recorded meanwhile."""
    current = now or now_utc()
    version = grant_row.get("lease_terms_version") or 0
    check_terms_writable(grant_row, expected_version, current)
    stamped = _stamped_terms(terms, actor.get("id"), current)
    history = list(grant_row.get("history") or []) + [
        _history("terms_recorded", actor.get("id"), current, lease_terms=stamped,
                 previous_lease_terms=grant_row.get("lease_terms"))]
    guard = {"id": grant_row["id"], "status": grant_row.get("status"),
             "lease_terms_version": grant_row.get("lease_terms_version"),
             "lease_terms_v2_version": grant_row.get("lease_terms_v2_version")}
    if not await db[COLLECTION].find_one(guard, {"_id": 0, "id": 1}):
        raise TermsConflict("This grant changed since you opened it. Reload and try again.")
    result = await access_update(db, COLLECTION, guard,
        {"$set": {"lease_terms": stamped, "lease_terms_version": version + 1, "history": history,
                  "updated_at": iso(current)}},
        final_result={"id": grant_row["id"], "status": grant_row.get("status")}
        if not grant_row.get("grantee_user_id") else None,
    )
    if result is not None and not getattr(result, "matched_count", 1):
        raise TermsConflict("This grant changed since you opened it. Reload and try again.")
    await audit.record(
        action="leasee_grant.terms_recorded", user=actor, request=request, barn_id=grant_row.get("barn_id"),
        resource_type="horse_access_grant", resource_id=grant_row["id"],
        metadata={"horse_id": grant_row.get("horse_id"), "grantee_user_id": grant_row.get("grantee_user_id"),
                  "version": version + 1, **_terms_audit(stamped)},
    )
    return await db[COLLECTION].find_one({"id": grant_row["id"]}, {"_id": 0})


async def revoke(db, *, grant_row: Dict[str, Any], actor: Dict[str, Any], reason: str, request=None,
                 now: Optional[datetime] = None, final: bool = True) -> Dict[str, Any]:
    # final=False: one step of a larger command (a custodian removal), so it
    # never carries that command's completion proof.
    current = now or now_utc()
    history = list(grant_row.get("history") or []) + [
        _history("revoked", actor.get("id"), current, reason=reason, previous_status=grant_row.get("status"))]
    await access_update(db, COLLECTION,
        {"id": grant_row["id"]},
        {"$set": {"status": STATUS_REVOKED, "revoked_at": iso(current), "revoked_by_user_id": actor.get("id"),
                  "revoke_reason": reason, "history": history, "updated_at": iso(current)}},
        final_result={"id":grant_row["id"],"status":STATUS_REVOKED} if final and not grant_row.get("grantee_user_id") else None,
    )
    await _remove_from_horse(db, grant_row["horse_id"], grant_row.get("grantee_user_id"))
    await _end_lease_rides(db, grant_row.get("id"), current)
    await audit.record(
        action="leasee_grant.revoked", user=actor, request=request, barn_id=grant_row.get("barn_id"),
        resource_type="horse_access_grant", resource_id=grant_row["id"],
        metadata={"horse_id": grant_row.get("horse_id"), "grantee_user_id": grant_row.get("grantee_user_id"),
                  "reason": reason, "previous_status": grant_row.get("status")},
    )
    return await db[COLLECTION].find_one({"id": grant_row["id"]}, {"_id": 0})


def terms_v2_owner_approved(grant: Dict[str, Any]) -> bool:
    version = grant.get("lease_terms_v2_version") or 0
    return bool(version) and grant.get("lease_terms_v2_owner_approved_version") == version


async def approve_terms_v2(db, *, grant_row: Dict[str, Any], actor: Dict[str, Any], expected_version: Optional[int],
                           agree_show_disclosure: Optional[bool] = None, request=None,
                           now: Optional[datetime] = None) -> Dict[str, Any]:
    """The owner approves the terms as they stand (the caller checks the actor is the owner); the agreement can then
    go out. Compare-and-set on the awaiting state and the version the owner read."""
    current = now or now_utc()
    version = grant_row.get("lease_terms_v2_version") or 0
    if not version or (expected_version is not None and expected_version != version):
        raise TermsConflict("These lease terms changed since you opened them. Reload and try again.")
    if grant_row.get("status") != STATUS_PENDING or not grant_row.get("awaiting_agreement"):
        raise TermsConflict("The lease terms are fixed once its agreement is signed; a change needs a new lease.")
    guard = {"id": grant_row["id"], "status": STATUS_PENDING, "awaiting_agreement": True,
             "lease_terms_v2_version": version, "lease_terms_version": grant_row.get("lease_terms_version")}
    if not await db[COLLECTION].find_one(guard, {"_id": 0, "id": 1}):
        raise TermsConflict("This lease changed since you opened it. Reload and try again.")
    history = list(grant_row.get("history") or []) + [
        _history("lease_terms_v2_approved", actor.get("id"), current, version=version,
                 **({"show_disclosure_agreed": agree_show_disclosure} if agree_show_disclosure is not None else {}))]
    update = {"lease_terms_v2_owner_approved_version": version, "history": history, "updated_at": iso(current)}
    if agree_show_disclosure is True:
        from core import lease_terms
        update["show_disclosure"] = {"agreed_at": iso(current), "agreed_by_user_id": actor.get("id"),
                                     "version": lease_terms.DISCLOSURE_VERSION}
    elif agree_show_disclosure is False:
        update["show_disclosure"] = None
    result = await access_update(db, COLLECTION, guard, {"$set": update})
    if result is not None and not getattr(result, "matched_count", 1):   # changed between the read and the write
        raise TermsConflict("This lease changed since you opened it. Reload and try again.")
    await audit.record(action="leasee_grant.lease_terms_v2_approved", user=actor, request=request,
                       barn_id=grant_row.get("barn_id"), resource_type="horse_access_grant", resource_id=grant_row["id"],
                       metadata={"horse_id": grant_row.get("horse_id"), "version": version,
                                 **({"show_disclosure_agreed": agree_show_disclosure}
                                    if agree_show_disclosure is not None else {})})
    return await db[COLLECTION].find_one({"id": grant_row["id"]}, {"_id": 0})


async def record_terms_v2(db, *, grant_row: Dict[str, Any], actor: Dict[str, Any], terms: Dict[str, Any],
                          expected_version: Optional[int], agree_show_disclosure: Optional[bool] = None,
                          actor_is_owner: bool = False, request=None, now: Optional[datetime] = None) -> Dict[str, Any]:
    """FF-07-R002 slice B: record the lease's own rights and requirements (already cleaned by core/lease_terms) while
    it awaits its agreement; the lessee accepts them by signing it. Compare-and-set on the awaiting state and the
    terms version. ``agree_show_disclosure`` records the owner's agreement that a show organizer receives their name
    and contact (the caller checks the actor is the owner)."""
    from core import lease_terms
    current = now or now_utc()
    version = grant_row.get("lease_terms_v2_version") or 0
    if expected_version is not None and expected_version != version:
        raise TermsConflict("These lease terms changed since you opened them. Reload and try again.")
    if grant_row.get("status") != STATUS_PENDING or not grant_row.get("awaiting_agreement"):
        raise TermsConflict("The lease terms are fixed once its agreement is signed; a change needs a new lease.")
    stamped = {**terms, "recorded_at": iso(current), "recorded_by_user_id": actor.get("id")}
    # An owner's own terms are approved as written; a draft by staff (a trainer brokering the lease, or management)
    # waits for the owner's approval (founder, 3 Nov).
    update = {"lease_terms_v2": stamped, "lease_terms_v2_version": version + 1, "updated_at": iso(current),
              "lease_terms_v2_owner_approved_version": version + 1 if actor_is_owner else None,
              "history": list(grant_row.get("history") or []) + [
                  _history("lease_terms_v2_recorded", actor.get("id"), current, version=version + 1,
                           owner_approved=actor_is_owner)]}
    changes: Dict[str, Any] = {"$set": update}
    if agree_show_disclosure is True:
        update["show_disclosure"] = {"agreed_at": iso(current), "agreed_by_user_id": actor.get("id"),
                                     "version": lease_terms.DISCLOSURE_VERSION}
    elif agree_show_disclosure is False:
        update["show_disclosure"] = None   # the owner withdraws the agreement before signing
    guard = {"id": grant_row["id"], "status": STATUS_PENDING, "awaiting_agreement": True,
             "lease_terms_v2_version": grant_row.get("lease_terms_v2_version"),
             "lease_terms_version": grant_row.get("lease_terms_version")}
    if not await db[COLLECTION].find_one(guard, {"_id": 0, "id": 1}):
        raise TermsConflict("This lease changed since you opened it. Reload and try again.")
    result = await access_update(db, COLLECTION, guard, changes)
    if result is not None and not getattr(result, "matched_count", 1):
        raise TermsConflict("This lease changed since you opened it. Reload and try again.")
    rights, needs = terms.get("rights") or {}, terms.get("requirements") or {}
    await audit.record(
        action="leasee_grant.lease_terms_v2_recorded", user=actor, request=request, barn_id=grant_row.get("barn_id"),
        resource_type="horse_access_grant", resource_id=grant_row["id"],
        metadata={"horse_id": grant_row.get("horse_id"), "version": version + 1,
                  "riding": (rights.get("riding") or {}).get("mode"), "lessons": rights.get("lessons"),
                  "compete_and_haul": rights.get("compete_and_haul"),
                  **({"care_requests": rights["care_requests"]} if "care_requests" in rights else {}),
                  "cost_categories": (needs.get("costs") or {}).get("categories"),
                  "show_disclosure_agreed": bool(agree_show_disclosure)},
    )
    return await db[COLLECTION].find_one({"id": grant_row["id"]}, {"_id": 0})


AGREEMENT_KINDS = ("docusign", "signed_copy")


def agreement_view(agreement: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """What a reader sees of the agreement that started a lease: its kind and when, never a file location."""
    if not agreement:
        return None
    return {k: agreement.get(k) for k in ("kind", "in_effect_at", "document_id", "request_id", "marked_by_user_id",
                                          "lease_terms_v2_version")
            if agreement.get(k) is not None}


async def ensure_lessee_on_horse(db, grant_row: Dict[str, Any]) -> None:
    """Puts a started lease's lessee on the horse; safe to repeat (a retry after an interrupted start heals it)."""
    if grant_row.get("status") == STATUS_ACTIVE and grant_row.get("grantee_user_id"):
        await _add_to_horse(db, grant_row["horse_id"], grant_row["grantee_user_id"])


async def lessee_missing_from_horse(db, grant_row: Dict[str, Any]) -> bool:
    """True exactly when ensure_lessee_on_horse would put someone on a horse that exists: the lease is stored active,
    has a lessee, and its horse does not list them. That is what a start stopped between its two writes leaves
    (FF-30-R006: the signed-copy follow-up asks before it marks a copy done). Reads only."""
    if grant_row.get("status") != STATUS_ACTIVE or not grant_row.get("grantee_user_id"):
        return False
    horse = await db.horses.find_one({"id": grant_row["horse_id"]}, {"_id": 0, HORSE_FIELD: 1})
    return horse is not None and grant_row["grantee_user_id"] not in (horse.get(HORSE_FIELD) or [])


class AgreementConflict(ValueError):
    """The grant is not awaiting an agreement (already started, revoked or ended)."""


async def mark_agreement_in_effect(db, *, grant_row: Dict[str, Any], agreement: Dict[str, Any],
                                   actor: Optional[Dict[str, Any]], request=None,
                                   now: Optional[datetime] = None) -> Dict[str, Any]:
    """FF-07-R002: the lease's agreement is signed. A lease awaiting its agreement starts now if the lessee has an
    account, and otherwise when they join (``activate_pending_grants``). Compare-and-set on the awaiting state, so
    a repeated signal, or one arriving after a revoke, changes nothing; it raises AgreementConflict instead."""
    if agreement.get("kind") not in AGREEMENT_KINDS:
        raise ValueError("unknown agreement kind")
    current = now or now_utc()
    ends = parse_iso(grant_row.get("ends_at"))
    if ends and ends <= current:
        raise AgreementConflict("This lease's end date has passed; grant a new lease instead.")
    grantee = grant_row.get("grantee_user_id")
    starts = bool(grantee)
    record = {**agreement, "in_effect_at": iso(current)}
    history = list(grant_row.get("history") or []) + [
        _history("agreement_in_effect", (actor or {}).get("id"), current, kind=agreement["kind"],
                 status=STATUS_ACTIVE if starts else STATUS_PENDING)]
    # The terms version rides in the guard so a terms write meanwhile is never dropped from the history.
    guard = {"id": grant_row["id"], "status": STATUS_PENDING, "awaiting_agreement": True,
             "lease_terms_version": grant_row.get("lease_terms_version"),
             "lease_terms_v2_version": grant_row.get("lease_terms_v2_version")}
    if grant_row.get("lease_terms_v2"):
        # The lessee accepts by signing, so the agreement must carry exactly the terms the owner approved and that
        # went out with it; anything else (terms changed after sending, never approved) does not start the lease.
        version = grant_row.get("lease_terms_v2_version")
        if not terms_v2_owner_approved(grant_row):
            raise AgreementConflict("The owner has not approved the current lease terms.")
        if "terms_version_sent" in agreement and agreement.get("terms_version_sent") != version:
            raise AgreementConflict("The lease terms changed after this agreement went out; send it again.")
        record["lease_terms_v2_version"] = version
        record.pop("terms_version_sent", None)
    update = {"awaiting_agreement": False, "agreement": record, "history": history, "updated_at": iso(current)}
    if starts:
        update.update(status=STATUS_ACTIVE, activated_at=iso(current))
    guard = {**guard, "grantee_user_id": grantee}
    if not await db[COLLECTION].find_one(guard, {"_id": 0, "id": 1}):
        raise AgreementConflict("This lease is not awaiting its agreement. Reload it.")
    result = await access_update(db, COLLECTION, guard, {"$set": update})
    if result is not None and not getattr(result, "matched_count", 1):  # changed between the read and the write
        raise AgreementConflict("This lease is not awaiting its agreement. Reload it.")
    if starts:
        await _add_to_horse(db, grant_row["horse_id"], grantee)
    await audit.record(
        action="leasee_grant.agreement_in_effect", user=actor, actor_role=None if actor else "system",
        request=request, barn_id=grant_row.get("barn_id"), resource_type="horse_access_grant",
        resource_id=grant_row["id"],
        metadata={"horse_id": grant_row.get("horse_id"), "grantee_user_id": grantee, "kind": agreement["kind"],
                  "started": starts},
    )
    return await db[COLLECTION].find_one({"id": grant_row["id"]}, {"_id": 0})


async def activate_pending_grants(db, user: Dict[str, Any], *, now: Optional[datetime] = None,
                                  via_invite: bool = False) -> int:
    """Called when an account verifies its email, joins a barn or accepts a barn invite: every pending grant addressed
    to this email, on a horse in this user's barn, becomes active. Returns the number activated. An account whose email
    isn't verified gets nothing yet (``config.inbox_proven``); ``via_invite``: accepting an emailed invite proves it."""
    from core.config import inbox_proven
    email = (user.get("email") or "").strip().lower()
    if not email or not is_lessee_role(user):
        return 0
    if not via_invite and not inbox_proven(user):
        return 0
    current = now or now_utc()
    rows = await db[COLLECTION].find(
        {"grant_type": GRANT_TYPE, "status": STATUS_PENDING, "grantee_email": email,
         "barn_id": user.get("barn_id")}, {"_id": 0},
    ).to_list(200)
    activated = 0
    for row in rows:
        if row.get("awaiting_agreement"):
            # FF-07-R002: the account names the lessee; the lease still starts only with its signed agreement.
            await access_update(db, COLLECTION, {"id": row["id"], "status": STATUS_PENDING, "grantee_user_id": None},
                                {"$set": {"grantee_user_id": user.get("id"), "updated_at": iso(current)}})
            continue
        history = list(row.get("history") or []) + [_history("activated", user.get("id"), current, via="account")]
        await access_update(db, COLLECTION,
            {"id": row["id"]},
            {"$set": {"status": STATUS_ACTIVE, "grantee_user_id": user.get("id"), "activated_at": iso(current),
                      "history": history, "updated_at": iso(current)}},
        )
        await _add_to_horse(db, row["horse_id"], user["id"])
        await audit.record(
            action="leasee_grant.activated", actor_role="system", barn_id=row.get("barn_id"),
            resource_type="horse_access_grant", resource_id=row["id"],
            metadata={"horse_id": row.get("horse_id"), "grantee_user_id": user.get("id")},
        )
        activated += 1
    return activated


async def _end_lease_rides(db, lease_id: Optional[str], now: datetime) -> None:
    """FF-07-R002: the lease's planned rides still to come, and its open show requests and approvals, end with it.
    Never fails the revoke or the expiry it follows: an error is logged, and a later pass (each step is safe to
    repeat) finishes the job."""
    import logging
    try:
        from core import planned_rides
        await planned_rides.end_lease_rides(db, lease_id=lease_id, now=now)
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).warning("ending the planned rides of lease %s failed", lease_id, exc_info=True)
    try:
        from core import show_approvals
        await show_approvals.end_lease_approvals(db, lease_id=lease_id, now=now)
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).warning("ending the show approvals of lease %s failed", lease_id, exc_info=True)


async def run_expiry_pass(db, *, barn_id: Optional[str] = None, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Make expiry durable: active grants past ``ends_at`` become expired and
    leave the horse. Reads already treat them as expired."""
    current = now or now_utc()
    query: Dict[str, Any] = {"grant_type": GRANT_TYPE, "status": STATUS_ACTIVE, "ends_at": {"$ne": None}}
    if barn_id:
        query["barn_id"] = barn_id
    rows = await db[COLLECTION].find(query, {"_id": 0}).to_list(10_000)
    expired = 0
    for row in rows:
        if effective_status(row, current) != STATUS_EXPIRED:
            continue
        history = list(row.get("history") or []) + [_history("expired", None, current, ends_at=row.get("ends_at"))]
        await access_update(db, COLLECTION,
            {"id": row["id"]}, {"$set": {"status": STATUS_EXPIRED, "history": history, "updated_at": iso(current)}})
        await _remove_from_horse(db, row["horse_id"], row.get("grantee_user_id"))
        await _end_lease_rides(db, row.get("id"), current)
        await audit.record(
            action="leasee_grant.expired", actor_role="system", barn_id=row.get("barn_id"),
            resource_type="horse_access_grant", resource_id=row["id"],
            metadata={"horse_id": row.get("horse_id"), "grantee_user_id": row.get("grantee_user_id"),
                      "ends_at": row.get("ends_at")},
        )
        expired += 1
    return {"scanned": len(rows), "expired": expired}


async def leased_horse_ids(db, user: Dict[str, Any], now: Optional[datetime] = None) -> List[str]:
    """FF-07-R004: the horses this user reads as a lessee right now. The lease
    itself decides, not only ``lessee_user_ids`` on the horse, which keeps an
    expired lease until the expiry pass runs: an active, unexpired lease
    issued in the horse's current barn, a lessee role, and the horse still
    listing the user (a revoke removes them at once)."""
    uid = user.get("id")
    if not uid or not is_lessee_role(user):
        return []
    # Most accounts lease nothing: only a horse that lists them sends us to the leases. Every such horse and lease is
    # read (#1888 item 4: one past any count is still theirs), before any caller's limit.
    horses = await db.horses.find({HORSE_FIELD: uid}, {"_id": 0, "id": 1, "barn_id": 1}).to_list(None)
    if not horses:
        return []
    # The same account rule as is_active_lessee: a suspended or ended account reads nothing.
    from core.account_memberships import PRINCIPAL_STATUS_PROJECTION, principal_is_current
    if not principal_is_current(await db.users.find_one({"id": uid}, PRINCIPAL_STATUS_PROJECTION)):
        return []
    issued = {(row.get("horse_id"), row.get("barn_id")) for row in await active_grants_for_user(db, user, now)}
    return sorted(h["id"] for h in horses if (h.get("id"), h.get("barn_id")) in issued)


def lessee_ids_clause(horse_ids: List[str]) -> Dict[str, Any]:
    """The clause the owner-safe horse queries add to their ``$or`` lists in
    place of matching ``lessee_user_ids`` (FF-07-R004)."""
    return {"id": {"$in": list(horse_ids)}}


async def active_lessee_ids(db, horse: Dict[str, Any], now: Optional[datetime] = None, *,
                            as_of: Optional[datetime] = None) -> List[str]:
    """The lessees of this horse right now, by the same rule as
    ``leased_horse_ids`` (FF-07-R004): the grantor-side list shows no lapsed lease.

    With ``as_of`` (FF-11-R005, an owner update's publication time, read a moment after it), a lease is judged at that
    time: one that began after it did not make them a lessee then, and one that ends after it did. A lease begins at its
    activation (``activated_at``) or, held for a new owner's review, again when that owner keeps it
    (``kept_by_new_owner_at``, core/transfer_grant_review.confirm): the later of the two counts. One with no activation
    date was activated before dates were written, and is not shown to be later."""
    rows = await db[COLLECTION].find(
        {"horse_id": horse.get("id"), "barn_id": horse.get("barn_id"), "grant_type": GRANT_TYPE,
         "status": STATUS_ACTIVE},
        {"_id": 0, "grantee_user_id": 1, "status": 1, "ends_at": 1, "activated_at": 1,
         "kept_by_new_owner_at": 1}).to_list(200)
    current = as_of if as_of is not None else (now or now_utc())
    listed = set(horse.get(HORSE_FIELD) or [])

    def began_later(row: Dict[str, Any]) -> bool:
        if as_of is None:
            return False
        began = (parse_iso(row.get(field)) for field in ("activated_at", "kept_by_new_owner_at"))
        return any(at is not None and at > as_of for at in began)

    ids = {r["grantee_user_id"] for r in rows
           if r.get("grantee_user_id") in listed and effective_status(r, current) == STATUS_ACTIVE
           and not began_later(r)}
    if not ids:
        return []
    # The same account rule as is_active_lessee: a lessee role on a current account.
    from core.account_memberships import PRINCIPAL_STATUS_PROJECTION, principal_is_current
    people = await db.users.find({"id": {"$in": sorted(ids)}}, {**PRINCIPAL_STATUS_PROJECTION, "role": 1}).to_list(len(ids))
    return sorted(p["id"] for p in people if is_lessee_role(p) and principal_is_current(p))


async def awaiting_grants_for_user(db, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    """FF-07-R002: leases addressed to this person that wait for their signed agreement."""
    return await db[COLLECTION].find(
        {"grant_type": GRANT_TYPE, "grantee_user_id": user.get("id"), "status": STATUS_PENDING,
         "awaiting_agreement": True}, {"_id": 0}).to_list(200)


async def active_grants_for_user(db, user: Dict[str, Any], now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    rows = await db[COLLECTION].find(
        {"grant_type": GRANT_TYPE, "grantee_user_id": user.get("id"), "status": STATUS_ACTIVE}, {"_id": 0},
    ).to_list(None)   # every active lease (#1888 item 4)
    current = now or now_utc()
    return [row for row in rows if effective_status(row, current) == STATUS_ACTIVE]
