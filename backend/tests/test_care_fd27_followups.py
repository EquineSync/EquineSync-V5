"""FD-27 follow-ups (lead, 3 Nov 2026): a custodian the horse's owner removed sees nothing about that horse on the
task board (/tasks, /tasks/today), the watch glance, the deprecated barn board (still mounted: tests pin it) or the
dashboard's stall-rest count. Everyone else in the barn sees as before. Also: community help routes to the horse's
current trainer (trainer_id first, as C79). Real app and MongoDB (shift changes: test_ai_shift_changes)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core.auth import create_token
from routes import dashboard

BARN = "barn_fd27b"
USERS = {"mgr_removed": "barn_manager", "mgr_other": "barn_manager", "tr_old": "trainer", "tr_now": "trainer",
         "rider_removed": "rider", "rider_other": "rider", "owner_former": "horse_owner",
         "groom_removed": "groom", "groom_other": "groom"}


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}"}


@pytest.fixture(autouse=True)
def one_instant(monkeypatch):
    """The seed and the summary read one instant, so the barn's midnight can never fall between them (as in
    test_dashboard_summary_follows_visibility_policy)."""
    now = dashboard._now_utc()
    monkeypatch.setattr(dashboard, "_now_utc", lambda: now)


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Fence Barn B", "status": "active", "timezone": "UTC"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role,
                             "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active"})
    db.horses.insert_many([
        {"id": "h_fenced", "barn_id": BARN, "name": "Fenced", "status": "stall_rest",
         "removed_custodian_user_ids": ["mgr_removed"]},
        {"id": "h_open", "barn_id": BARN, "name": "Open", "status": "stall_rest"}])
    now = dashboard._now_utc()
    for tid, horses, when in (("t_fenced", ["h_fenced"], now), ("t_open", ["h_open"], now),
                              ("t_both", ["h_open", "h_fenced"], now), ("t_yard", [], now),
                              ("t_fenced_old", ["h_fenced"], now - timedelta(days=2))):
        db.tasks.insert_one({"id": tid, "tenant_id": "default", "barn_id": BARN, "title": tid, "category": "feed",
                             "status": "scheduled", "priority": "standard", "scheduled_at": when.isoformat(),
                             "window_start": when.isoformat(), "window_end": (when + timedelta(hours=1)).isoformat(),
                             "linked_horse_ids": horses})
    db.incidents.insert_many([{"id": "i_fenced", "barn_id": BARN, "horse_id": "h_fenced", "title": "Kick", "occurred_at": now.isoformat()},
                              {"id": "i_open", "barn_id": BARN, "horse_id": "h_open", "title": "Cut", "occurred_at": now.isoformat()}])
    return db


def ids(rows):
    return sorted(r["id"] for r in rows)


def today_ids(body):
    found = set()
    def walk(value):
        if isinstance(value, dict):
            if isinstance(value.get("id"), str) and value["id"].startswith("t_"):
                found.add(value["id"])
            for v in value.values():
                walk(v)
        elif isinstance(value, list):
            for v in value:
                walk(v)
    walk(body)
    return sorted(found)


def test_the_task_board_leaves_out_a_fenced_horses_tasks(client, db):
    removed = client.get("/api/tasks", headers=h("mgr_removed"))
    assert removed.status_code == 200, removed.text
    assert ids(removed.json()["items"]) == ["t_open", "t_yard"]
    assert client.get("/api/tasks", headers=h("mgr_removed"), params={"horse_id": "h_fenced"}).json()["items"] == []
    assert ids(client.get("/api/tasks", headers=h("mgr_other")).json()["items"]) == \
        ["t_both", "t_fenced", "t_fenced_old", "t_open", "t_yard"]
    today = client.get("/api/tasks/today", headers=h("mgr_removed"))
    assert today.status_code == 200, today.text
    assert today_ids(today.json()) == ["t_open", "t_yard"]   # today's, and an overdue one from before, both fenced
    assert "t_fenced_old" in today_ids(client.get("/api/tasks/today", headers=h("mgr_other")).json())


def test_the_watch_glance_counts_and_acknowledges_no_fenced_task_or_alert(client, db, monkeypatch):
    monkeypatch.setenv("AI_FEATURES", "watch")
    db.horse_ledger_alerts.insert_many([{"id": "a_fenced", "barn_id": BARN, "horse_id": "h_fenced", "status": "open"},
                                        {"id": "a_open", "barn_id": BARN, "horse_id": "h_open", "status": "open"}])
    removed = client.get("/api/watch/glance", headers=h("mgr_removed"))
    other = client.get("/api/watch/glance", headers=h("mgr_other"))
    assert removed.status_code == 200 and other.status_code == 200, (removed.text, other.text)
    r, o = removed.json(), other.json()
    assert r["overdue"] + r["due_now"] == o["overdue"] + o["due_now"] - 3   # t_fenced, t_both, t_fenced_old
    assert r["alerts_open"] == 1 and o["alerts_open"] == 2
    ack = lambda kind, tid, rid: client.post("/api/watch/acknowledgements", headers=h("mgr_removed"),
                                             json={"request_id": rid, "target_kind": kind, "target_id": tid})
    for kind, tid, rid in (("task", "t_fenced", "fd27b-ack-1"), ("alert", "a_fenced", "fd27b-ack-2")):
        refused = ack(kind, tid, rid)
        assert refused.status_code == 404 and refused.json()["detail"]["code"] == "watch_unavailable", refused.text
    assert ack("task", "t_open", "fd27b-ack-3").status_code == 201
    assert ack("alert", "a_open", "fd27b-ack-4").status_code == 201


def test_the_barn_board_and_the_dashboard_count_leave_out_a_fenced_horse(client, db):
    today = datetime.now(timezone.utc).date().isoformat()
    db.lessons.insert_many([
        {"id": "l_fenced", "barn_id": BARN, "horse_id": "h_fenced", "start_time": f"{today}T09:00:00+00:00"},
        {"id": "l_sub", "barn_id": BARN, "horse_id": "h_open", "substitute_horse_id": "h_fenced",
         "substitute_horse_name": "Fenced", "start_time": f"{today}T10:00:00+00:00"},
        {"id": "l_ridden", "barn_id": BARN, "horse_id": "h_open", "actual_horse_id": "h_fenced",
         "start_time": f"{today}T11:00:00+00:00"},
        {"id": "l_open", "barn_id": BARN, "horse_id": "h_open", "start_time": f"{today}T12:00:00+00:00"}])
    board = client.get("/api/dashboard/barn-board", headers=h("mgr_removed"))
    assert board.status_code == 200, board.text
    body = board.json()
    assert ids(body["feed"]) == ["t_open", "t_yard"]
    assert ids(body["stall_rest"]) == ["h_open"] and "removed_custodian_user_ids" not in board.text
    assert ids(body["urgent"]) == ["i_open"] and ids(body["lessons"]) == ["l_open"]
    other = client.get("/api/dashboard/barn-board", headers=h("mgr_other")).json()
    assert ids(other["stall_rest"]) == ["h_fenced", "h_open"] and ids(other["urgent"]) == ["i_fenced", "i_open"]
    assert ids(other["lessons"]) == ["l_fenced", "l_open", "l_ridden", "l_sub"]
    summary = client.get("/api/dashboard/summary", headers=h("mgr_removed"))
    assert summary.status_code == 200, summary.text
    assert summary.json()["stall_rest"] == 1
    assert client.get("/api/dashboard/summary", headers=h("mgr_other")).json()["stall_rest"] == 2


def _more_incidents(db):
    now = dashboard._now_utc().isoformat()
    db.incidents.insert_many([{"id": "i_yard", "barn_id": BARN, "title": "Gate broken", "occurred_at": now},
                              {"id": "i_closed", "barn_id": BARN, "horse_id": "h_open", "status": "closed", "title": "Old",
                               "occurred_at": now}])


def summary(client, user):
    response = client.get("/api/dashboard/summary", headers=h(user))
    assert response.status_code == 200, response.text
    return response.json()


# FD-27 on /dashboard/summary (lead, #1700, 28 Nov 22:37Z): every count of horse records leaves out a horse whose owner
# removed the reader. mgr_removed is fenced from h_fenced; mgr_other, in the same barn, is fenced from nothing, so they
# count as before; h_open has no fence and is counted for both.

def test_the_summary_counts_no_open_incident_on_a_fenced_horse(client, db):
    """An incident that names no horse still counts, and a closed one doesn't."""
    _more_incidents(db)
    assert summary(client, "mgr_removed")["open_incidents"] == 2   # i_open and i_yard; never i_fenced
    assert summary(client, "mgr_other")["open_incidents"] == 3


