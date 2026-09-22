"""core/horse_documents.py — owner horse documents (D-V11, FD-2026-09-20-12; G1 A9).

Externally issued certificates a horse carries through its life: Coggins or
EIA results, certificates of veterinary inspection (CVIs) and vaccination
certificates. They are the horse owner's documents, uploaded by the owner or
by a provider on the owner's behalf into the horse's documents from Gate A,
and shared routinely for transport, boarding or training enrolment and
competition entry. They sit outside the Premium gate. Laboratory reports,
imaging and other clinical results are not this class: they stay behind
Gate B as part of the veterinary record, and a request to file one here is
refused by kind.

Storage is the provider-document plumbing (storage.py presigned PUT and
signed reads; the intent-and-confirm pattern of core/provider_documents.py)
with its own collection, document class, access rules and audit. Storage
does not mean EquineSync issued, validated or certified the contents; the
row records provenance (who uploaded, in which role) and the certificate's
own dates as entered.

Access:
  read      the horse's owner; the facility's staff with ``health:read`` on a
            horse in their barn; a provider holding an active grant on the
            horse. Guardians and other providers do not see them.
  upload    the owner, or a granted provider on the owner's behalf.
  confirm   the uploader.
  archive   the owner only. Retention removes the object first and the row
            thirty days later (core/retention.py).
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException

from core.leasee_grants import is_owner_of
from core.permissions import has_capability
from core.provider_access import is_provider_user, require_provider_horse_access
from core.tenancy import resolve_barn_id
from storage import UploadIntent, build_key, get_provider, validate_upload

COLLECTION = "horse_documents"
STORAGE_KIND = "document"  # pdf, jpeg, png up to 20 MB (storage.ALLOWED_MIME / MAX_BYTES)
HEALTH_READ = "health:read"

DOCUMENT_KINDS = ("coggins_eia", "cvi", "vaccination_certificate")
KIND_LABELS = {
    "coggins_eia": "Coggins / EIA result",
    "cvi": "Certificate of veterinary inspection",
    "vaccination_certificate": "Vaccination certificate",
}
# Named in D-V11 as Gate B material; refused here so they are never filed as a certificate.
GATE_B_KINDS = ("lab_result", "imaging", "clinical_result", "vet_report", "treatment_plan")

STATUS_PENDING = "upload_pending"
STATUS_UPLOADED = "uploaded"
READ_TTL_MINUTES = 15
UPLOAD_TTL_MINUTES = 15

VIEWER_OWNER, VIEWER_FACILITY, VIEWER_PROVIDER = "owner", "facility", "provider"

SAFE_FIELDS = (
    "id", "horse_id", "horse_name", "barn_id", "owner_user_id", "kind", "kind_label", "title", "filename",
    "mime_type", "byte_size", "status", "sha256", "issued_at", "expires_at", "issuer",
    "uploaded_by_user_id", "uploaded_by_role", "uploaded_by_name", "created_at", "uploaded_at", "archived_at",
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _coll(db):
    return getattr(db, COLLECTION)


def new_id() -> str:
    return f"hdoc_{uuid.uuid4().hex[:24]}"


def safe_document(row: Dict[str, Any]) -> Dict[str, Any]:
    """Every response uses this projection: never the storage key or URLs."""
    out = {field: row.get(field) for field in SAFE_FIELDS}
    out["kind_label"] = KIND_LABELS.get(row.get("kind"), row.get("kind"))
    return out


def _clean_filename(filename: str) -> str:
    name = (filename or "").strip().replace("\\", "/").split("/")[-1]
    if not name:
        raise HTTPException(422, "filename is required")
    return name[:120]


def _clean_date(value: Optional[str], field: str) -> Optional[str]:
    if value is None or value == "":
        return None
    try:
        datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(422, f"{field} must be an ISO date")
    return str(value)[:32]


async def resolve_horse_for_reader(db, user: Dict[str, Any], horse_id: str) -> Tuple[Dict[str, Any], str]:
    """The horse and the viewer class, or 404. A provider's access is grant-scoped."""
    if is_provider_user(user):
        horse = await require_provider_horse_access(db, user, horse_id)
        return horse, VIEWER_PROVIDER
    horse = await db.horses.find_one({"id": horse_id}, {"_id": 0})
    if not horse:
        raise HTTPException(404, "Horse not found")
    if is_owner_of(user, horse):
        return horse, VIEWER_OWNER
    if horse.get("barn_id") == resolve_barn_id(user) and has_capability(user, HEALTH_READ):
        return horse, VIEWER_FACILITY
    raise HTTPException(404, "Horse not found")


def require_uploader(viewer: str) -> None:
    if viewer not in (VIEWER_OWNER, VIEWER_PROVIDER):
        raise HTTPException(403, "Only the horse's owner, or a provider on the owner's behalf, can add a horse document.")


