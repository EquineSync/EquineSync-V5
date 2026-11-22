"""Build-Next-5B guardian-first student onboarding foundation.

This router intentionally stays narrow: it creates operational student
profiles, creates/reuses guardian invites, links accepted guardian users, and
enforces the BN5-A lesson-ready gate. It does not implement messaging,
waivers, payments, document signing, or parent-portal workflows.
"""
from __future__ import annotations
from core.access_editor_commands import update_one as access_update

import hashlib
import os
import secrets
from datetime import datetime, timezone, timedelta
from functools import partial
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, StrictBool, EmailStr, Field

from core import audit
from core import invite_holds
from core.auth import hash_pwd
from core.auth_tokens import PURPOSE_EMAIL_VERIFY, issue_token
from core.account_memberships import PRINCIPAL_STATUS_PROJECTION, principal_is_current
from core.communication_commands import require_active
from core.config import email_verify_ttl_hours, is_production
from core.invitation_operations import RESPONSE_PROJECTION
from core.message_recipients import current_facility_memberships
from core.minor_safety import (
    AUTHORITY_SCOPE_ACCOUNT_CREATION,
    AUTHORITY_SCOPE_RELATIONSHIP_ADMINISTRATION,
    CONSENT_GRANTED,
    CONSENT_REQUIRED,
    GUARDIAN_AUTHORITY_SCOPES,
    GUARDIAN_LINK_ACTIVE,
    GUARDIAN_LINK_PENDING,
    GUARDIAN_WORKFLOW_CONSENT_COLLECTION,
    MINOR_STATUS_UNDER_13,
    MINOR_STATUS_UNKNOWN,
    STUDENT_PROFILE_COLLECTION,
    WORKFLOW_ACCOUNT_CREATION,
    WORKFLOW_AUTHORITY_SCOPES,
    WORKFLOW_CONSENT_REQUIRED,
    WORKFLOW_LESSON_READY,
    account_creation_decision,
    audit_safe_guardian_minor_metadata,
    audit_safe_minor_metadata,
    guardian_minor_public_error_detail,
    guardian_minor_workflow_gate,
    load_guardian_minor_authority_rows,
    minor_status_for_student,
    normalize_minor_status,
    release_adult_guardian_links,
    requires_guardian,
    student_workflow_gate,
    under_13_guardian_profiles_enabled,
)
from core.tenancy import barn_filter, find_barn_doc, resolve_barn_id
from core import signup_requirements
from core.client_ip import client_ip


STUDENT_MANAGER_ROLES = {"admin", "barn_manager", "trainer"}
STUDENT_PROFILE_STATUSES = {"draft", "guardian_pending", "lesson_ready", "archived"}
GUARDIAN_USER_ROLES = {"parent", "horse_owner"}
GUARDIAN_MEMBERSHIP_RELATIONSHIPS = {"parent", "owner"}
UNDER_13_NEW_PROFILE = (
    "A profile for a rider under 13 is made only with their parent or guardian linked, and this form cannot link one. "
    "Add the rider without an age and link their guardian; the guardian or the barn can then record the age."
)
GUARDIAN_RELATIONSHIPS = {
    "parent",
    "guardian",
    "grandparent",
    "step_parent",
    "legal_guardian",
    "other",
}
GUARDIAN_INVITE_ROLE = "parent"


class StudentProfileCreate(BaseModel):
    display_name: str = Field(..., min_length=1, max_length=120)
    birthdate: Optional[str] = Field(default=None, max_length=20)
    minor_status: Optional[str] = None
    notes: Optional[str] = Field(default=None, max_length=1000)


class StudentStatusPatch(BaseModel):
    status: str


class GuardianInviteCreate(BaseModel):
    email: EmailStr
    full_name: Optional[str] = Field(default=None, max_length=120)
    relationship: str = "parent"


class GuardianLinkCreate(BaseModel):
    guardian_user_id: Optional[str] = None
    invite_id: Optional[str] = None
    relationship: str = "parent"
    is_primary: bool = True
    authority_scopes: Optional[list[str]] = None


class GuardianWorkflowConsentCreate(BaseModel):
    guardian_user_id: str
    workflow: str
    scope_reference: str = Field(..., min_length=1, max_length=200)
    policy_version: str = Field(default="v1", min_length=1, max_length=80)
    expires_at: Optional[str] = Field(default=None, max_length=80)
    evidence_reference: Optional[str] = Field(default=None, max_length=200)


class GuardianLinkRevoke(BaseModel):
    reason: Optional[str] = Field(default=None, max_length=200)


class GuardianLinkRestrict(BaseModel):
    """G1 WS-E (HLF-114): narrow or dispute a guardian's authority with a reason
    and, where there is one, the reference of the order or agreement."""
    restricted_scopes: list[str] = Field(default_factory=list)
    restricted_workflows: list[str] = Field(default_factory=list)
    disputed: bool = False
    reason: str = Field(..., min_length=1, max_length=1000)
    evidence_reference: Optional[str] = Field(default=None, max_length=300)



class GuardianAgreement(signup_requirements.AgreementChoices):
    accept_terms: StrictBool
    accept_privacy: StrictBool


class StudentIssueLoginBody(BaseModel):
    """Founder decision, 6 Sep 2026: a 13-17 rider's own login can be created
    only once a qualifying guardian has granted WORKFLOW_ACCOUNT_CREATION
    consent (via the existing `/guardian-consents` endpoint) -- this body
    just supplies the credentials and the same consent scope reference used
    to grant that consent, so the gate can verify it actually covers this act.
    """
    email: EmailStr
    password: str = Field(..., min_length=8)
    scope_reference: str = Field(..., min_length=1, max_length=200)
    policy_version: str = Field(default="v1", min_length=1, max_length=80)


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat()


async def _release_held_assessment_notices(db, user, barn_id, student_id, request) -> None:
    """Founder C34 (2 Nov): a rider assessment notice held while the minor had no verified guardian link is sent
    once a link is verified again. Imported at call time and never raising: a guardian-link change never fails
    on a notice."""
    try:
        from core import rider_assessments
        await rider_assessments.release_held_notices_for_student(db, user, barn_id, student_id, request=request)
    except Exception:
        import logging
        logging.getLogger(__name__).exception("student %s: held assessment notices not released", student_id)


def _hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _new_token_pair() -> tuple[str, str]:
    raw = secrets.token_urlsafe(32)
    return raw, _hash_token(raw)


def _require_student_manager(user: Dict[str, Any]) -> None:
    if (user.get("role") or "").strip().lower() not in STUDENT_MANAGER_ROLES:
        raise HTTPException(status_code=403, detail="Permission denied")


def _normalize_relationship(value: str) -> str:
    rel = (value or "parent").strip().lower()
    if rel not in GUARDIAN_RELATIONSHIPS:
        raise HTTPException(status_code=422, detail="Invalid guardian relationship")
    return rel


def _project_student(doc: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in doc.items() if k != "_id"}


async def _load_student_or_404(db, user: Dict[str, Any], student_id: str) -> Dict[str, Any]:
    student = await db[STUDENT_PROFILE_COLLECTION].find_one(
        barn_filter(user, {"id": student_id}),
        {"_id": 0},
    )
    if not student:
        raise HTTPException(status_code=404, detail="Student profile not found")
    # Founder decision, 6 Sep 2026: a minor's account is released from guardian
    # oversight at 18 -- lazily reconcile on every read rather than needing a
    # scheduled job, same pattern the rest of this codebase already uses for
    # this kind of derived state. Best-effort: never blocks the read.
    try:
        await release_adult_guardian_links(db, student)
    except Exception:
        pass
    return student


async def _active_guardian_links(db, barn_id: str, student_id: str) -> list[Dict[str, Any]]:
    return await db.guardian_links.find(
        {
            "barn_id": barn_id,
            "student_profile_id": student_id,
            "status": GUARDIAN_LINK_ACTIVE,
        },
        {"_id": 0},
    ).to_list(100)


def _default_authority_scopes() -> list[str]:
    return sorted(GUARDIAN_AUTHORITY_SCOPES)


