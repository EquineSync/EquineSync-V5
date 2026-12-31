"""Incident report draft from a description (FF-38-R011, Barn Operations package B3), a form pre-fill.

Behind ``AI_FEATURES=assistant_incident_draft``; generation also needs the AI provider.

Founder B20 (27 Oct 2026, docs/AI_ASSISTANT_PACKAGES.md): the person filing describes what
happened and gets a draft of the incident form.

* Who: barn staff (the official-save roles of routes/ai_assistant), in their active barn.
  A horse is optional; when given it must be one they may read (core/horse_scope).
* What the model sees: the person's description and, if chosen, the horse's name. Names of
  riders in the barn not known to be adults become "the rider" before anything is sent or
  stored (core/ai_minor_names, as T1 and T2).
* What comes back: type (one of the form's types), title, when it happened (the device's
  local time, which the form reads, from the last seven days and not ahead of the device's
  now) and a factual description of what, where and who. The horse is the one the person
  chose, never the model's. A medication error or loose horse is never pre-filled as the
  type: those need facts the server requires (what was given, where the horse was seen), so
  the type comes back only as a suggestion and the person chooses it and fills them in.
* Never drafted: severity, blame, escalation or notification, follow-up, or the
  medication-error and loose-horse facts. The person reviews the pre-filled form and
  submits it with the existing button; escalation stays on the existing route.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from core.ai_workflows import current_actor
from core.tenancy import resolve_barn_id

FEATURE = "assistant_incident_draft"
SCHEMA = "incident-report:v1"
SOURCE_TYPE = "incident_report"
OUTPUT = "incident_report_draft"
CONTEXT_KEY = "incident_report_context"
PRIVATE = {"Cache-Control": "private, no-store", "Vary": "Authorization, X-Active-Barn"}
# The incident form's types (frontend/src/pages/Incidents.jsx).
TYPES = ("injury", "loose_horse", "medication_error", "kick", "fall", "trailer", "fence", "facility", "other")
# Types whose own facts the server requires (routes/operations._validate_incident_facts): suggested, never filled.
FACT_TYPES = ("medication_error", "loose_horse")
LOCAL = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$")
MAX_OFFSET = timedelta(hours=14, minutes=30)  # the widest real UTC offset, plus a little clock drift
FIELDS = {"title": 120, "description": 4000}
NEVER_DRAFTED = ("severity", "follow_up", "escalations", "medication_error", "loose_horse")
WINDOW = timedelta(days=7)
SENT_MAX = 12000  # the redacted description, after "the rider" replaces names (it can lengthen them)
BOUNDARY = {"saved": False, "notified": False, "severity_drafted": False}


def enabled() -> bool:
    from core import ai_features
    return ai_features.enabled(FEATURE)


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode()).hexdigest()


def fail(message, status=409):
    raise HTTPException(status, {"code": "incident_draft_unavailable", "message": message}, headers=PRIVATE)


class Prepare(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(min_length=8, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")
    horse_id: str | None = Field(default=None, min_length=1, max_length=128)
    words: str = Field(min_length=3, max_length=6000)
    # The device's local now ("YYYY-MM-DDTHH:MM"): the form's datetime-local field is read in the
    # device's time zone, so "20 minutes ago" is drafted in that zone, not the barn's.
    now_local: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$")
    dictated: bool = False  # provenance only: the words came from on-device dictation


async def current_incident_actor(db, user, horse_id):
    if not enabled():
        fail("Incident drafts are not available.", 404)
    from core.horse_scope import horse_read_filter
    from routes.ai_assistant import AI_OFFICIAL_SAVE_ALLOWED_ROLES
    actor = await current_actor(db, user)
    if str(actor.get("role") or "").lower() not in AI_OFFICIAL_SAVE_ALLOWED_ROLES:
        fail("Incident drafts are for barn staff.", 403)
    if horse_id is not None and not await db.horses.find_one(
            horse_read_filter(actor, {"id": horse_id, "barn_id": resolve_barn_id(actor)}), {"_id": 0, "id": 1}):
        fail("Horse not found.", 404)
    return actor


def _device_now(value: str) -> datetime:
    """The device's local now, refused unless it is a real wall clock somewhere on Earth right now."""
    try:
        at = datetime.strptime(value, "%Y-%m-%dT%H:%M")
    except ValueError:
        fail("now_local must be the device's local time (YYYY-MM-DDTHH:MM).", 422)
    utc = datetime.now(timezone.utc).replace(tzinfo=None)
    if not utc - MAX_OFFSET <= at <= utc + MAX_OFFSET:
        fail("now_local is not a current local time. Check the device clock.", 422)
    return at


