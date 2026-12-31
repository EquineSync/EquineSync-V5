"""Message draft to the trainer or barn, from the owner's own words (FF-38-R011, Owner package O2).

Behind ``AI_FEATURES=assistant_owner_message``; generation also needs the AI provider.

Founder B20 (27 Oct 2026, docs/AI_ASSISTANT_PACKAGES.md): the owner says what they want to
ask or tell, and gets a draft of the message in their own voice in the compose box.

* Who: a horse owner with paid coverage. Coverage is O1's rule unchanged (core/ai_horse_week
  .paid_coverage, B26 to B26e): founder decision "O2 coverage = O1" (31 Oct 2026 13:40Z).
  A horse is optional; when given it must be one they own (O1's owner rule).
* What the model sees: the owner's words and, if chosen, the horse's name. The owner is not
  barn staff, so names of riders in the barn not known to be adults become "the rider"
  before anything is sent or stored (core/ai_minor_names, as O1).
* What comes back: a subject and a message body, nothing else.
* Never drafted: recipients, visibility or care recipients; a promise of payment or
  consent on the owner's behalf. Nothing is sent: the owner edits the compose box and
  sends with the existing button (core/provider_messaging.compose_message, with its minor
  and guardian gates).
"""
from __future__ import annotations

import hashlib
import json

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from core.ai_workflows import current_actor
from core.tenancy import resolve_barn_id

FEATURE = "assistant_owner_message"
SCHEMA = "owner-message:v1"
SOURCE_TYPE = "owner_message"
OUTPUT = "owner_message_draft"
CONTEXT_KEY = "owner_message_context"
PRIVATE = {"Cache-Control": "private, no-store", "Vary": "Authorization, X-Active-Barn"}
ROLES = frozenset({"horse_owner"})
FIELDS = {"subject": 150, "body": 4000}
NEVER_DRAFTED = ("recipients", "selected_recipient_ids", "visibility", "horse_id")
SENT_MAX = 12000  # the redacted words, after "the rider" replaces names (it can lengthen them)
BOUNDARY = {"sent": False, "recipients_drafted": False}


def enabled() -> bool:
    from core import ai_features
    return ai_features.enabled(FEATURE)


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode()).hexdigest()


def fail(message, status=409):
    raise HTTPException(status, {"code": "owner_message_draft_unavailable", "message": message}, headers=PRIVATE)


