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
def at(hour):
    return f"2026-01-01T{hour:02d}:00:00+00:00"   # distinct times: the sweep lists misses in time order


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


def task(db, tid, title, horses, hour):
    db.tasks.insert_one({"id": tid, "tenant_id": "default", "barn_id": BARN, "title": title, "category": "feed",
                         "status": "scheduled", "scheduled_at": at(hour), "window_start": at(hour), "window_end": at(hour),
                         "missed_at": None, "linked_horse_ids": horses})


def notes(db, uid):
    return list(db.notifications.find({"user_id": uid, "event_type": "care.missed"}, {"_id": 0}))


def told(db, uid):
    return [n["summary"] for n in notes(db, uid)]


def test_management_hears_every_miss_and_each_trainer_only_their_horses(client, db):
    task(db, "t_june", "June hay", ["h_june"], 1)
    task(db, "t_pip", "Pip water", ["h_pip"], 2)
    task(db, "t_yard", "Yard sweep", [], 3)
    task(db, "t_stale", "Stale feed", ["h_stale"], 4)
    task(db, "t_groomed", "Groomed feed", ["h_groomed"], 5)
    assert client.post("/api/care/missed/sweep", headers=h("mgr")).json()["stamped"] == 5
    for uid in ("adm", "mgr", "bo"):
        [note] = notes(db, uid)
        assert note["title"] == "5 care tasks missed", uid
        assert note["summary"] == "June hay, Pip water, Yard sweep, Stale feed and 1 more. Open Today's Tasks to acknowledge each one."
        assert note["subject_horse_ids"] == ["h_groomed", "h_june", "h_pip", "h_stale"]
    [june] = notes(db, "tr_june")
    assert june["title"] == "1 care task missed" and june["subject_horse_ids"] == ["h_june"]
    assert told(db, "tr_june") == ["June hay. Open Today's Tasks to acknowledge each one."]
    assert told(db, "tr_pip") == ["Pip water. Open Today's Tasks to acknowledge each one."]
    for uid in ("tr_none", "groom", "tr_away", "mgr_away"):
        assert told(db, uid) == [], uid


def test_a_removed_custodian_is_never_told_even_as_the_horses_trainer(client, db):
    db.horses.update_one({"id": "h_june"}, {"$set": {"removed_custodian_user_ids": ["tr_june", "bo"]}})
    task(db, "t_june", "June hay", ["h_june"], 1)
    task(db, "t_pip", "Pip water", ["h_pip"], 2)
    task(db, "t_both", "Shared paddock check", ["h_june", "h_pip"], 3)
    client.post("/api/care/missed/sweep", headers=h("mgr"))
    assert told(db, "tr_june") == []   # removed from June: neither June's miss nor the shared one
    assert told(db, "bo") == ["Pip water. Open Today's Tasks to acknowledge each one."]
    assert told(db, "tr_pip") == ["Pip water, Shared paddock check. Open Today's Tasks to acknowledge each one."]
    [summary] = told(db, "mgr")
    assert "June hay" in summary and "Pip water" in summary and "Shared paddock check" in summary


def test_a_miss_on_two_horses_tells_both_trainers(client, db):
    task(db, "t_both", "Shared paddock check", ["h_june", "h_pip"], 1)
    client.post("/api/care/missed/sweep", headers=h("mgr"))
    for uid in ("tr_june", "tr_pip"):
        [note] = notes(db, uid)
        assert note["summary"] == "Shared paddock check. Open Today's Tasks to acknowledge each one."
        assert note["subject_horse_ids"] == ["h_june", "h_pip"]


def test_the_current_trainer_is_told_not_a_legacy_one(client, db):
    # Every writer sets trainer_id (the horse page, a trainer move); a legacy trainer_user_id left behind names a
    # former trainer, who is not told.
    db.horses.update_one({"id": "h_june"}, {"$set": {"trainer_id": "tr_pip", "trainer_user_id": "tr_june"}})
    task(db, "t_june", "June hay", ["h_june"], 1)
    client.post("/api/care/missed/sweep", headers=h("mgr"))
    assert told(db, "tr_june") == [] and told(db, "tr_pip") == ["June hay. Open Today's Tasks to acknowledge each one."]


def test_suspended_closed_or_pending_accounts_are_not_told(client, db):
    db.users.update_one({"id": "bo"}, {"$set": {"account_status": "suspended"}})
    db.users.update_one({"id": "tr_june"}, {"$set": {"role_status": "pending_review"}})
    db.users.update_one({"id": "adm"}, {"$set": {"account_status": "closed"}})
    db.users.update_one({"id": "tr_pip"}, {"$set": {"disabled": True}})
    db.users.insert_one({"id": "mgr_off", "email": "mgr_off@example.test", "full_name": "Off", "role": "barn_manager",
                         "barn_id": BARN, "account_status": "disabled"})
    task(db, "t_pip", "Pip water", ["h_pip"], 2)
    task(db, "t_june", "June hay", ["h_june"], 1)
    client.post("/api/care/missed/sweep", headers=h("mgr"))
    assert told(db, "bo") == [] and told(db, "tr_june") == [] and told(db, "adm") == []
    assert told(db, "tr_pip") == [] and told(db, "mgr_off") == []
    assert told(db, "mgr") == ["June hay, Pip water. Open Today's Tasks to acknowledge each one."]


def test_two_sweeps_at_once_stamp_and_tell_once(client, db):
    import asyncio
    from core.db import db as app_db
    from core import care_lifecycle as cl
    task(db, "t_june", "June hay", ["h_june"], 1)

    async def both():
        return await asyncio.gather(cl.sweep_missed_care(app_db, tenant_id="default"),
                                    cl.sweep_missed_care(app_db, tenant_id="default"))
    stamped = client.portal.call(both)
    assert sum(stamped) == 1   # each task counted by the sweep that stamped it
    assert db.care_misses.count_documents({"task_id": "t_june"}) == 1
    assert len(told(db, "mgr")) == 1 and len(told(db, "tr_june")) == 1


def test_a_listed_owner_on_the_removed_list_is_still_told(client, db):
    db.horses.update_one({"id": "h_june"}, {"$set": {"removed_custodian_user_ids": ["tr_june", "bo"],
                                                     "secondary_owner_ids": ["bo"]}})
    task(db, "t_june", "June hay", ["h_june"], 1)
    client.post("/api/care/missed/sweep", headers=h("mgr"))
    assert told(db, "bo") == ["June hay. Open Today's Tasks to acknowledge each one."]
    assert told(db, "tr_june") == []   # on the list and no owner: still not told