def _when(value, now: datetime):
    """An exact "YYYY-MM-DDTHH:MM" (the form's datetime-local, device time) from the last week, not ahead of now."""
    if not isinstance(value, str) or not LOCAL.fullmatch(value):
        return None
    try:
        at = datetime.strptime(value, "%Y-%m-%dT%H:%M")
    except ValueError:
        return None
    return value if now - WINDOW <= at <= now else None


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
        actor = await current_incident_actor(self.db, user, body.horse_id)
        clean = redactor(await barn_minor_names(self.db, actor))
        # Redacted in full, never cut: "the rider" is longer than most names it replaces.
        words = clean(body.words, None)
        if len(words) > SENT_MAX:
            fail("This description is too long to draft from. Shorten it.", 422)
        # Only the redacted words are hashed and stored, so no young rider's name can be recovered from the job.
        prior = await self._prior(actor, body.request_id)
        if prior is not None:
            ctx = prior.get(CONTEXT_KEY) or {}
            if prior.get("source_type") != SOURCE_TYPE or ctx.get("horse_id") != body.horse_id or ctx.get("words_sha256") != digest(words):
                fail("That request id belongs to a different draft.")
            return await self.read(user, prior["id"])
        # The device clock is checked only for a new draft: a replay answers with the job already made,
        # however long ago its request was first sent.
        _device_now(body.now_local)
        barn_id = resolve_barn_id(actor)
        horse = await self.db.horses.find_one({"id": body.horse_id, "barn_id": barn_id}, {"_id": 0, "name": 1, "barn_name": 1}) \
            if body.horse_id else None
        original = {"schema": SCHEMA, "horse": horse_name_sent(horse.get("barn_name") or horse.get("name"), clean, 120) if horse else None,
                    "now_local": body.now_local, "types": list(TYPES), "words": words,
                    "words_author": "The person filing; unverified" + (" (on-device dictation)" if body.dictated else "")}
        metadata = {"request_id": body.request_id, "horse_id": body.horse_id, "words_sha256": digest(words),
                    "now_local": body.now_local, "dictated": body.dictated, "schema": SCHEMA}
        await self.create_job(DraftJobCreateIn(
            idempotency_key=body.request_id, source_type=SOURCE_TYPE, requested_output=OUTPUT,
            source_text=json.dumps(original, sort_keys=True, ensure_ascii=False),
            prompt=("Turn the person's description into the incident form: type (one of the given types), a short "
                    "factual title, when it happened (YYYY-MM-DDTHH:MM on the same clock as 'now_local', the device's local "
                    "time, only if the words give it) and a factual description of what happened, where, and which horses and people were "
                    "involved, in their words. Leave a field empty rather than guess. Never judge severity or blame, "
                    "suggest who to notify or escalate to, or add anything the words do not say.")),
            request, actor, incident_report_context=metadata)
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
        actor = await current_incident_actor(self.db, user, ctx.get("horse_id"))
        raw = (job.get("draft_result") or {}).get(SOURCE_TYPE)
        raw = raw if isinstance(raw, dict) else {}
        # The window is the one the draft was asked in: the device's now when the person asked.
        now = datetime.strptime(ctx["now_local"], "%Y-%m-%dT%H:%M") if LOCAL.fullmatch(str(ctx.get("now_local") or "")) else None
        kind = raw.get("type") if raw.get("type") in TYPES else None
        draft, suggested = None, None
        if job.get("status") in {"draft_ready", "draft_needs_manual_review"}:
            suggested = kind if kind in FACT_TYPES else None
            draft = {"horse_id": ctx.get("horse_id"), "type": None if suggested else kind,
                     "occurred_at": _when(raw.get("occurred_at"), now) if now else None,
                     **{key: raw[key][:limit] if isinstance(raw.get(key), str) and raw[key].strip() else None
                        for key, limit in FIELDS.items()}}
        return {"job": _private_projection(_job_projection(job)), "request_id": ctx.get("request_id"), "draft": draft,
                "suggested_type": suggested,
                "missing_information": [v[:300] for v in (raw.get("missing_information") or []) if isinstance(v, str)][:10],
                **BOUNDARY, "effect": "form_prefill_only"}

    async def receipt(self, user, request_id):
        actor = await current_actor(self.db, user)
        job = await self._prior(actor, request_id)
        if not job or job.get("source_type") != SOURCE_TYPE:
            fail("The draft receipt is unavailable. Keep this request; do not submit again.", 404)
        return await self.read(actor, job["id"])