class Prepare(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(min_length=8, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")
    horse_id: str | None = Field(default=None, min_length=1, max_length=128)
    words: str = Field(min_length=3, max_length=6000)
    dictated: bool = False  # provenance only: the words came from on-device dictation


async def current_message_actor(db, user, horse_id):
    if not enabled():
        fail("Message drafts are not available.", 404)
    from core.ai_horse_week import _owned, paid_coverage
    from core.barn_scope import role_of
    actor = await current_actor(db, user)
    if role_of(actor) not in ROLES:
        fail("Message drafts are for horse owners.", 403)
    if not await paid_coverage(db, actor):
        fail("Message drafts come with a paid owner plan, or a paid barn or trainer plan.", 403)
    if horse_id is not None and not await db.horses.find_one(_owned(actor, horse_id), {"_id": 0, "id": 1}):
        fail("Horse not found.", 404)
    return actor


def _private_projection(job: dict) -> dict:
    return {k: v for k, v in job.items() if k not in ("draft_result", "raw_result")}


class Drafts:
    def __init__(self, db, create_job=None):
        self.db, self.create_job = db, create_job

    async def _prior(self, actor, request_id):
        identity = "ai_create_" + hashlib.sha256(json.dumps([resolve_barn_id(actor), actor["id"], request_id], separators=(",", ":")).encode()).hexdigest()
        return await self.db.ai_draft_jobs.find_one({"_id": identity, "user_id": actor["id"], "barn_id": resolve_barn_id(actor)}, {"_id": 0})

    async def prepare(self, user, body: Prepare, request):
        from core.ai_minor_names import barn_minor_names, horse_name_sent, redactor
        from routes.ai_assistant import DraftJobCreateIn
        actor = await current_message_actor(self.db, user, body.horse_id)
        clean = redactor(await barn_minor_names(self.db, actor))
        # Redacted in full, never cut (no limit); the size check below decides what is too long.
        words = clean(body.words, None)
        if len(words) > SENT_MAX:
            fail("These words are too long to draft from. Shorten them.", 422)
        # Only the redacted words are hashed and stored, so no young rider's name can be recovered from the job.
        prior = await self._prior(actor, body.request_id)
        if prior is not None:
            ctx = prior.get(CONTEXT_KEY) or {}
            if prior.get("source_type") != SOURCE_TYPE or ctx.get("horse_id") != body.horse_id or ctx.get("words_sha256") != digest(words):
                fail("That request id belongs to a different draft.")
            return await self.read(user, prior["id"])
        barn_id = resolve_barn_id(actor)
        horse = await self.db.horses.find_one({"id": body.horse_id, "barn_id": barn_id}, {"_id": 0, "name": 1, "barn_name": 1}) \
            if body.horse_id else None
        original = {"schema": SCHEMA, "horse": horse_name_sent(horse.get("barn_name") or horse.get("name"), clean, 120) if horse else None,
                    "words": words, "words_author": "The horse's owner; unverified" + (" (on-device dictation)" if body.dictated else "")}
        metadata = {"request_id": body.request_id, "horse_id": body.horse_id, "words_sha256": digest(words),
                    "dictated": body.dictated, "schema": SCHEMA}
        await self.create_job(DraftJobCreateIn(
            idempotency_key=body.request_id, source_type=SOURCE_TYPE, requested_output=OUTPUT,
            source_text=json.dumps(original, sort_keys=True, ensure_ascii=False),
            prompt=("Draft a short, polite message from the horse's owner to their trainer or barn, in the owner's own voice, "
                    "saying only what their words say: a subject line and the message. Do not add facts, requests or "
                    "commitments of your own. Never promise payment, agree to a charge, or give consent on the owner's "
                    "behalf; if their words do, keep that as their question rather than a commitment. Do not choose who it "
                    "goes to.")),
            request, actor, owner_message_context=metadata)
        job = await self._prior(actor, body.request_id)
        if not job:
            fail("The draft receipt is unavailable. Keep this request; do not submit again.", 404)
        return await self.read(user, job["id"])

    async def read(self, user, job_id):
        from routes.ai_assistant import _job_projection
        actor = await current_actor(self.db, user)
        job = await self.db.ai_draft_jobs.find_one({"id": job_id, "user_id": actor["id"], "barn_id": resolve_barn_id(actor),
                                                    "source_type": SOURCE_TYPE}, {"_id": 0})
        if not job or job.get("deleted_at"):
            fail("Draft not found.", 404)
        ctx = job.get(CONTEXT_KEY) or {}
        await current_message_actor(self.db, user, ctx.get("horse_id"))
        raw = (job.get("draft_result") or {}).get(SOURCE_TYPE)
        raw = raw if isinstance(raw, dict) else {}
        draft = None
        if job.get("status") in {"draft_ready", "draft_needs_manual_review"}:
            draft = {"horse_id": ctx.get("horse_id"),
                     **{key: raw[key][:limit] if isinstance(raw.get(key), str) and raw[key].strip() else None
                        for key, limit in FIELDS.items()}}
        return {"job": _private_projection(_job_projection(job)), "request_id": ctx.get("request_id"), "draft": draft,
                "missing_information": [v[:300] for v in (raw.get("missing_information") or []) if isinstance(v, str)][:10],
                **BOUNDARY, "effect": "form_prefill_only"}

    async def receipt(self, user, request_id):
        actor = await current_actor(self.db, user)
        job = await self._prior(actor, request_id)
        if not job or job.get("source_type") != SOURCE_TYPE:
            fail("The draft receipt is unavailable. Keep this request; do not submit again.", 404)
        return await self.read(actor, job["id"])
