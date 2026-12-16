"""Send a document request for signature through DocuSign (FF-30-R006).

Dormant behind ``COMMS_FEATURES=docusign_send``: every route here is 404
while it is off. What may be sent, to whom and in which mode (sandbox or
live) is decided in core/docusign_envelopes.py; this module checks who is
asking and re-runs the guardian guard before anything leaves the platform.

Senders (founder row D2): barn management in this slice. Trainers and
providers sending their own agreements come in a later slice. A minor's
agreement goes to every verified guardian (core/guardian_envelopes.py).
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from core import audit
from core import docusign_envelopes as envelopes
from core.document_workflows import (
    DOCUMENT_REQUESTS_COLLECTION,
    PROVIDER_DOCUSIGN,
    WORKFLOW_PROVIDER_SIGNATURE,
    audit_safe_document_metadata,
    project_document_record,
)
from core.tenancy import resolve_barn_id
from routes.document_signatures import DOCUMENT_MANAGER_ROLES


class DocuSignSendIn(BaseModel):
    # Where the document type needs the barn's countersignature; the sender when omitted.
    facility_countersigner_user_id: Optional[str] = None
    boarding_recovery_only: bool = False
    boarding_confirmed_mode: Optional[str] = None
    # FF-30-R005 PR A: the stored text version the manager reviewed, by id and hash (both, or neither). Named, it must
    # still be the newest version or nothing is sent; a command that names neither sends the newest, as before.
    agreement_text_version_id: Optional[str] = Field(default=None, max_length=80)
    agreement_text_sha256: Optional[str] = Field(default=None, max_length=64)


def text_version(reference: Dict[str, Any]) -> Dict[str, Any]:
    """What the list and the send's answer say about a text version (from agreement_texts.reference): never the text."""
    return {"version_id": reference["version_id"], "version": reference["version"], "sha256": reference["sha256"]}


async def annotate_send_texts(db, rows, listed, barn_id: str) -> None:
    """FF-30-R005 PR A (behind COMMS_FEATURES=docusign_send): each DocuSign agreement in barn management's list
    names the stored text version a send would use, so the confirmation can name it and the send can name it
    back. One read per template; a template with no text, or one that fails its check, names none (the send
    says why)."""
    from core import agreement_texts as texts
    newest: Dict[str, Optional[Dict[str, Any]]] = {}
    for row, out in zip(rows, listed):
        template_id = row.get("template_id")
        if (not template_id or row.get("workflow_kind") != WORKFLOW_PROVIDER_SIGNATURE
                or row.get("provider") != PROVIDER_DOCUSIGN or row.get("document_type") not in envelopes.SEND_TYPES):
            continue
        if template_id not in newest:
            try:
                newest[template_id] = await texts.latest(db, barn_id=barn_id, template_id=template_id)
            except texts.AgreementTextError:
                newest[template_id] = None
        if newest[template_id]:
            out["agreement_text"] = text_version(texts.reference(newest[template_id]))


def _refusal(refused) -> Dict[str, Any]:
    from core import template_approvals
    detail = {"code": refused.code, "message": refused.message}
    if refused.code == template_approvals.CODE:
        detail["dependency"] = template_approvals.DEPENDENCY   # FF-30-R001 PR A: what issuing waits on
    if refused.provider_error:
        detail["docusign_error"] = refused.provider_error
    return detail


def _held(stopped) -> "envelopes.SendRefused":
    """A refusal made before the send, carried through send()'s lookup: if no earlier envelope is found, it is answered
    exactly as it was raised."""
    if isinstance(stopped, envelopes.SendRefused):
        return stopped
    detail = stopped.detail if isinstance(stopped.detail, dict) else {}
    held = envelopes.SendRefused(stopped.status_code, str(detail.get("code") or "send_refused"),
                                 str(detail.get("message") or stopped.detail))
    held.held = stopped
    return held


