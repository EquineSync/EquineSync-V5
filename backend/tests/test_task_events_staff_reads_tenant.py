"""Message and owner-update notices stay out of the staff timeline read and staff activity; task categories show there.

Both staff reads list the task engine's tenant, "default" (task_engine.py, ``horse_timeline`` and ``staff_activity``).
A notice is written by its own writer under that writer's tenant: core/message_notices.emit, and
core/owner_update_email.emit_care_update and emit_training_update. So a notice about a horse, sent or published by a
staff member, is on neither the horse's staff timeline nor that staff member's activity. Every task category the
engine writes, through the route that creates a task, still shows on both.

Each notice row here is the writer's own. What decides who receives it (the owner-update audiences, delivery) is
stubbed: it decides whether a notice is written, never which tenant it is stored under. The training writer also needs
its switch on. test_task_events_tenant_census.py lists every task_events writer and the tenant it stores.
In-process, on the real app and its database."""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone

import pytest

from core.auth import create_token

BARN = "barn_tenant_reads"
MGR, OWNER = "tr_mgr", "tr_owner"
HORSE = "h_tally"
READS = {"timeline": f"/api/horses/{HORSE}/timeline", "activity": f"/api/staff/{MGR}/activity"}
PUBLISHED = "2026-10-26T15:00:00+00:00"


def _headers(user_id: str, role: str):
    return {"Authorization": f"Bearer {create_token(user_id, role, BARN)}"}


def _seed(db):
    db.barns.insert_one({"id": BARN, "name": "Tenant Reads Barn", "status": "active", "timezone": "America/Denver"})
    for uid, role, name in ((MGR, "barn_manager", "Mia Manager"), (OWNER, "horse_owner", "Otto Owner")):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": name, "role": role,
                             "barn_id": BARN, "email_verified": True, "account_status": "active",
                             "role_status": "active", "minor_status": "adult"})
    db.horses.insert_one({"id": HORSE, "barn_id": BARN, "name": "Tally", "status": "active", "owner_id": OWNER,
                          "primary_owner_id": OWNER})


def _write(callback):
    """Runs a writer on its own Motor client against the app's database (as the app would, in its own request)."""
    import motor.motor_asyncio

    async def run():
        mongo = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await callback(mongo[os.environ["DB_NAME"]])
        finally:
            mongo.close()
    return asyncio.run(run())


def _read(client, read: str):
    response = client.get(READS[read], headers=_headers(MGR, "barn_manager"))
    assert response.status_code == 200, response.text
    return response.json()["items"]


def _kept_out(db, client, read: str, notice: str, tenant: str):
    row = db.task_events.find_one({"id": notice}, {"_id": 0})
    # Written by its writer: about the horse, by the staff member whose activity is read, under the writer's tenant.
    assert row and row["tenant_id"] == tenant and row["subject_horse_ids"] == [HORSE] and row["actor_user_id"] == MGR
    assert notice not in {item["id"] for item in _read(client, read)}


def _message_notice(monkeypatch):
    import notifications
    from core import message_notices

    async def no_dispatch(*_args, **_kwargs):
        return None
    monkeypatch.setattr(notifications, "dispatch_now", no_dispatch)
    message = {"id": "m-tally", "barn_id": BARN, "horse_id": HORSE, "from_user_id": MGR, "to_user_id": OWNER,
               "subject": "About Tally", "created_at": PUBLISHED}
    return _write(lambda db: message_notices.emit(db, message, {"full_name": "Mia Manager"}, audience=[OWNER]))


def _care_update_notice(monkeypatch):
    from core import owner_update_email as oue

    async def owner(*_args, **_kwargs):
        return [OWNER]
    monkeypatch.setattr(oue, "care_update_audience", owner)
    doc = {"id": "u-tally", "barn_id": BARN, "horse_id": HORSE, "kind": "routine", "visibility": "owner_facing",
           "status": "published", "author_user_id": MGR, "published_at": PUBLISHED, "audience_user_ids": [OWNER]}
    return _write(lambda db: oue.emit_care_update(db, doc, MGR))


def _training_update_notice(monkeypatch):
    from core import owner_update_email as oue

    async def owner(*_args, **_kwargs):
        return [OWNER]
    monkeypatch.setattr(oue, "training_update_audience", owner)
    monkeypatch.setenv("COMMS_FEATURES", f"{oue.FEATURE},dispatch_ledger")
    doc = {"id": "t-tally", "barn_id": BARN, "horse_id": HORSE, "superseded_by": None, "audience_user_ids": [OWNER],
           "revision": 1, "date": "2026-10-26", "text": "Worked.", "published_by_user_id": MGR,
           "delivery": {"notice": oue.TRAINING_NOTICE}, "published_at": PUBLISHED}
    return _write(lambda db: oue.emit_training_update(db, doc, MGR))


@pytest.mark.parametrize("read", sorted(READS))
def test_a_message_notice_stays_out_of_the_staff_read(client, isolated_app_database, monkeypatch, read):
    from core import message_notices
    _seed(isolated_app_database)
    notice = _message_notice(monkeypatch)
    _kept_out(isolated_app_database, client, read, notice, message_notices.TENANT)


@pytest.mark.parametrize("read", sorted(READS))
def test_a_care_owner_update_notice_stays_out_of_the_staff_read(client, isolated_app_database, monkeypatch, read):
    from core import owner_update_email as oue
    _seed(isolated_app_database)
    notice = _care_update_notice(monkeypatch)
    _kept_out(isolated_app_database, client, read, notice, oue.TENANT)


@pytest.mark.parametrize("read", sorted(READS))
def test_a_training_owner_update_notice_stays_out_of_the_staff_read(client, isolated_app_database, monkeypatch, read):
    from core import owner_update_email as oue
    _seed(isolated_app_database)
    notice = _training_update_notice(monkeypatch)
    _kept_out(isolated_app_database, client, read, notice, oue.TENANT)


@pytest.mark.parametrize("read", sorted(READS))
def test_every_task_category_still_shows_on_the_staff_read(client, isolated_app_database, read):
    from task_engine import CATEGORIES
    _seed(isolated_app_database)
    start = (datetime.now(timezone.utc) + timedelta(days=2)).replace(minute=0, second=0, microsecond=0)
    made = {}
    for hours, category in enumerate(CATEGORIES):
        body = {"title": f"Tally {category}", "category": category, "linked_horse_ids": [HORSE],
                "scheduled_at": (start + timedelta(hours=3 * hours)).isoformat()}
        created = client.post("/api/tasks", headers=_headers(MGR, "barn_manager"), json=body)
        assert created.status_code == 200, created.text
        made[created.json()["task"]["id"]] = category
    shown = {item["task_id"]: item["category"] for item in _read(client, read) if item.get("task_id") in made}
    assert shown == made   # each task's created event, under its own category