def test_the_summary_counts_no_horse_whose_owner_removed_the_reader(client, db):
    assert summary(client, "mgr_removed")["total_horses"] == 1
    assert summary(client, "mgr_other")["total_horses"] == 2


def test_the_summary_counts_no_feed_task_of_a_fenced_horse(client, db):
    """A task on the fenced horse and another is left out, as the barn board's feed list does; one with no horse
    still counts."""
    removed, other = summary(client, "mgr_removed"), summary(client, "mgr_other")
    assert (removed["feed_today_total"], removed["feed_pending"]) == (2, 2)   # t_open and t_yard
    assert (other["feed_today_total"], other["feed_pending"]) == (4, 4)       # and t_fenced, t_both


def _medication_tasks(db):
    now = dashboard._now_utc()
    for tid, horses in (("m_fenced", ["h_fenced"]), ("m_open", ["h_open"]), ("m_both", ["h_open", "h_fenced"]),
                        ("m_yard", [])):
        db.tasks.insert_one({"id": tid, "tenant_id": "default", "barn_id": BARN, "title": tid, "category": "medication",
                             "status": "scheduled", "priority": "standard", "scheduled_at": now.isoformat(),
                             "window_start": now.isoformat(), "window_end": (now + timedelta(hours=1)).isoformat(),
                             "linked_horse_ids": horses})
    return now


def test_the_summary_counts_no_medication_due_for_a_fenced_horse(client, db):
    _medication_tasks(db)
    assert summary(client, "mgr_removed")["meds_due"] == 2   # m_open and m_yard; never m_fenced or m_both
    assert summary(client, "mgr_other")["meds_due"] == 4


