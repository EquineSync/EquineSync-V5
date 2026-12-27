"""FF-29-R004 / FF-29-R011 (B30): barn management reads its own barn's delivery ledger.

GET /api/notifications/deliveries (core/delivery_ledger_view.barn_ledger) behind COMMS_FEATURES=dispatch_ledger:
404 while it is off, barn:manage only, the reader's own barn, task events only, FD-27's fence, and counts per channel
with no one named. Fake DB, no network, no Mongo.
"""
from __future__ import annotations

import asyncio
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
TASK_TITLE = "Give Comet the blue pills"   # a task's own title: never shown here
QUIET_UNTIL = "2099-12-09T13:00:00+00:00"   # quiet hours that have not ended whenever this runs
CLAIM_UNTIL = "2099-12-09T13:00:00+00:00"   # a pass's claim that has not lapsed whenever this runs


def _event(event_id, minute, **over):
    row = {"id": event_id, "event_type": "task.completed", "category": "feed", "barn_id": BARN,
           "subject_horse_ids": ["horse-1"], "occurred_at": f"2026-12-09T08:{minute:02d}:00+00:00",
           "payload_snapshot": {"title": TASK_TITLE, "priority": "high"}, "recipient_count": 3,
           "dispatched_at": f"2026-12-09T08:{minute:02d}:30+00:00", "dispatched_channels": ["in_app", "email"],
           "dispatch_attempts": 0}
    row.update(over)
    return row


def _delivery(event_id, user_id, state, **over):
    return {"_id": f"{event_id}:{user_id}:email", "event_id": event_id, "user_id": user_id, "channel": "email",
            "state": state, "attempts": 1, "created_at": "2026-12-09T08:00:00+00:00", **over}


def _project(row, projection):
    """What MongoDB returns of a row for a find projection of top-level fields set to 0 or 1: inclusion keeps the named
    fields (and _id unless it is 0); exclusion drops the fields set to 0. Any other shape (a dotted path, an operator,
    a list, inclusion mixed with exclusion) is refused, so a read using one cannot pass here returning more than
    MongoDB would."""
    if not projection:
        return row
    if not isinstance(projection, dict) or any("." in key or key.startswith("$") or value not in (0, 1)
                                               for key, value in projection.items()):
        raise AssertionError(f"a projection shape this store does not model: {projection!r}")
    others = {key: value for key, value in projection.items() if key != "_id"}
    if len(set(others.values())) > 1:
        raise AssertionError(f"MongoDB refuses inclusion mixed with exclusion: {projection!r}")
    if not any(others.values()) and (others or not projection["_id"]):
        return {key: value for key, value in row.items() if projection.get(key, 1)}
    kept = {key: value for key, value in row.items() if others.get(key)}
    if projection.get("_id", 1) and "_id" in row:
        kept["_id"] = row["_id"]
    return kept


def test_the_projecting_store_returns_what_mongodb_returns():
    row = {"_id": "k", "a": 1, "b": 2}
    assert _project(row, {"_id": 0}) == {"a": 1, "b": 2}
    assert _project(row, {"_id": 1}) == {"_id": "k"}
    assert _project(row, {"_id": 0, "a": 1}) == {"a": 1}
    assert _project(row, {"a": 1}) == {"_id": "k", "a": 1}
    assert _project(row, {"a": 0}) == {"_id": "k", "b": 2}
    for shape in ({"a.b": 1}, {"$slice": 1}, {"a": 1, "b": 0}, ["a"]):
        with pytest.raises(AssertionError):
            _project(row, shape)


class _ProjectedCursor:
    """Sorts and limits on whole rows, then returns only the projected fields, as MongoDB does."""

    def __init__(self, cursor, projection):
        self._cursor, self._projection = cursor, projection

    def sort(self, *args, **kwargs):
        self._cursor.sort(*args, **kwargs)
        return self

    def limit(self, n):
        self._cursor.limit(n)
        return self

    async def to_list(self, length=None):
        return [_project(row, self._projection) for row in await self._cursor.to_list(length)]


class _ProjectingDB(_DB):
    """The shared in-memory store ignores projections; this one applies them to every find, so a field the read's
    projection leaves out is missing here as it would be in MongoDB."""

    def __getitem__(self, name):
        coll = super().__getitem__(name)
        if not getattr(coll, "projects", False):
            whole = coll.find
            coll.find = lambda query=None, projection=None: _ProjectedCursor(whole(query), projection)
            coll.projects = True
        return coll


