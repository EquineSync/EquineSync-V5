"""G-149: a lesson or training session made without choosing a trainer names no trainer.

The person who makes a record isn't always the one who teaches it. A trainer's own record names them, and a chosen
trainer is named by id and name. With nobody chosen the record keeps no trainer's name, so no screen can show the person
who booked it as the trainer; the record still keeps who made it (``created_by_user_id``).

Real app and MongoDB (the lesson-request tests' fixture).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from test_lesson_booking_requests import BARN, db, h, ok  # noqa: F401 (db is a fixture)

START = (datetime.now(timezone.utc) + timedelta(days=5)).replace(hour=10, minute=0, second=0, microsecond=0).isoformat()


@pytest.fixture(autouse=True)
def _horse(db):  # noqa: F811
    db.horses.insert_one({"id": "h_g149", "barn_id": BARN, "name": "Comet"})


def lesson(client, user, **fields):
    body = {"rider_id": "r_a", "start_time": START, "duration_min": 45, **fields}
    return ok(client.post("/api/lessons", headers=h(user), json=body))


def session(client, user, **fields):
    return ok(client.post("/api/training", headers=h(user), json={"horse_id": "h_g149", "date": START[:10], **fields}))


def named(row):
    """The record's trainer as (id, name), with "absent" where the record has no name at all."""
    return row.get("trainer_id"), row.get("trainer_name", "absent")


def test_a_lesson_a_manager_books_with_no_trainer_names_no_trainer(client, db):  # noqa: F811
    made = lesson(client, "manager_br")
    row = db.lessons.find_one({"id": made["id"]}, {"_id": 0})
    assert (named(made), named(row)) == ((None, "absent"), (None, "absent"))
    assert row["created_by_user_id"] == "manager_br"                       # who made it is still kept


def test_a_training_session_a_manager_logs_with_no_trainer_names_no_trainer(client, db):  # noqa: F811
    made = session(client, "manager_br")
    row = db.training.find_one({"id": made["id"]}, {"_id": 0})
    assert (named(made), named(row)) == ((None, "absent"), (None, "absent"))
    assert row.get("created_by_user_id") == "manager_br"


def test_no_answer_gives_a_sessions_created_by_user_id(client, db):  # noqa: F811
    """It is stored for the barn's record only: every answer that gives staff a session leaves the field out."""
    db.horses.insert_one({"id": "h_swap", "barn_id": BARN, "name": "Swap", "status": "active"})
    logged = session(client, "manager_br", trainer_id="trainer_br")

    def step(name, **body):
        return ok(client.post(f"/api/training/{logged['id']}/{name}", headers=h("manager_br"), json=body))

    def read(path, rows, user):
        return next(r for r in rows(ok(client.get(path, headers=h(user)))) if r["id"] == logged["id"])

    answers = {
        "logged": logged,
        "shared": step("share", owner_visible=True),
        "shared again": step("share", owner_visible=True),
        "substituted": step("substitute", substitute_horse_id="h_swap", reason="Rest day"),
        "manager's list": read("/api/training", lambda body: body, "manager_br"),
        "trainer's list": read("/api/training", lambda body: body, "trainer_br"),
        "operating center": read("/api/trainer/operating-center", lambda body: body["recent_training"], "trainer_br"),
        "performance": read("/api/owner-portal/training-performance", lambda body: body["ride_logs"], "manager_br"),
        "cancelled": step("cancel", reason="Weather"),
    }
    assert {name: row["id"] for name, row in answers.items()} == dict.fromkeys(answers, logged["id"])
    assert [name for name, row in answers.items() if "created_by_user_id" in row] == []
    assert db.training.find_one({"id": logged["id"]}).get("created_by_user_id") == "manager_br"


def test_the_rider_reads_no_trainer_on_a_lesson_that_has_none(client, db):  # noqa: F811
    made = lesson(client, "manager_br")
    for path, rows in (("/api/lessons", lambda body: body), ("/api/my-lessons", lambda body: body["lessons"])):
        row = next(r for r in rows(ok(client.get(path, headers=h("rider_br")))) if r["id"] == made["id"])
        assert row.get("trainer_name") is None, path


def test_a_lesson_a_manager_books_for_a_trainer_names_that_trainer(client, db):  # noqa: F811
    made = lesson(client, "manager_br", trainer_id="trainer_br")
    assert named(db.lessons.find_one({"id": made["id"]}, {"_id": 0})) == ("trainer_br", "Name trainer_br")


def test_a_training_session_a_manager_logs_for_a_trainer_names_that_trainer(client, db):  # noqa: F811
    made = session(client, "manager_br", trainer_id="trainer_br")
    assert named(db.training.find_one({"id": made["id"]}, {"_id": 0})) == ("trainer_br", "Name trainer_br")


def test_a_trainers_own_records_name_them(client, db):  # noqa: F811
    booked, logged = lesson(client, "trainer_br"), session(client, "trainer_br")
    assert named(db.lessons.find_one({"id": booked["id"]}, {"_id": 0})) == ("trainer_br", "Name trainer_br")
    assert named(db.training.find_one({"id": logged["id"]}, {"_id": 0})) == ("trainer_br", "Name trainer_br")