async def create_upload_intent(
    db, user: Dict[str, Any], horse: Dict[str, Any], viewer: str, *, kind: str, filename: str, mime_type: str,
    byte_size: int, title: Optional[str] = None, issued_at: Optional[str] = None, expires_at: Optional[str] = None,
    issuer: Optional[str] = None,
) -> Dict[str, Any]:
    require_uploader(viewer)
    if kind in GATE_B_KINDS:
        raise HTTPException(422, "Laboratory reports, imaging and clinical results are part of the veterinary record, not a horse document.")
    if kind not in DOCUMENT_KINDS:
        raise HTTPException(422, f"kind must be one of: {', '.join(DOCUMENT_KINDS)}")
    filename = _clean_filename(filename)
    validate_upload(STORAGE_KIND, mime_type, byte_size)
    barn_id = horse.get("barn_id") or resolve_barn_id(user)
    key = build_key("default", STORAGE_KIND, f"horse-documents/{horse['id']}", filename, barn_id=barn_id)
    intent: UploadIntent = get_provider().prepare_upload(
        key=key, mime=mime_type, byte_size=byte_size, ttl_minutes=UPLOAD_TTL_MINUTES,
    )
    now = _now_iso()
    row = {
        "id": new_id(),
        "barn_id": barn_id,
        "horse_id": horse["id"],
        "horse_name": horse.get("name"),
        "owner_user_id": horse.get("owner_id"),
        "kind": kind,
        "title": (title or "").strip()[:160] or KIND_LABELS[kind],
        "filename": filename,
        "mime_type": mime_type,
        "byte_size": int(byte_size),
        "issued_at": _clean_date(issued_at, "issued_at"),
        "expires_at": _clean_date(expires_at, "expires_at"),
        "issuer": (issuer or "").strip()[:160] or None,
        "uploaded_by_user_id": user.get("id"),
        "uploaded_by_role": viewer,
        "uploaded_by_name": user.get("full_name") or user.get("email"),
        "storage_key": intent.storage_key,
        "storage_provider": get_provider().name(),
        "status": STATUS_PENDING,
        "sha256": None,
        "created_at": now,
        "uploaded_at": None,
    }
    await _coll(db).insert_one(dict(row))
    return {
        "document": safe_document(row),
        "upload": {
            "upload_url": intent.upload_url,
            "upload_method": intent.upload_method,
            "expires_at": intent.expires_at,
            "mime_type": mime_type,
        },
    }


async def _document_on_horse(db, horse: Dict[str, Any], document_id: str) -> Dict[str, Any]:
    row = await _coll(db).find_one({"id": document_id, "horse_id": horse.get("id")}, {"_id": 0})
    if not row or row.get("archived_at"):
        raise HTTPException(404, "Document not found")
    return row


async def confirm_upload(db, user: Dict[str, Any], horse: Dict[str, Any], document_id: str, *,
                         sha256: Optional[str] = None, byte_size: Optional[int] = None) -> Dict[str, Any]:
    row = await _document_on_horse(db, horse, document_id)
    if row.get("uploaded_by_user_id") != user.get("id"):
        raise HTTPException(403, "Only the uploader can confirm this document.")
    if row.get("status") == STATUS_UPLOADED:
        return safe_document(row)
    if byte_size is not None and int(byte_size) != int(row.get("byte_size") or 0):
        raise HTTPException(409, "Uploaded size does not match the intent")
    update = {"status": STATUS_UPLOADED, "uploaded_at": _now_iso()}
    if sha256:
        update["sha256"] = sha256.strip().lower()
    await _coll(db).update_one({"id": document_id}, {"$set": update})
    row.update(update)
    return safe_document(row)


async def archive_document(db, user: Dict[str, Any], horse: Dict[str, Any], viewer: str, document_id: str) -> Dict[str, Any]:
    if viewer != VIEWER_OWNER:
        raise HTTPException(403, "Only the horse's owner can remove a horse document.")
    row = await _document_on_horse(db, horse, document_id)
    stamp = _now_iso()
    await _coll(db).update_one({"id": document_id}, {"$set": {"archived_at": stamp, "archived_by": user.get("id")}})
    row["archived_at"] = stamp
    return safe_document(row)


async def list_for_horse(db, horse: Dict[str, Any], *, include_pending_for: Optional[str] = None) -> List[Dict[str, Any]]:
    """Uploaded, unarchived documents on one horse, newest first; the caller's
    own pending intents are included so an interrupted upload is visible."""
    query: Dict[str, Any] = {"horse_id": horse.get("id"), "archived_at": {"$exists": False}}
    if include_pending_for:
        query["$or"] = [{"status": STATUS_UPLOADED}, {"uploaded_by_user_id": include_pending_for}]
    else:
        query["status"] = STATUS_UPLOADED
    rows = await _coll(db).find(query, {"_id": 0}).sort("created_at", -1).to_list(500)
    return [safe_document(r) for r in rows]


def read_url(row: Dict[str, Any]) -> Dict[str, Any]:
    if row.get("status") != STATUS_UPLOADED:
        raise HTTPException(409, "Document upload has not been confirmed")
    url = get_provider().prepare_read(key=row["storage_key"], ttl_minutes=READ_TTL_MINUTES)
    return {"document": safe_document(row), "url": url, "ttl_minutes": READ_TTL_MINUTES, "mime_type": row.get("mime_type")}


async def document_for_read(db, horse: Dict[str, Any], document_id: str) -> Dict[str, Any]:
    return await _document_on_horse(db, horse, document_id)


async def ensure_horse_document_indexes(db) -> None:
    await _coll(db).create_index([("horse_id", 1), ("status", 1), ("created_at", -1)])
    await _coll(db).create_index([("owner_user_id", 1), ("created_at", -1)])
    await _coll(db).create_index([("archived_at", 1)])
    await _coll(db).create_index([("expires_at", 1)])