def _db():
    db = _ProjectingDB()
    db.seed("horses", [
        {"id": "horse-1", "barn_id": BARN, "name": "Comet", "owner_id": "owner-1"},
        {"id": "horse-2", "barn_id": BARN, "name": "Bella", "owner_id": "owner-1"},
        # FD-27: Hidden's owner removed manager-1 from this one.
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
        _event("ev-quiet", 46, dispatched_at=None, dispatched_channels=None, hold_until=QUIET_UNTIL),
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
        {"id": "n1", "event_id": "ev-mixed", "user_id": "u1", "title": TASK_TITLE, "read_at": "2026-12-09T09:00:00+00:00"},
        {"id": "n2", "event_id": "ev-mixed", "user_id": "u2", "title": TASK_TITLE, "read_at": "2026-12-09T09:05:00+00:00"},
        {"id": "n3", "event_id": "ev-mixed", "user_id": "u3", "title": TASK_TITLE, "read_at": None},
        # kid-2 is under 13: only their guardian's copy was written. kid-1's notice reached no one (held, below).
        {"id": "n4", "event_id": "ev-held", "user_id": "mum-2", "guardian_copy_for": "kid-2", "title": TASK_TITLE,
         "read_at": None},
        {"id": "n5", "event_id": "ev-other-barn", "user_id": "u9", "title": TASK_TITLE, "read_at": None},
    ])
    db.seed(notifications.DELIVERY_COLLECTION, [
        _delivery("ev-mixed", "u1", "accepted"),
        _delivery("ev-mixed", "u2", "failed"),
        _delivery("ev-mixed", "u3", "outcome_unknown"),
        _delivery("ev-held", "kid-1", "held", reason="held_guardian_undeliverable"),
        _delivery("ev-held", "kid-2", "held", reason="held_minor_rule"),
        # kid-2's guardian's copy: its own outcome, counted with the others (core/minor_communication).
        _delivery("ev-held", "mum-2", "accepted", delivery_kind="guardian_copy"),
        _delivery("ev-stopped", "u1", "not_sent", closed_reason="dispatch_failed"),
        # Deferred, then no longer resolved for this email (notifications._close_stale_deferrals).
        _delivery("ev-stopped", "u2", "not_sent", closed_reason="no_longer_a_recipient"),
        # Taken by a pass that never recorded its outcome; the event has stopped, so no pass ever will.
        _delivery("ev-stopped", "u3", "sending"),
        # Taken by a pass of an event still being tried, and no pass holds the event now: the next one marks it
        # outcome_unknown without sending it.
        _delivery("ev-retrying", "u1", "sending"),
        # A minor's in-app notice that no guardian may receive (notifications._deliver_inbox).
        {"_id": "ev-held:kid-1:inbox", "event_id": "ev-held", "user_id": "kid-1", "channel": "inbox", "state": "held",
         "reason": "held_guardian_undeliverable", "created_at": "2026-12-09T08:49:00+00:00"},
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
    for hidden in (TASK_TITLE, "u1", "u2", "kid-1", "@example.test", "Manager 1", "payload_snapshot", "user_id"):
        assert hidden not in text
    assert response.json()["events"][0]["title"] == "Feed task for Comet"


def test_a_success_on_one_channel_beside_a_failure_on_another_shows_both(on):
    mixed = _events(_client(_db(), MANAGER).get(URL))["ev-mixed"]
    assert mixed["in_app"] == {"created": 3, "read": 2, "guardian_copies": 0, "held": 0}
    assert mixed["email"] == {"states": {"accepted": 1, "failed": 1, "outcome_unknown": 1}, "held": {}, "not_sent": {}}
    assert mixed["dispatch"]["state"] == "done"
    assert mixed["recipient_count"] == 3


def test_held_reasons_are_counted_apart(on):
    held = _events(_client(_db(), MANAGER).get(URL))["ev-held"]
    assert held["email"] == {"states": {"held": 2, "accepted": 1},
                             "held": {"held_guardian_undeliverable": 1, "held_minor_rule": 1}, "not_sent": {}}
    # The in-app hold is kept with the app's outcome, never among the email's.
    assert held["in_app"] == {"created": 1, "read": 0, "guardian_copies": 1, "held": 1}
    assert held["event_type"] == "task.created" and held["title"] == "Feed task for Bella"


def test_each_dispatch_state(on):
    events = _events(_client(_db(), MANAGER).get(URL))
    max_attempts = notifications.MAX_DISPATCH_ATTEMPTS
    assert events["ev-stopped"]["dispatch"] == {"state": "stopped", "attempts": 3, "max_attempts": max_attempts,
                                                "at": "2026-12-09T08:48:30+00:00"}
    # A stopped event's email still "sending" will never be marked: its outcome is not known.
    assert events["ev-stopped"]["email"] == {"states": {"not_sent": 2, "outcome_unknown": 1}, "held": {},
                                             "not_sent": {"dispatch_failed": 1, "no_longer_a_recipient": 1}}
    assert events["ev-retrying"]["dispatch"] == {"state": "retrying", "attempts": 1, "max_attempts": max_attempts}
    assert events["ev-retrying"]["email"]["states"] == {"outcome_unknown": 1}
    assert events["ev-quiet"]["dispatch"] == {"state": "waiting_quiet_hours", "until": QUIET_UNTIL}
    assert events["ev-quiet"]["email"]["states"] == {"deferred": 1}
    assert events["ev-waiting"]["dispatch"] == {"state": "waiting"}
    assert events["ev-waiting"]["in_app"] == {"created": 0, "read": 0, "guardian_copies": 0, "held": 0}
    assert events["ev-waiting"]["email"] == {"states": {}, "held": {}, "not_sent": {}}


@pytest.mark.parametrize("claim,state", [(None, "outcome_unknown"),
                                         ({"token": "t", "until": "2026-12-09T08:00:00+00:00"}, "outcome_unknown"),
                                         ({"token": "t", "until": CLAIM_UNTIL}, "sending")],
                         ids=["no claim", "claim lapsed", "pass working"])
def test_an_email_reads_as_being_sent_only_while_a_pass_holds_its_event(on, claim, state):
    db = _db()
    if claim:
        next(row for row in db["task_events"].rows if row["id"] == "ev-retrying")["dispatch_claim"] = claim
    retrying = _events(_client(db, MANAGER).get(URL))["ev-retrying"]
    assert retrying["email"]["states"] == {state: 1}
    assert retrying["dispatch"]["state"] == "retrying"
    # _db() applies the read's projections as MongoDB would, so a claim the event projection left out reads as none.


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
    # Each row's time is the event's own (the card shows it); the list is sorted by it before it is projected.
    occurred = {event["id"]: event["occurred_at"] for event in body["events"]}
    assert occurred["ev-mixed"] == "2026-12-09T08:50:00+00:00"
    assert all(occurred.values())
    assert set(body) == {"events", "more", "limit", "guardian_manager"}
    assert "@" not in json.dumps(body)


NOW = "2026-12-09T09:00:00+00:00"


@pytest.mark.parametrize("event,state", [
    # Quiet hours not yet over: the dispatcher skips it whatever tries went before.
    ({"hold_until": "2026-12-09T13:00:00+00:00", "dispatch_attempts": 2}, "waiting_quiet_hours"),
    ({"hold_until": "2026-12-09T13:00:00+00:00"}, "waiting_quiet_hours"),
    # Over: due on the next pass, as a retry if an error stopped a try.
    ({"hold_until": "2026-12-09T08:00:00+00:00", "dispatch_attempts": 2}, "retrying"),
    ({"hold_until": "2026-12-09T08:00:00+00:00"}, "waiting"),
    ({}, "waiting"),
], ids=["held-after-errors", "held", "hold-over-after-errors", "hold-over", "none"])
def test_quiet_hours_are_read_as_the_dispatcher_reads_them(event, state):
    assert ledger.dispatch_state(event, 3, now_iso=NOW)["state"] == state


@pytest.mark.parametrize("answer,outcome", [
    ({"status": "sent", "id": "m1"}, "accepted"),
    ({"status": "error"}, "failed"),           # the email service refused it (a 4xx)
    ({"status": "sandbox"}, "failed"),         # a sandbox that may not send to this address
    ({"status": "unknown"}, "outcome_unknown"),   # a timeout, a 5xx, no answer: it may have been taken
    ({"status": "dev_logged", "dev": True}, "not_configured"),   # no key: only logged
    ({"status": "something_new"}, "outcome_unknown"),
    ({"id": "m1"}, "outcome_unknown"),
    (None, "outcome_unknown"),
], ids=["sent", "error", "sandbox", "unknown", "dev_logged", "new-status", "no-status", "no-answer"])
def test_only_the_email_service_taking_it_reads_as_accepted(answer, outcome):
    assert notifications._email_outcome(answer) == outcome


def _mail_world(monkeypatch):
    monkeypatch.setattr("core.task_event_scope.applies", lambda _event_type: False)
    db = _DB()
    db.seed("users", [{"id": "u1", "email": "u1@example.test", "full_name": "U One"}])
    return db, {"id": "ev-x", "event_type": "task.completed", "category": "feed", "barn_id": BARN,
                "payload_snapshot": {"title": "Feed"}}


@pytest.mark.parametrize("answer,outcome", [({"status": "sent"}, "accepted"), ({"status": "error"}, "failed"),
                                            ({"status": "unknown"}, "outcome_unknown"),
                                            ({"status": "dev_logged"}, "not_configured")],
                         ids=["sent", "error", "unknown", "dev_logged"])
def test_the_email_step_records_what_the_mailer_answered(on, monkeypatch, answer, outcome):
    db, event = _mail_world(monkeypatch)
    calls = []

    async def send(**kwargs):
        calls.append(kwargs)
        return answer
    got = asyncio.run(notifications._deliver_email(db, "u1", event, {"send": send}, to_email="u1@example.test"))
    assert got == outcome
    # The mailer keeps a possibly-accepted failure apart from a refusal (mailer.send).
    assert calls[0]["preserve_ambiguity"] is True and calls[0]["to"] == "u1@example.test"


def test_with_the_switch_off_the_mailer_is_called_as_before(monkeypatch):
    monkeypatch.delenv("COMMS_FEATURES", raising=False)
    db, event = _mail_world(monkeypatch)
    calls = []

    async def send(**kwargs):
        calls.append(kwargs)
        return {"status": "sent"}
    asyncio.run(notifications._deliver_email(db, "u1", event, {"send": send}, to_email="u1@example.test"))
    assert "preserve_ambiguity" not in calls[0]


def test_the_email_step_still_never_raises(monkeypatch):
    db, event = _mail_world(monkeypatch)

    async def send(**kwargs):
        raise RuntimeError("boom")
    assert asyncio.run(notifications._deliver_email(db, "u1", event, {"send": send})) == "failed"
    assert asyncio.run(notifications._deliver_email(db, "u1", event, None)) == "not_configured"


@pytest.mark.parametrize("returned,kept", [("outcome_unknown", "outcome_unknown"), ("accepted", "accepted"),
                                           ("not_configured", "not_configured"), ("garbled", "failed")])
def test_an_unknown_outcome_is_recorded_as_unknown_and_never_sent_again(monkeypatch, returned, kept):
    db, event = _mail_world(monkeypatch)
    key = notifications._delivery_key("ev-x", "u1", "email")
    # A failed record is taken again by a later pass of the event.
    db.seed(notifications.DELIVERY_COLLECTION, [{"_id": key, "event_id": "ev-x", "user_id": "u1", "channel": "email",
                                                 "state": "failed", "attempts": 1}])
    tries = []

    async def deliver(db_, user_id, event_, mailer, to_email=None):
        tries.append(user_id)
        return returned
    monkeypatch.setattr(notifications, "_deliver_email", deliver)
    delivery = {"user_id": "u1", "address": "u1@example.test"}
    assert asyncio.run(notifications._ledgered_email(db, event, delivery, {"send": None})) == kept
    assert db[notifications.DELIVERY_COLLECTION].rows[0]["state"] == kept
    if kept in ("outcome_unknown", "accepted"):
        # Another pass returns the record as it stands and hands nothing to the mailer.
        assert asyncio.run(notifications._ledgered_email(db, event, delivery, {"send": None})) == kept
        assert tries == ["u1"]


def test_a_disabled_email_adapter_is_reported_unavailable_and_sent_once_by_a_later_pass_while_the_event_is_still_tried(
        on, monkeypatch):
    """FF-40-R007, the email adapter: with sending not available the email step answers not_configured, never
    accepted. A pass ends its event unless someone's email still waits for quiet hours or the pass stops on an error
    (notifications._dispatch_event, dispatch_claimed), so only then is there a later pass. The dispatch state below is
    seeded as such a pass leaves it; the passes themselves are tested over MongoDB (test_dispatch_delivery_ledger).
    Here u1's quiet hours ended and the pass that took u1's email found no mailer, while u2's email still waits: the
    read says the event is waiting, and the next email step sends u1's once."""
    monkeypatch.setattr("core.task_event_scope.applies", lambda _event_type: False)
    db = _db()
    db.seed("users", [{"id": "u1", "email": "u1@example.test", "full_name": "U One"}])
    event = next(row for row in db["task_events"].rows if row["id"] == "ev-quiet")
    rows = db[notifications.DELIVERY_COLLECTION].rows
    next(row for row in rows if row["event_id"] == "ev-quiet")["_id"] = notifications._delivery_key("ev-quiet", "u1", "email")
    # u2's quiet hours end later; the event's hold_until is u2's (the earliest still waiting).
    rows.append(_delivery("ev-quiet", "u2", "deferred", _id=notifications._delivery_key("ev-quiet", "u2", "email")))
    delivery = {"user_id": "u1", "address": "u1@example.test"}
    assert asyncio.run(notifications._ledgered_email(db, event, delivery, None)) == "not_configured"
    quiet = _events(_client(db, MANAGER).get(URL))["ev-quiet"]
    assert quiet["email"]["states"] == {"not_configured": 1, "deferred": 1}
    # The event is still being tried, so the card's step is a later pass, not "not tried again".
    assert quiet["dispatch"]["state"] == "waiting_quiet_hours"
    sent = []

    async def send(**kwargs):
        sent.append(kwargs["to"])
        return {"status": "sent"}
    assert asyncio.run(notifications._ledgered_email(db, event, delivery, {"send": send})) == "accepted"
    assert asyncio.run(notifications._ledgered_email(db, event, delivery, {"send": send})) == "accepted"
    assert sent == ["u1@example.test"]
    assert _events(_client(db, MANAGER).get(URL))["ev-quiet"]["email"]["states"] == {"accepted": 1, "deferred": 1}


def test_a_disabled_email_adapter_on_a_pass_that_ends_the_event_reads_as_done(on, monkeypatch):
    """The usual case (FF-40-R007): a pass with no mailer (the platform's manual drain where DISABLE_NOTIFICATIONS is
    set) or no email key records not_configured and still ends the event, so the read says done and the card says it
    isn't tried again."""
    monkeypatch.setattr("core.task_event_scope.applies", lambda _event_type: False)
    db = _db()
    db.seed("users", [{"id": "u4", "email": "u4@example.test", "full_name": "U Four"}])
    event = next(row for row in db["task_events"].rows if row["id"] == "ev-tenant")
    # u4's email waited for quiet hours; once they ended, a pass with no mailer took it, and nobody else was waiting.
    # (The in-memory store gives no id for a first insert, which the step would read as an unknown outcome.)
    db[notifications.DELIVERY_COLLECTION].rows.append(
        _delivery("ev-tenant", "u4", "deferred", _id=notifications._delivery_key("ev-tenant", "u4", "email")))
    assert asyncio.run(notifications._ledgered_email(db, event, {"user_id": "u4", "address": "u4@example.test"},
                                                     None)) == "not_configured"
    tenant = _events(_client(db, MANAGER).get(URL))["ev-tenant"]
    assert tenant["email"]["states"] == {"not_configured": 1}
    assert tenant["dispatch"]["state"] == "done"


class _Writes:
    """Records each write by collection; ``fail`` names an index whose creation raises."""

    def __init__(self, fail=None):
        self.calls, self.fail = [], fail

    def __getitem__(self, name):
        return _Writes._Collection(self, name)

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return _Writes._Collection(self, name)

    class _Collection:
        def __init__(self, db, name):
            self.db, self.name = db, name

        async def update_one(self, filter, update, upsert=False, **kwargs):
            self.db.calls.append(("update_one", self.name, filter, update, upsert))

        async def create_index(self, keys, **kwargs):
            if (self.name, keys) == self.db.fail:
                raise RuntimeError("index refused")
            self.db.calls.append(("create_index", self.name, keys))


def _inbox_world(monkeypatch, result):
    """The in-app writer (core/in_app_notices, C47's routing) answers ``result``."""
    from core import in_app_notices
    monkeypatch.setenv("COMMS_FEATURES", "dispatch_ledger")
    monkeypatch.setattr("core.task_event_scope.applies", lambda _event_type: False)

    async def update_one(db, filter, update, **kwargs):
        return result(in_app_notices)
    monkeypatch.setattr(in_app_notices, "update_one", update_one)


def test_a_minors_in_app_notice_no_guardian_may_receive_is_recorded_as_held(monkeypatch):
    _inbox_world(monkeypatch, lambda in_app_notices: in_app_notices._Result(held=True))
    db = _Writes()
    event = {"id": "ev-x", "event_type": "task.completed", "category": "feed", "barn_id": BARN}
    assert asyncio.run(notifications._deliver_inbox(db, "kid-1", event)) is False
    key = notifications._delivery_key("ev-x", "kid-1", "inbox")
    [(_, collection, filter, update, upsert)] = db.calls
    assert collection == notifications.DELIVERY_COLLECTION and filter == {"_id": key} and upsert is True
    row = update["$setOnInsert"]
    assert {k: row[k] for k in ("event_id", "user_id", "channel", "state", "reason")} == {
        "event_id": "ev-x", "user_id": "kid-1", "channel": "inbox", "state": "held",
        "reason": "held_guardian_undeliverable"}


@pytest.mark.parametrize("routed", ["written", "guardian_only"])
def test_an_in_app_notice_someone_received_records_no_hold_and_clears_an_earlier_one(monkeypatch, routed):
    _inbox_world(monkeypatch, lambda in_app_notices: (
        type("R", (), {"upserted_id": "x"})() if routed == "written"
        else in_app_notices._Result(upserted_id="g", guardian_only=True)))
    db = _Writes()
    event = {"id": "ev-x", "event_type": "task.completed", "category": "feed", "barn_id": BARN}
    assert asyncio.run(notifications._deliver_inbox(db, "kid-2", event)) is True
    key = notifications._delivery_key("ev-x", "kid-2", "inbox")
    [(_, collection, filter, update, upsert)] = db.calls
    # Only a held record changes, and none is made.
    assert collection == notifications.DELIVERY_COLLECTION and filter == {"_id": key, "state": "held"}
    assert update["$set"]["state"] == "written" and upsert is False


def test_a_hold_a_later_pass_delivered_no_longer_shows(on, monkeypatch):
    db = _db()
    held = next(row for row in db[notifications.DELIVERY_COLLECTION].rows if row["channel"] == "inbox")
    held["_id"] = notifications._delivery_key("ev-held", "kid-1", "inbox")   # the seed's ids are only labels
    assert _events(_client(db, MANAGER).get(URL))["ev-held"]["in_app"]["held"] == 1
    # A guardian was verified; the next pass writes the notice (core/in_app_notices answers it written).
    _inbox_world(monkeypatch, lambda in_app_notices: type("R", (), {"upserted_id": "x"})())
    event = next(row for row in db["task_events"].rows if row["id"] == "ev-held")
    assert asyncio.run(notifications._deliver_inbox(db, "kid-1", event)) is True
    assert held["state"] == "written"
    assert _events(_client(db, MANAGER).get(URL))["ev-held"]["in_app"]["held"] == 0


@pytest.mark.parametrize("refused", [("notifications", [("event_id", 1)]),
                                     ("notification_deliveries", [("event_id", 1), ("channel", 1)])],
                         ids=["notifications", "deliveries"])
def test_the_ledgers_reads_have_indexes_and_a_refusal_stops_no_other_index(refused):
    db = _Writes()
    asyncio.run(notifications.ensure_indexes(db))
    made = {(name, str(keys)) for _, name, keys in db.calls}
    assert ("notifications", str([("event_id", 1)])) in made
    assert (notifications.DELIVERY_COLLECTION, str([("event_id", 1), ("channel", 1)])) in made
    assert ("task_events", str([("barn_id", 1), ("occurred_at", -1)])) in made
    one_refused = _Writes(fail=refused)
    asyncio.run(notifications.ensure_indexes(one_refused))
    still = {(name, str(keys)) for _, name, keys in one_refused.calls}
    assert made - still == {(refused[0], str(refused[1]))}
    assert notifications.PUSH_PROOF_REQUEST_COLLECTION in {name for _, name, _ in one_refused.calls}


def test_the_switch_is_checked_before_the_page_size_is_read(monkeypatch):
    monkeypatch.delenv("COMMS_FEATURES", raising=False)
    assert _client(_db(), MANAGER).get(URL, params={"limit": "many"}).status_code == 404
    monkeypatch.setenv("COMMS_FEATURES", "dispatch_ledger")
    body = _client(_db(), MANAGER).get(URL, params={"limit": "many"}).json()
    assert body["limit"] == ledger.LIMIT_DEFAULT
