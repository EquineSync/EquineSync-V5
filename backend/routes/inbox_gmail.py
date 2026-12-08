"""FF-05-R009 Gmail inbox import routes (docs/INBOX_GMAIL_IMPORT.md).

Every route except ``capabilities`` answers 404 unless ``HLC_FEATURES`` names
``inbox_gmail``. Imports become private AI sources; the existing draft review
decides what, if anything, becomes an official record.
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import uuid
from datetime import datetime, timezone
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from pymongo.errors import DuplicateKeyError

from routes.receipt_intake import receipt_source
from core import audit
from core import inbox_gmail as inbox
from core.tenancy import resolve_barn_id
from routes.ai_assistant import (
    AI_DRAFT_ALLOWED_ROLES,
    AI_SOURCE_COLLECTION,
    _filename_extension,
    _generic_source_filename,
    _hash_text,
    _source_projection,
)
from services.ai_draft_extractor import (
    AIStorageClient,
    normalize_source_type,
    private_ai_storage_key,
    validate_ai_source,
)


class StartIn(BaseModel):
    client: Literal["web", "ios"] = "web"


class CompleteIn(BaseModel):
    code: str = Field(min_length=1, max_length=2048)
    state: str = Field(min_length=16, max_length=256)


class SearchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    senders: List[str] = Field(default_factory=list, max_length=inbox.MAX_SENDERS)
    after: Optional[str] = None
    before: Optional[str] = None
    has_attachment: bool = False
    subject_contains: Optional[str] = Field(default=None, max_length=inbox.MAX_SUBJECT)


class ImportIn(BaseModel):
    request_id: str = Field(min_length=8, max_length=128)
    message_id: str = Field(min_length=1, max_length=64)
    part_id: str = Field(min_length=0, max_length=32)
    source_type: str = Field(max_length=64)


class RecurrenceIn(BaseModel):
    enabled: bool
    senders: List[str] = Field(default_factory=list, max_length=inbox.MAX_SENDERS)
    subject_contains: Optional[str] = Field(default=None, max_length=inbox.MAX_SUBJECT)
    has_attachment: bool = True


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def build_router(*, db, get_current_user, storage_client=None) -> APIRouter:
    router = APIRouter(prefix="/inbox/gmail", tags=["inbox-gmail"])
    storage = storage_client if storage_client is not None else AIStorageClient()
    indexed = {"done": False}

    async def _ready():
        cfg = inbox.require_available()
        if not indexed["done"]:
            await inbox.ensure_indexes(db)
            indexed["done"] = True
        return cfg

    def _role(user) -> None:
        if (user or {}).get("role") not in AI_DRAFT_ALLOWED_ROLES:
            raise HTTPException(403, "Gmail import is for people who can create AI drafts")

    async def _store(key, data, mime_type) -> bool:
        failed = False
        try:
            await asyncio.to_thread(storage.put_bytes, key=key, data=data, mime_type=mime_type)
        except Exception:
            failed = True
        if failed:  # raised outside the handler: the error carries no frame holding the bytes
            raise HTTPException(503, "Private AI storage did not accept the file; nothing was imported")
        return True

    async def _unstore(key) -> None:
        try:
            await asyncio.to_thread(storage.delete_key, key=key)
        except Exception:
            pass  # best effort; the object stays private and unreferenced

    async def _audit(action, user, request, resource_id, status_code=200, **metadata):
        await audit.record(action=action, user=user, request=request, resource_type="inbox_connection",
                           resource_id=resource_id, outcome="success" if status_code < 400 else "failure",
                           status_code=status_code, metadata=metadata, _db=db)

    @router.get("/capabilities")
    async def capabilities(user=Depends(get_current_user)):
        state = inbox.availability()
        conn = None
        if inbox.hlc_features.enabled(inbox.FEATURE):
            # Also when unconfigured: a connection made earlier can then still be seen and removed.
            conn = await db[inbox.CONNECTIONS].find_one({"user_id": user["id"]}, {"_id": 0})
        cfg = inbox.config() if state["available"] else None
        return {**state, "provider": "gmail", "scope": inbox.SCOPE,
                "clients": {"web": bool(cfg), "ios": bool(cfg and cfg.ios_client_id)},
                # The iOS app compares this with the URL scheme it registered (Info.plist) before signing in.
                "ios_return_scheme": (inbox.ios_redirect_uri(cfg.ios_client_id).split(":", 1)[0]
                                      if cfg and cfg.ios_client_id else None),
                "can_connect": (user or {}).get("role") in AI_DRAFT_ALLOWED_ROLES,
                "connection": inbox.connection_view(conn),
                "recurrence_job_enabled": (os.environ.get("ENABLE_INBOX_RECURRENCE") or "").lower() in ("1", "true", "yes"),
                "limits": {"max_results": inbox.MAX_RESULTS, "max_senders": inbox.MAX_SENDERS,
                           "importable_types": sorted(inbox.IMPORTABLE_MIME),
                           "candidate_days": inbox.CANDIDATE_TTL.days},
                "never": ["send mail", "change or delete mail", "import without a person choosing it",
                          "create an official record without review"]}

    @router.post("/connect/start")
    async def connect_start(request: Request, body: Optional[StartIn] = None, user=Depends(get_current_user)):
        cfg = await _ready()
        _role(user)
        client = (body or StartIn()).client
        out = await inbox.start(db, cfg, user, resolve_barn_id(user), client)
        await _audit("inbox.gmail.connect_started", user, request, None, client=client)
        return out

    @router.post("/connect/complete")
    async def connect_complete(body: CompleteIn, request: Request, user=Depends(get_current_user)):
        cfg = await _ready()
        _role(user)
        conn = await inbox.complete(db, cfg, user, body.code, body.state)
        await _audit("inbox.gmail.connected", user, request, conn["id"], scope=conn["scope"])
        return {"connection": inbox.connection_view(conn)}

    @router.get("/connection")
    async def get_connection(user=Depends(get_current_user)):
        await _ready()
        conn = await db[inbox.CONNECTIONS].find_one({"user_id": user["id"]}, {"_id": 0})
        return {"connection": inbox.connection_view(conn)}

    @router.delete("/connection")
    async def delete_connection(request: Request, user=Depends(get_current_user)):
        # Disconnecting works even if configuration was removed; revocation is then unconfirmed.
        if not inbox.hlc_features.enabled(inbox.FEATURE):
            raise HTTPException(404, "Not found")
        out = await inbox.disconnect(db, inbox.config(), user)
        if out["disconnected"]:
            await _audit("inbox.gmail.disconnected", user, request, out["connection_id"],
                         revocation_confirmed=out["revocation_confirmed"])
        return {"disconnected": out["disconnected"], "revocation_confirmed": out["revocation_confirmed"]}

    @router.post("/search")
    async def search(body: SearchIn, request: Request, user=Depends(get_current_user)):
        cfg = await _ready()
        _role(user)
        query = inbox.build_query(senders=body.senders, after=body.after, before=body.before,
                                  has_attachment=body.has_attachment, subject_contains=body.subject_contains,
                                  allow_unfiltered=True)
        results = await inbox.search(db, cfg, user, resolve_barn_id(user), query)
        await _audit("inbox.gmail.searched", user, request, None, result_count=len(results),
                     sender_filter_count=len(body.senders), has_attachment=body.has_attachment,
                     date_filtered=bool(body.after or body.before), subject_filtered=bool(body.subject_contains))
        return {"messages": results, "limit": inbox.MAX_RESULTS}

    @router.post("/import")
    async def import_part(body: ImportIn, request: Request, user=Depends(get_current_user)):
        cfg = await _ready()
        _role(user)
        inbox.require_ids(body.message_id, body.part_id)
        try:
            source_type = normalize_source_type(body.source_type)
        except ValueError:
            raise HTTPException(422, "Unsupported source type") from None
        if source_type in inbox.EXCLUDED_SOURCE_TYPES:
            raise HTTPException(403, "Use the owning preparation workspace")
        if not storage.configured():
            raise HTTPException(503, "Private AI storage is not configured")
        barn_id = resolve_barn_id(user)
        conn = await inbox.current_connection(db, user)
        key = {"user_id": user["id"], "barn_id": barn_id, "message_id": body.message_id, "part_id": body.part_id}

        async def _already():
            row = await db[inbox.IMPORTS].find_one(key, {"_id": 0})
            if row and row.get("status") == "imported":
                source = await db[AI_SOURCE_COLLECTION].find_one({"id": row["source_id"]}, {"_id": 0})
                if source and not source.get("deleted_at"):
                    return {"source": {**_source_projection(source), "receipt_review_required": receipt_source(source)}, "already_imported": True}
                # The source it named is gone: release the row so the part can be imported again.
                await db[inbox.IMPORTS].delete_one({**key, "status": "imported", "source_id": row["source_id"]})
                return None
            return row

        found = await _already()
        if isinstance(found, dict) and "already_imported" in found:
            return found
        # Claim the part: one attempt at a time; a claim left by a crashed attempt can be taken over once stale.
        owner, started = uuid.uuid4().hex, datetime.now(timezone.utc)
        claim = {"status": "importing", "owner": owner, "request_id": body.request_id,
                 "connection_id": conn["id"], "started_at": started.isoformat()}
        if found is None:
            try:
                await db[inbox.IMPORTS].insert_one({**key, "id": f"inbox_imp_{uuid.uuid4().hex}", **claim})
            except DuplicateKeyError:
                raise HTTPException(409, "This part is being imported; reload in a moment") from None
        else:
            stale = (started - inbox.IMPORT_STALE).isoformat()
            taken = await db[inbox.IMPORTS].update_one(
                {**key, "status": "importing", "started_at": {"$lt": stale}}, {"$set": claim})
            if not taken.modified_count:
                raise HTTPException(409, "This part is being imported; reload in a moment")
        source_id, stored, storage_key = None, False, None
        try:
            summary, meta, data = await inbox.fetch_part(db, cfg, conn, body.message_id, body.part_id)
            try:
                mime_type = validate_ai_source(source_type=source_type, mime_type=meta["mime_type"], byte_size=len(data))
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from None
            filename = meta["filename"] or "email-body.txt"
            source_id = f"ai_src_{uuid.uuid4()}"
            storage_key = private_ai_storage_key(barn_id=barn_id, source_id=source_id, filename=filename)
            stored = await _store(storage_key, data, mime_type)
            now, digest = _now(), hashlib.sha256(data).hexdigest()
            source = {"id": source_id, "barn_id": barn_id, "user_id": user["id"], "source_type": source_type,
                      "filename": _generic_source_filename(filename, mime_type=mime_type), "filename_present": True,
                      "filename_sha256": _hash_text(filename),
                      "filename_extension": _filename_extension(filename, mime_type=mime_type),
                      "mime_type": mime_type, "byte_size": len(data), "confirmed_byte_size": len(data),
                      "sha256": digest, "storage_key": storage_key, "status": "uploaded",
                      "prompt_hint_present": False, "prompt_hint_sha256": None, "prompt_hint_length": 0,
                      "origin": {"kind": "gmail", "connection_id": conn["id"], "message_id": body.message_id,
                                 "part_id": body.part_id},
                      "created_at": now, "updated_at": now, "uploaded_at": now}
            await db[AI_SOURCE_COLLECTION].insert_one(source)
            done = await db[inbox.IMPORTS].update_one({**key, "owner": owner, "status": "importing"}, {"$set": {
                "status": "imported", "source_id": source_id, "sha256": digest, "byte_size": len(data),
                "mime_type": mime_type, "kind": meta["kind"], "sender": summary.get("sender"),
                "message_date": summary.get("date"), "filename_sha256": _hash_text(filename), "imported_at": now}})
            if not done.modified_count:  # another attempt took the claim over meanwhile; keep only one source
                raise HTTPException(409, "This part was imported by another attempt; reload")
        except BaseException:
            if source_id:
                await db[AI_SOURCE_COLLECTION].delete_one({"id": source_id, "status": "uploaded"})
                if stored:
                    await _unstore(storage_key)
            await db[inbox.IMPORTS].delete_one({**key, "owner": owner, "status": "importing"})
            raise
        await db[inbox.CANDIDATES].update_many(
            {"user_id": user["id"], "barn_id": barn_id, "message_id": body.message_id},
            {"$set": {"status": "imported"}})
        await _audit("inbox.gmail.imported", user, request, conn["id"], source_id=source_id,
                     source_type=source_type, mime_type=mime_type, byte_size=len(data), part_kind=meta["kind"])
        return {"source": {**_source_projection(source), "receipt_review_required": receipt_source(source)}, "already_imported": False}

    @router.get("/imports/{source_id}/original")
    async def open_imported_original(source_id: str, user=Depends(get_current_user)):
        """FF-40-R002: the importer opens the exact PDF an import kept (core.inbox_gmail.imported_original). The API
        serves the bytes itself and hands out no signed storage link, so its checks hold for every read."""
        from core.ai_original_sources import PRIVATE_HEADERS
        if not inbox.hlc_features.enabled(inbox.FEATURE):
            raise HTTPException(404, "Not found")
        try:
            data = await inbox.imported_original(db, storage, user, source_id)
        except HTTPException as exc:   # the authority check's own refusals are private too
            exc.headers = {**(exc.headers or {}), **PRIVATE_HEADERS}
            raise
        return Response(data, media_type="application/pdf", headers={
            **PRIVATE_HEADERS, "X-Content-Type-Options": "nosniff",
            "Content-Disposition": 'attachment; filename="imported.pdf"'})

    @router.put("/recurrence")
    async def set_recurrence(body: RecurrenceIn, request: Request, user=Depends(get_current_user)):
        await _ready()
        _role(user)
        conn = await inbox.current_connection(db, user, active=body.enabled)
        if body.enabled:
            filters = inbox.recurrence_filters(body.senders, body.subject_contains, body.has_attachment)
            update = {"recurrence.enabled": True, "recurrence.state": "on", "recurrence.paused_reason": None,
                      "recurrence.barn_id": resolve_barn_id(user), "recurrence.filters": filters,
                      "recurrence.consecutive_failures": 0,
                      "recurrence.opted_in_at": _now()}
        else:
            update = {"recurrence.enabled": False, "recurrence.state": "off", "recurrence.paused_reason": None}
        await db[inbox.CONNECTIONS].update_one({"id": conn["id"]}, {"$set": {**update, "updated_at": _now()}})
        await _audit("inbox.gmail.recurrence_" + ("on" if body.enabled else "off"), user, request, conn["id"],
                     sender_filter_count=len(body.senders))
        conn = await db[inbox.CONNECTIONS].find_one({"id": conn["id"]}, {"_id": 0})
        return {"connection": inbox.connection_view(conn)}

    @router.get("/candidates")
    async def candidates(user=Depends(get_current_user)):
        await _ready()
        rows = await db[inbox.CANDIDATES].find(
            {"user_id": user["id"], "barn_id": resolve_barn_id(user), "status": "pending",
             "expires_at": {"$gt": _now()}},
            {"_id": 0, "user_id": 0, "connection_id": 0, "expires_at_dt": 0}).sort("found_at", -1).to_list(200)
        return {"candidates": rows}

    @router.post("/candidates/{candidate_id}/dismiss")
    async def dismiss(candidate_id: str, user=Depends(get_current_user)):
        await _ready()
        result = await db[inbox.CANDIDATES].update_one(
            {"id": candidate_id, "user_id": user["id"], "status": "pending"},
            {"$set": {"status": "dismissed", "dismissed_at": _now()}})
        if not result.matched_count:
            raise HTTPException(404, "Candidate not found")
        return {"dismissed": True}

    return router
