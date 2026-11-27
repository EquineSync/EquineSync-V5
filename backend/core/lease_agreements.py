"""core/lease_agreements.py — the signed copy that starts a paper lease (FF-07-R002).

Founder rule (31 Oct 2026): a lease starts when its agreement is signed. A DocuSign envelope is the usual way; for
a paper lease, management uploads the signed copy and marks it in effect. This is that copy: one file per lease,
held privately with the storage plumbing the horse documents use (presigned PUT, store-verified confirm, signed
reads), linked to the grant it started.

Access:
  upload, confirm   barn management (admin or manager) of the horse's barn, while the lease awaits its agreement.
  read              the horse's owner, the lessee, and barn management.
Confirming the upload marks the agreement in effect (core/leasee_grants.mark_agreement_in_effect): the lease starts
then if the lessee has an account, otherwise when they join. A repeated confirm finishes what an interrupted one
left undone and never starts a lease twice.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from fastapi import HTTPException

from core import leasee_grants as grants
from core.tenancy import resolve_barn_id
from storage import UploadIntent, build_key, get_provider, validate_upload

log = logging.getLogger(__name__)

COLLECTION = "lease_agreement_copies"
STORAGE_KIND = "document"  # pdf, jpeg, png up to 20 MB (storage.ALLOWED_MIME / MAX_BYTES)
STATUS_PENDING = "upload_pending"
STATUS_UPLOADED = "uploaded"
UPLOAD_TTL_MINUTES = 15
READ_TTL_MINUTES = 15
SAFE_KEYS = ("id", "grant_id", "horse_id", "filename", "mime_type", "byte_size", "status", "uploaded_by_user_id",
             "created_at", "uploaded_at")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def safe_copy(row: Dict[str, Any]) -> Dict[str, Any]:
    return {k: row.get(k) for k in SAFE_KEYS}


def may_mark(user: Dict[str, Any], horse: Dict[str, Any]) -> bool:
    return grants.has_oversight(user) and resolve_barn_id(user) == horse.get("barn_id")


def require_management(user: Dict[str, Any], horse: Dict[str, Any]) -> None:
    if not may_mark(user, horse):
        raise HTTPException(403, "Only the barn's admin or manager marks a signed lease copy in effect.")


def require_terms_approved(grant_row: Dict[str, Any]) -> None:
    """A lease with its own terms goes out for signature only once the owner approved the current version."""
    if grant_row.get("lease_terms_v2") and not grants.terms_v2_owner_approved(grant_row):
        raise HTTPException(409, "The owner must approve the lease terms before the agreement goes out.")


def require_awaiting(grant_row: Dict[str, Any]) -> None:
    if grant_row.get("status") != grants.STATUS_PENDING or not grant_row.get("awaiting_agreement"):
        raise HTTPException(409, "This lease is not awaiting its signed agreement.")


async def create_upload_intent(db, user: Dict[str, Any], horse: Dict[str, Any], grant_row: Dict[str, Any], *,
                               filename: str, mime_type: str, byte_size: int) -> Dict[str, Any]:
    require_management(user, horse)
    require_awaiting(grant_row)
    require_terms_approved(grant_row)
    clean_name = "".join(ch for ch in (filename or "").strip() if ch.isprintable() and ch not in "/\\")[:160]
    if not clean_name:
        raise HTTPException(422, "A file name is required")
    validate_upload(STORAGE_KIND, mime_type, byte_size)
    key = build_key("default", STORAGE_KIND, f"lease-agreements/{grant_row['id']}", clean_name,
                    barn_id=horse.get("barn_id"))
    from core import upload_verification
    intent: UploadIntent = get_provider().prepare_upload(
        key=key, mime=mime_type, byte_size=byte_size, ttl_minutes=UPLOAD_TTL_MINUTES,
        **upload_verification.signed_length_kwargs(byte_size))
    row = {
        "id": uuid.uuid4().hex, "grant_id": grant_row["id"], "horse_id": horse["id"], "barn_id": horse.get("barn_id"),
        "filename": clean_name, "mime_type": mime_type, "byte_size": int(byte_size), "status": STATUS_PENDING,
        "storage_key": intent.storage_key, "storage_provider": get_provider().name(),
        "terms_version": grant_row.get("lease_terms_v2_version") or 0,
        "uploaded_by_user_id": user.get("id"), "created_at": _now_iso(), "uploaded_at": None,
    }
    await db[COLLECTION].insert_one(dict(row))
    return {"copy": safe_copy(row), "upload": {"upload_url": intent.upload_url, "upload_method": intent.upload_method,
                                              "expires_at": intent.expires_at, "mime_type": mime_type}}


async def confirm(db, user: Dict[str, Any], horse: Dict[str, Any], grant_row: Dict[str, Any], copy_id: str, *,
                  byte_size: Optional[int] = None, request=None) -> Dict[str, Any]:
    """The store says the file arrived; the copy is claimed once, then the agreement is marked in effect."""
    require_management(user, horse)
    row = await db[COLLECTION].find_one({"id": copy_id, "grant_id": grant_row["id"]}, {"_id": 0})
    if not row:
        raise HTTPException(404, "Signed copy not found")
    agreement = grant_row.get("agreement") or {}
    if row.get("status") == STATUS_UPLOADED and agreement.get("document_id") == copy_id:
        return {"copy": safe_copy(row), "grant": grants.view(grant_row), "started_now": False}  # already done
    require_awaiting(grant_row)
    if row.get("status") == STATUS_PENDING:
        if byte_size is not None and int(byte_size) != int(row.get("byte_size") or 0):
            raise HTTPException(409, "Uploaded size does not match the intent")
        from core import upload_verification
        stored = await upload_verification.require_stored_object(
            get_provider(), row.get("storage_key"), byte_size=row.get("byte_size"), mime=row.get("mime_type"))
        update = {"status": STATUS_UPLOADED, "uploaded_at": _now_iso()}
        if stored is not None:
            update.update(storage_verified_at=update["uploaded_at"], storage_etag=stored.get("etag"))
        claimed = await db[COLLECTION].update_one({"id": copy_id, "status": STATUS_PENDING}, {"$set": update})
        row = await db[COLLECTION].find_one({"id": copy_id}, {"_id": 0})
        if getattr(claimed, "matched_count", 0) != 1 and not (row and row.get("status") == STATUS_UPLOADED):
            # This confirm did not move the copy, and no other confirm did either: the abandoned-upload sweep
            # (FF-31-R011) claimed or removed it meanwhile. Refused, never carried on as if confirmed.
            raise HTTPException(409, "This upload is no longer pending")
    if not row or row.get("status") != STATUS_UPLOADED:
        raise HTTPException(409, "This upload is no longer pending")
    try:
        started = await grants.mark_agreement_in_effect(
            db, grant_row=grant_row, actor=user, request=request,
            agreement={"kind": "signed_copy", "document_id": copy_id, "marked_by_user_id": user.get("id"),
                       "terms_version_sent": row.get("terms_version", grant_row.get("lease_terms_v2_version") or 0)})
    except grants.AgreementConflict as exc:
        # A confirm alongside this one may have started the lease with this same copy: that is success, not a conflict.
        latest = await db[grants.COLLECTION].find_one({"id": grant_row["id"]}, {"_id": 0}) or {}
        if (latest.get("agreement") or {}).get("document_id") == copy_id:
            return {"copy": safe_copy(row), "grant": grants.view(latest), "started_now": False}
        raise HTTPException(409, str(exc)) from exc
    return {"copy": safe_copy(row), "grant": grants.view(started), "started_now": True}


LEASE_DOCUMENT_TYPE = "lease_agreement"


async def grant_for_signature_request(db, user: Dict[str, Any], grant_id: str, subject_user_id: Optional[str],
                                      document_type: str,
                                      subject_student_profile_id: Optional[str] = None) -> Dict[str, Any]:
    """A lease signature request names the lease it starts: one awaiting its agreement in this barn, sent to its own
    lessee. Anything else is refused, so a completed envelope can only ever start the lease it was made for."""
    if document_type != LEASE_DOCUMENT_TYPE:
        raise HTTPException(422, "Only a lease agreement can be linked to a lease.")
    row = await db[grants.COLLECTION].find_one({"id": grant_id, "grant_type": grants.GRANT_TYPE,
                                                "barn_id": resolve_barn_id(user)}, {"_id": 0})
    if not row:
        raise HTTPException(404, "Lease not found in this barn")
    require_awaiting(row)
    require_terms_approved(row)
    if not row.get("grantee_user_id") or row["grantee_user_id"] != subject_user_id:
        raise HTTPException(422, "The lease agreement is signed by the lease's own lessee, once they have an account.")
    if subject_student_profile_id:
        # For a minor lessee their guardians sign; the profile must be the lessee's own, never another child's.
        profile = await db.student_profiles.find_one({"id": subject_student_profile_id, "barn_id": row.get("barn_id")},
                                                     {"_id": 0, "user_id": 1, "linked_user_id": 1})
        if not profile or row["grantee_user_id"] not in (profile.get("user_id"), profile.get("linked_user_id")):
            raise HTTPException(422, "That student profile is not the lessee's.")
    return row


async def _signed_copy_verified(db, request_doc: Dict[str, Any]) -> bool:
    """FF-30-R006 F1b (lead FQ-1, 22 Nov 2026): with the signed-copies switch on, a lease starts only on a verified
    signed copy: the request's own, or for a minor's agreement the counted guardian copy's. A minor's request is never
    sent itself (resolve_signers refuses it: minor_goes_to_guardians), so its counted guardian copy is the only one it
    rests on (lead and HLC, 23 Nov). Off, always true."""
    from core import docusign_signed_copies as copies
    if not copies.enabled():
        return True
    if (request_doc.get(copies.FIELD) or {}).get("state") == copies.VERIFIED:
        return True
    from core import guardian_envelopes
    from core.document_workflows import DOCUMENT_REQUESTS_COLLECTION
    row_id = (request_doc.get(guardian_envelopes.CONSENT_FIELD) or {}).get("row_id")
    if not row_id:
        return False
    counted = await db[DOCUMENT_REQUESTS_COLLECTION].find_one(
        {"id": row_id, "barn_id": request_doc.get("barn_id"), guardian_envelopes.PARENT_FIELD: request_doc.get("id")},
        {"_id": 0, copies.FIELD: 1})
    return ((counted or {}).get(copies.FIELD) or {}).get("state") == copies.VERIFIED


async def start_linked_lease(db, request_id: str) -> None:
    """FF-07-R002: a completed lease agreement starts its lease. Read after the status (and any guardian settlement) is
    written, so it sees the request as stored; repeated events change nothing. Moved here from
    routes/document_signatures.py (FF-30-R006 F1b), unchanged, so the signed-copy check can start a lease too."""
    from core import guardian_envelopes
    from core.document_workflows import DOCUMENT_REQUESTS_COLLECTION
    stored = await db[DOCUMENT_REQUESTS_COLLECTION].find_one({"id": request_id}, {"_id": 0})
    if stored and stored.get(guardian_envelopes.PARENT_FIELD):
        # A guardian's copy of a minor's agreement: its request (settled just before this) names the lease.
        stored = await db[DOCUMENT_REQUESTS_COLLECTION].find_one(
            {"id": stored[guardian_envelopes.PARENT_FIELD], "barn_id": stored.get("barn_id")}, {"_id": 0})
    if stored and stored.get("leasee_grant_id"):
        await start_from_signed_request(db, stored)


async def start_from_signed_request(db, request_doc: Dict[str, Any]) -> bool:
    """FF-07-R002: a completed lease envelope starts the lease it was made for (founder, 31 Oct 2026). Safe to call on
    every webhook event: anything but a completed, linked lease agreement is ignored, and a lease already started,
    revoked or past its end is left as it is."""
    grant_id = request_doc.get("leasee_grant_id")
    status = request_doc.get("local_status") or request_doc.get("status")
    if not grant_id or request_doc.get("document_type") != LEASE_DOCUMENT_TYPE or status != "completed":
        return False
    row = await db[grants.COLLECTION].find_one({"id": grant_id, "grant_type": grants.GRANT_TYPE,
                                                "barn_id": request_doc.get("barn_id")}, {"_id": 0})
    if not row or row.get("grantee_user_id") != request_doc.get("subject_user_id"):
        return False
    agreement = row.get("agreement") or {}
    if agreement.get("kind") == "docusign" and agreement.get("request_id") == request_doc.get("id"):
        # Started by this agreement already: a retried event finishes what an interrupted start left undone.
        await grants.ensure_lessee_on_horse(db, row)
        return False
    if not row.get("awaiting_agreement"):
        return False
    if not await _signed_copy_verified(db, request_doc):
        return False       # FF-30-R006 F1b: started once the signed copy is verified, by the check itself
    try:
        started = await grants.mark_agreement_in_effect(
            db, grant_row=row, actor=None,
            agreement={"kind": "docusign", "request_id": request_doc.get("id"),
                       "terms_version_sent": request_doc.get("lease_terms_v2_version") or 0})
    except grants.AgreementConflict as exc:
        # A signed agreement that cannot start its lease (revoked or past its end meanwhile) is recorded, not lost.
        # Once per request: later webhook events on the same envelope add nothing.
        from core.document_workflows import DOCUMENT_REQUESTS_COLLECTION
        first = await db[DOCUMENT_REQUESTS_COLLECTION].update_one(
            {"id": request_doc.get("id"), "lease_not_started_at": {"$exists": False}},
            {"$set": {"lease_not_started_at": datetime.now(timezone.utc).isoformat()}})
        if not getattr(first, "matched_count", 0):
            return False
        from core import audit
        await audit.record(action="leasee_grant.agreement_not_started", actor_role="system",
                           barn_id=row.get("barn_id"), resource_type="horse_access_grant", resource_id=row["id"],
                           metadata={"horse_id": row.get("horse_id"), "request_id": request_doc.get("id"),
                                     "reason": str(exc)})
        return False
    if started.get("status") == grants.STATUS_ACTIVE and started.get("grantee_user_id"):
        horse = await db.horses.find_one({"id": started["horse_id"]}, {"_id": 0}) or {"id": started["horse_id"]}
        from core import hlc_notices
        try:  # the lease has started; a notice that fails is logged, never a reason for DocuSign to retry
            await hlc_notices.notify_grant(
                db, horse=horse, collection=grants.COLLECTION, user_ids=[started["grantee_user_id"]], result=started,
                event_type="leasee_grant.agreement_in_effect", category="leasee_access",
                title=f"Your lease of {horse.get('name') or 'a horse'} has started",
                summary="The signed lease agreement is in effect. Open your owner portal to see the horse.",
                resource_id=started["id"], now=datetime.now(timezone.utc))
        except Exception:  # noqa: BLE001
            log.warning("lease started but its notice failed", exc_info=True)
    return True


async def lease_start_unfinished(db, request_id: str) -> bool:
    """FF-30-R006 (CodeRabbit on #1690; lead, 24 Nov 2026): true while the lease this request's agreement put in
    effect still has its lessee missing from the horse: a start of it is between its two writes, or stopped there.
    True only where a retried start would finish it (HLC's read, 24 Nov 2026): the request and the lease are checked
    as start_from_signed_request checks them, up to its "started by this agreement already" branch, and the horse as
    leasee_grants.ensure_lessee_on_horse, which that branch calls, would act. Reads only. A guardian's copy is looked
    up through its request, as start_linked_lease does."""
    from core import guardian_envelopes
    from core.document_workflows import DOCUMENT_REQUESTS_COLLECTION
    stored = await db[DOCUMENT_REQUESTS_COLLECTION].find_one({"id": request_id}, {"_id": 0})
    if stored and stored.get(guardian_envelopes.PARENT_FIELD):
        stored = await db[DOCUMENT_REQUESTS_COLLECTION].find_one(
            {"id": stored[guardian_envelopes.PARENT_FIELD], "barn_id": stored.get("barn_id")}, {"_id": 0})
    if not stored or not stored.get("leasee_grant_id"):
        return False
    status = stored.get("local_status") or stored.get("status")
    if stored.get("document_type") != LEASE_DOCUMENT_TYPE or status != "completed":
        return False
    row = await db[grants.COLLECTION].find_one({"id": stored["leasee_grant_id"], "grant_type": grants.GRANT_TYPE,
                                                "barn_id": stored.get("barn_id")}, {"_id": 0})
    if not row or row.get("grantee_user_id") != stored.get("subject_user_id"):
        return False
    agreement = row.get("agreement") or {}
    if agreement.get("kind") != "docusign" or agreement.get("request_id") != stored.get("id"):
        return False
    return await grants.lessee_missing_from_horse(db, row)


async def linked_copy(db, grant_row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The uploaded signed copy the agreement points at, or None."""
    document_id = (grant_row.get("agreement") or {}).get("document_id")
    if not document_id:
        return None
    return await db[COLLECTION].find_one({"id": document_id, "grant_id": grant_row["id"],
                                          "status": STATUS_UPLOADED}, {"_id": 0})


def may_read(user: Dict[str, Any], horse: Dict[str, Any], grant_row: Dict[str, Any],
             copy: Optional[Dict[str, Any]], *, owner: bool) -> bool:
    """The owner, the lessee, or management of the barn that filed the signed copy while the horse is still there
    (FF-31-R006: after a horse moves, the new barn's management does not read the old barn's contract, but does read
    a copy it filed itself). A copy with no barn falls back to the grant's, then the horse's."""
    filed_in = (copy or {}).get("barn_id") or grant_row.get("barn_id") or horse.get("barn_id")
    return owner or user.get("id") == grant_row.get("grantee_user_id") or (
        grants.has_oversight(user) and resolve_barn_id(user) == horse.get("barn_id") == filed_in)


async def read_url(db, grant_row: Dict[str, Any], copy: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    row = copy if copy is not None else await linked_copy(db, grant_row)
    if not row:
        raise HTTPException(404, "No signed copy is linked to this lease")
    url = get_provider().prepare_read(key=row["storage_key"], ttl_minutes=READ_TTL_MINUTES)
    return {"copy": safe_copy(row), "url": url, "ttl_minutes": READ_TTL_MINUTES, "mime_type": row.get("mime_type")}
