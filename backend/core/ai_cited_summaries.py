"""Cited summaries for the approved AI assistant packages (FF-38-R011).

Founder approval, 27 Oct 2026 (B20 to B26, docs/AI_ASSISTANT_PACKAGES.md): the
Trainer, Barn Operations and Owner use cases ship one by one, each behind its
own ``AI_FEATURES`` name. A summary kind is a ``Spec`` in its own module:

- The server collects only records the reader may already open, through that
  kind's own checks.
- The model gets no tools. It returns points that must cite those records; a
  point citing anything else is dropped and counted, never shown.
- Nothing is saved, sent, scheduled, assigned or changed. The summary is read
  privately by the person who asked, and the records stay the account.

Generation runs on the existing draft-job pipeline (provider guard, daily
budget, sealed original source) with source type ``cited_summary``.
"""
from __future__ import annotations

import hashlib
import importlib
import json
from dataclasses import dataclass
from typing import Annotated, Any, Awaitable, Callable, Dict, List, Optional

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from core.tenancy import resolve_barn_id

SOURCE_TYPE = "cited_summary"
OUTPUT = "private_cited_summary"
CONTEXT_KEY = "cited_summary_context"
SCHEMA = "cited-summary:v1"
PRIVATE = {"Cache-Control": "private, no-store", "Vary": "Authorization, X-Active-Barn"}
MAX_TEXT = 16000
# Each kind's module defines SPEC. Approved but unbuilt kinds are absent.
KINDS = {"day-plan": "core.ai_day_plan", "lesson-prep": "core.ai_lesson_prep", "horse-week": "core.ai_horse_week",
         "owner-update": "core.ai_owner_update_draft", "shift-changes": "core.ai_shift_changes",
         "practice-checklist": "core.ai_practice_checklist"}
SUBJECT = r"^[A-Za-z0-9_.:-]{1,80}$"
COMMON_PROMPT = (" Every point cites the source IDs it summarizes and says nothing the sources do not say. "
                 "Keep open items open. Do not diagnose, suggest treatment or doses, score health, change a "
                 "schedule, assign anyone, mark anything done or send anything.")


@dataclass(frozen=True)
class Spec:
    kind: str
    feature: str  # the AI_FEATURES name that turns this kind on
    label: str
    actor: Callable[[Any, Dict[str, Any]], Awaitable[Dict[str, Any]]]  # raises when the reader may not ask
    sources: Callable[[Any, Dict[str, Any]], Awaitable[Dict[str, Any]]]  # {"scope": {...}, "sources": [...], "omitted": int, "shown"?: {...}}
    prompt: str
    notice: Optional[str] = None  # shown with every summary of this kind
    # A kind about one record (a lesson, a horse) takes its id as the subject;
    # sources is then called as sources(db, actor, subject).
    subject: bool = False
    # Source kinds that are health, vet or provider records: a point citing one
    # is marked, so the page can say it is not medical advice (founder B25).
    sensitive_kinds: frozenset = frozenset()
    # True when what this reader may see is filtered now (a minor's horse week, C47 row 13). A stored summary built
    # without that filter still holds what it hid, so for them it is stale: never served or listed, the next ask
    # rebuilds it. Nothing is swept, and anyone else keeps theirs.
    reader_filtered: Optional[Callable[[Any, Dict[str, Any]], Awaitable[bool]]] = None
    # Facts about a summary's sources kept with it when it is made, for ``stale_for`` (G-113: the updates it holds).
    # Given the context prepare sends, returns them.
    keep: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None
    # True when a stored summary holds something this reader may no longer get, decided from what ``keep`` kept each
    # time it is served, listed or replayed (G-113: an update whose author a guardian's contact restriction now keeps
    # from them). For them it is stale: never served or listed, and the next ask rebuilds it. Nothing is swept. Its
    # last argument is a cache shared by the summaries of one listing, so what it reads about the reader is read once.
    stale_for: Optional[Callable[[Any, Dict[str, Any], Dict[str, Any], Dict[Any, Any]], Awaitable[bool]]] = None
    # The rule that picks this kind's sources, named when a change to it takes something away from what a reader gets
    # (FF-11-R005: only updates published to them). A stored summary built under another rule, or before the rule was
    # named, may hold what the reader no longer gets, so it is stale for everyone: never served or listed, and the
    # next ask rebuilds it. Nothing is swept.
    source_rule: Optional[str] = None
    # Source kinds the reader chooses, one record at a time: only those they pick are sent (FF-16-R003).
    selectable: frozenset = frozenset()
    # At most this many points are shown; the rest are counted as left out.
    max_points: Optional[int] = None
    # True for a point this kind may not show, whatever it cites; left out and counted.
    refuse: Optional[Callable[[str], bool]] = None


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode()).hexdigest()