def _missed_doses(db, now, task_ids):
    for tid in task_ids:
        db.task_completions.insert_one({"id": "c_" + tid, "tenant_id": "default", "barn_id": BARN, "task_id": tid,
                                        "outcome": "refused" if tid != "m_yard" else "skipped",
                                        "completed_at": now.isoformat()})


def test_the_summary_counts_no_missed_dose_of_a_fenced_horse(client, db):
    """A dose on a task with no horse still counts; one on a task that names the fenced horse, alone or with another,
    doesn't (the review at f7c48250: over-fencing was not pinned)."""
    _missed_doses(db, _medication_tasks(db), ("m_fenced", "m_open", "m_both", "m_yard"))
    assert summary(client, "mgr_removed")["meds_missed"] == 2   # m_open and m_yard
    assert summary(client, "mgr_other")["meds_missed"] == 4


def test_the_summary_counts_no_active_injury_of_a_fenced_horse(client, db):
    db.injuries.insert_many([{"id": "inj_fenced", "barn_id": BARN, "horse_id": "h_fenced", "status": "active"},
                             {"id": "inj_open", "barn_id": BARN, "horse_id": "h_open", "status": "active"}])
    assert summary(client, "mgr_removed")["active_injuries"] == 1
    assert summary(client, "mgr_other")["active_injuries"] == 2


def test_the_summary_wellness_reads_no_fenced_horse(client, db):
    db.horses.update_one({"id": "h_fenced"}, {"$set": {"wellness_score": 20}})
    db.horses.update_one({"id": "h_open"}, {"$set": {"wellness_score": 80}})
    removed, other = summary(client, "mgr_removed"), summary(client, "mgr_other")
    assert removed["avg_wellness"] == 80 and removed["wellness_summary"]["total_horses"] == 1
    assert removed["wellness_summary"]["observed_horses"] == 1 and removed["wellness_summary"]["status"] == "ready"
    assert other["avg_wellness"] == 50 and other["wellness_summary"]["observed_horses"] == 2


def _lessons_today(db):
    today = dashboard._now_utc().date().isoformat()
    db.lessons.insert_many([
        {"id": "l_fenced", "barn_id": BARN, "horse_id": "h_fenced", "start_time": f"{today}T09:00:00+00:00"},
        {"id": "l_sub", "barn_id": BARN, "horse_id": "h_open", "substitute_horse_id": "h_fenced",
         "start_time": f"{today}T10:00:00+00:00"},
        {"id": "l_ridden", "barn_id": BARN, "horse_id": "h_open", "actual_horse_id": "h_fenced",
         "start_time": f"{today}T11:00:00+00:00"},
        {"id": "l_open", "barn_id": BARN, "horse_id": "h_open", "start_time": f"{today}T12:00:00+00:00"}])
    return today


def test_the_summary_counts_no_lesson_on_a_fenced_horse(client, db):
    """A lesson names its horse, a substitute and the horse actually ridden (lead, #1700, 23:37Z): the tile leaves
    out a lesson on the fenced horse in any of them, with the list's own fence, so the tile and GET /lessons?day=
    count the same lessons."""
    today = _lessons_today(db)
    assert summary(client, "mgr_removed")["lessons_today"] == 1   # l_open
    assert summary(client, "mgr_other")["lessons_today"] == 4
    listed = client.get(f"/api/lessons?day={today}", headers=h("mgr_removed"))
    assert listed.status_code == 200, listed.text
    assert ids(listed.json()) == ["l_open"]
    assert ids(client.get(f"/api/lessons?day={today}", headers=h("mgr_other")).json()) == ["l_fenced", "l_open",
                                                                                           "l_ridden", "l_sub"]


def test_the_summary_counts_no_pending_service_request_on_a_fenced_horse(client, db):
    db.service_requests.insert_many([{"id": "sr_fenced", "barn_id": BARN, "horse_id": "h_fenced", "status": "pending"},
                                     {"id": "sr_open", "barn_id": BARN, "horse_id": "h_open", "status": "pending"}])
    assert summary(client, "mgr_removed")["pending_service_requests"] == 1
    assert summary(client, "mgr_other")["pending_service_requests"] == 2


def test_the_summary_counts_stay_the_same_for_a_reader_fenced_from_nothing(client, db):
    """No fence anywhere in the barn: every count is as before, and the same for both readers, with a record of every
    kind seeded (the review at f7c48250: it compared mostly zeros)."""
    _missed_doses(db, _medication_tasks(db), ("m_fenced", "m_open", "m_both", "m_yard"))
    _more_incidents(db)
    db.injuries.insert_many([{"id": "inj_fenced", "barn_id": BARN, "horse_id": "h_fenced", "status": "active"},
                             {"id": "inj_open", "barn_id": BARN, "horse_id": "h_open", "status": "active"}])
    db.horses.update_one({"id": "h_fenced"}, {"$set": {"wellness_score": 20}, "$unset": {"removed_custodian_user_ids": ""}})
    db.horses.update_one({"id": "h_open"}, {"$set": {"wellness_score": 80}})
    _lessons_today(db)
    db.service_requests.insert_many([{"id": "sr_fenced", "barn_id": BARN, "horse_id": "h_fenced", "status": "pending"},
                                     {"id": "sr_open", "barn_id": BARN, "horse_id": "h_open", "status": "pending"}])
    expected = {"total_horses": 2, "feed_today_total": 4, "feed_pending": 4, "meds_due": 4, "meds_missed": 4,
                "stall_rest": 2, "active_injuries": 2, "open_incidents": 3, "avg_wellness": 50, "lessons_today": 4,
                "pending_service_requests": 2}
    for user in ("mgr_removed", "mgr_other"):
        body = summary(client, user)
        assert {key: body[key] for key in expected} == expected, user