def _normalize_authority_scopes(values: Optional[list[str]]) -> list[str]:
    if values is None:
        return _default_authority_scopes()
    scopes = []
    for raw in values:
        scope = str(raw or "").strip().upper()
        if scope not in GUARDIAN_AUTHORITY_SCOPES:
            raise HTTPException(status_code=422, detail="Invalid guardian authority scope")
        if scope not in scopes:
            scopes.append(scope)
    if not scopes:
        raise HTTPException(status_code=422, detail="authority_scopes cannot be empty")
    return sorted(scopes)


async def _touch_guardian_safeguarding_version(db, barn_id: str, student_id: str, *, access_result=None) -> None:
    await access_update(db, STUDENT_PROFILE_COLLECTION,
        {"id": student_id, "barn_id": barn_id},
        {"$inc": {"guardian_safeguarding_version": 1}, "$set": {"updated_at": _iso(_now_utc())}}, final_result=access_result,
    )


async def _guard_student_workflow(
    *,
    db,
    student: Dict[str, Any],
    workflow: str,
    scope_reference: str,
    policy_version: str,
    action: str,
    consent_required: Optional[bool] = None,
    existing_account_invitation: bool = False,
) -> Dict[str, Any]:
    barn_id = student.get("barn_id") or "primary"
    links, consents = await load_guardian_minor_authority_rows(
        db,
        barn_id=barn_id,
        student_profile_ids=[student.get("id")],
        workflow=workflow,
    )
    return guardian_minor_workflow_gate(
        workflow=workflow,
        students=[student],
        guardian_links=links,
        workflow_consents=consents,
        barn_id=barn_id,
        scope_reference=scope_reference,
        policy_version=policy_version,
        consent_required=consent_required,
        existing_account_invitation=existing_account_invitation,
        action=action,
    )


def _current_guardian_receipt(consent):
    receipt = consent.get("signup_consent")
    if not isinstance(receipt, dict):
        return None
    if (receipt.get("source") == "guardian_account_creation"
            and receipt.get("accepted_by_user_id") == consent["guardian_user_id"]
            and receipt.get("terms_version") == signup_requirements.TERMS_VERSION
            and receipt.get("privacy_version") == signup_requirements.PRIVACY_VERSION):
        return receipt
    return None


async def _available_agreement_guardians(db, student_id, candidates):
    """Only current, eligible people outside this rider's protected-report exceptions."""
    from core.safeguarding import guardian_notice_exceptions
    from pymongo.errors import PyMongoError
    if not candidates:
        return set()
    try:
        withheld = await guardian_notice_exceptions(db, student_id)
        rows = await db.users.find({"id": {"$in": list(candidates)}}, PRINCIPAL_STATUS_PROJECTION).to_list(None)
    except PyMongoError:
        return set()
    return {person["id"] for person in rows if principal_is_current(person)} - withheld


async def _eligible_agreement(db, student, consent):
    if student.get("linked_user_id"):
        return False
    gate = await _guard_student_workflow(db=db, student=student, workflow=WORKFLOW_ACCOUNT_CREATION,
        scope_reference=consent["scope_reference"], policy_version=consent["policy_version"], action="account_terms")
    return (gate["decision"] == "allow" and consent["id"] in gate["consent_ids"]
            and consent["guardian_user_id"] in await _available_agreement_guardians(db, student["id"], [consent["guardian_user_id"]]))


async def _signed_guardian_agreement(db, student, *, qualifying_ids):
    query = {"id": {"$in": qualifying_ids}, "barn_id": student["barn_id"], "student_profile_id": student["id"],
             "workflow": WORKFLOW_ACCOUNT_CREATION, "status": CONSENT_GRANTED}
    for consent in await db[GUARDIAN_WORKFLOW_CONSENT_COLLECTION].find(query).to_list(None):
        receipt = _current_guardian_receipt(consent)
        if receipt and receipt["accepted_by_user_id"] in await _available_agreement_guardians(db, student["id"], [receipt["accepted_by_user_id"]]):
            return receipt
    raise HTTPException(403, "An authorized guardian must agree to the current Terms and Privacy Policy for this rider.")


async def _invite_guardians(db, student, invite_id, account_id):
    from core.minor_communication import protected_account_student_id
    if not account_id or await protected_account_student_id(db, barn_id=student["barn_id"], user_id=account_id) != student["id"]:
        return set()
    gate = await _guard_student_workflow(db=db, student=student, workflow=WORKFLOW_ACCOUNT_CREATION,
        scope_reference=invite_id, policy_version="v1", action="invite_terms", consent_required=False, existing_account_invitation=True)
    if gate["decision"] != "allow":
        return []
    return await _available_agreement_guardians(db, student["id"], gate["qualifying_guardian_user_ids"])


def _signed_invitation(invite, subject, guardians):
    request = invite.get("guardian_legal_request") or {}
    receipt = request.get("receipt") or {}
    if (request.get("student_id") == subject["student_id"] and request.get("user_id") == subject["user_id"]
            and receipt.get("source") == "guardian_invitation" and receipt.get("invite_id") == invite["id"]
            and receipt.get("accepted_by_user_id") in guardians
            and receipt.get("terms_version") == signup_requirements.TERMS_VERSION
            and receipt.get("privacy_version") == signup_requirements.PRIVACY_VERSION):
        return receipt
    return None


def _pending_invite(invite):
    try:
        expires = datetime.fromisoformat(invite["expires_at"])
        return invite["status"] == "pending" and (expires if expires.tzinfo else expires.replace(tzinfo=timezone.utc)) > _now_utc()
    except (ValueError, KeyError, TypeError):
        return False


_GUARDIAN_INVITATION_REQUIRED = {"code": "guardian_invitation_agreement_required",
    "message": "This invitation needs an authorized guardian’s agreement. Contact the barn."}


async def guardian_invitation_receipt(db, invite, student_id, account_id):
    student = await db[STUDENT_PROFILE_COLLECTION].find_one({"id": student_id}) if student_id else None
    if not student:
        raise HTTPException(403, _GUARDIAN_INVITATION_REQUIRED)
    subject = {"student_id": student_id, "user_id": account_id}
    guardians = await _invite_guardians(db, student, invite["id"], account_id)
    receipt = _signed_invitation(invite, subject, guardians)
    if receipt:
        return receipt
    if not guardians:
        raise HTTPException(403, _GUARDIAN_INVITATION_REQUIRED)
    # The normal password-verified recipient can request review. The guardian
    # sees the barn and rider on their dashboard, without the invitation token.
    old = invite.get("guardian_legal_request")
    if not isinstance(old, dict) or any(old.get(k) != v for k, v in subject.items()):
        await db.invites.update_one({"id": invite["id"], "status": "pending", "guardian_legal_request": old},
                                    {"$set": {"guardian_legal_request": subject}})
    raise HTTPException(403, _GUARDIAN_INVITATION_REQUIRED)


