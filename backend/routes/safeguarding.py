"""G1 WS-E safeguarding routes (HLF-115, HLF-116)."""
from __future__ import annotations

from core import care_editor_commands

from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, StrictBool

from core import audit
from core import safeguarding as sg
from core import emergency_vet_lists as vet_lists
from core import emergency_procedures as procedures
from core import vet_authorization_disclaimer as disclaimer
from core.client_ip import client_ip
from core.horse_documents import VIEWER_OWNER, VIEWER_PROVIDER, emergency_record_reader, resolve_horse_for_reader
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


class VetDisclaimerAgreementIn(BaseModel):
    """#1588: the text agreed to, as the page showed it (its version and hash), and the box, exactly true."""
    kind: Literal["full", "short"]
    version: str = Field(..., max_length=40)
    text_sha256: str = Field(..., max_length=64)
    agreed: StrictBool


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
        return await sg.close_report(db, user, report_id, outcome=body.outcome, note=body.note)

    @router.post("/safeguarding/reports/{report_id}/restore-guardian")
    async def restore_protected_report_guardian(report_id: str, request: Request, user=Depends(get_current_user)):
        # C48: after a substantiated or referred close the guardian stays withheld until a lead restores them here.
        return await sg.restore_guardian_notices(db, user, report_id)

    # #1588: the disclaimer a person agrees to before a page shows them the Authorization Record (the full text first,
    # the short notice every 30 days, the full text again after 180 days). Anyone signed in reads where they stand.
    @router.get("/emergency-authorization/disclaimer")
    async def read_vet_disclaimer(user=Depends(get_current_user)):
        return disclaimer.status(user)

    @router.post("/emergency-authorization/disclaimer/agree")
    async def agree_to_vet_disclaimer(body: VetDisclaimerAgreementIn, request: Request, user=Depends(get_current_user)):
        # The text shown first: a page that showed another version or wording reloads before anything is recorded.
        if body.version != disclaimer.VERSION or body.text_sha256 != disclaimer.text_sha256(body.kind):
            raise HTTPException(409, {"code": "disclaimer_changed",
                                      "message": "This disclaimer has changed. Reload the page to read it again."})
        if body.agreed is not True:
            raise HTTPException(422, {"code": "disclaimer_not_agreed", "message": "Tick the box to agree to the disclaimer."})
        now = disclaimer._now()
        was_due = disclaimer.due(user, now)
        # The short notice never stands in for the full text when the full text is due.
        if was_due == disclaimer.FULL and body.kind == disclaimer.SHORT:
            raise HTTPException(409, {"code": "full_disclaimer_due",
                                      "message": "Reload the page to read the full disclaimer."})
        record = disclaimer.agreement_record(body.kind, agreed_at=now.isoformat(), ip=client_ip(request))
        field = disclaimer.FIELDS[body.kind]
        # The audit row first, and required: the user row keeps only the latest agreement of each kind, so the audit log
        # is the history of earlier ones. If it can't be stored the answer is 503 and the agreement is not recorded.
        # The details don't repeat the IP: core/audit.py records the request's IP in a field of its own.
        await audit.record_required(action="safeguarding.vet_disclaimer_agreed", user=user, request=request,
                                    resource_type="user", resource_id=user["id"], outcome="success", status_code=200,
                                    metadata={"kind": body.kind, "version": record["version"], "was_due": was_due},
                                    _db=db)
        await db.users.update_one({"id": user["id"]}, {"$set": {field: record}})
        return disclaimer.status({**user, field: record}, now)

    @router.get("/horses/{horse_id}/emergency-authorization")
    async def read_emergency_authorization(horse_id: str, user=Depends(get_current_user)):
        # Its readers' one rule, which every horse answer carrying the record follows too (routes/horses.py).
        horse, viewer = await emergency_record_reader(db, user, horse_id)
        from core.emergency_vet_record import end_by_recorded_changes
        horse = await end_by_recorded_changes(db, horse)
        view = {"horse_id": horse["id"], "horse_name": horse.get("name"), "viewer": viewer, "can_edit": viewer == VIEWER_OWNER,
                **sg.authorization_view(horse)}
        # #1588: a provider reads the approved vets, never the excluded ones (they may be the vet excluded)
        return vet_lists.without_excluded(view) if viewer == VIEWER_PROVIDER else view

    @router.put("/horses/{horse_id}/emergency-authorization")
    async def write_emergency_authorization(horse_id: str, body: Dict[str, Any], request: Request, user=Depends(get_current_user)):
        horse, viewer = await resolve_horse_for_reader(db, user, horse_id)
        if viewer != VIEWER_OWNER:
            raise HTTPException(403, "Only the horse's owner sets the Authorization Record")
        clean = sg.validate_authorization(body or {})
        # #1588: a list the save doesn't send (with the switch off, every list) stays as the current owner stored it, and
        # the whole is checked; an earlier owner's lists, or ones a recorded change of hands ended, are not current.
        from core.emergency_vet_record import current_record, end_by_recorded_changes
        current = current_record(await end_by_recorded_changes(db, horse))[0]
        vet_lists.keep_stored(clean, current)
        procedures.keep_stored(clean, current)   # #1588: the procedure approvals, kept and checked the same way
        sg.keep_clause_choice(clean, current)   # the lead on #1588 (8021765743): a save that leaves it out keeps it
        clean.update({"updated_at": sg._now_iso(), "updated_by_user_id": user.get("id"), "updated_by_name": user.get("full_name"),
                      # FF-10-R008: the owner, else (the only other way to be the owner reader) a minor owner's guardian.
                      "set_as": "owner" if is_owner_of(user, horse) else "guardian"})
        from core import emergency_vet_record
        from core.leasee_grants import OWNER_FIELDS, OWNER_LIST_FIELDS
        period = emergency_vet_record.ownership_period(horse)
        clean["owner_period"] = [period.get("transfer_id"), period.get("at")]
        ownership = {field: horse.get(field) for field in (*OWNER_FIELDS, *OWNER_LIST_FIELDS, "ownership_transfer_last_id",
                                                           "ownership_transfer_last_at", "barn_id")}
        # The lead's 8061578772 on #1588: the save was built from the record this route read (an item it leaves out is
        # copied from that read), so the write holds that record exactly as stored: another save in between is refused
        # with the 409 below, never written over. end_by_recorded_changes ends a legacy record only in what it returns,
        # so the stored one is the read's own. None matches a record absent or null: nothing stored.
        saved = await care_editor_commands.update_one(
            db, "horses", {"id": horse["id"], **ownership, "emergency_vet_authorization": horse.get("emergency_vet_authorization")},
            {"$set": {"emergency_vet_authorization": clean, "updated_at": clean["updated_at"]}})
        if not saved.matched_count:
            raise HTTPException(409, "This horse's record changed. Reload and try again.")
        await audit.record(action="horse.emergency_authorization_set", user=user, request=request, resource_type="horse", resource_id=horse_id,
                           outcome="success", status_code=200, metadata={"authorized": clean["authorized"], "max_amount": clean["max_amount"], "call_owner_first": clean["call_owner_first"],
                                                                          **({"clause_applies": clean["clause_applies"]} if "clause_applies" in clean else {}),
                                                                          # #1588: how many vets each list holds, never who
                                                                          **{k: len(v) for k, v in vet_lists.stored(clean).items()},
                                                                          # #1588: which procedure approvals it holds, never what they say
                                                                          "procedures": procedures.audit_names(clean)}, _db=db)
        return {"horse_id": horse["id"], "horse_name": horse.get("name"), "viewer": viewer, "can_edit": True, **sg.authorization_view({**horse, "emergency_vet_authorization": clean})}

    from core import care_editor_commands as editors
    editors.register_source(router, db, get_current_user, "emergency")
    async def validate_emergency(body, user, context):
        clean = sg.validate_authorization(body)
        # #1588: the whole record is checked here too, against the lists the save keeps, so a refusal comes before the
        # command is claimed and the editor shows and releases it (care_editor_commands.validate_registered).
        horse = await db.horses.find_one({"id": context.get("subject_id")}, {"_id": 0})
        if horse:
            from core.emergency_vet_record import current_record, end_by_recorded_changes
            current = current_record(await end_by_recorded_changes(db, horse))[0]
            vet_lists.keep_stored(clean, current)
            procedures.keep_stored(clean, current)
    # The card's command saves through write_emergency_authorization, so it keeps the clause choice the same way.
    editors.bind(router, db, get_current_user, "emergency", "save", write_emergency_authorization, arguments={"horse_id": "subject_id"}, validator=validate_emergency,
                 project_result=lambda row: {"ok": True, "horse_id": row["horse_id"]})

    from core.access_editor_commands import register as register_access_editors
    register_access_editors(router, db, get_current_user, "safeguarding", locals())

    return router
