"""A person withheld from a student can't reach that student's records in any role (core.safeguarding).

The withholding is read across all of the student's profiles, reached through their logins and rider rows as
core.adulthood._withheld_for reaches them (from a profile, only its current rows; from a login, every row naming it),
whatever the person's guardian link says now, and covers that student only.
A route that finds someone out of reach answers them as it answers anyone asking for a record that isn't there.

``withheld_from`` is the same rule turned around, for a staff route's lists and loaders: every profile, login and rider
row of every student one person is withheld from. Each profile and login in it is one ``out_of_reach`` says yes to, so
the two never disagree. The fence is worked out where a staff branch reads, from the signed-in person's id; it is never
put on the user dict or the request. Family and guardian branches don't read it."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, Iterable, List, Optional

from fastapi import HTTPException
from pymongo.errors import PyMongoError

from core.minor_safety import STUDENT_PROFILE_COLLECTION
from core.rider_billing import UNREADABLE as RIDER_UNREAD   # a rider route's words for a fence it can't read

logger = logging.getLogger(__name__)

# For a document, as core/horse_documents.py says it. A route that needs other words passes them.
UNREAD = "This document cannot be opened just now. Try again shortly."


async def out_of_reach(db, user_id: Any, *, profile_id: Optional[str] = None, account_id: Optional[str] = None,
                       unread: str = UNREAD) -> bool:
    """Whether this person is withheld from the student named by a profile, an account, or both. A call that names no
    person or no student raises: it never passes as "within reach". When it can't be read, everyone is refused alike
    (503), in the caller's own ``unread`` words, so the answer never tells one person apart."""
    if not user_id or not (profile_id or account_id):
        raise ValueError("out_of_reach needs the person, and the student's profile or account")
    try:
        return str(user_id) in await _withheld(db, profile_id, account_id)
    except PyMongoError as error:
        logger.warning("who can reach a student's records wasn't read (%s)", type(error).__name__)
        raise HTTPException(503, unread)


async def _withheld(db, profile_id: Optional[str], account_id: Optional[str]) -> set:
    from core import birthdate_corrections
    named = [str(profile_id)] if profile_id else []
    named += await _profiles(db, str(account_id)) if account_id else []
    logins: set = set()
    for profile in named:   # an account's own profiles are read as one named outright
        logins |= await _logins(db, profile)
    reached = {*named}
    for login in sorted(logins):
        reached.update(await _profiles(db, login))
    return {str(g) for g in await birthdate_corrections.withheld_guardians(db, sorted(reached))}


async def _profiles(db, account_id: str) -> List[str]:
    """The profiles linked to this login, one its own record names included."""
    from core.birthdate_corrections import linked_profile_ids
    row = await db.users.find_one({"id": account_id}, {"_id": 0, "id": 1, "student_profile_id": 1})
    return await linked_profile_ids(db, row or {"id": account_id})


async def _logins(db, profile_id: str) -> set:
    """Every account that is this student: those the profile names, those that carry its id, and those its current rider
    rows name."""
    from core.minor_communication import _RIDER_USER_FIELDS, _STUDENT_USER_FIELDS
    from core.rider_access import is_live_record
    profile = await db[STUDENT_PROFILE_COLLECTION].find_one({"id": profile_id}, {"_id": 0}) or {}
    found = {str(profile[field]) for field in _STUDENT_USER_FIELDS if profile.get(field)}
    found |= {str(row["id"]) for row in await db.users.find({"student_profile_id": profile_id},
                                                            {"_id": 0, "id": 1}).to_list(10)}
    for row in await db.riders.find({"student_profile_id": profile_id, "barn_id": profile.get("barn_id")},
                                    {"_id": 0}).to_list(50):
        if is_live_record(row):   # its own id is the row's, not a login's
            found |= {str(row[field]) for field in _RIDER_USER_FIELDS if field != "id" and row.get(field)}
    return found


