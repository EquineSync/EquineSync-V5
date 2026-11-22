"""G1 WS-E safeguarding routes (HLF-115, HLF-116)."""
from __future__ import annotations

from core import care_editor_commands

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from core import audit
from core import safeguarding as sg
from core.horse_documents import VIEWER_OWNER, resolve_horse_for_reader
from core.leasee_grants import is_owner_of


class ProtectedReportIn(BaseModel):
    details: str = Field(..., min_length=1, max_length=5000)
    about_user_id: Optional[str] = Field(None, max_length=64)
    about_description: Optional[str] = Field(None, max_length=300)
    student_profile_id: Optional[str] = Field(None, max_length=64)
    anonymous: bool = False
    evidence_urls: List[str] = Field(default_factory=list)


class CloseReportIn(BaseModel):
    outcome: str = Field(..., max_length=40)
    note: str = Field(..., min_length=1, max_length=2000)


# C48: the closes that clear the guardian (the rest keep them withheld until a lead restores them).
RELEASING_CLOSE_OUTCOMES = tuple(o for o in sg.CLOSE_OUTCOMES if o not in sg.WITHHOLDING_CLOSE_OUTCOMES)


async def _release_held_assessment_notices(db, user, report_id, request) -> None:
    """A closed report no longer withholds its guardian: a rider assessment notice parked for want of a guardian
    who may be told is looked at again (Training C34, lead 2 Nov). Imported at call time; never raises."""
    try:
        report = await db[sg.REPORTS_COLLECTION].find_one({"id": report_id}, {"_id": 0, "barn_id": 1, "student_profile_id": 1})
        if report and report.get("student_profile_id"):
            from core import rider_assessments
            await rider_assessments.release_held_notices_for_student(db, user, report["barn_id"], report["student_profile_id"],
                                                                     request=request)
    except Exception:
        import logging
        logging.getLogger(__name__).exception("report %s: held assessment notices not looked at again", report_id)


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["safeguarding"])

    @router.post("/safeguarding/reports", status_code=201)
    async def open_protected_report(body: ProtectedReportIn, request: Request, user=Depends(get_current_user)):
        row = await sg.create_report(db, user, details=body.details, about_user_id=body.about_user_id, about_description=body.about_description,
                                     student_profile_id=body.student_profile_id, anonymous=body.anonymous, evidence_urls=body.evidence_urls)
        # the audit row carries no text, no subject and no student: it records that a report exists
        await audit.record(action="safeguarding.report_opened", user=user, request=request, resource_type="safeguarding_report",
                           resource_id=row["id"], outcome="success", status_code=201,
                           metadata={"guardian_notice_exception": row["guardian_notice_exception"], "anonymous": row["anonymous"]}, _db=db)
        return sg.safe_report(row, for_reporter=True)

    @router.get("/safeguarding/reports")
    async def list_protected_reports(include_closed: bool = False, user=Depends(get_current_user)):
        return await sg.list_reports(db, user, include_closed=include_closed)

    @router.post("/safeguarding/reports/{report_id}/close")
    async def close_protected_report(report_id: str, body: CloseReportIn, request: Request, user=Depends(get_current_user)):
        row = await sg.close_report(db, user, report_id, outcome=body.outcome, note=body.note)
        await audit.record(action="safeguarding.report_closed", user=user, request=request, resource_type="safeguarding_report",
                           resource_id=report_id, outcome="success", status_code=200, metadata={"outcome": body.outcome}, _db=db)
        # Founder C48 (2 Nov, "Only if cleared"): only a close that clears the guardian looks at a parked notice again;
        # a substantiated or referred close never sends one to the person reported.
        if body.outcome in RELEASING_CLOSE_OUTCOMES:
            await _release_held_assessment_notices(db, user, report_id, request)
        return row

    @router.post("/safeguarding/reports/{report_id}/restore-guardian")
    async def restore_protected_report_guardian(report_id: str, request: Request, user=Depends(get_current_user)):
        # C48: after a substantiated or referred close the guardian stays withheld until a lead restores them here.
        row = await sg.restore_guardian_notices(db, user, report_id)
        # The report id only (lead review): no guardian or student id, which a subject or reporter with
        # audit:read could join to the close; leads read the rest from the report itself.
        await audit.record(action="safeguarding.guardian_restored", user=user, request=request, resource_type="safeguarding_report",
                           resource_id=report_id, outcome="success", status_code=200, metadata={}, _db=db)
        await _release_held_assessment_notices(db, user, report_id, request)
        return row

    @router.get("/horses/{horse_id}/emergency-authorization")
    async def read_emergency_authorization(horse_id: str, user=Depends(get_current_user)):
        horse, viewer = await resolve_horse_for_reader(db, user, horse_id)
        from core.emergency_vet_record import resolve_historical_notes
        horse = await resolve_historical_notes(db, horse)
        return {"horse_id": horse["id"], "horse_name": horse.get("name"), "viewer": viewer, "can_edit": viewer == VIEWER_OWNER,
                **sg.authorization_view(horse)}

    @router.put("/horses/{horse_id}/emergency-authorization")
    async def write_emergency_authorization(horse_id: str, body: Dict[str, Any], request: Request, user=Depends(get_current_user)):
        horse, viewer = await resolve_horse_for_reader(db, user, horse_id)
        if viewer != VIEWER_OWNER:
            raise HTTPException(403, "Only the horse's owner sets the emergency veterinary authorization")
        clean = sg.validate_authorization(body or {})
        clean.update({"updated_at": sg._now_iso(), "updated_by_user_id": user.get("id"), "updated_by_name": user.get("full_name"),
                      # FF-10-R008: the owner, else (the only other way to be the owner reader) a minor owner's guardian.
                      "set_as": "owner" if is_owner_of(user, horse) else "guardian"})
        from core import emergency_vet_record
        from core.leasee_grants import OWNER_FIELDS, OWNER_LIST_FIELDS
        period = emergency_vet_record.ownership_period(horse)
        clean["owner_period"] = [period.get("transfer_id"), period.get("at")]
        ownership = {field: horse.get(field) for field in (*OWNER_FIELDS, *OWNER_LIST_FIELDS, "ownership_transfer_last_id",
                                                           "ownership_transfer_last_at", "barn_id")}
        saved = await care_editor_commands.update_one(
            db, "horses", {"id": horse["id"], **ownership},
            {"$set": {"emergency_vet_authorization": clean, "updated_at": clean["updated_at"]}})
        if not saved.matched_count:
            raise HTTPException(409, "The horse’s ownership changed. Reload the authorization record.")
        await audit.record(action="horse.emergency_authorization_set", user=user, request=request, resource_type="horse", resource_id=horse_id,
                           outcome="success", status_code=200, metadata={"authorized": clean["authorized"], "max_amount": clean["max_amount"], "call_owner_first": clean["call_owner_first"]}, _db=db)
        return {"horse_id": horse["id"], "horse_name": horse.get("name"), "viewer": viewer, "can_edit": True, **sg.authorization_view({**horse, "emergency_vet_authorization": clean})}

    from core import care_editor_commands as editors
    editors.register_source(router, db, get_current_user, "emergency")
    async def validate_emergency(body, user, context): sg.validate_authorization(body)
    editors.bind(router, db, get_current_user, "emergency", "save", write_emergency_authorization, arguments={"horse_id": "subject_id"}, validator=validate_emergency,
                 project_result=lambda row: {"ok": True, "horse_id": row["horse_id"]})

    from core.access_editor_commands import register as register_access_editors
    register_access_editors(router, db, get_current_user, "safeguarding", locals())

    return router
