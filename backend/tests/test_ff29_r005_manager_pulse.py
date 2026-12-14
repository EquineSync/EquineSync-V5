"""FF-29-R005 PR 1 (#1701 item 12), switched behind COMMS_FEATURES=manager_pulse: barn management reads one pulse of each
source's current exceptions (missed care, care alerts, owner requests, and whether Need help is on), each source with its
own as-of and each item with its link, and with four states kept apart: the reader's notice read, the exception
acknowledged (who, when, and for a miss the action taken and why), a response, and the work itself completed.

FF-29-AC005: an incomplete care item records the actual immediate action, with optional help off; the manager opens the
pulse and marks the notice read; the action and reason are kept, the incomplete work stays open, nothing waits on an
alert, and help is never switched on.

It reads Care's records and changes none (backend/routes/pulse.py and every Care file are untouched). FD-27 holds on every
source: a horse whose owner removed the reader is left out. Real app and MongoDB.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from core.auth import create_token

FIXTURE = Path(__file__).resolve().parents[2] / "frontend" / "src" / "components" / "__fixtures__" / "manager_pulse.json"
BARN, OTHER_BARN = "barn_pulse", "barn_elsewhere"
USERS = {"mgr": "barn_manager", "bo": "barn_owner", "adm": "admin", "mgr_removed": "barn_manager",
         "trainer1": "trainer", "groom1": "groom", "own1": "horse_owner"}
OLD = "2026-01-01T06:00:00+00:00"
LIVE_KEYS = ["missed_care", "care_alerts", "owner_requests", "need_help"]
# A barn owner can't open owner requests (GET /horse-ledger/{id}/owner-service-requests admits admin and barn manager).
OWNER_KEYS = ["missed_care", "care_alerts", "need_help"]
ACKNOWLEDGED_DAYS = 7


def h(user, role=None, barn=BARN):
    return {"Authorization": f"Bearer {create_token(user, role or USERS[user], barn)}"}


@pytest.fixture
def db(isolated_app_database, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "manager_pulse")
    monkeypatch.delenv("CARE_NEED_HELP_ENABLED", raising=False)
    db = isolated_app_database
    db.barns.insert_many([{"id": BARN, "name": "Pulse Barn", "status": "active"},
                          {"id": OTHER_BARN, "name": "Elsewhere", "status": "active"}])
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role,
                             "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active"})
    db.horses.insert_many([
        {"id": "h_open", "barn_id": BARN, "name": "Juniper", "owner_id": "own1"},
        {"id": "h_fenced", "barn_id": BARN, "name": "Birch", "removed_custodian_user_ids": ["mgr_removed"]},
        {"id": "h_far", "barn_id": OTHER_BARN, "name": "Faraway"}])
    return db


def task(db, tid, horse, title, barn=BARN):
    db.tasks.insert_one({"id": tid, "tenant_id": "default", "barn_id": barn, "title": title, "category": "feed",
                         "status": "scheduled", "scheduled_at": OLD, "window_start": OLD, "window_end": OLD,
                         "missed_at": None, "linked_horse_ids": [horse]})


def sweep(client, user="mgr"):
    response = client.post("/api/care/missed/sweep", headers=h(user))
    assert response.status_code == 200, response.text
    return response.json()["stamped"]


def pulse(client, user="mgr"):
    response = client.get("/api/manager-pulse", headers=h(user))
    assert response.status_code == 200, response.text
    return response.json()


def source(view, key):
    return next(s for s in view["sources"] if s["key"] == key)


def item(view, key, record_id):
    found = [i for i in source(view, key)["items"] if i["id"] == record_id]
    assert len(found) == 1, (key, record_id, source(view, key)["items"])
    return found[0]


def ids(view, key):
    return sorted(i["id"] for i in source(view, key)["items"])


def miss_of(db, tid):
    return db.care_misses.find_one({"task_id": tid}, {"_id": 0})


def notice_of(db, user, miss_id):
    return db.notifications.find_one({"user_id": user, "event_type": "care.missed", "event_id": miss_id}, {"_id": 0})


def alert(db, aid, horse, status, severity="attention", barn=BARN, **extra):
    db.horse_ledger_alerts.insert_one({
        "id": aid, "horse_id": horse, "barn_id": barn, "alert_type": "water", "severity": severity,
        "severity_rank": {"info": 0, "attention": 1, "urgent": 2}[severity], "status": status,
        "first_seen_at": OLD, "last_seen_at": OLD, "occurrence_count": 1, "triggers": ["water_low"],
        "acknowledged_at": None, "acknowledged_by_user_id": None, "closed_at": None, "closed_by_user_id": None,
        "resolution_note": None, **extra})


def owner_request(db, rid, horse, status, barn=BARN, **extra):
    db.service_requests.insert_one({
        "id": rid, "source": "owner_care_ledger", "horse_id": horse, "barn_id": barn, "owner_user_id": "own1",
        "request_type": "question", "message": "Is Juniper eating?", "preferred_contact": "app", "status": status,
        "created_at": OLD, "updated_at": OLD, "resolved_at": None, "resolved_by_user_id": None, "staff_note": None,
        **extra})


# --- the switch and who may read it ---------------------------------------------------------------------------------

def test_switched_off_the_route_is_not_found(client, db, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "")
    response = client.get("/api/manager-pulse", headers=h("mgr"))
    assert response.status_code == 404, response.text


# The read that gives Today its timezone says whether the pulse is on (the lead, #1701 comment 7667143793), so Today
# mounts the card only then: switched off, barn management's Today sends no pulse read and draws nothing, whatever
# that read would have ended in.
def today(client, user="mgr"):
    response = client.get("/api/tasks/today", headers=h(user))
    assert response.status_code == 200, response.text
    return response.json()


def test_switched_on_todays_read_says_the_pulse_is_on(client, db):
    assert today(client)["manager_pulse_enabled"] is True


@pytest.mark.parametrize("value", ["", "acknowledgement_receipts", "manager_pulse_off"])
def test_switched_off_todays_read_says_the_pulse_is_off(client, db, monkeypatch, value):
    monkeypatch.setenv("COMMS_FEATURES", value)
    assert today(client)["manager_pulse_enabled"] is False


def test_todays_read_takes_the_pulse_switch_from_the_pulse_itself(client, db, monkeypatch):
    """No copy of the switch: the field is whatever manager_pulse.enabled() answers, as the route's own 404 is."""
    from core import manager_pulse
    monkeypatch.setattr(manager_pulse, "enabled", lambda: False)
    assert today(client)["manager_pulse_enabled"] is False
    monkeypatch.setenv("COMMS_FEATURES", "")
    monkeypatch.setattr(manager_pulse, "enabled", lambda: True)
    assert today(client)["manager_pulse_enabled"] is True