def fail(message, status=409):
    raise HTTPException(status, {"code": "summary_unavailable", "message": message}, headers=PRIVATE)


FILTERED = "reader_filtered"
SOURCE_RULE = "source_rule"
KEPT = "kept"


async def _filtered(spec: Spec, db, actor) -> bool:
    return bool(spec.reader_filtered) and await spec.reader_filtered(db, actor)


async def _refuse_stale(spec: Spec, db, actor, job: Dict[str, Any]) -> None:
    stored = job.get(CONTEXT_KEY) or {}
    if spec.source_rule and stored.get(SOURCE_RULE) != spec.source_rule:
        fail("This summary is out of date. Ask for a new one.")
    if not stored.get(FILTERED) and await _filtered(spec, db, actor):
        fail("This summary is out of date. Ask for a new one.")
    if spec.stale_for and await spec.stale_for(db, actor, stored, {}):
        fail("This summary is out of date. Ask for a new one.")


async def current_summary_reader(db, user, job: Dict[str, Any]) -> None:
    """The reader may still ask for this stored summary's kind and it is not stale for them (the original-source
    route reaches the stored text without ``Summaries.load``)."""
    spec, actor = await current_summary_actor(db, user, (job.get(CONTEXT_KEY) or {}).get("kind"))
    await _refuse_stale(spec, db, actor, job)


def spec_for(kind: Optional[str]) -> Spec:
    if kind not in KINDS:
        fail("This summary is not available.", 404)
    return importlib.import_module(KINDS[kind]).SPEC


async def current_summary_actor(db, user, kind):
    """The kind's switch, then its own reader check. Returns (spec, actor)."""
    from core import ai_features
    spec = spec_for(kind)
    if not ai_features.enabled(spec.feature):
        fail("This summary is not available.", 404)
    return spec, await spec.actor(db, user)


def text(value, limit=1000):
    return value[:limit] if isinstance(value, str) else value if isinstance(value, (int, float, bool)) or value is None else None


def _original(result, version):
    """Exactly what prepare sends to the provider for this context."""
    return {"schema": SCHEMA, "kind": result["kind"], "subject": result.get("subject"), "source_version": version,
            "scope": result["scope"], "sources": result["sources"], "omitted": result["omitted"]}


def _subject(spec, subject):
    import re
    if not spec.subject:
        if subject:
            fail("This summary is not about one record.", 422)
        return None
    if not isinstance(subject, str) or not re.fullmatch(SUBJECT, subject):
        fail("Say which record to summarise.", 422)
    return subject


async def context(db, user, kind, subject=None, selected=None):
    """The citable sources for this reader now, and a version that changes with them.

    A spec lists sources most important first. Trailing ones are left out, and
    counted in ``omitted``, until what would be sent fits the provider limit.

    ``shown`` is for the reader's own screen, such as their horse's real name. It is added after the version is taken
    and is not part of ``_original``, so it is never sent to the provider or stored with the summary."""
    spec, actor = await current_summary_actor(db, user, kind)
    subject = _subject(spec, subject)
    built = await (spec.sources(db, actor, subject) if spec.subject else spec.sources(db, actor))
    rows, choices = list(built["sources"]), []
    if spec.selectable:
        chosen = set(selected or [])
        choices = [{"id": row["id"], "kind": row["kind"], "label": row["label"]} for row in rows if row["kind"] in spec.selectable]
        rows = [row for row in rows if row["kind"] not in spec.selectable or row["id"] in chosen]
    result = {"kind": kind, "subject": subject, "scope": built.get("scope") or {}, "sources": rows,
              "omitted": int(built.get("omitted") or 0)}
    while result["sources"] and len(json.dumps(_original(result, "0" * 64), sort_keys=True, ensure_ascii=False)) > MAX_TEXT:
        result["sources"].pop()
        result["omitted"] += 1
    return {**result, "source_version": digest(result), "label": spec.label, "notice": spec.notice, "choices": choices,
            "shown": built.get("shown") or {}}


