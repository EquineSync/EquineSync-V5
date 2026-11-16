"""routes/birthdate_corrections.py — correcting a recorded date of birth (lead, 9 Nov 2026). See
core/birthdate_corrections.py.

EquineSync's platform admins (super_admin, platform_admin, support_admin), on a privileged session with a fresh
step-up, which is checked before any read.

  POST /admin/identity/birthdate-corrections/{user_id}            an account's own date; 404 unless IDENTITY_FEATURES
                                                                  names birthdate_required
  POST /admin/identity/birthdate-corrections/riders/{rider_id}    a barn's rider record (founder 23-1: the changes the
                                                                  barn may not make are support's); unswitched, since
                                                                  the barn's refusal sends them here today
  Both take {birthdate (YYYY-MM-DD), reason, evidence_note?}.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from core import audit
from core import birthdate_corrections as corrections
from core import privileged_session
from core import signup_birthdate
from core.permissions import require_platform_role

BASE = "/admin/identity/birthdate-corrections"


class CorrectionIn(BaseModel):
    birthdate: str = Field(..., min_length=10, max_length=10)
    reason: str = Field(..., min_length=1, max_length=corrections.MAX_TEXT)
    evidence_note: Optional[str] = Field(None, max_length=corrections.MAX_TEXT)


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["birthdate-corrections"])

    @router.post(BASE + "/{user_id}")
    async def correct_birthdate(user_id: str, body: CorrectionIn, request: Request, user=Depends(get_current_user)):
        if not signup_birthdate.enabled():
            raise HTTPException(404, "Not found")
        require_platform_role(user, *corrections.CORRECTION_ROLES)
        privileged_session.enforce_step_up(user)
        target = await db.users.find_one({"id": user_id}, {"_id": 0, "password_hash": 0})
        corrections.refuse_target(user, target)
        await corrections.refuse_linked_caller(db, user, await corrections.linked_profile_ids(db, target))
        if await corrections.barn_record_holds_age(db, target):
            raise HTTPException(409, "A barn record holds this person's age. Correct it on the rider's record (the barn, "
                                     "or support for a change the barn may not make).")
        change = corrections.plan(target, birthdate=body.birthdate, reason=body.reason, evidence_note=body.evidence_note)
        guardians_before = None
        # The intent row (old and new date, who, why, any evidence) is required before anything changes; the
        # outcome row follows (refused if the account changed meanwhile).
        async with audit.required_action(
                action=corrections.AUDIT_ACTION, user=user, request=request, resource_type="user", resource_id=user_id,
                metadata={"old_birthdate": change["old_birthdate"], "old_minor_status": change["old_status"],
                          "old_effective_minor_status": change["old_effective_status"],
                          "new_birthdate": change["birthdate"], "new_minor_status": change["minor_status"],
                          "reason": change["reason"], "evidence_note": change["evidence_note"],
                          "to_adult": change["to_adult"]}) as act:
            act.effect_started()   # R-420-02: the write can commit even if its acknowledgement is lost
            if not await corrections.apply(db, target, change):
                act.external_started_at = None   # matched nothing, so nothing was written: a plain refusal
                raise HTTPException(409, "The date on this account changed meanwhile. Read it again and retry.")
            # The guardians who stand just after the write and before the coming-of-age step (the lead's review of
            # #1512): one whose link lapsed during the correction is not told; one this correction's own coming of
            # age releases is (their access ends). A failed read tells none of them.
            try:
                guardians_before = await corrections.guardians_who_may_be_told(db, target)
            except Exception:
                guardians_before = []
                act.note(guardians_unread=True)
            # Lead, 9 Nov 2026: a correction to 18 or over does what an 18th birthday would (guardian access ends,
            # or continues on its existing rule). A correction to a minor needs nothing more: minor routing (C47) and,
            # with its switch on, the under-13 lock read the new age on the next request.
            came_of_age = await corrections.come_of_age(db, target) if change["to_adult"] else []
            released = corrections.released_by(came_of_age)
            came_of_age = corrections.without_released(came_of_age)
            unfinished = [row["student_profile_id"] for row in came_of_age if row.get("error")]
            act.note(adulthood=[{k: v for k, v in row.items() if k != "outcome"} for row in came_of_age])
            if unfinished:
                act.outcome_override = "uncertain"   # the date is written; a profile's adulthood did not complete
        told = await corrections.tell(db, target, change, guardians_before=guardians_before, released=released)
        return {"ok": True, "user_id": user_id, "birthdate": change["birthdate"], "minor_status": change["minor_status"],
                "notified": told, "adulthood": came_of_age}

    @router.post(BASE + "/riders/{rider_id}")
    async def correct_rider_birthdate(rider_id: str, body: CorrectionIn, request: Request,
                                      user=Depends(get_current_user)):
        """A barn's rider record (core/barn_age_corrections). The lead's rules for the account route: a reason; a
        written evidence note for a change the barn may not make (a looser band, or the next birthday boundary brought
        within a year, judged from the band the app reads now); a required audit row before the change; and every
        guardian who may be told is told. The record's linked profile and account keep their own age: where they
        differ, the age readers keep the stricter (support corrects an account on the route above)."""
        require_platform_role(user, *corrections.CORRECTION_ROLES)
        privileged_session.enforce_step_up(user)
        from core import barn_age_corrections as rider_ages
        from core import rider_access
        from core.minor_safety import STUDENT_PROFILE_COLLECTION
        rider = await db.riders.find_one({"id": rider_id}, {"_id": 0})
        if not rider or not rider_access.is_live_record(rider):
            raise HTTPException(404, "Rider not found")   # an ended record is refused, as an ended account is
        await rider_ages.refuse_support_target(db, user, rider)
        before = await rider_ages.before_for(db, rider)
        profile = await db[STUDENT_PROFILE_COLLECTION].find_one({"id": str(rider["student_profile_id"])}, {"_id": 0}) \
            if rider.get("student_profile_id") else None
        from core import adulthood
        case = await adulthood.case_for(db, str(profile["id"])) if profile else None
        change = rider_ages.support_plan(rider, before, birthdate=body.birthdate, reason=body.reason,
                                         evidence_note=body.evidence_note, profile=profile,
                                         profile_case_completed=(case or {}).get("status") == adulthood.COMPLETED)
        guardians_mid = None
        # The coming-of-age step's profile: the row's own, corrected or not (the lead's reviewer on #1512: an ageless
        # profile's guardians are released too, and told so). It waits while any other record the age readers consult
        # stays stricter, or that read fails; the wait is marked on a corrected profile in the same transaction as its
        # date, so adulthood.sweep leaves it until those records agree.
        step_profile_id = (change["profile"] or {}).get("id") or \
            (str(rider["student_profile_id"]) if rider.get("student_profile_id") else None)
        waits_for = None
        if change["to_adult"] and step_profile_id:
            try:
                stricter = await rider_ages.records_that_disagree(db, {**rider, **change["update"]}, change["minor_status"],
                                                                  skip_profile_ids=(step_profile_id,),
                                                                  step=(step_profile_id, change["update"]["birthdate"]))
            except Exception:
                stricter = None
            if stricter is None or stricter:
                waits_for = stricter if stricter is not None else "unread"
                rider_ages.mark_waiting(change, rider_id)
        async with audit.required_action(
                action=rider_ages.SUPPORT_AUDIT_ACTION, user=user, request=request, resource_type="rider",
                resource_id=rider_id,
                metadata={"barn_id": rider.get("barn_id"), "old_age": rider.get("age"),
                          "old_birthdate": rider.get("birthdate"),
                          # A first recording had no band of its own; the linked records' band is kept apart.
                          "old_minor_status": None if change["first_recording"] else change["old_band"],
                          "linked_minor_status": change["old_band"] if change["first_recording"] else None,
                          "profile_id": (change["profile"] or {}).get("id"),
                          "old_profile_birthdate": (change["profile"] or {}).get("old_birthdate"),
                          "old_profile_minor_status": (change["profile"] or {}).get("old_minor_status"),
                          "new_birthdate": change["update"]["birthdate"], "new_minor_status": change["minor_status"],
                          "reason": change["reason"], "evidence_note": change["evidence_note"],
                          "loosens": change["loosens"],
                          "account_unlinked": "account_user_id" in change["update"]}) as act:
            act.effect_started()   # R-420-02: the write can commit even if its acknowledgement is lost
            if not await rider_ages.apply_support(db, rider, change):
                act.external_started_at = None   # matched nothing, so nothing was written: a plain refusal
                raise HTTPException(409, "This rider's record changed meanwhile. Read it again and retry.")
            after_row = {**rider, **change["update"]}
            try:   # the guardians just after the write, before the coming-of-age step (as on the account route)
                guardians_mid = await rider_ages.guardians_for_rider(db, after_row)
            except Exception:
                guardians_mid = None   # told nobody from this read; the counts row says failed
            came_of_age = []
            if waits_for is not None:
                act.note(adulthood_waits_for=waits_for)
            elif change["to_adult"] and step_profile_id:
                # Read again right before the step (the lead's notes, N1): a stricter record that appeared since the
                # check before the write makes it wait too, and the profile is marked so the sweep waits as well.
                try:
                    again = await rider_ages.records_that_disagree(
                        db, after_row, change["minor_status"], skip_profile_ids=(step_profile_id,),
                        step=(step_profile_id, change["update"]["birthdate"]))
                except Exception:
                    again = None
                if again is None or again:
                    waits_for = again if again is not None else "unread"
                    act.note(adulthood_waits_for=waits_for)
                    if change["profile"]:
                        await rider_ages.mark_waiting_now(db, change["profile"]["id"], rider_id,
                                                          change["update"]["birthdate"])
                else:
                    # What an 18th birthday does (the lead's review of #1512); guarded on this correction's date when
                    # it corrected the profile (CodeRabbit).
                    came_of_age = await corrections.come_of_age_profiles(
                        db, [step_profile_id],
                        expect_birthdate=change["update"]["birthdate"] if change["profile"] else None)
            released = corrections.released_by(came_of_age)
            came_of_age = corrections.without_released(came_of_age)
            if came_of_age:
                act.note(adulthood=[{k: v for k, v in row.items() if k != "outcome"} for row in came_of_age])
            if any(row.get("error") for row in came_of_age):
                act.outcome_override = "uncertain"   # the date is written; the adulthood step did not complete
            try:   # read after the write: a failure here must not make the committed correction read uncertain
                disagree = await rider_ages.records_that_disagree(db, {**rider, **change["update"]},
                                                                  change["minor_status"],
                                                                  step=(step_profile_id, change["update"]["birthdate"]))
            except Exception:
                import logging
                logging.getLogger(__name__).exception("linked records of rider %s not read after a correction", rider_id)
                disagree = None
            act.note(linked_records_disagree=disagree)
        # A move to adult whose coming-of-age step did not run in full (waited, skipped for a newer correction, or
        # failed) has not ended anyone's access, so its words are the cautious ones too.
        step_incomplete = bool(change["to_adult"]) and (
            not came_of_age or any(row.get("skipped") or row.get("error") for row in came_of_age))
        # Unread (None): the cautious words, never "now recorded as" (the lead's review of #1512).
        notice = await rider_ages.tell_after_support(db, rider, change, before=before,
                                                     guardians_before=guardians_mid, corrected_by=user,
                                                     released=released,
                                                     disagree=disagree is None or bool(disagree) or step_incomplete)
        from core import hlc_notices
        from core.minor_communication import _RIDER_USER_FIELDS
        await hlc_notices.an_age_was_recorded(db, user_ids=[rider.get(field) for field in _RIDER_USER_FIELDS])
        return {"ok": True, "rider_id": rider_id, "birthdate": change["update"]["birthdate"],
                "minor_status": change["minor_status"], "notified": notice["told"],
                "profile_corrected": bool(change["profile"]), "linked_records_disagree": disagree,
                "adulthood": came_of_age}

    return router
