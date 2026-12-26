"""Care instructions that come with a recommended purchase (FF-11-R003; Facilities B7).

Founder decision B7-4 (final, 28 Oct 2026): a trainer's or staff member's
recommendation for a supplement, medication or specialized feed carries its
care instructions when it is sent; once the owner confirms the purchase they
show as pending. A supplement or specialized feed takes effect when the owner
or staff confirm delivery. A medication instruction takes effect only when
barn management or the care lead confirms it, so nothing is given on the
owner's word alone.

Facilities owns the recommendation, the purchase and the delivery records and
calls Care once per event; Care owns the instruction and where it stands:

    record_recommendation  -> drafted          (written by barn staff)
    mark_purchased         -> pending_delivery (the owner's side)
    confirm_delivery       -> active           (owner's side or barn staff; supplement or feed)
                           -> active           (barn management or the care lead; medication)
                              reported, still pending (anyone else; medication)
    confirm_medication     -> active           (barn management or the care lead; medication)
    withdraw               -> withdrawn        (owner's side or barn staff)

Each call is idempotent per (Facilities recommendation id, event): a retry
returns the same record, and an event out of order is refused so Facilities
can replay its events in order. "Active" means the instruction is in effect
in the horse's care plan; nothing here schedules tasks, writes a ration or a
dose. Facilities never writes Care's collections; the medication
confirmation is Care's, through its own route.

The owner's side is the horse's owner (directly or through a linked owner
record), or a verified guardian of a minor who owns it, or of an adult owner
whose guardian link was kept past 18 (guardian access doesn't end at 18: the
owner, 21 Dec 2026; the lead on #1672, 7907057020); riders and lessees are
not, and a minor does not act for themself (they may read their own horse's
instructions). Barn management or the care lead includes a
trainer, so a trainer who owns a horse may confirm its medication (founder,
29 Oct 2026).

Off unless ``CARE_ITEM_INSTRUCTIONS_ENABLED`` is true for the environment;
every call then records nothing and answers {"care": "off"}.
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional, Set, Tuple

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

ENV = "CARE_ITEM_INSTRUCTIONS_ENABLED"
COLLECTION = "care_item_instructions"
KINDS = ("supplement", "medication", "specialized_feed")
DRAFTED, PENDING, ACTIVE, WITHDRAWN = "drafted", "pending_delivery", "active", "withdrawn"
MEDICATION_HOLD = "medication_awaits_lead_confirmation"
_OFF = {"instruction": None, "replayed": False, "care": "off"}


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    value = (env if env is not None else os.environ).get(ENV) or ""
    return value.strip().lower() in ("1", "true", "yes", "on")


def _text(value: Optional[str], limit: int, field: str, *, required: bool = True) -> Optional[str]:
    value = (value or "").strip() if isinstance(value, str) or value is None else None
    if value is None:
        raise HTTPException(422, f"{field} must be text")
    if not value:
        if required:
            raise HTTPException(422, f"{field} must not be blank")
        return None
    if len(value) > limit:
        raise HTTPException(422, f"{field} must be at most {limit} characters")
    return value


def _key(barn_id: str, recommendation_id: str) -> str:
    raw = json.dumps(["care_item_instruction", barn_id, recommendation_id])
    return "cii_" + hashlib.sha256(raw.encode()).hexdigest()[:32]


def _now(now: Optional[datetime]) -> str:
    return (now or datetime.now(timezone.utc)).isoformat()


def _actor(user: Dict[str, Any]) -> Dict[str, Any]:
    return {"user_id": user.get("id"), "name": user.get("full_name") or user.get("email"), "role": user.get("role")}


def view(row: Dict[str, Any]) -> Dict[str, Any]:
    """What owners and staff see: the item, its instructions and where it stands."""
    keep = ("id", "horse_id", "kind", "item_name", "instructions", "frequency", "amount", "state",
            "held_reason", "recommended_at", "purchased_at", "delivery_reported_at", "delivered_at",
            "active_since", "withdrawn_at")
    return {k: row.get(k) for k in keep}


OWNER_SIDE_OWNER, OWNER_SIDE_RECORD, OWNER_SIDE_GUARDIAN = "owner", "record", "guardian"


async def owner_side_basis(db, user: Dict[str, Any], horse: Dict[str, Any], barn_id: str, *,
                           guardian_scope: Optional[str] = None) -> Optional[str]:
    """Why this person is on the horse's owner side, or None, in this order: their own authority before acting for
    someone else (Providers, 2 Nov 2026), so a record person who is also a minor co-owner's guardian is "record".

    "owner": named on the horse as its owner. "guardian": a verified guardian of a minor who owns it, or of an adult
    owner whose link was kept past 18 (_minor_owners), through a guardian link that still stands
    (core.minor_safety.guardian_link_stands: active, not expired, suspended, disputed or restricted, carrying authority,
    barn-proven). A guardian named on the horse record alone is not
    enough (founder B7-5), and any link that is not fully valid fails closed, for reads and acts alike (lead, 1 Nov
    2026). With ``guardian_scope`` (an acting caller's minor_safety authority scope) the link must grant it.
    "record": a person on an owner record the horse names, in whichever barn it was written; on a minor's record
    only the record's own people, never a payer or account linked to it."""
    from core import leasee_grants as owners
    uid = user.get("id")
    if not uid:
        return None
    if owners.is_owner_of(user, horse):
        return OWNER_SIDE_OWNER
    guarded, minor_records, person_of = await _minor_owners(db, horse, barn_id)
    named = {horse.get("owner_id"), horse.get("primary_owner_id"), *(horse.get("secondary_owner_ids") or [])}
    named.discard(None)
    # The owner records this horse names that link this user, in whichever barn they were made: a horse
    # that moved keeps its owner records where they were written (horse moves do not re-home them).
    linked = {uid} | {r.get("id") for r in await db.owners.find(
        {"id": {"$in": sorted(n for n in named if isinstance(n, str) and n)},
         "$or": [{"user_id": uid}, {"owner_user_id": uid}, {"account_user_id": uid}, {"linked_user_id": uid},
                 {"user_ids": uid}]}, {"_id": 0, "id": 1}).to_list(50)}
    # A minor's owner record speaks for the horse only for the people on it
    # (the minor reads; _require_owner_side keeps them from acting) and through
    # the minor's verified guardians (above), never a payer or account linked to it.
    allowed = {n for n in named if n and (n not in minor_records or uid in person_of.get(n, set()))}
    if linked & allowed:
        return OWNER_SIDE_RECORD
    # A minor owner's guardians are those the message path resolves (an active guardian link, a current account,
    # not withheld); never an account or paying link (founder B7-5, as core/provider_dormancy.py). Each must also
    # hold a link that still stands.
    if await _guardian_among(db, uid, await _wards_who_count(db, guarded, barn_id), guardian_scope):
        return OWNER_SIDE_GUARDIAN
    return None


async def _wards_who_count(db, guarded: List[Dict[str, Any]], barn_id: str, *, known_only: bool = False) -> List[Dict[str, Any]]:
    """The wards a guardian link counts for. The list holds a rider of unknown age too, who may be an adult answering for
    their own horse: ``known_only`` leaves them out, as HLC_FEATURES=known_minor_guardians does for every caller. Each
    age record is read on its own: one that says "unknown" never hides another that says minor. An adult whose link was
    kept (``adult_ward``) has an age on file, so always counts."""
    from core import hlc_features
    if not known_only and not hlc_features.known_minors_only():
        return guarded
    from core.leasee_grants import _known_minor
    return [m for m in guarded if m.get("adult_ward") or await _known_minor(db, m.get("user_id"), barn_id)]


async def guardian_wards_on_horse(db, user: Dict[str, Any], horse: Dict[str, Any], barn_id: str, *,
                                  guardian_scope: Optional[str] = None) -> List[str]:
    """The ids of this horse's minor owners whom this person answers for as a verified guardian, by owner_side_basis's
    guardian rule (each ward that counts, through this person's own link that still stands, granting
    ``guardian_scope`` when given). For a caller that acts for one ward at a time (#1597's clause approvals). Minors
    only: a clause is a contract term, which an adult rider agrees for themselves (agreements after 18 are out of the
    turning-18 work: the lead on #1672, 7907057020)."""
    uid = user.get("id")
    if not uid:
        return []
    guarded, _, _ = await _minor_owners(db, horse, barn_id, adults=False)
    return [m["user_id"] for m in await _wards_who_count(db, guarded, barn_id)
            if uid in (m.get("guardian_user_ids") or []) and await guardian_stands_for_minor(db, uid, m, guardian_scope)]


async def _guardian_among(db, uid: str, guarded: List[Dict[str, Any]], scope: Optional[str]) -> bool:
    for minor in guarded:
        if uid in (minor.get("guardian_user_ids") or []) and await guardian_stands_for_minor(db, uid, minor, scope):
            return True
    return False


async def guardian_of_minor_owner(db, user: Dict[str, Any], horse: Dict[str, Any], barn_id: str, *,
                                  guardian_scope: Optional[str] = None, known_only: bool = False,
                                  adults: bool = True) -> bool:
    """A verified guardian of a minor who owns the horse, or of an adult owner whose link was kept past 18, through a
    guardian link that stands, whatever else this person is (a parent who also co-owns the horse is still the minor's
    guardian). Being named on the horse record (guardian_user_id / guardian_user_ids) is never enough (founder B7-5;
    lead, 1 Nov 2026). ``known_only``: see _wards_who_count. ``adults=False`` is a minor's guardian only."""
    uid = user.get("id")
    if not uid:
        return False
    guarded, _records, _people = await _minor_owners(db, horse, barn_id, adults=adults)
    return await _guardian_among(db, uid, await _wards_who_count(db, guarded, barn_id, known_only=known_only), guardian_scope)


async def guarded_minor_owner_ids(db, user: Dict[str, Any], horse: Dict[str, Any], barn_id: str, *,
                                  guardian_scope: Optional[str] = None, known_only: bool = False) -> List[str]:
    """The user ids of the horse's minor owners (named on it directly or through an owner record) this person is a
    verified guardian of, by the same rule as guardian_of_minor_owner. Their own ids only, never the record's: who is
    behind a record now is not who was behind it when an update was published (FF-11-R005)."""
    uid = user.get("id")
    if not uid:
        return []
    guarded, _records, _person_of = await _minor_owners(db, horse, barn_id)
    wards = set()
    for minor in await _wards_who_count(db, guarded, barn_id, known_only=known_only):
        if minor.get("user_id") and uid in (minor.get("guardian_user_ids") or []) \
                and await guardian_stands_for_minor(db, uid, minor, guardian_scope):
            wards.add(minor["user_id"])
    return sorted(wards)


async def guardian_horse_ids(db, user: Dict[str, Any], barn_id: str, *, known_only: bool = False) -> List[str]:
    """The barn's horses this person is a verified guardian for (guardian_of_minor_owner): owned, directly or
    through an owner record (in any barn), by a minor this person holds an active guardian link to. The minor is
    found as the message path finds them: any user field on the student profile (issue-login writes
    linked_user_id), a user account carrying the profile's id, or a rider row carrying it
    (minor_communication's rider fields)."""
    return [h["id"] for h in await _ward_horses(db, user, barn_id)
            if await guardian_of_minor_owner(db, user, h, barn_id, known_only=known_only)]


async def _ward_horses(db, user: Dict[str, Any], barn_id: str) -> List[Dict[str, Any]]:
    """The barn's horses owned by someone this person holds an active guardian link to, as candidates."""
    from core import leasee_grants as owners
    if not user.get("id") or not barn_id:
        return []
    minors = await guardian_ward_ids(db, user)
    if not minors:
        return []
    names = sorted(minors)
    records = [r.get("id") for r in await db.owners.find(
        {"$or": [{f: {"$in": names}} for f in ("user_id", "owner_user_id", "linked_user_id", "user_ids")]},
        {"_id": 0, "id": 1}).to_list(1000) if r.get("id")]
    named = names + records
    fields = list(owners.OWNER_FIELDS) + list(owners.OWNER_LIST_FIELDS)
    return await db.horses.find({"barn_id": barn_id, "$or": [{f: {"$in": named}} for f in fields]},
                                {"_id": 0}).sort("id", 1).to_list(1000)


async def wards_waiting_on_an_age(db, user: Dict[str, Any], barn_id: str) -> List[Dict[str, Any]]:
    """The wards whose horses this guardian would reach if an age were on file, so that a page can say why they don't.
    Names only, never the horse: this ward may be an adult. Empty with the switch off, as nothing is held back then."""
    from core import hlc_features, missing_ages, minor_safety
    from core.leasee_grants import _known_minor
    from core.rider_access import is_live_record
    if not hlc_features.known_minors_only():
        return []
    waiting: Dict[str, Dict[str, Any]] = {}
    for horse in await _ward_horses(db, user, barn_id):
        if await owner_side_basis(db, user, horse, barn_id):
            continue                                # a co-owner has this horse in front of them already
        guarded, _records, _people = await _minor_owners(db, horse, barn_id)
        for ward in guarded:
            student_id = ward.get("student_profile_id")
            if student_id in waiting or user.get("id") not in (ward.get("guardian_user_ids") or []):
                continue
            if await _known_minor(db, ward.get("user_id"), barn_id) \
                    or not await guardian_stands_for_minor(db, user.get("id"), ward):
                continue
            profile = await db[minor_safety.STUDENT_PROFILE_COLLECTION].find_one({"id": student_id}, {"_id": 0}) or {}
            if not is_live_record(profile):
                continue                            # an ended record says nothing, and a date saved on it wouldn't either
            waiting[student_id] = {"kind": missing_ages.KIND_STUDENT_PROFILE, "target_id": student_id, "relation": "guardian",
                                   "name": profile.get("display_name") or profile.get("full_name") or "Your rider",
                                   "can_add": missing_ages._missing(profile)}
    return sorted(waiting.values(), key=lambda item: str(item["name"]).lower())


async def guardian_ward_ids(db, user: Dict[str, Any]) -> Set[str]:
    """The accounts this person holds an active guardian link to, as candidates: a caller still checks the link stands."""
    from core import minor_safety
    from core.minor_communication import _RIDER_USER_FIELDS, _STUDENT_USER_FIELDS
    uid = user.get("id")
    if not uid:
        return set()
    links = await db[minor_safety.GUARDIAN_LINK_COLLECTION].find(
        {"guardian_user_id": uid, "status": "active"}, {"_id": 0, "student_profile_id": 1}).to_list(500)
    student_ids = sorted({l.get("student_profile_id") for l in links if l.get("student_profile_id")})
    if not student_ids:
        return set()
    minors: Set[str] = set()
    for profile in await db[minor_safety.STUDENT_PROFILE_COLLECTION].find(
            {"id": {"$in": student_ids}}, {"_id": 0}).to_list(500):
        minors |= {profile.get(f) for f in _STUDENT_USER_FIELDS if isinstance(profile.get(f), str) and profile.get(f)}
    minors |= {u.get("id") for u in await db.users.find(
        {"student_profile_id": {"$in": student_ids}}, {"_id": 0, "id": 1}).to_list(500) if u.get("id")}
    riders = getattr(db, "riders", None)   # as minor_communication reads it: some test databases have none
    if riders is not None:
        for rider in await riders.find({"student_profile_id": {"$in": student_ids}}, {"_id": 0}).to_list(500):
            minors |= {rider.get(f) for f in _RIDER_USER_FIELDS if isinstance(rider.get(f), str) and rider.get(f)}
    return minors


async def speaks_for_horse(db, user: Dict[str, Any], horse: Dict[str, Any], barn_id: str) -> bool:
    """The horse's owner (by user id or a linked owner record), or a verified guardian of a minor who owns it
    through a link that still stands (owner_side_basis)."""
    return await owner_side_basis(db, user, horse, barn_id) is not None


async def guardian_stands_for_minor(db, uid: str, minor: Dict[str, Any], scope: Optional[str] = None) -> bool:
    """This guardian's own link to the minor's student profile, checked in full (not status alone). ``minor`` is an
    item of core.minor_communication.resolve_minor_recipients (its ``student_profile_id``). Also read by
    core/provider_dormancy.py, whose deciders take guardians from the same list."""
    from core import minor_safety
    student_id = minor.get("student_profile_id")
    if not student_id:
        return False
    student = await db[minor_safety.STUDENT_PROFILE_COLLECTION].find_one({"id": student_id}, {"_id": 0})
    if not student:
        return False
    links = await db[minor_safety.GUARDIAN_LINK_COLLECTION].find(
        {"student_profile_id": student_id, "guardian_user_id": uid}, {"_id": 0}).to_list(_LINK_ROWS_CAP + 1)
    # Fail closed per guardian and student (lead, 1 Nov 2026, from HLC's review): a live row that is suspended,
    # disputed, restricted or in a status not known here outweighs any clean duplicate, so a clean row cannot carry a
    # guardian past it. More rows than can be read is refused rather than judged on some of them. A row that has
    # lapsed (revoked, expired) or is still pending does not block a later valid link, whatever markers it kept.
    if len(links) > _LINK_ROWS_CAP or any(_link_blocks(link) for link in links):
        return False
    return any(minor_safety.guardian_link_stands(link, student=student, required_scope=scope) for link in links)


_LINK_ROWS_CAP = 50


_LAPSED_OR_PENDING = {"revoked", "expired", "pending"}
_KNOWN_LINK_STATUSES = _LAPSED_OR_PENDING | {"active"}


def _link_blocks(link: Dict[str, Any]) -> bool:
    """A guardian link row that refuses the pair: suspended, disputed or restricted (by status or marker), or in a
    status not known here. Only a row whose status is revoked, expired or pending has lapsed and never blocks: staff
    may revoke a disputed link and link the guardian again, and the old row keeps its markers. A suspension or
    dispute is a safety signal about the guardian, so it blocks even once the row's expiry date has passed (lead,
    2 Nov 2026); a clean row past its date blocks nothing (guardian_link_stands refuses that row itself)."""
    from core import minor_safety
    status = str(link.get("status") or "").strip().lower()
    if status in _LAPSED_OR_PENDING:
        return False
    if status not in _KNOWN_LINK_STATUSES:
        return True
    try:
        restricted = bool(minor_safety._clean_scope_set(link.get("restricted_scopes"))
                          or minor_safety._clean_id_list(link.get("restricted_workflows")))
    except (TypeError, ValueError, AttributeError):
        restricted = True
    return bool(link.get("suspended_at")) or bool(link.get("suspended")) or bool(link.get("disputed")) or restricted


async def _minor_owners(db, horse: Dict[str, Any], barn_id: str, *, adults: bool = True
                        ) -> Tuple[List[Dict[str, Any]], Set[str], Dict[str, Set[str]]]:
    """The horse's current minor owners, each with their verified guardians,
    the ids of the owner records whose own person is a minor, and each owner
    record's own people. With ``adults`` (the default) the wards also hold each
    adult owner who has a guardian link (minor_communication.resolve_adult_wards,
    marked ``adult_ward``): guardian access doesn't end at 18 (the owner, 21 Dec
    2026; the lead on #1672, 7907057020). Their owner records stay their own:
    only a minor's are in the second set. An owner
    named by an owner record (``owners``, wherever the record was written: a
    horse that moved keeps its records in the barn they were made in) is that
    record's own person; an account link on the record is not the owner
    (founder B7-5)."""
    from core import leasee_grants as owners
    from core.account_memberships import without_terminated_principals
    from core.minor_communication import resolve_minor_recipients
    # Every owner field is read one way, as core/ownership_period reads it: a list names its ids, one id stored alone is
    # that owner, and anything that is not an id names nobody.
    named = {i for f in (*owners.OWNER_FIELDS, *owners.OWNER_LIST_FIELDS) for value in [horse.get(f)]
             for i in (value if isinstance(value, list) else [value]) if isinstance(i, str) and i}
    if not named:
        return [], set(), {}
    people = set(named)
    person_of: Dict[str, Set[str]] = {}
    for rec in await db.owners.find({"id": {"$in": sorted(named)}},
                                    {"_id": 0, "id": 1, "user_id": 1, "owner_user_id": 1, "linked_user_id": 1,
                                     "user_ids": 1}).to_list(50):
        own = {v for v in (rec.get("user_id"), rec.get("owner_user_id"), rec.get("linked_user_id"),
                           *(rec.get("user_ids") or [])) if isinstance(v, str) and v}
        person_of[rec.get("id")] = own
        people.update(own)
    minors = await resolve_minor_recipients(db, barn_id=barn_id, user_ids=sorted(people))
    minor_ids = {m.get("user_id") for m in minors}
    minor_records = {rid for rid, own in person_of.items() if own & minor_ids}
    wards = list(minors)
    if adults:
        from core.minor_communication import resolve_adult_wards
        wards += await resolve_adult_wards(db, barn_id=barn_id, user_ids=sorted(people - minor_ids))
    # An ended account has no say.
    current = set(await without_terminated_principals(db, sorted({w.get("user_id") for w in wards})))
    return [w for w in wards if w.get("user_id") in current], minor_records, person_of


async def stopped_as_a_minor(db, user: Dict[str, Any], barn_id: str) -> bool:
    """A minor's own account doesn't act for a horse: their guardian does. The message path's list holds someone of unknown
    age too. With the switch on the rule is the one for owner writes (leasee_grants.known_minor), or a person with no age
    at all, whose guardian link no longer counts, would have nobody to act for them."""
    from core import hlc_features
    from core.minor_communication import resolve_minor_recipients
    if hlc_features.known_minors_only():
        from core.leasee_grants import known_minor
        return await known_minor(db, user.get("id"), barn_id)
    return bool(await resolve_minor_recipients(db, barn_id=barn_id, user_ids=[user.get("id")]))


async def _require_owner_side(db, user, horse, barn_id) -> None:
    if not await speaks_for_horse(db, user, horse, barn_id):
        raise HTTPException(403, "Only the horse's owner or guardian can do this")
    if await stopped_as_a_minor(db, user, barn_id):
        raise HTTPException(403, "A minor's purchase is answered by their guardian")


async def _owner_side_or_staff(db, user, horse, barn_id) -> None:
    from core import barn_scope
    if barn_scope.is_barn_staff(user) and user.get("barn_id") == barn_id:
        return
    await _require_owner_side(db, user, horse, barn_id)


async def _horse(db, barn_id: str, horse_id: str) -> Dict[str, Any]:
    horse = await db.horses.find_one({"id": horse_id, "barn_id": barn_id}, {"_id": 0})
    if not horse:
        raise HTTPException(404, "Horse not found")
    return horse


async def _row(db, barn_id: str, recommendation_id: str) -> Dict[str, Any]:
    row = await db[COLLECTION].find_one({"_id": _key(barn_id, recommendation_id)})
    if row is None:
        raise HTTPException(409, {"code": "care_instruction_not_recommended",
                                  "message": "Record the recommendation first."})
    return row


async def record_recommendation(db, *, barn_id: str, recommender: Dict[str, Any], facilities_recommendation_id: str,
                                horse_id: str, kind: str, item_name: str, instructions: str,
                                frequency: Optional[str] = None, amount: Optional[str] = None,
                                now: Optional[datetime] = None) -> Dict[str, Any]:
    """A trainer or staff member's recommendation, with its care instructions."""
    if not enabled():
        return dict(_OFF)
    from core import barn_scope
    if not barn_scope.is_barn_staff(recommender) or recommender.get("barn_id") != barn_id:
        raise HTTPException(403, "Barn staff recommend care")
    if kind not in KINDS:
        raise HTTPException(422, f"kind must be one of: {', '.join(KINDS)}")
    rec_id = _text(facilities_recommendation_id, 128, "facilities_recommendation_id")
    content = {"horse_id": horse_id, "kind": kind, "item_name": _text(item_name, 120, "item_name"),
               "instructions": _text(instructions, 2000, "instructions"),
               "frequency": _text(frequency, 120, "frequency", required=False),
               "amount": _text(amount, 120, "amount", required=False)}
    fingerprint = hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()
    key = _key(barn_id, rec_id)
    existing = await db[COLLECTION].find_one({"_id": key})
    if existing is not None:
        if existing.get("fingerprint") != fingerprint:
            raise HTTPException(409, {"code": "care_instruction_recommendation_reused",
                                      "message": "That recommendation id was already used for different care."})
        return {"instruction": view(existing), "replayed": True}
    await _horse(db, barn_id, horse_id)
    stamp = _now(now)
    row = {"_id": key, "id": key, "barn_id": barn_id, **content, "state": DRAFTED, "held_reason": None,
           "fingerprint": fingerprint, "source": {"system": "facilities", "recommendation_id": rec_id},
           "recommended_by": _actor(recommender), "recommended_at": stamp, "purchased_at": None,
           "delivered_at": None, "active_since": None, "withdrawn_at": None, "revision": 0,
           "history": [{"event": "recommended", "at": stamp, "by": _actor(recommender)}]}
    try:
        await db[COLLECTION].insert_one(dict(row))
    except DuplicateKeyError:  # the same event raced in; answer as its replay
        return await record_recommendation(db, barn_id=barn_id, recommender=recommender,
                                           facilities_recommendation_id=rec_id, horse_id=horse_id, kind=kind,
                                           item_name=item_name, instructions=instructions, frequency=frequency,
                                           amount=amount, now=now)
    return {"instruction": view(row), "replayed": False}


class _Lost(Exception):
    """Another event changed the record between our read and our write."""


async def _move(db, row: Dict[str, Any], *, event: str, from_states: tuple, to_state: str, user, stamp: str,
                extra: Dict[str, Any]) -> Dict[str, Any]:
    """One event, compare-and-set on the revision the caller read. The caller
    judged the state on that same revision, so the state filter is a backstop."""
    entry = {"event": event, "at": stamp, "by": _actor(user)}
    revision = int(row.get("revision") or 0)
    moved = await db[COLLECTION].update_one(
        {"_id": row["_id"], "state": {"$in": list(from_states)}, "revision": revision},
        {"$set": {"state": to_state, **extra, "revision": revision + 1,
                  "history": [*(row.get("history") or []), entry]}})
    if not moved.matched_count:
        raise _Lost()
    fresh = await db[COLLECTION].find_one({"_id": row["_id"]})
    return {"instruction": view(fresh), "replayed": False}


async def _retrying(step):
    """Re-judge an event against the fresh record after a lost race."""
    for _ in range(3):
        try:
            return await step()
        except _Lost:
            continue
    raise HTTPException(409, {"code": "care_instruction_busy",
                              "message": "This care instruction is changing; try again."})


async def _settle_replay(row: Dict[str, Any], event: str) -> Dict[str, Any]:
    """An event already applied is a replay; anything else is out of order."""
    if any(h.get("event") == event for h in row.get("history") or []):
        return {"instruction": view(row), "replayed": True}
    raise HTTPException(409, {"code": "care_instruction_out_of_order",
                              "message": f"This care instruction is {row.get('state')}."})


async def mark_purchased(db, *, barn_id: str, actor: Dict[str, Any], facilities_recommendation_id: str,
                         now: Optional[datetime] = None) -> Dict[str, Any]:
    if not enabled():
        return dict(_OFF)

    async def step():
        row = await _row(db, barn_id, facilities_recommendation_id)
        await _require_owner_side(db, actor, await _horse(db, barn_id, row["horse_id"]), barn_id)
        if row["state"] != DRAFTED:
            return await _settle_replay(row, "purchased")
        stamp = _now(now)
        return await _move(db, row, event="purchased", from_states=(DRAFTED,), to_state=PENDING, user=actor,
                           stamp=stamp, extra={"purchased_at": stamp})
    return await _retrying(step)


def _is_lead_here(actor: Dict[str, Any], barn_id: str) -> bool:
    from core import barn_scope
    return barn_scope.is_barn_lead(actor) and actor.get("barn_id") == barn_id


async def _lead_confirms_medication(db, row, actor, now) -> Dict[str, Any]:
    """Barn management or the care lead confirms a medication is here: it takes effect."""
    stamp = _now(now)
    return await _move(db, row, event="delivered", from_states=(PENDING,), to_state=ACTIVE, user=actor,
                       stamp=stamp, extra={"delivered_at": stamp, "active_since": stamp, "held_reason": None,
                                           "confirmed_by": _actor(actor)})


async def confirm_delivery(db, *, barn_id: str, actor: Dict[str, Any], facilities_recommendation_id: str,
                           now: Optional[datetime] = None) -> Dict[str, Any]:
    """Delivery confirmed. A supplement or feed takes effect; a medication only
    when barn management or the care lead is the one confirming (B7-4: nothing
    is given on the owner's word alone). Anyone else's report on a medication
    is recorded and it stays pending."""
    if not enabled():
        return dict(_OFF)

    async def step():
        row = await _row(db, barn_id, facilities_recommendation_id)
        await _owner_side_or_staff(db, actor, await _horse(db, barn_id, row["horse_id"]), barn_id)
        if row["kind"] != "medication":
            if row["state"] != PENDING:
                return await _settle_replay(row, "delivered")
            stamp = _now(now)
            return await _move(db, row, event="delivered", from_states=(PENDING,), to_state=ACTIVE, user=actor,
                               stamp=stamp, extra={"delivered_at": stamp, "active_since": stamp})
        if row["state"] == ACTIVE:  # a lead already confirmed it: any later delivery report is a replay
            return await _settle_replay(row, "delivered")
        if row["state"] != PENDING:
            return await _settle_replay(row, "delivery_reported")
        if _is_lead_here(actor, barn_id):
            return await _lead_confirms_medication(db, row, actor, now)
        if row.get("delivery_reported_at"):
            return await _settle_replay(row, "delivery_reported")
        stamp = _now(now)
        return await _move(db, row, event="delivery_reported", from_states=(PENDING,), to_state=PENDING,
                           user=actor, stamp=stamp, extra={"delivery_reported_at": stamp,
                                                           "held_reason": MEDICATION_HOLD})
    return await _retrying(step)


async def confirm_medication(db, *, barn_id: str, actor: Dict[str, Any], instruction_id: str,
                             now: Optional[datetime] = None) -> Dict[str, Any]:
    """Barn management or the care lead confirms a purchased medication has arrived (Care's route)."""
    if not enabled():
        return dict(_OFF)
    if not _is_lead_here(actor, barn_id):
        raise HTTPException(403, "Barn management or the care lead confirms a medication")

    async def step():
        row = await db[COLLECTION].find_one({"_id": instruction_id, "barn_id": barn_id})
        if row is None:
            raise HTTPException(404, "Care instruction not found")
        if row["kind"] != "medication":
            raise HTTPException(422, "Only a medication instruction needs this confirmation")
        if row["state"] != PENDING:
            return await _settle_replay(row, "delivered")
        return await _lead_confirms_medication(db, row, actor, now)
    return await _retrying(step)


async def withdraw(db, *, barn_id: str, actor: Dict[str, Any], facilities_recommendation_id: str, reason: str,
                   now: Optional[datetime] = None) -> Dict[str, Any]:
    """A recommendation not needed, before it takes effect (owner side or staff)."""
    if not enabled():
        return dict(_OFF)
    reason = _text(reason, 500, "reason")

    async def step():
        row = await _row(db, barn_id, facilities_recommendation_id)
        await _owner_side_or_staff(db, actor, await _horse(db, barn_id, row["horse_id"]), barn_id)
        if row["state"] in (ACTIVE, WITHDRAWN):
            return await _settle_replay(row, "withdrawn")
        stamp = _now(now)
        return await _move(db, row, event="withdrawn", from_states=(DRAFTED, PENDING), to_state=WITHDRAWN,
                           user=actor, stamp=stamp, extra={"withdrawn_at": stamp, "withdraw_reason": reason})
    return await _retrying(step)


async def for_horse(db, *, barn_id: str, horse_id: str) -> List[Dict[str, Any]]:
    rows = await db[COLLECTION].find({"barn_id": barn_id, "horse_id": horse_id, "state": {"$ne": WITHDRAWN}},
                                     {"_id": 0}).sort("recommended_at", -1).to_list(200)
    return [view(r) for r in rows]