@pytest.mark.parametrize("user", ["trainer1", "groom1"])
def test_other_staff_read_the_same_field(client, db, user):
    """The switch is the deployment's (COMMS_FEATURES), not the reader's: the card itself draws only for barn management."""
    assert today(client, user)["manager_pulse_enabled"] is True


@pytest.mark.parametrize("user,allowed", [("mgr", True), ("bo", True), ("adm", True), ("trainer1", False),
                                          ("groom1", False), ("own1", False)])
def test_only_barn_management_reads_it(client, db, user, allowed):
    response = client.get("/api/manager-pulse", headers=h(user))
    assert response.status_code == (200 if allowed else 403), response.text
    if allowed:
        assert [s["key"] for s in response.json()["sources"]] == (OWNER_KEYS if user == "bo" else LIVE_KEYS)


def test_a_platform_account_with_no_barn_chosen_is_not_served_a_barn(client, db):
    db.users.insert_one({"id": "support1", "email": "support1@example.test", "full_name": "Support", "role": "admin",
                         "platform_role": "support_admin", "email_verified": True, "account_status": "active"})
    db.care_misses.insert_one({"id": "miss_primary", "barn_id": "primary", "task_id": "t_p", "horse_ids": [],
                               "task_title": "Primary hay", "missed_at": OLD, "acknowledged_at": None})
    response = client.get("/api/manager-pulse", headers={"Authorization": f"Bearer {create_token('support1', 'admin', None)}"})
    assert response.status_code == 404, response.text
    assert "Primary hay" not in response.text


def test_a_platform_account_that_manages_a_barn_of_its_own_reads_that_barns_pulse(client, db):
    # The platform check above only refuses: platform staff with a barn of their own are read as that barn's staff.
    db.users.insert_one({"id": "support2", "email": "support2@example.test", "full_name": "Support Two", "role": "admin",
                         "platform_role": "support_admin", "barn_id": BARN, "email_verified": True,
                         "account_status": "active", "role_status": "active"})
    db.care_misses.insert_one({"id": "miss_own", "barn_id": BARN, "task_id": "t_own", "horse_ids": [],
                               "task_title": "Own barn hay", "missed_at": OLD, "acknowledged_at": None})
    response = client.get("/api/manager-pulse", headers=h("support2", "admin"))
    assert response.status_code == 200, response.text
    assert "miss_own" in ids(response.json(), "missed_care")


@pytest.mark.parametrize("role", ["groom", "trainer"])
def test_a_platform_account_that_is_staff_but_not_management_in_its_own_barn_is_refused(client, db, role):
    # A platform account that passes the platform check still meets the barn-management one after it.
    db.users.insert_one({"id": "support3", "email": "support3@example.test", "full_name": "Support Three", "role": role,
                         "platform_role": "support_admin", "barn_id": BARN, "email_verified": True,
                         "account_status": "active", "role_status": "active"})
    response = client.get("/api/manager-pulse", headers=h("support3", role))
    assert response.status_code == 403, response.text
    assert response.json()["detail"] == "The manager pulse is for barn management."


# --- FF-29-AC005 ----------------------------------------------------------------------------------------------------

def test_ac005_reading_the_notice_settles_nothing_and_the_action_taken_is_kept(client, db):
    task(db, "t1", "h_open", "Evening hay")
    assert sweep(client) == 1
    miss = miss_of(db, "t1")
    before = item(pulse(client), "missed_care", miss["id"])
    assert before["status"] == "missed" and before["acknowledged"] is None and before["work"] == "open"
    assert before["notice"] == "unread"
    assert before["link"] == f"/today?missId={miss['id']}" and before["title"] == "Evening hay"
    assert before["horses"] == ["Juniper"] and before["since"] == miss["missed_at"]
    done = client.post(f"/api/care/missed/{miss['id']}/acknowledge", headers=h("mgr"),
                       json={"reason": "Short-staffed at feed time", "action_taken": "Fed by hand at 7pm"})
    assert done.status_code == 200, done.text
    notice = notice_of(db, "mgr", miss["id"])
    assert client.post(f"/api/notifications/{notice['id']}/read", headers=h("mgr")).status_code == 200
    after = item(pulse(client), "missed_care", miss["id"])
    assert after["notice"] == "read"
    assert after["status"] == "acknowledged" and after["work"] == "open"
    # Nothing is left to do for it on Today's missed-care list, which shows unacknowledged misses only.
    assert after["link"] is None
    assert after["acknowledged"]["action_taken"] == "Fed by hand at 7pm"
    assert after["acknowledged"]["reason"] == "Short-staffed at feed time"
    assert after["acknowledged"]["by"] == "Mgr" and after["acknowledged"]["at"]
    # The work itself is still open, and nothing about the notice or the acknowledgment changed the task.
    assert db.tasks.find_one({"id": "t1"})["status"] == "scheduled"
    # Optional help stays off, and the pulse never wrote its settings.
    assert source(pulse(client), "need_help")["state"] == "off"
    assert db.care_help_settings.count_documents({}) == 0


