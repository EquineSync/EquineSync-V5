"""Reasoned, atomic reassignment of a care task (FF-21-R003), behind
CARE_REASSIGNMENT_ENABLED. Through the real task router on a fake DB; no Mongo.
"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import care_task_reassignment as ctr
from task_engine import build_router

from .test_community_help import GROOM, MANAGER, OWNER, TRAINER, _seeded_db, _user

URL = "/api/tasks/{}/reassign"


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv(ctr.ENV, "1")


def _client(db, user):
    async def current():
        return dict(user)
    app = FastAPI()
    app.include_router(build_router(db, current), prefix="/api")
    return TestClient(app)


def _task(db, tid="task-feed"):
    return next(r for r in db.tasks.rows if r["id"] == tid)


def _move(db, user=MANAGER, tid="task-feed", **body):
    return _client(db, user).post(URL.format(tid), json=body)


def test_off_keeps_the_earlier_behaviour(monkeypatch):
    monkeypatch.delenv(ctr.ENV, raising=False)
    db = _seeded_db()
    r = _move(db, assignee_user_id="groom-1")  # no reason needed
    assert r.status_code == 200 and _task(db)["assignee_user_id"] == "groom-1"
    assert db[ctr.COLLECTION].rows == []


def test_a_reasoned_move_is_recorded_and_releases_the_previous_assignee(on):
    db = _seeded_db()
    _task(db)["assignee_user_id"] = "trainer-1"
    r = _move(db, assignee_user_id="groom-1", reason="Trainer is at a show today")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["task"]["assignee_user_id"] == "groom-1" and body["replayed"] is False
    rec = body["reassignment"]
    assert rec["before"] == {"assignee_user_id": "trainer-1", "assignee_role": None}
    assert rec["after"] == {"assignee_user_id": "groom-1", "assignee_role": None}
    assert rec["reason"] == "Trainer is at a show today" and rec["released_user_id"] == "trainer-1"
    assert rec["reassigned_by"]["user_id"] == "manager-1"
    event = next(e for e in db.task_events.rows if e["event_type"] == "task.reassigned")
    assert event["payload_snapshot"]["reason"] == "Trainer is at a show today"
    assert event["payload_snapshot"]["previous_assignee_user_id"] == "trainer-1"


def test_a_reason_is_required(on):
    db = _seeded_db()
    for body in ({"assignee_user_id": "groom-1"}, {"assignee_user_id": "groom-1", "reason": "   "},
                 {"assignee_user_id": "groom-1", "reason": "x" * 501}):
        r = _move(db, **body)
        assert r.status_code == 422, body
    assert _task(db)["assignee_user_id"] is None and db[ctr.COLLECTION].rows == []


def test_only_barn_management_or_a_trainer_moves_a_task(on):
    db = _seeded_db()
    for who in (GROOM, OWNER):
        assert _move(db, who, assignee_user_id="groom-1", reason="r").status_code == 403
    assert _move(db, TRAINER, assignee_user_id="groom-1", reason="Covering").status_code == 200


def test_the_assignee_must_be_current_staff_of_this_barn(on):
    db = _seeded_db()
    db.seed("users", [_user("groom-suspended", "groom", account_status="suspended"),
                      _user("groom-disabled", "groom", disabled=True),
                      _user("groom-b2", "groom", barn_id="barn-2")])
    for person in ("owner-1", "rider-1", "groom-suspended", "groom-disabled", "groom-b2", "nobody"):
        r = _move(db, assignee_user_id=person, reason="Covering")
        assert r.status_code == 422 and r.json()["detail"]["code"] == "care_reassign_not_eligible", person
    r = _move(db, assignee_role="horse_owner", reason="Covering")
    assert r.json()["detail"]["code"] == "care_reassign_not_eligible"
    assert _task(db)["assignee_user_id"] is None and db[ctr.COLLECTION].rows == []
    assert _move(db, assignee_role="groom", reason="Any groom").status_code == 200


def test_a_closed_task_cannot_be_moved(on):
    db = _seeded_db()
    r = _move(db, tid="task-done", assignee_user_id="groom-1", reason="Late")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "care_task_closed"
    assert _task(db, "task-done")["assignee_user_id"] is None


def test_another_barns_task_is_not_found(on):
    db = _seeded_db()
    db.seed("tasks", [{**_task(db), "id": "task-b2", "barn_id": "barn-2"}])
    assert _move(db, tid="task-b2", assignee_user_id="groom-1", reason="r").status_code == 404
    assert _move(db, tid="task-b2", assignee_user_id="groom-1").status_code == 404  # not 422: nothing to learn
    assert _task(db, "task-b2")["assignee_user_id"] is None


def test_no_change_and_a_stale_view_are_refused(on):
    db = _seeded_db()
    _task(db)["assignee_user_id"] = "groom-1"
    assert _move(db, assignee_user_id="groom-1", reason="Same").json()["detail"]["code"] == "care_reassign_no_change"
    assert _move(db, reason="Nothing named").json()["detail"]["code"] == "care_reassign_no_change"
    stale = _move(db, assignee_user_id="trainer-1", reason="Covering", expected_assignee_user_id="trainer-2")
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "care_reassign_stale"
    assert stale.json()["detail"]["current"]["assignee_user_id"] == "groom-1"
    ok = _move(db, assignee_user_id="trainer-1", reason="Covering", expected_assignee_user_id="groom-1")
    assert ok.status_code == 200


def test_a_resend_is_a_replay_and_a_reused_id_is_refused(on):
    db = _seeded_db()
    first = _move(db, assignee_user_id="groom-1", reason="Covering", client_reassign_id="op-1")
    again = _move(db, assignee_user_id="groom-1", reason="Covering", client_reassign_id="op-1")
    assert first.status_code == again.status_code == 200
    assert again.json()["replayed"] is True and again.json()["reassignment"]["id"] == first.json()["reassignment"]["id"]
    assert len(db[ctr.COLLECTION].rows) == 1
    assert sum(e["event_type"] == "task.reassigned" for e in db.task_events.rows) == 1
    reused = _move(db, assignee_user_id="trainer-1", reason="Covering", client_reassign_id="op-1")
    assert reused.status_code == 409 and reused.json()["detail"]["code"] == "care_reassign_id_reused"
    assert _task(db)["assignee_user_id"] == "groom-1"


def test_two_leads_moving_the_same_task_cannot_both_land(on, monkeypatch):
    db = _seeded_db()
    coll = type(db.tasks)
    real_find = coll.find_one
    left = {"n": 1}

    async def find_one(self, query, *a, **k):
        row = await real_find(self, query, *a, **k)
        if row and self.name == "tasks" and left["n"] > 0:  # read before the other lead's move landed
            left["n"] -= 1
            return {**row, "assignee_user_id": None}
        return row

    _task(db)["assignee_user_id"] = "trainer-2"  # the other lead's move, already written
    monkeypatch.setattr(coll, "find_one", find_one)
    r = _move(db, assignee_user_id="groom-1", reason="Covering")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "care_reassign_conflict"
    assert r.json()["detail"]["current"]["assignee_user_id"] == "trainer-2"
    assert _task(db)["assignee_user_id"] == "trainer-2" and db[ctr.COLLECTION].rows == []


def test_a_move_grants_nothing_else(on):
    db = _seeded_db()
    _move(db, assignee_user_id="groom-1", reason="Covering")
    assert db.written <= {"tasks", "task_events", ctr.COLLECTION}