# FD-27 on GET /service-requests (lead, #1700, 29 Nov 00:37Z). A request names a horse. A reader whom that horse's owner
# removed sees no request on it, except one they wrote themselves, and that one only as they sent it: no horse name, and
# no status or time of what others did since (the founder's "Removal is not retroactive: the removed user retains the
# information they already hold", as core/account_lifecycle.py does for incident reports).

def _requests(db):
    now = dashboard._now_utc().isoformat()
    later = (dashboard._now_utc() + timedelta(hours=2)).isoformat()   # the barn decides after the request is sent
    db.service_requests.insert_many([
        {"id": "sr_fenced", "barn_id": BARN, "horse_id": "h_fenced", "horse_name": "Fenced", "type": "farrier",
         "details": "Shoes off", "requested_by": "tr_now", "requester_name": "Tr_Now", "status": "pending",
         "created_at": now},
        {"id": "sr_open", "barn_id": BARN, "horse_id": "h_open", "horse_name": "Open", "type": "farrier",
         "details": "Trim", "requested_by": "tr_now", "requester_name": "Tr_Now", "status": "pending", "created_at": now},
        {"id": "sr_no_horse", "barn_id": BARN, "type": "arena_use", "details": "Clinic setup", "requested_by": "tr_now",
         "requester_name": "Tr_Now", "status": "pending", "created_at": now},   # names no horse, so no fence reaches it
        {"id": "sr_mine", "barn_id": BARN, "horse_id": "h_fenced", "horse_name": "Fenced", "type": "vet",
         "details": "Lame left fore", "requested_by": "mgr_removed", "requester_name": "Mgr_Removed",
         "status": "approved", "approved_at": later, "approved_by_user_id": "mgr_other", "created_at": now},
        {"id": "sr_rider_removed", "barn_id": BARN, "horse_id": "h_fenced", "horse_name": "Fenced", "type": "arena_use",
         "details": "Flat work", "arena_name": "Indoor", "requested_date": "2026-12-01", "requested_time": "10:00",
         "rental_duration": "60", "requested_by": "rider_removed", "requester_name": "Rider_Removed",
         "status": "declined", "declined_at": later, "decline_reason": "Arena closed for the farrier",
         "created_at": now},
        {"id": "sr_rider_other", "barn_id": BARN, "horse_id": "h_fenced", "horse_name": "Fenced", "type": "vet",
         "details": "Teeth", "requested_by": "rider_other", "requester_name": "Rider_Other", "status": "approved",
         "approved_at": later, "approved_by_user_id": "mgr_other", "created_at": now}])
    db.horses.update_one({"id": "h_fenced"},
                         {"$set": {"removed_custodian_user_ids": ["mgr_removed", "rider_removed", "tr_old"]}})
    return now


def listed(client, user):
    response = client.get("/api/service-requests", headers=h(user))
    assert response.status_code == 200, response.text
    return {row["id"]: row for row in response.json()}


AS_SENT = {"id", "barn_id", "horse_id", "type", "details", "requested_date", "requested_time", "rental_duration",
           "arena_name", "event_id", "student_profile_id", "requested_by", "requester_name", "created_at", "status"}


def test_a_removed_manager_sees_no_request_on_the_fenced_horse_but_their_own(client, db):
    _requests(db)
    rows = listed(client, "mgr_removed")
    assert sorted(rows) == ["sr_mine", "sr_no_horse", "sr_open"]   # never sr_fenced, sr_rider_removed or sr_rider_other


def test_a_removed_trainer_sees_no_request_on_the_fenced_horse(client, db):
    _requests(db)
    rows = listed(client, "tr_old")
    assert sorted(rows) == ["sr_no_horse", "sr_open"]
    assert rows["sr_open"]["status"] == "pending" and rows["sr_open"]["horse_name"] == "Open"


def test_a_removed_manager_keeps_their_own_request_on_that_horse_only_as_they_sent_it(client, db):
    now = _requests(db)
    mine = listed(client, "mgr_removed")["sr_mine"]
    assert mine["status"] == "sent"   # what the screen reads as "Sent on <date>", and nothing after it
    assert mine["created_at"] == now and mine["details"] == "Lame left fore" and mine["type"] == "vet"
    assert set(mine) <= AS_SENT
    for gone in ("horse_name", "approved_at", "approved_by_user_id"):
        assert gone not in mine, gone


