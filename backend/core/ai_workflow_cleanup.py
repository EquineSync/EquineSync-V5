"""Bounded durable consumer for cancellation's temporary provider File cleanup.

Only an exact workflow/source/generation journal is eligible. No broad File
inventory, source deletion, generation retry, or implicit quota reset occurs.
"""

import asyncio
import logging
import os
from datetime import datetime, timezone
from services.ai_file_cleanup import (
    JobFileCleanup,
    cleanup_projection,
    FILE_ID,
    AIFileCleanupConflict,
    AIFileCleanupStateError,
)
from core.ai_workflows import CLEANUP, WORKFLOWS, current_actor

logger = logging.getLogger(__name__)
PASS_LIMIT = 10
INTERVAL_SECONDS = 60


async def run_pass(db, extractor):
    if not getattr(extractor, "can_delete", extractor.configured)():
        return {"checked": 0, "attempted": 0, "provider_configured": False}
    tasks = (
        await db[CLEANUP]
        .find({"state": {"$in": ["requested", "scheduled", "held"]}})
        .sort("checked_at", 1)
        .limit(PASS_LIMIT)
        .to_list(PASS_LIMIT)
    )
    attempted = 0
    for task in tasks:
        state, reason = "held", "workflow_binding_unavailable"
        try:
            w = await db[WORKFLOWS].find_one(
                {
                    "_id": task["workflow_id"],
                    "user_id": task["user_id"],
                    "barn_id": task["barn_id"],
                }
            )
            slot = next(
                (
                    s
                    for s in (w or {}).get("sources", [])
                    if s["id"] == task["source_slot_id"]
                ),
                None,
            )
            if not slot:
                continue
            await current_actor(
                db, {"id": task["user_id"], "barn_id": task["barn_id"]}, background=True
            )
            same_generation = slot.get("generation_request_id") == task.get(
                "generation_request_id"
            )
            if same_generation and slot.get("generation_in_flight"):
                reason = "generation_in_use"
                continue
            if same_generation and slot.get("provider_unknown"):
                reason = "provider_outcome_unknown"
                continue
            job = await db.ai_draft_jobs.find_one(
                {
                    "id": task.get("job_id"),
                    "workflow_id": w["id"],
                    "workflow_source_slot_id": slot["id"],
                    "workflow_generation_request_id": task.get("generation_request_id"),
                    "user_id": task["user_id"],
                    "barn_id": task["barn_id"],
                }
            )
            if not job:
                state, reason = (
                    ("not_applicable", "generation_not_dispatched")
                    if not task.get("job_id")
                    else ("held", "job_unavailable")
                )
                continue
            if (
                job.get("status") in {"running", "extraction_outcome_unknown"}
                or job.get("workflow_late_outcome") == "extraction_outcome_unknown"
            ):
                reason = "provider_outcome_unknown_or_in_use"
                continue
            raw = job.get("provider_file_cleanup") or {}
            safe = cleanup_projection(job)
            if raw.get("status") == "confirmed_deleted":
                state, reason = "confirmed_deleted", "provider_delete_acknowledgment"
                continue
            if raw.get("status") == "not_applicable":
                state, reason = "not_applicable", "no_temporary_file"
                continue
            if not FILE_ID.fullmatch(str(raw.get("file_id", ""))):
                reason = "provider_file_identity_unknown"
                continue
            if not safe["retry_allowed"]:
                reason = (
                    "cleanup_attempt_limit"
                    if safe["attempt_count"] >= safe["attempt_limit"]
                    else "file_in_use_or_attempt_pending"
                )
                continue
            # A7 CAS and exact request identity arbitrate multiple consumers;
            # the ceiling counts persisted attempts, including uncertain ones.
            request_id = "scheduled_" + str(safe["attempt_count"] + 1)
            await db[CLEANUP].update_one(
                {"_id": task["_id"]},
                {"$set": {"state": "scheduled", "scheduled_request_id": request_id}},
            )
            attempted += 1
            result = await JobFileCleanup(db, job).attempt(
                request_id, extractor.delete_remote_file
            )
            outcome = cleanup_projection(result)
            state = (
                "confirmed_deleted"
                if outcome["status"] == "confirmed_deleted"
                else "scheduled" if outcome["retry_allowed"] else "held"
            )
            reason = (
                "provider_delete_acknowledgment"
                if state == "confirmed_deleted"
                else "cleanup_pending"
            )
        except (AIFileCleanupConflict, AIFileCleanupStateError):
            reason = "cleanup_reconciliation_required"
        except Exception:
            reason = "cleanup_authority_or_state_unavailable"
        finally:
            await db[CLEANUP].update_one(
                {"_id": task["_id"]},
                {
                    "$set": {
                        "state": state,
                        "reason": reason,
                        "checked_at": datetime.now(timezone.utc).isoformat(),
                    }
                },
            )
    return {"checked": len(tasks), "attempted": attempted, "provider_configured": True}


async def consume(db, extractor):
    # A restart consumes the durable queue, never resumes a generation or save.
    while True:
        try:
            await run_pass(db, extractor)
        except Exception:
            logger.warning("AI workflow cleanup pass remains pending")
        await asyncio.sleep(INTERVAL_SECONDS)


def enabled():
    return os.environ.get("DISABLE_AI_WORKFLOW_CLEANUP", "").strip().lower() not in {
        "1",
        "true",
        "yes",
    }
