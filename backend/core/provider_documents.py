"""core/provider_documents.py — Service Provider Premium document uploads.

The founder approved provider document uploads for Premium "where storage
and access controls are verified" (8 Sep 2026). This module is the surface,
built behind the ``document_uploads`` capability gate:

* a provider mints an **upload intent** for a document on a horse they hold
  a grant for; the storage provider (Cloudflare R2 in production, through
  ``storage.get_provider()``) returns a short-lived PUT URL and the row is
  recorded as ``upload_pending`` with the storage key;
* the provider **confirms** the upload, which marks the row ``uploaded``;
* reads are **short-lived signed URLs** minted per request through
  ``prepare_read``; a document never has a durable public link and the
  storage key never leaves the server;
* the provider sees and archives their own documents; the facility's staff
  see the uploaded documents on a horse in their barn through the same
  ``health:read`` capability that guards the horse's care records. Owners,
  guardians, and other providers do not see them. No signer grants.

Access controls are pinned by tests. Storage is verified only by a real
upload and read against R2 on Gate D, which is why ``document_uploads``
stays outside ``VERIFIED_CAPABILITIES`` (refused for every plan) until the
founder records that proof; flipping it is one line in
core/provider_entitlements.py.

An archived document carries ``archived_at`` and a ``storage_key``, so the
retention job (core/retention.py, ``provider_documents`` in its soft-delete
list) removes the object first and the row thirty days later.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from core.provider_access import provider_grants, require_provider_horse_access
from storage import UploadIntent, build_key, get_provider, validate_upload

CAPABILITY = "document_uploads"
COLLECTION = "provider_documents"
STORAGE_KIND = "document"  # storage.ALLOWED_MIME / MAX_BYTES: pdf, jpeg, png up to 20 MB

DOCUMENT_KINDS = ("vet_report", "farrier_report", "lab_result", "treatment_plan", "invoice_attachment", "other")

STATUS_PENDING = "upload_pending"
STATUS_UPLOADED = "uploaded"

READ_TTL_MINUTES = 15
UPLOAD_TTL_MINUTES = 15

SAFE_FIELDS = ("id", "horse_id", "horse_name", "barn_id", "provider_user_id", "provider_name", "kind", "title",
               "filename", "mime_type", "byte_size", "status", "sha256", "created_at", "uploaded_at",
               "archived_at")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _coll(db):
    return getattr(db, COLLECTION)


def new_id() -> str:
    return f"pdoc_{uuid.uuid4().hex[:24]}"


def safe_document(row: Dict[str, Any]) -> Dict[str, Any]:
    """The projection every response uses: never the storage key or URLs."""
    return {field: row.get(field) for field in SAFE_FIELDS}


def _clean_filename(filename: str) -> str:
    name = (filename or "").strip().replace("\\", "/").split("/")[-1]
    if not name:
        raise HTTPException(422, "filename is required")
    return name[:120]


async def create_upload_intent(
    db, user: Dict[str, Any], *, horse_id: str, kind: str, filename: str, mime_type: str, byte_size: int,
    title: Optional[str] = None,
) -> Dict[str, Any]:
    """Validate, check the grant, mint the storage intent, record the row.
    Returns ``{"document": safe row, "upload": intent fields}``."""
    if kind not in DOCUMENT_KINDS:
        raise HTTPException(422, f"kind must be one of: {', '.join(DOCUMENT_KINDS)}")
    filename = _clean_filename(filename)
    validate_upload(STORAGE_KIND, mime_type, byte_size)
    horse = await require_provider_horse_access(db, user, horse_id)
    barn_id = horse.get("barn_id") or user.get("barn_id") or "primary"
    key = build_key("default", STORAGE_KIND, f"provider-{user.get('id')}/{horse_id}", filename, barn_id=barn_id)
    intent: UploadIntent = get_provider().prepare_upload(
        key=key, mime=mime_type, byte_size=byte_size, ttl_minutes=UPLOAD_TTL_MINUTES,
    )
    now = _now_iso()
    row = {
        "id": new_id(),
        "barn_id": barn_id,
        "horse_id": horse_id,
        "horse_name": horse.get("name"),
        "provider_user_id": user.get("id"),
        "provider_name": user.get("full_name") or user.get("email"),
        "kind": kind,
        "title": (title or "").strip()[:160] or filename,
        "filename": filename,
        "mime_type": mime_type,
        "byte_size": int(byte_size),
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


async def _own_document(db, user: Dict[str, Any], document_id: str) -> Dict[str, Any]:
    row = await _coll(db).find_one({"id": document_id, "provider_user_id": user.get("id")}, {"_id": 0})
    if not row or row.get("archived_at"):
        raise HTTPException(404, "Document not found")
    return row


async def confirm_upload(db, user: Dict[str, Any], document_id: str, *, sha256: Optional[str] = None,
                         byte_size: Optional[int] = None) -> Dict[str, Any]:
    row = await _own_document(db, user, document_id)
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


async def archive_document(db, user: Dict[str, Any], document_id: str) -> Dict[str, Any]:
    row = await _own_document(db, user, document_id)
    stamp = _now_iso()
    await _coll(db).update_one(
        {"id": document_id}, {"$set": {"archived_at": stamp, "archived_by": user.get("id")}},
    )
    row["archived_at"] = stamp
    return safe_document(row)


async def list_for_provider(db, user: Dict[str, Any], *, horse_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """The provider's own documents, restricted to horses they still hold a
    grant for: a revoked grant hides the documents from the provider too."""
    grants = await provider_grants(db, user)
    granted = {g.get("horse_id") for g in grants if g.get("horse_id")}
    query: Dict[str, Any] = {"provider_user_id": user.get("id"), "archived_at": {"$exists": False}}
    if horse_id:
        query["horse_id"] = horse_id
    rows = await _coll(db).find(query, {"_id": 0}).sort("created_at", -1).to_list(500)
    return [safe_document(r) for r in rows if r.get("horse_id") in granted]


async def list_for_horse(db, horse: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Uploaded, unarchived provider documents on one horse, for the facility."""
    rows = await _coll(db).find(
        {"horse_id": horse.get("id"), "barn_id": horse.get("barn_id"), "status": STATUS_UPLOADED,
         "archived_at": {"$exists": False}},
        {"_id": 0},
    ).sort("created_at", -1).to_list(500)
    return [safe_document(r) for r in rows]


def read_url(row: Dict[str, Any]) -> Dict[str, Any]:
    if row.get("status") != STATUS_UPLOADED:
        raise HTTPException(409, "Document upload has not been confirmed")
    url = get_provider().prepare_read(key=row["storage_key"], ttl_minutes=READ_TTL_MINUTES)
    return {"document": safe_document(row), "url": url, "ttl_minutes": READ_TTL_MINUTES,
            "mime_type": row.get("mime_type")}


async def facility_document(db, user: Dict[str, Any], horse: Dict[str, Any], document_id: str) -> Dict[str, Any]:
    row = await _coll(db).find_one(
        {"id": document_id, "horse_id": horse.get("id"), "barn_id": horse.get("barn_id")}, {"_id": 0},
    )
    if not row or row.get("archived_at"):
        raise HTTPException(404, "Document not found")
    return row


async def ensure_provider_document_indexes(db) -> None:
    await _coll(db).create_index([("provider_user_id", 1), ("created_at", -1)])
    await _coll(db).create_index([("horse_id", 1), ("barn_id", 1), ("status", 1)])
    await _coll(db).create_index([("archived_at", 1)])
