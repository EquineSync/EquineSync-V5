"""Private review of retained Gmail receipts against the importer's own uploaded PDFs."""
import hashlib
import json

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from core import ai_lanes, hlc_features, inbox_gmail as inbox
from core.ai_original_sources import PRIVATE_HEADERS
from core.ai_workflows import current_actor


def receipt_source(row):
    return ((row.get("origin") or {}).get("kind") == "gmail" and row.get("mime_type") == "application/pdf"
            and row.get("source_type") in {"invoice", "service_invoice"})


def unavailable(status=409):
    raise HTTPException(status, {"code": "receipt_review_required", "message": "This receipt review is unavailable. Open it again."}, headers=PRIVATE_HEADERS)


def receipt_budget_refusal(exc):
    # Preserve the particular daily limit and the standard budget guidance.
    raise HTTPException(exc.status_code, {**exc.detail, "code": "receipt_budget_exhausted"}, headers=PRIVATE_HEADERS) from exc


class Choice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    barn_id: str = Field(max_length=128)
    destination_id: str = Field(max_length=80)
    candidate_type: str = Field(max_length=64)
    manual_source_id: str | None = Field(default=None, max_length=80)
    version: str = Field(pattern=r"^[a-f0-9]{64}$")


def build_router(*, db, get_current_user, storage, configured, load_usage):
    router = APIRouter(prefix="/ai/receipt-intake", tags=["receipt-intake"])

    async def review(actor, source_id, manual_id):
        if not hlc_features.enabled(inbox.FEATURE):
            unavailable(404)
        user = await current_actor(db, actor)
        scope = {"barn_id": user["barn_id"], "user_id": user["id"], "status": "uploaded",
                 "mime_type": "application/pdf", "deleted_at": None, "discarded_at": None}
        sources = db[inbox.SOURCES]
        mail = await sources.find_one({**scope, "id": source_id}, {"_id": 0})
        if not mail or not receipt_source(mail) or not inbox._retained_pdf(mail):
            unavailable(404)
        manual_query = {**scope, "origin": {"$exists": False}, "source_type": {"$in": ["invoice", "service_invoice"]}}
        lookup = {"id": manual_id} if manual_id else {"sha256": mail["sha256"], "byte_size": mail["byte_size"]}
        manual = await sources.find_one({**manual_query, **lookup}, {"_id": 0}, sort=[("id", 1)])
        if manual_id and not manual:
            unavailable(404)
        refs = []
        gmail_bytes = None
        for kind, row in [("gmail", mail), ("manual", manual)]:
            if row is None:
                continue
            size = row.get("byte_size")
            if not isinstance(size, int) or not 0 < size <= inbox.MAX_PART_BYTES or not row.get("sha256"):
                unavailable()
            data = await inbox._stored_copy(storage, row)
            if data is None:
                unavailable()
            if kind == "gmail":
                gmail_bytes = data
            refs.append({"origin": kind, "id": row["id"], "sha256": row["sha256"]})
        from routes.ai_assistant import _check_ai_budget_capacity, _estimate_ai_usage
        usage = await load_usage(user)
        try:
            _check_ai_budget_capacity(usage=usage, estimate=_estimate_ai_usage(source_text=None, source_doc=mail), config=usage)
        except HTTPException as exc:
            if exc.status_code == 429 and isinstance(exc.detail, dict) and exc.detail.get("code") == "ai_budget_exhausted":
                receipt_budget_refusal(exc)
            raise
        lanes = await ai_lanes.availability(db, user, provider_configured=configured(), model=None,
                                            usage=usage)
        dest = next((lane for lane in lanes["lanes"] if lane["id"] == "draft_extraction"
                     and mail["source_type"] in lane["source_types"] and lane["state"] == "available"), None)
        if not dest:
            unavailable()
        barn = await db.barns.find_one({"id": user["barn_id"]}, {"name": 1})
        for row in (mail, manual):
            if row and await sources.find_one({**scope, "id": row["id"]}, {"_id": 0}) != row:
                unavailable()
        current = await current_actor(db, actor)
        if any(current[k] != user[k] for k in ("id", "barn_id", "role")) or not hlc_features.enabled(inbox.FEATURE):
            unavailable()
        barn_name = (barn or {}).get("name") or current["barn_id"]
        version = hashlib.sha256(json.dumps([refs, current["role"], barn_name], sort_keys=True).encode()).hexdigest()
        choice = {"barn_id": current["barn_id"], "candidate_type": mail["source_type"], "destination_id": dest["id"],
                  "manual_source_id": manual["id"] if manual else None, "version": version}
        comparison = "no_match" if not manual else ("exact_bytes" if manual["sha256"] == mail["sha256"] else "different_bytes")
        # FF-40-R002 (Q5 a): the email's date as its import recorded it (routes/inbox_gmail.py), shown on the review beside
        # the kept PDF. A read of this person's own import row in this barn; it is not part of the choice confirmed.
        imported = await db[inbox.IMPORTS].find_one(
            {"source_id": mail["id"], "user_id": current["id"], "barn_id": current["barn_id"], "status": "imported"},
            {"_id": 0, "message_date": 1})
        message_date = (imported or {}).get("message_date")
        return mail, current, gmail_bytes, {"sources": refs, "comparison": comparison, "barn_name": barn_name, "choice": choice,
                                            "message_date": message_date if isinstance(message_date, str) else None}

    @router.get("/{source_id}")
    async def propose(source_id: str, response: Response, manual_source_id: str | None = None, user=Depends(get_current_user)):
        response.headers.update(PRIVATE_HEADERS)
        _, _, _, proposal = await review(user, source_id, manual_source_id)
        return proposal

    @router.post("/{source_id}/confirm")
    async def confirm(source_id: str, body: Choice, response: Response, user=Depends(get_current_user)):
        response.headers.update(PRIVATE_HEADERS)
        source, proposed_actor, _, proposal = await review(user, source_id, body.manual_source_id)
        if body.model_dump() != proposal["choice"]:
            unavailable()
        actor = await current_actor(db, user)
        # Bind the confirmation to precisely the choice, current authority and retained bytes.
        if any(actor[k] != proposed_actor[k] for k in ("id", "barn_id", "role")):
            unavailable()
        result = {**proposal["choice"], "source_id": source_id, "sha256": source["sha256"], "role": actor["role"]}
        write = await db[inbox.SOURCES].update_one({**source, "deleted_at": None, "discarded_at": None,
                                                    "receipt_review": source.get("receipt_review")},
                                                   {"$set": {"receipt_review": result}})
        if not write.matched_count:
            unavailable()
        return result

    async def require_confirmed(actor, source, review_version):
        prior = source.get("receipt_review") or {}
        if not review_version or prior.get("version") != review_version:
            unavailable()
        try:
            retained, current, data, proposal = await review(actor, source["id"], prior.get("manual_source_id"))
        except HTTPException as exc:
            if exc.status_code == 429:
                raise
            unavailable(exc.status_code)
        expected = {**proposal["choice"], "source_id": retained["id"], "sha256": retained["sha256"], "role": current["role"]}
        if prior != expected or retained.get("receipt_review") != expected:
            unavailable()

        return data

    return router, require_confirmed
