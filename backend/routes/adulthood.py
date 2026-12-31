"""routes/adulthood.py — the adulthood transition (FF-04-R013). See core/adulthood.py.

All routes 404 unless ``IDENTITY_FEATURES`` names ``adulthood_transition``.

Barn routes (``build_router``, mounted with the facility dependencies):
  GET  /student-profiles/{id}/adulthood-transition                a guardian, the rider or barn management
  POST /student-profiles/{id}/adulthood-transition/continuation   answers that no choice is needed, and writes
                                                                  nothing (guardian access doesn't end at 18)

Rider routes (``build_me_router``, mounted without them, whatever the barn's billing state):
  GET  /me/guardian-continuations                  the adult rider's continuing guardians (links an earlier
                                                   version made continuing). The rider can't end one: a parent's
                                                   access ends when the rider takes over the billing, or a barn
                                                   manager ends the link (24 December 2026, #1672)
  POST /me/birthdate                               FF-04-R008, not behind the switch: a rider
                                                   account with no age records its date of birth once
"""
from __future__ import annotations

from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from core import adulthood
from core import audit
from core import barn_scope
from core import student_reach
from core.minor_safety import (GUARDIAN_LINK_ACTIVE, GUARDIAN_LINK_COLLECTION, MINOR_STATUS_ADULT, MINOR_STATUS_UNKNOWN,
                               STUDENT_PROFILE_COLLECTION, minor_status_from_birthdate)
from core.tenancy import resolve_barn_id


class ContinuationIn(BaseModel):
    billing: bool = False
    horse_care: bool = False


class BirthdateIn(BaseModel):
    birthdate: str


def rider_age_missing(user: Dict[str, Any]) -> bool:
    """FF-04-R008: a rider account with no age of its own (an invited rider
    recorded none before 31 Oct 2026). The shell asks for a date of birth.

    FF-02-R005: judged on the person's own role (``home_role``, set for the request by core/active_barn), not on the
    one they hold in the barn they stand in. The recipient rules classify the account by that role
    (core/minor_communication._student_for_user reads the stored row), so a rider with no age is asked, and may answer,
    wherever they stand, and an owner who rides elsewhere is never asked. Billing reads this same rule."""
    role = user.get("home_role") or user.get("role")
    return (str(role or "").strip().lower() == "rider"
            and not user.get("minor_status") and not user.get("birthdate"))


# With IDENTITY_FEATURES=birthdate_required any account records its own date here, and no route rewrites a recorded
# one, so the words promise no correction a barn cannot make.
NO_CHOICE_NEEDED = "No choice is needed: guardian access doesn't end at 18."
ALREADY_ON_RECORD = ("Your date of birth is already on record and can't be changed here. If it is wrong, contact "
                     "EquineSync support (support@equine-sync.com).")


def _require_enabled() -> None:
    if not adulthood.enabled():
        raise HTTPException(404, "Not found")


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["adulthood-transition"])

    async def _profile(profile_id: str) -> Dict[str, Any]:
        profile = await db[STUDENT_PROFILE_COLLECTION].find_one({"id": profile_id}, {"_id": 0})
        if not profile:
            raise HTTPException(404, "Student profile not found")
        return profile

    async def _guardian_link(profile: Dict[str, Any], user: Dict[str, Any]):
        return await db[GUARDIAN_LINK_COLLECTION].find_one(
            {"student_profile_id": profile["id"], "guardian_user_id": user.get("id"), "status": GUARDIAN_LINK_ACTIVE},
            {"_id": 0})

    def _is_management_of(profile: Dict[str, Any], user: Dict[str, Any]) -> bool:
        return barn_scope.is_barn_management(user) and profile.get("barn_id") == resolve_barn_id(user)

    @router.get("/student-profiles/{profile_id}/adulthood-transition")
    async def read_case(profile_id: str, user=Depends(get_current_user)):
        _require_enabled()
        profile = await _profile(profile_id)
        case = await adulthood.case_for(db, profile_id)
        # Management's view only (core/student_reach.py).
        if _is_management_of(profile, user) and not (await student_reach.withheld_from(
                db, user_id=user.get("id"), unread=student_reach.RIDER_UNREAD)).names(profile_id=profile_id):
            return {"case": adulthood.view_for(case, audience="management")}
        link = await _guardian_link(profile, user)
        if link:
            return {"case": adulthood.view_for(case, audience="guardian", link_id=link["id"])}
        if user.get("id") in await adulthood.rider_user_ids(db, profile):
            return {"case": adulthood.view_for(case, audience="rider")}
        raise HTTPException(404, "Student profile not found")

    @router.post("/student-profiles/{profile_id}/adulthood-transition/continuation")
    async def set_continuation(profile_id: str, body: ContinuationIn, user=Depends(get_current_user)):
        """No choice is needed now (21 December 2026, #1672): guardian access doesn't end at 18, so there is nothing to
        continue. Answered for a current guardian, and nothing is written: no case, no choice, no audit row."""
        _require_enabled()
        profile = await _profile(profile_id)
        if not await _guardian_link(profile, user):
            raise HTTPException(403, "Only a current guardian of this rider can choose to continue.")
        return {"choice_needed": False, "message": NO_CHOICE_NEEDED}

    return router


