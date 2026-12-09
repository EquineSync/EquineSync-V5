"""FF-29-R004 / FF-29-R011 (B30): barn management reads its own barn's delivery ledger.

GET /api/notifications/deliveries (core/delivery_ledger_view.barn_ledger) behind COMMS_FEATURES=dispatch_ledger:
404 while it is off, barn:manage only, the reader's own barn, task events only, FD-27's fence, and counts per channel
with no one named. Fake DB, no network, no Mongo.
"""
from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import notifications
from core import delivery_ledger_view as ledger

from .test_community_help import _DB, _user

URL = "/api/notifications/deliveries"
BARN = "barn-1"
MANAGER = _user("manager-1", "barn_manager")
BARN_OWNER = _user("barn-owner-1", "barn_owner")
ADMIN = _user("admin-1", "admin")
OTHER_MANAGER = _user("manager-2", "barn_manager", barn_id="barn-2")
REFUSED = [_user("groom-1", "groom"), _user("owner-1", "horse_owner"), _user("vet-1", "veterinarian"),
           _user("farrier-1", "farrier"), _user("trainer-1", "trainer"), _user("rider-1", "rider"),
           _user("parent-1", "parent")]
SECRET = "Give Comet the blue pills"   # a task's own title: never shown here


def _event(event_id, minute, **over):
    row = {"id": event_id, "event_type": "task.completed", "category": "feed", "barn_id": BARN,
           "subject_horse_ids": ["horse-1"], "occurred_at": f"2026-12-09T08:{minute:02d}:00+00:00",
           "payload_snapshot": {"title": SECRET, "priority": "high"}, "recipient_count": 3,
           "dispatched_at": f"2026-12-09T08:{minute:02d}:30+00:00", "dispatched_channels": ["in_app", "email"],
           "dispatch_attempts": 0}
    row.update(over)
    return row


def _delivery(event_id, user_id, state, **over):
    return {"_id": f"{event_id}:{user_id}:email", "event_id": event_id, "user_id": user_id, "channel": "email",
            "state": state, "attempts": 1, "created_at": "2026-12-09T08:00:00+00:00", **over}


def _db():
    db = _DB()
    db.seed("horses", [
        {"id": "horse-1", "barn_id": BARN, "name": "Comet", "owner_id": "owner-1"},
        {"id": "horse-2", "barn_id": BARN, "name": "Bella", "owner_id": "owner-1"},
        # FD-27: Bella's owner removed manager-1 from this one.
        {"id": "horse-fenced", "barn_id": BARN, "name": "Hidden", "owner_id": "owner-2",
         "removed_custodian_user_ids": ["manager-1"]},
        {"id": "horse-b2", "barn_id": "barn-2", "name": "Elsewhere", "owner_id": "owner-3"},
    ])
    db.seed("task_events", [
        # In the app for all three, and two of them read; email accepted for one, failed for one, unknown for one.
        _event("ev-mixed", 50),
        _event("ev-held", 49, event_type="task.created", subject_horse_ids=["horse-2"], recipient_count=2),
        _event("ev-stopped", 48, dispatched_channels=["error"], dispatch_attempts=3),
        _event("ev-retrying", 47, dispatched_at=None, dispatched_channels=None, dispatch_attempts=1),
        _event("ev-quiet", 46, dispatched_at=None, dispatched_channels=None,
               hold_until="2026-12-09T13:00:00+00:00"),
        _event("ev-waiting", 45, dispatched_at=None, dispatched_channels=None),
        # The engine's tenant id stands for the barn when an older event has no barn id.
        _event("ev-tenant", 44, barn_id=None, tenant_id=BARN),
        # Not this barn's: the engine's "default" tenant is no barn, and barn-2 is another barn.
        _event("ev-default", 43, barn_id=None, tenant_id="default"),
        _event("ev-other-barn", 42, barn_id="barn-2", subject_horse_ids=["horse-b2"]),
        # Not a task event: a message has its own audience.
        _event("ev-message", 41, event_type="message.received", category=None),
        # About a horse whose owner removed manager-1.
        _event("ev-fenced", 40, subject_horse_ids=["horse-fenced"]),
    ])
    db.seed("notifications", [
        {"id": "n1", "event_id": "ev-mixed", "user_id": "u1", "title": SECRET, "read_at": "2026-12-09T09:00:00+00:00"},
        {"id": "n2", "event_id": "ev-mixed", "user_id": "u2", "title": SECRET, "read_at": "2026-12-09T09:05:00+00:00"},
        {"id": "n3", "event_id": "ev-mixed", "user_id": "u3", "title": SECRET, "read_at": None},
        {"id": "n4", "event_id": "ev-held", "user_id": "kid-1", "title": SECRET, "read_at": None},
        {"id": "n5", "event_id": "ev-other-barn", "user_id": "u9", "title": SECRET, "read_at": None},
    ])
    db.seed(notifications.DELIVERY_COLLECTION, [
        _delivery("ev-mixed", "u1", "accepted"),
        _delivery("ev-mixed", "u2", "failed"),
        _delivery("ev-mixed", "u3", "outcome_unknown"),
        _delivery("ev-held", "kid-1", "held", reason="held_guardian_undeliverable"),
        _delivery("ev-held", "kid-2", "held", reason="held_minor_rule"),
        _delivery("ev-stopped", "u1", "not_sent", closed_reason="dispatch_failed"),
        # Deferred, then no longer resolved for this email (notifications._close_stale_deferrals).
        _delivery("ev-stopped", "u2", "not_sent", closed_reason="no_longer_a_recipient"),
        _delivery("ev-quiet", "u1", "deferred"),
        _delivery("ev-other-barn", "u9", "accepted"),
        # Another channel's row is not an email outcome.
        {"_id": "ev-mixed:u1:sms", "event_id": "ev-mixed", "user_id": "u1", "channel": "sms", "state": "accepted"},
    ])
    return db


