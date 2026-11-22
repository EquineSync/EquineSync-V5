"""FF-01-R003 (R003-2a): GET /tasks can return open work in urgency order before its limit, with a true count.

The lead (22 Nov 2026): "its server read orders by derived urgency before the limit, or pages in that order, with a
test of 200+ older in-progress visits plus one newer overdue visit", and "The "and N more" line on the care card".
And: "The count comes from the same query as the list, fence included, and a test shows the count and list agree
under the fence."

``order=urgency`` (with ``open_only``) ranks each row as task_engine._derive_status would, before the limit:
- a stored in_progress row is work in hand (1), even past its window;
- past ``window_end`` it is overdue (0);
- at or after ``window_start`` it is due (1);
- otherwise it is upcoming (2).
Ties go by ``scheduled_at``, then ``id``. ``matching`` counts every row of the same query; the existing ``total`` is
unchanged. Without ``order=urgency`` the list stays oldest first, as every other caller expects.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from core.auth import create_token

BARN = "ff01r003u_barn"
CARE = "vet,farrier,rehab"


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def _manager(db):
    uid = f"ff01r003u_mgr_{uuid.uuid4().hex[:8]}"
    db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": "Ff Manager", "role": "barn_manager",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active"})
    return uid, {"Authorization": f"Bearer {create_token(uid, 'barn_manager', BARN)}"}


def _task(task_id, category, when, *, status="scheduled", window_hours=2, horses=()):
    return {"id": task_id, "tenant_id": "default", "barn_id": BARN, "title": f"Synthetic {task_id}", "category": category,
            "status": status, "scheduled_at": _iso(when), "window_start": _iso(when),
            "window_end": _iso(when + timedelta(hours=window_hours)), "linked_horse_ids": list(horses)}


def _read(client, headers, **params):
    response = client.get("/api/tasks", headers=headers, params=params)
    assert response.status_code == 200, response.text[:300]
    return response.json()


def _urgent(client, headers, now, **extra):
    return _read(client, headers, categories=CARE, open_only="true", order="urgency",
                 end=_iso(now + timedelta(days=7)), **{"limit": 200, **extra})


def test_an_overdue_visit_comes_back_first_behind_200_older_visits_still_in_progress(client, isolated_app_database):
    now = datetime.now(timezone.utc)
    _, headers = _manager(isolated_app_database)
    # 210 rehab visits started weeks ago and never finished: in progress, never overdue, all older than the vet visit.
    isolated_app_database.tasks.insert_many([
        _task(f"rehab_started_{n:03d}", "rehab", now - timedelta(days=30, minutes=n), status="in_progress")
        for n in range(210)])
    isolated_app_database.tasks.insert_one(_task("vet_overdue_newer", "vet", now - timedelta(hours=5)))
    body = _urgent(client, headers, now)
    ids = [t["id"] for t in body["items"]]
    assert len(ids) == 200
    assert ids[0] == "vet_overdue_newer" and body["items"][0]["status"] == "overdue"
    assert body["matching"] == 211 and body["more"] is True


def test_urgency_order_is_overdue_then_due_or_in_hand_then_upcoming_each_in_time_order(client, isolated_app_database):
    now = datetime.now(timezone.utc)
    _, headers = _manager(isolated_app_database)
    same_time = now + timedelta(days=4)
    isolated_app_database.tasks.insert_many([
        _task("upcoming_later", "farrier", now + timedelta(days=3)),
        _task("overdue_newer", "vet", now - timedelta(hours=4)),
        _task("due_now", "rehab", now - timedelta(minutes=30)),                          # inside its window
        _task("in_hand_old", "rehab", now - timedelta(days=9), status="in_progress"),    # past its window, in hand
        _task("overdue_older", "farrier", now - timedelta(days=2)),
        _task("upcoming_b", "vet", same_time), _task("upcoming_a", "vet", same_time),   # a tie: by id
        _task("upcoming_soon", "vet", now + timedelta(days=1)),
    ])
    body = _urgent(client, headers, now)
    assert [t["id"] for t in body["items"]] == [
        "overdue_older", "overdue_newer", "in_hand_old", "due_now", "upcoming_soon", "upcoming_later",
        "upcoming_a", "upcoming_b"]
    assert [t["status"] for t in body["items"]][:4] == ["overdue", "overdue", "in_progress", "due"]
    assert body["matching"] == 8 and body["more"] is False


def _raw(task_id, category, scheduled_at, window_start=None, window_end=None, *, status="scheduled"):
    """A row with window times exactly as given: other formats, empty strings, or none at all."""
    row = {"id": task_id, "tenant_id": "default", "barn_id": BARN, "title": f"Synthetic {task_id}", "category": category,
           "status": status, "scheduled_at": scheduled_at, "linked_horse_ids": []}
    if window_start is not None:
        row["window_start"] = window_start
    if window_end is not None:
        row["window_end"] = window_end
    return row


def test_the_rank_matches_the_derived_status_at_the_boundaries_for_any_time_format(client, isolated_app_database, monkeypatch):
    """The clock is pinned far from today, 700 microseconds after the hour, so the server's own `now` (never the
    database's) decides. The boundaries are exact, and the window times come in several formats."""
    import task_engine
    now = datetime(2031, 3, 3, 12, 0, 0, 700, tzinfo=timezone.utc)
    monkeypatch.setattr(task_engine, "now_utc", lambda: now)
    _, headers = _manager(isolated_app_database)
    isolated_app_database.tasks.insert_many([
        _raw("upcoming", "vet", "2031-03-04T10:00:00+00:00", "2031-03-04T10:00:00+00:00", "2031-03-04T12:00:00+00:00"),
        _raw("empty_windows", "vet", "2031-03-04T09:00:00+00:00", "", ""),                        # upcoming
        _raw("no_windows", "rehab", "2031-03-04T08:00:00+00:00"),                                  # upcoming
        _raw("in_hand_later", "rehab", "2031-03-05T09:00:00+00:00", "2031-03-05T09:00:00+00:00",
             "2031-03-05T11:00:00+00:00", status="in_progress"),                                  # in hand
        _raw("starts_now", "farrier", "2031-03-03T12:00:00+00:00", "2031-03-03T12:00:00+00:00",
             "2031-03-03T14:00:00+00:00"),                                                         # due: at window_start
        _raw("naive_due", "vet", "2031-03-03T11:30:00", "2031-03-03T11:30:00", "2031-03-03T13:30:00"),
        # Its window opened at 17:00 +05:30 (11:30 UTC): due, though "17:00" sorts after "12:00" as text.
        _raw("offset_due", "rehab", "2031-03-03T11:45:00+00:00", "2031-03-03T17:00:00+05:30", "2031-03-03T19:00:00+05:30"),
        _raw("ends_now", "vet", "2031-03-03T07:00:00+00:00", "2031-03-03T10:00:00+00:00",
             "2031-03-03T12:00:00+00:00"),                                                         # due: not past its end
        _raw("overdue_z", "farrier", "2031-03-03T09:00:00Z", "2031-03-03T09:00:00Z", "2031-03-03T11:00:00Z"),
        # 16:00 at +05:30 is 10:30 UTC: overdue, though its text sorts after "12:00".
        _raw("overdue_offset", "vet", "2031-03-03T08:30:00+00:00", "2031-03-03T14:00:00+05:30",
             "2031-03-03T16:00:00+05:30"),
    ])
    body = _urgent(client, headers, now)
    got = [(t["id"], t["status"]) for t in body["items"]]
    assert got == [
        ("overdue_offset", "overdue"), ("overdue_z", "overdue"),
        ("ends_now", "due"), ("naive_due", "due"), ("offset_due", "due"), ("starts_now", "due"),
        ("in_hand_later", "in_progress"),
        ("no_windows", "scheduled"), ("empty_windows", "scheduled"), ("upcoming", "scheduled")]
    assert body["matching"] == 10
    assert not [k for t in body["items"] for k in t if k.startswith("_urgency")]   # the rank stays inside the server