def test_another_barn_lead_sees_every_request_as_before(client, db):
    _requests(db)
    rows = listed(client, "mgr_other")
    assert sorted(rows) == ["sr_fenced", "sr_mine", "sr_no_horse", "sr_open", "sr_rider_other", "sr_rider_removed"]
    assert rows["sr_mine"]["status"] == "approved" and rows["sr_mine"]["horse_name"] == "Fenced"
    assert rows["sr_rider_removed"]["decline_reason"] == "Arena closed for the farrier"


def test_an_author_the_owner_removed_keeps_their_request_only_as_they_sent_it(client, db):
    _requests(db)
    rows = listed(client, "rider_removed")
    assert sorted(rows) == ["sr_rider_removed"]
    sent = rows["sr_rider_removed"]
    assert sent["status"] == "sent" and set(sent) <= AS_SENT
    assert (sent["arena_name"], sent["requested_date"], sent["requested_time"]) == ("Indoor", "2026-12-01", "10:00")
    for gone in ("horse_name", "declined_at", "decline_reason"):
        assert gone not in sent, gone


def test_an_author_not_removed_sees_their_own_requests_as_before(client, db):
    _requests(db)
    rows = listed(client, "rider_other")
    assert sorted(rows) == ["sr_rider_other"]
    assert rows["sr_rider_other"]["status"] == "approved" and rows["sr_rider_other"]["horse_name"] == "Fenced"


def test_a_request_on_a_horse_with_no_fence_is_listed_for_everyone_as_before(client, db):
    _requests(db)
    for user in ("mgr_removed", "mgr_other", "tr_now"):
        rows = listed(client, user)
        assert rows["sr_open"]["status"] == "pending" and rows["sr_open"]["horse_name"] == "Open", user
        assert rows["sr_no_horse"]["status"] == "pending" and rows["sr_no_horse"]["details"] == "Clinic setup", user


# The editor sources read the requests for the same screens (core/service_editor_commands.request_source), so they
# follow the list's rule, through the same helper: a removed reader gets a request on that horse only if they sent it,
# and that one as they sent it, in the review and in the version alike. (A reader who isn't a barn lead also gets their
# own owner care requests there, which the list doesn't return; the same rule holds for those.)

EDITOR_SOURCES = ("service_request_editor", "service_decision_portal", "service_decision_notice")


def source(client, user, adapter="service_request_editor"):
    response = client.get(f"/api/editor-sources/{adapter}", headers=h(user), params={"subject_id": BARN, "review": True})
    assert response.status_code == 200, response.text
    body = response.json()
    return body["source_version"], {entry["label"]: entry["values"] for entry in body["review"]}


@pytest.mark.parametrize("adapter", EDITOR_SOURCES)
def test_an_editor_source_gives_a_removed_manager_only_the_lists_rows(client, db, adapter):
    _requests(db)
    _, rows = source(client, "mgr_removed", adapter)
    assert sorted(rows) == ["sr_mine", "sr_no_horse", "sr_open"]
    assert rows["sr_mine"]["status"] == "sent" and "horse_name" not in rows["sr_mine"]
    assert rows["sr_open"]["status"] == "pending" and rows["sr_open"]["horse_name"] == "Open"


def test_an_editor_source_gives_a_removed_author_their_request_only_as_they_sent_it(client, db):
    _requests(db)
    _, rows = source(client, "rider_removed")
    assert sorted(rows) == ["sr_rider_removed"]
    sent = rows["sr_rider_removed"]
    assert sent["status"] == "sent" and sent["arena_name"] == "Indoor"
    for gone in ("horse_name", "decline_reason"):
        assert gone not in sent, gone


def test_an_editor_sources_version_doesnt_tell_a_removed_reader_the_barn_decided(client, db):
    _requests(db)
    removed, other, author = (source(client, user)[0] for user in ("mgr_removed", "mgr_other", "rider_removed"))
    db.service_requests.update_one({"id": "sr_fenced"}, {"$set": {"status": "declined", "decline_reason": "Not this week"}})
    db.service_requests.update_one({"id": "sr_rider_removed"}, {"$set": {"decline_reason": "Arena closed all week"}})
    db.service_requests.update_one({"id": "sr_mine"}, {"$set": {"approved_by_user_id": "mgr_new"}})
    assert source(client, "mgr_removed")[0] == removed
    assert source(client, "rider_removed")[0] == author
    assert source(client, "mgr_other")[0] != other   # a reader the fence doesn't reach sees the list change, as before


def _decide(client, user, adapter, base, target, request_id):
    return client.post(f"/api/editor-commands/{adapter}/decline", headers=h(user), json={
        "request_id": request_id, "base_version": base, "context": {"subject_id": BARN, "source_version": "everyday-editor:v1"},
        "data": {"target_id": target, "reason": ""}})


def test_a_removed_manager_can_still_decide_a_request_the_fence_doesnt_reach_after_the_barn_decided_one_it_does(client, db):
    _requests(db)
    removed, _ = source(client, "mgr_removed", "service_decision_portal")
    other, _ = source(client, "mgr_other", "service_decision_portal")
    db.service_requests.update_one({"id": "sr_fenced"}, {"$set": {"status": "declined", "decline_reason": "Not this week"}})
    decided = _decide(client, "mgr_removed", "service_decision_portal", removed, "sr_open", "fd27-decision-0001")
    assert decided.status_code == 200, decided.text   # their version never held sr_fenced, so it still stands
    assert db.service_requests.find_one({"id": "sr_open"})["status"] == "declined"
    stale = _decide(client, "mgr_other", "service_decision_portal", other, "sr_no_horse", "fd27-decision-0002")
    assert stale.status_code == 409, stale.text   # a reader the fence doesn't reach is sent to review the change, as before
    assert db.service_requests.find_one({"id": "sr_no_horse"})["status"] == "pending"


