"""FF-01-R003 / FF-01-AC003: GET /tasks can list a barn's open care visits, filtered before its limit.

The dashboard's care card asks for vet, farrier and rehab visits. The list used to sort every task oldest first and
cut at the limit before the card filtered, so a barn's routine work (feeds, turnouts, stall cleans) crowded the
visits out. "categories" and "open_only" are matched in the query, before the limit. open_only leaves out a stored
end state (completed, skipped, cancelled), and with no lower date bound an open visit overdue by its own rule
(task_engine._derive_status: past window_end, not completed) is never dropped for being old.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from core.auth import create_token

BARN = "ff01r003_barn"


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def _manager(db):
    uid = f"ff01r003_mgr_{uuid.uuid4().hex[:8]}"
    db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": "Ff Manager", "role": "barn_manager",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active"})
    return {"Authorization": f"Bearer {create_token(uid, 'barn_manager', BARN)}"}


def _task(task_id, category, when, *, status="scheduled", window_hours=2):
    return {"id": task_id, "tenant_id": "default", "barn_id": BARN, "title": f"Synthetic {task_id}", "category": category,
            "status": status, "scheduled_at": _iso(when), "window_start": _iso(when),
            "window_end": _iso(when + timedelta(hours=window_hours)), "linked_horse_ids": []}


def _seed(db, now):
    rows = []
    # A week of routine work, enough on its own to fill the default limit of 200 oldest-first.
    for day in range(7, 0, -1):
        for n in range(40):
            rows.append(_task(f"feed_{day}_{n}", "feed", now - timedelta(days=day, minutes=n), status="completed"))
    rows += [
        _task("farrier_overdue_old", "farrier", now - timedelta(days=12)),     # open, overdue for 12 days
        _task("vet_overdue_today", "vet", now - timedelta(hours=5)),           # open, overdue this morning
        _task("rehab_upcoming", "rehab", now + timedelta(days=2)),             # open, upcoming
        _task("vet_done", "vet", now - timedelta(days=1), status="completed"),
        _task("vet_cancelled", "vet", now + timedelta(days=1), status="cancelled"),
        _task("farrier_far_future", "farrier", now + timedelta(days=20)),
        # Open routine work inside the card's window: only "categories" keeps these out of a care-visit read.
        _task("feed_open_soon", "feed", now + timedelta(hours=3)),            # open, upcoming
        _task("turnout_overdue", "turnout", now - timedelta(hours=6)),        # open, overdue
    ]
    db.tasks.insert_many(rows)


def _read(client, headers, **params):
    response = client.get("/api/tasks", headers=headers, params=params)
    assert response.status_code == 200, response.text[:300]
    return {t["id"]: t["status"] for t in response.json()["items"]}


def test_open_care_visits_come_back_however_much_routine_work_the_barn_has(client, isolated_app_database):
    now = datetime.now(timezone.utc)
    headers = _manager(isolated_app_database)
    _seed(isolated_app_database, now)
    seen = _read(client, headers, categories="vet,farrier,rehab", open_only="true",
                 end=_iso(now + timedelta(days=7)), limit=200)
    assert seen == {"farrier_overdue_old": "overdue", "vet_overdue_today": "overdue", "rehab_upcoming": "scheduled"}


def test_without_the_filters_the_same_read_is_crowded_out_as_before(client, isolated_app_database):
    """The old dashboard read (a week back, every category, limit 200) for the same barn: no care visit at all."""
    now = datetime.now(timezone.utc)
    headers = _manager(isolated_app_database)
    _seed(isolated_app_database, now)
    seen = _read(client, headers, start=_iso(now - timedelta(days=7)), end=_iso(now + timedelta(days=7)), limit=200)
    assert not any(task_id.startswith(("vet", "farrier", "rehab")) for task_id in seen)


def test_open_only_is_applied_before_the_limit_even_when_closed_visits_alone_would_fill_it(client, isolated_app_database):
    now = datetime.now(timezone.utc)
    headers = _manager(isolated_app_database)
    _seed(isolated_app_database, now)
    # 220 closed vet visits older than everything else: oldest first, they alone would fill a limit of 200.
    isolated_app_database.tasks.insert_many([
        _task(f"vet_closed_{n}", "vet", now - timedelta(days=60, minutes=n), status="completed") for n in range(220)])
    seen = _read(client, headers, categories="vet,farrier,rehab", open_only="true",
                 end=_iso(now + timedelta(days=7)), limit=200)
    assert set(seen) == {"farrier_overdue_old", "vet_overdue_today", "rehab_upcoming"}


def test_categories_are_applied_before_the_limit_even_when_open_routine_work_alone_would_fill_it(client, isolated_app_database):
    now = datetime.now(timezone.utc)
    headers = _manager(isolated_app_database)
    _seed(isolated_app_database, now)
    # 220 open feed tasks older than every visit: oldest first, they alone would fill a limit of 200, and open_only
    # keeps them. Only "categories" in the query leaves room for the visits.
    isolated_app_database.tasks.insert_many([
        _task(f"feed_open_old_{n}", "feed", now - timedelta(days=30, minutes=n)) for n in range(220)])
    seen = _read(client, headers, categories="vet,farrier,rehab", open_only="true",
                 end=_iso(now + timedelta(days=7)), limit=200)
    assert set(seen) == {"farrier_overdue_old", "vet_overdue_today", "rehab_upcoming"}


def test_a_single_category_wins_over_categories(client, isolated_app_database):
    now = datetime.now(timezone.utc)
    headers = _manager(isolated_app_database)
    _seed(isolated_app_database, now)
    seen = _read(client, headers, category="rehab", categories="vet,farrier", limit=50)
    assert set(seen) == {"rehab_upcoming"}


def test_categories_and_open_only_change_nothing_for_existing_callers(client, isolated_app_database):
    now = datetime.now(timezone.utc)
    headers = _manager(isolated_app_database)
    _seed(isolated_app_database, now)
    # A single category still works as before, done visits included. A cancelled one is no work (G-091): it is left
    # out, and found when asked for by its status.
    seen = _read(client, headers, category="vet", limit=50)
    assert set(seen) == {"vet_overdue_today", "vet_done"}
    assert set(_read(client, headers, category="vet", status="cancelled", limit=50)) == {"vet_cancelled"}
    # open_only alone keeps every open task, any category.
    seen = _read(client, headers, open_only="true", limit=50)
    assert set(seen) == {"farrier_overdue_old", "vet_overdue_today", "rehab_upcoming", "farrier_far_future",
                         "feed_open_soon", "turnout_overdue"}