def test_a_status_filter_after_the_limit_gives_no_count_and_a_zero_limit_is_not_an_error(client, isolated_app_database):
    """`status` filters after the limit, so a count of the query would not be a count of the list: none is given."""
    now = datetime.now(timezone.utc)
    _, headers = _manager(isolated_app_database)
    isolated_app_database.tasks.insert_many([
        _task("overdue", "vet", now - timedelta(hours=4)), _task("upcoming", "vet", now + timedelta(days=1))])
    body = _urgent(client, headers, now, status="overdue")
    assert [t["id"] for t in body["items"]] == ["overdue"]
    assert "matching" not in body and "more" not in body
    body = _urgent(client, headers, now, limit=0)
    assert [t["id"] for t in body["items"]] == ["overdue"]
    assert body["matching"] == 2 and body["more"] is True


def test_a_page_larger_than_one_database_document_still_comes_back(client, isolated_app_database):
    """CodeRabbit (#1669): a single result document is capped at 16 MiB, and notes have no length cap. 20 visits with
    about 0.9 MiB of notes each (about 18 MiB in all) must still be read, ranked and counted."""
    now = datetime.now(timezone.utc)
    _, headers = _manager(isolated_app_database)
    notes = "n" * (900 * 1024)
    isolated_app_database.tasks.insert_many([
        {**_task(f"heavy_{n:02d}", "vet", now - timedelta(hours=3, minutes=n)), "notes": notes} for n in range(20)])
    body = _urgent(client, headers, now)
    assert [t["id"] for t in body["items"]] == [f"heavy_{n:02d}" for n in range(19, -1, -1)]   # overdue, oldest first
    assert body["matching"] == 20 and body["more"] is False
    assert all(len(t["notes"]) == len(notes) for t in body["items"])


