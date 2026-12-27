"""FD-27 on GET /pulse/today (#1772; the lead, #1700, 28 Nov 23:37Z): the pulse's counts of horse records leave out a
horse whose owner removed the reader, with the fence /dashboard/summary, GET /tasks/today and the watch glance apply
(core.horse_scope.fence_clause): its horses, its day's tasks, its open and urgent alerts, and its open owner requests.

A reader the fence doesn't reach counts as before. The plan card is the barn's plan, not a horse record: it keeps the
barn's real horse count, as the summary kept billing (#1762) and as the founder's "Removal is not retroactive: the
removed user retains the information they already hold about the horse, such as payments made or due" (FD-27).

mgr_removed, groom_removed and rider_removed are fenced from h_fenced; mgr_other and rider_other, in the same barn, are
fenced from nothing; h_open has no fence. The clock is pinned to one instant for the pulse, the summary and
GET /tasks/today. Real app, normal JWTs, real MongoDB; every record is synthetic.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import task_engine
from core.auth import create_token
from routes import dashboard, pulse

BARN = "barn_pulse_fd27"
USERS = {"mgr_removed": "barn_manager", "mgr_other": "barn_manager", "groom_removed": "groom",
         "trainer_removed": "trainer", "rider_removed": "rider", "rider_other": "rider"}
REMOVED = ["mgr_removed", "groom_removed", "trainer_removed", "rider_removed"]
NOW = datetime(2031, 1, 15, 12, 0, tzinfo=timezone.utc)   # noon on a UTC barn's clock: the day's ends are far away


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}"}


@pytest.fixture(autouse=True)
def one_instant(monkeypatch):
    monkeypatch.setattr(pulse, "_now_utc", lambda: NOW)
    monkeypatch.setattr(dashboard, "_now_utc", lambda: NOW)
    monkeypatch.setattr(task_engine, "now_utc", lambda: NOW)


def _task(db, tid, horses, status="scheduled", when=NOW - timedelta(hours=3)):
    stamp = when.isoformat()
    db.tasks.insert_one({"id": tid, "tenant_id": "default", "barn_id": BARN, "title": tid, "category": "feed",
                         "status": status, "priority": "standard", "scheduled_at": stamp, "window_start": stamp,
                         "window_end": (when + timedelta(hours=1)).isoformat(), "linked_horse_ids": horses})


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Pulse Fence Barn", "status": "active", "timezone": "UTC"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role,
                             "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active"})
    db.horses.insert_many([{"id": "h_fenced", "barn_id": BARN, "name": "Fenced", "removed_custodian_user_ids": REMOVED},
                           {"id": "h_open", "barn_id": BARN, "name": "Open"}])
    # Today's work: to do on the fenced horse, on the open one, on both, on none; and one done on each horse.
    for tid, horses in (("t_fenced", ["h_fenced"]), ("t_open", ["h_open"]), ("t_both", ["h_open", "h_fenced"]),
                        ("t_yard", [])):
        _task(db, tid, horses)
    _task(db, "t_fenced_done", ["h_fenced"], "completed")
    _task(db, "t_open_done", ["h_open"], "completed")
    # Alerts: the only urgent one is on the fenced horse; a closed one is never counted.
    db.horse_ledger_alerts.insert_many([
        {"id": "a_fenced_urgent", "barn_id": BARN, "horse_id": "h_fenced", "status": "open", "severity": "urgent"},
        {"id": "a_fenced_ack", "barn_id": BARN, "horse_id": "h_fenced", "status": "acknowledged", "severity": "watch"},
        {"id": "a_open", "barn_id": BARN, "horse_id": "h_open", "status": "open", "severity": "watch"},
        {"id": "a_open_closed", "barn_id": BARN, "horse_id": "h_open", "status": "closed", "severity": "urgent"}])
    db.service_requests.insert_many([
        {"id": "sr_fenced", "barn_id": BARN, "horse_id": "h_fenced", "source": "owner_care_ledger", "status": "new"},
        {"id": "sr_open", "barn_id": BARN, "horse_id": "h_open", "source": "owner_care_ledger", "status": "in_progress"}])
    db.account_usage_limits.insert_one({"account_id": BARN, "horse_limit": 1})
    db[pulse.VISIBILITY_POLICY_COLLECTION].insert_one({"barn_id": BARN, "mode": "community"})
    return db


def cards(client, user):
    response = client.get("/api/pulse/today", headers=h(user))
    assert response.status_code == 200, response.text[:300]
    body = response.json()
    assert (body["scope"]["kind"], body["scope"]["barn_id"]) == ("facility", BARN), body["scope"]
    return body["cards"]


def work(card):
    return card["pending"], card["completed"], card["count"], card["tone"]


def care(card):
    return card["horses"], card["open_alerts"], card["urgent_alerts"], card["tone"]


def requests(card):
    return card["pending"], card["count"], card["tone"]


@pytest.mark.parametrize("user", ["mgr_removed", "groom_removed", "trainer_removed"])
def test_todays_work_counts_no_task_of_a_fenced_horse(client, db, user):
    """A task on the fenced horse and another is left out, as GET /tasks/today leaves it out; one with no horse still
    counts. For a manager and for barn staff alike: the fence follows the person, not the role."""
    assert work(cards(client, user)["todays_work"]) == (2, 1, 3, "attention")   # t_open, t_yard; t_open_done


def test_todays_work_is_as_before_for_a_reader_fenced_from_nothing(client, db):
    assert work(cards(client, "mgr_other")["todays_work"]) == (4, 2, 6, "attention")


@pytest.mark.parametrize("user", ["mgr_removed", "groom_removed"])
def test_horse_care_counts_no_fenced_horse_and_no_alert_on_one(client, db, user):
    """The fenced horse, and its open and acknowledged alerts, are left out; so the card's tone no longer says urgent,
    since the only urgent alert is on that horse."""
    assert care(cards(client, user)["horse_care"]) == (1, 1, 0, "attention")


def test_horse_care_is_as_before_for_a_reader_fenced_from_nothing(client, db):
    assert care(cards(client, "mgr_other")["horse_care"]) == (2, 3, 1, "urgent")


def test_an_owner_safe_readers_shared_horse_count_leaves_out_a_fenced_horse(client, db):
    """A rider in a barn whose policy shares the horse count: the count leaves out a horse whose owner removed them, as
    the summary's shared count does (routes/dashboard._withheld_summary). Alerts stay hidden from them, as before."""
    assert care(cards(client, "rider_removed")["horse_care"]) == (1, 0, 0, "neutral")
    assert care(cards(client, "rider_other")["horse_care"]) == (2, 0, 0, "neutral")


