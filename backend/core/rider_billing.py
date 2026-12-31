"""Whether an adult rider has taken over their own billing, and which guardians still pay for them (FF-17-R009).

Turning 18 changes one thing by itself: messages between a rider and their trainer no longer need a guardian. What else
a guardian decides goes on until the rider has taken over the billing, and that is something the rider does: they accept
a billing responsibility or a trainer agreement for themselves, and it is current today. An account staff set for them
(``riders.account_user_id``) is not an acceptance. A guardian who still pays goes on beside them: one with their own
accepted, current record for the rider, until it ends, or the one whose account the barn bills for the rider. Only the
rider's current rows count: an archived or deleted one bills no one and names no one (``rider_access.is_live_record``).

Asked with the barn and the student profile, not a signed-in user, so a background job can ask too. Nothing is written.
A read that fails raises; it is never an answer. ``guardian_keeps``, which answers a person, refuses instead.
"""
from __future__ import annotations

import logging
from datetime import date
from typing import Any, Dict, Optional, Set

from fastapi import HTTPException
from pymongo.errors import PyMongoError

logger = logging.getLogger(__name__)
UNREADABLE = "Your access to this rider could not be checked. Try again."


class WhoPaysUnreadable(HTTPException):
    """Who pays for an adult rider can't be read, so whether a guardian still acts for them isn't known. Someone
    reading or acting as that guardian is refused, never answered as if they had stopped. A notice to them waits, and
    an event's entries still load with that rider's request as it is stored."""

    def __init__(self):
        super().__init__(503, UNREADABLE)


async def _live_rows(db, barn_id: str, student: Dict[str, Any], **match) -> list:
    from core.rider_access import is_live_record
    rows = await db.riders.find({"barn_id": barn_id, "student_profile_id": student["id"], **match},
                                {"_id": 0, "id": 1, "deleted_at": 1, "archived_at": 1, "status": 1}).to_list(length=None)
    return [row for row in rows if is_live_record(row)]


def _bill_names(row: Dict[str, Any], logins: Set[str], riders: Set[str], student: Dict[str, Any]) -> bool:
    """Whether a billing responsibility is for this rider. With no subject named it covers the payer's own services:
    for the rider, that is this rider."""
    from core import billing_responsibility as br
    their_own = row["payer_user_id"] in logins and not any(row.get(field) for field in br.SUBJECT_FIELDS)
    return their_own or row.get("rider_id") in riders or row.get("student_profile_id") == student["id"]


def _version_names(version: Dict[str, Any], riders: Set[str], student: Dict[str, Any]) -> bool:
    """Whether a trainer agreement's version is for this rider."""
    kind, named = version["beneficiary"]["kind"], version["beneficiary"]["id"]
    return (kind == "rider" and named in riders) or (kind == "student" and named == student["id"])


async def accepted_payers(db, barn_id: str, student: Dict[str, Any]) -> Set[str]:
    """Everyone who has accepted paying for this rider in this barn, by a record that is current today."""
    from core import adulthood, billing_responsibility as br, trainer_billing_authority as tba
    logins = set(await adulthood.rider_user_ids(db, student))
    riders = {row["id"] for row in await _live_rows(db, barn_id, student)}
    payers: Set[str] = set()
    for row in await db[br.COLLECTION].find({"barn_id": barn_id, "status": "active", "$or": [
            {"rider_id": {"$in": sorted(riders)}}, {"student_profile_id": student["id"]},
            {"payer_user_id": {"$in": sorted(logins)}}]}, {"_id": 0}).to_list(length=None):
        if br._active(row) and _bill_names(row, logins, riders, student):
            payers.add(row["payer_user_id"])
    for agreement in await db[tba.AGREEMENTS].find({
            "barn_id": barn_id, "status": "active", "versions.beneficiary.id": {"$in": sorted(riders | {student["id"]})}},
            {"_id": 0}).to_list(length=None):
        version = tba.version_at(agreement, date.today().isoformat())
        if not version:
            continue
        # The acceptance trainer_billing_authority.resolve_binding asks for: by the payer, of these exact terms.
        if _version_names(version, riders, student) and \
                version.get("accepted_by") == version["payer_user_id"] and \
                version.get("accepted_source_hash") == version.get("source_hash"):
            payers.add(version["payer_user_id"])
    return payers


def _not_ended(item: Dict[str, Any]) -> bool:
    """Whether a bill's or version's end date, if it has one, is today or later. ``br._active`` and ``tba.version_at``
    count one only from its start date to its end date, so one whose end has passed is never counted."""
    through = item.get("effective_through")
    return not through or date.today().isoformat() <= through


async def counted_once_accepted(db, barn_id: str, student: Dict[str, Any], *, bill: Optional[Dict[str, Any]] = None,
                                version: Optional[Dict[str, Any]] = None) -> bool:
    """Whether this pending billing responsibility or trainer version, once accepted, is one ``accepted_payers``
    counts for this rider: it is for this rider (a bill for a horse or for another rider isn't; #2367, 8143254977),
    and its end date hasn't passed. One current today is counted at acceptance (billing_takeover.after_acceptance);
    one starting later is counted from its start date, and the rider is settled at a later pass of the sweep (hourly,
    a batch of riders at a time, those asked longest ago first). Whose it is to accept is the caller's to check: with
    one of the rider's own logins as its payer, accepting it is the rider's own takeover (``taken_over``)."""
    from core import adulthood
    item = bill if bill is not None else version
    if item is None or not _not_ended(item):
        return False
    riders = {row["id"] for row in await _live_rows(db, barn_id, student)}
    if bill is not None:
        return _bill_names(bill, set(await adulthood.rider_user_ids(db, student)), riders, student)
    return _version_names(version, riders, student)


async def taken_over(db, barn_id: str, student: Dict[str, Any]) -> bool:
    """Whether one of the rider's own logins has accepted paying for them."""
    from core import adulthood
    return not (await accepted_payers(db, barn_id, student)).isdisjoint(await adulthood.rider_user_ids(db, student))


async def guardian_stops(db, barn_id: str, student: Dict[str, Any], guardian_user_id: str) -> bool:
    """Whether this guardian of an adult rider stops: the rider has taken over, and this guardian pays nothing for them."""
    from core import adulthood
    payers = await accepted_payers(db, barn_id, student)
    if guardian_user_id in payers or payers.isdisjoint(await adulthood.rider_user_ids(db, student)):
        return False
    return not await _live_rows(db, barn_id, student, account_user_id=guardian_user_id)


async def guardian_keeps(db, barn_id: str, student: Dict[str, Any], guardian_user_id: str) -> bool:
    """Whether a guardian's standing link still counts for what turning 18 doesn't change (everything but messages
    between the rider and their trainer): always for a minor, and for an adult rider until ``guardian_stops``. The link
    itself is the caller's to check first.

    When who pays can't be read, the person asking is refused (WhoPaysUnreadable) and shown nothing: neither a page
    with the rider missing nor one that says they have no access. A transaction's own retry error is raised as it is,
    so the transaction can run again."""
    from core.minor_safety import minor_status_for_student
    if minor_status_for_student(student) != "adult":
        return True
    try:
        return not await guardian_stops(db, barn_id, student, guardian_user_id)
    except Exception as error:  # fail closed: a billing record that can't be read or makes no sense is no answer
        if isinstance(error, PyMongoError) and error.has_error_label("TransientTransactionError"):
            raise
        logger.warning("Who pays for an adult rider could not be read (%s)", type(error).__name__)
        raise WhoPaysUnreadable() from None