async def _earlier_attempts(db, doc) -> bool:
    """Whether an earlier send may have left something a send still finds and records: an attempt for this request,
    or for one of its guardian copies, that may have created an envelope (docusign_envelopes.send keeps those in
    ``uncertain``), or a guardian copy that went and is still open but that the request doesn't record yet
    (guardian_envelopes.fan_out catches the request up). A copy that has ended is nothing to recover."""
    from core import guardian_envelopes as fanout
    if (doc.get(envelopes.SEND_FIELD) or {}).get("uncertain"):
        return True
    recorded = {str(g) for g in (doc.get(fanout.FANOUT_FIELD) or {}).get("sent_user_ids") or []}
    copies = db[DOCUMENT_REQUESTS_COLLECTION].find(
        {fanout.PARENT_FIELD: doc["id"], "barn_id": doc["barn_id"],
         "$or": [{"provider_envelope_id": None, f"{envelopes.SEND_FIELD}.uncertain.0": {"$exists": True}},
                 {"provider_envelope_id": {"$ne": None}, "local_status": {"$nin": sorted(fanout.TERMINAL)}}]},
        {"_id": 0, "provider_envelope_id": 1, "guardian_user_id": 1})
    async for copy in copies:
        if not copy.get("provider_envelope_id") or str(copy.get("guardian_user_id")) not in recorded:
            return True
    return False


