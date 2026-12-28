"""Whose own list a request reads or changes: the person's, or a minor's they stand for (founder B7-5, 28 Oct).

Founder, 28 Oct 2026 (facilities-B7-slice-plan.md): a minor owner's tack list and
Recurring orders "the item joins the minor's list, the verified guardian can also
read and manage it, and the minor keeps read access."

* A minor is whoever the message path treats as one (core/minor_communication
  ``resolve_minor_recipients``: the account's own status or birthdate, then a
  linked student profile, then a rider row). Its guardians are those that
  resolver lists with no scope asked of their link: a link that stands, a
  current account, and not withheld from the minor. Never an account or paying
  link (#684).
* That guardian reads and manages the minor's list. Anyone else, adult or not,
  is refused.
* The minor reads their own list and does not change it.
* Guardian access doesn't end at 18 (the owner, 21 Dec 2026; the lead on #1672,
  7907057020): a guardian whose link was kept still reads and manages the
  adult's lists, found the same way (core/minor_communication
  ``resolve_adult_wards``), and the adult changes their own list too.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from core.tenancy import resolve_barn_id


async def _minor_item(db, user: Dict[str, Any], user_id: str) -> Optional[Dict[str, Any]]:
    from core.minor_communication import guardians_judged_by_the_caller, resolve_minor_recipients
    with guardians_judged_by_the_caller():   # a guardian's list asks no scope of their link; it must still stand
        items = await resolve_minor_recipients(db, barn_id=resolve_barn_id(user), user_ids=[user_id])
    return next((i for i in items if i.get("user_id") == user_id), None)


async def _ward_item(db, user: Dict[str, Any], user_id: str) -> Optional[Dict[str, Any]]:
    """The person as a minor, or else as an adult whose guardian link was kept past 18."""
    item = await _minor_item(db, user, user_id)
    if item is not None:
        return item
    from core.minor_communication import resolve_adult_wards
    items = await resolve_adult_wards(db, barn_id=resolve_barn_id(user), user_ids=[user_id])
    return next((i for i in items if i.get("user_id") == user_id), None)


async def is_minor(db, user: Dict[str, Any]) -> bool:
    return bool(user.get("id")) and await _minor_item(db, user, user["id"]) is not None


async def list_owner(db, user: Dict[str, Any], for_user_id: Any, *, write: bool) -> Dict[str, Any]:
    """The owner whose list this request acts on: the signed-in person (a minor may only read),
    or a minor this person is a verified guardian for, or an adult whose link to them was kept past 18."""
    if for_user_id in (None, "", user.get("id")):
        if write and await is_minor(db, user):
            raise HTTPException(403, "A guardian manages a minor's list; you can still read it.")
        return user
    if not isinstance(for_user_id, str) or len(for_user_id) > 128:
        raise HTTPException(422, "for_user_id is a user id.")
    item = await _ward_item(db, user, for_user_id)
    if not item or user.get("id") not in (item.get("guardian_user_ids") or []):
        raise HTTPException(403, "Only a verified guardian reads or manages another person's list.")
    minor = await db.users.find_one({"id": for_user_id}, {"_id": 0, "id": 1, "full_name": 1, "barn_id": 1})
    if not minor:
        raise HTTPException(404, "That person was not found.")
    return minor


async def minors_for(db, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The minors whose lists this person manages as their verified guardian, in the barn they are working in, and the
    adults whose link to them was kept past 18 (the response's ``managed_minors`` keeps its name)."""
    from core.minor_communication import _STUDENT_USER_FIELDS
    from core.minor_safety import load_verified_guardian_linked_students
    linked = await load_verified_guardian_linked_students(db, barn_id=resolve_barn_id(user), guardian_user_id=user.get("id"))
    out: List[Dict[str, Any]] = []
    seen = set()
    for row in linked:
        student = row["student"]
        user_ids = {student.get(f) for f in _STUDENT_USER_FIELDS} - {None, ""}
        accounts = await db.users.find({"$or": [{"id": {"$in": sorted(user_ids)}}, {"student_profile_id": student.get("id")}]},
                                       {"_id": 0, "id": 1, "full_name": 1}).to_list(10)
        for account in accounts:
            if account["id"] in seen:
                continue
            # core.minor_communication's resolver decides, asking no scope of a minor's link or an adult ward's
            # kept link, so a withheld or ended guardian gets nothing.
            item = await _ward_item(db, user, account["id"])
            if item and user.get("id") in (item.get("guardian_user_ids") or []):
                seen.add(account["id"])
                out.append({"user_id": account["id"], "name": account.get("full_name") or "Rider"})
    return sorted(out, key=lambda m: (m["name"].lower(), m["user_id"]))
