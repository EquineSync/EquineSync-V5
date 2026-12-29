"""A person withheld from a student can't reach that student's records in any role (core.safeguarding).

The withholding is read across all of the student's profiles, reached through their logins and rider rows as
core.adulthood._withheld_for reaches them (from a profile, only its current rows; from a login, every row naming it),
whatever the person's guardian link says now, and covers that student only.
A route that finds someone out of reach answers them as it answers anyone asking for a record that isn't there."""
from __future__ import annotations

import logging
from typing import Any, List, Optional

from fastapi import HTTPException
from pymongo.errors import PyMongoError

from core.minor_safety import STUDENT_PROFILE_COLLECTION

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
