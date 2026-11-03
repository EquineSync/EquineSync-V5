"""C79 (founder, 3 Nov 2026: (b)): missed care is told to barn management (admin, barn owner, barn manager) and to
the trainer assigned to each horse, in that barn, and never to anyone the horse's owner removed (FD-27). A trainer
hears only about the horses they train; grooms, other trainers and other barns hear nothing. Real app and MongoDB."""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN, OTHER = "barn_c79", "barn_c79_other"
USERS = {"adm": ("admin", BARN), "mgr": ("barn_manager", BARN), "bo": ("barn_owner", BARN),
         "tr_june": ("trainer", BARN), "tr_pip": ("trainer", BARN), "tr_none": ("trainer", BARN),
         "groom": ("groom", BARN), "tr_away": ("trainer", OTHER), "mgr_away": ("barn_manager", OTHER)}
OLD = "2026-01-01T06:00:00+00:00"


def h(user):
    role, barn = USERS[user]
    return {"Authorization": f"Bearer {create_token(user, role, barn)}"}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    for barn in (BARN, OTHER):
        db.barns.insert_one({"id": barn, "name": barn, "status": "active"})
    for uid, (role, barn) in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role,
                             "barn_id": barn, "email_verified": True, "account_status": "active", "role_status": "active"})
    db.horses.insert_many([
        {"id": "h_june", "barn_id": BARN, "name": "June", "trainer_user_id": "tr_june"},
        {"id": "h_pip", "barn_id": BARN, "name": "Pip", "trainer_id": "tr_pip"},
        # A stale trainer id: another barn's trainer, then a groom. Neither is told.
        {"id": "h_stale", "barn_id": BARN, "name": "Stale", "trainer_user_id": "tr_away"},
        {"id": "h_groomed", "barn_id": BARN, "name": "Groomed", "trainer_user_id": "groom"}])
    return db


def task(db, tid, title, horses):
    db.tasks.insert_one({"id": tid, "tenant_id": "default", "barn_id": BARN, "title": title, "category": "feed",
                         "status": "scheduled", "scheduled_at": OLD, "window_start": OLD, "window_end": OLD,
                         "missed_at": None, "linked_horse_ids": horses})


def told(db, uid):
    return [n["summary"] for n in db.notifications.find({"user_id": uid, "event_type": "care.missed"})]


def test_management_hears_every_miss_and_each_trainer_only_their_horses(client, db):
    task(db, "t_june", "June hay", ["h_june"])
    task(db, "t_pip", "Pip water", ["h_pip"])
    task(db, "t_yard", "Yard sweep", [])
    task(db, "t_stale", "Stale feed", ["h_stale"])
    task(db, "t_groomed", "Groomed feed", ["h_groomed"])
    assert client.post("/api/care/missed/sweep", headers=h("mgr")).json()["stamped"] == 5
    for uid in ("adm", "mgr", "bo"):
        [summary] = told(db, uid)
        assert all(t in summary for t in ("June hay", "Pip water", "Yard sweep", "Stale feed")), (uid, summary)
    assert told(db, "tr_june") == ["June hay. Open Today to acknowledge each one."]
    assert told(db, "tr_pip") == ["Pip water. Open Today to acknowledge each one."]
    for uid in ("tr_none", "groom", "tr_away", "mgr_away"):
        assert told(db, uid) == [], uid


def test_a_removed_custodian_is_never_told_even_as_the_horses_trainer(client, db):
    db.horses.update_one({"id": "h_june"}, {"$set": {"removed_custodian_user_ids": ["tr_june", "bo"]}})
    task(db, "t_june", "June hay", ["h_june"])
    task(db, "t_pip", "Pip water", ["h_pip"])
    client.post("/api/care/missed/sweep", headers=h("mgr"))
    assert told(db, "tr_june") == []
    assert told(db, "bo") == ["Pip water. Open Today to acknowledge each one."]
    [summary] = told(db, "mgr")
    assert "June hay" in summary and "Pip water" in summary
