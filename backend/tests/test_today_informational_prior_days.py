"""G-061: GET /tasks/today carries open work over from earlier barn days, never an informational task but a dose.

The read pulls "any overdue from prior days that aren't terminal" (task_engine.today_view). The watch's rule
(core/watch_glance.py, FF-48-R004, #682) is that an informational task is never overdue, due or next, and nothing
closes one on its own: it stays open until someone completes or skips it. Carried over, yesterday's notice sat on
every later Today, and on "Assigned to you", which reads the same day. It is listed on its own day's read. A dose is
the exception (the lead, 21 Dec 2026): a missed dose stays on Today until it is recorded, whatever its priority.

The clock the read uses (task_engine.now_utc) is pinned to one instant, and every time in the data is built from it on
the barn's clock. Real app, normal JWTs, real MongoDB.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

import task_engine
from core.auth import create_token

BARN = "g061_barn"
HORSE = "g061_horse"
ZONE = "America/Chicago"
# 10 am on the barn's clock, in winter (UTC-6).
NOW = datetime(2031, 1, 15, 10, 0, tzinfo=ZoneInfo(ZONE)).astimezone(timezone.utc)
TODAY = date(2031, 1, 15)
YESTERDAY = TODAY - timedelta(days=1)


@pytest.fixture
def world(isolated_app_database, monkeypatch):
    """A barn on ZONE, one horse, its manager's headers, and the read's clock pinned to NOW."""
    db = isolated_app_database
    monkeypatch.setattr(task_engine, "now_utc", lambda: NOW)
    db.barns.insert_one({"id": BARN, "name": "Synthetic barn", "status": "active", "timezone": ZONE})
    db.horses.insert_one({"id": HORSE, "barn_id": BARN, "name": "Synthetic horse", "status": "active"})
    uid = "g061_manager"
    db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": "Synthetic Manager",
                         "role": "barn_manager", "barn_id": BARN, "email_verified": True, "account_status": "active",
                         "role_status": "active"})
    return db, {"Authorization": f"Bearer {create_token(uid, 'barn_manager', BARN)}"}


def _task(db, task_id: str, day: date, hour: int, priority: str, status: str = "scheduled", category: str = "custom"):
    """A task as the engine stores it, at `hour` on `day` on the barn's clock (stored as a UTC instant), with the
    engine's default window: 30 minutes before to 120 after. Lateness is read from that window alone."""
    due = datetime.combine(day, time(hour), ZoneInfo(ZONE))
    stamp = task_engine.iso(due)
    db.tasks.insert_one({"id": task_id, "tenant_id": "default", "barn_id": BARN, "title": f"Synthetic {task_id}",
                         "category": category, "status": status, "scheduled_at": stamp, "linked_horse_ids": [HORSE],
                         "window_start": task_engine.iso(due - timedelta(minutes=30)),
                         "window_end": task_engine.iso(due + timedelta(minutes=120)),
                         "priority": priority, "created_at": stamp, "updated_at": stamp})


def _today(client, headers, **params):
    response = client.get("/api/tasks/today", headers=headers, params=params)
    assert response.status_code == 200, response.text[:300]
    body = response.json()
    return body, {task["id"]: group for group, tasks in body["groups"].items() for task in tasks}


def test_an_open_informational_task_from_the_barns_yesterday_is_not_on_todays_read(client, world):
    db, headers = world
    _task(db, "notice-yesterday", YESTERDAY, 15, "informational")
    body, listed = _today(client, headers)
    assert body["local_date"] == TODAY.isoformat()
    assert "notice-yesterday" not in listed
    assert body["counts"]["informational"] == 0


def test_the_same_task_is_listed_on_its_own_days_read(client, world):
    db, headers = world
    _task(db, "notice-yesterday", YESTERDAY, 15, "informational")
    noon = task_engine.iso(datetime.combine(YESTERDAY, time(12), ZoneInfo(ZONE)))
    body, listed = _today(client, headers, date=noon)
    assert body["local_date"] == YESTERDAY.isoformat()
    assert listed == {"notice-yesterday": "informational"}


def test_todays_informational_task_stays_in_the_informational_group_even_past_its_time(client, world):
    db, headers = world
    # 7 am's window closed at 9 am, and it is 10 am: as work it would read overdue; as a notice it stays a notice.
    _task(db, "notice-this-morning", TODAY, 7, "informational")
    _task(db, "notice-this-afternoon", TODAY, 15, "informational")
    body, listed = _today(client, headers)
    assert listed == {"notice-this-morning": "informational", "notice-this-afternoon": "informational"}
    assert body["counts"]["informational"] == 2


def test_open_work_from_yesterday_still_carries_forward_as_todays(client, world):
    db, headers = world
    _task(db, "feed-yesterday", YESTERDAY, 15, "standard")
    _task(db, "dose-yesterday", YESTERDAY, 16, "critical")
    body, listed = _today(client, headers)
    assert body["local_date"] == TODAY.isoformat()
    assert listed == {"feed-yesterday": "due_now", "dose-yesterday": "overdue_critical"}
    statuses = {t["id"]: t["status"] for tasks in body["groups"].values() for t in tasks}
    assert statuses == {"feed-yesterday": "overdue", "dose-yesterday": "overdue"}


def test_an_informational_dose_from_yesterday_stays_on_today_until_it_is_recorded(client, world):
    """Pins the exception to G-061's own rule: the dose stays and the plain notice goes. Main carries both over, so
    this fails there on the notice."""
    db, headers = world
    _task(db, "dose-notice-yesterday", YESTERDAY, 15, "informational", category="medication")
    _task(db, "notice-yesterday", YESTERDAY, 16, "informational")
    body, listed = _today(client, headers)
    assert listed == {"dose-notice-yesterday": "informational"}
    assert body["counts"]["informational"] == 1