def _client(db, user):
    holder = {"user": user}

    async def current_user():
        return holder["user"]

    app = FastAPI()
    app.include_router(notifications.build_router(db, current_user, include_sms_webhooks=False), prefix="/api")
    client = TestClient(app)
    client.holder = holder
    return client


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "dispatch_ledger")


def _events(response):
    assert response.status_code == 200, response.text
    return {event["id"]: event for event in response.json()["events"]}


@pytest.mark.parametrize("user", [MANAGER, BARN_OWNER, ADMIN, *REFUSED], ids=lambda u: u["role"])
def test_switch_off_the_read_is_not_there_for_anyone(monkeypatch, user):
    monkeypatch.delenv("COMMS_FEATURES", raising=False)
    assert _client(_db(), user).get(URL).status_code == 404
    monkeypatch.setenv("COMMS_FEATURES", "broadcasts,message_inbox")   # other comms switches don't open it
    assert _client(_db(), user).get(URL).status_code == 404


@pytest.mark.parametrize("user", REFUSED, ids=lambda u: u["role"])
def test_only_barn_management_reads_it(on, user):
    response = _client(_db(), user).get(URL)
    assert response.status_code == 403
    assert "events" not in response.text


@pytest.mark.parametrize("user", [MANAGER, BARN_OWNER, ADMIN], ids=lambda u: u["role"])
def test_barn_management_reads_its_own_barns_task_events_and_writes_nothing(on, user):
    db = _db()
    response = _client(db, user).get(URL)
    events = _events(response)
    assert "ev-other-barn" not in events and "ev-default" not in events
    assert "ev-message" not in events
    assert "ev-tenant" in events
    assert db.written == set()
    assert response.headers["Cache-Control"] == "no-store, private"


def test_another_barns_events_never_appear(on):
    events = _events(_client(_db(), OTHER_MANAGER).get(URL))
    assert list(events) == ["ev-other-barn"]
    assert events["ev-other-barn"]["title"] == "Feed task for Elsewhere"


def test_a_fenced_horses_events_do_not_appear_for_the_person_removed(on):
    assert "ev-fenced" not in _events(_client(_db(), MANAGER).get(URL))
    # FD-27 is about the person: management the owner did not remove still sees it.
    assert "ev-fenced" in _events(_client(_db(), ADMIN).get(URL))


def test_newest_first_and_no_one_named(on):
    response = _client(_db(), MANAGER).get(URL)
    ids = [event["id"] for event in response.json()["events"]]
    assert ids == ["ev-mixed", "ev-held", "ev-stopped", "ev-retrying", "ev-quiet", "ev-waiting", "ev-tenant"]
    text = response.text
    for private in (SECRET, "u1", "u2", "kid-1", "@example.test", "Manager 1", "payload_snapshot", "user_id"):
        assert private not in text
    assert response.json()["events"][0]["title"] == "Feed task for Comet"