def test_an_editor_source_keeps_a_former_owners_care_request_only_as_they_sent_it(client, db):
    now = _requests(db)
    db.service_requests.insert_one({
        "id": "osr_former", "source": "owner_care_ledger", "horse_id": "h_fenced", "barn_id": BARN,
        "owner_user_id": "owner_former", "request_type": "care_follow_up", "message": "Check the left fore",
        "preferred_contact": "app", "status": "new", "created_at": now, "updated_at": now, "resolved_at": None,
        "resolved_by_user_id": None, "staff_note": None})
    db.horses.update_one({"id": "h_fenced"}, {"$addToSet": {"removed_custodian_user_ids": "owner_former"}})
    version, rows = source(client, "owner_former")
    assert rows == {"osr_former": {"id": "osr_former", "horse_id": "h_fenced", "created_at": now, "status": "sent"}}
    later = (dashboard._now_utc() + timedelta(hours=3)).isoformat()
    db.service_requests.update_one({"id": "osr_former"}, {"$set": {
        "status": "resolved", "staff_note": "Seen by the vet", "resolved_at": later, "resolved_by_user_id": "mgr_other",
        "updated_at": later, "arena_projection": {"state": "complete"}, "recovery_decision": {"request_id": "r1"}}})
    assert source(client, "owner_former") == (version, rows)   # nothing the barn wrote since reaches them


def test_an_editor_source_is_unchanged_for_a_reader_the_fence_doesnt_reach(client, db):
    _requests(db)
    for adapter in EDITOR_SOURCES:
        _, rows = source(client, "mgr_other", adapter)
        assert sorted(rows) == ["sr_fenced", "sr_mine", "sr_no_horse", "sr_open", "sr_rider_other", "sr_rider_removed"]
        assert rows["sr_mine"]["status"] == "approved" and rows["sr_mine"]["horse_name"] == "Fenced"
        assert rows["sr_rider_removed"]["decline_reason"] == "Arena closed for the farrier"
    _, mine = source(client, "rider_other")
    assert sorted(mine) == ["sr_rider_other"] and mine["sr_rider_other"]["status"] == "approved"


# FD-27 on deciding a request (lead, #1700, 29 Nov 01:38Z). A request on a horse whose owner removed the decider is
# answered exactly as an id that does not exist, before any status check, so no answer names its status. The arena
# notice tells no author whom the owner removed.

def _answer(response):
    return response.status_code, response.json().get("detail")


def _post(client, user, path, body=None):
    return client.post(f"/api/service-requests/{path}", headers=h(user), json=body or {})


NOT_FOUND = (404, "Service request not found")


@pytest.mark.parametrize("action", ["approve", "decline"])
def test_a_removed_barn_lead_holding_the_id_of_a_pending_request_on_that_horse_is_answered_as_for_no_such_id(
        client, db, action):
    _requests(db)
    assert _answer(_post(client, "mgr_removed", f"sr_no_such/{action}")) == NOT_FOUND
    assert _answer(_post(client, "mgr_removed", f"sr_fenced/{action}")) == NOT_FOUND
    row = db.service_requests.find_one({"id": "sr_fenced"})
    assert row["status"] == "pending" and not {"approved_at", "declined_at"} & set(row)


@pytest.mark.parametrize("action", ["approve", "decline"])
@pytest.mark.parametrize("decided", ["sr_rider_other", "sr_rider_removed", "sr_mine"])
def test_a_removed_barn_lead_is_never_told_the_status_of_a_decided_request_on_that_horse(client, db, action, decided):
    _requests(db)
    answer = _post(client, "mgr_removed", f"{decided}/{action}")
    assert _answer(answer) == NOT_FOUND   # never 409 "Request is already approved" (or declined), their own included
    for status in ("approved", "declined"):
        assert status not in answer.text


def test_a_removed_barn_lead_still_decides_a_request_the_fence_doesnt_reach(client, db):
    _requests(db)
    assert _post(client, "mgr_removed", "sr_open/approve").json()["status"] == "approved"
    assert _post(client, "mgr_removed", "sr_no_horse/decline").json()["status"] == "declined"


def test_a_barn_lead_the_fence_doesnt_reach_decides_as_before(client, db):
    _requests(db)
    assert _post(client, "mgr_other", "sr_fenced/decline", {"reason": "Not this week"}).json()["status"] == "declined"
    assert _answer(_post(client, "mgr_other", "sr_rider_other/approve")) == (409, "Request is already approved")
    assert _answer(_post(client, "mgr_other", "sr_no_such/approve")) == NOT_FOUND


