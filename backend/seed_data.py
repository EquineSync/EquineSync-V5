"""Launch-safe starter reset.

This module intentionally does not create starter users, horses, invoices, medical
records, schedules, or other customer-visible records. The guarded `/api/seed`
route uses this only when explicitly enabled outside production, and the result
is an empty workspace that sends users through onboarding.
"""
from __future__ import annotations

from datetime import datetime, timezone

from routes.backlog import BACKLOG_RESET_COLLECTIONS


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


async def _generation(db, collections):
    """R-487-D06: the reset's generation, captured before anything is deleted:
    each collection's highest existing ObjectId and the start time. Every delete
    is bounded by it, so a late or repeated delete never removes a record created
    after the reset started."""
    started = _iso_now()
    max_ids = {}
    for name in collections:
        row = await db[name].find_one({"_id": {"$type": "objectId"}}, {"_id": 1}, sort=[("_id", -1)])
        max_ids[name] = row["_id"] if row else None
    return started, max_ids


def _bounded(max_id, started):
    clauses = [
        {"_id": {"$not": {"$type": "objectId"}}, "created_at": {"$lt": started}},
        {"_id": {"$not": {"$type": "objectId"}}, "created_at": {"$exists": False}},
    ]
    if max_id is not None:
        clauses.insert(0, {"_id": {"$lte": max_id}})
    return {"$or": clauses}


async def run_seed(db):
    """Clear launch-workspace collections and create only a blank starter barn.
    The audit trail (``audit_log``) and the action records are never cleared, and
    only records that existed when the reset started are removed (R-487-D06)."""
    reset_collections = [
        "horses", "owners", "riders", "medications", "medication_logs",
        "feed_tasks", "vet_records", "farrier_history", "injuries", "wellness",
        "lessons", "training", "invoices", "messages", "service_requests",
        "incidents", "locations", "feed_templates", "inventory",
        "recurring_schedules", "staff_invites", "invites", "onboarding_progress",
        "events", "tasks", "task_templates", "task_completions", "task_events",
        "media", "owner_updates", *BACKLOG_RESET_COLLECTIONS,
    ]
    # R-487-02 (P01-E2, D-08): the audit trail is immutable and outlives a
    # workspace reset. The reset's own intent row is written before it runs and
    # its outcome after, so the trail must not be one of the reset collections.
    if "audit_log" in reset_collections:  # pragma: no cover - a guard on the list above
        raise RuntimeError("the starter reset must not clear the audit trail")
    started, max_ids = await _generation(db, reset_collections)
    for collection in reset_collections:
        await db[collection].delete_many(_bounded(max_ids[collection], started))

    await db.barns.update_one(  # F-25-3: the barn's one record
        {"id": "primary"},
        {"$set": {
            "id": "primary",
            "profile_in_barns": True,
            "name": "",
            "facility_type": "boarding",
            "disciplines": [],
            "address": "",
            "timezone": "America/New_York",
            "contact_email": "",
            "contact_phone": "",
            "logo_url": "",
            "banner_url": "",
            "created_at": _iso_now(),
            "updated_at": _iso_now(),
        }},
        upsert=True,
    )
    return {"ok": True, "starter_workspace": True, "records_created": 0}