def test_owner_requests_count_none_on_a_fenced_horse(client, db):
    """Each owner request names a horse, and GET /service-requests leaves out one on a fenced horse (#1777)."""
    assert requests(cards(client, "mgr_removed")["owner_requests"]) == (1, 1, "attention")
    assert requests(cards(client, "mgr_other")["owner_requests"]) == (2, 2, "attention")


def test_owner_requests_on_a_fenced_horse_alone_leave_the_card_quiet(client, db):
    db.service_requests.delete_one({"id": "sr_open"})
    assert requests(cards(client, "mgr_removed")["owner_requests"]) == (0, 0, "neutral")
    assert requests(cards(client, "mgr_other")["owner_requests"]) == (1, 1, "attention")


@pytest.mark.parametrize("user", ["mgr_removed", "mgr_other"])
def test_the_plan_card_keeps_the_barns_real_horse_count(client, db, user):
    """The plan is the barn's, and its limit counts every horse in it: a fenced horse still counts toward it, so a
    removed manager is told the barn is over its limit when it is (FD-27: payments made or due are retained)."""
    plan = cards(client, user)["plan_usage"]
    assert (plan["active_horses"], plan["horse_limit"], plan["over_limit"], plan["tone"]) == (2, 1, True, "attention")


@pytest.mark.parametrize("user", ["mgr_removed", "mgr_other"])
def test_the_pulse_and_the_summary_and_the_days_task_list_now_agree(client, db, user):
    """The reason for #1772: after #1762 the summary fenced its counts and the pulse did not, so for a fenced reader
    they disagreed. The horse count matches the summary's, and the day's work matches the tasks of the day that
    GET /tasks/today lists. That list also carries earlier days' open work, which the pulse's card never counted (the
    review at 71602979): one such task is seeded, and only the day's own tasks are compared."""
    _task(db, "t_open_yesterday", ["h_open"], when=NOW - timedelta(days=1))
    pulse_cards = cards(client, user)
    summary = client.get("/api/dashboard/summary", headers=h(user))
    assert summary.status_code == 200, summary.text[:300]
    assert pulse_cards["horse_care"]["horses"] == summary.json()["total_horses"]
    today = client.get("/api/tasks/today", headers=h(user))
    assert today.status_code == 200, today.text[:300]
    listed = {task["id"]: task["scheduled_at"] for group in today.json()["groups"].values() for task in group}
    assert "t_open_yesterday" in listed
    of_the_day = sorted(tid for tid, when in listed.items() if when.startswith(NOW.date().isoformat()))
    assert pulse_cards["todays_work"]["count"] == len(of_the_day), of_the_day


