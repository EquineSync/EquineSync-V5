"""A daily notice to the people who decide provider credentials while any wait (founder Q24-2, 15 Nov 2026: a waiting
check is overdue after 3 working days; the Q24 build plan, C2).

One in-app notice a day to each decider (``provider_credentials.DECIDER_ROLES``: platform and super admins, Q24-1)
while anything waits, with how many wait and how many are overdue. Nothing while the queue is empty or
``PROVIDER_FEATURES`` leaves out ``credentials``. In-app only: no email or text. A day is the platform's default zone
(``barn_clock.DEFAULT_TIMEZONE``); a unique marker per decider and day keeps it to one, across restarts and instances.

``run_tick`` is the one function the lifespan loop and the tests call, so the two can't drift.
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, Optional
from zoneinfo import ZoneInfo

from pymongo.errors import DuplicateKeyError

from core import provider_credentials as pc
from core.barn_clock import DEFAULT_TIMEZONE

logger = logging.getLogger(__name__)

MARKERS = "provider_credential_queue_notice_days"
LINK = "/admin/portal/credentials"
EVENT_TYPE = "provider_credential.queue_waiting"


def _title(waiting: int) -> str:
    return f"{waiting} provider credential{'s' if waiting != 1 else ''} waiting for review"


def _summary(waiting: int, overdue: int) -> str:
    if not overdue:
        return ("It isn't overdue yet." if waiting == 1 else "None is overdue yet.") + \
            " A check is overdue after 3 working days."
    if waiting == 1:
        return "It is overdue: waiting more than 3 working days."
    return f"{overdue} of them {'is' if overdue == 1 else 'are'} overdue: waiting more than 3 working days."


async def counts(db, now: datetime) -> Dict[str, int]:
    rows = await db[pc.COLLECTION].find({"status": pc.PENDING_REVIEW}, {"_id": 0, "status": 1, "created_at": 1,
                                                                       "waiting_since": 1}).to_list(5000)
    overdue = sum(1 for r in rows if pc.queue_age(r, now)["overdue"])
    return {"waiting": len(rows), "overdue": overdue}


async def run_tick(db, *, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Send today's notice to each decider who hasn't had it, if anything waits. Returns what it did."""
    if not pc.enabled():
        return {"skipped": "switch_off", "sent": 0}
    current = now or pc.now_utc()
    found = await counts(db, current)
    if not found["waiting"]:
        return {"skipped": "empty", "sent": 0, **found}
    day = current.astimezone(ZoneInfo(DEFAULT_TIMEZONE)).date().isoformat()
    # Every eligible decider, in id order, read a batch at a time from the cursor (no cap on how many are told).
    deciders = db.users.find({"platform_role": {"$in": list(pc.DECIDER_ROLES)},
                              "account_status": {"$nin": ["disabled", "deleted", "suspended", "closed", "inactive"]},
                              "status": {"$nin": ["disabled", "deleted", "suspended", "closed", "inactive"]},
                              "disabled": {"$ne": True}},
                             {"_id": 0, "id": 1}).sort("id", 1)
    from core import in_app_notices
    sent, failed = 0, []
    async for person in deciders:
        marker = f"{person['id']}:{day}"
        try:
            await db[MARKERS].insert_one({"_id": marker, "user_id": person["id"], "day": day,
                                          "waiting": found["waiting"], "overdue": found["overdue"],
                                          "created_at": pc.iso(current)})
        except DuplicateKeyError:
            continue   # already told today
        ts = pc.iso(current)
        # One notice per decider per day, keyed by a stable _id (the primary key, so it is unique and found by index)
        # and written with an upsert: if a write lands but its answer is lost (the marker is then freed below), the
        # next tick finds that notice instead of adding a second. ``id`` repeats it for the readers that use it.
        notice_id = f"{EVENT_TYPE}:{day}:{person['id']}"
        try:
            result = await in_app_notices.update_one(db, {"_id": notice_id}, {"$setOnInsert": {
                "id": notice_id, "user_id": person["id"], "event_id": f"{EVENT_TYPE}:{day}",
                "event_type": EVENT_TYPE, "category": "providers", "title": _title(found["waiting"]),
                "summary": _summary(found["waiting"], found["overdue"]), "link": LINK, "link_label": "Open the queue",
                "task_id": None, "subject_horse_ids": [], "occurred_at": ts, "read_at": None, "created_at": ts}},
                upsert=True)
            if getattr(result, "upserted_id", None) is not None:
                sent += 1   # a try that found today's notice already there wrote nothing new
        except BaseException as exc:
            # Free the day's marker so the next tick tries again. A cancelled task stops here; any other failure
            # moves on to the next decider and is reported once all have been tried, so the loop records it.
            try:
                await db[MARKERS].delete_one({"_id": marker})
            except Exception:  # noqa: BLE001 - never let the clean-up hide the failure it is cleaning up after
                logger.exception("Provider credential queue marker %s could not be freed", marker)
            if not isinstance(exc, Exception):
                raise
            logger.exception("Provider credential queue notice failed for %s", person["id"])
            failed.append(person["id"])
    if failed:
        raise RuntimeError(f"{len(failed)} provider credential queue notice(s) failed; {sent} sent")
    return {"sent": sent, "day": day, **found}


__all__ = ["run_tick", "counts", "MARKERS", "LINK", "EVENT_TYPE"]