def test_a_success_on_one_channel_beside_a_failure_on_another_shows_both(on):
    mixed = _events(_client(_db(), MANAGER).get(URL))["ev-mixed"]
    assert mixed["in_app"] == {"created": 3, "read": 2}
    assert mixed["email"] == {"states": {"accepted": 1, "failed": 1, "outcome_unknown": 1}, "held": {}, "not_sent": {}}
    assert mixed["dispatch"]["state"] == "done"
    assert mixed["recipient_count"] == 3


def test_held_reasons_are_counted_apart(on):
    held = _events(_client(_db(), MANAGER).get(URL))["ev-held"]
    assert held["email"] == {"states": {"held": 2},
                             "held": {"held_guardian_undeliverable": 1, "held_minor_rule": 1}, "not_sent": {}}
    assert held["in_app"] == {"created": 1, "read": 0}
    assert held["event_type"] == "task.created" and held["title"] == "Feed task for Bella"


def test_each_dispatch_state(on):
    events = _events(_client(_db(), MANAGER).get(URL))
    max_attempts = notifications.MAX_DISPATCH_ATTEMPTS
    assert events["ev-stopped"]["dispatch"] == {"state": "stopped", "attempts": 3, "max_attempts": max_attempts,
                                                "at": "2026-12-09T08:48:30+00:00"}
    assert events["ev-stopped"]["email"] == {"states": {"not_sent": 2}, "held": {},
                                             "not_sent": {"dispatch_failed": 1, "no_longer_a_recipient": 1}}
    assert events["ev-retrying"]["dispatch"] == {"state": "retrying", "attempts": 1, "max_attempts": max_attempts}
    assert events["ev-quiet"]["dispatch"] == {"state": "waiting_quiet_hours", "until": "2026-12-09T13:00:00+00:00"}
    assert events["ev-quiet"]["email"]["states"] == {"deferred": 1}
    assert events["ev-waiting"]["dispatch"] == {"state": "waiting"}
    assert events["ev-waiting"]["in_app"] == {"created": 0, "read": 0}
    assert events["ev-waiting"]["email"] == {"states": {}, "held": {}, "not_sent": {}}


@pytest.mark.parametrize("user,manager", [(MANAGER, True), (ADMIN, True), (BARN_OWNER, False)],
                         ids=["barn_manager", "admin", "barn_owner"])
def test_says_whether_the_reader_can_add_a_minors_guardian(on, user, manager):
    # routes/student_guardians.STUDENT_MANAGER_ROLES: admin, barn_manager and trainer add and verify guardians.
    assert _client(_db(), user).get(URL).json()["guardian_manager"] is manager


def test_a_page_and_whether_older_events_exist(on):
    client = _client(_db(), MANAGER)
    first = client.get(URL, params={"limit": 2}).json()
    assert [event["id"] for event in first["events"]] == ["ev-mixed", "ev-held"]
    assert first["more"] is True and first["limit"] == 2
    whole = client.get(URL, params={"limit": 50}).json()
    assert len(whole["events"]) == 7 and whole["more"] is False
    assert client.get(URL, params={"limit": 5000}).json()["limit"] == ledger.LIMIT_MAX
    assert client.get(URL, params={"limit": 0}).json()["limit"] == 1


def test_the_size_asked_for_is_kept_in_bounds():
    assert ledger.size_of(None) == ledger.LIMIT_DEFAULT
    assert ledger.size_of("x") == ledger.LIMIT_DEFAULT
    assert ledger.size_of(-3) == 1
    assert ledger.size_of(10 ** 6) == ledger.LIMIT_MAX


def test_the_barn_clause_never_reads_the_engines_default_tenant_as_a_barn():
    assert ledger.barn_clause("default") == {"$or": [{"barn_id": "default"}]}
    assert ledger.barn_clause(BARN) == {"$or": [{"barn_id": BARN},
                                                {"barn_id": {"$in": [None, ""]}, "tenant_id": BARN}]}


def test_nothing_in_the_answer_is_a_name_or_an_address(on):
    body = _client(_db(), MANAGER).get(URL).json()
    keys = set()
    for event in body["events"]:
        keys |= set(event)
    assert keys == {"id", "event_type", "category", "title", "occurred_at", "recipient_count", "dispatch", "in_app",
                    "email"}
    assert set(body) == {"events", "more", "limit", "guardian_manager"}
    assert "@" not in json.dumps(body)