async def commit_guardian_invitation(db, invite, student_id, authenticated, persist):
    """Commit the rider's admission under the same authority fence as guardian changes."""
    from core import safeguarding
    from core.session_epochs import user_epoch
    from core.student_contact_authority import fence, mutate, unique

    # The request must survive a refusal so a qualifying guardian can see it.
    # It is never used as the authority for the membership commit below.
    await guardian_invitation_receipt(db, invite, student_id, authenticated["id"])
    profile = await db.student_profiles.find_one({"id": student_id}, {"barn_id": 1})
    if not profile:
        raise HTTPException(403, _GUARDIAN_INVITATION_REQUIRED)

    async def apply(store, student):
        current_invite = await store.invites.find_one({"id": invite["id"], "token_hash": invite["token_hash"]})
        if not current_invite or not _pending_invite(current_invite):
            raise HTTPException(410, "This invitation is no longer pending.")
        if any(current_invite.get(field) != invite.get(field) for field in ("barn_id", "role", "email")):
            raise HTTPException(409, "The invitation changed. Open it again.")
        account = await unique(store, "users", {"id": authenticated["id"]})
        if (account.get("password_hash") != authenticated.get("password_hash")
                or user_epoch(account) != user_epoch(authenticated) or account.get("email") != current_invite["email"]):
            raise HTTPException(409, "Your account changed. Sign in again.")
        if under_13_guardian_profiles_enabled():
            from core.guardian_managed_login import GUARDIAN_MANAGED_MESSAGE, guardian_managed
            if await guardian_managed(store, account, in_transaction=True):
                raise HTTPException(403, GUARDIAN_MANAGED_MESSAGE)
        subject = {"student_id": student_id, "user_id": account["id"]}
        guardians = await _invite_guardians(store, student, current_invite["id"], account["id"])
        agreement = _signed_invitation(current_invite, subject, guardians)
        if not agreement:
            raise HTTPException(403, _GUARDIAN_INVITATION_REQUIRED)
        signer = agreement["accepted_by_user_id"]
        await fence(store, "users", await unique(store, "users", {"id": signer}))
        link = await unique(store, "guardian_links", {"student_profile_id": student_id,
                            "barn_id": student["barn_id"], "guardian_user_id": signer, "status": GUARDIAN_LINK_ACTIVE})
        await fence(store, "guardian_links", link)
        await safeguarding.advance_admission_fence(db, student["barn_id"], student_id, session=store.session)
        return await persist(store, account, current_invite, agreement)

    return await mutate(db, actor=authenticated, actor_scope="own_account", barn_id=profile["barn_id"],
                        student_id=student_id, apply=apply, project_result=lambda _: {"ok": True})


async def _guardian_target_memberships(db, user_id: str, barn_id: str):
    """Current new-link target eligibility, not existing guardian STOP rights.

    Canonical explicit memberships override stale home mirrors. The existing
    no-row compatibility fallback remains owned by account_context.
    """
    user = await db.users.find_one({"id": user_id}, {"_id": 0})
    if not user:
        return []
    require_active(user)
    # The canonical no-row compatibility default must not invent the
    # parent/owner role that BN5-B requires for new guardian eligibility.
    if not str(user.get("role") or "").strip() and not await db.account_memberships.find_one({"user_id": user_id}, {"_id": 1}):
        return []
    return await current_facility_memberships(db, user, barn_id)


async def _user_has_barn_access(db, user_id: str, barn_id: str) -> bool:
    return bool(await _guardian_target_memberships(db, user_id, barn_id))


async def _user_is_guardian_candidate(db, user_id: str, barn_id: str) -> bool:
    """Return whether a user can be linked as a guardian for this barn.

    Preserve BN5-B parent/horse_owner roles and parent/owner relationships,
    using the same current target membership as the barn-access check.
    Mere staff/trainer access cannot satisfy the minor guardian gate.
    """
    memberships = await _guardian_target_memberships(db, user_id, barn_id)
    return any(membership.get("role") in GUARDIAN_USER_ROLES
               or membership.get("relationship_type") in GUARDIAN_MEMBERSHIP_RELATIONSHIPS
               for membership in memberships)


MINOR_GUARDIAN_REFUSED = ("A guardian must be an adult. This person's age is recorded as under 18, so they can't be "
                          "linked as a guardian. Link an adult guardian instead.")


async def _refuse_a_minor_guardian(db, user_id: str, barn_id: str) -> None:
    """Founder, 8 Nov 2026 (#1191, option C): "a guardian account can never be a minor". With HLC_FEATURES=
    guardian_never_minor on, no link is made for a known minor by any age record, a 17-year-old parent included.
    Someone with no age recorded may be an adult and is linked as before."""
    from core.leasee_grants import a_minor_guardian
    if await a_minor_guardian(db, user_id, barn_id):
        raise HTTPException(status_code=403, detail=MINOR_GUARDIAN_REFUSED)


async def _audit_minor_event(
    *,
    db,
    action: str,
    user: Dict[str, Any],
    request: Request,
    student: Dict[str, Any],
    workflow: str,
    guardian_links: list[Dict[str, Any]],
    resource_type: str = "student_profile",
    resource_id: Optional[str] = None,
    extra: Optional[Dict[str, Any]] = None,
    outcome: str = "success",
    status_code: Optional[int] = None,
) -> None:
    gate = student_workflow_gate(student, guardian_links, workflow=workflow)
    await audit.record(
        action=action,
        user=user,
        request=request,
        resource_type=resource_type,
        resource_id=resource_id or student.get("id"),
        outcome=outcome,
        status_code=status_code,
        metadata=audit_safe_minor_metadata(student=student, gate=gate, extra=extra),
        _db=db,
    )