def test_another_managers_read_is_not_this_readers(client, db):
    task(db, "t1", "h_open", "Evening hay")
    sweep(client)
    miss = miss_of(db, "t1")
    notice = notice_of(db, "bo", miss["id"])
    assert client.post(f"/api/notifications/{notice['id']}/read", headers=h("bo")).status_code == 200
    assert item(pulse(client, "bo"), "missed_care", miss["id"])["notice"] == "read"
    assert item(pulse(client, "mgr"), "missed_care", miss["id"])["notice"] == "unread"


def test_a_miss_stays_until_acknowledged_and_its_task_is_done(client, db):
    task(db, "t1", "h_open", "Evening hay")
    task(db, "t2", "h_open", "Morning water")
    sweep(client)
    acked, open_ = miss_of(db, "t1"), miss_of(db, "t2")
    client.post(f"/api/care/missed/{acked['id']}/acknowledge", headers=h("mgr"),
                json={"reason": "Late", "action_taken": "Done at 8"})
    db.tasks.update_many({"id": {"$in": ["t1", "t2"]}}, {"$set": {"status": "completed"}})
    view = pulse(client)
    # Acknowledged and done: settled, so it leaves. Done but never acknowledged: it stays, done, to be acknowledged.
    assert ids(view, "missed_care") == [open_["id"]]
    left = item(view, "missed_care", open_["id"])
    assert left["work"] == "completed" and left["status"] == "missed" and left["acknowledged"] is None


@pytest.mark.parametrize("ending", ["skipped", "cancelled"])
def test_a_skipped_or_cancelled_task_says_so_rather_than_done(client, db, ending):
    task(db, "t1", "h_open", "Evening hay")
    sweep(client)
    db.tasks.update_one({"id": "t1"}, {"$set": {"status": ending}})
    assert item(pulse(client), "missed_care", miss_of(db, "t1")["id"])["work"] == ending


