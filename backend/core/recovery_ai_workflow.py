"""Bounded private UI state for the prospective workflow; no renewed approval."""

import re
from fastapi import HTTPException

FIELDS = {"workflowId", "title", "sources", "edits", "selectedUnitIds", "attempts"}
SCHEMA = "ai-workflow-v1"


def invalid():
    raise HTTPException(
        422,
        {
            "code": "recovery_schema_invalid",
            "message": "Invalid private workflow recovery input.",
        },
    )


def obj(value, allowed):
    if not isinstance(value, dict) or set(value) - set(allowed):
        invalid()


def validate(payload):
    from core.ai_workflows import Create, Command
    from routes.ai_assistant import OfficialSaveItemIn

    obj(payload, FIELDS)
    sources = payload.get("sources") or []
    if not isinstance(sources, list) or len(sources) > 16:
        invalid()
    for s in sources:
        obj(
            s,
            {
                "client_id",
                "label",
                "source_type",
                "source_text",
                "prompt",
                "attachment",
                "clarification",
            },
        )
        if "clarification" in s and (not isinstance(s["clarification"], str) or len(s["clarification"]) > 400):
            invalid()
        if s.get("attachment") is not None:
            obj(
                s["attachment"],
                {"name", "size", "type", "source_id", "sha256", "status", "origin", "manualSourceId"},
            )
            attachment = s["attachment"]
            if "origin" in attachment and attachment["origin"] != "gmail":
                invalid()
            if "manualSourceId" in attachment and (attachment.get("origin") != "gmail"
                    or not isinstance(attachment["manualSourceId"], str)
                    or not re.fullmatch(r"ai_src_[A-Za-z0-9_-]{1,72}", attachment["manualSourceId"])):
                invalid()
    edits = payload.get("edits") or {}
    if not isinstance(edits, dict) or len(edits) > 100:
        invalid()
    for edit in edits.values():
        obj(edit, {"version", "fields"})
        obj(edit.get("fields", {}), OfficialSaveItemIn.model_fields)
    selected = payload.get("selectedUnitIds") or []
    if (
        not isinstance(selected, list)
        or len(selected) > 25
        or not all(isinstance(x, str) and len(x) <= 100 for x in selected)
    ):
        invalid()
    attempts = payload.get("attempts") or {}
    if not isinstance(attempts, dict) or len(attempts) > 32:
        invalid()
    for attempt in attempts.values():
        obj(attempt, {"request_id", "action", "body", "workflow_id"})
        body = attempt.get("body")
        if not isinstance(body, dict) or body.get("request_id") != attempt.get(
            "request_id"
        ):
            invalid()
        try:
            if attempt.get("action") == "create":
                Create.model_validate(body)
            else:
                c = Command.model_validate(body)
                if c.action != attempt.get("action"):
                    invalid()
        except ValueError:
            invalid()


async def authorize(db, user, context):
    from core.ai_workflows import Coordinator, current_actor

    if context.get("source_version") != SCHEMA:
        invalid()
    await current_actor(db, user)
    record = context.get("record_id")
    if record != "new":
        await Coordinator(db).load(record, user)
