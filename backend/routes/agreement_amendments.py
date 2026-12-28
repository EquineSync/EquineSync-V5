"""FF-30-R009 PR A: amendments of a signed agreement (core/agreement_amendments.py), behind
COMMS_FEATURES=agreement_amendments. Every route answers 404 unless both it and signature sending are on.

Staff (barn management of the agreement's barn, DOCUMENT_MANAGER_ROLES as send checks them) read, propose, withdraw
and void an unsent approved draft; the signer reads the proposal waiting for
them, both texts side by side, and approves or declines it. A minor's agreement is decided by its verified guardians,
never the minor (PR C2b)."""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from core import agreement_amendments as amendments
from core import audit
from core import student_reach
from core.db import db as default_db
from core.document_workflows import DOCUMENT_REQUESTS_COLLECTION
from core.tenancy import barn_filter
from routes.document_signatures import DOCUMENT_MANAGER_ROLES   # the send route's check, so the two never drift


class ProposeIn(BaseModel):
    text_version_id: str
    text_sha256: str
    effective_from: str
    effects: str


class DecisionIn(BaseModel):
    accept: bool
    terms_hash: str


def build_router(*, db=None, get_current_user) -> APIRouter:
    router = APIRouter()
    database = db if db is not None else default_db

    switched_on = amendments.switched_on   # also mounted ahead of the facility gate (server.py)

    async def staff_request(user: Dict[str, Any], request_id: str) -> Dict[str, Any]:
        if (user or {}).get("role") not in DOCUMENT_MANAGER_ROLES:
            raise HTTPException(403, "Only the barn's management amends an agreement.")
        doc = await database[DOCUMENT_REQUESTS_COLLECTION].find_one(barn_filter(user, {"id": request_id}), {"_id": 0})
        student = {"profile_id": (doc or {}).get("subject_student_profile_id"),
                   "account_id": (doc or {}).get("subject_user_id")}
        # One withheld from the student is answered as if it weren't there, whatever their role. An agreement that names
        # no student withholds nobody: core.agreement_amendments says why it can't be amended.
        if not doc or (any(student.values()) and await student_reach.out_of_reach(database, user.get("id"), **student)):
            raise HTTPException(404, "Document request not found")
        return doc

    async def signer_request(user: Dict[str, Any], request_id: str) -> Dict[str, Any]:
        """The agreement whose change this person may decide: one they signed, or a minor's, whose deciding guardians
        are worked out by the core read itself (agreement_amendments.deciders), never the minor."""
        doc = await database[DOCUMENT_REQUESTS_COLLECTION].find_one(
            barn_filter(user, {"id": request_id, "guardian_envelope_of": {"$exists": False}}), {"_id": 0})
        if not doc or not user.get("id") or (not amendments.by_guardians(doc)
                                             and doc.get("subject_user_id") != user.get("id")):
            raise HTTPException(404, amendments.NOTHING_WAITING)
        return doc

    async def note(action: str, user, request: Request, doc: Dict[str, Any], **metadata) -> None:
        await audit.record(action=action, user=user, request=request, resource_type="document_request",
                           resource_id=doc["id"], metadata=metadata, _db=database)

    @router.get("/document-signatures/requests/{request_id}/amendments")
    async def read(request_id: str, user=Depends(get_current_user)):
        switched_on()
        doc = await staff_request(user, request_id)
        record = await amendments.record_for(database, doc)
        if record:
            record = await amendments.settle_for_reading(database, doc, record)
        # The text version it was signed on, read from the send record even before any amendment exists: the propose
        # form compares the newest stored text with it.
        signed = await amendments.signed_text_of(database, doc) or {}
        # Whether the checks that don't depend on the text would refuse a proposal, and why: Propose is offered only
        # where those pass. A proposal still runs the rest: the text, newest-version and version-count checks, its
        # date, one proposal pending at a time, none while an approval waits to be signed, and the stale check. The
        # form's earliest date is the server's day, which the date is checked against.
        refusal = await amendments.proposal_refusal(database, doc, user)
        shown = amendments.view(record)
        await amendments.say_held(database, doc, record, shown)
        if shown["pending"]:   # whether the signer was told of the change waiting for them (tell_signer)
            number = shown["pending"]["number"]
            shown["pending"]["signer_told"] = await amendments.signer_told(database, request=doc, number=number)
            # and whether they can still open it in My Documents (None when that read failed: the panel says nothing)
            shown["pending"]["signer_can_open"] = await amendments.signer_can_still_open(database, doc)
        return {"request_id": doc["id"], **shown, "signed_text_version": signed.get("version"),
                # A minor's agreement is decided by its guardians: the panel says "a guardian", never "the signer".
                "by_guardians": amendments.by_guardians(doc),
                "may_propose": refusal is None, "cannot_propose_because": refusal, "today": amendments.utc_today()}

    @router.post("/document-signatures/requests/{request_id}/amendments")
    async def propose(request_id: str, body: ProposeIn, request: Request, user=Depends(get_current_user)):
        switched_on()
        doc = await staff_request(user, request_id)
        record, committed = await amendments.propose(
            database, request=doc, user=user, text_version_id=body.text_version_id, text_sha256=body.text_sha256,
            effective_from=body.effective_from, effects=body.effects)
        # Answered and audited as committed: a withdrawal or decision landing before the save's re-read changes only
        # what the record shows next.
        await note("agreement_amendment.proposed", user, request, doc, agreement_id=record["id"],
                   number=committed["number"], effective_from=committed["effective_from"])
        # The signer hears of it in the app; the proposal stands whether or not the notice could be written.
        await amendments.tell_signer(database, request=doc, number=committed["number"])
        return {"request_id": doc["id"], **amendments.view(record),
                "proposed": {"number": committed["number"], "effective_from": committed["effective_from"],
                             "terms_hash": committed["terms_hash"]}}

    @router.post("/document-signatures/requests/{request_id}/amendments/{number}/withdraw")
    async def withdraw(request_id: str, number: int, request: Request, user=Depends(get_current_user)):
        switched_on()
        doc = await staff_request(user, request_id)
        record = await amendments.withdraw(database, request=doc, number=number)
        await note("agreement_amendment.withdrawn", user, request, doc, agreement_id=record["id"], number=number)
        return {"request_id": doc["id"], **amendments.view(record)}

    @router.post("/document-signatures/requests/{request_id}/amendments/{number}/void-draft")
    async def void_draft(request_id: str, number: int, request: Request, user=Depends(get_current_user)):
        switched_on()
        doc = await staff_request(user, request_id)
        record, how = await amendments.void_draft(database, request=doc, user=user, number=number)
        # how DocuSign had it, or signed_not_verified (core/agreement_amendments.void_draft)
        await note("agreement_amendment.draft_voided", user, request, doc, agreement_id=record["id"], number=number,
                   docusign=how)
        return {"request_id": doc["id"], **amendments.view(record)}

    @router.get("/owner-portal/documents/{request_id}/amendment")
    async def waiting(request_id: str, user=Depends(get_current_user)):
        switched_on()
        doc = await signer_request(user, request_id)
        return await amendments.pending_for_signer(database, request=doc, user=user)

    @router.post("/owner-portal/documents/{request_id}/amendment/{number}/decision")
    async def decide(request_id: str, number: int, body: DecisionIn, request: Request, user=Depends(get_current_user)):
        switched_on()
        doc = await signer_request(user, request_id)
        out = await amendments.decide(database, request=doc, user=user, number=number, accept=body.accept,
                                      terms_hash=body.terms_hash)
        await note("agreement_amendment.approved" if body.accept else "agreement_amendment.declined", user, request,
                   doc, agreement_id=out["record"]["id"], number=number, new_request_id=out["new_request_id"])
        return {"agreement_id": out["record"]["id"], "number": number, "accepted": body.accept,
                "new_request_id": out["new_request_id"]}

    return router