def acknowledged_miss(db, mid, tid, days_ago, task_status="scheduled", missed=OLD):
    from datetime import datetime, timedelta, timezone
    at = (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat()
    db.tasks.insert_one({"id": tid, "tenant_id": "default", "barn_id": BARN, "title": tid, "category": "feed",
                         "status": task_status, "scheduled_at": missed, "window_end": missed, "missed_at": missed,
                         "linked_horse_ids": ["h_open"]})
    db.care_misses.insert_one({"id": mid, "barn_id": BARN, "task_id": tid, "task_title": tid, "horse_ids": ["h_open"],
                               "missed_at": missed, "acknowledged_at": at, "acknowledged_by_name": "Mgr",
                               "reason": "Late", "action_taken": "Done by hand"})


def test_settled_misses_never_crowd_out_open_work_nor_claim_there_is_more(client, db):
    acknowledged_miss(db, "miss_open_work", "t_open_work", 1, missed="2026-01-01T00:00:00+00:00")
    for n in range(201):
        acknowledged_miss(db, f"miss_settled_{n:03d}", f"t_settled_{n:03d}", 1, task_status="completed",
                          missed=f"2026-02-{1 + n // 24:02d}T{n % 24:02d}:00:00+00:00")
    missed = source(pulse(client), "missed_care")
    assert [i["id"] for i in missed["items"]] == ["miss_open_work"] and missed["more"] is False


def test_an_acknowledged_miss_whose_task_stays_open_shows_for_seven_days_after_it_was_acknowledged(client, db):
    acknowledged_miss(db, "miss_recent", "t_recent", ACKNOWLEDGED_DAYS - 1)
    acknowledged_miss(db, "miss_stale", "t_stale", ACKNOWLEDGED_DAYS + 1)
    assert ids(pulse(client), "missed_care") == ["miss_recent"]


def test_more_is_said_only_past_two_hundred_kept(client, db):
    db.horse_ledger_alerts.insert_many([{"id": f"hla_{n:03d}", "horse_id": "h_open", "barn_id": BARN, "alert_type": "water",
                                         "severity": "attention", "severity_rank": 1, "status": "open",
                                         "first_seen_at": f"2026-01-01T00:{n // 60:02d}:{n % 60:02d}+00:00"}
                                        for n in range(201)])
    alerts = source(pulse(client), "care_alerts")
    assert len(alerts["items"]) == 200 and alerts["more"] is True
    db.horse_ledger_alerts.delete_one({"id": "hla_000"})
    alerts = source(pulse(client), "care_alerts")
    assert len(alerts["items"]) == 200 and alerts["more"] is False


def test_every_miss_in_a_batch_reads_as_its_notice_does(client, db):
    """One notice tells the reader about every miss of its sweep (care_lifecycle.sweep_missed_care): it is matched by
    that sweep's moment, which the notice and each miss share, as well as by the first miss's id."""
    task(db, "t1", "h_open", "Evening hay")
    task(db, "t2", "h_open", "Morning water")
    assert sweep(client) == 2
    assert {i["title"]: i["notice"] for i in source(pulse(client), "missed_care")["items"]} == {
        "Evening hay": "unread", "Morning water": "unread"}
    notice = db.notifications.find_one({"user_id": "mgr", "event_type": "care.missed"})
    assert client.post(f"/api/notifications/{notice['id']}/read", headers=h("mgr")).status_code == 200
    assert {i["title"]: i["notice"] for i in source(pulse(client), "missed_care")["items"]} == {
        "Evening hay": "read", "Morning water": "read"}


def test_a_reader_sent_no_notice_is_told_so(client, db):
    task(db, "t1", "h_open", "Evening hay")
    sweep(client)
    db.notifications.delete_many({"user_id": "mgr"})   # say, they joined the barn after the sweep
    assert source(pulse(client), "missed_care")["items"][0]["notice"] == "none"


# --- care alerts and owner requests ---------------------------------------------------------------------------------

def test_care_alerts_open_and_acknowledged_are_listed_apart_and_closed_ones_are_not(client, db):
    alert(db, "hla_open", "h_open", "open", severity="urgent")
    alert(db, "hla_ack", "h_open", "acknowledged", acknowledged_at="2026-01-01T07:00:00+00:00",
          acknowledged_by_user_id="bo")
    alert(db, "hla_closed", "h_open", "closed", closed_at="2026-01-01T08:00:00+00:00", closed_by_user_id="mgr")
    view = pulse(client)
    assert ids(view, "care_alerts") == ["hla_ack", "hla_open"]
    opened = item(view, "care_alerts", "hla_open")
    assert opened["status"] == "open" and opened["acknowledged"] is None and opened["severity"] == "urgent"
    assert opened["notice"] == "not_sent" and opened["work"] == "open" and opened["responded"] is None
    assert opened["title"] == "Water alert" and opened["horses"] == ["Juniper"] and opened["since"] == OLD
    assert opened["link"] == "/horses/h_open?tab=care"
    acked = item(view, "care_alerts", "hla_ack")
    assert acked["status"] == "acknowledged" and acked["work"] == "open"
    assert acked["acknowledged"] == {"at": "2026-01-01T07:00:00+00:00", "by": "Bo"}


def test_owner_requests_keep_responded_apart_from_resolved(client, db):
    owner_request(db, "osr_new", "h_open", "new")
    owner_request(db, "osr_working", "h_open", "in_progress", updated_at="2026-01-02T09:00:00+00:00")
    owner_request(db, "osr_noted", "h_open", "new", staff_note="We'll look tonight",
                  updated_at="2026-01-02T10:00:00+00:00")
    owner_request(db, "osr_done", "h_open", "resolved", resolved_at="2026-01-03T09:00:00+00:00")
    db.service_requests.insert_one({"id": "sr_other", "source": "provider_booking", "barn_id": BARN, "horse_id": "h_open",
                                    "status": "new", "created_at": OLD})
    view = pulse(client)
    assert ids(view, "owner_requests") == ["osr_new", "osr_noted", "osr_working"]
    fresh = item(view, "owner_requests", "osr_new")
    assert fresh["status"] == "new" and fresh["responded"] is None and fresh["acknowledged"] is None
    assert fresh["notice"] == "not_sent" and fresh["work"] == "open" and fresh["title"] == "Question"
    assert fresh["link"] == "/horses/h_open?tab=care" and fresh["since"] == OLD
    assert item(view, "owner_requests", "osr_working")["responded"] == {"at": "2026-01-02T09:00:00+00:00",
                                                                         "how": "in_progress"}
    noted = item(view, "owner_requests", "osr_noted")
    assert noted["status"] == "new" and noted["responded"] == {"at": "2026-01-02T10:00:00+00:00", "how": "note"}
    # The note itself is the owner's and staff's conversation: the pulse says a response exists, not what it said.
    assert "We'll look tonight" not in json.dumps(view)


# --- the fence, the barn, Need help, as-of ---------------------------------------------------------------------------

def test_a_horse_whose_owner_removed_the_reader_is_left_out_of_every_source(client, db):
    task(db, "t_open", "h_open", "Open hay")
    task(db, "t_fenced", "h_fenced", "Fenced hay")
    sweep(client)
    for horse in ("h_open", "h_fenced"):
        alert(db, f"hla_{horse}", horse, "open")
        owner_request(db, f"osr_{horse}", horse, "new")
    # Not yet acknowledged, the fenced horse's miss is left out by the unacknowledged read's own fence (the lead, #1701
    # comment 7667143793: read only after acknowledging, dropping that fence changed nothing).
    unacknowledged = pulse(client, "mgr_removed")
    assert [i["title"] for i in source(unacknowledged, "missed_care")["items"]] == ["Open hay"]
    assert "h_fenced" not in json.dumps(unacknowledged) and "Birch" not in json.dumps(unacknowledged)
    # Acknowledged, a miss on the fenced horse is still left out (the acknowledged read keeps the fence too).
    fenced_miss = miss_of(db, "t_fenced")
    assert client.post(f"/api/care/missed/{fenced_miss['id']}/acknowledge", headers=h("mgr"),
                       json={"reason": "Late", "action_taken": "Fed"}).status_code == 200
    removed, other = pulse(client, "mgr_removed"), pulse(client, "mgr")
    assert ids(removed, "care_alerts") == ["hla_h_open"] and ids(removed, "owner_requests") == ["osr_h_open"]
    assert [i["title"] for i in source(removed, "missed_care")["items"]] == ["Open hay"]
    assert "h_fenced" not in json.dumps(removed) and "Birch" not in json.dumps(removed)
    assert ids(other, "care_alerts") == ["hla_h_fenced", "hla_h_open"]
    assert ids(other, "owner_requests") == ["osr_h_fenced", "osr_h_open"]
    assert sorted(i["title"] for i in source(other, "missed_care")["items"]) == ["Fenced hay", "Open hay"]


# --- a horse no longer in this barn (the lead, #1701 comments 7667143793 and 7692089324) -----------------------------
# A horse that moved to another barn leaves its rows under the old barn's barn_id (core/horse_moves keeps them until its
# management deletes them); a horse whose row is gone leaves its rows too. Either way it is not in this barn now: its
# open alerts and requests can't be opened or settled here, so they are left out and counted. Horses are named only
# within the barn; NOT_HERE stands in for one that isn't.
NOT_HERE = "A horse no longer in this barn"


def move_away(db, horse):
    db.horses.update_one({"id": horse}, {"$set": {"barn_id": OTHER_BARN, "name": "Willow at Elsewhere"}})


def remove_row(db, horse):
    db.horses.delete_one({"id": horse})


def open_rows_on(db, horse):
    alert(db, f"hla_{horse}", horse, "open")
    owner_request(db, f"osr_{horse}", horse, "new")


def test_with_every_horse_still_here_nothing_is_left_out_or_counted(client, db):
    db.horses.insert_one({"id": "h_moved", "barn_id": BARN, "name": "Willow", "owner_id": "own1"})
    for horse in ("h_open", "h_moved"):
        open_rows_on(db, horse)
    view = pulse(client)
    assert ids(view, "care_alerts") == ["hla_h_moved", "hla_h_open"]
    assert ids(view, "owner_requests") == ["osr_h_moved", "osr_h_open"]
    assert source(view, "care_alerts")["not_in_barn"] == 0 and source(view, "owner_requests")["not_in_barn"] == 0
    assert item(view, "care_alerts", "hla_h_moved")["horses"] == ["Willow"]


@pytest.mark.parametrize("gone", [move_away, remove_row], ids=["moved", "row_gone"])
def test_a_horse_no_longer_here_has_its_alerts_and_requests_left_out_and_counted(client, db, gone):
    db.horses.insert_one({"id": "h_moved", "barn_id": BARN, "name": "Willow", "owner_id": "own1"})
    for horse in ("h_open", "h_moved"):
        open_rows_on(db, horse)
    gone(db, "h_moved")
    # Why they are left out: nothing in the old barn opens or settles them once the horse isn't here.
    assert client.patch("/api/horse-ledger/h_moved/alerts/hla_h_moved", headers=h("mgr"),
                        json={"status": "acknowledged"}).status_code == 404
    assert client.patch("/api/horse-ledger/h_moved/owner-service-requests/osr_h_moved", headers=h("mgr"),
                        json={"status": "in_progress"}).status_code == 404
    view = pulse(client)
    assert ids(view, "care_alerts") == ["hla_h_open"] and source(view, "care_alerts")["not_in_barn"] == 1
    assert ids(view, "owner_requests") == ["osr_h_open"] and source(view, "owner_requests")["not_in_barn"] == 1
    assert "h_moved" not in json.dumps(view) and "Willow" not in json.dumps(view)
    # Read only: the rows are kept as they were.
    assert db.horse_ledger_alerts.find_one({"id": "hla_h_moved"})["status"] == "open"
    assert db.service_requests.find_one({"id": "osr_h_moved"})["status"] == "new"


def test_a_horse_no_longer_here_that_the_reader_was_removed_from_is_neither_listed_nor_counted(client, db):
    db.horses.insert_one({"id": "h_gone", "barn_id": BARN, "name": "Hazel", "owner_id": "own1",
                          "removed_custodian_user_ids": ["mgr_removed"]})
    open_rows_on(db, "h_gone")
    move_away(db, "h_gone")
    removed, other = pulse(client, "mgr_removed"), pulse(client, "mgr")
    assert source(removed, "care_alerts")["not_in_barn"] == 0 and source(removed, "owner_requests")["not_in_barn"] == 0
    assert source(other, "care_alerts")["not_in_barn"] == 1 and source(other, "owner_requests")["not_in_barn"] == 1


@pytest.mark.parametrize("gone", [move_away, remove_row], ids=["moved", "row_gone"])
def test_a_miss_on_a_horse_no_longer_here_stays_can_be_acknowledged_and_is_named_so(client, db, gone):
    db.horses.insert_one({"id": "h_moved", "barn_id": BARN, "name": "Willow", "owner_id": "own1"})
    task(db, "t_moved", "h_moved", "Moved hay")
    sweep(client)
    missed = miss_of(db, "t_moved")
    gone(db, "h_moved")
    view = pulse(client)
    entry = item(view, "missed_care", missed["id"])
    assert entry["horses"] == [NOT_HERE] and entry["link"] == f"/today?missId={missed['id']}"
    assert "Willow" not in json.dumps(view) and "h_moved" not in json.dumps(view)
    # Today still lists it, and the old barn can still acknowledge it (routes/care_lifecycle.py reads the miss within
    # the reader's barn).
    assert client.post(f"/api/care/missed/{missed['id']}/acknowledge", headers=h("mgr"),
                       json={"reason": "Late", "action_taken": "Fed"}).status_code == 200
    acknowledged = item(pulse(client), "missed_care", missed["id"])   # its task is still open, so it stays
    assert acknowledged["status"] == "acknowledged" and acknowledged["horses"] == [NOT_HERE]


# --- the follow-up (the lead, #1985 comment 7694478560) --------------------------------------------------------------

def test_a_feed_miss_for_a_horse_no_longer_here_is_titled_without_its_name(client, db):
    # A feed task's title names the horse (core/feed_schedule.task_template_doc), and a miss copies it.
    from core.feed_schedule import task_template_doc
    db.horses.insert_one({"id": "h_fed", "barn_id": BARN, "name": "Willow", "owner_id": "own1"})
    title = task_template_doc(horse={"id": "h_fed", "name": "Willow"}, feed_template={"id": "ft_evening", "meal": "evening"}, barn_id=BARN,
                              actor_id="mgr", dtstart=OLD)["title"]
    assert "Willow" in title
    task(db, "t_fed", "h_fed", title)
    task(db, "t_here", "h_open", "Evening feed · Juniper")
    sweep(client)
    move_away(db, "h_fed")
    view = pulse(client)
    gone = item(view, "missed_care", miss_of(db, "t_fed")["id"])
    assert gone["title"] == "Feed task" and gone["horses"] == [NOT_HERE]
    assert "Willow" not in json.dumps(view)
    # A miss whose horses are all here keeps its own title.
    assert item(view, "missed_care", miss_of(db, "t_here")["id"])["title"] == "Evening feed · Juniper"


def test_a_row_with_no_horse_is_a_horse_with_no_link_and_is_not_counted(client, db):
    alert(db, "hla_none", None, "open")
    owner_request(db, "osr_none", None, "new")
    view = pulse(client)
    for key, rid in (("care_alerts", "hla_none"), ("owner_requests", "osr_none")):
        entry = item(view, key, rid)
        assert entry["horses"] == ["A horse"] and entry["link"] is None, entry
        assert source(view, key)["not_in_barn"] == 0
    assert "None" not in json.dumps(view)


def test_a_miss_naming_several_horses_no_longer_here_says_so_once(client, db):
    db.horses.insert_many([{"id": "h_a", "barn_id": BARN, "name": "Aspen"}, {"id": "h_b", "barn_id": BARN, "name": "Beech"}])
    db.tasks.insert_one({"id": "t_pair", "tenant_id": "default", "barn_id": BARN, "title": "Pair hay", "category": "feed",
                         "status": "scheduled", "scheduled_at": OLD, "window_start": OLD, "window_end": OLD,
                         "missed_at": None, "linked_horse_ids": ["h_a", "h_b", "h_open"]})
    sweep(client)
    move_away(db, "h_a")
    remove_row(db, "h_b")
    entry = item(pulse(client), "missed_care", miss_of(db, "t_pair")["id"])
    assert entry["horses"] == [NOT_HERE, "Juniper"] and entry["title"] == "Feed task"


def test_another_barns_exceptions_never_appear(client, db):
    task(db, "t_far", "h_far", "Far hay", barn=OTHER_BARN)
    db.care_misses.insert_one({"id": "miss_far", "barn_id": OTHER_BARN, "task_id": "t_far", "horse_ids": ["h_far"],
                               "task_title": "Far hay", "missed_at": OLD, "acknowledged_at": None})
    alert(db, "hla_far", "h_far", "open", barn=OTHER_BARN)
    owner_request(db, "osr_far", "h_far", "new", barn=OTHER_BARN)
    view = pulse(client)
    assert all(source(view, key)["items"] == [] for key in ("missed_care", "care_alerts", "owner_requests"))


def test_need_help_is_reported_as_it_is_and_never_changed(client, db, monkeypatch):
    assert source(pulse(client), "need_help")["state"] == "off"
    monkeypatch.setenv("CARE_NEED_HELP_ENABLED", "true")
    assert source(pulse(client), "need_help")["state"] == "off"   # on for the environment, no setting for the barn
    assert db.care_help_settings.count_documents({}) == 0
    monkeypatch.delenv("CARE_NEED_HELP_ENABLED")
    db.care_help_settings.insert_one({"barn_id": BARN, "need_help_enabled": True, "recipient_user_ids": ["mgr"]})
    assert source(pulse(client), "need_help")["state"] == "off"   # on for the barn, off for the environment
    monkeypatch.setenv("CARE_NEED_HELP_ENABLED", "true")
    on = source(pulse(client), "need_help")
    assert on["state"] == "on" and on["link"] == "/care/help" and on["items"] == [] and on["reaches_nobody"] is False
    # A groom can't take Need help requests (care_help.RECIPIENT_ROLES): on, but reaching nobody, and it says so.
    db.care_help_settings.update_one({"barn_id": BARN}, {"$set": {"recipient_user_ids": ["groom1"]}})
    assert source(pulse(client), "need_help")["reaches_nobody"] is True
    db.care_help_settings.update_one({"barn_id": BARN}, {"$set": {"recipient_user_ids": ["mgr"]}})
    db.care_help_settings.update_one({"barn_id": BARN}, {"$set": {"need_help_enabled": False}})
    off = source(pulse(client), "need_help")
    assert off["state"] == "off" and off["link"] is None
    assert db.care_help_settings.find_one({"barn_id": BARN}, {"_id": 0}) == {
        "barn_id": BARN, "need_help_enabled": False, "recipient_user_ids": ["mgr"]}


def test_each_source_says_when_it_was_read_and_where_it_lives(client, db):
    view = pulse(client)
    assert view["barn_id"] == BARN
    for entry in view["sources"]:
        assert entry["as_of"] and entry["as_of"].endswith("+00:00"), entry
        assert isinstance(entry["more"], bool) and entry["label"], entry
    assert source(view, "missed_care")["link"] == "/today"
    assert source(view, "care_alerts")["link"] is None and source(view, "owner_requests")["link"] is None
    assert [s["label"] for s in view["sources"]] == ["Missed care", "Care alerts", "Owner requests", "Need help"]


def test_reading_the_pulse_changes_no_record(client, db):
    task(db, "t1", "h_open", "Evening hay")
    sweep(client)
    alert(db, "hla_open", "h_open", "open")
    owner_request(db, "osr_new", "h_open", "new")
    names = ("care_misses", "tasks", "horse_ledger_alerts", "service_requests", "notifications", "care_help_settings")
    before = {name: sorted(map(repr, db[name].find({}, {"_id": 0}))) for name in names}
    pulse(client)
    pulse(client, "bo")
    assert {name: sorted(map(repr, db[name].find({}, {"_id": 0}))) for name in names} == before


# --- the screen's test data ------------------------------------------------------------------------------------------

def _shape(value):
    if isinstance(value, dict):
        return {key: _shape(entry) for key, entry in sorted(value.items())}
    if isinstance(value, list):
        return [_shape(value[0])] if value else []
    return type(value).__name__ if value is not None else "null"


def test_the_screens_fixture_is_what_the_route_returns(client, db):
    """The Jest tests render what this route really returned; to regenerate after a deliberate change:
    UPDATE_MANAGER_PULSE_FIXTURE=1 python -m pytest backend/tests/test_ff29_r005_manager_pulse.py"""
    task(db, "t1", "h_open", "Evening hay")
    task(db, "t2", "h_open", "Morning water")
    sweep(client)
    first = miss_of(db, "t1")
    client.post(f"/api/care/missed/{first['id']}/acknowledge", headers=h("mgr"),
                json={"reason": "Short-staffed at feed time", "action_taken": "Fed by hand at 7pm"})
    alert(db, "hla_open", "h_open", "open", severity="urgent")
    alert(db, "hla_ack", "h_open", "acknowledged", acknowledged_at="2026-01-01T07:00:00+00:00",
          acknowledged_by_user_id="bo")
    owner_request(db, "osr_new", "h_open", "new")
    owner_request(db, "osr_working", "h_open", "in_progress", updated_at="2026-01-02T09:00:00+00:00")
    captured = pulse(client)
    if os.environ.get("UPDATE_MANAGER_PULSE_FIXTURE"):
        FIXTURE.parent.mkdir(parents=True, exist_ok=True)
        FIXTURE.write_text(json.dumps(captured, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    recorded = json.loads(FIXTURE.read_text(encoding="utf-8"))

    def item_shapes(view):
        return {(i["kind"], i["status"]): _shape(i) for s in view["sources"] for i in s["items"]}
    assert _shape({k: v for k, v in captured.items() if k != "sources"}) == _shape(
        {k: v for k, v in recorded.items() if k != "sources"})
    assert [_shape({k: v for k, v in s.items() if k != "items"}) for s in captured["sources"]] == [
        _shape({k: v for k, v in s.items() if k != "items"}) for s in recorded["sources"]]
    assert item_shapes(captured) == item_shapes(recorded)
    # Every item shape the screen draws is in the file: each kind, and each value of every state.
    kinds = {(i["kind"], i["status"], i["notice"]) for s in recorded["sources"] for i in s["items"]}
    assert {k[0] for k in kinds} == {"missed_care", "care_alert", "owner_request"}
    assert {k[2] for k in kinds} >= {"unread", "not_sent"}


def test_open_misses_past_two_hundred_say_there_is_more(client, db):
    """More is said for what is kept: 150 unacknowledged and 60 acknowledged with work still open make 210."""
    db.care_misses.insert_many([{"id": f"miss_u{n:03d}", "barn_id": BARN, "task_id": f"t_u{n:03d}", "horse_ids": [],
                                 "task_title": f"Unacknowledged {n}", "missed_at": f"2026-03-01T00:{n // 60:02d}:{n % 60:02d}+00:00",
                                 "acknowledged_at": None} for n in range(150)])
    for n in range(60):
        acknowledged_miss(db, f"miss_a{n:03d}", f"t_a{n:03d}", 1, missed=f"2026-02-01T00:{n // 60:02d}:{n % 60:02d}+00:00")
    missed = source(pulse(client), "missed_care")
    assert len(missed["items"]) == 200 and missed["more"] is True


def test_a_notice_from_another_barns_sweep_is_never_matched(client, db):
    task(db, "t1", "h_open", "Evening hay")
    sweep(client)
    miss = miss_of(db, "t1")
    db.notifications.delete_many({"user_id": "mgr"})
    # Covering this miss's horse, from the same moment (one tenant-wide sweep tells every barn at once): only the barn differs.
    db.notifications.insert_one({"id": "n_far", "user_id": "mgr", "event_type": "care.missed", "event_id": "miss_far",
                                 "barn_id": OTHER_BARN, "occurred_at": miss["missed_at"], "read_at": OLD,
                                 "subject_horse_ids": ["h_open"], "created_at": miss["missed_at"]})
    # Nor one naming no barn at all: the sweep always names the barn it is about.
    db.notifications.insert_one({"id": "n_none", "user_id": "mgr", "event_type": "care.missed", "event_id": "miss_x",
                                 "occurred_at": miss["missed_at"], "read_at": OLD, "subject_horse_ids": ["h_open"],
                                 "created_at": miss["missed_at"]})
    assert item(pulse(client), "missed_care", miss["id"])["notice"] == "none"


def test_a_notice_is_matched_only_to_the_misses_it_told_the_reader_about(client, db):
    """A notice covers its own misses' horses (subject_horse_ids). Fenced off a horse when the sweep ran, the reader was
    told nothing about that horse's miss: once the fence is lifted, the miss reads as no notice, not as unread."""
    task(db, "t_open", "h_open", "Open hay")
    task(db, "t_fenced", "h_fenced", "Fenced hay")
    assert sweep(client) == 2
    db.horses.update_one({"id": "h_fenced"}, {"$unset": {"removed_custodian_user_ids": ""}})
    states = {i["title"]: i["notice"] for i in source(pulse(client, "mgr_removed"), "missed_care")["items"]}
    assert states == {"Open hay": "unread", "Fenced hay": "none"}


def test_a_miss_whose_task_is_gone_says_so_and_leaves_once_acknowledged(client, db):
    task(db, "t1", "h_open", "Evening hay")
    sweep(client)
    db.tasks.delete_one({"id": "t1"})
    miss = miss_of(db, "t1")
    assert item(pulse(client), "missed_care", miss["id"])["work"] == "missing"
    # A task that no longer exists has no work left open: acknowledged, the miss is settled.
    client.post(f"/api/care/missed/{miss['id']}/acknowledge", headers=h("mgr"), json={"reason": "Late", "action_taken": "Fed"})
    assert ids(pulse(client), "missed_care") == []


def test_a_miss_acknowledged_between_the_two_reads_keeps_its_acknowledgment(client, db, monkeypatch):
    """The unacknowledged read comes first; a miss acknowledged just after it is in the later read with its
    acknowledgment, and that later copy is the one shown."""
    task(db, "t1", "h_open", "Evening hay")
    sweep(client)
    miss = miss_of(db, "t1")
    client.post(f"/api/care/missed/{miss['id']}/acknowledge", headers=h("mgr"), json={"reason": "Late", "action_taken": "Fed"})
    from core import care_lifecycle
    stale = {**miss, "acknowledged_at": None, "horse_names": ["Juniper"]}

    async def before_it_was_acknowledged(db_, barn_id, include_acknowledged=False, **kwargs):
        return [] if include_acknowledged else [dict(stale)]
    monkeypatch.setattr(care_lifecycle, "list_misses", before_it_was_acknowledged)
    shown = item(pulse(client), "missed_care", miss["id"])
    assert shown["status"] == "acknowledged" and shown["acknowledged"]["action_taken"] == "Fed"


# --- one rule for a miss's horses and title (the lead, #1996 comment 7706543935) -----------------------------------

def missed_list(client, **params):
    r = client.get("/api/care/missed", headers=h("mgr"), params=params)
    assert r.status_code == 200, r.text
    return r


def test_the_pulse_and_todays_missed_care_name_and_title_a_miss_alike(client, db):
    # Today's CareWatch shows a miss's task_title and horse_names (GET /care/missed); the pulse shows its own item. A
    # feed task's title names its horse (core/feed_schedule.task_template_doc), so a moved horse's name must appear in
    # neither, and both screens must read the same.
    from core.feed_schedule import task_template_doc
    db.horses.insert_one({"id": "h_fed", "barn_id": BARN, "name": "Willow", "owner_id": "own1"})
    title = task_template_doc(horse={"id": "h_fed", "name": "Willow"}, feed_template={"id": "ft_evening", "meal": "evening"},
                              barn_id=BARN, actor_id="mgr", dtstart=OLD)["title"]
    task(db, "t_fed", "h_fed", title)
    db.tasks.insert_one({"id": "t_mixed", "tenant_id": "default", "barn_id": BARN, "title": title, "category": "feed",
                         "status": "scheduled", "scheduled_at": OLD, "window_start": OLD, "window_end": OLD,
                         "missed_at": None, "linked_horse_ids": ["h_open", "h_fed"]})
    task(db, "t_here", "h_open", "Evening feed · Juniper")
    sweep(client)
    move_away(db, "h_fed")
    view, listed = pulse(client), missed_list(client)
    assert "Willow" not in json.dumps(view) and "Willow" not in listed.text
    today = {m["task_id"]: m for m in listed.json()["misses"]}
    for tid, (horses, shown) in {"t_fed": ([NOT_HERE], "Feed task"), "t_mixed": (["Juniper", NOT_HERE], "Feed task"),
                                 "t_here": (["Juniper"], "Evening feed · Juniper")}.items():
        entry = item(view, "missed_care", miss_of(db, tid)["id"])
        assert (entry["title"], entry["horses"]) == (shown, horses), tid
        assert (today[tid]["task_title"], today[tid]["horse_names"]) == (shown, horses), tid
    # Read only: the stored miss keeps the title it was given.
    assert miss_of(db, "t_fed")["task_title"] == title


def test_horses_here_named_like_the_placeholder_are_each_named(client, db):
    # The once-per-miss collapse is for horses no longer here, not for a name that reads the same (CodeRabbit on #1996).
    db.horses.insert_many([{"id": "h_x", "barn_id": BARN, "name": NOT_HERE}, {"id": "h_y", "barn_id": BARN, "name": NOT_HERE},
                           {"id": "h_z", "barn_id": BARN, "name": "Zinnia"}])
    db.tasks.insert_one({"id": "t_same", "tenant_id": "default", "barn_id": BARN, "title": "Same hay", "category": "feed",
                         "status": "scheduled", "scheduled_at": OLD, "window_start": OLD, "window_end": OLD,
                         "missed_at": None, "linked_horse_ids": ["h_x", "h_y", "h_z"]})
    sweep(client)
    move_away(db, "h_z")
    entry = item(pulse(client), "missed_care", miss_of(db, "t_same")["id"])
    listed = {m["task_id"]: m for m in missed_list(client).json()["misses"]}["t_same"]
    assert entry["horses"] == listed["horse_names"] == [NOT_HERE, NOT_HERE, NOT_HERE]
    assert entry["title"] == listed["task_title"] == "Feed task"