def test_every_count_is_as_before_with_no_fence_in_the_barn(client, db):
    """No fence anywhere: the removed reader's counts are the other reader's, record for record."""
    db.horses.update_one({"id": "h_fenced"}, {"$unset": {"removed_custodian_user_ids": ""}})
    removed, other = cards(client, "mgr_removed"), cards(client, "mgr_other")
    assert removed == other
    assert work(removed["todays_work"]) == (4, 2, 6, "attention")
    assert care(removed["horse_care"]) == (2, 3, 1, "urgent")
    assert requests(removed["owner_requests"]) == (2, 2, "attention")


def test_a_horse_the_reader_owns_is_never_fenced_from_them(client, db):
    """core.horse_scope.fenced_horse_ids never fences a horse from its owner, whatever the removal list says."""
    db.horses.update_one({"id": "h_fenced"}, {"$set": {"owner_id": "mgr_removed"}})
    assert care(cards(client, "mgr_removed")["horse_care"]) == (2, 3, 1, "urgent")
    assert work(cards(client, "mgr_removed")["todays_work"]) == (4, 2, 6, "attention")


def test_a_fenced_horse_that_moved_away_still_leaves_out_the_rows_it_left_here(client, db):
    """The fence follows the person, not the barn (core.horse_scope.fenced_horse_ids reads every barn): a horse that
    moved to another barn leaves its task, alert and owner request behind in this one, and they stay out."""
    db.horses.insert_one({"id": "h_moved", "barn_id": "barn_elsewhere", "name": "Moved", "removed_custodian_user_ids": REMOVED})
    _task(db, "t_moved", ["h_moved"])
    db.horse_ledger_alerts.insert_one({"id": "a_moved", "barn_id": BARN, "horse_id": "h_moved", "status": "open",
                                       "severity": "urgent"})
    db.service_requests.insert_one({"id": "sr_moved", "barn_id": BARN, "horse_id": "h_moved",
                                    "source": "owner_care_ledger", "status": "new"})
    removed, other = cards(client, "mgr_removed"), cards(client, "mgr_other")
    assert work(removed["todays_work"]) == (2, 1, 3, "attention")
    assert care(removed["horse_care"]) == (1, 1, 0, "attention")
    assert requests(removed["owner_requests"]) == (1, 1, "attention")
    assert work(other["todays_work"]) == (5, 2, 7, "attention")
    assert care(other["horse_care"]) == (2, 4, 2, "urgent")   # the moved horse itself is another barn's
    assert requests(other["owner_requests"]) == (3, 3, "attention")


@pytest.mark.parametrize("linked", ["null", "missing"])
def test_a_task_naming_no_horse_is_counted_for_everyone(client, db, linked):
    """A task whose horse list is null or absent names no horse, so no fence reaches it, as GET /tasks/today lists it."""
    _task(db, "t_unlinked", [])
    if linked == "null":
        db.tasks.update_one({"id": "t_unlinked"}, {"$set": {"linked_horse_ids": None}})
    else:
        db.tasks.update_one({"id": "t_unlinked"}, {"$unset": {"linked_horse_ids": ""}})
    assert work(cards(client, "mgr_removed")["todays_work"]) == (3, 1, 4, "attention")
    assert work(cards(client, "mgr_other")["todays_work"]) == (5, 2, 7, "attention")
