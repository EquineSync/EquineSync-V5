"""Document signature and workflow foundation routes.

Build-Next-6A exposed provider readiness only. Build-Next-6C adds a local
template/request foundation. Build-Next-6E adds a sandbox-only DocuSign draft
envelope action behind an explicit env gate while keeping production sending,
signing URLs, provider callbacks, and signed-document storage deferred.
Build-Next-6F adds a live-capable, disabled-by-default DocuSign Connect
webhook receiver for status-only sync; it stores no raw provider payloads or
signed documents.
"""
from __future__ import annotations

import uuid
import os
import json
import logging
from contextlib import nullcontext
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from core import agreement_text_receipts
from core import barn_scope
from core import boarding_agreement_terms
from core import guardian_envelopes
from core import audit
from core import comms_features
from core import docusign_signed_copies
from core import signature_webhook_gate as webhook_gate
from core.db import db as default_db
from core.document_signing import (
    create_docusign_sandbox_envelope,
    document_signature_strategy_snapshot,
    docusign_account_id_matches,
    docusign_connect_configuration_matches,
    docusign_hmac_failure,
    docusign_sandbox_ready,
    docusign_webhook_envelope_id,
    docusign_webhook_ready,
    docusign_webhook_status,
    docusign_webhook_status_changed_at,
    verify_docusign_hmac,
)
from core.document_workflows import (
    DOCUMENT_REQUESTS_COLLECTION,
    DOCUMENT_TEMPLATES_COLLECTION,
    LOCAL_DOCUMENT_REQUEST_STATUSES,
    PROVIDER_DOCUSIGN,
    WORKFLOW_PROVIDER_SIGNATURE,
    SIGNER_FACILITY_COUNTERSIGNER,
    SIGNER_GUARDIAN,
    SIGNER_PLATFORM_COUNTERSIGNER,
    SIGNER_SUBJECT,
    audit_safe_document_metadata,
    build_template_contract,
    document_matrix,
    document_type_contract,
    project_document_record,
    provider_status_to_local_status,
    signer_requirements_for_subject,
)
from core.minor_safety import (
    DECISION_ALLOW,
    MINOR_STATUS_UNKNOWN,
    WORKFLOW_DOCUMENT_SIGNATURE,
    WORKFLOW_MEDIA_RELEASE,
    WORKFLOW_WAIVER,
    audit_safe_guardian_minor_metadata,
    guardian_minor_public_error_detail,
    guardian_minor_workflow_gate,
    load_guardian_minor_authority_rows,
    minor_status_for_student,
    normalize_minor_status,
    requires_guardian,
)
from core.permissions import require_capability, require_permission
from core.tenancy import barn_filter, resolve_barn_id

logger = logging.getLogger(__name__)


DOCUMENT_MANAGER_ROLES = barn_scope.BARN_MANAGEMENT_ROLES
OWNER_DOCUMENT_ROLES = {"horse_owner", "parent", "rider"}
UNREAD_BARNS = "We couldn't read all of your barns just now, so nothing is shown. Try again in a moment."
DOCUMENT_READ_CAPABILITY = "document_forms" + ":read"
TEMPLATE_STATUSES = {"draft", "active", "archived"}


class DocumentTemplateCreate(BaseModel):
    document_type: str
    provider_template_id: Optional[str] = None
    version: int = Field(default=1, ge=1)
    status: str = "draft"


class AcknowledgementDecision(BaseModel):
    """FF-30-R002 PR B: accept or refuse, naming the text version and hash read. No reason is kept (lead's review of
    #1950); one an older screen still sends is ignored."""
    decision: str
    version_id: str
    sha256: str


class DocumentRequestCreate(BaseModel):
    template_id: str
    boarding_term: Optional[Dict[str, Any]] = None
    subject_user_id: Optional[str] = None
    subject_student_profile_id: Optional[str] = None
    minor_status: Optional[str] = None
    guardian_state_token: Optional[str] = None
    guardian_user_ids: List[str] = Field(default_factory=list)
    facility_countersigner_user_id: Optional[str] = None
    platform_countersigner_user_id: Optional[str] = None
    expires_at: Optional[str] = None
    note: Optional[str] = None
    # FF-07-R002: a lease agreement names the lease (an awaiting lessee grant) its completed envelope starts.
    leasee_grant_id: Optional[str] = None
    # FF-30-R004 (COMMS_FEATURES=owner_document_contexts; refused while off): why the barn asks, and when it wants it
    # back by (not the expiry).
    purpose: Optional[str] = None
    due_at: Optional[str] = None
    # #1588: the horse an emergency veterinary care authorization is for (core/emergency_vet_form); no other form.
    authorization_horse_id: Optional[str] = None


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


def _require_document_manager(user: Dict[str, Any]) -> None:
    if (user or {}).get("role") not in DOCUMENT_MANAGER_ROLES:
        raise HTTPException(status_code=403, detail="Admin/Manager only")


def _clean_status(status: str) -> str:
    cleaned = (status or "").strip().lower()
    if cleaned not in TEMPLATE_STATUSES:
        raise HTTPException(status_code=422, detail="Invalid template status")
    return cleaned


def _projection(doc: Dict[str, Any]) -> Dict[str, Any]:
    return project_document_record(doc, include_provider_refs=False)


def _manager_request_row(doc: Dict[str, Any]) -> Dict[str, Any]:
    """Barn management's list row. FF-30-R006 (behind COMMS_FEATURES=docusign_send): a request sent to each
    guardian also says how many copies went and how many did not (counts, never who), so the rest can be sent."""
    from core import docusign_envelopes, guardian_envelopes  # call time: harnesses stub core modules
    from core import acknowledgement_receipts
    projected = _projection(doc)
    if acknowledgement_receipts.enabled():
        # FF-30-R002 PR B: an in-house acknowledgement offered in the app says where it stands, and its version.
        acknowledged = acknowledgement_receipts.summary(doc, management=True)
        if acknowledged:
            projected["acknowledgement"] = acknowledged
    if doc.get("provider") == PROVIDER_DOCUSIGN and doc.get("provider_envelope_id"):
        projected["docusign_envelope_attached"] = True
    summary = guardian_envelopes.copy_summary(doc) if docusign_envelopes.enabled() else None
    if summary:
        projected["guardian_copies"] = summary
    return projected


def _owner_document_projection(doc: Dict[str, Any]) -> Dict[str, Any]:
    from core import guardian_envelopes  # call time: harnesses stub core modules
    projected = _projection(doc)
    return {
        "id": projected.get("id"),
        "kind": "document_request",
        "display_name": projected.get("display_name") or projected.get("document_type") or "Document request",
        "document_type": projected.get("document_type"),
        "workflow_kind": projected.get("workflow_kind"),
        "provider": projected.get("provider"),
        "status": projected.get("local_status") or projected.get("status") or "draft",
        # FF-30-R010/R007: an unrecognised provider status or an automatic
        # email reply is shown beside the status, which it does not change.
        # A request sent to each guardian has no envelope of its own (each
        # copy has), so its flag was only ever staff's, about its copies:
        # never on a guardian's own page (the independent review of round 6
        # on #2117, finding 3; core/guardian_envelopes.STAFF_FLAG now).
        "provider_attention": projected.get("provider_attention") is True
        and not doc.get(guardian_envelopes.FANOUT_FIELD),
        "delivery_state": projected.get("delivery_state"),
        "launch_behavior": projected.get("launch_behavior"),
        "required_signer_count": projected.get("required_signer_count") or 0,
        "signed_count": projected.get("signed_count") or 0,
        "expires_at": projected.get("expires_at"),
        "created_at": projected.get("created_at"),
        "updated_at": projected.get("updated_at"),
        "live_signing_enabled": False,
    }


def _owner_form_projection(doc: Dict[str, Any]) -> Dict[str, Any]:
    data = doc.get("data") or {}
    return {
        "id": doc.get("id"),
        "kind": "local_acknowledgement",
        "display_name": data.get("form_name") or data.get("title") or "Local acknowledgement",
        "document_type": data.get("document_type") or "acknowledgement",
        "workflow_kind": "in_house_acknowledgement",
        "provider": data.get("signature_provider") or "internal",
        "status": data.get("status") or "sent",
        "signature_scope": data.get("signature_scope") or "local_acknowledgement_only",
        "legal_signature_status": data.get("legal_signature_status") or "not_legal_signature",
        "recipient_name": data.get("recipient_name"),
        "signed_at": data.get("signed_at"),
        "expires_at": data.get("expires_at"),
        "created_at": doc.get("created_at"),
        "updated_at": doc.get("updated_at"),
        "live_signing_enabled": False,
    }


def _owner_document_access_clauses(user: Dict[str, Any]) -> List[Dict[str, Any]]:
    user_id = user.get("id")
    if not user_id:
        return []
    return [
        {"subject_user_id": user_id},
        {"guardian_user_ids": user_id},
        {"required_signer_user_ids": user_id},
    ]


def _owner_form_access_clauses(user: Dict[str, Any]) -> List[Dict[str, Any]]:
    user_id = user.get("id")
    if not user_id:
        return []
    return [
        {"owner_user_id": user_id},
        {"recipient_user_id": user_id},
        {"data.owner_user_id": user_id},
        {"data.recipient_user_id": user_id},
        {"data.owner_user_ids": user_id},
        {"data.recipient_user_ids": user_id},
        {"data.guardian_user_id": user_id},
        {"data.guardian_user_ids": user_id},
        {"data.parent_user_id": user_id},
        {"data.parent_user_ids": user_id},
    ]