def _delegate(db, user, by="mgr_other"):
    now = datetime.now(timezone.utc)
    db.delegations.insert_one({
        "id": f"dlg_{user}", "barn_id": BARN, "from_user_id": by, "to_user_id": user, "status": "active",
        "capabilities": ["service_request:approve", "service_request:decline"],
        "starts_at": (now - timedelta(days=1)).isoformat(), "ends_at": (now + timedelta(days=1)).isoformat()})


def test_a_delegate_the_owner_removed_is_answered_as_for_no_such_id(client, db):
    _requests(db)
    _delegate(db, "groom_removed")
    db.horses.update_one({"id": "h_fenced"}, {"$addToSet": {"removed_custodian_user_ids": "groom_removed"}})
    assert _post(client, "groom_removed", "sr_open/approve").json()["status"] == "approved"   # the delegation works
    for target in ("sr_fenced", "sr_rider_other"):
        for action in ("approve", "decline"):
            assert _answer(_post(client, "groom_removed", f"{target}/{action}")) == NOT_FOUND, (target, action)
    assert db.service_requests.find_one({"id": "sr_fenced"})["status"] == "pending"
    _delegate(db, "groom_other")   # a delegate the owner didn't remove decides it, as before
    assert _post(client, "groom_other", "sr_fenced/approve").json()["status"] == "approved"


@pytest.mark.parametrize("adapter", ["service_decision_portal", "service_decision_notice"])
@pytest.mark.parametrize("action", ["approve", "decline"])
def test_an_editor_decision_on_a_request_on_that_horse_is_answered_as_for_no_such_id(client, db, adapter, action):
    _requests(db)

    def decide(user, target, n):
        base, _ = source(client, user, adapter)
        return client.post(f"/api/editor-commands/{adapter}/{action}", headers=h(user), json={
            "request_id": f"fd27-{user}-{action}-{n:04d}", "base_version": base,
            "context": {"subject_id": BARN, "source_version": "everyday-editor:v1"},
            "data": {"target_id": target, "reason": ""}})

    receipts = db.registered_editor_command_receipts.count_documents({})
    nothing = _answer(decide("mgr_removed", "sr_no_such", 1))
    for n, target in enumerate(("sr_fenced", "sr_rider_other", "sr_mine"), start=2):
        assert _answer(decide("mgr_removed", target, n)) == nothing, target
    assert _answer(decide("mgr_removed", "sr_fenced", 2)) == nothing   # a retry of the same command, too
    assert db.registered_editor_command_receipts.count_documents({}) == receipts   # no receipt was ever claimed
    assert db.service_requests.find_one({"id": "sr_fenced"})["status"] == "pending"
    done = decide("mgr_other", "sr_fenced", 1)   # a barn lead the fence doesn't reach decides it here, as before
    assert done.status_code == 200, done.text
    assert db.service_requests.find_one({"id": "sr_fenced"})["status"] == {"approve": "approved", "decline": "declined"}[action]


def test_with_arena_notices_on_an_author_the_owner_removed_is_not_told_of_the_decision(client, db, monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "arena_notices")
    now = _requests(db)
    for sr_id, author, horse in (("sr_arena_removed", "rider_removed", "h_fenced"),
                                 ("sr_arena_other", "rider_other", "h_fenced"),
                                 ("sr_arena_elsewhere", "rider_removed", "h_open")):
        _arena_request(db, sr_id, author, horse, "2026-12-02", now)
        assert _post(client, "mgr_other", f"{sr_id}/decline", {"reason": "Owner asked us not to"}).status_code == 200
    # Removed from h_fenced only: the decision on their request about another horse still reaches them, as before.
    assert [row["event_id"] for row in db.notifications.find({"user_id": "rider_removed"})] == ["sr_arena_elsewhere"]
    told = list(db.notifications.find({"user_id": "rider_other"}, {"_id": 0}))
    assert [row["event_type"] for row in told] == ["service_request.arena_declined"]   # as before, for an author not removed
    assert "Owner asked us not to" in told[0]["summary"]


def _arena_request(db, sr_id, author, horse, day, now):
    db.service_requests.insert_one({
        "id": sr_id, "barn_id": BARN, "horse_id": horse, "type": "arena_use", "arena_name": "Indoor",
        "requested_date": day, "requested_time": "09:00", "rental_duration": "1_hour", "details": "Flat work",
        "requested_by": author, "requester_name": author.title(), "status": "pending", "created_at": now})


def test_with_arena_notices_on_an_approval_through_arena_admission_tells_no_author_the_owner_removed(client, db, monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "arena_notices")
    now = _requests(db)
    for sr_id, author, day in (("sr_arena_removed", "rider_removed", "2026-12-03"), ("sr_arena_other", "rider_other", "2026-12-04")):
        _arena_request(db, sr_id, author, "h_fenced", day, now)
        approved = _post(client, "mgr_other", f"{sr_id}/approve")
        assert approved.status_code == 200 and approved.json()["status"] == "approved", approved.text
    assert db.notifications.count_documents({"user_id": "rider_removed"}) == 0
    assert [row["event_type"] for row in db.notifications.find({"user_id": "rider_other"})] == ["service_request.arena_approved"]