def build_router(
    *,
    db,
    get_current_user,
    mailer_send,
    base_url_from_request,
    new_id,
) -> APIRouter:
    router = APIRouter(prefix="/student-profiles", tags=["student-guardians"])

    @router.get("/me/account-agreements")
    async def guardian_account_agreements(user=Depends(get_current_user)):
        rows = await db[GUARDIAN_WORKFLOW_CONSENT_COLLECTION].find({
            "guardian_user_id": user["id"], "workflow": WORKFLOW_ACCOUNT_CREATION,
            "status": CONSENT_GRANTED}).to_list(None)
        pending = []
        for row in rows:
            if _current_guardian_receipt(row):
                continue
            student = await db[STUDENT_PROFILE_COLLECTION].find_one({"id": row["student_profile_id"], "barn_id": row["barn_id"]})
            if student and await _eligible_agreement(db, student, row):
                pending.append({"consent_id": row["id"], "student_id": student["id"], "name": student["display_name"]})
        links = await db.guardian_links.find({"guardian_user_id": user["id"], "status": GUARDIAN_LINK_ACTIVE},
                                             {"student_profile_id": 1, "_id": 0}).to_list(None)
        students = [link["student_profile_id"] for link in links]
        invited = await db.invites.find({"guardian_legal_request.student_id": {"$in": students}, "status": "pending"},
            {"id": 1, "barn_id": 1, "role": 1, "guardian_legal_request": 1, "expires_at": 1, "status": 1}).to_list(None)
        for invite in invited:
            if not _pending_invite(invite):
                continue
            subject = invite["guardian_legal_request"]
            student = await db[STUDENT_PROFILE_COLLECTION].find_one({"id": subject["student_id"]})
            if not student:
                continue
            guardians = await _invite_guardians(db, student, invite["id"], subject.get("user_id"))
            if user["id"] in guardians and not _signed_invitation(invite, subject, guardians):
                barn = await find_barn_doc(db, invite["barn_id"], {"_id": 0, "name": 1})
                pending.append({"invite_id": invite["id"], "student_id": student["id"], "name": student["display_name"],
                                "barn_name": (barn or {}).get("name") or "the inviting barn", "role": invite.get("role")})
        return {"requests": pending}

    @router.post("/{student_id}/invitation-agreements/{invite_id}")
    async def accept_guardian_invitation(student_id: str, invite_id: str, body: GuardianAgreement,
                                         request: Request, user=Depends(get_current_user)):
        from core.student_contact_authority import mutate, unique, fence
        link_query = {"student_profile_id": student_id, "guardian_user_id": user["id"], "status": GUARDIAN_LINK_ACTIVE}
        link = await unique(db, "guardian_links", link_query)
        receipt = signup_requirements.consent_record(body.model_dump(), now_iso=_iso(_now_utc()),
            ip=client_ip(request), source="guardian_invitation")
        if receipt is None:
            raise HTTPException(422, "Agree to the Terms of Service and the Privacy Policy.")
        receipt.update({"accepted_by_user_id": user["id"], "invite_id": invite_id})

        async def apply(store, student):
            invite = await unique(store, "invites", {"id": invite_id, "guardian_legal_request.student_id": student_id,
                                                    "status": "pending"})
            guardians = await _invite_guardians(store, student, invite_id, invite["guardian_legal_request"].get("user_id"))
            if user["id"] not in guardians or not _pending_invite(invite):
                raise HTTPException(403, "This agreement is unavailable.")
            subject = invite["guardian_legal_request"]
            if not _signed_invitation(invite, subject, guardians):
                await fence(store, "guardian_links", await unique(store, "guardian_links", {**link_query, "barn_id": student["barn_id"]}))
                await store.invites.update_one({"_id": invite["_id"]}, {"$set": {"guardian_legal_request.receipt": receipt}})
            return {"ok": True}

        return await mutate(db, actor=user, barn_id=link["barn_id"], student_id=student_id,
                            apply=apply, actor_scope="guardian")

    @router.post("/{student_id}/account-agreements/{consent_id}")
    async def accept_guardian_agreement(student_id: str, consent_id: str, body: GuardianAgreement,
                                        request: Request, user=Depends(get_current_user)):
        from core.student_contact_authority import mutate, unique, fence
        request_row = await unique(db, GUARDIAN_WORKFLOW_CONSENT_COLLECTION, {
            "id": consent_id, "student_profile_id": student_id, "guardian_user_id": user["id"],
            "workflow": WORKFLOW_ACCOUNT_CREATION, "status": CONSENT_GRANTED})
        barn_id = request_row["barn_id"]
        receipt = signup_requirements.consent_record(body.model_dump(), now_iso=_iso(_now_utc()),
            ip=client_ip(request), source="guardian_account_creation")
        if receipt is None:
            raise HTTPException(422, "Agree to the Terms of Service and the Privacy Policy.")
        receipt["accepted_by_user_id"] = user["id"]

        async def apply(store, student):
            consent = await unique(store, GUARDIAN_WORKFLOW_CONSENT_COLLECTION, {
                "id": consent_id, "student_profile_id": student_id, "guardian_user_id": user["id"],
                "barn_id": barn_id, "workflow": WORKFLOW_ACCOUNT_CREATION, "status": CONSENT_GRANTED})
            if not await _eligible_agreement(store, student, consent):
                raise HTTPException(403, "This agreement is unavailable.")
            link = await unique(store, "guardian_links", {"barn_id": barn_id, "student_profile_id": student_id,
                                                        "guardian_user_id": user["id"], "status": GUARDIAN_LINK_ACTIVE})
            await fence(store, "guardian_links", link)
            if not _current_guardian_receipt(consent):
                await store[GUARDIAN_WORKFLOW_CONSENT_COLLECTION].update_one(
                    {"_id": consent["_id"]}, {"$set": {"signup_consent": receipt}})
            return {"ok": True}

        return await mutate(db, actor=user, barn_id=barn_id, student_id=student_id,
                            apply=apply, actor_scope="guardian")

    @router.post("")
    async def create_student_profile(
        body: StudentProfileCreate,
        request: Request,
        user=Depends(get_current_user),
    ):
        _require_student_manager(user)
        barn_id = resolve_barn_id(user)
        doc = {
            "id": new_id(),
            "barn_id": barn_id,
            "display_name": body.display_name.strip(),
            "birthdate": body.birthdate,
            "minor_status": normalize_minor_status(body.minor_status or MINOR_STATUS_UNKNOWN),
            "notes": body.notes,
            "status": "draft",
            "created_by_user_id": user["id"],
            "created_at": _iso(_now_utc()),
            "updated_at": _iso(_now_utc()),
        }
        doc["minor_status"] = minor_status_for_student(doc)
        # Founder decision, 6 Sep 2026: no account or profile of any kind for a
        # rider under 13 -- checked here too, not just at self-signup, since
        # this is the staff-facing creation path.
        # With IDENTITY_FEATURES=under_13_guardian_profiles (founder, 9 Nov
        # 2026) a new under-13 profile needs an active guardian link made in
        # the same step (lead, 9 Nov). This route is staff-only and cannot make
        # one, so it still refuses; only the words change.
        if doc["minor_status"] == MINOR_STATUS_UNDER_13:
            raise HTTPException(
                status_code=422,
                detail=UNDER_13_NEW_PROFILE if under_13_guardian_profiles_enabled()
                else "EquineSync does not create accounts or profiles for riders under 13.",
            )
        await db[STUDENT_PROFILE_COLLECTION].insert_one(doc)
        await _audit_minor_event(
            db=db,
            action="student_profile.created",
            user=user,
            request=request,
            student=doc,
            workflow=WORKFLOW_LESSON_READY,
            guardian_links=[],
        )
        return _project_student(doc)

    @router.get("")
    async def list_student_profiles(user=Depends(get_current_user)):
        _require_student_manager(user)
        rows = await db[STUDENT_PROFILE_COLLECTION].find(
            barn_filter(user),
            {"_id": 0},
        ).sort("created_at", -1).to_list(500)
        return rows

    @router.get("/{student_id}")
    async def get_student_profile(student_id: str, user=Depends(get_current_user)):
        _require_student_manager(user)
        return await _load_student_or_404(db, user, student_id)

    @router.post("/{student_id}/guardian-invites")
    async def create_guardian_invite(
        student_id: str,
        body: GuardianInviteCreate,
        request: Request,
        user=Depends(get_current_user),
    ):
        _require_student_manager(user)
        student = await _load_student_or_404(db, user, student_id)
        barn_id = resolve_barn_id(user)
        relationship = _normalize_relationship(body.relationship)
        email_l = body.email.lower()

        existing = await db.invites.find_one({
            "barn_id": barn_id,
            "email": email_l,
            "role": GUARDIAN_INVITE_ROLE,
            "status": "pending",
        })
        if existing:
            await db.invites.update_one(
                {"id": existing["id"]},
                {
                    "$addToSet": {"intended_student_profile_ids": student_id},
                    "$set": {
                        "guardian_relationship": relationship,
                        "updated_at": _iso(_now_utc()),
                    },
                },
            )
            if student.get("status") == "draft":
                await db[STUDENT_PROFILE_COLLECTION].update_one(
                    {"id": student_id, "barn_id": barn_id},
                    {"$set": {"status": "guardian_pending", "updated_at": _iso(_now_utc())}},
                )
            # As a new invitation reads: a held one's sends never read as held (core/invite_holds).
            invite = invite_holds.public_invite(await db.invites.find_one({"id": existing["id"]}, RESPONSE_PROJECTION))
            await _audit_minor_event(
                db=db,
                action="student_guardian.invite_reused",
                user=user,
                request=request,
                student=student,
                workflow=WORKFLOW_LESSON_READY,
                guardian_links=await _active_guardian_links(db, barn_id, student_id),
                resource_type="invite",
                resource_id=existing["id"],
            )
            return invite

        raw_token, token_hash = _new_token_pair()
        ttl_days = int(os.environ.get("INVITE_TTL_DAYS", "7"))
        expires_at = _now_utc() + timedelta(days=ttl_days)
        invite = {
            "id": new_id(),
            "email": email_l,
            "full_name": body.full_name,
            "role": GUARDIAN_INVITE_ROLE,
            "barn_id": barn_id,
            "token_hash": token_hash,
            "status": "pending",
            "message": None,
            "invited_by_id": user["id"],
            "invited_by_name": user.get("full_name"),
            "intended_student_profile_ids": [student_id],
            "guardian_relationship": relationship,
            "expires_at": _iso(expires_at),
            "created_at": _iso(_now_utc()),
            "sends": [],
        }
        # R1: one mail to a typed address, counted before the invitation is written (a reused one above sends nothing).
        from core import outbound_invites
        claim = await outbound_invites.spend(db, actor=user, barn_id=barn_id, address=email_l, kind="guardian_invite")
        try:   # everything up to the mail: a failure here sent nothing, so the send is given back
            await db.invites.insert_one(invite)
            if student.get("status") == "draft":
                await db[STUDENT_PROFILE_COLLECTION].update_one(
                    {"id": student_id, "barn_id": barn_id},
                    {"$set": {"status": "guardian_pending", "updated_at": _iso(_now_utc())}},
                )
            accept_url = f"{base_url_from_request(request)}/accept-invite?token={raw_token}"
        except BaseException:
            await outbound_invites.release(db, claim)
            raise
        async def send_guardian_invite_mail(send_id: Optional[str] = None) -> Dict[str, Any]:
            mail = await mailer_send(
                to=email_l,
                subject="You're invited to join EquineSync as a guardian",
                template="onboarding_invite",
                preserve_ambiguity=True,   # R1: a timeout after the provider took it is "unknown", never "error"
                variables={
                    "barn_name": "EquineSync",
                    "invitee_name": (body.full_name or email_l.split("@")[0]).strip() or "guardian",
                    "inviter_name": user.get("full_name") or "EquineSync",
                    "role_label": "Parent / Guardian",
                    "accept_url": accept_url,
                    "ttl_days": ttl_days,
                },
            )
            if mail.get("status") == "error":
                await outbound_invites.release(db, claim)
            await invite_holds.write_send(db.invites, {"id": invite["id"]}, send_id, {
                "at": _iso(_now_utc()), "status": mail.get("status"), "id": mail.get("id")})
            if mail.get("status") != "error":   # R1: a refused send was given back; its guardian copies would go uncounted
                from core.minor_communication import tell_guardians_of_invite
                await tell_guardians_of_invite(db, email=email_l, barn_name="EquineSync", send=mailer_send,
                                               source={"kind": "guardian_invite", "id": invite["id"]})
            return mail

        async def hold_guardian_invite(send_id: Optional[str] = None) -> None:
            """C47 silent hold (core/invite_holds): no invitation goes to a minor's address, this one included."""
            await invite_holds.write_send(db.invites, {"id": invite["id"]}, send_id, {
                "at": _iso(_now_utc()), "status": invite_holds.HELD},
                also_set={invite_holds.HELD: True})
            from core.minor_communication import tell_guardians_of_invite
            await tell_guardians_of_invite(db, email=email_l, barn_name="EquineSync", send=mailer_send,
                                           source={"kind": "guardian_invite", "id": invite["id"]}, held=True)

        async def record_unknown_guardian_invite(send_id: Optional[str] = None) -> None:
            await invite_holds.write_send(db.invites, {"id": invite["id"]}, send_id, {
                "at": _iso(_now_utc()), "status": "unknown"})

        out, pending = None, None
        if invite_holds.in_effect():
            # As in routes/invites: the send entry and the answer are written before the address is read or mailed,
            # and the send starts last.
            send_id = await invite_holds.open_send(db.invites, {"id": invite["id"]}, at=_iso(_now_utc()))
            out = invite_holds.public_invite(await db.invites.find_one({"id": invite["id"]}, RESPONSE_PROJECTION))
            pending = invite_holds.classify_and_send(
                db, email_l, partial(hold_guardian_invite, send_id), partial(send_guardian_invite_mail, send_id),
                partial(record_unknown_guardian_invite, send_id))
            mail = {"status": invite_holds.SAVED, "dev": False}
        else:
            mail = await send_guardian_invite_mail()
        try:
            await _audit_minor_event(
                db=db,
                action="student_guardian.invite_created",
                user=user,
                request=request,
                student=student,
                workflow=WORKFLOW_LESSON_READY,
                guardian_links=await _active_guardian_links(db, barn_id, student_id),
                resource_type="invite",
                resource_id=invite["id"],
            )
            if out is None:
                out = invite_holds.public_invite(await db.invites.find_one({"id": invite["id"]}, RESPONSE_PROJECTION))
            if mail.get("dev") and not is_production():   # never in production, sandbox fallback included (lead, 9 Nov)
                out["dev_accept_url"] = accept_url
        finally:
            invite_holds.after_response(pending)
        return out

    @router.post("/{student_id}/guardian-links")
    async def create_guardian_link(
        student_id: str,
        body: GuardianLinkCreate,
        request: Request,
        user=Depends(get_current_user),
    ):
        _require_student_manager(user)
        student = await _load_student_or_404(db, user, student_id)
        barn_id = resolve_barn_id(user)
        relationship = _normalize_relationship(body.relationship)

        guardian_user_id = body.guardian_user_id
        invite_id = body.invite_id
        if invite_id:
            inv = await db.invites.find_one({"id": invite_id, "barn_id": barn_id}, {"_id": 0})
            if not inv:
                raise HTTPException(status_code=404, detail="Invite not found")
            if inv.get("role") != GUARDIAN_INVITE_ROLE:
                raise HTTPException(status_code=409, detail="Guardian invite is not accepted")
            if inv.get("status") != "accepted" or not inv.get("accepted_user_id"):
                raise HTTPException(status_code=409, detail="Guardian invite is not accepted")
            if student_id not in (inv.get("intended_student_profile_ids") or []):
                raise HTTPException(status_code=403, detail="Invite is not linked to this student")
            guardian_user_id = inv["accepted_user_id"]

        if not guardian_user_id:
            raise HTTPException(status_code=422, detail="guardian_user_id or invite_id is required")
        if not await _user_has_barn_access(db, guardian_user_id, barn_id):
            raise HTTPException(status_code=404, detail="Guardian user not found")
        if not await _user_is_guardian_candidate(db, guardian_user_id, barn_id):
            raise HTTPException(status_code=403, detail="Guardian user is not eligible")
        await _refuse_a_minor_guardian(db, guardian_user_id, barn_id)

        existing = await db.guardian_links.find_one(
            {
                "barn_id": barn_id,
                "student_profile_id": student_id,
                "guardian_user_id": guardian_user_id,
                "status": {"$ne": "revoked"},
            },
            {"_id": 0},
        )
        if existing:
            return existing

        # Founder decision, 6 Sep 2026: a guardian retains access to ALL parts
        # of a minor's account -- a caller cannot narrow a guardian's scopes
        # on a minor's link. (Full access is still the pre-existing default
        # for an adult's guardian-adjacent links too; this just makes it
        # non-negotiable while the linked student is a minor.)
        requested_scopes = body.authority_scopes
        if requires_guardian(student.get("minor_status")) and requested_scopes is not None:
            full = _default_authority_scopes()
            if sorted({s.strip().upper() for s in requested_scopes}) != full:
                requested_scopes = None  # force full access; don't error on a narrower request
        link = {
            "id": new_id(),
            "barn_id": barn_id,
            "student_profile_id": student_id,
            "guardian_user_id": guardian_user_id,
            "relationship": relationship,
            "is_primary": bool(body.is_primary),
            "status": GUARDIAN_LINK_ACTIVE,
            "consent_status": CONSENT_GRANTED if requires_guardian(student.get("minor_status")) else "not_required",
            "authority_scopes": _normalize_authority_scopes(requested_scopes),
            "restricted_scopes": [],
            "restricted_workflows": [],
            "disputed": False,
            "version": 1,
            "invite_id": invite_id,
            "created_at": _iso(_now_utc()),
            "updated_at": _iso(_now_utc()),
        }
        # Directive 19 finding F-19-1: Motor adds ``_id`` to the dict it inserts;
        # insert a copy so the row we return (and audit) stays JSON-serialisable.
        from core.student_contact_authority import mutate, fence, unique
        async def apply(store, current_student):
            current_guardian_id = guardian_user_id
            if invite_id:
                invite = await unique(store, 'invites', {'id': invite_id, 'barn_id': barn_id})
                if invite.get('role') != GUARDIAN_INVITE_ROLE or invite.get('status') != 'accepted' or not invite.get('accepted_user_id'):
                    raise HTTPException(409, 'Guardian invite is not accepted')
                if student_id not in (invite.get('intended_student_profile_ids') or []):
                    raise HTTPException(403, 'Invite is not linked to this student')
                current_guardian_id = invite['accepted_user_id']
                await fence(store, 'invites', invite)
            if current_guardian_id != guardian_user_id:
                raise HTTPException(409, 'The accepted guardian changed. Review the current invite.')
            if not await _user_has_barn_access(store, current_guardian_id, barn_id):
                raise HTTPException(404, 'Guardian user not found')
            if not await _user_is_guardian_candidate(store, current_guardian_id, barn_id):
                raise HTTPException(403, 'Guardian user is not eligible')
            await _refuse_a_minor_guardian(store, current_guardian_id, barn_id)
            await fence(store, 'users', await unique(store, 'users', {'id': current_guardian_id}))
            memberships = await store.account_memberships.find({'user_id': current_guardian_id}).to_list(101)
            if len(memberships) > 100:
                raise HTTPException(409, 'The guardian membership source needs review.')
            for membership in memberships:
                await fence(store, 'account_memberships', membership)
            duplicate = await store.guardian_links.find_one({'barn_id': barn_id, 'student_profile_id': student_id,
                'guardian_user_id': current_guardian_id, 'status': {'$ne': 'revoked'}}, {'_id': 0})
            if duplicate:
                return duplicate
            scopes = body.authority_scopes
            if requires_guardian(current_student.get('minor_status')) and scopes is not None:
                if sorted({value.strip().upper() for value in scopes}) != _default_authority_scopes():
                    scopes = None
            value = {**link, 'authority_scopes': _normalize_authority_scopes(scopes),
                     'consent_status': CONSENT_GRANTED if requires_guardian(current_student.get('minor_status')) else 'not_required'}
            await store.guardian_links.insert_one(dict(value))
            return value
        created_id = link['id']
        link = await mutate(db, actor=user, barn_id=barn_id, student_id=student_id, apply=apply)
        if link['id'] != created_id:
            return link
        await _audit_minor_event(
            db=db,
            action="student_guardian.link_created",
            user=user,
            request=request,
            student=student,
            workflow=WORKFLOW_LESSON_READY,
            guardian_links=[link],
            resource_type="guardian_link",
            resource_id=link["id"],
        )
        await _release_held_assessment_notices(db, user, barn_id, student_id, request)
        from core import hlc_notices  # read when used: harnesses stub core modules
        await hlc_notices.a_guardian_was_linked(db, link.get("guardian_user_id"))
        return link

    @router.post("/{student_id}/guardian-consents")
    async def create_guardian_workflow_consent(
        student_id: str,
        body: GuardianWorkflowConsentCreate,
        request: Request,
        user=Depends(get_current_user),
    ):
        _require_student_manager(user)
        student = await _load_student_or_404(db, user, student_id)
        barn_id = resolve_barn_id(user)
        workflow = (body.workflow or "").strip().lower()
        if workflow not in WORKFLOW_CONSENT_REQUIRED:
            raise HTTPException(status_code=422, detail="Workflow consent is not required for this workflow")
        required_scope = WORKFLOW_AUTHORITY_SCOPES[workflow]
        guardian_link = await db.guardian_links.find_one(
            {
                "barn_id": barn_id,
                "student_profile_id": student_id,
                "guardian_user_id": body.guardian_user_id,
                "status": GUARDIAN_LINK_ACTIVE,
            },
            {"_id": 0},
        )
        if not guardian_link:
            raise HTTPException(status_code=404, detail="Guardian relationship not found")
        if required_scope not in {str(scope).strip().upper() for scope in guardian_link.get("authority_scopes") or []}:
            raise HTTPException(status_code=409, detail="Guardian authority is incomplete")
        now = _iso(_now_utc())
        consent = {
            "id": new_id(),
            "barn_id": barn_id,
            "student_profile_id": student_id,
            "guardian_user_id": body.guardian_user_id,
            "workflow": workflow,
            "scope_reference": body.scope_reference.strip(),
            "policy_version": body.policy_version.strip(),
            "status": CONSENT_GRANTED,
            "evidence_reference": (body.evidence_reference or "").strip() or None,
            "granted_by_user_id": user.get("id"),
            "grantor_authority_scope": required_scope,
            "effective_at": now,
            "expires_at": body.expires_at,
            "revoked_at": None,
            "version": 1,
            "created_at": now,
            "updated_at": now,
        }
        from core.student_contact_authority import mutate, fence, unique
        async def apply(store, current_student):
            current_link = await unique(store, 'guardian_links', {'barn_id': barn_id, 'student_profile_id': student_id,
                'guardian_user_id': body.guardian_user_id, 'status': GUARDIAN_LINK_ACTIVE})
            if required_scope not in {str(value).strip().upper() for value in current_link.get('authority_scopes') or []}:
                raise HTTPException(409, 'Guardian authority is incomplete')
            await fence(store, 'guardian_links', current_link)
            await store[GUARDIAN_WORKFLOW_CONSENT_COLLECTION].insert_one(dict(consent))
            return consent
        await mutate(db, actor=user, barn_id=barn_id, student_id=student_id, apply=apply)
        gate = await _guard_student_workflow(
            db=db,
            student=student,
            workflow=workflow,
            scope_reference=body.scope_reference,
            policy_version=body.policy_version,
            action="consent_granted",
        )
        await audit.record(
            action="student_guardian.workflow_consent_granted",
            user=user,
            request=request,
            resource_type="guardian_workflow_consent",
            resource_id=consent["id"],
            metadata=audit_safe_guardian_minor_metadata(gate),
            _db=db,
        )
        return consent

    @router.post("/{student_id}/issue-login")
    async def issue_student_login(
        student_id: str,
        body: StudentIssueLoginBody,
        request: Request,
        user=Depends(get_current_user),
    ):
        """Founder decision, 6 Sep 2026: a minor's own login credentials get
        created only after the workflow began with a guardian's authorization
        -- enforced here against the same WORKFLOW_ACCOUNT_CREATION consent
        `/guardian-consents` already grants, not a new parallel mechanism.
        Staff issue credentials after the authorized guardian personally accepts
        the current legal documents for this account-creation consent.
        """
        _require_student_manager(user)
        student = await _load_student_or_404(db, user, student_id)
        barn_id = resolve_barn_id(user)

        if student.get("linked_user_id"):
            raise HTTPException(status_code=409, detail="This student already has a login")

        # With IDENTITY_FEATURES=under_13_guardian_profiles a profile may hold an
        # under-13 recorded from a date, which ages with it (minor_safety
        # AGE_BASIS_FIELD), so the gate reads the classified status there.
        u13_switch = under_13_guardian_profiles_enabled()
        age_now = minor_status_for_student(student) if u13_switch else student.get("minor_status")
        creation_gate = account_creation_decision(age_now)
        if creation_gate["decision"] == "block":
            # under-13 -- should never reach here given the create-time block,
            # but this is the defense-in-depth backstop for it.
            raise HTTPException(status_code=422, detail=creation_gate["message"])
        # IDENTITY_FEATURES=birthdate_required (founder, 9 Nov 2026): every new account carries a date of birth, and a
        # child's own login takes the profile's, so a profile with only an age band records the date first.
        from core import signup_birthdate
        if signup_birthdate.enabled() and not str(student.get("birthdate") or "").strip():
            raise HTTPException(status_code=422, detail="Record this rider's date of birth before giving them a login.")

        gate = await _guard_student_workflow(
            db=db,
            student=student,
            workflow=WORKFLOW_ACCOUNT_CREATION,
            scope_reference=body.scope_reference,
            policy_version=body.policy_version,
            action="issue_login",
        )
        if gate["decision"] != "allow":
            await audit.record(
                action="student_profile.login_issue_blocked",
                user=user,
                request=request,
                resource_type="student_profile",
                resource_id=student_id,
                outcome="denied",
                metadata=audit_safe_guardian_minor_metadata(gate),
                _db=db,
            )
            raise HTTPException(status_code=403, detail=guardian_minor_public_error_detail(gate))

        existing = await db.users.find_one({"email": body.email.lower()})
        if existing:
            raise HTTPException(status_code=400, detail="Email already registered")

        new_user_id = new_id()
        now = _iso(_now_utc())
        new_user = {
            "id": new_user_id,
            "email": body.email.lower(),
            "full_name": student.get("display_name"),
            "role": "rider",
            "role_status": "active",
            "barn_id": barn_id,
            "password_hash": hash_pwd(body.password),
            "email_verified": False,
            "birthdate": student.get("birthdate"),
            "minor_status": age_now,
            "student_profile_id": student_id,
            "created_at": now,
        }
        claim = {"id": student_id, "barn_id": barn_id, "linked_user_id": {"$in": [None, ""]},
                 "guardian_safeguarding_version": student.get("guardian_safeguarding_version"),
                 "minor_status": student.get("minor_status"), "birthdate": student.get("birthdate")}
        profile_update = {"$set": {"linked_user_id": new_user_id, "updated_at": now,
                          "status": "lesson_ready" if student.get("status") == "guardian_pending" else student.get("status")}}

        if requires_guardian(age_now):
            from core import safeguarding
            from core.student_contact_authority import Store, fence, unique
            from pymongo.errors import PyMongoError
            from pymongo.read_concern import ReadConcern
            from pymongo.write_concern import WriteConcern

            reviewed = await _signed_guardian_agreement(db, student, qualifying_ids=gate["consent_ids"])

            async def issue_with_guardian(session):
                store = Store(db, session)
                current = await store.student_profiles.find_one(claim)
                if not current:
                    raise HTTPException(409, "This rider's record changed. Review it and try again.")
                current_gate = await _guard_student_workflow(db=store, student=current, workflow=WORKFLOW_ACCOUNT_CREATION,
                    scope_reference=body.scope_reference, policy_version=body.policy_version, action="issue_login")
                if current_gate["decision"] != "allow":
                    raise HTTPException(403, guardian_minor_public_error_detail(current_gate))
                agreement = await _signed_guardian_agreement(store, current, qualifying_ids=current_gate["consent_ids"])
                if agreement != reviewed:
                    raise HTTPException(409, "This rider's record changed. Review it and try again.")
                await fence(store, "users", await unique(store, "users", {"id": agreement["accepted_by_user_id"]}))
                await safeguarding.advance_admission_fence(db, barn_id, student_id, session=session)
                claimed = await store.student_profiles.update_one(claim, profile_update)
                if claimed.matched_count != 1:
                    raise HTTPException(409, "This rider's record changed. Review it and try again.")
                await store.users.insert_one({**new_user, "signup_consent": agreement})

            try:
                async with await db.client.start_session() as session:
                    await session.with_transaction(issue_with_guardian, read_concern=ReadConcern("snapshot"),
                        write_concern=WriteConcern("majority"), max_commit_time_ms=10000)
            except PyMongoError:
                raise HTTPException(503, "The login could not be confirmed. Check the rider’s account before trying again.") from None
        else:
            new_user["signup_consent_pending"] = True  # A staff-created adult account signs for itself.
            if u13_switch:
                claimed = await db[STUDENT_PROFILE_COLLECTION].update_one(claim, {"$set": {"linked_user_id": new_user_id}})
                if claimed.matched_count != 1:
                    raise HTTPException(409, "This rider's record changed. Review it and try again.")
                try:
                    await db.users.insert_one(dict(new_user))
                except Exception:
                    await db[STUDENT_PROFILE_COLLECTION].update_one(
                        {"id": student_id, "linked_user_id": new_user_id}, {"$set": {"linked_user_id": None}})
                    raise
            else:
                await db.users.insert_one(dict(new_user))
            await db[STUDENT_PROFILE_COLLECTION].update_one({"id": student_id, "barn_id": barn_id}, profile_update)
        await audit.record(
            action="student_profile.login_issued",
            user=user,
            request=request,
            resource_type="user",
            resource_id=new_user_id,
            metadata={"student_profile_id": student_id, **audit_safe_guardian_minor_metadata(gate)},
            _db=db,
        )
        # Directive 19 finding F-19-3: the issued login was created unverified
        # with no way to verify it, so wherever ENFORCE_EMAIL_VERIFICATION is on
        # the minor could never sign in. Same token and mail as self-service
        # registration (verify_email is on NOTICE_TEMPLATE_ALLOWLIST: an address
        # confirmation may reach a 13 to 17 account holder alone). Best-effort,
        # never blocks the issue.
        from routes.auth import _send_verification_email  # local: routes.auth is heavy to import
        resp: Dict[str, Any] = {"ok": True, "user_id": new_user_id, "verification_email_sent": False}
        try:
            verify_ttl = email_verify_ttl_hours()
            raw_verify = await issue_token(db, new_user_id, PURPOSE_EMAIL_VERIFY, verify_ttl)
            await _send_verification_email(new_user, raw_verify, verify_ttl)
            resp["verification_email_sent"] = True
            if not is_production():
                resp["dev_verification_token"] = raw_verify
        except Exception:  # pragma: no cover - logged, the login still exists
            import logging
            logging.getLogger(__name__).exception("issue-login verification email failed for user=%s", new_user_id)
        return resp

    @router.get("/{student_id}/guardian-links")
    async def list_guardian_links(student_id: str, user=Depends(get_current_user)):
        _require_student_manager(user)
        student = await _load_student_or_404(db, user, student_id)
        rows = await db.guardian_links.find({"barn_id": resolve_barn_id(user), "student_profile_id": student_id}, {"_id": 0}).sort("created_at", 1).to_list(50)
        names = {}
        ids = [r.get("guardian_user_id") for r in rows if r.get("guardian_user_id")]
        if ids:
            for u in await db.users.find({"id": {"$in": ids}}, {"_id": 0, "id": 1, "full_name": 1}).to_list(50):
                names[u["id"]] = u.get("full_name")
        for r in rows:
            r["guardian_name"] = names.get(r.get("guardian_user_id"))
        out = {"student_profile_id": student_id, "links": rows, "authority_scopes": sorted(GUARDIAN_AUTHORITY_SCOPES)}
        if under_13_guardian_profiles_enabled():
            # Founder answer 13 (9 Nov 2026): the barn sees whether the child's login is locked.
            from core.guardian_managed_login import login_state
            out["login_state"] = await login_state(db, student)
        return out

    @router.post("/{student_id}/guardian-links/{link_id}/restrict")
    async def restrict_guardian_link(student_id: str, link_id: str, body: GuardianLinkRestrict, request: Request, user=Depends(get_current_user)):
        """G1 WS-E (HLF-114): the gate already honours restricted_scopes,
        restricted_workflows and disputed on a link; this is the route that
        sets them, with the reason kept, and re-evaluates the student."""
        _require_student_manager(user)
        student = await _load_student_or_404(db, user, student_id)
        barn_id = resolve_barn_id(user)
        existing = await db.guardian_links.find_one({"id": link_id, "barn_id": barn_id, "student_profile_id": student_id}, {"_id": 0})
        if not existing:
            raise HTTPException(status_code=404, detail="Guardian relationship not found")
        if existing.get("status") != GUARDIAN_LINK_ACTIVE:
            raise HTTPException(status_code=409, detail="Only an active relationship can be restricted")
        scopes = sorted({s.strip().upper() for s in body.restricted_scopes if s and s.strip()})
        unknown = [s for s in scopes if s not in GUARDIAN_AUTHORITY_SCOPES]
        if unknown:
            raise HTTPException(status_code=422, detail=f"Unknown authority scope: {unknown[0]}")
        workflows = sorted({w.strip().lower() for w in body.restricted_workflows if w and w.strip()})
        if not scopes and not workflows and not body.disputed:
            raise HTTPException(status_code=422, detail="Restrict at least one scope or workflow, or mark the authority disputed")
        now = _iso(_now_utc())
        restriction = {"reason": body.reason.strip(), "evidence_reference": (body.evidence_reference or "").strip() or None,
                       "set_by_user_id": user.get("id"), "set_by_name": user.get("full_name"), "set_at": now}
        from core.student_contact_authority import mutate, unique
        async def apply(store, current_student):
            current = await unique(store, 'guardian_links', {'id': link_id, 'barn_id': barn_id, 'student_profile_id': student_id})
            if current.get('status') != GUARDIAN_LINK_ACTIVE:
                raise HTTPException(409, 'Only an active relationship can be restricted')
            await access_update(store, "guardian_links",
                {"id": link_id, "barn_id": barn_id, "student_profile_id": student_id},
                {"$set": {"restricted_scopes": scopes, "restricted_workflows": workflows, "disputed": bool(body.disputed),
                          "restriction": restriction, "updated_at": now},
                 "$push": {"restriction_history": {**restriction, "restricted_scopes": scopes, "restricted_workflows": workflows, "disputed": bool(body.disputed), "action": "restricted"}},
                 "$inc": {"version": 1}})
            return {'id': link_id, 'status': current.get('status')}
        await mutate(db, actor=user, barn_id=barn_id, student_id=student_id, apply=apply)
        gate = guardian_minor_workflow_gate(
            workflow=WORKFLOW_LESSON_READY, students=[student],
            guardian_links=await _active_guardian_links(db, barn_id, student_id), workflow_consents=[],
            barn_id=barn_id, scope_reference=f"student_profile:{student_id}:lesson_ready", policy_version="lesson-ready-v1",
            action="relationship_restricted",
        )
        await audit.record(action="student_guardian.link_restricted", user=user, request=request, resource_type="guardian_link",
                           resource_id=link_id, outcome="success",
                           metadata={**audit_safe_guardian_minor_metadata(gate), "restricted_scopes": scopes, "restricted_workflows": workflows,
                                     "disputed": bool(body.disputed), "evidence_reference_present": bool(restriction["evidence_reference"])}, _db=db)
        return {"ok": True, "link": await db.guardian_links.find_one({"id": link_id}, {"_id": 0}), "lesson_ready_decision": gate.get("decision")}

    @router.post("/{student_id}/guardian-links/{link_id}/restrict/lift")
    async def lift_guardian_link_restriction(student_id: str, link_id: str, body: GuardianLinkRevoke, request: Request, user=Depends(get_current_user)):
        _require_student_manager(user)
        student = await _load_student_or_404(db, user, student_id)
        barn_id = resolve_barn_id(user)
        existing = await db.guardian_links.find_one({"id": link_id, "barn_id": barn_id, "student_profile_id": student_id}, {"_id": 0})
        if not existing:
            raise HTTPException(status_code=404, detail="Guardian relationship not found")
        if not (body.reason or "").strip():
            raise HTTPException(status_code=422, detail="Say why the restriction is lifted")
        now = _iso(_now_utc())
        from core.student_contact_authority import mutate, unique
        async def apply(store, current_student):
            current = await unique(store, 'guardian_links', {'id': link_id, 'barn_id': barn_id, 'student_profile_id': student_id})
            await access_update(store, "guardian_links",
                {"id": link_id, "barn_id": barn_id, "student_profile_id": student_id},
                {"$set": {"restricted_scopes": [], "restricted_workflows": [], "disputed": False, "restriction": None, "updated_at": now},
                 "$push": {"restriction_history": {"action": "lifted", "reason": body.reason.strip(), "set_by_user_id": user.get("id"), "set_by_name": user.get("full_name"), "set_at": now}},
                 "$inc": {"version": 1}})
            return {'id': link_id, 'status': current.get('status')}
        await mutate(db, actor=user, barn_id=barn_id, student_id=student_id, apply=apply)
        gate = guardian_minor_workflow_gate(
            workflow=WORKFLOW_LESSON_READY, students=[student],
            guardian_links=await _active_guardian_links(db, barn_id, student_id), workflow_consents=[],
            barn_id=barn_id, scope_reference=f"student_profile:{student_id}:lesson_ready", policy_version="lesson-ready-v1",
            action="relationship_restriction_lifted",
        )
        await audit.record(action="student_guardian.link_restriction_lifted", user=user, request=request, resource_type="guardian_link",
                           resource_id=link_id, outcome="success", metadata=audit_safe_guardian_minor_metadata(gate), _db=db)
        await _release_held_assessment_notices(db, user, barn_id, student_id, request)
        return {"ok": True, "link": await db.guardian_links.find_one({"id": link_id}, {"_id": 0}), "lesson_ready_decision": gate.get("decision")}

    @router.post("/{student_id}/guardian-links/{link_id}/revoke")
    async def revoke_guardian_link(
        student_id: str,
        link_id: str,
        request: Request,
        body: Optional[GuardianLinkRevoke] = None,
        user=Depends(get_current_user),
    ):
        _require_student_manager(user)
        student = await _load_student_or_404(db, user, student_id)
        barn_id = resolve_barn_id(user)
        existing = await db.guardian_links.find_one(
            {"id": link_id, "barn_id": barn_id, "student_profile_id": student_id},
            {"_id": 0},
        )
        if not existing:
            raise HTTPException(status_code=404, detail="Guardian relationship not found")
        now = _iso(_now_utc())
        from core.student_contact_authority import mutate, unique
        async def apply(store, current_student):
            current = await unique(store, 'guardian_links', {'id': link_id, 'barn_id': barn_id, 'student_profile_id': student_id})
            await store.guardian_links.update_one(
                {"id": link_id, "barn_id": barn_id, "student_profile_id": student_id},
                {
                    "$set": {
                        "status": "revoked",
                        "revoked_at": now,
                        "revoked_by_user_id": user.get("id"),
                        "revocation_reason_present": bool(body and body.reason),
                        "updated_at": now,
                    },
                    "$inc": {"version": 1},
                },
            )
            await store[GUARDIAN_WORKFLOW_CONSENT_COLLECTION].update_many(
                {
                    "barn_id": barn_id,
                    "student_profile_id": student_id,
                    "guardian_user_id": current.get("guardian_user_id"),
                    "status": CONSENT_GRANTED,
                },
                {
                    "$set": {"status": "revoked", "revoked_at": now, "updated_at": now},
                    "$inc": {"version": 1},
                },
            )
            return {'id': link_id, 'status': 'revoked'}
        await mutate(db, actor=user, barn_id=barn_id, student_id=student_id, apply=apply)
        gate = guardian_minor_workflow_gate(
            workflow=WORKFLOW_LESSON_READY,
            students=[student],
            guardian_links=[],
            workflow_consents=[],
            barn_id=barn_id,
            scope_reference=f"student_profile:{student_id}:lesson_ready",
            policy_version="lesson-ready-v1",
            action="relationship_revoked",
        )
        await audit.record(
            action="student_guardian.link_revoked",
            user=user,
            request=request,
            resource_type="guardian_link",
            resource_id=link_id,
            outcome="success",
            metadata=audit_safe_guardian_minor_metadata(gate),
            _db=db,
        )
        return {"ok": True, "status": "revoked"}

    @router.patch("/{student_id}/status")
    async def patch_student_status(
        student_id: str,
        body: StudentStatusPatch,
        request: Request,
        user=Depends(get_current_user),
    ):
        _require_student_manager(user)
        status = (body.status or "").strip().lower()
        if status not in STUDENT_PROFILE_STATUSES:
            raise HTTPException(status_code=422, detail="Invalid student profile status")
        student = await _load_student_or_404(db, user, student_id)
        barn_id = resolve_barn_id(user)
        links = await _active_guardian_links(db, barn_id, student_id)
        if status == "lesson_ready":
            gate = student_workflow_gate(student, links, workflow=WORKFLOW_LESSON_READY)
            if gate["decision"] != "allow":
                await _audit_minor_event(
                    db=db,
                    action="student_profile.status_blocked",
                    user=user,
                    request=request,
                    student=student,
                    workflow=WORKFLOW_LESSON_READY,
                    guardian_links=links,
                    outcome="denied",
                    status_code=409,
                )
                raise HTTPException(status_code=409, detail="Active guardian required")
            v11_gate = await _guard_student_workflow(
                db=db,
                student=student,
                workflow=WORKFLOW_LESSON_READY,
                scope_reference=f"student_profile:{student_id}:lesson_ready",
                policy_version="lesson-ready-v1",
                action="student_profile.status_lesson_ready",
            )
            if v11_gate["decision"] != "allow":
                await audit.record(
                    action="student_profile.status_blocked",
                    user=user,
                    request=request,
                    resource_type="student_profile",
                    resource_id=student_id,
                    outcome="denied",
                    status_code=409,
                    metadata=audit_safe_guardian_minor_metadata(v11_gate),
                    _db=db,
                )
                raise HTTPException(status_code=409, detail=guardian_minor_public_error_detail(v11_gate))

        await db[STUDENT_PROFILE_COLLECTION].update_one(
            {"id": student_id, "barn_id": barn_id},
            {"$set": {"status": status, "updated_at": _iso(_now_utc())}},
        )
        updated = await _load_student_or_404(db, user, student_id)
        await _audit_minor_event(
            db=db,
            action="student_profile.status_changed",
            user=user,
            request=request,
            student=updated,
            workflow=WORKFLOW_LESSON_READY,
            guardian_links=links,
        )
        await _release_held_assessment_notices(db, user, barn_id, student_id, request)  # e.g. an archived profile reactivated
        return updated

    from core.access_editor_commands import register as register_access_editors
    register_access_editors(router, db, get_current_user, "student_guardians", locals())

    return router