async def _load_template_or_404(database, user: Dict[str, Any], template_id: str) -> Dict[str, Any]:
    template = await database[DOCUMENT_TEMPLATES_COLLECTION].find_one(
        barn_filter(user, {"id": template_id}),
        {"_id": 0},
    )
    if not template:
        raise HTTPException(status_code=404, detail="Document template not found")
    return template


async def _load_request_or_404(database, user: Dict[str, Any], request_id: str) -> Dict[str, Any]:
    """A manager's document request. One whose student is withheld from this person reads as missing."""
    from core import student_reach  # call time: harnesses stub core modules
    doc = await database[DOCUMENT_REQUESTS_COLLECTION].find_one(
        barn_filter(user, {"id": request_id}),
        {"_id": 0},
    )
    if not doc or await student_reach.request_withheld(database, user, doc):
        raise HTTPException(status_code=404, detail="Document request not found")
    return doc


async def _student_minor_status(database, user: Dict[str, Any], student_id: Optional[str]) -> str:
    if not student_id:
        return MINOR_STATUS_UNKNOWN
    student = await database.student_profiles.find_one(
        barn_filter(user, {"id": student_id}),
        {"_id": 0, "minor_status": 1},
    )
    if not student:
        raise HTTPException(status_code=404, detail="Student profile not found")
    return normalize_minor_status(student.get("minor_status") or MINOR_STATUS_UNKNOWN)


async def _load_student_profile(database, user: Dict[str, Any], student_id: Optional[str]) -> Optional[Dict[str, Any]]:
    if not student_id:
        return None
    student = await database.student_profiles.find_one(
        barn_filter(user, {"id": student_id}),
        {"_id": 0},
    )
    if not student:
        raise HTTPException(status_code=404, detail="Student profile not found")
    return student


STUDENT_PROFILE_REQUIRED = {
    "code": "student_profile_required",
    "message": "An agreement about a minor names the student profile, so each guardian can be checked.",
}
SUBJECT_NOT_STUDENT = "The subject must be this student's own account."
SUBJECT_AGE_UNKNOWN = {
    "code": "subject_age_unknown",
    "message": ("This person has no age on file, so they are treated as a possible minor. Record their date of "
                "birth (they are asked when they sign in, or the barn records it), then create the request again."),
}
COUNTERSIGNER_NOT_MANAGEMENT = {
    "code": "countersigner_not_barn_management",
    "message": "The barn's countersigner is one of this barn's managers.",
}


async def _subject_minor_status(database, user: Dict[str, Any], subject_user_id: Optional[str]) -> str:
    """The subject account's age as the recipient rules read it (its own records in any barn); an id they do not
    list is an adult (the 6 Sep account rule). Never the client's word (lead, 3 Nov 2026)."""
    from core.minor_communication import account_minor_status  # call time: harnesses stub core modules
    if not subject_user_id:
        return MINOR_STATUS_UNKNOWN
    return await account_minor_status(database, barn_id=resolve_barn_id(user), user_id=str(subject_user_id))


def _student_account_ids(student: Dict[str, Any]) -> set:
    from core.minor_communication import _STUDENT_USER_FIELDS
    return {str(student.get(field)) for field in _STUDENT_USER_FIELDS if student.get(field)}


async def _document_subject_age(database, user, subject_id, profile_id):
    from core import student_reach  # call time: harnesses stub core modules
    # A request naming a student withheld from this person is refused as for a profile that isn't there.
    if await student_reach.request_withheld(database, user, {"subject_student_profile_id": profile_id,
                                                               "subject_user_id": subject_id}):
        raise HTTPException(status_code=404, detail="Student profile not found")
    student = None
    if profile_id:
        student = await _load_student_profile(database, user, profile_id)
        minor_status = minor_status_for_student(student)
        if subject_id and str(subject_id) not in _student_account_ids(student):
            raise HTTPException(status_code=422, detail=SUBJECT_NOT_STUDENT)
        # The account's own reading never loosens the profile's (the stricter of the two, as the recipient
        # rules take it).
        from core.minor_communication import _stricter
        for account_id in sorted(_student_account_ids(student)):   # every account the profile names
            minor_status = _stricter(minor_status, await _subject_minor_status(database, user, account_id))
    else:
        minor_status = await _subject_minor_status(database, user, subject_id)
    return student, minor_status


def _document_guard_workflow(document_type: str) -> str:
    normalized = (document_type or "").strip().lower()
    if normalized == "media_photo_release":
        return WORKFLOW_MEDIA_RELEASE
    if "waiver" in normalized:
        return WORKFLOW_WAIVER
    return WORKFLOW_DOCUMENT_SIGNATURE


def _required_signer_ids(
    roles: List[str],
    body: DocumentRequestCreate,
) -> List[str]:
    signer_ids: List[str] = []
    if SIGNER_SUBJECT in roles and body.subject_user_id:
        signer_ids.append(body.subject_user_id)
    if SIGNER_GUARDIAN in roles:
        signer_ids.extend([gid for gid in body.guardian_user_ids if gid])
    if SIGNER_FACILITY_COUNTERSIGNER in roles and body.facility_countersigner_user_id:
        signer_ids.append(body.facility_countersigner_user_id)
    if SIGNER_PLATFORM_COUNTERSIGNER in roles and body.platform_countersigner_user_id:
        signer_ids.append(body.platform_countersigner_user_id)
    # Stable order, no duplicates.
    return list(dict.fromkeys(signer_ids))


