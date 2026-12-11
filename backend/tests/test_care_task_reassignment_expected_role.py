"""FF-21-R003 follow-up: a move may say the role the task had when it was read (expected_assignee_role), beside the
person (expected_assignee_user_id). A task held by a role has no person, so the person alone cannot show that another
lead changed its role meanwhile; with the role stated, that move is refused as stale, in the same words and code.
Through the real task router on a fake DB; no Mongo. Every state here is the fixture's seeded task (nobody holds it and
it has no role) or is reached from it through the route itself, except the switched-off test's starting role, which is
set on the row.
"""
from __future__ import annotations

import pytest

from core import care_task_reassignment as ctr

from .test_care_task_reassignment import _move, _task
from .test_community_help import MANAGER, TRAINER, _seeded_db


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv(ctr.ENV, "1")


def _held(db):
    task = _task(db)
    return {"assignee_user_id": task.get("assignee_user_id") or None, "assignee_role": task.get("assignee_role") or None}


def _moves(db):
    return [r for r in db[ctr.COLLECTION].rows if r.get("state") == "committed"]


def test_a_role_changed_by_another_lead_makes_the_move_stale(on):
    db = _seeded_db()
    assert _move(db, assignee_role="groom", reason="Morning feed goes to the grooms").status_code == 200
    # A lead opens the form here: the task has no person and the groom role. Then another lead moves it.
    assert _move(db, user=TRAINER, assignee_role="trainer", reason="Trainers take it today").status_code == 200
    stale = _move(db, assignee_user_id=None, assignee_role="working_student", reason="Students cover",
                  expected_assignee_user_id=None, expected_assignee_role="groom")
    assert stale.status_code == 409, stale.text
    detail = stale.json()["detail"]
    assert detail["code"] == "care_reassign_stale"
    assert detail["message"] == "This task was moved since you opened it; reload it."
    assert detail["current"] == {"assignee_user_id": None, "assignee_role": "trainer"}
    assert _held(db) == {"assignee_user_id": None, "assignee_role": "trainer"}   # nothing moved
    assert len(_moves(db)) == 2 and not [r for r in db[ctr.COLLECTION].rows if r.get("state") == "pending"]
    # Read again, the same move names the role the task has now, and lands.
    ok = _move(db, assignee_user_id=None, assignee_role="working_student", reason="Students cover",
               expected_assignee_user_id=None, expected_assignee_role="trainer")
    assert ok.status_code == 200, ok.text
    assert _held(db) == {"assignee_user_id": None, "assignee_role": "working_student"}


def test_an_unassigned_task_given_a_role_meanwhile_is_stale_for_the_form_that_saw_none(on):
    db = _seeded_db()
    assert _held(db) == {"assignee_user_id": None, "assignee_role": None}   # the form opens on an unassigned task
    assert _move(db, user=TRAINER, assignee_role="groom", reason="Grooms take the feed").status_code == 200
    stale = _move(db, assignee_user_id="groom-1", assignee_role=None, reason="Sam has it",
                  expected_assignee_user_id=None, expected_assignee_role=None)
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "care_reassign_stale"
    assert stale.json()["detail"]["current"] == {"assignee_user_id": None, "assignee_role": "groom"}
    assert _held(db) == {"assignee_user_id": None, "assignee_role": "groom"}


@pytest.mark.parametrize("expected, status", [
    ({"expected_assignee_user_id": "groom-1", "expected_assignee_role": "groom"}, 200),      # both as they are
    ({"expected_assignee_user_id": "groom-1", "expected_assignee_role": "trainer"}, 409),    # the role differs
    ({"expected_assignee_user_id": "trainer-1", "expected_assignee_role": "groom"}, 409),    # the person differs
    ({"expected_assignee_user_id": "groom-1", "expected_assignee_role": None}, 409),         # a role where none was seen
    ({"expected_assignee_role": "groom"}, 200),                                              # the role alone, as it is
    ({"expected_assignee_role": "trainer"}, 409),                                            # the role alone, differing
    ({"expected_assignee_user_id": "groom-1"}, 200),     # the person alone: the role is not stated, so not compared
    ({}, 200),                                           # nothing stated: nothing compared
], ids=["both-match", "role-differs", "person-differs", "role-unseen", "role-only-match", "role-only-differs",
        "person-only", "nothing-stated"])
def test_either_stated_field_differing_is_stale_and_an_unstated_one_is_not_compared(on, expected, status):
    db = _seeded_db()
    # One governed move leaves the task with a person and a role (the route keeps a field the body leaves out).
    assert _move(db, assignee_user_id="groom-1", assignee_role="groom", reason="Sam, as a groom").status_code == 200
    r = _move(db, assignee_user_id="trainer-1", assignee_role=None, reason="Covering", **expected)
    assert r.status_code == status, r.text
    if status == 409:
        assert r.json()["detail"]["code"] == "care_reassign_stale"
        assert r.json()["detail"]["current"] == {"assignee_user_id": "groom-1", "assignee_role": "groom"}
        assert _held(db) == {"assignee_user_id": "groom-1", "assignee_role": "groom"}
    else:
        assert _held(db) == {"assignee_user_id": "trainer-1", "assignee_role": None}


@pytest.mark.parametrize("start", [None, "groom-1"], ids=["nobody-holds-it", "a-person-holds-it"])
def test_no_role_stated_as_none_lands_on_a_task_that_has_no_role(on, start):
    # What the form sends for a row with no role: the person it saw (or none) and a role of None.
    db = _seeded_db()
    if start:
        assert _move(db, assignee_user_id=start, assignee_role=None, reason="Sam has it").status_code == 200
    assert _held(db) == {"assignee_user_id": start, "assignee_role": None}
    ok = _move(db, assignee_user_id="trainer-1", assignee_role=None, reason="Covering",
               expected_assignee_user_id=start, expected_assignee_role=None)
    assert ok.status_code == 200, ok.text
    assert _held(db) == {"assignee_user_id": "trainer-1", "assignee_role": None}


def test_an_empty_role_means_no_role(on):
    db = _seeded_db()
    ok = _move(db, assignee_user_id="groom-1", reason="Sam has it", expected_assignee_user_id="", expected_assignee_role="")
    assert ok.status_code == 200, ok.text
    assert _held(db) == {"assignee_user_id": "groom-1", "assignee_role": None}


def test_a_resend_of_a_move_that_landed_is_replayed_though_its_expected_role_is_now_old(on):
    db = _seeded_db()
    assert _move(db, assignee_role="groom", reason="Grooms take the feed").status_code == 200
    body = dict(assignee_user_id=None, assignee_role="trainer", reason="Trainers today", client_reassign_id="attempt-1",
                expected_assignee_user_id=None, expected_assignee_role="groom")
    first = _move(db, **body)
    assert first.status_code == 200 and first.json()["replayed"] is False
    again = _move(db, **body)   # the answer was lost and the same move is sent again: the task now has the trainer role
    assert again.status_code == 200, again.text
    assert again.json()["replayed"] is True
    assert _held(db) == {"assignee_user_id": None, "assignee_role": "trainer"}
    assert len(_moves(db)) == 2


def test_off_the_expected_role_is_not_read(monkeypatch):
    monkeypatch.delenv(ctr.ENV, raising=False)
    db = _seeded_db()
    _task(db)["assignee_role"] = "groom"
    r = _move(db, user=MANAGER, assignee_role="trainer", expected_assignee_role="working_student")
    assert r.status_code == 200 and _task(db)["assignee_role"] == "trainer"
    assert db[ctr.COLLECTION].rows == []