def test_a_notice_whose_fence_cannot_be_read_is_not_sent_and_the_decision_stands(client, db, monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "arena_notices")
    now = _requests(db)
    _arena_request(db, "sr_arena_other", "rider_other", "h_fenced", "2026-12-05", now)
    from core import service_request_fence

    async def unreadable(*_args, **_kwargs):
        raise RuntimeError("the horses store did not answer")

    monkeypatch.setattr(service_request_fence, "author_is_fenced", unreadable)
    assert _post(client, "mgr_other", "sr_arena_other/decline").json()["status"] == "declined"
    assert db.notifications.count_documents({"user_id": "rider_other"}) == 0


def test_community_help_routes_to_the_current_trainer(client, db):
    from core import community_help
    from core.db import db as app_db
    horse = {"id": "h_open", "trainer_id": "tr_now", "trainer_user_id": "tr_old"}

    async def run():
        return await community_help.assigned_trainer_id(app_db, BARN, horse)
    assert client.portal.call(run) == "tr_now"
    legacy = {"id": "h_open", "trainer_user_id": "tr_old"}

    async def run_legacy():
        return await community_help.assigned_trainer_id(app_db, BARN, legacy)
    assert client.portal.call(run_legacy) == "tr_old"   # a legacy field alone still counts


def test_the_per_horse_task_timeline_is_404_for_a_removed_custodian(client, db):
    assert client.get("/api/horses/h_fenced/timeline", headers=h("mgr_removed")).status_code == 404
    assert client.get("/api/horses/h_open/timeline", headers=h("mgr_removed")).status_code == 200
    assert client.get("/api/horses/h_fenced/timeline", headers=h("mgr_other")).status_code == 200


# The pulse fence's review (#1772; the lead on #2052, 15 Dec): the owner requests on a horse are a read of that horse, so
# a custodian its owner removed lists none of them, as the pulse, the summary and GET /service-requests leave them out.
OWNER_REQUESTS = "/api/horse-ledger/{}/owner-service-requests"


def _owner_requests(db):
    now = dashboard._now_utc().isoformat()
    db.service_requests.insert_many([
        {"id": f"or_{horse[2:]}", "barn_id": BARN, "horse_id": horse, "source": "owner_care_ledger", "status": "new",
         "request_type": "question", "owner_user_id": "owner_former", "message": "Is he sound?", "created_at": now}
        for horse in ("h_fenced", "h_open")])


def test_a_removed_manager_lists_no_owner_request_on_the_horse_they_were_removed_from(client, db):
    _owner_requests(db)
    refused = client.get(OWNER_REQUESTS.format("h_fenced"), headers=h("mgr_removed"))
    assert refused.status_code == 404, refused.text
    assert refused.json() == client.get(OWNER_REQUESTS.format("h_no_such"), headers=h("mgr_removed")).json()   # as for no horse
    assert "or_fenced" not in refused.text and "Is he sound" not in refused.text


def test_the_owner_requests_list_is_as_before_for_a_manager_the_horse_does_not_fence(client, db):
    _owner_requests(db)
    other = client.get(OWNER_REQUESTS.format("h_fenced"), headers=h("mgr_other"))
    assert other.status_code == 200, other.text
    assert [row["id"] for row in other.json()["items"]] == ["or_fenced"]
    elsewhere = client.get(OWNER_REQUESTS.format("h_open"), headers=h("mgr_removed"))
    assert [row["id"] for row in elsewhere.json()["items"]] == ["or_open"]


def test_a_removed_admin_lists_no_owner_request_on_the_horse_they_were_removed_from(client, db):
    _owner_requests(db)
    db.users.insert_one({"id": "admin_removed", "email": "admin_removed@example.test", "full_name": "Admin_Removed",
                         "role": "admin", "barn_id": BARN, "email_verified": True, "account_status": "active",
                         "role_status": "active"})
    db.horses.update_one({"id": "h_fenced"}, {"$addToSet": {"removed_custodian_user_ids": "admin_removed"}})
    admin = {"Authorization": f"Bearer {create_token('admin_removed', 'admin', BARN)}"}
    refused = client.get(OWNER_REQUESTS.format("h_fenced"), headers=admin)
    assert refused.status_code == 404, refused.text
    assert refused.json() == client.get(OWNER_REQUESTS.format("h_no_such"), headers=admin).json()   # as for no horse
    assert "or_fenced" not in refused.text and "Is he sound" not in refused.text
    elsewhere = client.get(OWNER_REQUESTS.format("h_open"), headers=admin)
    assert [row["id"] for row in elsewhere.json()["items"]] == ["or_open"]


def test_a_manager_on_the_removed_list_who_owns_the_horse_still_lists_its_owner_requests(client, db):
    # The fence never reaches an owner (horse_ledger_grants.is_removed_custodian): a manager who is also the horse's
    # owner reads the barn's view of its requests, as before.
    _owner_requests(db)
    db.horses.update_one({"id": "h_fenced"}, {"$set": {"owner_id": "mgr_removed"}})
    owned = client.get(OWNER_REQUESTS.format("h_fenced"), headers=h("mgr_removed"))
    assert owned.status_code == 200, owned.text
    assert [row["id"] for row in owned.json()["items"]] == ["or_fenced"]