def build_router(*, get_current_user, db=None, include_webhook: bool = True) -> APIRouter:
    database = db if db is not None else default_db
    from core.quick_add_commands import QuickAddRoute  # receipts for its Quick Add create route(s)
    router = APIRouter(tags=["document-signatures"], route_class=QuickAddRoute)

    async def _enforce_document_guard(
        *,
        workflow: str,
        student: Optional[Dict[str, Any]],
        guardian_user_ids: List[str],
        scope_reference: str,
        policy_version: str,
        expected_state_token: Optional[str] = None,
        action: str,
        request: Request,
        user: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        if not student:
            return
        barn_id = resolve_barn_id(user)
        links, consents = await load_guardian_minor_authority_rows(
            database,
            barn_id=barn_id,
            student_profile_ids=[student.get("id")],
            workflow=workflow,
        )
        gate = guardian_minor_workflow_gate(
            workflow=workflow,
            students=[student],
            guardian_links=links,
            workflow_consents=consents,
            barn_id=barn_id,
            participant_user_ids=guardian_user_ids,
            scope_reference=scope_reference,
            policy_version=policy_version,
            expected_state_token=expected_state_token,
            require_guardian_participant=True,
            action=action,
        )
        if gate["decision"] == DECISION_ALLOW:
            return gate
        await audit.record(
            action="document_request.guardian_minor_blocked",
            user=user,
            request=request,
            resource_type="document_request",
            resource_id=scope_reference,
            outcome="denied",
            status_code=403,
            metadata=audit_safe_guardian_minor_metadata(gate),
            _db=database,
        )
        raise HTTPException(status_code=403, detail=guardian_minor_public_error_detail(gate))

    async def _require_each_guardian_verified(*, workflow: str, student: Dict[str, Any], guardian_user_ids: List[str],
                                             subject_user_id: Optional[str], scope_reference: str, policy_version: str,
                                             expected_state_token: Optional[str], request: Request,
                                             user: Dict[str, Any]) -> None:
        """Every listed guardian signer is a verified guardian of this student on their own (the per-person check
        docusign_sending makes before sending), never the student or the subject: a minor or an unrelated adult
        listed beside a real guardian is refused with the guard's own 403 (lead, 3 Nov 2026)."""
        barn_id = resolve_barn_id(user)
        links, consents = await load_guardian_minor_authority_rows(
            database, barn_id=barn_id, student_profile_ids=[student.get("id")], workflow=workflow)
        not_signers = _student_account_ids(student) | ({str(subject_user_id)} if subject_user_id else set())
        for gid in dict.fromkeys(str(g) for g in guardian_user_ids if g):
            gate = guardian_minor_workflow_gate(
                workflow=workflow, students=[student], guardian_links=links, workflow_consents=consents, barn_id=barn_id,
                participant_user_ids=[gid], scope_reference=scope_reference, policy_version=policy_version,
                expected_state_token=expected_state_token, require_guardian_participant=True,
                action="document_request.create")
            if gid not in not_signers and gate["decision"] == DECISION_ALLOW \
                    and gid in [str(q) for q in gate.get("qualifying_guardian_user_ids") or []]:
                continue
            blocked = gate if gate["decision"] != DECISION_ALLOW else {**gate, "decision": "block", "public_code": None}
            await audit.record(
                action="document_request.guardian_minor_blocked", user=user, request=request,
                resource_type="document_request", resource_id=scope_reference, outcome="denied", status_code=403,
                metadata={**audit_safe_guardian_minor_metadata(blocked), "listed_signer_not_verified": True}, _db=database)
            raise HTTPException(status_code=403, detail=guardian_minor_public_error_detail(blocked))

    @router.get(
        "/document-signatures/providers",
        dependencies=[Depends(require_capability("integration:read", get_current_user))],
    )
    async def document_signature_providers(user=Depends(get_current_user)):
        require_permission(user, "integration:read")
        return document_signature_strategy_snapshot()

    @router.get(
        "/document-signatures/document-types",
        dependencies=[Depends(require_capability(DOCUMENT_READ_CAPABILITY, get_current_user))],
    )
    async def document_signature_document_types(user=Depends(get_current_user)):
        require_permission(user, DOCUMENT_READ_CAPABILITY)
        return {
            "document_types": document_matrix(),
            "launch_behavior": "soft_warning",
            "live_signing_enabled": False,
        }

    @router.get("/owner-portal/documents")
    async def owner_portal_documents(document: Optional[str] = Query(None, max_length=200),
                                     user=Depends(get_current_user)):
        role = (user or {}).get("role")
        if role not in OWNER_DOCUMENT_ROLES:
            from core import agreement_amendments  # call time: harnesses stub core modules
            if not agreement_amendments.enabled():
                raise HTTPException(status_code=403, detail="Permission denied")
            return await _guardian_changes_only(user, document)

        request_clauses = _owner_document_access_clauses(user)
        form_clauses = _owner_form_access_clauses(user)
        if not request_clauses and not form_clauses:
            return {
                "documents": [],
                "live_signing_enabled": False,
                "provider_live_activation": "disabled",
            }

        supplemental = set()   # listed only for a change waiting for this person as a guardian

        async def rows_in(barn_id: str):
            # A guardian's own DocuSign copy (core/guardian_envelopes.py) is shown through its request.
            request_query = {"$or": request_clauses, "guardian_envelope_of": {"$exists": False}, "barn_id": barn_id}
            form_query = {
                "archived_at": {"$exists": False},
                "data.status": {"$in": ["sent", "signed", "expired"]},
                "$or": form_clauses,
                "barn_id": barn_id,
            }
            requests = await database[DOCUMENT_REQUESTS_COLLECTION].find(
                request_query,
                {"_id": 0},
            ).sort("updated_at", -1).to_list(100) if request_clauses else []
            # A notice's link names one document (?document=, core/agreement_amendments.tell_signer): when it isn't
            # among the newest hundred, it is read on its own through the same checks.
            if document and request_clauses and not any(row.get("id") == document for row in requests):
                linked = await database[DOCUMENT_REQUESTS_COLLECTION].find_one(
                    {**request_query, "id": document}, {"_id": 0})
                if linked:
                    requests.append(linked)
            from core import agreement_amendments  # call time: harnesses stub core modules
            if request_clauses and agreement_amendments.enabled() and barn_id == resolve_barn_id(user):
                # FF-30-R009 PR C2b: a minor's agreement with a change waiting for this person as one of its deciding
                # guardians now, though the request doesn't name them (a guardian only linked to the student).
                # Each is kept only once the last check below finds the change waiting for them (CodeRabbit
                # 4971749783 on #2095), as _guardian_changes_only keeps its own.
                found = await agreement_amendments.guardian_waiting_requests(
                    database, user=user, barn_id=barn_id, listed_ids=[row.get("id") for row in requests],
                    document=document)
                supplemental.update(row["id"] for row in found)
                requests += found
            forms = await database.digital_forms.find(
                form_query,
                {"_id": 0},
            ).sort("updated_at", -1).to_list(100) if form_clauses else []
            return requests, forms

        from core import owner_document_contexts  # call time: harnesses stub core modules
        contexts = owner_document_contexts.enabled()
        if not contexts:
            request_rows, form_rows = await rows_in(resolve_barn_id(user))
            documents = [
                *[_owner_document_projection(row) for row in request_rows],
                *[_owner_form_projection(row) for row in form_rows],
            ]
        else:
            # FF-30-R004: every barn where this person is an owner, parent or rider, each read on its own.
            try:
                # A barn the facility gate would refuse is left out and counted, never named (FF-30-R004).
                barns, withheld = await owner_document_contexts.owner_barn_list(database, user, OWNER_DOCUMENT_ROLES)
            except Exception:
                # Never a partial list that the page would describe as every barn's.
                raise HTTPException(status_code=503, detail=UNREAD_BARNS)
            request_rows, documents = [], []
            for barn in barns:
                barn_requests, barn_forms = await rows_in(barn["barn_id"])
                names = await owner_document_contexts.requester_names(database, barn_requests)
                request_rows += barn_requests
                documents += [owner_document_contexts.annotate(_owner_document_projection(row), barn=barn, row=row,
                                                               names=names) for row in barn_requests]
                documents += [owner_document_contexts.annotate(_owner_form_projection(row), barn=barn)
                              for row in barn_forms]
        from core import acknowledgement_receipts  # call time: harnesses stub core modules
        if acknowledgement_receipts.enabled():
            # FF-30-R002 PR B: an acknowledgement offered to this person in the app, and where it stands.
            mine = {row["id"]: acknowledgement_receipts.summary(row) for row in request_rows
                    if str(row.get("subject_user_id") or "") == str(user.get("id") or "")}
            for doc in documents:
                if doc["kind"] == "document_request" and mine.get(doc["id"]):
                    doc["acknowledgement"] = mine[doc["id"]]
        from core import signer_copies  # call time: harnesses stub core modules
        if signer_copies.enabled():
            # FF-30-R013: which requests have a copy this person was sent whose exact text can be read back.
            readable = await signer_copies.readable_ids(database, requests=request_rows, user_id=str(user.get("id") or ""))
            for doc in documents:
                if doc["kind"] == "document_request":
                    doc["sent_text_available"] = doc["id"] in readable
        if docusign_signed_copies.enabled():
            # FF-30-R006 F1c: where each signed copy stands, and whether this person may open a kept one.
            from core import signed_copy_readers
            await signed_copy_readers.annotate_signer_rows(database, documents=documents, requests=request_rows, user=user)
        from core import agreement_amendments  # call time: harnesses stub core modules
        if agreement_amendments.enabled():
            # FF-30-R009 PR B: a change to an agreement this person signed, waiting for their decision. Only the active
            # barn's: the signer's amendment routes read that barn.
            active = resolve_barn_id(user)
            waiting = await agreement_amendments.waiting_for(
                database, user=user, requests=[r for r in request_rows if r.get("barn_id") == active])
            for doc in documents:
                if doc["kind"] == "document_request" and doc["id"] in waiting:
                    doc["amendment_waiting"] = waiting[doc["id"]]
            documents = [doc for doc in documents
                         if doc["kind"] != "document_request" or doc["id"] not in supplemental or doc["id"] in waiting]
            # FF-30-R006: a signed change that isn't in effect, or was ended, says so on its own card.
            await agreement_amendments.annotate_changes(database, documents=documents, requests=request_rows, user=user)
        documents.sort(
            key=lambda row: str(row.get("updated_at") or row.get("created_at") or ""),
            reverse=True,
        )
        if contexts:
            return {
                "documents": documents,
                "barns": barns,
                "withheld_barns": withheld,
                "contexts": True,
                "live_signing_enabled": False,
                "provider_live_activation": "disabled",
            }
        shown = documents[:100]
        if document and all(row.get("id") != document for row in shown):   # the linked one stays past the trim
            shown += [row for row in documents if row.get("id") == document and row.get("kind") == "document_request"]
        return {
            "documents": shown,
            "live_signing_enabled": False,
            "provider_live_activation": "disabled",
        }

    async def _guardian_changes_only(user: Dict[str, Any], document: Optional[str] = None) -> Dict[str, Any]:
        """FF-30-R009 PR C2b, the owner's answer to Q2 on #1701 (7804555541): "Guardians and parents should be one in
        the same". A verified guardian decides a change to their child's agreement as its parent, whatever else their
        role in this barn, so an account whose role My Documents doesn't otherwise open for (a manager, a groom) finds
        here the changes waiting for them as a guardian in the active barn, and nothing else."""
        from core import agreement_amendments  # call time: harnesses stub core modules
        rows = await agreement_amendments.guardian_waiting_requests(
            database, user=user, barn_id=resolve_barn_id(user), listed_ids=[], document=document)
        waiting = await agreement_amendments.waiting_for(database, user=user, requests=rows)
        documents = []
        for row in rows:
            if row.get("id") in waiting:
                documents.append({**_owner_document_projection(row), "amendment_waiting": waiting[row["id"]]})
        return {"documents": documents, "live_signing_enabled": False, "provider_live_activation": "disabled"}

    async def _offered_to(request_id: str, barn_id: Optional[str], user: Dict[str, Any],
                          write: Optional[Request] = None) -> Tuple[Dict[str, Any], Optional[str]]:
        """FF-30-R002 PR B: a request My Documents shows this person (owner, parent or rider), scoped as sent-text is.
        ``write``: a decision's own request, so a barn other than the active one is judged by the facility gate as
        that write made inside it (read-only stops it there too). Returns the request and the role that admitted the
        person to its barn."""
        from core import acknowledgement_receipts
        if not acknowledgement_receipts.enabled():
            raise HTTPException(status_code=404, detail="Not found")
        if (user or {}).get("role") not in OWNER_DOCUMENT_ROLES:
            raise HTTPException(status_code=403, detail="Permission denied")
        clauses = _owner_document_access_clauses(user)
        from core import owner_document_contexts
        scope, role_there = await owner_document_contexts.read_barn_and_role(database, user, barn_id,
                                                                              OWNER_DOCUMENT_ROLES, write=write)
        doc = await database[DOCUMENT_REQUESTS_COLLECTION].find_one(
            {"id": request_id, "guardian_envelope_of": {"$exists": False}, "$or": clauses, "barn_id": scope},
            {"_id": 0},
        ) if clauses and scope else None
        if not doc:
            raise HTTPException(status_code=404, detail="Not found")
        return doc, role_there

    @router.get("/owner-portal/documents/{request_id}/acknowledgement")
    async def owner_portal_acknowledgement(request_id: str, barn_id: Optional[str] = None,
                                           user=Depends(get_current_user)):
        """FF-30-R002 PR B (COMMS_FEATURES=acknowledgement_receipts; 404 while off): the exact text of an
        acknowledgement offered to this person in the app, hash-checked, and their receipt once they have responded."""
        from core import acknowledgement_receipts
        doc, _role = await _offered_to(request_id, barn_id, user)
        try:
            return await acknowledgement_receipts.read(database, request=doc, user_id=str(user.get("id") or ""))
        except acknowledgement_receipts.Refused as refused:
            raise HTTPException(status_code=refused.status, detail=refused.detail())

    @router.post("/owner-portal/documents/{request_id}/acknowledgement")
    async def owner_portal_acknowledge(request_id: str, body: AcknowledgementDecision, request: Request,
                                       barn_id: Optional[str] = None, user=Depends(get_current_user)):
        """FF-30-R002 PR B (404 while off): accept or refuse an acknowledgement offered to this person, naming the text
        version and hash they read. One receipt per request, written once; never a legal signature."""
        from core import acknowledgement_receipts
        doc, role_there = await _offered_to(request_id, barn_id, user, write=request)
        try:
            answer = await acknowledgement_receipts.decide(
                database, collection=DOCUMENT_REQUESTS_COLLECTION, request=doc, user=user, decision=body.decision,
                version_id=body.version_id, sha256=body.sha256)
        except acknowledgement_receipts.Refused as refused:
            raise HTTPException(status_code=refused.status, detail=refused.detail())
        # Filed in the request's own barn, under the role that admitted the person there, which may not be the barn and
        # role being worked in (owner_document_contexts).
        await audit.record(action="document_request.acknowledgement_decided", user=user, request=request,
                           barn_id=doc["barn_id"], actor_role=role_there or user.get("role"),
                           resource_type="document_request", resource_id=doc["id"],
                           metadata={**audit_safe_document_metadata({**doc, "status": answer["status"],
                                                                        "local_status": answer["status"]}),
                                     "decision": body.decision, "version": answer["receipt"]["version"]}, _db=database)
        return answer

    @router.get("/owner-portal/documents/{request_id}/sent-text")
    async def owner_portal_sent_text(request_id: str, barn_id: Optional[str] = None, user=Depends(get_current_user)):
        """FF-30-R013 / R002 (COMMS_FEATURES=signer_document_copies; 404 while off): the exact agreement text the
        copy this person was sent was made from, hash-checked. Only a request My Documents shows them, and only
        their own copy."""
        from core import signer_copies
        if not signer_copies.enabled():
            raise HTTPException(status_code=404, detail="Not found")
        if (user or {}).get("role") not in OWNER_DOCUMENT_ROLES:
            raise HTTPException(status_code=403, detail="Permission denied")
        clauses = _owner_document_access_clauses(user)
        # FF-30-R004: a card from another of this person's barns names it; the read is scoped to it only where they
        # are an owner, parent or rider there (with owner_document_contexts on).
        from core import owner_document_contexts
        scope = await owner_document_contexts.read_barn(database, user, barn_id, OWNER_DOCUMENT_ROLES)
        doc = await database[DOCUMENT_REQUESTS_COLLECTION].find_one(
            {"id": request_id, "guardian_envelope_of": {"$exists": False}, "$or": clauses, "barn_id": scope},
            {"_id": 0},
        ) if clauses and scope else None
        if not doc:
            raise HTTPException(status_code=404, detail="Not found")
        try:
            return await signer_copies.read(database, request=doc, user_id=str(user.get("id") or ""))
        except signer_copies.SignerCopyError as refused:
            raise HTTPException(status_code=refused.status, detail={"code": refused.code, "message": refused.message})

    async def _signed_copy(doc: Optional[Dict[str, Any]], user: Dict[str, Any], part: str, request: Request):
        """FF-30-R006 F1c: one part of an agreement's kept signed copy, as bytes, for a permitted reader. Everyone
        and everything else gets the same 404, which names nothing (core/signed_copy_readers)."""
        from core import signed_copy_readers
        try:
            data, name = await signed_copy_readers.open_part(database, request=doc, user=user or {}, part=part,
                                                             http_request=request)
        except signed_copy_readers.NotFound:
            raise HTTPException(status_code=404, detail="Not found")
        except signed_copy_readers.Unreadable:
            raise HTTPException(status_code=503, detail="This signed copy can't be opened right now. Try again in a moment.")
        return Response(content=data, media_type=docusign_signed_copies.PDF_TYPE,
                        headers={"Cache-Control": "no-store, private",
                                 "Content-Disposition": f'attachment; filename="{name}"'})

    @router.get("/owner-portal/documents/{request_id}/signed-copy")
    async def owner_portal_signed_copy(request_id: str, request: Request, part: str = "document",
                                       barn_id: Optional[str] = None, user=Depends(get_current_user)):
        """FF-30-R006 F1c (COMMS_FEATURES=docusign_signed_copies + signature_webhook_gate; 404 while off): the
        signed agreement or its certificate, for whoever core/signed_copy_readers says may open it, among the
        requests My Documents shows this owner, parent or rider."""
        doc = None
        if docusign_signed_copies.enabled() and (user or {}).get("role") in OWNER_DOCUMENT_ROLES:
            from core import owner_document_contexts
            clauses = _owner_document_access_clauses(user)
            scope = await owner_document_contexts.read_barn(database, user, barn_id, OWNER_DOCUMENT_ROLES)
            doc = await database[DOCUMENT_REQUESTS_COLLECTION].find_one(
                {"id": request_id, "guardian_envelope_of": {"$exists": False}, "$or": clauses, "barn_id": scope},
                {"_id": 0},
            ) if clauses and scope else None
        return await _signed_copy(doc, user, part, request)

    @router.get("/document-signatures/requests/{request_id}/signed-copy")
    async def document_request_signed_copy(request_id: str, request: Request, part: str = "document",
                                           user=Depends(get_current_user)):
        """FF-30-R006 F1c (404 while off): the signed agreement or its certificate, for whoever
        core/signed_copy_readers says may open it, among the requests of the signed-in barn: its management, that
        horse's or rider's own trainer, and a signer or verified guardian whose role has no My Documents. Never a
        link: the API gives the bytes."""
        doc = await database[DOCUMENT_REQUESTS_COLLECTION].find_one(
            barn_filter(user, {"id": request_id, "guardian_envelope_of": {"$exists": False}}), {"_id": 0},
        ) if docusign_signed_copies.enabled() else None
        return await _signed_copy(doc, user, part, request)

    @router.get("/document-signatures/requests/{request_id}/trainer-grounds")
    async def document_request_trainer_grounds(request_id: str, user=Depends(get_current_user)):
        """#1747 (404 while docusign_signed_copies is off): for the management of the signed-in barn, which trainers
        can open this child's signed agreement now, and for each ground who made it and who made the tie to the
        child (core/signed_copy_footing, built from the records core/child_rider_trainers rests on). Everyone else
        gets the 404 that names nothing."""
        from core import signed_copy_footing, signed_copy_readers, student_reach
        doc = await database[DOCUMENT_REQUESTS_COLLECTION].find_one(
            barn_filter(user, {"id": request_id, "guardian_envelope_of": {"$exists": False}}), {"_id": 0},
        ) if docusign_signed_copies.enabled() else None
        if doc and signed_copy_readers.manages(user or {}, doc) and await student_reach.request_withheld(database, user, doc):
            doc = None   # for the management, a withheld student's agreement gets the same 404
        try:
            return await signed_copy_footing.panel(database, request=doc, user=user or {})
        except signed_copy_readers.NotFound:
            raise HTTPException(status_code=404, detail="Not found")

    @router.get("/document-signatures/templates")
    async def list_document_templates(user=Depends(get_current_user)):
        _require_document_manager(user)
        rows = await database[DOCUMENT_TEMPLATES_COLLECTION].find(
            barn_filter(user),
            {"_id": 0},
        ).sort("created_at", -1).to_list(500)
        listed = [_projection(row) for row in rows]
        from core import template_approvals  # call time: harnesses stub core modules
        if template_approvals.enabled():
            # FF-30-R001 PR A: each template's approval, read-only.
            for row, out in zip(rows, listed):
                out["approval"] = template_approvals.state(row)
        return {"templates": listed}

    @router.post("/document-signatures/templates")
    async def create_document_template(
        body: DocumentTemplateCreate,
        request: Request,
        user=Depends(get_current_user),
    ):
        _require_document_manager(user)
        try:
            document_type_contract(body.document_type)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        now = _now_iso()
        doc = build_template_contract(
            body.document_type.strip().lower(),
            template_id=_new_id("doc_tmpl"),
            barn_id=resolve_barn_id(user),
            provider_template_id=(body.provider_template_id or None),
            version=body.version,
            status=_clean_status(body.status),
        )
        doc.update({
            "created_by_user_id": user.get("id"),
            "created_at": now,
            "updated_at": now,
        })
        await database[DOCUMENT_TEMPLATES_COLLECTION].insert_one(doc)
        await audit.record(
            action="document_template.created",
            user=user,
            request=request,
            resource_type="document_template",
            resource_id=doc["id"],
            metadata=audit_safe_document_metadata(doc),
            _db=database,
        )
        return _projection(doc)

    @router.get("/document-signatures/requests")
    async def list_document_requests(user=Depends(get_current_user)):
        _require_document_manager(user)
        from core import student_reach  # call time: harnesses stub core modules
        # The requests of a student withheld from this person are left out before the cap, as if they weren't there.
        withheld = await student_reach.withheld_from(database, user_id=user.get("id"), unread=student_reach.UNREAD)
        rows = await database[DOCUMENT_REQUESTS_COLLECTION].find(
            student_reach.fenced(barn_filter(user, {"guardian_envelope_of": {"$exists": False}}),
                                 student_reach.subject_clause(withheld, rider_field=None,
                                                              profile_field="subject_student_profile_id",
                                                              account_fields=("subject_user_id",))),
            {"_id": 0},
        ).sort("created_at", -1).to_list(500)
        from core import owner_document_contexts  # call time: harnesses stub core modules
        from core import guardian_envelopes  # call time: harnesses stub core modules
        guarded = await guardian_envelopes.students_guarded_by(database, user)
        listed = [guardian_envelopes.without_staff_flags(_manager_request_row(row), row, user, guarded) for row in rows]
        await boarding_agreement_terms.annotate_draft_offers(database, rows, listed, user)
        from core import docusign_envelopes  # call time: harnesses stub core modules
        if docusign_envelopes.enabled():
            # FF-30-R005 PR A: the stored text version a send would use (never the text).
            from routes.docusign_sending import annotate_send_texts
            await annotate_send_texts(database, rows, listed, resolve_barn_id(user))
        if docusign_signed_copies.enabled():
            # FF-30-R006 F1c: where each signed copy stands; management may open a kept one.
            from core import signed_copy_readers
            await signed_copy_readers.annotate_staff_rows(database, rows=listed, requests=rows)
        from core import acknowledgement_receipts
        from core import agreement_amendments
        return {"requests": listed,
                # FF-30-R009 PR B: on only with signature sending (agreement_amendments.enabled()).
                "agreement_amendments_enabled": agreement_amendments.enabled(),
                "acknowledgement_receipts_enabled": acknowledgement_receipts.enabled(),
                "boarding_agreement_terms_enabled": boarding_agreement_terms.enabled(),
                "owner_contexts_enabled": owner_document_contexts.enabled()}

    @router.post("/document-signatures/requests")
    async def create_document_request(
        body: DocumentRequestCreate,
        request: Request,
        user=Depends(get_current_user),
    ):
        _require_document_manager(user)
        if not body.subject_user_id and not body.subject_student_profile_id:
            raise HTTPException(status_code=422, detail="subject_user_id or subject_student_profile_id is required")
        from core import owner_document_contexts
        from core.quick_add_commands import refusal_writes_nothing
        async with refusal_writes_nothing():
            try:
                context = owner_document_contexts.clean(
                    purpose=body.purpose, due_at=body.due_at, expires_at=body.expires_at)
            except owner_document_contexts.ContextError as refused:
                raise HTTPException(status_code=422, detail={"code": refused.code, "message": refused.message})
        template = await _load_template_or_404(database, user, body.template_id)
        from core import template_approvals
        async with refusal_writes_nothing():
            # FF-30-R001 PR A: only an approved template is issued; the refusal writes nothing.
            template_approvals.require(template, refused=template_approvals.CREATE)
        lease = None
        if body.leasee_grant_id:  # FF-07-R002: the lease this agreement starts when its envelope completes
            from core import lease_agreements
            lease = await lease_agreements.grant_for_signature_request(
                database, user, body.leasee_grant_id, body.subject_user_id, template["document_type"],
                body.subject_student_profile_id)
        # The subject's age is the server's reading, never the client's (lead, 3 Nov 2026): the named student
        # profile, else the recipient rules' reading of the subject account. body.minor_status is ignored.
        dated_boarding = (body.boarding_term is not None
                         and template["document_type"] == boarding_agreement_terms.DOCUMENT_TYPE)
        async with (refusal_writes_nothing() if dated_boarding else nullcontext()):
            student, minor_status = await _document_subject_age(database, user, body.subject_user_id,
                                                                body.subject_student_profile_id)
        from core import emergency_vet_form
        async with refusal_writes_nothing():   # it only reads, so its 422 releases the Quick Add claim
            authorization_horse = await emergency_vet_form.bind(
                database, barn_id=resolve_barn_id(user), document_type=template["document_type"],
                horse_id=body.authorization_horse_id,
                owner_ids=[body.subject_user_id, *(sorted(_student_account_ids(student)) if student else [])])
        signer_contract = signer_requirements_for_subject(
            template["document_type"],
            minor_status=minor_status,
        )
        signer_roles = list(signer_contract["signer_roles"])
        if body.boarding_term is not None:
            async with refusal_writes_nothing():
                await boarding_agreement_terms.validate_offer(
                    database, body.boarding_term, template=template, minor_status=minor_status,
                    subject_id=body.subject_user_id)
        if SIGNER_GUARDIAN in signer_roles and not student:
            if minor_status == MINOR_STATUS_UNKNOWN:
                # No age on file (an invited rider with none is a possible minor, FF-04-R008): recording it is the fix.
                raise HTTPException(status_code=422, detail=SUBJECT_AGE_UNKNOWN)
            # Each guardian signer is checked against the student's own guardian links, so the profile is named
            # (as docusign_sending already requires before sending).
            raise HTTPException(status_code=422, detail=STUDENT_PROFILE_REQUIRED)
        if SIGNER_FACILITY_COUNTERSIGNER in signer_roles and body.facility_countersigner_user_id:
            # The same rule sending applies (docusign_envelopes.load_signers): one of this barn's managers.
            from core.docusign_envelopes import FACILITY_COUNTERSIGNER_ROLES
            counter = await database.users.find_one({"id": body.facility_countersigner_user_id},
                                                    {"_id": 0, "role": 1, "barn_id": 1})
            if not counter or counter.get("role") not in FACILITY_COUNTERSIGNER_ROLES \
                    or counter.get("barn_id") != resolve_barn_id(user):
                async with (refusal_writes_nothing() if dated_boarding else nullcontext()):
                    raise HTTPException(status_code=422, detail=COUNTERSIGNER_NOT_MANAGEMENT)
        if SIGNER_GUARDIAN in signer_roles and not [gid for gid in body.guardian_user_ids if gid]:
            raise HTTPException(status_code=422, detail="guardian_user_ids is required for guardian-required document requests")
        guard_workflow = _document_guard_workflow(template["document_type"])
        guard_scope = f"document_template:{template['id']}:v{template.get('version') or 1}"
        guard_policy = f"{template['document_type']}-v{template.get('version') or 1}"
        if requires_guardian(minor_status) and student:
            gate = await _enforce_document_guard(
                workflow=guard_workflow,
                student=student,
                guardian_user_ids=body.guardian_user_ids,
                scope_reference=guard_scope,
                policy_version=guard_policy,
                expected_state_token=body.guardian_state_token,
                action="document_request.create",
                request=request,
                user=user,
            )
            if SIGNER_GUARDIAN in signer_roles:
                await _require_each_guardian_verified(
                    workflow=guard_workflow, student=student, guardian_user_ids=body.guardian_user_ids,
                    subject_user_id=body.subject_user_id, scope_reference=guard_scope, policy_version=guard_policy,
                    expected_state_token=body.guardian_state_token, request=request, user=user)
        else:
            gate = None
        required_signer_user_ids = _required_signer_ids(signer_roles, body)
        now = _now_iso()
        status = "draft"
        doc = {
            "id": _new_id("doc_req"),
            "barn_id": resolve_barn_id(user),
            "template_id": template["id"],
            "document_type": template["document_type"],
            "display_name": template.get("display_name"),
            "workflow_kind": template.get("workflow_kind"),
            "provider": template.get("provider"),
            "subject_user_id": body.subject_user_id,
            "subject_student_profile_id": body.subject_student_profile_id,
            "minor_status": minor_status,
            "signer_roles": signer_roles,
            "required_signer_user_ids": required_signer_user_ids,
            "required_signer_count": len(required_signer_user_ids),
            **({"boarding_term": body.boarding_term} if body.boarding_term is not None else {}),
            "signed_user_ids": [],
            "signed_count": 0,
            "provider_envelope_id": None,
            "status": status,
            "local_status": status,
            "launch_behavior": template.get("launch_behavior") or "soft_warning",
            "requested_by_user_id": user.get("id"),
            "created_at": now,
            "updated_at": now,
            "expires_at": body.expires_at,
            **context,
            "note_present": bool((body.note or "").strip()),
            "guardian_guard_workflow": guard_workflow,
            "guardian_guard_scope_reference": guard_scope,
            "guardian_guard_policy_version": guard_policy,
            "guardian_guard_state_token": gate.get("state_token") if gate else None,
            **({"leasee_grant_id": lease["id"], "horse_id": lease.get("horse_id"),
                # the lease terms this agreement carries (the lessee accepts exactly these by signing)
                "lease_terms_v2_version": lease.get("lease_terms_v2_version") or 0} if lease else {}),
            **authorization_horse,
        }
        await database[DOCUMENT_REQUESTS_COLLECTION].insert_one(doc)
        await audit.record(
            action="document_request.created",
            user=user,
            request=request,
            resource_type="document_request",
            resource_id=doc["id"],
            metadata=audit_safe_document_metadata(doc),
            _db=database,
        )
        return _projection(doc)

    @router.get("/document-signatures/requests/{request_id}")
    async def get_document_request(request_id: str, user=Depends(get_current_user)):
        _require_document_manager(user)
        doc = await _load_request_or_404(database, user, request_id)
        if (doc.get("status") or "") not in LOCAL_DOCUMENT_REQUEST_STATUSES:
            doc["local_status"] = "provider_attention"
        from core import guardian_envelopes  # call time: harnesses stub core modules
        return guardian_envelopes.without_staff_flags(_projection(doc), doc, user,
                                                      await guardian_envelopes.students_guarded_by(database, user))

    @router.post("/document-signatures/requests/{request_id}/acknowledgement-offer")
    async def offer_acknowledgement(request_id: str, request: Request, user=Depends(get_current_user)):
        """FF-30-R002 PR B (COMMS_FEATURES=acknowledgement_receipts; 404 while off): barn management offers an in-house
        acknowledgement in the app, pinned to its template's newest stored text version, and its adult is told."""
        from core import acknowledgement_receipts
        if not acknowledgement_receipts.enabled():
            raise HTTPException(status_code=404, detail="Not found")
        _require_document_manager(user)
        doc = await _load_request_or_404(database, user, request_id)
        # Its template, for the approval gate on a fresh offer: read only while that gate is on, and none found (or none
        # named) reads as not approved.
        from core import template_approvals
        template = None
        if template_approvals.enabled() and doc.get("template_id"):
            template = await database[DOCUMENT_TEMPLATES_COLLECTION].find_one(
                barn_filter(user, {"id": doc["template_id"]}), {"_id": 0})
        try:
            offered = await acknowledgement_receipts.offer(database, collection=DOCUMENT_REQUESTS_COLLECTION,
                                                           request=doc, user=user, reader_roles=OWNER_DOCUMENT_ROLES,
                                                           template=template)
        except acknowledgement_receipts.Refused as refused:
            if refused.told_now:   # already offered, and this press sent the notice that had been missed
                await audit.record(action="document_request.acknowledgement_retold", user=user, request=request,
                                   resource_type="document_request", resource_id=doc["id"],
                                   metadata={**audit_safe_document_metadata({**doc, "status": "sent", "local_status": "sent"}),
                                             "version": refused.offered_version},
                                   _db=database)
            raise HTTPException(status_code=refused.status, detail=refused.detail())
        await audit.record(action="document_request.acknowledgement_offered", user=user, request=request,
                           resource_type="document_request", resource_id=doc["id"],
                           metadata={**audit_safe_document_metadata({**doc, "status": "sent", "local_status": "sent"}),
                                     "version": offered["version"]}, _db=database)
        return {"request_id": doc["id"], "acknowledgement": {"state": "offered", "version": offered["version"]}}

    @router.post("/document-signatures/requests/{request_id}/acknowledgement-notice")
    async def retell_acknowledgement(request_id: str, request: Request, user=Depends(get_current_user)):
        """Lead's review of #1950 (404 while off): barn management tells the person again, in the app, about an
        acknowledgement offered and not yet answered whose notice couldn't be written. Never twice."""
        from core import acknowledgement_receipts
        if not acknowledgement_receipts.enabled():
            raise HTTPException(status_code=404, detail="Not found")
        _require_document_manager(user)
        doc = await _load_request_or_404(database, user, request_id)
        try:
            told, changed = await acknowledgement_receipts.retell(database, collection=DOCUMENT_REQUESTS_COLLECTION,
                                                                  request=doc, reader_roles=OWNER_DOCUMENT_ROLES)
        except acknowledgement_receipts.Refused as refused:
            raise HTTPException(status_code=refused.status, detail=refused.detail())
        if changed:   # recorded when it told them, not on a press that changed nothing
            await audit.record(action="document_request.acknowledgement_retold", user=user, request=request,
                               resource_type="document_request", resource_id=doc["id"],
                               metadata={**audit_safe_document_metadata(doc), "version": told["version"]}, _db=database)
        return {"request_id": doc["id"], "acknowledgement": told}

    @router.post("/document-signatures/requests/{request_id}/sandbox-envelope")
    async def create_request_sandbox_envelope(
        request_id: str,
        request: Request,
        user=Depends(get_current_user),
    ):
        _require_document_manager(user)
        ready, reason = docusign_sandbox_ready()
        if not ready:
            raise HTTPException(status_code=403, detail=f"DocuSign sandbox envelope creation is not enabled: {reason}")

        doc = await _load_request_or_404(database, user, request_id)
        if doc.get("provider_envelope_id"):
            raise HTTPException(status_code=409, detail="Document request already has a provider envelope")
        if doc.get("boarding_term") is not None:
            raise HTTPException(status_code=422, detail="Use Send for Signature to include the offered boarding dates.")
        if doc.get("amends_request_id"):   # FF-30-R009: this route sends the provider template, never the approved text
            raise HTTPException(status_code=422, detail="Use Send for Signature for an amendment's draft: it is sent "
                                                        "only on the text its signer approved.")
        if doc.get("workflow_kind") != WORKFLOW_PROVIDER_SIGNATURE or doc.get("provider") != PROVIDER_DOCUSIGN:
            raise HTTPException(status_code=422, detail="Document request is not a DocuSign provider-signature workflow")

        template = await _load_template_or_404(database, user, doc["template_id"])
        from core import template_approvals
        template_approvals.require(template, refused=template_approvals.SEND)  # FF-30-R001 PR A
        student = await _load_student_profile(database, user, doc.get("subject_student_profile_id"))
        if student:
            gate = await _enforce_document_guard(
                workflow=doc.get("guardian_guard_workflow") or WORKFLOW_DOCUMENT_SIGNATURE,
                student=student,
                guardian_user_ids=doc.get("required_signer_user_ids") or [],
                scope_reference=doc.get("guardian_guard_scope_reference") or f"document_request:{doc['id']}",
                policy_version=doc.get("guardian_guard_policy_version") or f"{doc.get('document_type')}-v{template.get('version') or 1}",
                expected_state_token=doc.get("guardian_guard_state_token"),
                action="document_request.sandbox_envelope",
                request=request,
                user=user,
            )
        else:
            gate = None
        provider_template_id = (template.get("provider_template_id") or "").strip()
        if not provider_template_id:
            raise HTTPException(status_code=422, detail="Provider template id is required for sandbox envelope creation")
        recipient_roles = [role for role in doc.get("signer_roles") or [] if role]
        if not recipient_roles:
            raise HTTPException(status_code=422, detail="At least one signer role is required")
        # FF-30-R012: the stored text version this envelope is created against.
        envelope_text = await agreement_text_receipts.envelope_reference(
            database, barn_id=resolve_barn_id(user), template_id=template["id"],
            provider_template_id=provider_template_id, now=_now_iso(),
        ) if agreement_text_receipts.enabled() else None

        try:
            result = create_docusign_sandbox_envelope(
                account_id=os.environ["DOCUSIGN_ACCOUNT_ID"].strip(),
                provider_template_id=provider_template_id,
                recipient_roles=recipient_roles,
                request_id=doc["id"],
            )
        except RuntimeError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

        now = _now_iso()
        provider_status = result.get("provider_status") or "created"
        local_status = provider_status_to_local_status(provider_status)
        update = {
            "provider_envelope_id": result["provider_envelope_id"],
            "provider_status": provider_status,
            "status": local_status,
            "local_status": local_status,
            "sandbox_envelope_created_at": now,
            "updated_at": now,
            "guardian_guard_state_token": gate.get("state_token") if gate else doc.get("guardian_guard_state_token"),
        }
        if envelope_text:
            update[agreement_text_receipts.ENVELOPE_FIELD] = envelope_text
        await database[DOCUMENT_REQUESTS_COLLECTION].update_one(
            barn_filter(user, {"id": doc["id"]}),
            {"$set": update},
        )
        doc.update(update)
        receipt = await agreement_text_receipts.record_receipt(
            database, DOCUMENT_REQUESTS_COLLECTION, doc, local_status=local_status, now=now,
        )
        if receipt:
            doc.setdefault(agreement_text_receipts.RECEIPTS_FIELD, {})[agreement_text_receipts.EVENTS[local_status]] = receipt
        await audit.record(
            action="document_request.sandbox_envelope_created",
            user=user,
            request=request,
            resource_type="document_request",
            resource_id=doc["id"],
            metadata=audit_safe_document_metadata(doc),
            _db=database,
        )
        projected = _projection(doc)
        projected["sandbox_envelope_created"] = True
        return projected

    if include_webhook:
        router.include_router(build_webhook_router(db=database))
    return router


def build_webhook_router(*, db=None) -> APIRouter:
    """The DocuSign Connect webhook on its own router. DocuSign never signs in,
    so server.py mounts this without the signed-in facility gate (which
    answers an anonymous call with 401 before the route runs); the HMAC,
    configuration and account checks are its authentication."""
    database = db if db is not None else default_db
    router = APIRouter(tags=["document-signatures"])

    def dated_completion(doc, local_status):
        return (local_status == "completed" and doc.get("document_type") == boarding_agreement_terms.DOCUMENT_TYPE
                and bool(doc.get("boarding_term")))

    def dated_completion_update(doc, fields):
        # A repeated callback may race a verified copy. Read its evidence in
        # the same atomic write that publishes the provider status.
        values = {key: {"$literal": value} for key, value in fields.items()}
        changed = fields.get("provider_status_changed_at")
        values.update(docusign_signed_copies.completion_work_fields(
            doc["provider_envelope_id"], fields["updated_at"], changed_at=changed))
        if not changed:
            # A repeat without a time retains a known completion time. On a
            # transition, the previous status time belongs to a different event.
            for key in ("provider_status_changed_at", "provider_status_changed_basis"):
                values[key] = {"$cond": [{"$eq": ["$local_status", "completed"]}, f"${key}", None]}
            if "provider_event_at" in values:
                event_at = values["provider_event_at"]
                values["provider_event_at"] = {"$cond": [{"$eq": ["$local_status", "completed"]},
                                                         {"$ifNull": ["$provider_event_at", event_at]}, event_at]}
        return [{"$set": {**values, "provider_completion_evidence": {"$cond": [
            {"$eq": ["$provider_completion_evidence", "signed_copy_verified"]}, "signed_copy_verified", "callback_only",
        ]}}}]

    async def apply_callback(doc, scope, fields, *, progress=False):
        requests = database[DOCUMENT_REQUESTS_COLLECTION]
        completing = dated_completion(doc, fields.get("local_status"))
        if completing or progress:
            from pymongo import ReturnDocument
            # Read receipt evidence from the winning transition, including
            # nested observation fields and any receipt already committed.
            write = dated_completion_update(doc, fields) if completing else {"$set": fields}
            saved = await requests.find_one_and_update(scope, write,
                                                       projection={"_id": 0}, return_document=ReturnDocument.AFTER)
            if saved:
                doc.update(saved)
            return saved is not None
        result = await requests.update_one(scope, {"$set": fields})
        # Only a conditional write needs a compare-and-set result: a status transition, or an amendment draft's
        # status written only while it isn't voided here (FF-30-R009).
        if ("local_status" in scope or "voided_reason" in scope) and not getattr(result, "matched_count", 0):
            return False
        doc.update(fields)
        return True

    async def _ordered_webhook_update(request: Request, doc: Dict[str, Any], match_filter: Dict[str, Any],
                                      payload: Dict[str, Any], provider_status: str, local_status: str,
                                      *, changed_at, dated, gated):
        ordering_time = None
        if dated:
            ordering_time = (doc.get("docusign_send") or {}).get("status_order_at")
            if doc.get("provider_status_changed_basis") == webhook_gate.CHANGED_AT_BASIS:
                ordering_time = doc.get("provider_status_changed_at") or ordering_time
        outcome = webhook_gate.decide(doc, local_status=local_status, changed_at=changed_at,
                                      event=str(payload.get("event") or ""), ordering_time=ordering_time)
        progress = dated and local_status in agreement_text_receipts.PROGRESS_STATUSES
        origins = (doc.get("docusign_send") or {}).get("first_progress")
        first_after_ack = local_status == "sent" and origins == {}
        if (progress and outcome == webhook_gate.DUPLICATE
                and (first_after_ack or (changed_at and not webhook_gate.current_observation_time(doc)))):
            # Even an untimed affirmative send can follow an ID-only acknowledgement.
            bound = webhook_gate._instant(ordering_time)
            incoming = webhook_gate._instant(changed_at)
            outcome = webhook_gate.STALE if incoming and bound and incoming < bound else webhook_gate.APPLY
        now = _now_iso()
        update: Dict[str, Any] = {}
        if outcome == webhook_gate.APPLY:
            update = {"provider_status": provider_status, "status": local_status, "local_status": local_status,
                      "provider_attention": False, "updated_at": now,
                      # The applied event travels with the state change itself.
                      "webhook_last_applied": {"status": local_status, "changed_at": changed_at, "at": now}}
            if changed_at:  # with no status time the last recorded one stays the staleness bound
                update.update({"provider_status_changed_at": changed_at,
                               "provider_status_changed_basis": webhook_gate.CHANGED_AT_BASIS})
            elif dated and local_status != "completed":
                update.update(provider_status_changed_at=None, provider_status_changed_basis=None)
            if dated:
                update["docusign_send.status_order_at"] = changed_at or ordering_time
            if (progress and local_status not in (origins or {})
                    and (local_status != webhook_gate.current_status(doc) or first_after_ack)):
                update[f"{agreement_text_receipts.FIRST_PROGRESS}.{local_status}"] = {"at": now, "changed_at": changed_at}
            # When this applied status happened, for ordering guardian copies (never staleness):
            # the status time, else DocuSign's event time (no envelope summary), else receipt.
            update["provider_event_at"] = changed_at or webhook_gate.event_time(payload) or now
            if local_status == "completed":
                update["provider_completion_evidence"] = "callback_only"
            if local_status in ("viewed", "completed") and doc.get("delivery_state") == "autoresponded":
                update["delivery_state"] = "recipient_engaged"
        elif outcome == webhook_gate.UNKNOWN_STATUS:
            update = {"provider_status": provider_status, "provider_attention": True,
                      "provider_attention_at": now, "updated_at": now}
        elif outcome == webhook_gate.DELIVERY_AUTORESPONDED:
            # When the reply happened is the event's generation time; the
            # envelope's status time is its last status change, not this event.
            update = {"delivery_state": "autoresponded",
                      "delivery_autoresponded_at": webhook_gate.event_time(payload) or now,
                      "updated_at": now}
        if update:
            # Compare-and-set on the status and delivery state this decision was made from.
            scope = {"id": doc["id"], **match_filter, "local_status": doc.get("local_status"),
                     "delivery_state": doc.get("delivery_state")}
            if dated:
                scope["provider_status_changed_at"] = doc.get("provider_status_changed_at")
            if progress:
                # Two untimed sends can both see the inferred local sent status.
                scope["webhook_last_applied"] = doc.get("webhook_last_applied")
            if not await apply_callback(doc, scope, update, progress=progress):
                # Lookup can publish completion after Connect reads the attached request.
                # Keep this actual observation on the same completed envelope.
                current = None
                if dated_completion(doc, local_status) and outcome == webhook_gate.APPLY:
                    current = await database[DOCUMENT_REQUESTS_COLLECTION].find_one(
                        {"id": doc["id"], **match_filter, "local_status": "completed"}, {"_id": 0})
                if not current:
                    raise HTTPException(status_code=409, detail="Document request changed; retry the event")
                doc.update(current)
                outcome = webhook_gate.DUPLICATE
        if outcome == webhook_gate.DUPLICATE and dated_completion(doc, local_status):
            # A real callback can supply the completion time missing at lookup,
            # including after the copy was verified. Keep its stronger evidence.
            missing = [{"provider_completion_evidence": {"$in": [None, "provider_lookup_only"]}}]
            observation = {"local_status": "completed", "updated_at": now}
            if changed_at:
                missing.append({"provider_status_changed_at": None})
                missing.append({"webhook_last_applied.status": {"$ne": "completed"},
                                "provider_status_changed_at": {"$ne": changed_at}})
                observation.update(provider_status_changed_at=changed_at, provider_event_at=changed_at,
                                   provider_status_changed_basis=webhook_gate.CHANGED_AT_BASIS,
                                   webhook_last_applied={"status": "completed", "changed_at": changed_at, "at": now})
            if agreement_text_receipts.enabled():
                missing.append({f"{agreement_text_receipts.RECEIPTS_FIELD}.signed": {"$exists": False},
                                agreement_text_receipts.PENDING_SIGNED: None})
            await apply_callback(doc, {"id": doc["id"], **match_filter, "local_status": "completed", "$or": missing},
                                 observation)
        if progress or outcome in (webhook_gate.APPLY, webhook_gate.DUPLICATE):
            # A dated progress repeat can repair its original receipt even
            # after a later status wins. The writer requires the retained observation.
            await agreement_text_receipts.record_receipt(
                database, DOCUMENT_REQUESTS_COLLECTION, doc, local_status=local_status, now=now,
            )
        action = {webhook_gate.APPLY: "document_request.provider_status_updated",
                  webhook_gate.UNKNOWN_STATUS: "document_request.provider_event_recorded",
                  webhook_gate.DELIVERY_AUTORESPONDED: "document_request.provider_event_recorded"}.get(
                      outcome, "document_request.provider_status_ignored")
        metadata = audit_safe_document_metadata(doc)
        if gated:
            metadata.update(webhook_outcome=outcome, incoming_local_status=local_status)
        await audit.record(
            action=action,
            actor_email="docusign-connect@system",
            actor_role="provider_webhook",
            barn_id=doc.get("barn_id"),
            request=request,
            resource_type="document_request",
            resource_id=doc["id"],
            metadata=metadata,
            _db=database,
        )
        return {"accepted": True, "matched": True, "status": webhook_gate.current_status(doc), "outcome": outcome}

    async def _start_linked_lease(request_id: str) -> None:
        """FF-07-R002: a completed lease agreement starts its lease (core/lease_agreements.start_linked_lease, moved
        there for FF-30-R006 F1b so the signed-copy check can call it too)."""
        from core import lease_agreements
        await lease_agreements.start_linked_lease(database, request_id)

    @router.post("/document-signatures/docusign/webhook")
    async def docusign_connect_webhook(request: Request):
        ready, reason = docusign_webhook_ready()
        if not ready:
            raise HTTPException(status_code=403, detail=f"DocuSign webhook processing is not enabled: {reason}")

        body = await request.body()
        if not verify_docusign_hmac(body, request.headers):
            # Why it failed (reason and which signature headers came), never a value.
            logger.warning("docusign webhook signature refused: %s", docusign_hmac_failure(body, request.headers))
            raise HTTPException(status_code=401, detail="Invalid DocuSign webhook signature")
        try:
            payload = json.loads(body.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise HTTPException(status_code=400, detail="Invalid DocuSign webhook payload") from exc
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="Invalid DocuSign webhook payload")
        if not docusign_connect_configuration_matches(payload):
            raise HTTPException(status_code=403, detail="Unexpected DocuSign Connect configuration")
        if not docusign_account_id_matches(payload):
            raise HTTPException(status_code=403, detail="Unexpected DocuSign account")

        envelope_id = docusign_webhook_envelope_id(payload)
        if not envelope_id:
            raise HTTPException(status_code=400, detail="Missing DocuSign envelope id")
        match_filter = {
            "provider_envelope_id": envelope_id,
            "provider": PROVIDER_DOCUSIGN,
            "workflow_kind": WORKFLOW_PROVIDER_SIGNATURE,
        }
        doc = await database[DOCUMENT_REQUESTS_COLLECTION].find_one(
            match_filter,
            {"_id": 0},
        )
        gated = comms_features.enabled(comms_features.SIGNATURE_WEBHOOK_GATE)
        if not doc:
            await guardian_envelopes.settle_after_status(database, {})  # FF-30-R006: retry unfinished voids
            if not gated:
                return {"accepted": True, "matched": False}
            status = docusign_webhook_status(payload)
            account = str(payload["data"]["accountId"]).strip()
            observed_status, observed_at = webhook_gate.boarding_observation(payload)
            completed = status == observed_status == "completed"
            changed = webhook_gate.status_changed_at(payload)
            if completed:
                changed = observed_at
            await webhook_gate.quarantine(database, envelope_id=envelope_id, provider_status=status,
                                          changed_at=changed, now=_now_iso(),
                                          completion_account=account if completed else None)
            if completed:
                # The offer may have been attached while this event was being
                # recorded. Process it normally if both sides are now visible.
                doc = await database[DOCUMENT_REQUESTS_COLLECTION].find_one(
                    {**match_filter, "document_type": boarding_agreement_terms.DOCUMENT_TYPE,
                     "boarding_term": {"$type": "object"}, "docusign_send.sent.account_id": account}, {"_id": 0})
            if not doc:
                return {"accepted": True, "matched": False, "quarantined": True}

        # FF-30-R009: an amendment's draft voided here stays voided. Its void asked DocuSign first, so no later event
        # moves it, whichever way the webhook gate is set (the lead on #2068, 7787249496).
        from core.agreement_amendments import VOIDED_HERE
        if doc.get("amends_request_id") and doc.get("voided_reason") == VOIDED_HERE:
            # Unfinished guardian voids are still retried, as every other delivery retries them (CodeRabbit on #2077).
            await guardian_envelopes.settle_after_status(database, {})
            return {"accepted": True, "matched": True, "status": "voided", "outcome": "voided_here"}
        dated = doc.get("document_type") == boarding_agreement_terms.DOCUMENT_TYPE and bool(doc.get("boarding_term"))
        if dated:
            account = str(payload["data"]["accountId"]).strip()
            if ((doc.get("docusign_send") or {}).get("sent") or {}).get("account_id") != account:
                return {"accepted": True, "matched": False}
            match_filter.update({"barn_id": doc["barn_id"], "docusign_send.sent.account_id": account})

        if dated:
            provider_status, changed_at = webhook_gate.boarding_observation(payload)
            if provider_status is None:
                return {"accepted": True, "matched": True, "status": webhook_gate.current_status(doc),
                        "outcome": webhook_gate.NO_STATUS_CHANGE}
        else:
            provider_status = docusign_webhook_status(payload)
            changed_at = webhook_gate.status_changed_at(payload)
        local_status = provider_status_to_local_status(provider_status)
        event = str(payload.get("event") or "").strip().lower()
        # An open offer keeps its envelope progress when a recipient needs attention.
        # No-status notices and conflicts with a terminal state keep their existing handling below.
        recipient_attention = (dated and event.startswith("recipient-") and local_status == webhook_gate.ATTENTION
                               and event not in webhook_gate.NO_STATUS_EVENTS
                               and webhook_gate.current_status(doc) not in webhook_gate.TERMINAL)
        # Both webhook modes record the same observations for an attached dated
        # offer. Provider copy work remains behind its existing two switches.
        ordered_boarding = dated and (local_status in webhook_gate.TERMINAL or local_status in {"draft", "sent", "viewed"}
                                      or provider_status in webhook_gate.AUTORESPONDED_EVENTS or recipient_attention)
        if gated or ordered_boarding:
            result = await _ordered_webhook_update(request, doc, match_filter, payload, provider_status, local_status,
                                                   changed_at=changed_at, dated=dated, gated=gated)
            # FF-30-R006 F1: a completed envelope's signed copy and certificate are checked against DocuSign and kept
            # (behind docusign_signed_copies). Marked pending first, so the hourly retry finds it whatever follows; a
            # mark that fails still lets the steps below run, then fails the webhook so DocuSign sends it again.
            copy_due = docusign_signed_copies.enabled() and doc.get("local_status") == "completed"
            mark_failed: Optional[BaseException] = None
            if copy_due:
                try:
                    await docusign_signed_copies.mark_pending(database, doc)
                except Exception as exc:  # noqa: BLE001 - raised again below, after settling
                    logger.warning("signed copy for document request %s not marked: %s", doc.get("id"),
                                   type(exc).__name__)
                    mark_failed = exc
            # FF-30-R006: a guardian's copy settles its request (first signature counts, the rest are voided).
            await guardian_envelopes.settle_after_status(database, doc)
            await _start_linked_lease(doc["id"])
            if mark_failed is not None:
                raise mark_failed
            if copy_due:
                docusign_signed_copies.check_soon(database, doc)   # checked after this answers
            return result
        if local_status == webhook_gate.ATTENTION and event in webhook_gate.NO_STATUS_EVENTS:
            # The event leaves the envelope's status as it is (see signature_webhook_gate).
            return {"accepted": True, "matched": True, "status": doc.get("local_status") or doc.get("status"),
                    "outcome": webhook_gate.NO_STATUS_CHANGE}
        now = _now_iso()
        if not dated:
            changed_at = docusign_webhook_status_changed_at(payload)
        update = {
            "provider_status": provider_status,
            "status": local_status,
            "local_status": local_status,
            "provider_status_changed_at": changed_at,
            "provider_event_at": changed_at or now,
            "updated_at": now,
        }
        scope = {"id": doc["id"], **match_filter}
        if doc.get("amends_request_id"):
            # Read before a void committed here and written after it: the write doesn't apply to that draft, and the
            # event is refused, so DocuSign sends it again and it meets the draft voided here (above).
            scope["voided_reason"] = {"$ne": VOIDED_HERE}
        if dated and local_status == webhook_gate.ATTENTION:
            current = webhook_gate.current_status(doc)
            if current in webhook_gate.TERMINAL:
                return {"accepted": True, "matched": True, "status": current, "outcome": webhook_gate.TERMINAL_CONFLICT}
            # A completion can commit between this read and the legacy attention write.
            scope["local_status"] = doc.get("local_status")
        if dated and changed_at:
            update["provider_status_changed_basis"] = webhook_gate.CHANGED_AT_BASIS
        if not await apply_callback(doc, scope, update):
            raise HTTPException(status_code=409, detail="Document request changed; retry the event")
        # FF-30-R012: a receipt of the envelope's text version for sent, viewed or signed.
        await agreement_text_receipts.record_receipt(
            database, DOCUMENT_REQUESTS_COLLECTION, doc, local_status=local_status, now=now,
        )
        await guardian_envelopes.settle_after_status(database, doc)
        await _start_linked_lease(doc["id"])
        await audit.record(
            action="document_request.provider_status_updated",
            actor_email="docusign-connect@system",
            actor_role="provider_webhook",
            barn_id=doc.get("barn_id"),
            request=request,
            resource_type="document_request",
            resource_id=doc["id"],
            metadata=audit_safe_document_metadata(doc),
            _db=database,
        )
        return {
            "accepted": True,
            "matched": True,
            "status": local_status,
        }

    return router