def test_a_barn_with_no_open_visits_says_none_and_counts_none(client, isolated_app_database):
    """One read gives the page and the count; with nothing matched both are empty, never an error or a guess."""
    now = datetime.now(timezone.utc)
    _, headers = _manager(isolated_app_database)
    body = _urgent(client, headers, now)
    assert body["items"] == [] and body["matching"] == 0 and body["more"] is False


def test_the_count_and_the_list_agree_under_the_fence(client, isolated_app_database):
    now = datetime.now(timezone.utc)
    uid, headers = _manager(isolated_app_database)
    # The owner of Bella removed this manager (FD-27): Bella's visits are neither listed nor counted.
    isolated_app_database.horses.insert_many([
        {"id": "h_bella", "barn_id": BARN, "tenant_id": "default", "name": "Bella", "owner_id": "owner_x",
         "removed_custodian_user_ids": [uid]},
        {"id": "h_duke", "barn_id": BARN, "tenant_id": "default", "name": "Duke", "owner_id": "owner_y"}])
    isolated_app_database.tasks.insert_many([
        _task("bella_overdue", "vet", now - timedelta(hours=6), horses=["h_bella"]),
        _task("bella_upcoming", "farrier", now + timedelta(days=1), horses=["h_bella"]),
        _task("bella_and_duke", "vet", now + timedelta(days=2), horses=["h_duke", "h_bella"]),
        _task("duke_overdue", "vet", now - timedelta(hours=3), horses=["h_duke"]),
        _task("duke_upcoming", "rehab", now + timedelta(days=1), horses=["h_duke"]),
    ])
    body = _urgent(client, headers, now)
    assert [t["id"] for t in body["items"]] == ["duke_overdue", "duke_upcoming"]
    assert body["matching"] == len(body["items"]) == 2 and body["more"] is False
    # The limit cuts the list, not the count: one shown, two matching, more to see.
    body = _urgent(client, headers, now, limit=1)
    assert [t["id"] for t in body["items"]] == ["duke_overdue"]
    assert body["matching"] == 2 and body["more"] is True


def test_without_order_urgency_the_list_stays_oldest_first_and_uncounted(client, isolated_app_database):
    now = datetime.now(timezone.utc)
    _, headers = _manager(isolated_app_database)
    isolated_app_database.tasks.insert_many([
        _task("upcoming", "vet", now + timedelta(days=1)),
        _task("in_hand_old", "rehab", now - timedelta(days=9), status="in_progress"),
        _task("overdue", "farrier", now - timedelta(hours=4)),
    ])
    body = _read(client, headers, categories=CARE, open_only="true", end=_iso(now + timedelta(days=7)), limit=200)
    assert [t["id"] for t in body["items"]] == ["in_hand_old", "overdue", "upcoming"]
    assert "matching" not in body and "more" not in body


def test_order_urgency_without_open_only_is_ignored(client, isolated_app_database):
    """Closed work has no urgency, so the ranking is only for open work; elsewhere nothing changes."""
    now = datetime.now(timezone.utc)
    _, headers = _manager(isolated_app_database)
    isolated_app_database.tasks.insert_many([
        _task("upcoming", "vet", now + timedelta(days=1)),
        _task("done_old", "vet", now - timedelta(days=3), status="completed"),
        _task("overdue", "vet", now - timedelta(hours=4)),
    ])
    body = _read(client, headers, categories=CARE, order="urgency", end=_iso(now + timedelta(days=7)), limit=200)
    assert [t["id"] for t in body["items"]] == ["done_old", "overdue", "upcoming"]
    assert "matching" not in body