async def request_withheld(db, user: Dict[str, Any], doc: Optional[Dict[str, Any]], *, unread: str = UNREAD) -> bool:
    """Whether a document request's student (its subject profile or subject account) is withheld from this person, as
    ``out_of_reach`` answers for the two, read from the person's fence (one read for nearly everyone). A request that
    names no student withholds nobody."""
    profile_id, account_id = (doc or {}).get("subject_student_profile_id"), (doc or {}).get("subject_user_id")
    if not (profile_id or account_id):
        return False
    fence = await withheld_from(db, user_id=(user or {}).get("id"), unread=unread)
    return fence.names(profile_id=profile_id, account_ids=[account_id])


# ---- The fence: the same rule, from the person's side ----

@dataclass(frozen=True)
class Fence:
    """Every profile, login and rider row of the students one person is withheld from. Empty for nearly everyone."""
    profile_ids: FrozenSet[str] = frozenset()
    account_ids: FrozenSet[str] = frozenset()
    rider_ids: FrozenSet[str] = frozenset()

    def __bool__(self) -> bool:
        return bool(self.profile_ids or self.account_ids or self.rider_ids)

    def names(self, *, profile_id: Any = None, account_ids: Iterable[Any] = (), rider_id: Any = None) -> bool:
        """Whether a record naming this profile, these logins or this rider row is one of the fenced students'."""
        return (bool(profile_id) and str(profile_id) in self.profile_ids
                or bool(rider_id) and str(rider_id) in self.rider_ids
                or any(a and str(a) in self.account_ids for a in account_ids))

    def holds_rider(self, rider: Optional[Dict[str, Any]]) -> bool:
        """Whether this rider row is a fenced student's, by its id, its profile or a login it names."""
        from core.minor_communication import _RIDER_USER_FIELDS
        row = rider or {}
        return self.names(profile_id=row.get("student_profile_id"), rider_id=row.get("id"),
                          account_ids=[row.get(field) for field in _RIDER_USER_FIELDS])


async def withheld_from(db, *, user_id: Any, unread: str) -> Fence:
    """The fence for this person. A call that names no person raises. When it can't be read, every caller is refused
    alike (503) in the route's own ``unread`` words: never an empty fence."""
    if not user_id:
        raise ValueError("withheld_from needs the person")
    try:
        return await _fence(db, str(user_id), unread)
    except PyMongoError as error:
        logger.warning("who a person is withheld from wasn't read (%s)", type(error).__name__)
        raise HTTPException(503, unread)


async def _fence(db, user_id: str, unread: str) -> Fence:
    from core.minor_communication import _RIDER_USER_FIELDS
    from core.safeguarding import REPORTS_COLLECTION
    # Every row naming this person in about_user_id, whatever its state: a superset of the rows that withhold them.
    # No cap: a row left off would leave a student open.
    rows = await db[REPORTS_COLLECTION].find({"about_user_id": user_id}, {"_id": 0, "student_profile_id": 1}).to_list(None)
    named = sorted({str(r["student_profile_id"]) for r in rows if r.get("student_profile_id")})
    if not named:
        return Fence()
    candidates = set(named)
    for profile in named:
        for login in sorted(await _could_be(db, profile)):
            candidates.update(await _profiles(db, login))
    profiles = {p for p in sorted(candidates) if await out_of_reach(db, user_id, profile_id=p, unread=unread)}
    logins: set = set()
    for profile in sorted(profiles):
        logins |= await _could_be(db, profile)
    accounts = {a for a in sorted(logins) if await out_of_reach(db, user_id, account_id=a, unread=unread)}
    if not (profiles or accounts):
        return Fence()
    match: List[Dict[str, Any]] = [{"student_profile_id": {"$in": sorted(profiles)}}] if profiles else []
    match += [{field: {"$in": sorted(accounts)}} for field in _RIDER_USER_FIELDS] if accounts else []
    riders = {str(r["id"]) for r in await db.riders.find({"$or": match}, {"_id": 0, "id": 1}).to_list(None) if r.get("id")}
    return Fence(frozenset(profiles), frozenset(accounts), frozenset(riders))


