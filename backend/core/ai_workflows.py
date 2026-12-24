"""Prospective, independently atomic AI review units with durable command receipts.

No provider operation occurs inside a Mongo transaction. Legacy draft-job saves
are not converted or resumed by this coordinator. Unknown receipts stay held.
"""

from copy import deepcopy
import hashlib
import json
import re
import uuid
from datetime import datetime, timezone

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from typing import Literal
from pymongo.errors import DuplicateKeyError
from core.tenancy import resolve_barn_id, make_require_active_facility, require_active_facility_to_write
from core.active_barn import apply_active_barn
from core.permissions import STAFF_ASSIGNMENT_TARGET_ROLES, can
from core.ai_minor_names import INTAKE_REDACTED

WORKFLOWS = "ai_workflows"
COMMANDS = "ai_workflow_commands"
CLEANUP = "ai_workflow_cleanup_tasks"
SCHEMA = "ai-workflow-v1"
LIMITS = {
    "sources": 16,
    "generation_attempts_per_source": 3,
    "units": 100,
    "selected_units": 25,
    "commands": 200,
}
TERMINAL_UNITS = {"completed", "duplicate_skipped", "cancelled"}
HELD_UNITS = {"pending", "outcome_unknown"}


def policy():
    from routes import ai_assistant

    return ai_assistant


def now():
    return datetime.now(timezone.utc).isoformat()


def digest(value):
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode()
    ).hexdigest()


def fail(code, message, status=409):
    raise HTTPException(status, {"code": code, "message": message})


def refusal_code(exc, default):
    """A refusal's code for the command's receipt: a dict detail's own, or the code a refusal whose words are a plain
    string carries in its header (the free period's read-only refusal, core/paywall_gate.REFUSAL_CODE_HEADER). Read
    from the detail alone, that refusal took the generic default, and the receipt hid why the command was refused."""
    if isinstance(exc, HTTPException):
        if isinstance(exc.detail, dict):
            return exc.detail.get("code")
        from core import paywall_gate
        code = (exc.headers or {}).get(paywall_gate.REFUSAL_CODE_HEADER)
        if code:
            return code
    return default


class ReadOnlyRejection(Exception):
    """A command this request saw rejected because the workspace is read-only after its free period: the route answers
    the free period's 403 (its words, its code in X-Refusal-Code) with the receipt and the workflow beside them, so the
    client reads a known rejection, nothing written, not an unknown outcome."""

    def __init__(self, result):
        super().__init__("free_period_read_only")
        self.result = result


class PreWriteRefusal(Exception):
    """An official save's own recheck of its actor refused it: raised before the save writes anything, so the
    confirmation is settled as rejected. Before, the bare refusal reached apply_plan's catch-all, which stops without
    settling: the confirmation stayed running and its unit pending, and the same request sent again could not resume
    it."""

    def __init__(self, refusal):
        super().__init__(str(refusal))
        self.refusal = refusal


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SourceSlot(Strict):
    client_id: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")
    label: str = Field(min_length=1, max_length=120)
    source_type: str = Field(min_length=1, max_length=40)

    @field_validator("source_type")
    @classmethod
    def valid_source_type(cls, value):
        return policy().normalize_source_type(value)