class Prepare(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(min_length=8, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")
    source_version: str = Field(pattern=r"^[a-f0-9]{64}$")
    subject: Optional[str] = Field(default=None, pattern=SUBJECT)
    selected: Optional[List[Annotated[str, Field(max_length=200)]]] = Field(default=None, max_length=30)


def _private_projection(job: dict) -> dict:
    """The job without the model's raw output: only cited points are shown."""
    return {k: v for k, v in job.items() if k not in ("draft_result", "raw_result")}


class Summaries:
    def __init__(self, db, create_job=None):
        self.db, self.create_job = db, create_job

    async def _prior(self, actor, request_id):
        # The draft-job route's create receipt for this person, barn and request.
        identity = "ai_create_" + hashlib.sha256(json.dumps([resolve_barn_id(actor), actor["id"], request_id], separators=(",", ":")).encode()).hexdigest()
        return await self.db.ai_draft_jobs.find_one({"_id": identity, "user_id": actor["id"], "barn_id": resolve_barn_id(actor)}, {"_id": 0})

    async def prepare(self, user, kind, body: Prepare, request):
        from routes.ai_assistant import DraftJobCreateIn, _job_projection
        spec, actor = await current_summary_actor(self.db, user, kind)
        prior = await self._prior(actor, body.request_id)
        if prior is not None:
            # A resend after a lost answer returns the summary it made, even if
            # a record changed since; another kind never reuses the id.
            stored = prior.get(CONTEXT_KEY) or {}
            if (prior.get("source_type") != SOURCE_TYPE or stored.get("kind") != kind or stored.get("subject") != body.subject
                    or (spec.selectable and set(stored.get("selected") or []) != set(body.selected or []))):
                fail("That request id belongs to a different summary.")
            await _refuse_stale(spec, self.db, actor, prior)
            return {"job": _private_projection(_job_projection(prior)), "request_id": body.request_id, "replayed": True}
        current = await context(self.db, user, kind, body.subject, body.selected)
        if body.source_version != current["source_version"]:
            fail("The records changed. Refresh before preparing.")
        if not current["sources"]:
            fail("There is nothing recorded to summarise.", 422)
        source_text = json.dumps(_original(current, current["source_version"]), sort_keys=True, ensure_ascii=False)
        if len(source_text) > MAX_TEXT:  # context() already trimmed to fit; a single huge record still cannot be sent
            fail("There is too much to summarise at once. Use the records directly.", 422)
        metadata = {"kind": kind, "subject": current["subject"], "source_version": body.source_version,
                    "request_id": body.request_id, "schema": SCHEMA}
        if spec.selectable:
            metadata["selected"] = sorted(set(body.selected or []))
        if await _filtered(spec, self.db, actor):
            metadata[FILTERED] = True
        if spec.source_rule:
            metadata[SOURCE_RULE] = spec.source_rule
        if spec.keep:
            metadata[KEPT] = spec.keep(current)
        response = await self.create_job(DraftJobCreateIn(
            idempotency_key=body.request_id, source_type=SOURCE_TYPE, requested_output=OUTPUT,
            source_text=source_text, prompt=spec.prompt + COMMON_PROMPT), request, actor, summary_context=metadata)
        await current_summary_actor(self.db, user, kind)
        if isinstance(response, dict) and isinstance(response.get("job"), dict):
            response = {**response, "job": _private_projection(response["job"])}
        return {**response, "request_id": body.request_id}

    async def load(self, user, kind, job_id):
        spec, actor = await current_summary_actor(self.db, user, kind)
        job = await self.db.ai_draft_jobs.find_one({"id": job_id, "user_id": actor["id"], "barn_id": resolve_barn_id(actor),
                                                    "source_type": SOURCE_TYPE, CONTEXT_KEY + ".kind": kind}, {"_id": 0})
        if not job or job.get("deleted_at"):
            fail("Summary not found.", 404)
        await _refuse_stale(spec, self.db, actor, job)
        return spec, actor, job

    async def read(self, user, kind, job_id):
        from core.ai_original_sources import original_source
        from routes.ai_assistant import _job_projection
        spec, actor, job = await self.load(user, kind, job_id)
        original = json.loads((await original_source(self.db, actor, job_id))["source"]["text"])
        if original.get("schema") != SCHEMA or original.get("kind") != kind:
            fail("The summary source could not be verified.")
        allowed = {row["id"]: row for row in original["sources"]}
        raw = (job.get("draft_result") or {}).get(SOURCE_TYPE) or {}
        points, dropped, left_out = [], 0, 0
        for point in raw.get("points", []):
            ids = point.get("source_ids") or []
            if not ids or any(key not in allowed for key in ids):
                dropped += 1
                continue
            if (spec.refuse and spec.refuse(str(point.get("text") or ""))) or (spec.max_points is not None and len(points) >= spec.max_points):
                left_out += 1
                continue
            points.append({"text": point.get("text"), "source_ids": ids,
                           "sources": [{"id": key, "label": allowed[key]["label"], "kind": allowed[key]["kind"]} for key in ids],
                           "questions": point.get("questions") or [],
                           "health_record": any(allowed[key]["kind"] in spec.sensitive_kinds for key in ids)})
        # Rechecked for this reader now: losing access to the subject hides the summary.
        current = await context(self.db, actor, kind, original.get("subject"), (job.get(CONTEXT_KEY) or {}).get("selected"))
        await current_summary_actor(self.db, user, kind)
        from services.ai_draft_extractor import CITED_SUMMARY_BOUNDARY
        return {"job": _private_projection(_job_projection(job)), "request_id": (job.get(CONTEXT_KEY) or {}).get("request_id"),
                "kind": kind, "subject": original.get("subject"), "label": spec.label, "notice": spec.notice, "original": original, "omitted": original.get("omitted", 0),
                "source_current": current["source_version"] == original["source_version"],
                # Only cited points leave the server; uncited model text stays in the private job record.
                "summary": {"points": points, "dropped_uncited_points": dropped, **CITED_SUMMARY_BOUNDARY,
                            **({"left_out_points": left_out} if spec.refuse or spec.max_points else {})},
                "effect": "private_review_only"}

    async def receipt(self, user, kind, request_id):
        _spec, actor = await current_summary_actor(self.db, user, kind)
        job = await self._prior(actor, request_id)
        if not job or job.get("source_type") != SOURCE_TYPE or (job.get(CONTEXT_KEY) or {}).get("kind") != kind:
            fail("The summary receipt is unavailable. Keep this request; do not submit again.", 404)
        return await self.read(actor, kind, job["id"])   # load refuses a stale one

    async def recent(self, user, kind, subject=None):
        spec, actor = await current_summary_actor(self.db, user, kind)
        query = {"user_id": actor["id"], "barn_id": resolve_barn_id(actor), "source_type": SOURCE_TYPE,
                 CONTEXT_KEY + ".kind": kind, "deleted_at": None}
        if subject:
            query[CONTEXT_KEY + ".subject"] = subject
        if await _filtered(spec, self.db, actor):
            query[CONTEXT_KEY + "." + FILTERED] = True
        if spec.source_rule:
            query[CONTEXT_KEY + "." + SOURCE_RULE] = spec.source_rule
        projection = {"_id": 0, "id": 1, "created_at": 1, "status": 1}
        if spec.stale_for:
            projection[CONTEXT_KEY] = 1
        rows = await self.db.ai_draft_jobs.find(query, projection).sort("created_at", -1).limit(20).to_list(20)
        if spec.stale_for:   # G-113: a stored summary stale for this reader is not listed
            cache: Dict[Any, Any] = {}
            rows = [{key: value for key, value in row.items() if key != CONTEXT_KEY} for row in rows
                    if not await spec.stale_for(self.db, actor, row.get(CONTEXT_KEY) or {}, cache)]
        return {"jobs": rows}
