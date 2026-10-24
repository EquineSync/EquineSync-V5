"""Launch-safe starter reset.

This module intentionally does not create starter users, horses, invoices, medical
records, schedules, or other customer-visible records. The startup auto-seed uses
it on a database with no users, outside production, and the result is an empty
workspace that sends users through onboarding. The guarded `/api/seed` route
refuses the reset (R-487-D06, P01-E2).
"""
from __future__ import annotations

from datetime import datetime, timezone

from routes.backlog import BACKLOG_RESET_COLLECTIONS


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


async def run_seed(db):
    """Clear launch-workspace collections and create only a blank starter barn.
    The audit trail (``audit_log``) and the action records are never cleared.

    Since R-487-D06 the only caller is the startup auto-seed, which runs only on
    a database with no users (core/lifespan.py); the guarded ``/api/seed`` route
    refuses the reset until a maintenance boundary that stops other writers
    exists, because nothing here can prove which records predate a reset."""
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
    # workspace reset, so it must never be one of the reset collections. This
    # function writes no audit rows of its own: the first-boot auto-seed runs
    # without an actor, and the guarded /api/seed route refuses the reset
    # before any intent or outcome row (R-487-D06).
    if "audit_log" in reset_collections:  # pragma: no cover - a guard on the list above
        raise RuntimeError("the starter reset must not clear the audit trail")
    for collection in reset_collections:
        await db[collection].delete_many({})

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
