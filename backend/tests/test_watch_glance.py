"""FF-48-R004: Apple Watch glance and acknowledgement (AI_FEATURES=watch).

In-memory DB; no Mongo. The watch reaches these routes only through the iPhone.
"""
from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from test_ai_day_plan import DB

NOW = datetime.now(timezone.utc)


def _clock():
    """The clock as each test builds its data, not as the module was imported:
    the CI gate reaches a test 20 to 30 minutes after collection."""
    global NOW
    NOW = datetime.now(timezone.utc)


def at(delta_hours):
    return (NOW + timedelta(hours=delta_hours)).isoformat()


def _noon_zone():
    """A fixed-offset barn zone in which it is about noon now, so the fixture tasks
    (from four hours before to one hour after now) all fall on the barn's same day,
    whatever time of day the test runs."""
    offset = 12 - NOW.hour  # hours to add to UTC to reach local noon, -11 to +12
    if offset == 0:
        return "UTC"
    return f"Etc/GMT{'-' if offset > 0 else '+'}{abs(offset)}"  # Etc/GMT-5 is UTC+5


def setup(role="barn_manager", user_id="reader"):
    _clock()
    db = DB()
    actor = {"id": user_id, "barn_id": "barn", "role": role, "email_verified": True}
    db.users.rows = [deepcopy(actor)]
    db.barns.rows = [{"id": "barn", "status": "active", "timezone": _noon_zone()}]
    base = {"tenant_id": "default", "barn_id": "barn", "status": "scheduled", "notes": "private note"}
    db.tasks.rows = [
        {**base, "id": "late", "title": "Hay row B", "scheduled_at": at(-3), "window_end": at(-2), "assignee_user_id": "reader"},
        {**base, "id": "now", "title": "Turn out June", "scheduled_at": at(-1), "window_start": at(-1), "window_end": at(1),
         "assignee_user_id": "other"},
        {**base, "id": "soon", "title": "Evening meds", "scheduled_at": at(0.5), "assignee_user_id": "reader"},
        {**base, "id": "done", "title": "Done", "scheduled_at": at(-4), "status": "completed", "assignee_user_id": "reader"},
        {**base, "id": "elsewhere", "barn_id": "other-barn", "title": "Other barn", "scheduled_at": at(-3)},
    ]
    db.tasks.rows.append({**base, "id": "info", "title": "Farrier visiting", "priority": "informational",
                          "scheduled_at": at(-2), "window_end": at(-1), "assignee_user_id": "reader"})
    db.horse_ledger_alerts.rows = [{"id": "a1", "barn_id": "barn", "status": "open", "horse_id": "h1", "detail": "colic signs"},
                                   {"id": "a2", "barn_id": "barn", "status": "resolved"}]
    from routes.watch import build_router

    async def current():
        return dict(actor)
    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=current), prefix="/api")
    return db, TestClient(app)


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("AI_FEATURES", "watch")


def test_switch_off_is_not_found():
    _, client = setup()
    assert client.get("/api/watch/glance").status_code == 404
    assert client.post("/api/watch/acknowledgements", json={"request_id": "ack-request-1", "target_kind": "task",
                                                             "target_id": "late"}).status_code == 404


def test_a_manager_glance_is_small_and_non_sensitive(on):
    _, client = setup()
    response = client.get("/api/watch/glance")
    assert response.status_code == 200 and response.headers["cache-control"] == "private, no-store"
    body = response.json()
    assert (body["overdue"], body["due_now"], body["alerts_open"]) == (1, 1, 1)
    assert body["next"]["id"] == "soon" and body["view"] == "whole_barn"
    text = response.text
    for hidden in ("private note", "colic", "Other barn", "h1", "assignee"):
        assert hidden not in text, hidden


def test_a_groom_sees_only_their_tasks_and_no_alerts(on):
    _, client = setup(role="groom")
    body = client.get("/api/watch/glance").json()
    assert (body["overdue"], body["due_now"]) == (1, 0) and "alerts_open" not in body and body["view"] == "assigned_tasks"


@pytest.mark.parametrize("role", ["horse_owner", "rider", "service_provider"])
def test_only_barn_staff(on, role):
    _, client = setup(role=role)
    assert client.get("/api/watch/glance").status_code == 403


def test_an_acknowledgement_is_seen_never_done_and_replays(on):
    db, client = setup()
    before = deepcopy([db.tasks.rows, db.horse_ledger_alerts.rows])
    body = {"request_id": "ack-request-1", "target_kind": "task", "target_id": "late"}
    first = client.post("/api/watch/acknowledgements", json=body)
    assert first.status_code == 201, first.text
    record = first.json()
    assert record["acknowledgement"]["meaning"] == "seen_on_watch" and record["completion"] is False and record["task_changed"] is False
    again = client.post("/api/watch/acknowledgements", json=body)
    assert again.json()["replayed"] is True and again.json()["acknowledgement"]["id"] == record["acknowledgement"]["id"]
    assert client.post("/api/watch/acknowledgements", json={**body, "target_id": "soon"}).status_code == 409
    alert = client.post("/api/watch/acknowledgements", json={"request_id": "ack-request-2", "target_kind": "alert", "target_id": "a1"})
    assert alert.status_code == 201
    assert [db.tasks.rows, db.horse_ledger_alerts.rows] == before  # nothing completed, nothing set to acknowledged
    assert len(db.watch_acknowledgements.rows) == 2


def test_acknowledgements_stay_within_what_the_person_can_see(on):
    _, groom = setup(role="groom")
    assert groom.post("/api/watch/acknowledgements", json={"request_id": "ack-request-3", "target_kind": "task",
                                                           "target_id": "now"}).status_code == 404  # someone else's task
    assert groom.post("/api/watch/acknowledgements", json={"request_id": "ack-request-4", "target_kind": "alert",
                                                           "target_id": "a1"}).status_code == 403
    _, manager = setup()
    assert manager.post("/api/watch/acknowledgements", json={"request_id": "ack-request-5", "target_kind": "task",
                                                             "target_id": "elsewhere"}).status_code == 404