async def _could_be(db, profile_id: str) -> set:
    """Every login that could be this profile's student: a superset of the logins whose profiles (``_profiles``) hold
    it. The profile's own fields, the accounts carrying its id, and the logins every rider row naming it names, ended
    rows and other barns' too. Each one is then put to ``out_of_reach``."""
    from core.minor_communication import _RIDER_USER_FIELDS, _STUDENT_USER_FIELDS
    profile = await db[STUDENT_PROFILE_COLLECTION].find_one({"id": profile_id}, {"_id": 0}) or {}
    found = {str(profile[field]) for field in _STUDENT_USER_FIELDS if profile.get(field)}
    found |= {str(row["id"]) for row in await db.users.find({"student_profile_id": profile_id},
                                                            {"_id": 0, "id": 1}).to_list(None) if row.get("id")}
    for row in await db.riders.find({"student_profile_id": profile_id}, {"_id": 0}).to_list(None):
        found |= {str(row[field]) for field in _RIDER_USER_FIELDS if row.get(field)}
    return found


def _narrowed(query: Dict[str, Any], clause: Dict[str, Any]) -> Dict[str, Any]:
    if not clause:
        return query
    return {**query, "$and": [*query.get("$and", []), clause]}   # a new query: the caller's is left as it was


def riders_clause(fence: Fence) -> Dict[str, Any]:
    """The ``riders`` clause that leaves out the fenced students' rows. Empty when nothing is fenced."""
    return {"id": {"$nin": sorted(fence.rider_ids)}} if fence.rider_ids else {}


def profiles_clause(fence: Fence) -> Dict[str, Any]:
    """The ``student_profiles`` clause that leaves out the fenced students' profiles. Empty when nothing is fenced."""
    return {"id": {"$nin": sorted(fence.profile_ids)}} if fence.profile_ids else {}


def subject_clause(fence: Fence, *, rider_field: Optional[str] = "rider_id",
                   profile_field: Optional[str] = "student_profile_id",
                   account_fields: Iterable[str] = ()) -> Dict[str, Any]:
    """For a collection whose rows name a student: leave out the rows naming a fenced rider row, profile or login. Each
    field gets its own ``$nin``, so a row without the field, or with a list of ids in it, is read as Mongo reads it."""
    out: List[Dict[str, Any]] = []
    if rider_field and fence.rider_ids:
        out.append({rider_field: {"$nin": sorted(fence.rider_ids)}})
    if profile_field and fence.profile_ids:
        out.append({profile_field: {"$nin": sorted(fence.profile_ids)}})
    out += [{field: {"$nin": sorted(fence.account_ids)}} for field in account_fields] if fence.account_ids else []
    return {"$and": out} if out else {}


def fenced(query: Dict[str, Any], clause: Dict[str, Any]) -> Dict[str, Any]:
    """``query`` with ``clause`` beside whatever it already holds (its own ``$or`` or ``id`` survive)."""
    return _narrowed(dict(query), clause)


async def riders_read(db, user: Dict[str, Any], query: Dict[str, Any], *, unread: str) -> Dict[str, Any]:
    """A staff branch's ``riders`` query with the fence for the signed-in person beside it."""
    return fenced(query, riders_clause(await withheld_from(db, user_id=(user or {}).get("id"), unread=unread)))


async def profiles_read(db, user: Dict[str, Any], query: Dict[str, Any], *, unread: str) -> Dict[str, Any]:
    """A staff branch's ``student_profiles`` query with the fence for the signed-in person beside it."""
    return fenced(query, profiles_clause(await withheld_from(db, user_id=(user or {}).get("id"), unread=unread)))


async def refuse_rider(db, user: Dict[str, Any], rider: Optional[Dict[str, Any]], *, missing: Any,
                       unread: str, status: int = 404) -> Optional[Dict[str, Any]]:
    """A staff loader's rider row, or the route's own not-found answer when it is a fenced student's (as for a row that
    isn't there). A row that's already missing gets the same answer."""
    if not rider or (await withheld_from(db, user_id=(user or {}).get("id"), unread=unread)).holds_rider(rider):
        raise HTTPException(status, missing)
    return rider


async def refuse_profile(db, user: Dict[str, Any], profile: Optional[Dict[str, Any]], *, missing: Any,
                         unread: str, status: int = 404) -> Optional[Dict[str, Any]]:
    """A staff loader's student profile, or the route's own not-found answer when it is a fenced student's."""
    if not profile or (await withheld_from(db, user_id=(user or {}).get("id"), unread=unread)).names(
            profile_id=profile.get("id")):
        raise HTTPException(status, missing)
    return profile
