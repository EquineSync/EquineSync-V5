"""Training log from the trainer's own words (FF-38-R011, Trainer package T2), a form pre-fill.

Behind ``AI_FEATURES=assistant_training_log``; generation also needs the AI provider.

Founder B20 (27 Oct 2026, docs/AI_ASSISTANT_PACKAGES.md): "Flatwork 40 min, worked on
transitions..." becomes a draft of the training form's text fields.

* Who: a trainer (the package's user) who may write training records, for a horse
  they may read (the same horse filter as ``POST /training``).
* What the model sees: the trainer's words (typed, or Apple on-device dictation) and
  the horse's name. Names of riders in the barn not known to be adults become
  "the rider" before anything is sent (core/ai_minor_names, as T1).
* What comes back: date, discipline, exercises, notes and homework, nothing else.
  The horse is the one the trainer chose, never the model's. A date is kept only
  if it is a real date from the last 60 days up to the barn's today.
* It saves nothing. The trainer reviews the pre-filled form and saves it with the
  existing button; ``owner_visible`` stays off, and rating, safety stop and
  suitability stay the trainer's own judgements, never drafted.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timedelta, timezone

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from core.ai_workflows import current_actor
from core.tenancy import resolve_barn_id

FEATURE = "assistant_training_log"
SCHEMA = "training-log:v1"
SOURCE_TYPE = "training_log"
OUTPUT = "training_log_draft"
CONTEXT_KEY = "training_log_context"
PRIVATE = {"Cache-Control": "private, no-store", "Vary": "Authorization, X-Active-Barn"}
ROLES = frozenset({"trainer"})
# The POST /training text fields a draft may fill, with their length limits.
FIELDS = {"discipline": 100, "exercises": 2000, "notes": 4000, "homework": 1000}
NEVER_DRAFTED = ("owner_visible", "rating", "safety_stop", "suitability_status")
DATE_WINDOW_DAYS = 60
SENT_MAX = 12000  # the redacted words, after "the rider" replaces names (it can lengthen them)
BOUNDARY = {"saved": False, "owner_visible": False, "judgements_drafted": False}


def enabled() -> bool:
    from core import ai_features
    return ai_features.enabled(FEATURE)


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode()).hexdigest()


def fail(message, status=409):
    raise HTTPException(status, {"code": "training_log_draft_unavailable", "message": message}, headers=PRIVATE)


class Prepare(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(min_length=8, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")
    horse_id: str = Field(min_length=1, max_length=128)
    words: str = Field(min_length=3, max_length=6000)
    dictated: bool = False  # provenance only: the words came from on-device dictation


async def current_training_log_actor(db, user, horse_id, creating=False):
    if not enabled():
        fail("Training log drafts are not available.", 404)
    from core.horse_scope import horse_read_filter
    from core.permissions import require_permission
    actor = await current_actor(db, user)
    if str(actor.get("role") or "").lower() not in ROLES:
        fail("Training log drafts are for trainers.", 403)
    require_permission(actor, "training:write")
    horse = await db.horses.find_one(horse_read_filter(actor, {"id": horse_id, "barn_id": resolve_barn_id(actor)}),
                                     {"_id": 0, "id": 1, "barn_id": 1}) if isinstance(horse_id, str) else None
    if not horse:
        fail("Horse not found.", 404)
    # Founder 19d: no new draft for a session the trainer couldn't then log (core/training_log_authority). Only when one
    # is made: a draft already made stays readable to its trainer, and its save is checked by POST /training.
    from core import training_log_authority as logging_rules
    if creating and logging_rules.restricts(actor):
        today = await logging_rules.barn_today(db, horse["barn_id"])
        if horse["id"] not in await logging_rules.loggable(db, actor, horse["barn_id"], today, today):
            fail(await logging_rules.ask_whom(db, horse, today), 403)
    return actor


async def _today(db, barn_id) -> date:
    from core.barn_clock import barn_zone
    return datetime.now(timezone.utc).astimezone(await barn_zone(db, barn_id)).date()


def _date(value, today: date):
    try:
        day = date.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None
    return value if day and today - timedelta(days=DATE_WINDOW_DAYS) <= day <= today and day.isoformat() == value else None


def _private_projection(job: dict) -> dict:
    return {k: v for k, v in job.items() if k not in ("draft_result", "raw_result")}


class Drafts:
    def __init__(self, db, create_job=None):
        self.db, self.create_job = db, create_job

    async def _prior(self, actor, request_id):
        identity = "ai_create_" + hashlib.sha256(json.dumps([resolve_barn_id(actor), actor["id"], request_id], separators=(",", ":")).encode()).hexdigest()
        return await self.db.ai_draft_jobs.find_one({"_id": identity, "user_id": actor["id"], "barn_id": resolve_barn_id(actor)}, {"_id": 0})

    async def prepare(self, user, body: Prepare, request):
        from core.ai_minor_names import THE_HORSE, barn_minor_names, horse_name_sent, redactor
        from routes.ai_assistant import DraftJobCreateIn
        actor = await current_training_log_actor(self.db, user, body.horse_id, creating=True)
        clean = redactor(await barn_minor_names(self.db, actor))
        # Redacted in full, never cut: "the rider" is longer than most names it replaces.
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
        horse = await self.db.horses.find_one({"id": body.horse_id, "barn_id": barn_id}, {"_id": 0, "name": 1, "barn_name": 1})
        today = await _today(self.db, barn_id)
        name = (horse or {}).get("barn_name") or (horse or {}).get("name") or THE_HORSE
        original = {"schema": SCHEMA, "horse": horse_name_sent(name, clean, 120),
                    "today": today.isoformat(), "words": words,
                    "words_author": "The trainer; unverified" + (" (on-device dictation)" if body.dictated else "")}
        metadata = {"request_id": body.request_id, "horse_id": body.horse_id, "words_sha256": digest(words),
                    "dictated": body.dictated, "schema": SCHEMA}
        await self.create_job(DraftJobCreateIn(
            idempotency_key=body.request_id, source_type=SOURCE_TYPE, requested_output=OUTPUT,
            source_text=json.dumps(original, sort_keys=True, ensure_ascii=False),
            prompt=("Turn the trainer's words about one session with this horse into the training form's text fields: "
                    "date (YYYY-MM-DD, only if the words give it; 'today' is given), discipline, exercises, notes "
                    "(include the session length here) and homework. Use only the trainer's words. Leave a field empty "
                    "rather than guess. Never rate the session, judge the horse fit or unfit, raise a safety stop, or "
                    "decide whether to share it with the owner.")),
            request, actor, training_log_context=metadata)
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
        actor = await current_training_log_actor(self.db, user, ctx.get("horse_id"))
        raw = (job.get("draft_result") or {}).get(SOURCE_TYPE)
        raw = raw if isinstance(raw, dict) else {}
        today = await _today(self.db, resolve_barn_id(actor))
        draft = None
        if job.get("status") in {"draft_ready", "draft_needs_manual_review"}:
            draft = {"horse_id": ctx.get("horse_id"), "date": _date(raw.get("date"), today),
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
