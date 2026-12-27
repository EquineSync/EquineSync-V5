"""FF-11-R010: a replayed owner care request sends the notices its first answer lost, and never one twice.

Behind CARE_OWNER_OPERATIONS_ENABLED (off), inside CARE_OWNER_REQUESTS_ENABLED. A crash or a lost answer between a
request's write and its notices leaves the change stored and the notices unsent; the resend with the same request id,
or the same person's same withdrawal or cancellation, replays the stored change and now sends whichever of its notices
is still missing, under the stable id each notice already has. Fake DB, no network, no Mongo.
"""
from __future__ import annotations

import pytest

from core import care_owner_requests as cor
from core import in_app_notices

from .test_care_owner_requests import URL, _client, _db, _post
from .test_community_help import MANAGER, OWNER, _capture_audit

BODY = {"request_id": "req-ops-0001", "category": "care_change", "details": "Extra hay at night"}
TOLD = {"owner-1", "manager-1", "admin-1"}   # the requester's receipt and barn management (test_..._messaging)


@pytest.fixture
def requests_on(monkeypatch):
    monkeypatch.setenv(cor.ENV, "1")
    return _capture_audit(monkeypatch)


@pytest.fixture
def on(monkeypatch, requests_on):
    monkeypatch.setenv(cor.OPERATIONS_ENV, "1")
    return requests_on


def _notices(db, event):
    return [n for n in db.notifications.rows if n["event_type"] == f"care_owner_request.{event}"]


def _notices_lost(monkeypatch):
    """Every notice write fails, as when the process stops between the write and its notices."""
    async def lost(db, doc, **kwargs):
        raise RuntimeError("the process stopped before this notice was written")
    monkeypatch.setattr(in_app_notices, "insert_one", lost)


def _submit_with_notices_lost(monkeypatch, db):
    with monkeypatch.context() as m:
        _notices_lost(m)
        first = _client(db, OWNER).post(URL, json=BODY)
    assert first.status_code == 200, first.text
    assert first.json()["replayed"] is False and _notices(db, "submitted") == []
    return first.json()["request"]["id"]


def test_the_switch_is_off_unless_set(monkeypatch):
    monkeypatch.delenv(cor.OPERATIONS_ENV, raising=False)
    assert cor.operations_enabled() is False
    assert cor.operations_enabled({}) is False and cor.operations_enabled({cor.OPERATIONS_ENV: "no"}) is False
    assert cor.operations_enabled({cor.OPERATIONS_ENV: " On "}) is True


def test_with_the_switch_off_a_replay_sends_no_lost_notice(requests_on, monkeypatch):
    db = _db()
    _submit_with_notices_lost(monkeypatch, db)
    again = _client(db, OWNER).post(URL, json=BODY)
    assert again.status_code == 200 and again.json()["replayed"] is True
    assert _notices(db, "submitted") == []   # as before this change: the lost notices stay lost


def test_a_replayed_submit_sends_the_notices_the_first_answer_lost(on, monkeypatch):
    audit = on
    db = _db()
    rid = _submit_with_notices_lost(monkeypatch, db)
    again = _client(db, OWNER).post(URL, json=BODY)
    assert again.status_code == 200 and again.json()["replayed"] is True
    assert again.json()["request"]["id"] == rid and len(db[cor.COLLECTION].rows) == 1   # one request, as stored
    got = {n["user_id"]: n for n in _notices(db, "submitted")}
    assert set(got) == TOLD
    assert got["manager-1"]["title"] == "New care request for Bella" and got["owner-1"]["title"] == "Care request sent"
    assert all(n["event_id"] == rid for n in got.values())
    assert [a["action"] for a in audit].count("care.owner_request.submitted") == 1   # the replay adds no audit row


def test_a_replay_sends_only_the_notices_still_missing_and_never_one_twice(on):
    db = _db()
    first = _post(db, OWNER, **BODY)
    assert first.status_code == 200
    sent = {n["user_id"]: n["_id"] for n in _notices(db, "submitted")}
    assert set(sent) == TOLD
    db.notifications.rows[:] = [n for n in db.notifications.rows if n["user_id"] != "manager-1"]   # one was lost
    for _ in range(2):
        assert _post(db, OWNER, **BODY).json()["replayed"] is True
    again = {n["user_id"]: n["_id"] for n in _notices(db, "submitted")}
    assert again == sent   # the lost one is back under its own id, and nobody has two
    assert len(_notices(db, "submitted")) == 3


def test_a_replayed_submit_of_a_request_since_withdrawn_tells_nobody_it_is_new(on, monkeypatch):
    db = _db()
    rid = _submit_with_notices_lost(monkeypatch, db)
    assert _client(db, OWNER).post(f"{URL}/{rid}/withdraw").status_code == 200
    assert {n["user_id"] for n in _notices(db, "withdrawn")} == TOLD
    again = _client(db, OWNER).post(URL, json=BODY)
    assert again.status_code == 200 and again.json()["replayed"] is True
    assert again.json()["request"]["status"] == "withdrawn"
    assert _notices(db, "submitted") == []   # no "new care request" for one already withdrawn


def test_a_replayed_withdrawal_sends_the_notices_its_first_answer_lost(on, monkeypatch):
    audit = on
    db = _db()
    rid = _post(db, OWNER, **BODY).json()["request"]["id"]
    path = f"{URL}/{rid}/withdraw"
    with monkeypatch.context() as m:
        _notices_lost(m)
        first = _client(db, OWNER).post(path)
    assert first.status_code == 200 and first.json()["replayed"] is False and _notices(db, "withdrawn") == []
    again = _client(db, OWNER).post(path)
    assert again.status_code == 200 and again.json()["replayed"] is True
    assert {n["user_id"] for n in _notices(db, "withdrawn")} == TOLD
    assert _client(db, OWNER).post(path).json()["replayed"] is True
    assert len(_notices(db, "withdrawn")) == 3   # a third send tells nobody again
    assert [a["action"] for a in audit].count("care.owner_request.withdrawn") == 1


def test_a_replayed_cancellation_sends_the_notices_its_first_answer_lost(on, monkeypatch):
    db = _db()
    rid = _post(db, OWNER, **BODY).json()["request"]["id"]
    path = f"{URL}/{rid}/cancel"
    with monkeypatch.context() as m:
        _notices_lost(m)
        first = _client(db, MANAGER).post(path, json={"reason": "Vet visit first"})
    assert first.status_code == 200 and _notices(db, "cancelled") == []
    again = _client(db, MANAGER).post(path, json={"reason": "Vet visit first"})
    assert again.status_code == 200 and again.json()["replayed"] is True
    told = {n["user_id"]: n for n in _notices(db, "cancelled")}
    assert set(told) == {"owner-1", "admin-1"}   # the requester and barn management, never the one who cancelled
    assert "Vet visit first" in told["owner-1"]["summary"]


def test_a_replay_from_someone_who_no_longer_speaks_for_the_horse_is_refused_and_tells_nobody(on, monkeypatch):
    db = _db()
    _submit_with_notices_lost(monkeypatch, db)
    next(h for h in db.horses.rows if h["id"] == "horse-2")["owner_id"] = "owner-9"   # Bella has a new owner
    again = _client(db, OWNER).post(URL, json=BODY)
    assert again.status_code in (403, 404)   # checked before the replay, as before this change
    assert _notices(db, "submitted") == []
