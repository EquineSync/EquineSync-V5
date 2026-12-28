"""Optional AI shift briefing (FF-22-R006), a private draft for the reader.

Behind ``FACILITY_FEATURES=shift_briefing``; generation also needs the AI
provider. A manager selects recorded shift handoffs (and the open tasks they
link to), and the existing draft-job pipeline proposes short briefing points.
Each point must cite the selected sources it came from; a point that cites
nothing selected is dropped and counted. The briefing is read privately by
the person who asked. It changes no task, assigns no one and sends nothing:
the handoff records stay the official account.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from core.ai_minor_names import barn_minor_names, redactor, shorten, task_title_sent, withheld_fields
from core.ai_workflows import current_actor
from core.permissions import require_permission
from core.tenancy import resolve_barn_id

FEATURE = "shift_briefing"
SCHEMA = "shift-briefing:v1"
SOURCE_TYPE = "shift_briefing"
OUTPUT = "private_shift_briefing"
CONTEXT_KEY = "shift_briefing_context"
PRIVATE = {"Cache-Control": "private, no-store", "Vary": "Authorization, X-Active-Barn"}
HANDOFF_FIELDS = ("shift_date", "outgoing_staff", "incoming_staff", "area", "summary", "open_items", "priority", "status")
TASK_FIELDS = ("title", "status", "category", "scheduled_at")
OPEN_TASK_EXCLUDED = {"completed", "skipped", "cancelled"}
# Handoffs may link care tasks or staff task assignments (routes/backlog.py _check_handoff_change).
STAFF_TASK_DONE = {"complete"}
DEFAULT_SELECTED = 6
WINDOW_DAYS = 3
MAX_SOURCES = 12
BOUNDARY = {"tasks_changed": False, "assignments_changed": False, "message_sent": False}


def enabled() -> bool:
    from core import facility_features
    return facility_features.enabled(FEATURE)


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode()).hexdigest()


def fail(message, status=409):
    raise HTTPException(status, {"code": "shift_briefing_unavailable", "message": message}, headers=PRIVATE)


class Prepare(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(min_length=8, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")
    source_version: str = Field(pattern=r"^[a-f0-9]{64}$")
    source_ids: list[str] = Field(min_length=1, max_length=MAX_SOURCES)
    supplied_details: str = Field(default="", max_length=2000)


async def current_briefing_actor(db, user):
    if not enabled():
        fail("Shift briefings are not available.", 404)
    actor = await current_actor(db, user)
    require_permission(actor, "staff:read")  # the same readers as the handoff reports
    return actor


def _text(value, limit=2000):
    return shorten(value, limit) if isinstance(value, str) else value if isinstance(value, (int, float, bool)) or value is None else None


async def context(db, user):
    """The recent handoffs and their open linked tasks, each a citable source."""
    from routes.backlog import _split_id_list
    from core.barn_clock import barn_zone
    actor = await current_briefing_actor(db, user)
    barn_id = resolve_barn_id(actor)
    # The barn's own last three calendar days, today included.
    today = datetime.now(await barn_zone(db, barn_id)).date()
    days = [(today - timedelta(days=n)).isoformat() for n in range(WINDOW_DAYS)]
    rows = await db.shift_handoff_reports.find({"barn_id": barn_id, "archived_at": {"$exists": False},
                                                "data.shift_date": {"$in": days}}, {"_id": 0}).to_list(500)
    handoffs = sorted(rows, key=lambda r: (str((r.get("data") or {}).get("shift_date")), r["id"]), reverse=True)[:30]
    sources, task_ids = [], []
    for row in handoffs:
        data = row.get("data") or {}
        values = {key: _text(data.get(key)) for key in HANDOFF_FIELDS if data.get(key) not in (None, "")}
        linked = _split_id_list(data.get("linked_task_ids"))[:20]
        task_ids += linked
        sources.append({"id": "handoff:" + row["id"], "kind": "recorded_handoff",
                        "label": f"Handoff {data.get('shift_date') or ''} {data.get('area') or ''}".strip(),
                        "values": values, "linked_task_ids": linked, "as_of": row.get("updated_at") or row.get("created_at")})
    if task_ids:
        wanted = sorted(set(task_ids))[:200]
        tasks = await db.tasks.find({"barn_id": barn_id, "id": {"$in": wanted}, "archived_at": {"$exists": False},
                                     "status": {"$nin": sorted(OPEN_TASK_EXCLUDED)}}, {"_id": 0}).to_list(200)
        staff = await db.staff_task_assignments.find({"barn_id": barn_id, "id": {"$in": wanted}, "archived_at": {"$exists": False}},
                                                     {"_id": 0}).to_list(200)
        for row in staff:
            data = row.get("data") or {}
            if str(data.get("status") or "open").lower() not in STAFF_TASK_DONE:
                tasks.append({"id": row["id"], "title": data.get("title"), "status": data.get("status") or "open",
                              "category": "staff_task", "scheduled_at": data.get("due_at"), "updated_at": row.get("updated_at")})
        for task in sorted(tasks, key=lambda t: t["id"]):
            sources.append({"id": "task:" + task["id"], "kind": "open_task", "label": task.get("title") or "Open task",
                            "values": {key: _text(task.get(key), 300) for key in TASK_FIELDS if task.get(key) is not None},
                            "as_of": task.get("updated_at")})
    for row in sources:
        row["sha256"] = digest(row)
    result = {"window_days": WINDOW_DAYS, "days": days, "sources": sources}
    return {**result, "source_version": digest(result)}


def _sent(source: dict, clean) -> dict:
    """A source as it may be sent: a task the app titled from a horse's record follows task_title_sent."""
    if source["kind"] == "open_task":
        values = source["values"]
        kind = values.get("category")
        source = {**source, "label": task_title_sent(source["label"], kind, clean),
                  "values": {k: task_title_sent(v, kind, clean) if k == "title" else v for k, v in values.items()}}
    return withheld_fields(source, clean)


