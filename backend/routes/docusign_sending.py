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

import logging
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from pymongo.errors import PyMongoError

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

logger = logging.getLogger(__name__)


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


AMENDMENTS_OFF = ("Changes to signed agreements are switched off here, so this approved change isn't sent. It can be "
                  "sent once they are switched on again.")
GUARDIANS_UNCHECKED = {"code": "guardians_not_checked",
                       "message": "This agreement's guardians couldn't be checked just now, so nothing was sent. "
                                  "Try again."}


async def _copies_unconfirmed(db, doc) -> bool:
    """Whether a guardian copy of this request has an attempt that may have created an envelope, with none recorded."""
    from core import guardian_envelopes as fanout
    return bool(await db[DOCUMENT_REQUESTS_COLLECTION].find_one(
        {fanout.PARENT_FIELD: doc["id"], "barn_id": doc["barn_id"], "provider_envelope_id": None,
         f"{envelopes.SEND_FIELD}.uncertain.0": {"$exists": True}}, {"_id": 1}))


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
        if doc.get("amends_request_id") or doc.get("amendment"):
            # The lead's review of #2095 (7823962284), point 2: with agreement_amendments off, an approved draft of
            # either kind isn't sent. An attempt that may already have reached DocuSign is still looked up, as with a
            # template that isn't approved: found, it is recorded; none there, the refusal stands.
            from core import agreement_amendments
            if not agreement_amendments.enabled():
                off = envelopes.SendRefused(409, "agreement_amendments_off", AMENDMENTS_OFF)
                if body.boarding_recovery_only or not await _earlier_attempts(db, doc):
                    raise HTTPException(status_code=409, detail=_refusal(off))
                new_envelope_refused = new_envelope_refused or off
        # #1588: an emergency veterinary care authorization prints the horse it names, and a new one is issued only
        # while that binding is current (core/emergency_vet_form.send_binding). One that names no horse, whose horse
        # left the barn, or whose horse changed owners since it was requested would count for nobody, so staff make a
        # new request. An attempt that may already have reached DocuSign is still looked up, as with a template that
        # isn't approved: found, it is recorded; none there, the refusal stands. Read from the request, never a
        # guardian's copy (which names no horse), and printed on every copy.
        from core import emergency_vet_form
        horse_name, unbound = await emergency_vet_form.send_binding(db, doc)
        if unbound:
            stale = envelopes.SendRefused(409, unbound["code"], unbound["message"])
            if body.boarding_recovery_only or not await _earlier_attempts(db, doc):
                raise HTTPException(status_code=409, detail=_refusal(stale))
            new_envelope_refused = new_envelope_refused or stale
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
                    # A change its guardians decided goes to them, each copy carrying its cover page
                    # (guardian_envelopes.child_row; C2b). One its adult signer decided goes to nobody else: a signer
                    # who now needs a guardian is refused, and the barn sends a new agreement.
                    # Who approved it is recorded on the draft (amendment.decided_by), never read from the roles
                    # copied from the agreement it amends (CodeRabbit on #2095); a draft made before that was
                    # recorded falls back to those roles.
                    decided_by = (doc.get("amendment") or {}).get("decided_by")
                    adult_decided = bool(doc.get("amends_request_id") or doc.get("amendment")) and (
                        decided_by == "signer" if decided_by else "guardian" not in (doc.get("signer_roles") or []))
                    guardians = minor and not adult_decided
                    refused = envelopes.SendRefused(
                        409, "amendment_signer_needs_guardian",
                        "This change was approved by its signer, who now needs a guardian to sign. Void this draft "
                        "and send a new agreement instead.") if minor and adult_decided else None
                    signers = None if minor else await envelopes.resolve_signers(
                        db, doc=doc, barn_id=barn_id, sender=user, student=student,
                        facility_countersigner_user_id=body.facility_countersigner_user_id)
                except (HTTPException, envelopes.SendRefused) as stopped:
                    # While an attempt may have reached DocuSign, a refusal before the send (the text or its template
                    # changed, a signer can't sign) looks that attempt up first, as send() does with its own refusals:
                    # found, it is recorded; none there, the refusal stands and the attempt is settled, so the request
                    # is never held by an attempt that can't be sent, recovered or voided (the lead's reviews of #2012,
                    # point 1, and #2028, point 2).
                    # A guardian draft's attempts are on its copies (one per guardian), so those are looked up the
                    # same way (CodeRabbit on #2095).
                    copies_unconfirmed = not (doc.get(envelopes.SEND_FIELD) or {}).get("uncertain") \
                        and await _copies_unconfirmed(db, doc)
                    if not (doc.get(envelopes.SEND_FIELD) or {}).get("uncertain") and not copies_unconfirmed:
                        raise
                    title = text_row = signers = None
                    refused = _held(stopped)
                    if copies_unconfirmed:
                        guardians = True
                        try:
                            student = await _load_student_profile(db, user, doc.get("subject_student_profile_id"))
                        except HTTPException:
                            # The copies are looked up without it; nobody can be checked as a guardian, so nobody is
                            # told (CodeRabbit 4971749807 on #2095).
                            student = None
                if guardians:
                    return await _send_to_guardians(doc, student, body, request, user, barn_id, title, text_row, send_mode,
                                                    refused if refused is not None else new_envelope_refused,
                                                    horse_name=horse_name)
                written = await envelopes.send(
                    db, collection=DOCUMENT_REQUESTS_COLLECTION, doc=doc, title=title,
                    text_row=text_row, signers=signers, send_mode=send_mode, extra_update={},
                    new_envelope_refused=new_envelope_refused, refused=refused, horse_name=horse_name)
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

    async def _claim_for_copies(doc) -> Dict[str, Any]:
        """Holds the request while its copies are sent (guardian_envelopes.SEND_CLAIM): never one voided, or one whose
        void holds it (an amendment draft's, core/agreement_amendments._void_guardian_draft), and one send at a time.
        A claim left by a send that never finished is taken over after envelopes.CLAIM_STALE_AFTER. Returns the filter
        that matches this claim, to let it go."""
        import uuid
        from datetime import datetime, timedelta, timezone
        from core import agreement_amendments as amendments
        from core import guardian_envelopes as fanout
        clock = datetime.now(timezone.utc)
        claim_id = uuid.uuid4().hex
        scope = {"id": doc["id"], "barn_id": doc["barn_id"]}
        took = await db[DOCUMENT_REQUESTS_COLLECTION].update_one(
            {**scope, "local_status": {"$ne": "voided"},
             "$and": [{"$or": [{amendments.VOID_CLAIM: {"$exists": False}},
                               {f"{amendments.VOID_CLAIM}.at": {
                                   "$lt": (clock - timedelta(seconds=amendments.VOID_CLAIM_SECONDS)).isoformat()}}]},
                      {"$or": [{fanout.SEND_CLAIM: {"$exists": False}},
                               {f"{fanout.SEND_CLAIM}.at": {"$lt": (clock - envelopes.CLAIM_STALE_AFTER).isoformat()}}]}]},
            # A void claim taken over here is stale (the filter above): it is cleared, so the void that left it, if it
            # only stalled, can't end the draft once copies go (its writes need its claim; the lead on #2117, change 6).
            {"$set": {fanout.SEND_CLAIM: {"id": claim_id, "at": clock.isoformat()}},
             "$unset": {amendments.VOID_CLAIM: ""}})
        if took.matched_count != 1:
            current = await db[DOCUMENT_REQUESTS_COLLECTION].find_one(scope, {"_id": 0, "local_status": 1}) or {}
            if current.get("local_status") == "voided":
                raise HTTPException(status_code=409, detail={"code": "request_voided",
                                                             "message": "This agreement was voided, so it can't be sent."})
            raise HTTPException(status_code=409, detail={
                "code": "send_in_progress",
                "message": "This agreement is being sent or voided just now. Check again in a few minutes."})
        return {**scope, f"{fanout.SEND_CLAIM}.id": claim_id}

    async def _send_to_guardians(doc, student, body, request, user, barn_id, title, text_row, send_mode,
                                 new_envelope_refused=None, horse_name=None):
        """Founder, 28 Oct: one envelope to every verified guardian; the first
        signature completes the request (core/guardian_envelopes.py). Each
        guardian named on the request is checked by the guardian guard on its
        own; only those it accepts are sent one. A minor never signs."""
        from core import guardian_envelopes as fanout
        from core.minor_safety import audit_safe_guardian_minor_metadata, guardian_minor_public_error_detail
        if not student and text_row is not None:
            raise HTTPException(status_code=422, detail={
                "code": "student_profile_required",
                "message": "An agreement about a minor names the student profile, so each guardian can be checked."})
        # Every stored copy with an attempt that may have reached DocuSign and no envelope recorded is looked up on any
        # send, whoever it went to and whatever their standing now (withheld, refused by the guard, an account that
        # can't sign) or the profile's: found, it is recorded; none there, its attempt is settled, so it never holds
        # the request (an amendment's draft can be voided). It is never sent anew, and its guardian is told it was sent
        # only while verified now (CodeRabbit on #2095: 4971749794, 4971749796, 4971749807, and review 6403331752's
        # finding on retry eligibility; settling a copy found ended tells its guardian as the webhook would:
        # guardian_envelopes.fan_out).
        unconfirmed = [str(c["guardian_user_id"]) for c in await db[DOCUMENT_REQUESTS_COLLECTION].find(
            {fanout.PARENT_FIELD: doc["id"], "barn_id": doc["barn_id"], "provider_envelope_id": None,
             f"{envelopes.SEND_FIELD}.uncertain.0": {"$exists": True}}, {"_id": 0, "guardian_user_id": 1}).to_list(None)
            if c.get("guardian_user_id")]
        # Every verified guardian (founder, 28 Oct): the student's current guardian links, and anyone the request
        # names; each is checked alone (guardian_envelopes.verified_guardians, which an amendment's deciders share).
        verified, candidates, workflow, last_gate = [], [], doc.get("guardian_guard_workflow"), {}
        stopped = None   # why nothing new may go to anyone: answered once the copies above are looked up
        if student:
            try:
                found = await fanout.verified_guardians(db, doc=doc, student=student,
                                                        action="document_request.docusign_send",
                                                        expected_state_token=doc.get("guardian_guard_state_token"))
                verified, candidates, workflow, last_gate = (found["verified"], found["candidates"], found["workflow"],
                                                             found["last_gate"])
            except PyMongoError:
                # Whom a copy may go to can't be read (the withheld guardians, HLF-115): nothing new is sent, and
                # nothing is claimed unless a copy is to be looked up (the lead's review of #2095, 7823962284).
                if text_row is not None:
                    stopped = HTTPException(status_code=503, detail=dict(GUARDIANS_UNCHECKED))
        blocked_gate = None   # the guard's refusal, audited when it is the answer
        if text_row is None:
            # Refused before any copy goes: only those copies are looked up, and nothing new is sent (fan_out, with no
            # text). A guardian verified now hears of a copy found.
            guardians = [g for g in unconfirmed if g in verified]
        else:
            guardians = verified
            if not verified and stopped is None:
                blocked_gate = last_gate or {"decision": "block"}
                stopped = HTTPException(status_code=403, detail=guardian_minor_public_error_detail(blocked_gate))
        lookup_only = [g for g in unconfirmed if g not in guardians]

        async def refuse(held: HTTPException):
            if blocked_gate is not None and held is stopped:
                await audit.record(action="document_request.guardian_minor_blocked", user=user, request=request,
                                   resource_type="document_request", resource_id=doc["id"], outcome="denied",
                                   status_code=403, metadata=audit_safe_guardian_minor_metadata(blocked_gate), _db=db)
            raise held
        if stopped is not None:
            if not lookup_only:
                await refuse(stopped)
            new_envelope_refused = _held(stopped)
        if not guardians and not lookup_only:
            held = getattr(new_envelope_refused, "held", None)
            raise held if isinstance(held, HTTPException) else HTTPException(
                status_code=new_envelope_refused.status, detail=_refusal(new_envelope_refused))
        countersigner = envelopes.countersigner_plan(doc, user, body.facility_countersigner_user_id)
        claim = await _claim_for_copies(doc)
        try:
            outcome = await fanout.fan_out(
                db, collection=DOCUMENT_REQUESTS_COLLECTION, parent=doc, guardians=guardians, countersigner=countersigner,
                title=title, text_row=text_row, send_mode=send_mode,
                extra_update={} if text_row is None or stopped is not None else {
                    "guardian_guard_state_token": last_gate.get("state_token") or doc.get("guardian_guard_state_token"),
                    # the completion check (guardian_envelopes._still_verified) uses this same workflow
                    "guardian_guard_workflow": workflow},
                new_envelope_refused=new_envelope_refused, lookup_only=lookup_only, horse_name=horse_name)
        except envelopes.SendRefused as refused:
            raise HTTPException(status_code=refused.status, detail=_refusal(refused))
        finally:
            # A failure to let the claim go is logged, never the answer: the copies went (or didn't) either way, and
            # the claim is taken over once stale (CodeRabbit 4971749821 on #2095: it replaced a send's answer, and the
            # send's audit entry was never written).
            try:
                await db[DOCUMENT_REQUESTS_COLLECTION].update_one(claim, {"$unset": {fanout.SEND_CLAIM: ""}})
            except PyMongoError as error:
                logger.warning("guardian copies of request %s: the send's claim wasn't let go (%s); it is taken over "
                               "once stale", doc["id"], type(error).__name__)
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
                    held = getattr(new_envelope_refused, "held", None)   # a refusal before the send, as it was raised
                    if isinstance(held, HTTPException):
                        await refuse(held)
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
        projected = fanout.without_staff_flags(project_document_record(doc, include_provider_refs=False), doc, user,
                                               await fanout.students_guarded_by(db, user))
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