def build_me_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["adulthood-transition"])

    async def _my_profile_ids(user: Dict[str, Any]) -> List[str]:
        ids = set()
        if user.get("student_profile_id"):
            ids.add(user["student_profile_id"])
        for row in await db[STUDENT_PROFILE_COLLECTION].find({"linked_user_id": user.get("id")},
                                                             {"_id": 0, "id": 1}).to_list(10):
            ids.add(row["id"])
        if not ids:
            return []
        adult = await db[STUDENT_PROFILE_COLLECTION].find(
            {"id": {"$in": sorted(ids)}, "minor_status": MINOR_STATUS_ADULT}, {"_id": 0, "id": 1}).to_list(10)
        return [row["id"] for row in adult]

    @router.get("/me/guardian-continuations")
    async def my_continuations(user=Depends(get_current_user)):
        _require_enabled()
        ids = await _my_profile_ids(user)
        links = await db[GUARDIAN_LINK_COLLECTION].find(
            {"student_profile_id": {"$in": ids}, "status": adulthood.LINK_CONTINUING},
            {"_id": 0, "id": 1, "guardian_user_id": 1, "continuation": 1}).to_list(20) if ids else []
        names = {u["id"]: u.get("full_name") for u in await db.users.find(
            {"id": {"$in": [link["guardian_user_id"] for link in links]}}, {"_id": 0, "id": 1, "full_name": 1}).to_list(20)}
        return {"items": [{"id": link["id"], "guardian_name": names.get(link["guardian_user_id"]),
                           "continuation": link.get("continuation")} for link in links]}

    @router.post("/me/birthdate")
    async def record_my_birthdate(body: BirthdateIn, request: Request, user=Depends(get_current_user)):
        """FF-04-R008: a rider account with no recorded age is unknown age, so
        guardian-only, and messages to it are held. The rider records their
        date of birth once; an adult is then reached directly, a minor stays
        guardian-only. Only an account with no age of its own may use this,
        and only once: a recorded age is never replaced here."""
        from core.minor_communication import barn_records_age_for
        from core import signup_birthdate
        # IDENTITY_FEATURES=birthdate_required (founder, 9 Nov 2026): every account with no age records it here once,
        # not only a rider's.
        missing = (not signup_birthdate.has_age(user)) if signup_birthdate.enabled() else rider_age_missing(user)
        barn_held = missing and await barn_records_age_for(db, user)
        if not missing or barn_held:
            # Support corrects an account's own date (core/birthdate_corrections.py); a barn record's age is the barn's.
            raise HTTPException(409, ALREADY_ON_RECORD if signup_birthdate.enabled() and not barn_held
                                else "Your age is already on record. Ask your barn to correct it if it is wrong.")
        status = minor_status_from_birthdate(body.birthdate)
        if status == MINOR_STATUS_UNKNOWN:
            raise HTTPException(422, "Enter a valid date of birth")
        # Any real date is recorded, an under-13 one too: the account already
        # exists, and recording the age only makes it guardian-only (it is
        # never loosened here). account_creation_decision governs new accounts.
        result = await db.users.update_one(
            {"id": user["id"], "minor_status": {"$in": [None, "", MINOR_STATUS_UNKNOWN]}, "birthdate": {"$in": [None, ""]}},
            {"$set": {"birthdate": body.birthdate, "minor_status": status}})
        if result.matched_count != 1:
            raise HTTPException(409, ALREADY_ON_RECORD if signup_birthdate.enabled()
                                else "Your age is already on record. Ask your barn to correct it if it is wrong.")
        await audit.record(action="account.birthdate_recorded", user=user, request=request,
                           resource_type="user", resource_id=user["id"],
                           metadata={"minor_status": status, "source": "rider_self_entry"})
        return {"ok": True, "minor_status": status}

    return router