def _private_projection(job: dict) -> dict:
    """The job without the model's raw output: only cited points are shown."""
    return {k: v for k, v in job.items() if k not in ("draft_result", "raw_result")}


class Briefings:
    def __init__(self, db, create_job=None):
        self.db, self.create_job = db, create_job

    async def _prior(self, actor, request_id):
        identity = "ai_create_" + hashlib.sha256(json.dumps([resolve_barn_id(actor), actor["id"], request_id], separators=(",", ":")).encode()).hexdigest()
        return await self.db.ai_draft_jobs.find_one({"_id": identity, "user_id": actor["id"], "barn_id": resolve_barn_id(actor)}, {"_id": 0})

    async def prepare(self, user, body: Prepare, request):
        from routes.ai_assistant import DraftJobCreateIn, _job_projection
        actor = await current_briefing_actor(self.db, user)
        prior = await self._prior(actor, body.request_id)
        if prior is not None:
            # A resend after a lost answer returns the briefing it made, even
            # if a handoff changed since; a different request reuses no id.
            if prior.get("source_type") != SOURCE_TYPE or (prior.get(CONTEXT_KEY) or {}).get("selected_source_ids") != body.source_ids:
                fail("That request id belongs to a different briefing.")
            return {"job": _private_projection(_job_projection(prior)), "request_id": body.request_id, "replayed": True}
        current = await context(self.db, user)
        if body.source_version != current["source_version"]:
            fail("The handoffs changed. Refresh before preparing.")
        available = {row["id"]: row for row in current["sources"]}
        if len(set(body.source_ids)) != len(body.source_ids) or any(key not in available for key in body.source_ids):
            fail("Select current handoffs or their open tasks.", 422)
        clean = redactor(await barn_minor_names(self.db, actor))
        original = {"schema": SCHEMA, "source_version": current["source_version"],
                    "sources": [_sent(available[key], clean) for key in body.source_ids],
                    "supplied_details": clean(body.supplied_details, None),
                    "supplied_details_author": "The reader; unverified additional context"}
        text = json.dumps(original, sort_keys=True, ensure_ascii=False)
        if len(text) > 16000:
            fail("Selected handoffs are too large for one briefing. Select fewer.", 422)
        metadata = {"source_version": body.source_version, "request_id": body.request_id,
                    "selected_source_ids": body.source_ids, "schema": SCHEMA}
        response = await self.create_job(DraftJobCreateIn(
            idempotency_key=body.request_id, source_type=SOURCE_TYPE, requested_output=OUTPUT, source_text=text,
            prompt=("Write short shift-briefing points from the separately identified handoff and task sources. "
                    "Every point cites the source IDs it summarizes. Keep open items open and preserve uncertainty. "
                    "Do not invent work, mark anything done, assign anyone, change a task or send anything.")),
            request, actor, briefing_context=metadata)
        await current_briefing_actor(self.db, user)
        if isinstance(response, dict) and isinstance(response.get("job"), dict):
            response = {**response, "job": _private_projection(response["job"])}
        return {**response, "request_id": body.request_id}

    async def load(self, user, job_id):
        actor = await current_briefing_actor(self.db, user)
        job = await self.db.ai_draft_jobs.find_one({"id": job_id, "user_id": actor["id"], "barn_id": resolve_barn_id(actor),
                                                    "source_type": SOURCE_TYPE}, {"_id": 0})
        if not job or job.get("deleted_at"):
            fail("Briefing not found.", 404)
        return actor, job

    async def read(self, user, job_id):
        from core.ai_original_sources import original_source
        from routes.ai_assistant import _job_projection
        actor, job = await self.load(user, job_id)
        original = json.loads((await original_source(self.db, actor, job_id))["source"]["text"])
        if original.get("schema") != SCHEMA:
            fail("The briefing source could not be verified.")
        allowed = {row["id"]: row for row in original["sources"]}
        raw = (job.get("draft_result") or {}).get(SOURCE_TYPE) or {}
        points, dropped = [], 0
        for point in raw.get("points", []):
            ids = point.get("source_ids") or []
            if not ids or any(key not in allowed for key in ids):
                dropped += 1
                continue
            points.append({"text": point.get("text"), "source_ids": ids,
                           "sources": [{"id": key, "label": allowed[key]["label"], "kind": allowed[key]["kind"]} for key in ids],
                           "questions": point.get("questions") or []})
        current = await context(self.db, actor)
        await current_briefing_actor(self.db, user)
        return {"job": _private_projection(_job_projection(job)), "request_id": (job.get(CONTEXT_KEY) or {}).get("request_id"),
                "original": original, "source_current": current["source_version"] == original["source_version"],
                # Only cited points leave the server; uncited model text (missing
                # information lists) stays in the private job record.
                "briefing": {"points": points, "dropped_uncited_points": dropped, **BOUNDARY},
                "effect": "private_review_only"}

    async def receipt(self, user, request_id):
        actor = await current_briefing_actor(self.db, user)
        job = await self._prior(actor, request_id)
        if not job or job.get("source_type") != SOURCE_TYPE:
            fail("The briefing receipt is unavailable. Keep this request; do not submit again.", 404)
        return await self.read(actor, job["id"])

    async def recent(self, user):
        actor = await current_briefing_actor(self.db, user)
        rows = await self.db.ai_draft_jobs.find({"user_id": actor["id"], "barn_id": resolve_barn_id(actor), "source_type": SOURCE_TYPE,
                                                 "deleted_at": None}, {"_id": 0, "id": 1, "created_at": 1, "status": 1}
                                                ).sort("created_at", -1).limit(20).to_list(20)
        return {"jobs": rows}