async def boarding_issue_signers(db, doc, user, barn_id, requested_counter):
    """Current eligibility for a fresh fixed-term envelope, after any adoption lookup."""
    from core import barn_members, boarding_agreement_terms
    from routes.document_signatures import _document_subject_age

    owner_id = doc.get("subject_user_id")
    student, age = await _document_subject_age(db, user, owner_id, doc.get("subject_student_profile_id"))
    if age != "adult" or not await barn_members.members(db, barn_id, ["horse_owner"], only=[owner_id]):
        raise envelopes.SendRefused(422, "boarding_owner_unavailable",
                                    "The fixed boarding offer requires a current adult owner at this barn.")
    named = boarding_agreement_terms.named_countersigner(doc)
    if named and requested_counter and named != requested_counter:
        raise envelopes.SendRefused(422, "boarding_countersigner_changed",
                                    "The facility countersigner must match the boarding request.")
    counter_id = named or requested_counter or user["id"]
    if not await barn_members.members(db, barn_id, envelopes.FACILITY_COUNTERSIGNER_ROLES, only=[counter_id]):
        raise envelopes.SendRefused(422, "countersigner_not_barn_management",
                                    "The barn's countersigner is one of this barn's managers.")
    return await envelopes.resolve_signers(db, doc=doc, barn_id=barn_id, sender=user, student=student,
                                           facility_countersigner_user_id=counter_id)


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter()

    def _manager(user: Dict[str, Any]) -> None:
        if not envelopes.enabled():
            raise HTTPException(status_code=404, detail="Not found")
        if (user or {}).get("role") not in DOCUMENT_MANAGER_ROLES:
            raise HTTPException(status_code=403, detail="Admin/Manager only")

    @router.get("/document-signatures/docusign-send/mode")
    async def docusign_send_mode(user=Depends(get_current_user)):
        _manager(user)
        return {"mode": envelopes.mode(), "document_types": sorted(envelopes.SEND_TYPES)}

    @router.post("/document-signatures/requests/{request_id}/docusign-send")
    async def docusign_send(request_id: str, body: DocuSignSendIn, request: Request, user=Depends(get_current_user)):
        from core import agreement_texts as texts
        from routes.document_signatures import _load_request_or_404, _load_student_profile, _load_template_or_404
        _manager(user)
        if (body.agreement_text_version_id is None) != (body.agreement_text_sha256 is None):
            # FF-30-R005 PR A: half a reference names no version, so it is refused before anything is claimed.
            raise HTTPException(status_code=422, detail={
                "code": "agreement_text_reference_incomplete",
                "message": "Name both the agreement text version and its hash, or neither."})
        send_mode = envelopes.mode()
        if send_mode not in (envelopes.MODE_SANDBOX, envelopes.MODE_LIVE):
            raise HTTPException(status_code=409, detail={"code": f"docusign_send_{send_mode}",
                                                         "message": "Sending for signature is not set up here."})
        doc = await _load_request_or_404(db, user, request_id)
        if doc.get("guardian_envelope_of"):
            raise HTTPException(status_code=422, detail={"code": "guardian_copy",
                                                         "message": "Send the agreement itself, not a guardian's copy."})
        if doc.get("provider_envelope_id"):
            raise HTTPException(status_code=409, detail={"code": "already_sent",
                                                         "message": "This agreement has already been sent for signature."})
        if doc.get("workflow_kind") != WORKFLOW_PROVIDER_SIGNATURE or doc.get("provider") != PROVIDER_DOCUSIGN \
                or doc.get("document_type") not in envelopes.SEND_TYPES:
            raise HTTPException(status_code=422, detail={
                "code": "not_a_docusign_agreement",
                "message": "This document is an in-app acknowledgement, not a DocuSign agreement."})
        from core import template_approvals
        new_envelope_refused = None
        if template_approvals.enabled():
            # FF-30-R001 PR A: nothing is issued from a template that isn't approved, and the refusal writes nothing.
            # What an earlier send may have left (an envelope DocuSign never confirmed, a boarding check, a guardian
            # copy the request doesn't record yet) is still found and recorded, but nothing new is created
            # (docusign_envelopes.send, guardian_envelopes.fan_out). It isn't refused for a missing template here: a
            # boarding check needs none, and a send that renders the text still reads it (agreement_text, 404).
            if body.boarding_recovery_only:
                pass  # a check only looks for an earlier envelope; docusign_envelopes.send creates none for it
            elif await _earlier_attempts(db, doc):
                from core.document_workflows import DOCUMENT_TEMPLATES_COLLECTION
                template = await db[DOCUMENT_TEMPLATES_COLLECTION].find_one(
                    {"id": doc["template_id"], "barn_id": doc["barn_id"]}, {"_id": 0})
                refused = template_approvals.refusal(template, refused=template_approvals.SEND)
                if refused:
                    new_envelope_refused = envelopes.SendRefused(409, refused["code"], refused["message"])
            else:
                # A guardian request that a guardian signed, or whose copies all ended, says so first, as it does
                # switched off (guardian_envelopes.fan_out).
                from core import guardian_envelopes
                over = await guardian_envelopes.ended(db, collection=DOCUMENT_REQUESTS_COLLECTION, parent=doc)
                if over:
                    raise HTTPException(status_code=over.status, detail=_refusal(over))
                template_approvals.require(await _load_template_or_404(db, user, doc["template_id"]),
                                           refused=template_approvals.SEND)
        barn_id = resolve_barn_id(user)

        async def agreement_text():
            template = await _load_template_or_404(db, user, doc["template_id"])
            try:
                text_row = await texts.latest(db, barn_id=barn_id, template_id=template["id"])
            except texts.AgreementTextError:
                raise HTTPException(status_code=409, detail={"code": "agreement_text_integrity_failed",
                                                             "message": "The stored agreement text fails its check and cannot be sent."})
            if not text_row:
                raise HTTPException(status_code=422, detail={"code": "agreement_text_required",
                                                             "message": "Store this agreement's text before sending it for signature."})
            reviewed = (body.agreement_text_version_id, body.agreement_text_sha256)
            # The row checked here is the row rendered and sent, so a version added after this check is not sent.
            # A fixed-term issue reaches here only once send() has claimed the request (it reads its text after
            # looking for an earlier envelope), so there a refusal leaves a failed attempt, which can be sent again.
            if reviewed != (None, None) and reviewed != (text_row["id"], text_row["sha256"]):
                newest = text_row["version"]
                raise HTTPException(status_code=409, detail={
                    "code": "agreement_text_version_changed", "current_version": newest,
                    "message": f"The stored text of this agreement is now version {newest}, not the version you "
                               f"reviewed. Review version {newest}, then send it."})
            # FF-30-R009: a draft made by an approved amendment is sent only on the text its signer approved.
            approved = doc.get("amendment") or {}
            if approved.get("text_version_id") and approved["text_version_id"] != text_row["id"]:
                raise HTTPException(status_code=409, detail={
                    "code": "amendment_text_changed", "approved_version": approved.get("text_version"),
                    "current_version": text_row["version"],
                    "message": f"This amendment was approved on version {approved.get('text_version')} of the "
                               f"agreement, and its stored text is now version {text_row['version']}. Propose the "
                               "change again so the signer approves the text that is sent."})
            title = str(doc.get("display_name") or template.get("display_name") or "Agreement")
            return title, text_row

        async def prepare_boarding_issue():
            pair = await boarding_issue_signers(db, doc, user, barn_id, body.facility_countersigner_user_id)
            title, text_row = await agreement_text()
            return title, text_row, pair

        try:
            if doc.get("boarding_term") is not None:
                if not body.boarding_recovery_only and body.boarding_confirmed_mode != send_mode:
                    raise envelopes.SendRefused(409, "boarding_mode_changed",
                                                "Review the current delivery mode and recipients before sending.")
                written = await envelopes.send(db, collection=DOCUMENT_REQUESTS_COLLECTION, doc=doc, send_mode=send_mode,
                                               prepare_boarding_issue=prepare_boarding_issue, extra_update={},
                                               boarding_recovery_only=body.boarding_recovery_only,
                                               new_envelope_refused=new_envelope_refused)
            else:
                if body.boarding_recovery_only:
                    raise envelopes.SendRefused(422, "not_a_boarding_offer",
                                                "Checking an earlier boarding offer requires a fixed-term boarding request.")
                guardians = False
                try:
                    title, text_row = await agreement_text()
                    student = await _load_student_profile(db, user, doc.get("subject_student_profile_id"))
                    minor = envelopes.is_minor(doc, student)
                    guardians = minor and not (doc.get("amends_request_id") or doc.get("amendment"))
                    # A guardian's copy doesn't carry an amendment's cover page yet (guardian_envelopes.child_row), so
                    # it would read as an ordinary agreement: refused until C2b (the lead's review of #2009).
                    refused = envelopes.SendRefused(
                        409, "amendment_guardian_copies_not_ready",
                        "This change's signer now needs a guardian to sign, and a guardian's copy can't carry the "
                        "change's cover page yet. Void this draft and send a new agreement instead.") \
                        if minor and not guardians else None
                    signers = None if minor else await envelopes.resolve_signers(
                        db, doc=doc, barn_id=barn_id, sender=user, student=student,
                        facility_countersigner_user_id=body.facility_countersigner_user_id)
                except (HTTPException, envelopes.SendRefused) as stopped:
                    # While an attempt may have reached DocuSign, a refusal before the send (the text or its template
                    # changed, a signer can't sign) looks that attempt up first, as send() does with its own refusals:
                    # found, it is recorded; none there, the refusal stands and the attempt is settled, so the request
                    # is never held by an attempt that can't be sent, recovered or voided (the lead's reviews of #2012,
                    # point 1, and #2028, point 2).
                    if not (doc.get(envelopes.SEND_FIELD) or {}).get("uncertain"):
                        raise
                    title = text_row = signers = None
                    refused = _held(stopped)
                if guardians:
                    return await _send_to_guardians(doc, student, body, request, user, barn_id, title, text_row, send_mode,
                                                    new_envelope_refused)
                written = await envelopes.send(
                    db, collection=DOCUMENT_REQUESTS_COLLECTION, doc=doc, title=title,
                    text_row=text_row, signers=signers, send_mode=send_mode, extra_update={},
                    new_envelope_refused=new_envelope_refused, refused=refused)
        except envelopes.SendRefused as refused:
            if isinstance(getattr(refused, "held", None), HTTPException):
                raise refused.held   # a refusal before the send, answered as it was
            raise HTTPException(status_code=refused.status, detail=_refusal(refused))
        doc = await db[DOCUMENT_REQUESTS_COLLECTION].find_one({"id": doc["id"], "barn_id": doc["barn_id"]}, {"_id": 0})
        sent = doc.get(envelopes.SEND_FIELD) or {}
        roles = [s["role"] for s in ((sent.get("sent") or {}).get("signers") or [])]
        await audit.record(action="document_request.docusign_sent", user=user, request=request,
                           resource_type="document_request", resource_id=doc["id"],
                           metadata={**audit_safe_document_metadata(doc), "docusign_mode": send_mode,
                                     "signer_roles": roles,
                                     "adopted_earlier_envelope": bool(written.get(f"{envelopes.SEND_FIELD}.adopted_earlier_envelope"))},
                           _db=db)
        projected = project_document_record(doc, include_provider_refs=False)
        went = (sent.get("sent") or {}).get("text")
        projected["docusign_send"] = {"state": sent.get("state"), "mode": (sent.get("sent") or {}).get("mode"),
                                      "sent_at": sent.get("sent_at"),
                                      "signer_roles": roles,
                                      # FF-30-R005 PR A: the version that went, which for an earlier envelope a retry
                                      # adopted is the one it was sent with (None when that is not on record).
                                      "text_version": text_version(went) if went else None,
                                      "adopted_earlier_envelope": bool(sent.get("adopted_earlier_envelope"))}
        return projected

    async def _send_to_guardians(doc, student, body, request, user, barn_id, title, text_row, send_mode,
                                 new_envelope_refused=None):
        """Founder, 28 Oct: one envelope to every verified guardian; the first
        signature completes the request (core/guardian_envelopes.py). Each
        guardian named on the request is checked by the guardian guard on its
        own; only those it accepts are sent one. A minor never signs."""
        from core import guardian_envelopes as fanout
        from core.minor_safety import (
            DECISION_ALLOW,
            audit_safe_guardian_minor_metadata,
            guardian_minor_public_error_detail,
            guardian_minor_workflow_gate,
            load_guardian_minor_authority_rows,
        )
        from routes.document_signatures import _document_guard_workflow
        if not student:
            raise HTTPException(status_code=422, detail={
                "code": "student_profile_required",
                "message": "An agreement about a minor names the student profile, so each guardian can be checked."})
        workflow = doc.get("guardian_guard_workflow") or _document_guard_workflow(doc.get("document_type"))
        links, consents = await load_guardian_minor_authority_rows(
            db, barn_id=barn_id, student_profile_ids=[student.get("id")], workflow=workflow)
        # Every verified guardian (founder, 28 Oct): the student's current
        # guardian links, and anyone the request names; each is checked alone.
        linked = [str(link.get("guardian_user_id")) for link in links
                  if link.get("status") == "active" and link.get("guardian_user_id")]
        named = [str(u) for u in doc.get("required_signer_user_ids") or []]
        minor_ids = {str(doc.get("subject_user_id") or ""), str(student.get("user_id") or "")}
        candidates = [g for g in dict.fromkeys(linked + named) if g and g not in minor_ids]
        verified, last_gate = [], None
        for gid in dict.fromkeys(candidates):
            gate = guardian_minor_workflow_gate(
                workflow=workflow, students=[student], guardian_links=links, workflow_consents=consents, barn_id=barn_id,
                participant_user_ids=[gid],
                scope_reference=doc.get("guardian_guard_scope_reference") or f"document_request:{doc['id']}",
                policy_version=doc.get("guardian_guard_policy_version") or f"{doc.get('document_type')}-v1",
                expected_state_token=doc.get("guardian_guard_state_token"),
                require_guardian_participant=True, action="document_request.docusign_send")
            last_gate = gate
            # The guard must name this person as a qualifying guardian: an
            # "allow" with nobody qualifying (a student now an adult) is not one.
            if gate["decision"] == DECISION_ALLOW and gid in [str(q) for q in gate.get("qualifying_guardian_user_ids") or []]:
                verified.append(gid)
        if not verified:
            gate = last_gate or {"decision": "block"}
            await audit.record(action="document_request.guardian_minor_blocked", user=user, request=request,
                               resource_type="document_request", resource_id=doc["id"], outcome="denied",
                               status_code=403, metadata=audit_safe_guardian_minor_metadata(gate), _db=db)
            raise HTTPException(status_code=403, detail=guardian_minor_public_error_detail(gate))
        countersigner = envelopes.countersigner_plan(doc, user, body.facility_countersigner_user_id)
        try:
            outcome = await fanout.fan_out(
                db, collection=DOCUMENT_REQUESTS_COLLECTION, parent=doc, guardians=verified, countersigner=countersigner,
                title=title, text_row=text_row, send_mode=send_mode,
                extra_update={"guardian_guard_state_token": last_gate.get("state_token") or doc.get("guardian_guard_state_token"),
                              # the completion check (guardian_envelopes._still_verified) uses this same workflow
                              "guardian_guard_workflow": workflow},
                new_envelope_refused=new_envelope_refused)
        except envelopes.SendRefused as refused:
            raise HTTPException(status_code=refused.status, detail=_refusal(refused))
        # Sending the rest that reached none of the missing guardians sent nothing: it is not reported as a send
        # (and fan_out wrote nothing to the request for it).
        retry_sent_nothing = bool(outcome.get("sent_nothing_new"))
        if not outcome["sent"] or retry_sent_nothing:
            errors = list(outcome.get("errors", {}).values())
            if new_envelope_refused is not None:
                # FF-30-R001 PR A: nothing earlier was found, and nothing new may be sent: say why, not "try again".
                # Any other failure (a lookup that couldn't be made, a copy still being sent) is said first.
                others = [e for e in errors if e is not new_envelope_refused]
                if not others:
                    raise HTTPException(status_code=new_envelope_refused.status, detail=_refusal(new_envelope_refused))
                errors = others
            first = next((e for e in errors if e.provider_error), errors[0] if errors else None)
            code = first.code if first else next(iter(outcome["refused"].values()), "not_sent")
            detail = {"code": code, "message": (first.message if first and code == "send_in_progress" else
                                                "None of the missing copies could be sent. Nothing was sent twice.")
                      if retry_sent_nothing else "No guardian's copy could be sent. Nothing was sent twice; try again."}
            if first and first.provider_error:
                detail.update(message=first.message, docusign_error=first.provider_error)
            raise HTTPException(status_code=502 if code.startswith("docusign") else 409, detail=detail)
        doc = await db[DOCUMENT_REQUESTS_COLLECTION].find_one({"id": doc["id"], "barn_id": doc["barn_id"]}, {"_id": 0})
        await audit.record(action="document_request.docusign_sent_to_guardians", user=user, request=request,
                           resource_type="document_request", resource_id=doc["id"],
                           metadata={**audit_safe_document_metadata(doc), "docusign_mode": outcome.get("mode") or send_mode,
                                     "guardian_copies_sent": len(outcome["sent"]),
                                     "guardian_copies_not_sent": len(outcome["refused"]),
                                     "guardians_not_verified": len(set(candidates) - set(verified))},
                           _db=db)
        projected = project_document_record(doc, include_provider_refs=False)
        projected["docusign_send"] = {"state": "sent_to_guardians", "mode": outcome.get("mode") or send_mode,
                                      "guardian_copies_sent": len(outcome["sent"]),
                                      "guardian_copies_not_sent": len(outcome["refused"])}
        return projected

    return router


def build_platform_router(*, db, get_current_user) -> APIRouter:
    """The DocuSign sign-in check: platform credentials, so a super admin
    with a fresh step-up only, audited, read-only, and 404 while the switch
    is off. Mounted without the facility-product gate (break-glass does the
    same), since a super admin may hold no barn here."""
    router = APIRouter()

    @router.get("/document-signatures/docusign-send/sign-in-check")
    async def docusign_sign_in_check(request: Request, user=Depends(get_current_user)):
        import asyncio
        from core import privileged_session
        from core.permissions import require_platform_role
        if not envelopes.enabled():
            raise HTTPException(status_code=404, detail="Not found")
        require_platform_role(user, "super_admin")
        privileged_session.enforce_step_up(user)
        result = {"mode": envelopes.mode(), **await asyncio.to_thread(envelopes.sign_in_check)}
        await audit.record(action="admin.docusign.sign_in_checked", user=user, request=request,
                           resource_type="integration", resource_id="docusign", outcome="success", status_code=200,
                           metadata={"mode": result["mode"], "sign_in_ok": bool(result.get("ok")), "category": result.get("category"),
                                     "docusign_error": result.get("docusign_error"), "cached": result.get("cached")},
                           _db=db)
        return result

    return router
