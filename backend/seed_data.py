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


def _proven_older(started: datetime) -> dict:
    """R-487-D06: reset membership is proven by each record's own age, never by a
    list read while writers run. A record is removed only when its ObjectId was
    generated in a second strictly before the reset started, or, for any other id
    type, its created_at (a string or a date) is before the start. A record created
    in the start second or later, from any process, and a record whose age cannot
    be proven (another id type with no created_at) is left in place and counted.
    Holds on a standalone server and a replica set alike (no snapshot read)."""
    from bson import ObjectId
    boundary = ObjectId.from_datetime(started.replace(microsecond=0))  # the smallest id of the start second
    return {"$or": [
        {"_id": {"$lt": boundary}},
        {"_id": {"$not": {"$type": "objectId"}}, "created_at": {"$lt": started.isoformat()}},
        {"_id": {"$not": {"$type": "objectId"}}, "created_at": {"$lt": started}},
    ]}


async def run_seed(db):
    """Clear launch-workspace collections and create only a blank starter barn.
    The audit trail (``audit_log``) and the action records are never cleared, and
    only records proven older than the reset's start are removed (R-487-D06); the
    count of records left in the collections is returned."""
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
    scope = _proven_older(datetime.now(timezone.utc))
    for collection in reset_collections:
        await db[collection].delete_many(scope)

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
    left = 0
    for collection in reset_collections:
        left += await db[collection].count_documents({})
    return {"ok": True, "starter_workspace": True, "records_created": 0, "records_left": left}