class Create(Strict):
    request_id: str = Field(min_length=8, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")
    title: str = Field(min_length=1, max_length=120)
    sources: list[SourceSlot] = Field(min_length=1, max_length=16)


class Command(Strict):
    request_id: str = Field(min_length=8, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")
    action: Literal["generate", "clarify", "source_failed", "review_units", "confirm", "cancel"]
    payload: dict


def version(row):
    return digest(
        {k: v for k, v in row.items() if k not in {"version", "capabilities"}}
    )


def bump(row):
    row["version"] = version(row)


def command_key(workflow_id, request_id):
    return workflow_id + ":" + request_id


def create_id(user, request_id):
    return "ai_wf_" + digest([resolve_barn_id(user), user["id"], request_id])


def official_values(lane, item):
    """The lane fields an official save writes from a reviewed unit's fields. write_unit
    and the workflow view share it, so the confirmation shows exactly what is saved (FF-05-R008)."""
    notes = item.get("notes") or []
    common = {"name": item["name"], "notes": [notes] if isinstance(notes, str) else notes}
    if lane == "inventory_supply":
        return {
            **common,
            "category": item.get("category") or "uncategorized",
            "quantity": item.get("quantity"),
            "unit": item.get("unit"),
            "location": item.get("storage_location"),
            "storage_location": item.get("storage_location"),
            "horse_or_barn_assignment": item.get("horse_or_barn_assignment"),
        }
    return {
        **common,
        "title": item.get("title") or item["name"],
        "type": item.get("category") or "repair",
        "details": item.get("details") or item["name"],
        "priority": item.get("priority") or "standard",
        "due_date": item.get("due_date"),
        "assigned_user_id": item.get("assigned_user_id"),
        "assigned_role": item.get("assigned_role"),
        "status": "open",
    }


def command_projection(c):
    return {
        k: deepcopy(c.get(k))
        for k in (
            "request_id",
            "action",
            "state",
            "request_sha256",
            "created_at",
            "updated_at",
            "outcomes",
            "error_code",
        )
    }


async def current_actor(db, user, *, lane=None, session=None, background=False):
    """Fresh account and membership authority for every independent operation.

    Authorization reads do not promise an atomic lock on external revocation.
    Parent writes fence cancellation and coordinator mutations, not all account
    writers. No elevated lane is inferred from an earlier review.
    """
    fresh = await db.users.find_one(
        {"id": user["id"]}, {"_id": 0, "password_hash": 0}, session=session
    )
    if (
        not fresh
        or fresh.get("disabled")
        or any(
            str(fresh.get(k, "")).lower() in {"disabled", "suspended", "deleted"}
            for k in ("status", "account_status")
        )
    ):
        fail(
            "workflow_access_unavailable", "This private workflow is unavailable.", 403
        )
    from core.auth import pending_account_blocked
    from core.config import user_verification_ok

    if not user_verification_ok(fresh) or pending_account_blocked(
        fresh, "/api/ai/workflows"
    ):
        fail(
            "workflow_access_unavailable", "This private workflow is unavailable.", 403
        )
    if not background and int(fresh.get("session_version") or 0) > int(
        user.get("session_version") or 0
    ):
        fail(
            "workflow_session_changed",
            "The session changed; sign in before reviewing this workflow.",
            401,
        )
    fresh["barn_id"] = resolve_barn_id(fresh)
    await apply_active_barn(db, fresh, resolve_barn_id(user))
    policy()._require_ai_draft_role(fresh)
    if lane:
        # An official save: the recheck is a write's, so a workspace read-only after its free period is refused
        # here as the gate refuses a write it can see (free period slice 1b's follow-up). Otherwise the gate as before.
        await require_active_facility_to_write(db, fresh)
        policy()._require_ai_official_save_role(fresh, lane)
    else:
        await make_require_active_facility(db, lambda: None)(fresh)
    return fresh


class Coordinator:
    def __init__(self, db, create_job=None):
        self.db = db
        self.create_job = create_job

    async def transaction(self, callback):
        return await policy()._review_transaction(
            self.db,
            callback,
            collections=(
                WORKFLOWS,
                COMMANDS,
                CLEANUP,
                "ai_draft_jobs",
                "ai_draft_reviews",
                "ai_official_save_locks",
                "inventory",
                "ai_work_repair_tickets",
            ),
        )

    async def load(self, workflow_id, user, *, session=None):
        await current_actor(self.db, user, session=session)
        w = await self.db[WORKFLOWS].find_one(
            {
                "_id": workflow_id,
                "user_id": user["id"],
                "barn_id": resolve_barn_id(user),
            },
            session=session,
        )
        if not w:
            fail("workflow_not_found", "Private workflow not found.", 404)
        return w

    async def persist(self, w, session):
        previous = w["revision"]
        w["revision"] += 1
        w["updated_at"] = now()
        result = await self.db[WORKFLOWS].replace_one(
            {"_id": w["_id"], "revision": previous}, w, session=session
        )
        if result.matched_count != 1:
            fail(
                "workflow_changed",
                "The workflow changed; reconcile the original request.",
            )

    async def projection(self, w, user):
        from core.ai_original_sources import _removed
        out = {
            k: deepcopy(w.get(k))
            for k in (
                "id",
                "title",
                "revision",
                "state",
                "created_at",
                "updated_at",
                "sources",
                "units",
            )
        }
        user = await current_actor(self.db, user)
        can_save = user.get("role") in policy().AI_OFFICIAL_SAVE_ALLOWED_ROLES
        source_jobs = [{"job_id": s.get("job_id")} for s in out["sources"]]
        source_jobs += [{"job_id": t.get("job_id")} for s in out["sources"] for t in s.get("conversation", [])]
        removed = await self.removed_outputs(w, list(out["units"]) + source_jobs)
        for s in out["sources"]:
            s["capabilities"] = {
                "can_generate": s["state"]
                in {"empty", "upload_failed", "failed", "cancelled", "obsolete"}
                and not s.get("provider_unknown")
                and not s.get("generation_in_flight")
                and s["attempt_count"] < 3,
                "can_cancel": s["state"] not in {"cancelled", "obsolete"},
                "can_clarify": s["source_type"] == "care_evidence"
                and s["state"] in {"ready", "manual_review"}
                and not s.get("provider_unknown") and not s.get("generation_in_flight")
                and s["attempt_count"] < 3,
            }
            job = (
                await self.db.ai_draft_jobs.find_one(
                    {
                        "id": s.get("job_id"),
                        "workflow_id": w["id"],
                        "barn_id": w["barn_id"],
                        "user_id": w["user_id"],
                    },
                    {"_id": 0},
                )
                if s.get("job_id")
                else None
            )
            # FF-38-R014: an output whose job or source document was removed
            # is not readable through a recovered workflow; history remains.
            gone = bool(s.get("job_id") and s["job_id"] in removed)
            s["job"] = policy()._job_projection(job) if job and not gone else None
            s["output_removed"] = gone
            s["capabilities"]["can_clarify"] = bool(s["capabilities"]["can_clarify"] and job and not gone
                and not _removed(job) and job.get("review_status") != "rejected")
            for turn in s.get("conversation", []):
                previous = await self.db.ai_draft_jobs.find_one({"id": turn["job_id"],
                    "workflow_id": w["id"], "workflow_source_slot_id": s["id"],
                    "barn_id": w["barn_id"], "user_id": w["user_id"]}, {"_id": 0})
                available = bool(previous and not _removed(previous) and previous.get("review_status") != "rejected"
                    and turn["job_id"] not in removed
                    and policy()._output_version(previous) == turn.get("output_version"))
                turn["job"] = policy()._job_projection(previous) if available else None
                # The retained excerpt is a copy of the original output, not an
                # independent grant to disclose it after removal or replacement.
                # Only this response projection changes; retain private history.
                if not available:
                    turn["context_excerpt"] = None
            task = await self.db[CLEANUP].find_one(
                {
                    "_id": w["id"]
                    + ":"
                    + s["id"]
                    + ":"
                    + str(s.get("generation_request_id") or s.get("cancel_request_id"))
                },
                {"_id": 0},
            )
            s["cleanup"] = (
                {"status": task.get("state"), "reason": task.get("reason")}
                if task
                else {"status": "not_applicable"}
            )
        from core import ai_review_provenance as provenance
        tracked = provenance.enabled()
        for unit in out["units"]:
            gone = unit.get("job_id") in removed
            if gone:
                # Copied extracted values are the removed output; keep the
                # unit, its state and any receipt, but not the values.
                unit["fields"] = None
                unit["source_removed"] = True
                unit.pop("provenance", None)  # its source reference is that output too
            elif tracked and unit["state"] not in TERMINAL_UNITS:
                unit["clarifications"] = provenance.clarifications(unit["lane"], unit.get("fields"))
            unit["capabilities"] = {
                "can_review": can_save and not gone
                and unit["state"] not in TERMINAL_UNITS | HELD_UNITS,
                "can_confirm": can_save and not gone and unit["state"] == "reviewed" and not unit.get("clarifications"),
                "can_cancel": unit["state"] not in TERMINAL_UNITS,
            }
            if (unit["capabilities"]["can_confirm"] and unit.get("lane") in ("inventory_supply", "work_task_repair")
                    and isinstance(unit.get("fields"), dict)):
                try:
                    unit["official_preview"] = official_values(unit["lane"], unit["fields"])
                except KeyError:  # no name yet: not confirmable in practice, and nothing to preview
                    pass
        commands = (
            await self.db[COMMANDS]
            .find(
                {
                    "workflow_id": w["id"],
                    "barn_id": w["barn_id"],
                    "user_id": w["user_id"],
                }
            )
            .sort("created_at", 1)
            .limit(200)
            .to_list(200)
        )
        out["commands"] = [command_projection(c) for c in commands]
        out["capabilities"] = {
            "can_review": can_save,
            "can_confirm": can_save,
            "can_assign": can(user, "staff:read") and can(user, "staff:write"),
        }
        out["limits"] = LIMITS
        return out

    async def removed_outputs(self, w, units, *, session=None):
        """Job ids whose output or source document was removed or rejected."""
        from core.ai_original_sources import _removed
        job_ids = sorted({u.get("job_id") for u in units if u.get("job_id")})
        if not job_ids:
            return set()
        scope = {"workflow_id": w["id"], "barn_id": w["barn_id"], "user_id": w["user_id"]}
        jobs = await self.db.ai_draft_jobs.find({"id": {"$in": job_ids}, **scope}, {"_id": 0}, session=session).to_list(len(job_ids))
        found = {j["id"]: j for j in jobs}
        source_ids = sorted({j.get("source_id") for j in jobs if j.get("source_id")})
        sources = await self.db.ai_draft_sources.find(
            {"id": {"$in": source_ids}, "barn_id": w["barn_id"], "user_id": w["user_id"]}, {"_id": 0}, session=session,
        ).to_list(len(source_ids)) if source_ids else []
        live_sources = {src["id"] for src in sources if not _removed(src)}
        return {jid for jid in job_ids
                if jid not in found or _removed(found[jid])
                or found[jid].get("review_status") == "rejected"
                or (found[jid].get("source_id") and found[jid]["source_id"] not in live_sources)}

    async def response(self, workflow_id, user, command=None):
        w = await self.load(workflow_id, user)
        result = {"workflow": await self.projection(w, user)}
        if command:
            current = await self.db[COMMANDS].find_one({"_id": command["_id"]})
            result["command"] = command_projection(current or command)
        return result

    def new_command(self, w, body):
        return {
            "_id": command_key(w["id"], body["request_id"]),
            "workflow_id": w["id"],
            "user_id": w["user_id"],
            "barn_id": w["barn_id"],
            "request_id": body["request_id"],
            "action": body["action"],
            "request_sha256": digest(body),
            "state": "running",
            "outcomes": [],
            "created_at": now(),
            "updated_at": now(),
        }

    async def prior(self, w, body, session):
        old = await self.db[COMMANDS].find_one(
            {"_id": command_key(w["id"], body["request_id"])}, session=session
        )
        if old and old["request_sha256"] != digest(body):
            fail(
                "workflow_request_conflict",
                "This request ID belongs to different input. Keep the original request.",
            )
        return old

    async def create(self, body, user):
        body = Create.model_validate(body).model_dump()
        await current_actor(self.db, user)
        if len({s["client_id"] for s in body["sources"]}) != len(body["sources"]):
            fail("workflow_source_invalid", "Source identities must be distinct.", 422)
        for s in body["sources"]:
            s["source_type"] = policy().normalize_source_type(s["source_type"])
        if any(s["source_type"] == "barn_walk" for s in body["sources"]):
            from core.ai_barn_walk import current_walk_actor
            await current_walk_actor(self.db, user)  # FF-38-R011 B2: barn staff, while its switch is on
        wid = create_id(user, body["request_id"])
        w = {
            "_id": wid,
            "id": wid,
            "user_id": user["id"],
            "barn_id": resolve_barn_id(user),
            "title": body["title"],
            "revision": 0,
            "state": "private",
            "sources": [],
            "units": [],
            "command_count": 1,
            "created_at": now(),
            "updated_at": now(),
        }
        for item in body["sources"]:
            row = {
                **item,
                "id": "srcslot_" + uuid.uuid4().hex,
                "state": "empty",
                "attempt_count": 0,
                "generation_request_id": None,
                "job_id": None,
            }
            bump(row)
            w["sources"].append(row)
        command = self.new_command(
            w, {"request_id": body["request_id"], "action": "create", "payload": body}
        )
        command["state"] = "completed"

        async def apply(session):
            old = await self.db[WORKFLOWS].find_one({"_id": wid}, session=session)
            if old:
                prior = await self.prior(
                    old,
                    {
                        "request_id": body["request_id"],
                        "action": "create",
                        "payload": body,
                    },
                    session,
                )
                if not prior:
                    fail(
                        "workflow_receipt_unavailable",
                        "Keep the original creation request.",
                    )
                return prior
            await self.db[WORKFLOWS].insert_one(w, session=session)
            await self.db[COMMANDS].insert_one(command, session=session)
            return command

        c = await self.transaction(apply)
        return await self.response(wid, user, c)

    @staticmethod
    def source(w, sid):
        row = next((s for s in w["sources"] if s["id"] == sid), None)
        if not row:
            fail("workflow_source_missing", "Source slot not found.", 404)
        return row

    @staticmethod
    def unit(w, uid):
        row = next((u for u in w["units"] if u["id"] == uid), None)
        if not row:
            fail("workflow_unit_missing", "Review unit not found.", 404)
        return row

    @staticmethod
    def expect(row, expected):
        if row["version"] != expected:
            fail(
                "workflow_version_conflict",
                "A selected source or unit changed. Refresh and review before a new confirmation.",
            )

    async def command(self, workflow_id, body, request, user):
        body = Command.model_validate(body).model_dump()
        action, payload = body["action"], body["payload"]
        if action == "generate" and isinstance(payload.get("source_text"), str):
            # Walk notes and voice transcripts, with their instructions, are redacted before the command is hashed or stored, so no young
            # rider's name is kept in the receipt or its draft body. The draft job redacts again, on purpose: a command
            # stored before this rule may still hold raw text when it is resumed. Both copies withhold every name; they
            # differ only for a rider named like "the rider" itself, whose second pass reads "the the rider".
            w = await self.load(workflow_id, user)
            slot = next((s for s in w["sources"] if s["id"] == payload.get("source_slot_id")), None)
            if slot and slot["source_type"] in INTAKE_REDACTED:
                from core.ai_minor_names import INTAKE_PROMPT_MAX, redact_intake
                if slot["source_type"] == "barn_walk":
                    from core.ai_barn_walk import current_walk_actor
                    reader = await current_walk_actor(self.db, user)
                else:
                    reader = await current_actor(self.db, user)
                payload["source_text"] = await redact_intake(self.db, reader, payload["source_text"])
                if isinstance(payload.get("prompt"), str) and payload["prompt"]:
                    payload["prompt"] = await redact_intake(self.db, reader, payload["prompt"], INTAKE_PROMPT_MAX)  # the instructions too

        def keys(allowed):
            if set(payload) - set(allowed):
                fail("workflow_payload_invalid", "Unsupported command field.", 422)

        allowed = {
            "clarify": ("source_slot_id", "expected_source_version", "expected_output_version", "clarification"),
            "generate": (
                "source_slot_id",
                "expected_source_version",
                "source_id",
                "source_text",
                "receipt_review_version",
                "prompt",
            ),
            "source_failed": ("source_slot_id", "expected_source_version", "reason"),
            "review_units": ("items",),
            "confirm": ("items", "reviewer_note"),
            "cancel": ("sources", "units"),
        }
        keys(allowed[action])

        async def claim(session):
            w = await self.load(workflow_id, user, session=session)
            old = await self.prior(w, body, session)
            if old:
                return old, False
            if w["command_count"] >= LIMITS["commands"]:
                fail("workflow_limit", "Workflow command limit reached.", 422)
            c = self.new_command(w, body)
            untouched = deepcopy(w)
            try:
                if action in {"generate", "clarify", "source_failed"}:
                    s = self.source(w, payload.get("source_slot_id"))
                    self.expect(s, payload.get("expected_source_version"))
                    if action != "clarify" and (
                        s["state"]
                        not in {
                            "empty",
                            "upload_failed",
                            "failed",
                            "cancelled",
                            "obsolete",
                        }
                        or s.get("generation_in_flight")
                        or s.get("provider_unknown")
                    ):
                        fail(
                            "workflow_source_held",
                            "This source is held. Reconcile its existing generation.",
                        )
                    if action == "source_failed":
                        if payload.get("reason") != "upload_failed":
                            fail(
                                "workflow_payload_invalid",
                                "Unsupported upload outcome.",
                                422,
                            )
                        s["state"] = "upload_failed"
                        c["state"] = "completed"
                    else:
                        if s["attempt_count"] >= 3:
                            fail(
                                "workflow_limit",
                                "Source generation limit reached.",
                                422,
                            )
                        # Shape validation happens before accepting the command.
                        if action == "clarify":
                            from core.ai_migration_followup import prepare
                            draft_body, turn = await prepare(self.db, w, s, payload, session)
                            draft_body.idempotency_key = "wf_" + digest([w["id"], c["request_id"]])
                            s["conversation"] = [*s.get("conversation", []), turn]
                        else:
                            draft_body = policy().DraftJobCreateIn(
                                source_type=s["source_type"],
                                idempotency_key="wf_" + digest([w["id"], c["request_id"]]),
                                source_id=payload.get("source_id"),
                                receipt_review_version=payload.get("receipt_review_version"),
                                source_text=payload.get("source_text"),
                                prompt=payload.get("prompt"),
                            )
                        if bool(draft_body.source_id) == bool(draft_body.source_text):
                            fail(
                                "workflow_payload_invalid",
                                "Provide exactly one source.",
                                422,
                            )
                        if draft_body.source_id:
                            c["before_generation"] = {k: s.get(k) for k in
                                ("state", "generation_request_id", "job_id", "attempt_count")}
                        s.update(
                            state="running",
                            generation_in_flight=True,
                            generation_request_id=c["request_id"],
                            attempt_count=s["attempt_count"] + 1,
                            job_id=None,
                            provider_unknown=False,
                        )
                        c["source_slot_id"] = s["id"]
                        c["draft_body"] = draft_body.model_dump()
                    bump(s)
                elif action == "review_units":
                    items = payload.get("items")
                    if (
                        not isinstance(items, list)
                        or not 1 <= len(items) <= 25
                        or not all(isinstance(i, dict) for i in items)
                        or len({i.get("unit_id") for i in items}) != len(items)
                    ):
                        fail(
                            "workflow_payload_invalid",
                            "Choose distinct review units.",
                            422,
                        )
                    for i in items:
                        if set(i) != {
                            "unit_id",
                            "expected_unit_version",
                            "lane",
                            "fields",
                        }:
                            fail(
                                "workflow_payload_invalid", "Invalid review unit.", 422
                            )
                        u = self.unit(w, i["unit_id"])
                        self.expect(u, i["expected_unit_version"])
                        await current_actor(
                            self.db, user, lane=i["lane"], session=session
                        )
                        if (
                            i["lane"] != u["lane"]
                            or u["state"] in TERMINAL_UNITS | HELD_UNITS
                        ):
                            fail("workflow_unit_held", "This unit cannot be changed.")
                        if u.get("job_id") in await self.removed_outputs(w, [u], session=session):
                            fail("workflow_output_unavailable", "This unit's source was removed.")
                        fields = (
                            policy()
                            .OfficialSaveItemIn.model_validate(i["fields"])
                            .model_dump()
                        )
                        policy()._require_save_ready_item(fields, index=0)
                        assignment = await self.resolve_assignment(
                            fields, user, lane=u["lane"], session=session
                        )
                        u.update(fields=fields, assignment=assignment, state="reviewed")
                        bump(u)
                    c["state"] = "completed"
                elif action == "confirm":
                    selections = payload.get("items")
                    if (
                        not isinstance(selections, list)
                        or not 1 <= len(selections) <= 25
                        or not all(isinstance(i, dict) for i in selections)
                        or len({i.get("unit_id") for i in selections})
                        != len(selections)
                    ):
                        fail(
                            "workflow_payload_invalid",
                            "Choose distinct reviewed units.",
                            422,
                        )
                    if payload.get("reviewer_note") is not None and (
                        not isinstance(payload["reviewer_note"], str)
                        or len(payload["reviewer_note"]) > 1000
                    ):
                        fail(
                            "workflow_payload_invalid", "Review note is too long.", 422
                        )
                    for i in selections:
                        if set(i) != {
                            "unit_id",
                            "expected_unit_version",
                            "expected_output_version",
                        }:
                            fail(
                                "workflow_payload_invalid",
                                "Invalid confirmation unit.",
                                422,
                            )
                        u = self.unit(w, i["unit_id"])
                        self.expect(u, i["expected_unit_version"])
                        if u["state"] != "reviewed":
                            fail(
                                "workflow_unit_held",
                                "Select reviewed, uncommitted units only.",
                            )
                        if u["output_version"] != i["expected_output_version"]:
                            fail(
                                "workflow_version_conflict",
                                "Output changed before confirmation.",
                            )
                        await self.validate_unit(w, u, user, session)
                    c["plan"] = deepcopy(selections)
                    # Only the note's presence, hash and length are kept, as the plain route does: the raw text
                    # (which may name anyone) is never stored in the command or the saved record.
                    c["reviewer_note_metadata"] = policy()._private_text_metadata("reviewer_note", payload.get("reviewer_note"))
                    for i in selections:
                        u = self.unit(w, i["unit_id"])
                        u.update(state="pending", command_id=c["request_id"])
                        # The reviewed version remains the immutable plan basis.
                else:
                    await self.cancel(w, c, payload, session)
                    c["state"] = "completed"
            except (HTTPException, ValidationError) as exc:
                # A committed negative receipt, before any unit execution, is
                # positive no-official-effect evidence for this command only.
                w = untouched
                c.update(
                    state="rejected",
                    outcomes=[],
                    error_code=refusal_code(exc, "workflow_input_rejected"),
                )
            w["command_count"] += 1
            await self.persist(w, session)
            await self.db[COMMANDS].insert_one(c, session=session)
            return c, True

        c, fresh = await self.transaction(claim)
        if fresh and c["state"] == "running" and action in {"generate", "clarify"}:
            await self.generate(workflow_id, c, request, user)
        elif fresh and c["state"] == "running" and action == "confirm":
            await self.apply_plan(workflow_id, c, user)
        result = await self.response(workflow_id, user, c)
        from core import paywall_gate
        if fresh and (result.get("command") or {}).get("state") == "rejected" and (
                result["command"].get("error_code") == paywall_gate.FREE_PERIOD_READ_ONLY):
            # Refused, nothing written, because the workspace is read-only after its free period: answered as every
            # other write there is (403, its words, its code in X-Refusal-Code), with the receipt. A 200 hid the
            # refusal behind a generic receipt. Only the request that ran the command answers 403: the same request
            # sent again answers its stored receipt, as any replay does: by then the workspace may be paid for, and a
            # 403 would tell it again that it is read-only.
            raise ReadOnlyRejection(result)
        return result

    async def validate_unit(self, w, u, user, session):
        await current_actor(self.db, user, lane=u["lane"], session=session)
        p = policy()
        job = await self.db.ai_draft_jobs.find_one(
            {
                "id": u["job_id"],
                "workflow_id": w["id"],
                "user_id": w["user_id"],
                "barn_id": w["barn_id"],
            },
            session=session,
        )
        from core.ai_original_sources import _removed
        if (not job or job["status"] != "draft_ready" or _removed(job)
                or job.get("review_status") in p.TERMINAL_REVIEW_STATES):
            fail("workflow_output_unavailable", "The output is no longer ready.")
        p._require_output_version(job, u["output_version"])
        if job["source_type"] not in p.AI_OFFICIAL_SAVE_SOURCE_TYPES.get(
            u["lane"], set()
        ):
            fail(
                "workflow_lane_unavailable",
                "This source cannot use that destination.",
                422,
            )
        source = await self.db.ai_draft_sources.find_one(
            {"id": job["source_id"], "user_id": w["user_id"], "barn_id": w["barn_id"]},
            session=session,
        )
        if not source or _removed(source):
            fail("workflow_source_unavailable", "Source provenance is unavailable.")
        sha = (
            job.get("source_sha256")
            or source.get("verified_sha256")
            or (
                source.get("sha256") if source.get("status") == "inline_ready" else None
            )
        )
        if not re.fullmatch(r"[a-f0-9]{64}", str(sha or "")):
            fail(
                "workflow_source_unavailable",
                "Verified source checksum is unavailable.",
            )
        p._require_save_ready_item(u["fields"], index=0)
        from core import ai_review_provenance as provenance
        if provenance.enabled():
            needed = provenance.clarifications(u["lane"], u["fields"])
            if needed:
                raise HTTPException(422, {"code": "workflow_clarification_required",
                    "message": "Clarify this item before saving.", "clarifications": needed})
        assignment = await self.resolve_assignment(
            u["fields"], user, lane=u["lane"], session=session
        )
        if assignment != u.get("assignment"):
            fail(
                "workflow_assignee_changed",
                "The selected assignment changed. Refresh and review it again.",
            )
        return job, sha

    async def resolve_assignment(self, fields, user, *, lane, session):
        """Existing staff-manager authority, with a fresh scoped target check.

        The private extraction is never an authorization source. The explicit
        review payload chooses a person, role, or no assignment. Target account
        reads share the unit transaction, but do not lock unrelated user writers.
        """
        person = fields.get("assigned_user_id")
        role = fields.get("assigned_role")
        if not person and not role:
            return None
        actor = await current_actor(self.db, user, lane=lane, session=session)
        if lane != "work_task_repair" or not (
            can(actor, "staff:read") and can(actor, "staff:write")
        ):
            fail(
                "workflow_assignment_unavailable",
                "Choose an authorized assignment or explicitly leave the ticket unassigned.",
                403,
            )
        if role and role not in STAFF_ASSIGNMENT_TARGET_ROLES:
            fail(
                "workflow_assignment_unavailable",
                "Choose an available staff role.",
                422,
            )
        if not person:
            return {"kind": "role", "role": role}
        from routes.backlog import _staff_user_lookup

        # Reuse the existing directory's exact barn/role membership semantics;
        # the additional transaction read verifies current account availability.
        visible = await _staff_user_lookup(self.db, actor, person)
        target = await self.db.users.find_one(
            {
                "id": person,
                "barn_id": resolve_barn_id(actor),
                "role": {"$in": sorted(STAFF_ASSIGNMENT_TARGET_ROLES)},
            },
            {
                "_id": 0,
                "id": 1,
                "barn_id": 1,
                "full_name": 1,
                "role": 1,
                "disabled": 1,
                "active": 1,
                "is_active": 1,
                "deleted_at": 1,
                "status": 1,
                "account_status": 1,
            },
            session=session,
        )
        if (
            not visible
            or not target
            or target.get("disabled")
            or target.get("deleted_at")
            or target.get("active") is False
            or target.get("is_active") is False
            or any(
                str(target.get(k, "")).strip().lower()
                in {
                    "disabled",
                    "suspended",
                    "deleted",
                    "inactive",
                    "deactivated",
                    "archived",
                }
                for k in ("status", "account_status")
            )
            or (role and role != target["role"])
        ):
            fail(
                "workflow_assignee_changed",
                "The selected staff member is no longer available.",
            )
        # Resolved role/readable identity is part of the reviewed unit version.
        # No email, account flags, or other private directory fields are exposed.
        fields["assigned_role"] = target["role"]
        return {
            "kind": "person",
            "user_id": person,
            "role": target["role"],
            "display_name": target.get("full_name") or "Staff member",
            "basis_version": digest(target),
        }

    async def cancel(self, w, c, payload, session):
        sources, units = payload.get("sources", []), payload.get("units", [])
        if (
            not isinstance(sources, list)
            or not isinstance(units, list)
            or not 1 <= len(sources) + len(units)
            or len(sources) > 16
            or len(units) > 25
            or not all(isinstance(x, dict) for x in sources + units)
        ):
            fail(
                "workflow_payload_invalid", "Choose bounded cancellation targets.", 422
            )
        # Validate the entire cancellation selection before creating any task.
        if len({x.get("source_slot_id") for x in sources}) != len(sources) or len(
            {x.get("unit_id") for x in units}
        ) != len(units):
            fail(
                "workflow_payload_invalid", "Choose distinct cancellation targets.", 422
            )
        for target in sources:
            if set(target) - {
                "source_slot_id",
                "expected_source_version",
                "generation_request_id",
            }:
                fail("workflow_payload_invalid", "Invalid cancellation target.", 422)
            row = self.source(w, target.get("source_slot_id"))
            self.expect(row, target.get("expected_source_version"))
            if (
                row.get("generation_request_id")
                and target.get("generation_request_id") != row["generation_request_id"]
            ):
                fail(
                    "workflow_generation_changed",
                    "Cancel the exact current generation attempt.",
                )
        for target in units:
            if set(target) != {"unit_id", "expected_unit_version"}:
                fail("workflow_payload_invalid", "Invalid cancellation unit.", 422)
            row = self.unit(w, target.get("unit_id"))
            if row["state"] not in TERMINAL_UNITS:
                self.expect(row, target.get("expected_unit_version"))
        for target in sources:
            if set(target) - {
                "source_slot_id",
                "expected_source_version",
                "generation_request_id",
            }:
                fail("workflow_payload_invalid", "Invalid cancellation target.", 422)
            s = self.source(w, target.get("source_slot_id"))
            self.expect(s, target.get("expected_source_version"))
            if (
                s.get("generation_request_id")
                and target.get("generation_request_id") != s["generation_request_id"]
            ):
                fail(
                    "workflow_generation_changed",
                    "Cancel the exact current generation attempt.",
                )
            s["state"] = "cancelled"
            s["cancel_request_id"] = c["request_id"]
            bump(s)
            # Cancel all uncommitted descendants under the same parent fence.
            for u in w["units"]:
                if u["source_slot_id"] == s["id"] and u["state"] not in TERMINAL_UNITS:
                    u["state"] = "cancelled"
                    bump(u)
            task = {
                "_id": w["id"]
                + ":"
                + s["id"]
                + ":"
                + str(s.get("generation_request_id") or c["request_id"]),
                "workflow_id": w["id"],
                "source_slot_id": s["id"],
                "barn_id": w["barn_id"],
                "user_id": w["user_id"],
                "job_id": s.get("job_id"),
                "generation_request_id": s.get("generation_request_id"),
                "state": "requested",
                "reason": "awaiting_settled_generation",
                "requested_at": now(),
                "updated_at": now(),
            }
            await self.db[CLEANUP].update_one(
                {"_id": task["_id"]},
                {"$setOnInsert": task},
                upsert=True,
                session=session,
            )
            c["outcomes"].append({"source_slot_id": s["id"], "state": "cancelled"})
        for target in units:
            if set(target) != {"unit_id", "expected_unit_version"}:
                fail("workflow_payload_invalid", "Invalid cancellation unit.", 422)
            u = self.unit(w, target["unit_id"])
            if u["state"] not in TERMINAL_UNITS:
                self.expect(u, target["expected_unit_version"])
                u["state"] = "cancelled"
                bump(u)
            c["outcomes"].append(
                {"unit_id": u["id"], "state": u["state"], "receipt": u.get("receipt")}
            )
        # A cancellation that wins the parent fence also durably stops the
        # corresponding save plan. This is safe even after process death:
        # unfinished units cannot later commit, completed receipts stay exact.
        stopped = {
            u.get("command_id")
            for u in w["units"]
            if u["state"] == "cancelled" and u.get("command_id")
        }
        for request_id in stopped:
            prior = await self.db[COMMANDS].find_one(
                {
                    "_id": command_key(w["id"], request_id),
                    "action": "confirm",
                    "state": "running",
                },
                session=session,
            )
            if not prior:
                continue
            seen = {o["unit_id"] for o in prior["outcomes"]}
            for selection in prior["plan"]:
                u = self.unit(w, selection["unit_id"])
                if u["id"] in seen:
                    continue
                state = u["state"]
                if state == "pending" and u.get("command_id") == request_id:
                    u["state"] = "reviewed"
                    u.pop("command_id", None)
                    bump(u)
                    state = "not_started"
                prior["outcomes"].append(
                    {"unit_id": u["id"], "state": state, "receipt": u.get("receipt")}
                )
            prior["state"] = (
                "partial"
                if any(o.get("receipt") for o in prior["outcomes"])
                else "cancelled"
            )
            prior["updated_at"] = now()
            await self.db[COMMANDS].replace_one(
                {"_id": prior["_id"]}, prior, session=session
            )

    async def generate(self, wid, c, request, user):
        context = {
            "coordinator": self,
            "workflow_id": wid,
            "source_slot_id": c["source_slot_id"],
            "request_id": c["request_id"],
        }
        try:
            await self.create_job(
                policy().DraftJobCreateIn.model_validate(c["draft_body"]),
                request,
                user,
                workflow_context=context,
            )
        except HTTPException as exc:
            # Before a job claim, only a concrete admission refusal is known to
            # have no extraction effect. Missing job after arbitrary failure is held.
            # FF-38-R013: an unconfigured provider refuses before any job claim.
            known_refusal = isinstance(exc.detail, dict) and exc.detail.get("code") == "ai_provider_not_configured"
            receipt_refusal_code = exc.detail.get("code") if isinstance(exc.detail, dict) else None
            receipt_refused = receipt_refusal_code in ("receipt_review_required", "receipt_budget_exhausted")
            if exc.status_code in {400, 404, 409, 422, 429} or known_refusal or receipt_refused:

                async def reject(session):
                    if receipt_refused:
                        # Settle only the owned, unstarted generation. Public readback still requires current access.
                        scope = {"user_id": user["id"], "barn_id": resolve_barn_id(user)}
                        w = await self.db[WORKFLOWS].find_one({"_id": wid, **scope}, session=session)
                        if not w:
                            return
                        current = await self.db[COMMANDS].find_one({
                            "_id": command_key(wid, c["request_id"]), **scope, "workflow_id": wid,
                            "request_id": c["request_id"], "source_slot_id": c["source_slot_id"],
                            "request_sha256": c["request_sha256"], "state": "running",
                        }, session=session)
                        if not current or not current.get("before_generation"):
                            return
                        s = self.source(w, c["source_slot_id"])
                        if (s.get("generation_request_id") != c["request_id"] or not s.get("generation_in_flight")
                                or s["state"] not in {"running", "cancelled"} or s.get("job_id")
                                or s["attempt_count"] != current["before_generation"]["attempt_count"] + 1
                                or await self.db.ai_draft_jobs.find_one({
                                    "workflow_id": wid, "workflow_source_slot_id": s["id"],
                                    "workflow_generation_request_id": c["request_id"]}, {"_id": 1}, session=session)):
                            return
                    else:
                        w = await self.load(wid, user, session=session)
                        s = self.source(w, c["source_slot_id"])
                        current = await self.db[COMMANDS].find_one({"_id": c["_id"]}, session=session)
                        if current["state"] != "running" or s.get("job_id"):
                            return
                    s["generation_in_flight"] = False
                    if receipt_refused and s["state"] == "cancelled":
                        # The cancellation owns the visible state and its generation identity.
                        s["attempt_count"] = current["before_generation"]["attempt_count"]
                    elif receipt_refused:
                        s.update(current["before_generation"])
                    elif s["state"] != "cancelled":
                        s["state"] = "failed"
                    bump(s)
                    current.update(
                        state="rejected",
                        error_code=receipt_refusal_code if receipt_refused else "generation_admission_refused",
                        updated_at=now(),
                    )
                    await self.persist(w, session)
                    await self.db[COMMANDS].replace_one(
                        {"_id": c["_id"]}, current, session=session
                    )

                await self.transaction(reject)
            # A failed/unknown extraction publishes its exact job outcome in the
            # completion callback; never dispatch another request here.
        except Exception:
            # Keep the durable command/job held; a missing final acknowledgment
            # is not a proof of failure and must not authorize generation retry.
            return

    async def insert_job(self, context, job, user):
        async def insert(session):
            w = await self.load(context["workflow_id"], user, session=session)
            s = self.source(w, context["source_slot_id"])
            if (
                s["state"] != "running"
                or s["generation_request_id"] != context["request_id"]
            ):
                fail(
                    "workflow_generation_cancelled",
                    "This generation was cancelled before dispatch.",
                )
            job.update(
                workflow_id=w["id"],
                workflow_source_slot_id=s["id"],
                workflow_generation_request_id=context["request_id"],
            )
            await self.db.ai_draft_jobs.insert_one(job, session=session)
            s["job_id"] = job["id"]
            bump(s)
            await self.persist(w, session)

        await self.transaction(insert)

    async def finish_job(self, context, job, update, user):
        async def finish(session):
            # Result publication is fenced even when the actor lost access after
            # dispatch. Do not publish into a revoked actor's actionable workflow.
            w = await self.db[WORKFLOWS].find_one(
                {
                    "_id": context["workflow_id"],
                    "user_id": user["id"],
                    "barn_id": resolve_barn_id(user),
                },
                session=session,
            )
            if not w:
                fail("workflow_missing", "Workflow outcome requires reconciliation.")
            s = self.source(w, context["source_slot_id"])
            current = await self.db[COMMANDS].find_one(
                {"_id": command_key(w["id"], context["request_id"])}, session=session
            )
            if current["state"] != "running":
                stored = await self.db.ai_draft_jobs.find_one(
                    {"id": job["id"], "workflow_id": w["id"]}, session=session
                )
                return {
                    k: stored[k]
                    for k in (
                        "status",
                        "draft_result",
                        "error_code",
                        "failure_category",
                        "updated_at",
                        "completed_at",
                        "source_sha256",
                    )
                    if k in stored
                }
            try:
                await current_actor(self.db, user, session=session)
                authorized = True
            except HTTPException:
                authorized = False
            obsolete = (
                s["state"] == "cancelled"
                or s["generation_request_id"] != context["request_id"]
                or not authorized
            )
            effective = deepcopy(update)
            if obsolete:
                effective["status"] = "workflow_obsolete"
                effective["workflow_late_outcome"] = update["status"]
            await self.db.ai_draft_jobs.update_one(
                {"id": job["id"], "workflow_id": w["id"]},
                {"$set": effective},
                session=session,
            )
            s["generation_in_flight"] = False
            s["provider_unknown"] = update["status"] == "extraction_outcome_unknown"
            if obsolete:
                s["state"] = "obsolete"
                current["state"] = "cancelled"
            elif update["status"] == "extraction_outcome_unknown":
                s["state"] = "outcome_unknown"
                current["state"] = "outcome_unknown"
            elif update["status"] == "draft_ready":
                s["state"] = "ready"
                current["state"] = "completed"
                self.add_candidates(w, s, {**job, **update})
            elif update["status"] == "draft_needs_manual_review":
                s["state"] = "manual_review"
                current["state"] = "completed"
            else:
                s["state"] = "failed"
                current["state"] = "rejected"
            bump(s)
            current["updated_at"] = now()
            current["outcomes"] = [
                {"source_slot_id": s["id"], "job_id": job["id"], "state": s["state"]}
            ]
            await self.persist(w, session)
            await self.db[COMMANDS].replace_one(
                {"_id": current["_id"]}, current, session=session
            )
            return effective

        return await self.transaction(finish)

    def add_candidates(self, w, s, job):
        result = job.get("draft_result") or {}
        candidates = []
        if (
            job["source_type"]
            in policy().AI_OFFICIAL_SAVE_SOURCE_TYPES["inventory_supply"]
        ):
            candidates.extend(
                ("inventory_supply", x)
                for x in result.get("draft_inventory_candidates", [])
                if isinstance(x, (dict, str))
            )
        if (
            job["source_type"]
            in policy().AI_OFFICIAL_SAVE_SOURCE_TYPES["work_task_repair"]
        ):
            work = (
                list(result.get("draft_tasks") or [])
                + list(result.get("draft_work_ticket_candidates") or [])
                + list(
                    (result.get("draft_training_note") or {}).get("follow_up_tasks")
                    or []
                )
            )
            work += [
                r
                for r in result.get("draft_records", [])
                if isinstance(r, dict)
                and any(
                    k in str(r.get("type") or r.get("category") or "").lower()
                    for k in ("task", "repair", "work")
                )
            ]
            candidates.extend(
                ("work_task_repair", x) for x in work if isinstance(x, (dict, str))
            )
        if len(w["units"]) + len(candidates) > 100:
            # Do not silently select/truncate proposals. Raw output remains
            # private and the source is held for manual review.
            s["state"] = "manual_review"
            s["candidate_limit_exceeded"] = True
            return
        for index, (lane, value) in enumerate(candidates):
            raw = value if isinstance(value, dict) else {"name": value}
            fields = {
                k: deepcopy(v)
                for k, v in raw.items()
                if k in policy().OfficialSaveItemIn.model_fields
            }
            fields["name"] = str(
                raw.get("name")
                or raw.get("item_name")
                or raw.get("title")
                or raw.get("task")
                or raw.get("summary")
                or ""
            )[:180]
            fields["review_status"] = "needs_review"
            if "source_confidence" not in fields:
                fields["source_confidence"] = raw.get("confidence")
            from core import ai_review_provenance as provenance
            tracked = provenance.enabled()
            if tracked:
                fields = provenance.initial_fields(job["source_type"], lane, fields)
            u = {
                "id": "ai_unit_" + uuid.uuid4().hex,
                "source_slot_id": s["id"],
                "job_id": job["id"],
                "output_version": policy()._output_version(job),
                "lane": lane,
                "fields": fields,
                "state": "needs_review",
                "receipt": None,
                "source_item_index": index,
            }
            if tracked:
                u["provenance"] = provenance.candidate_provenance(job, raw, lane)
            bump(u)
            w["units"].append(u)

    async def apply_plan(self, wid, c, user):
        for selected in c["plan"]:

            async def apply(session):
                w = await self.load(wid, user, session=session)
                command = await self.db[COMMANDS].find_one(
                    {"_id": c["_id"]}, session=session
                )
                u = self.unit(w, selected["unit_id"])
                if command["state"] != "running":
                    return False
                if u["state"] != "pending" or u.get("command_id") != c["request_id"]:
                    command["state"] = "partial" if command["outcomes"] else "cancelled"
                    command["outcomes"].append(
                        {
                            "unit_id": u["id"],
                            "state": u["state"],
                            "receipt": u.get("receipt"),
                        }
                    )
                    await self.finish_plan(w, command, session)
                    return False

                async def refused(exc):
                    u["state"] = "conflict"
                    bump(u)
                    command["state"] = "partial" if command["outcomes"] else "rejected"
                    command["error_code"] = refusal_code(exc, "workflow_unit_rejected")
                    command["outcomes"].append(
                        {
                            "unit_id": u["id"],
                            "state": "conflict",
                            "official_records_written": False,
                        }
                    )
                    await self.finish_plan(w, command, session)
                    return False

                try:
                    self.expect(u, selected["expected_unit_version"])
                    job, sha = await self.validate_unit(w, u, user, session)
                except HTTPException as exc:
                    return await refused(exc)
                try:
                    receipt = await self.write_unit(w, u, job, sha, command, user, session)
                except PreWriteRefusal as pre_write:
                    # The save's own recheck refused it (the free period ended after validation, say) before it wrote
                    # anything: settled as a refusal at validation is, not left running.
                    return await refused(pre_write.refusal)
                u.update(state=receipt["state"], receipt=receipt)
                bump(u)
                command["outcomes"].append(
                    {"unit_id": u["id"], "state": u["state"], "receipt": receipt}
                )
                if len(command["outcomes"]) == len(command["plan"]):
                    command["state"] = "completed"
                await self.finish_plan(w, command, session)
                return command["state"] == "running"

            try:
                if not await self.transaction(apply):
                    break
            except Exception:
                # A lost commit acknowledgment may already have written this
                # unit. Do not relabel it failed or advance the next unit.
                break

    async def finish_plan(self, w, c, session):
        if c["state"] != "running":
            # Only a committed stop can release units positively never begun.
            # FF-38-R012: each released item gets its own outcome, so the
            # receipt accounts for every planned item.
            recorded = {o.get("unit_id") for o in c.get("outcomes") or []}
            for u in w["units"]:
                if u.get("command_id") == c["request_id"] and u["state"] == "pending":
                    u["state"] = "reviewed"
                    u.pop("command_id", None)
                    bump(u)
                    if u["id"] not in recorded:
                        c.setdefault("outcomes", []).append({
                            "unit_id": u["id"], "state": "not_started", "receipt": None,
                            "official_records_written": False,
                        })
        c["updated_at"] = now()
        await self.persist(w, session)
        await self.db[COMMANDS].replace_one({"_id": c["_id"]}, c, session=session)

    async def write_unit(self, w, u, job, source_hash, command, user, session):
        try:
            user = await current_actor(self.db, user, lane=u["lane"], session=session)
        except HTTPException as refusal:
            raise PreWriteRefusal(refusal) from refusal   # its first step, so nothing is written yet
        p = policy()
        item = u["fields"]
        lane = u["lane"]
        stamp = now()
        target = p.AI_OFFICIAL_SAVE_COLLECTIONS[lane]
        await self.db[p.AI_SAVE_LOCK_COLLECTION].update_one(
            {"_id": f"{w['barn_id']}:{lane}"},
            {"$set": {"updated_at": stamp}, "$inc": {"revision": 1}},
            upsert=True,
            session=session,
        )
        duplicate_key = "|".join(
            [
                lane,
                p._normalized_text(item.get("name") or item.get("title")),
                p._normalized_text(item.get("category")),
                p._normalized_text(
                    item.get("storage_location") or item.get("due_date")
                ),
            ]
        )
        duplicate = await self.db[target].find_one(
            {
                "barn_id": w["barn_id"],
                "ai_duplicate_key": duplicate_key,
                "deleted_at": None,
                # An archived inventory item no longer blocks saving it again (FF-24-R006).
                **({"archived_at": {"$exists": False}} if target == "inventory" else {}),
            },
            {"_id": 0, "id": 1},
            session=session,
        )
        receipt = {
            "id": "wf_receipt_" + uuid.uuid4().hex,
            "command_id": command["request_id"],
            "unit_id": u["id"],
            "source_slot_id": u["source_slot_id"],
            "job_id": job["id"],
            "source_id": job["source_id"],
            "output_version": u["output_version"],
            "unit_version": u["version"],
            "request_sha256": command["request_sha256"],
            "lane": lane,
            "completed_at": stamp,
            "state": "duplicate_skipped" if duplicate else "completed",
            "official_records_written": not bool(duplicate),
        }
        if duplicate:
            receipt["existing_record_id"] = duplicate["id"]
        else:
            base = {
                "id": "ai_save_" + uuid.uuid4().hex,
                "barn_id": w["barn_id"],
                "ai_assisted": True,
                "ai_official_save_lane": lane,
                "ai_duplicate_key": duplicate_key,
                "source_draft_job_id": job["id"],
                "source_id": job["source_id"],
                "source_type": job["source_type"],
                "source_hash": source_hash,
                "reviewed_output_version": u["output_version"],
                "reviewed_request_sha256": command["request_sha256"],
                "reviewed_item_index": u["source_item_index"],
                "reviewer_user_id": user["id"],
                "reviewer_role": user["role"],
                # A command confirmed before the note was hashed at confirmation still holds the raw note.
                **(command.get("reviewer_note_metadata")
                   or p._private_text_metadata("reviewer_note", command.get("reviewer_note"))),
                "created_at": stamp,
                "updated_at": stamp,
                "deleted_at": None,
                "review_status": "official_saved",
                "source_workflow_id": w["id"],
                "source_workflow_unit_id": u["id"],
            }
            record = {**base, **official_values(lane, item)}
            from core import ai_review_provenance as provenance
            if provenance.enabled():
                record.update(provenance.record_fields(lane, u, user["id"], stamp))
            await self.db[target].insert_one(record, session=session)
            await self.db.ai_draft_jobs.update_one(
                {"id": job["id"], "workflow_id": w["id"]},
                {
                    "$set": {"official_records_written": True},
                    "$inc": {"workflow_saved_record_count": 1},
                },
                session=session,
            )
            receipt["saved_record"] = {
                "id": record["id"],
                "collection": target,
                "name": item["name"],
            }
        await self.db.ai_draft_reviews.insert_one(
            {
                "id": receipt["id"],
                "workflow_id": w["id"],
                "unit_id": u["id"],
                "job_id": job["id"],
                "barn_id": w["barn_id"],
                "user_id": user["id"],
                "action": "workflow_unit_save",
                "receipt": deepcopy(receipt),
                "created_at": stamp,
            },
            session=session,
        )
        return receipt
