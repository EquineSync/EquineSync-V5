"""Riders with no age on file, and recording one (founder C47 readiness, 3 Nov 2026).

A rider account the recipient rules classify as unknown age is treated as a
possible minor (FF-04-R008): messages to it go through a guardian or are held,
and with C47 in effect it reads only messages that name it. The rider is asked
at sign-in (``POST /me/birthdate``); this lets the people who know the age
record it too:

- barn management and trainers (``rider_access.RIDER_MANAGE_ROLES``, judged by
  the role they hold in the barn now) for the barn's rider accounts;
- a guardian with an active link, for that student.

The age is written where the classifier reads it
(core.minor_communication._student_for_user): the linked student profile, else
the linked rider row, else the account. Only a missing age is filled; a recorded
one is never replaced here (the rider record's own editor corrects it). A rider
row is left to its own route (``PUT /riders/{id}/age``), which keeps that
record's editor proof and its paying-account rule; the list names that route.

An under-13 age: refused on a profile while IDENTITY_FEATURES does not name
under_13_guardian_profiles (founder, 6 Sep 2026). With it on (founder, 9 Nov
2026) it is written by the same people, as a date or as the "under 13" band.
A profile with a login may take it too (founder answer 13, 9 Nov 2026): the
login stays guardian-only until a guardian is linked, then it is locked
(core.guardian_managed_login). The age is copied to the linked accounts that
hold none, so every reader classifies the child the same way.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException

from core.minor_safety import (GUARDIAN_LINK_ACTIVE, GUARDIAN_LINK_COLLECTION, MINOR_STATUS_UNDER_13, MINOR_STATUS_UNKNOWN,
                               AGE_BASIS_BIRTHDATE, AGE_BASIS_FIELD, STUDENT_PROFILE_COLLECTION, minor_status_for_student,
                               minor_status_from_birthdate, normalize_minor_status, under_13_guardian_profiles_enabled)

KIND_ACCOUNT = "account"
KIND_STUDENT_PROFILE = "student_profile"
KIND_RIDER = "rider"
ALREADY_RECORDED = "An age is already on file for this rider. Correct it from the rider's record."
NO_UNDER_13_PROFILE = "EquineSync does not keep profiles for riders under 13. Ask the barn to review this rider's profile."
UNDER_13_BAND = MINOR_STATUS_UNDER_13
_ENDED = {"deleted", "disabled", "suspended"}


def _missing(row: Optional[Dict[str, Any]]) -> bool:
    """No age the classifier reads: no birthdate, and no status or "unknown" (a profile's or account's ``age`` is
    not read; only a rider row's is, and rider rows are left to their own route)."""
    status = str((row or {}).get("minor_status") or "").strip().lower()
    return not (row or {}).get("birthdate") and status in ("", MINOR_STATUS_UNKNOWN)


def _band_only(row: Optional[Dict[str, Any]]) -> bool:
    """A profile recorded as a band with no date: "under 13" (IDENTITY_FEATURES=under_13_guardian_profiles), or any
    band (IDENTITY_FEATURES=birthdate_required, founder 9 Nov 2026: every new login carries a date, and a child's own
    login takes its profile's). A date may still be added to it, so a band can be made exact by the guardian or the
    barn, and the rider then ages with that date."""
    if (row or {}).get("birthdate"):
        return False
    status = normalize_minor_status((row or {}).get("minor_status"))
    if under_13_guardian_profiles_enabled() and status == MINOR_STATUS_UNDER_13:
        return True
    from core import signup_birthdate
    return signup_birthdate.enabled() and status != MINOR_STATUS_UNKNOWN


async def _target(db, user_row: Dict[str, Any]) -> Tuple[str, str]:
    """Where this account's age belongs: (kind, id). Records are looked up in the order _student_for_user finds
    them: the profile the account links, a profile naming it, then a rider row, a live one first: an ended row says
    nothing where a live one names the account (rider_access.is_live_record), so an age written there would not be
    read. Which of them is stricter there does not move where a missing age is written."""
    from core.minor_communication import _RIDER_USER_FIELDS, _STUDENT_USER_FIELDS
    from core.rider_access import is_live_record
    uid = str(user_row.get("id") or "")
    if user_row.get("student_profile_id"):
        if await db[STUDENT_PROFILE_COLLECTION].find_one({"id": str(user_row["student_profile_id"])}, {"_id": 0, "id": 1}):
            return KIND_STUDENT_PROFILE, str(user_row["student_profile_id"])
    for field in _STUDENT_USER_FIELDS:
        row = await db[STUDENT_PROFILE_COLLECTION].find_one({field: uid}, {"_id": 0, "id": 1})
        if row:
            return KIND_STUDENT_PROFILE, str(row["id"])
    found = []
    for field in _RIDER_USER_FIELDS:
        found += await db.riders.find({field: uid}, {"_id": 0, "id": 1, "barn_id": 1, "student_profile_id": 1,
                                                     "deleted_at": 1, "archived_at": 1, "status": 1}).to_list(20)
    row = next((row for row in found if is_live_record(row)), found[0] if found else None)
    if row:
        if not row.get("student_profile_id"):
            return KIND_RIDER, str(row["id"])
        # _student_from_rider_row reads a linked profile only in the rider row's own barn, and otherwise
        # stands in an unknown-age student whatever the row says; the account's own age then decides.
        if await db[STUDENT_PROFILE_COLLECTION].find_one(
                {"id": str(row["student_profile_id"]), "barn_id": row.get("barn_id") or user_row.get("barn_id")},
                {"_id": 0, "id": 1}):
            return KIND_STUDENT_PROFILE, str(row["student_profile_id"])
    return KIND_ACCOUNT, uid


async def _also_fill_unknown_accounts(db, profile: Dict[str, Any], birthdate: Optional[str], status: str, *,
                                      replacing_band: Optional[str] = None) -> int:
    """An account that says "unknown" itself is stricter than any profile (_stricter), so an account linked to this
    profile that holds that and no date gets the same age, or the profile's new age would never be read. Only the age
    is copied (founder answer 13, lead 9 Nov 2026), with the basis that lets an under 13 from a date age at 13.

    ``replacing_band``: a date is making this profile's band exact. An account that took that band from it earlier
    (the same band, no date) takes the date too, or it would keep the band and stay under 13 for good.
    Returns how many accounts took it, for the audit row."""
    from core.minor_communication import _STUDENT_USER_FIELDS
    linked = {str(profile.get(field)) for field in _STUDENT_USER_FIELDS if profile.get(field)}
    held = [MINOR_STATUS_UNKNOWN, *([replacing_band] if replacing_band and birthdate else [])]
    query = {"$or": [{"student_profile_id": profile["id"]}, *([{"id": {"$in": sorted(linked)}}] if linked else [])],
             "minor_status": {"$in": held}, "birthdate": {"$in": [None, ""]}}
    update: Dict[str, Any] = {"birthdate": birthdate, "minor_status": status}
    if status == MINOR_STATUS_UNDER_13 and birthdate:
        update[AGE_BASIS_FIELD] = AGE_BASIS_BIRTHDATE
    result = await db.users.update_many(query, {"$set": update})
    return int(getattr(result, "modified_count", 0) or 0)


async def profile_logins(db, profile: Dict[str, Any]) -> List[str]:
    """The accounts whose age this profile speaks for (the fields _also_fill_unknown_accounts writes and
    hlc_notices.an_age_was_recorded tells), that exist. Founder, 9 Nov 2026: an under-13 child has no login of
    their own, so an under-13 age goes only on a profile with none."""
    from core.minor_communication import _RIDER_USER_FIELDS, _STUDENT_USER_FIELDS
    ids = {str(profile.get(field)) for field in _STUDENT_USER_FIELDS if profile.get(field)}
    for rider in await db.riders.find({"student_profile_id": profile["id"]}, {"_id": 0}).to_list(20):
        ids.update(str(rider.get(field)) for field in _RIDER_USER_FIELDS if rider.get(field))
    query = {"$or": [{"student_profile_id": profile["id"]}, *([{"id": {"$in": sorted(ids)}}] if ids else [])]}
    return sorted({str(row["id"]) for row in await db.users.find(query, {"_id": 0, "id": 1}).to_list(20)})


async def _under_13_refusal(db, profile: Dict[str, Any]) -> Optional[str]:
    """Why an under-13 age cannot go on this profile, or None when it can."""
    if not under_13_guardian_profiles_enabled():
        return NO_UNDER_13_PROFILE                # founder, 6 Sep 2026: no profile for a rider under 13
    # Founder answer 13 (9 Nov 2026): an existing login whose age is under 13 stays a login, guardian-only until a
    # guardian is linked and then locked (core.guardian_managed_login), so a profile with a login may take it too.
    return None


async def _barn_rider_ids(db, barn_id: str) -> List[str]:
    ids = set()
    async for row in db.users.find({"role": "rider", "barn_id": barn_id},
                                   {"_id": 0, "id": 1, "account_status": 1, "deleted_at": 1}):
        if not row.get("deleted_at") and str(row.get("account_status") or "active").lower() not in _ENDED:
            ids.add(str(row["id"]))
    async for row in db.account_memberships.find({"role": "rider", "barn_id": barn_id, "membership_status": "active"},
                                                 {"_id": 0, "user_id": 1}):
        if row.get("user_id"):
            ids.add(str(row["user_id"]))
    return sorted(ids)


async def _is_barn_rider(db, barn_id: str, user_id: str) -> bool:
    return user_id in await _barn_rider_ids(db, barn_id)


async def _manages_riders(db, barn_id: Optional[str], user: Dict[str, Any]) -> bool:
    from core import rider_access
    from core.minor_sender_policy import role_here
    return (await role_here(db, barn_id, user)) in rider_access.RIDER_MANAGE_ROLES


async def _guardian_profile_ids(db, user_id: str) -> List[str]:
    rows = await db[GUARDIAN_LINK_COLLECTION].find(
        {"guardian_user_id": user_id, "status": GUARDIAN_LINK_ACTIVE}, {"_id": 0, "student_profile_id": 1}).to_list(100)
    return sorted({str(r["student_profile_id"]) for r in rows if r.get("student_profile_id")})


async def ages_to_record(db, barn_id: Optional[str], user: Dict[str, Any]) -> Dict[str, Any]:
    """What this viewer is asked to record: the barn's rider accounts with no age (management and trainers),
    and the students they are guardian of with no age. Names only, no dates."""
    from core.minor_communication import resolve_minor_recipients
    items: List[Dict[str, Any]] = []
    seen = set()
    manages: Dict[str, bool] = {}

    async def can_save(kind: str, target_id: str) -> bool:
        if kind != KIND_STUDENT_PROFILE:
            return True
        profile = await db[STUDENT_PROFILE_COLLECTION].find_one({"id": target_id}, {"_id": 0, "barn_id": 1}) or {}
        home = str(profile.get("barn_id") or "")
        if home not in manages:
            manages[home] = await _manages_riders(db, home, user)
        return manages[home]                     # a profile kept by another barn is that barn's to complete

    if barn_id and await _manages_riders(db, barn_id, user):
        from core import student_reach
        # A person withheld from a student isn't listed that student here (core/student_reach.py); the guardian list
        # below is unchanged.
        withheld = await student_reach.withheld_from(db, user_id=user.get("id"), unread=student_reach.RIDER_UNREAD)
        rider_ids = await _barn_rider_ids(db, barn_id)
        for start in range(0, len(rider_ids), 100):
            for item in await resolve_minor_recipients(db, barn_id=barn_id, user_ids=rider_ids[start:start + 100]):
                if str(item.get("minor_status") or "") != MINOR_STATUS_UNKNOWN:
                    continue
                row = await db.users.find_one({"id": item["user_id"]}, {"_id": 0})
                if not row:
                    continue
                kind, target_id = await _target(db, row)
                if withheld.names(account_ids=[row["id"]], profile_id=target_id if kind == KIND_STUDENT_PROFILE else None,
                                  rider_id=target_id if kind == KIND_RIDER else None):
                    continue
                if (kind, target_id) in seen or not await can_save(kind, target_id):
                    continue
                seen.add((kind, target_id))
                items.append({"kind": kind, "target_id": target_id, "user_id": row["id"],
                              "name": row.get("full_name") or "Rider", "relation": "rider",
                              "has_guardian": bool(item.get("guardian_user_ids"))})
        if under_13_guardian_profiles_enabled():
            # The barn's profiles with no login and no age (a child's profile, which may now be under 13) are not
            # reached through a rider account above, so they are listed here; absent while the switch is off.
            for profile in await db[STUDENT_PROFILE_COLLECTION].find(
                    {"barn_id": barn_id, "birthdate": {"$in": [None, ""]}, "status": {"$ne": "archived"}},
                    {"_id": 0}).to_list(500):
                profile_id = str(profile.get("id") or "")
                if (not profile_id or withheld.names(profile_id=profile_id) or (KIND_STUDENT_PROFILE, profile_id) in seen
                        or not _missing(profile)
                        or minor_status_for_student(profile) != MINOR_STATUS_UNKNOWN or await profile_logins(db, profile)):
                    continue
                seen.add((KIND_STUDENT_PROFILE, profile_id))
                guardian = await db[GUARDIAN_LINK_COLLECTION].find_one(
                    {"student_profile_id": profile_id, "status": GUARDIAN_LINK_ACTIVE}, {"_id": 0, "id": 1})
                items.append({"kind": KIND_STUDENT_PROFILE, "target_id": profile_id, "user_id": None,
                              "name": profile.get("display_name") or profile.get("full_name") or "Rider",
                              "relation": "rider", "has_guardian": bool(guardian)})
    for profile_id in await _guardian_profile_ids(db, str(user.get("id") or "")):
        profile = await db[STUDENT_PROFILE_COLLECTION].find_one({"id": profile_id}, {"_id": 0})
        band_only = _band_only(profile)          # the guardian is asked for the date a band left out
        if not profile or (not band_only and (minor_status_for_student(profile) != MINOR_STATUS_UNKNOWN
                                              or not _missing(profile))):
            continue
        if (KIND_STUDENT_PROFILE, profile_id) in seen:
            continue
        seen.add((KIND_STUDENT_PROFILE, profile_id))
        items.append({"kind": KIND_STUDENT_PROFILE, "target_id": profile_id, "user_id": None,
                      "name": profile.get("display_name") or profile.get("full_name") or "Your rider",
                      "relation": "guardian", "has_guardian": True,
                      **({"under_13_without_date": True}
                         if band_only and normalize_minor_status(profile.get("minor_status")) == MINOR_STATUS_UNDER_13
                         else {})})
    if under_13_guardian_profiles_enabled():
        # Whether "under 13" may be recorded on each profile item (no login of its own); absent while the switch
        # is off, so the list reads as before.
        for item in items:
            if item["kind"] == KIND_STUDENT_PROFILE:
                profile = await db[STUDENT_PROFILE_COLLECTION].find_one({"id": item["target_id"]}, {"_id": 0})
                item["can_record_under_13"] = (bool(profile) and not _band_only(profile)   # a band is never re-banded
                                               and await _under_13_refusal(db, profile) is None)
    items.sort(key=lambda i: (i["relation"] != "guardian", str(i["name"]).lower()))
    return {"items": items}


async def record_age(db, barn_id: Optional[str], user: Dict[str, Any], *, kind: str, target_id: str,
                     birthdate: Optional[str] = None, band: Optional[str] = None) -> Dict[str, Any]:
    """Fill a missing age on a student profile or a rider account. Returns what was written, for the audit row.

    ``band`` is ``"under_13"`` with no date (IDENTITY_FEATURES=under_13_guardian_profiles; founder, 9 Nov 2026: a
    trainer may record a client as under 13): a student profile only, by the same people as a date."""
    from core.student_reach import RIDER_UNREAD, withheld_from   # the staff path's fence
    accounts_filled = 0
    if band is not None:
        if not under_13_guardian_profiles_enabled():
            raise HTTPException(404, "Not found")
        if band != UNDER_13_BAND or kind != KIND_STUDENT_PROFILE:
            raise HTTPException(422, "Only a rider's profile can be recorded as under 13 without a date of birth")
        status, birthdate = MINOR_STATUS_UNDER_13, None
    else:
        status = minor_status_from_birthdate(birthdate)
    if status == MINOR_STATUS_UNKNOWN:
        raise HTTPException(422, "Enter a valid date of birth")
    if kind == KIND_STUDENT_PROFILE:
        profile = await db[STUDENT_PROFILE_COLLECTION].find_one({"id": target_id}, {"_id": 0})
        if not profile:
            raise HTTPException(404, "Rider not found")
        guardian = target_id in await _guardian_profile_ids(db, str(user.get("id") or ""))
        if not guardian and (not await _manages_riders(db, profile.get("barn_id"), user) or (await withheld_from(
                db, user_id=user.get("id"), unread=RIDER_UNREAD)).names(profile_id=target_id)):
            raise HTTPException(404, "Rider not found")   # a withheld student's, for staff, as one that isn't there
        band_only = _band_only(profile)
        if not (_missing(profile) or (band_only and birthdate)):
            raise HTTPException(409, ALREADY_RECORDED)  # a band may be made exact by a date, never replaced by a band
        recorded_band = normalize_minor_status(profile.get("minor_status"))
        if band_only and recorded_band != MINOR_STATUS_UNDER_13 and normalize_minor_status(status) != recorded_band:
            # IDENTITY_FEATURES=birthdate_required: a 13 to 17 or adult band is made exact only by a date in that band,
            # so a date never moves a minor to adult (that is the adulthood transition, or a platform correction).
            raise HTTPException(422, "This date doesn't match the age on this rider's record. Ask the barn to check it.")
        if status == MINOR_STATUS_UNDER_13:
            # Switch off (founder, 6 Sep 2026): no profile is kept for a rider under 13 (POST /student-profiles
            # refuses one), so the profile stays unknown age, which is guardian-only, the same as under 13.
            # Switch on (founder, 9 Nov 2026): a guardian, management or a trainer records it on a profile with no
            # login of its own; it is guardian-only everywhere, so recording it before a guardian is linked sends
            # nothing to anyone (lead, 9 Nov).
            refusal = await _under_13_refusal(db, profile)
            if refusal:
                raise HTTPException(422, refusal)
        query = {"id": target_id, "birthdate": {"$in": [None, ""]}, "minor_status": {"$in": [None, "", MINOR_STATUS_UNKNOWN]}}
        update = {"birthdate": birthdate, "minor_status": status}
        if band_only:                                                  # only ever true with a switch on
            query["minor_status"] = profile.get("minor_status")       # exactly the band that was read
        if under_13_guardian_profiles_enabled() and status == MINOR_STATUS_UNDER_13 and birthdate:
            update[AGE_BASIS_FIELD] = AGE_BASIS_BIRTHDATE              # ages to 13 to 17 with the date
        result = await db[STUDENT_PROFILE_COLLECTION].update_one(query, {"$set": update})
        if result.matched_count != 1 and status == MINOR_STATUS_UNDER_13 and under_13_guardian_profiles_enabled():
            current = await db[STUDENT_PROFILE_COLLECTION].find_one({"id": target_id}, {"_id": 0}) or profile
            refusal = await _under_13_refusal(db, current)
            if refusal:
                raise HTTPException(422, refusal)
        if result.matched_count == 1:
            # Founder answer 13: an under 13 may now sit on a profile with a login, so its accounts take it too.
            replacing = profile.get("minor_status") if band_only else None
            accounts_filled = await _also_fill_unknown_accounts(db, profile, birthdate, status, replacing_band=replacing)
        source = "guardian_entry" if guardian else "barn_staff_entry"
    elif kind == KIND_ACCOUNT:
        if (not barn_id or not await _manages_riders(db, barn_id, user) or not await _is_barn_rider(db, barn_id, target_id)
                or (await withheld_from(db, user_id=user.get("id"), unread=RIDER_UNREAD)).names(account_ids=[target_id])):
            raise HTTPException(404, "Rider not found")
        row = await db.users.find_one({"id": target_id}, {"_id": 0})
        if not row or await _target(db, row) != (KIND_ACCOUNT, target_id):
            raise HTTPException(409, ALREADY_RECORDED)   # a barn record speaks for this rider's age
        if not _missing(row):
            raise HTTPException(409, ALREADY_RECORDED)
        result = await db.users.update_one(
            {"id": target_id, "birthdate": {"$in": [None, ""]}, "minor_status": {"$in": [None, "", MINOR_STATUS_UNKNOWN]}},
            {"$set": {"birthdate": birthdate, "minor_status": status}})
        source = "barn_staff_entry"
    else:
        raise HTTPException(422, "Record a rider record's age from the rider's record")
    if result.matched_count != 1:
        raise HTTPException(409, ALREADY_RECORDED)
    from core import hlc_notices
    await hlc_notices.an_age_was_recorded(db, user_ids=[target_id] if kind == KIND_ACCOUNT else [],
                                          student_profile=profile if kind == KIND_STUDENT_PROFILE else None)
    return {"kind": kind, "target_id": target_id, "minor_status": status, "source": source,
            # Switch off: the same result (and audit row) as main.
            **({"accounts_filled": accounts_filled}
               if kind == KIND_STUDENT_PROFILE and accounts_filled and under_13_guardian_profiles_enabled() else {})}
