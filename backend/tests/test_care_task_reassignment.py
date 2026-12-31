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
    left = {"n": 2}  # both reads before the compare-and-set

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


def test_patch_cannot_move_a_task_while_the_switch_is_on(on):
    db = _seeded_db()
    c = _client(db, GROOM)
    r = c.patch("/api/tasks/task-feed", json={"assignee_user_id": "owner-1"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "care_reassign_use_route"
    r = _client(db, MANAGER).patch("/api/tasks/task-feed", json={"assignee_role": "groom"})
    assert r.status_code == 409
    assert _task(db)["assignee_user_id"] is None and _task(db)["assignee_role"] is None
    assert c.patch("/api/tasks/task-feed", json={"title": "Morning hay", "assignee_user_id": None}).status_code == 200


def test_patch_still_moves_a_task_while_the_switch_is_off(monkeypatch):
    monkeypatch.delenv(ctr.ENV, raising=False)
    db = _seeded_db()
    assert _client(db, GROOM).patch("/api/tasks/task-feed", json={"assignee_user_id": "groom-1"}).status_code == 200
    assert _task(db)["assignee_user_id"] == "groom-1"


def test_a_task_stored_with_empty_assignees_can_be_moved(on):
    db = _seeded_db()
    _task(db).update(assignee_user_id="", assignee_role="")
    r = _move(db, assignee_user_id="groom-1", reason="Covering")
    assert r.status_code == 200, r.text
    assert _task(db)["assignee_user_id"] == "groom-1"
    del _task(db)["assignee_role"]  # and with the field missing altogether
    assert _move(db, assignee_user_id="trainer-1", reason="Covering").status_code == 200


def _fail_once(monkeypatch, cls, name):
    real = getattr(cls, name)
    left = {"n": 1}

    async def flaky(self, *a, **k):
        if left["n"] and (cls is not type(_seeded_db().tasks) or self.name == "tasks"):
            left["n"] -= 1
            raise RuntimeError("lost connection")
        return await real(self, *a, **k)
    monkeypatch.setattr(cls, name, flaky)


def test_a_move_that_landed_before_a_failure_is_finished_by_its_resend(on, monkeypatch):
    from task_engine import TaskEngine
    db = _seeded_db()
    _fail_once(monkeypatch, TaskEngine, "emit_event")  # fails after the task update
    with pytest.raises(RuntimeError):
        _move(db, assignee_user_id="groom-1", reason="Covering", client_reassign_id="op-9")
    assert _task(db)["assignee_user_id"] == "groom-1"
    assert db[ctr.COLLECTION].rows[0]["state"] == "pending"
    again = _move(db, assignee_user_id="groom-1", reason="Covering", client_reassign_id="op-9")
    assert again.status_code == 200 and again.json()["replayed"] is True
    assert again.json()["reassignment"]["state"] == "committed"
    assert db[ctr.COLLECTION].rows[0]["state"] == "committed"
    assert sum(e["event_type"] == "task.reassigned" for e in db.task_events.rows) == 1


def test_a_move_that_failed_before_the_task_update_is_made_by_its_resend(on, monkeypatch):
    db = _seeded_db()
    _fail_once(monkeypatch, type(db.tasks), "update_one")
    with pytest.raises(RuntimeError):
        _move(db, assignee_user_id="groom-1", reason="Covering", client_reassign_id="op-8")
    assert _task(db)["assignee_user_id"] is None and db[ctr.COLLECTION].rows[0]["state"] == "pending"
    again = _move(db, assignee_user_id="groom-1", reason="Covering", client_reassign_id="op-8")
    assert again.status_code == 200 and _task(db)["assignee_user_id"] == "groom-1"
    assert len(db[ctr.COLLECTION].rows) == 1 and db[ctr.COLLECTION].rows[0]["state"] == "committed"
    assert sum(e["event_type"] == "task.reassigned" for e in db.task_events.rows) == 1


def test_a_second_barn_member_is_eligible_only_as_staff(on):
    db = _seeded_db()
    db.seed("users", [_user("groom-x", "groom", barn_id="barn-2"), _user("owner-x", "horse_owner", barn_id="barn-2")])
    db.seed("account_memberships", [
        {"user_id": "groom-x", "barn_id": "barn-1", "membership_status": "active", "account_type": "facility",
         "role": "groom"},
        {"user_id": "owner-x", "barn_id": "barn-1", "membership_status": "active", "account_type": "facility",
         "role": "horse_owner"}])
    assert _move(db, assignee_user_id="owner-x", reason="Covering").json()["detail"]["code"] \
        == "care_reassign_not_eligible"
    assert _move(db, assignee_user_id="groom-x", reason="Covering").status_code == 200


def _key(client_id, tid="task-feed", barn="barn-1"):
    import hashlib
    import json
    return "trs_" + hashlib.sha256(json.dumps(["task_reassign", barn, tid, client_id]).encode()).hexdigest()[:32]


def _pending(key, before, after, reason="Covering"):
    import hashlib
    import json
    changes = {"assignee_user_id": after["assignee_user_id"]}
    fp = hashlib.sha256(json.dumps([changes, reason], sort_keys=True).encode()).hexdigest()
    return {"_id": key, "id": key, "tenant_id": "default", "barn_id": "barn-1", "task_id": "task-feed",
            "state": "pending", "before": before, "after": after, "reason": reason, "fingerprint": fp,
            "released_user_id": before["assignee_user_id"], "reassigned_by": {"user_id": "manager-1"},
            "reassigned_at": "2026-10-29T00:00:00+00:00"}


def test_a_pending_record_dropped_by_a_concurrent_request_does_not_lose_the_move(on, monkeypatch):
    db = _seeded_db()
    key = _key("op-7")
    none = {"assignee_user_id": None, "assignee_role": None}
    db.seed(ctr.COLLECTION, [_pending(key, none, {"assignee_user_id": "groom-1", "assignee_role": None})])
    coll = type(db[ctr.COLLECTION])
    real = coll.update_one
    left = {"n": 1}

    async def update_one(self, query, update, *a, **k):
        if self.name == ctr.COLLECTION and query.get("state") == "pending" and left["n"]:
            left["n"] -= 1
            self.rows = [r for r in self.rows if r.get("_id") != key]  # the other request drops it first
        return await real(self, query, update, *a, **k)

    monkeypatch.setattr(coll, "update_one", update_one)
    r = _move(db, assignee_user_id="groom-1", reason="Covering", client_reassign_id="op-7")
    assert r.status_code == 200, r.text
    rows = db[ctr.COLLECTION].rows
    assert len(rows) == 1 and rows[0]["state"] == "committed" and _task(db)["assignee_user_id"] == "groom-1"
    assert sum(e["event_type"] == "task.reassigned" for e in db.task_events.rows) == 1


def test_the_committed_record_describes_what_landed_not_a_stale_copy(on):
    db = _seeded_db()
    key = _key("op-6")
    landed_before = {"assignee_user_id": "trainer-2", "assignee_role": None}
    after = {"assignee_user_id": "groom-1", "assignee_role": None}
    stamp = {**_pending(key, landed_before, after), "state": "pending"}
    stamp.pop("_id")
    _task(db).update(assignee_user_id="groom-1", last_reassignment=stamp)  # landed from trainer-2
    stale = _pending(key, {"assignee_user_id": None, "assignee_role": None}, after)  # a resend's older read
    db.seed(ctr.COLLECTION, [stale])
    r = _move(db, assignee_user_id="groom-1", reason="Covering", client_reassign_id="op-6")
    assert r.status_code == 200 and r.json()["replayed"] is True
    row = db[ctr.COLLECTION].rows[0]
    assert row["state"] == "committed" and row["before"]["assignee_user_id"] == "trainer-2"
    assert row["released_user_id"] == "trainer-2"
    event = next(e for e in db.task_events.rows if e["event_type"] == "task.reassigned")
    assert event["payload_snapshot"]["previous_assignee_user_id"] == "trainer-2"


def test_a_move_whose_record_was_lost_after_it_landed_is_recorded_by_its_resend(on):
    db = _seeded_db()
    key = _key("op-5")
    after = {"assignee_user_id": "groom-1", "assignee_role": None}
    stamp = _pending(key, {"assignee_user_id": None, "assignee_role": None}, after)
    stamp.pop("_id")
    _task(db).update(assignee_user_id="groom-1", last_reassignment=stamp)  # landed; no record row at all
    r = _move(db, assignee_user_id="groom-1", reason="Covering", client_reassign_id="op-5")
    assert r.status_code == 200 and r.json()["replayed"] is True
    rows = db[ctr.COLLECTION].rows
    assert len(rows) == 1 and rows[0]["state"] == "committed" and rows[0]["_id"] == key
    other = _move(db, assignee_user_id="trainer-1", reason="Covering", client_reassign_id="op-5")
    assert other.status_code == 409 and other.json()["detail"]["code"] == "care_reassign_id_reused"


def test_a_later_move_records_an_unfinished_earlier_one_and_its_resend_is_a_replay(on, monkeypatch):
    from task_engine import TaskEngine
    db = _seeded_db()
    _fail_once(monkeypatch, TaskEngine, "emit_event")
    with pytest.raises(RuntimeError):  # K lands (none -> groom-1), its event fails
        _move(db, assignee_user_id="groom-1", reason="A", client_reassign_id="op-K")
    k2 = _move(db, TRAINER, assignee_user_id="trainer-2", reason="B", client_reassign_id="op-K2")
    assert k2.status_code == 200 and _task(db)["assignee_user_id"] == "trainer-2"
    again = _move(db, assignee_user_id="groom-1", reason="A", client_reassign_id="op-K")
    assert again.status_code == 200 and again.json()["replayed"] is True
    assert _task(db)["assignee_user_id"] == "trainer-2"  # the resend does not undo the later move
    rows = {r["_id"]: r for r in db[ctr.COLLECTION].rows}
    k, k2_row = rows[_key("op-K")], rows[_key("op-K2")]
    assert k["state"] == k2_row["state"] == "committed"
    assert (k["before"]["assignee_user_id"], k["after"]["assignee_user_id"]) == (None, "groom-1")
    assert (k2_row["before"]["assignee_user_id"], k2_row["after"]["assignee_user_id"]) == ("groom-1", "trainer-2")
    reasons = [e["payload_snapshot"]["reason"] for e in db.task_events.rows if e["event_type"] == "task.reassigned"]
    assert sorted(reasons) == ["A", "B"]


def test_a_move_read_before_another_landed_cannot_replace_that_ones_stamp(on, monkeypatch):
    db = _seeded_db()
    s1, s2 = _key("op-S1"), _key("op-S2")
    a = {"assignee_user_id": "groom-1", "assignee_role": None}
    old_stamp = {**_pending(s1, {"assignee_user_id": None, "assignee_role": None}, a), "state": "committed"}
    new_stamp = _pending(s2, {"assignee_user_id": "trainer-2", "assignee_role": None}, a)  # landed, unfinished
    for s in (old_stamp, new_stamp):
        s.pop("_id")
    db.seed(ctr.COLLECTION, [{**old_stamp, "_id": s1}, {**new_stamp, "_id": s2}])
    _task(db).update(assignee_user_id="groom-1", last_reassignment=new_stamp)
    coll = type(db.tasks)
    real_find = coll.find_one
    left = {"n": 2}

    async def find_one(self, query, *args, **k):
        row = await real_find(self, query, *args, **k)
        if row and self.name == "tasks" and left["n"] > 0:  # read when S1 was still the last move (same assignee)
            left["n"] -= 1
            return {**row, "last_reassignment": old_stamp}
        return row

    monkeypatch.setattr(coll, "find_one", find_one)
    r = _move(db, assignee_user_id="trainer-1", reason="Covering")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "care_reassign_conflict"
    assert _task(db)["last_reassignment"]["id"] == s2 and _task(db)["assignee_user_id"] == "groom-1"
    assert _move(db, assignee_user_id="trainer-1", reason="Covering").status_code == 200  # fresh read: S2 recorded first
    assert next(r for r in db[ctr.COLLECTION].rows if r["_id"] == s2)["state"] == "committed"


# A daily series is expanded in the barn's local time (the seeded barn has none: the default barn zone), so its
# evening occurrence keeps its local hour across a daylight-saving change and may fall on another UTC date. The
# series starts at 18:00 local tomorrow, whatever the wall clock, and days are counted in local dates.
def _daily(db, c, **over):
    from datetime import datetime, time, timedelta, timezone
    from core.barn_clock import zone_for
    from task_engine import iso, now_utc
    tz = zone_for(None)
    first_day = now_utc().astimezone(tz).date() + timedelta(days=1)
    start = datetime.combine(first_day, time(18, 0), tzinfo=tz).astimezone(timezone.utc)
    body = {"category": "custom", "title": "Evening meds", "linked_horse_ids": ["horse-1"],
            "rrule": "FREQ=DAILY", "dtstart": iso(start), "default_assignee_user_id": "groom-1", **over}
    tpl = c.post("/api/task-templates", json=body).json()["template"]
    series = sorted((t for t in db.tasks.rows if t.get("template_id") == tpl["id"]), key=lambda t: t["scheduled_at"])
    return tpl, body, series[1], start


def _local_day(when):
    from core.barn_clock import zone_for
    from task_engine import parse_iso
    return parse_iso(when).astimezone(zone_for(None)).date()


def _day_tasks(db, tpl_id, when):
    day = _local_day(when)
    return [t for t in db.tasks.rows if t.get("template_id") == tpl_id and _local_day(t["scheduled_at"]) == day]


@pytest.mark.parametrize("recurrence", ["", "1"])
def test_a_template_edit_re_makes_a_reassigned_occurrence_and_keeps_its_person(on, monkeypatch, recurrence):
    from datetime import timedelta
    from task_engine import iso
    monkeypatch.setenv("CARE_RECURRENCE_ENABLED", recurrence)
    db = _seeded_db()
    c = _client(db, MANAGER)
    tpl, body, tomorrow, start = _daily(db, c)
    assert _move(db, tid=tomorrow["id"], assignee_user_id="trainer-1", reason="Groom off sick").status_code == 200
    edit = {**body, "title": "Evening meds HALF DOSE", "dtstart": iso(start + timedelta(hours=1))}
    assert c.patch(f"/api/task-templates/{tpl['id']}", json=edit).status_code == 200
    day = _day_tasks(db, tpl["id"], tomorrow["scheduled_at"])
    assert len(day) == 1, day  # one task that day, never a second dose
    new = day[0]
    assert new["title"] == "Evening meds HALF DOSE" and new["scheduled_at"] > tomorrow["scheduled_at"]
    assert new["assignee_user_id"] == "trainer-1"  # the reassigned person carries over
    record = db[ctr.COLLECTION].rows[0]
    assert record["task_id"] == new["id"] and record["carried_from_task_id"] == tomorrow["id"]
    assert new["last_reassignment"]["id"] == record["id"]
    others = [t for t in db.tasks.rows if t.get("template_id") == tpl["id"] and t["id"] != new["id"]
              and t["scheduled_at"] > tomorrow["scheduled_at"]]
    assert others and all(t["assignee_user_id"] == "groom-1" for t in others)


def test_a_template_edit_that_changes_the_days_shape_ends_the_reassignment_on_record(on, monkeypatch):
    db = _seeded_db()
    c = _client(db, MANAGER)
    tpl, body, tomorrow, start = _daily(db, c)
    _move(db, tid=tomorrow["id"], assignee_user_id="trainer-1", reason="Groom off sick")
    edit = {**body, "rrule": "FREQ=HOURLY;INTERVAL=12"}  # twice a day now
    assert c.patch(f"/api/task-templates/{tpl['id']}", json=edit).status_code == 200
    assert all(t["assignee_user_id"] == "groom-1" for t in _day_tasks(db, tpl["id"], tomorrow["scheduled_at"]))
    record = db[ctr.COLLECTION].rows[0]
    assert record["superseded_by"] == "template_edit" and record["state"] == "committed"


def _edit_time(c, tpl, body, start, hours=1, **over):
    from datetime import timedelta
    from task_engine import iso
    return c.patch(f"/api/task-templates/{tpl['id']}", json={**body, "dtstart": iso(start + timedelta(hours=hours)), **over})


def test_an_unfinished_move_is_recorded_and_follows_its_carried_task(on, monkeypatch):
    from task_engine import TaskEngine
    db = _seeded_db()
    c = _client(db, MANAGER)
    tpl, body, tomorrow, start = _daily(db, c)
    _fail_once(monkeypatch, TaskEngine, "emit_event")
    with pytest.raises(RuntimeError):
        _move(db, tid=tomorrow["id"], assignee_user_id="trainer-1", reason="Groom off sick", client_reassign_id="u-1")
    assert db[ctr.COLLECTION].rows[0]["state"] == "pending"
    assert _edit_time(c, tpl, body, start).status_code == 200
    new = _day_tasks(db, tpl["id"], tomorrow["scheduled_at"])[0]
    record = db[ctr.COLLECTION].rows[0]
    assert record["state"] == "committed" and record["task_id"] == new["id"]
    assert new["last_reassignment"]["task_id"] == new["id"] and new["last_reassignment"]["state"] == "committed"
    assert sum(e["event_type"] == "task.reassigned" for e in db.task_events.rows) == 1
    _move(db, tid=new["id"], assignee_user_id="groom-1", reason="Back")  # a later roll-forward keeps the new id
    assert next(r for r in db[ctr.COLLECTION].rows if r["_id"] == record["_id"])["task_id"] == new["id"]


def test_an_unfinished_move_is_recorded_when_the_edit_supersedes_it(on, monkeypatch):
    from task_engine import TaskEngine
    db = _seeded_db()
    c = _client(db, MANAGER)
    tpl, body, tomorrow, start = _daily(db, c)
    _fail_once(monkeypatch, TaskEngine, "emit_event")
    with pytest.raises(RuntimeError):
        _move(db, tid=tomorrow["id"], assignee_user_id="trainer-1", reason="Groom off sick")
    assert c.patch(f"/api/task-templates/{tpl['id']}", json={**body, "rrule": "FREQ=HOURLY;INTERVAL=12"}).status_code == 200
    record = db[ctr.COLLECTION].rows[0]
    assert record["state"] == "committed" and record["superseded_by"] == "template_edit"
    assert sum(e["event_type"] == "task.reassigned" for e in db.task_events.rows) == 1


def test_a_move_on_the_new_task_before_the_carry_is_never_overwritten(on, monkeypatch):
    from task_engine import TaskEngine
    db = _seeded_db()
    c = _client(db, MANAGER)
    tpl, body, tomorrow, start = _daily(db, c)
    _move(db, tid=tomorrow["id"], assignee_user_id="trainer-1", reason="Groom off sick")
    real = ctr.resolve_pending_carries

    async def someone_moves_first(db_, engine, template, tz):
        day = _day_tasks(db, tpl["id"], tomorrow["scheduled_at"])
        for t in day:
            if not t.get("last_reassignment"):
                other = {**_pending("trs_other", {"assignee_user_id": "groom-1", "assignee_role": None},
                                    {"assignee_user_id": "trainer-2", "assignee_role": None}), "state": "committed"}
                other.pop("_id")
                t.update(assignee_user_id="trainer-2", last_reassignment=other)
                db.seed(ctr.COLLECTION, [{**other, "_id": "trs_other"}])
        return await real(db_, engine, template, tz)

    monkeypatch.setattr(ctr, "resolve_pending_carries", someone_moves_first)
    assert _edit_time(c, tpl, body, start).status_code == 200
    new = _day_tasks(db, tpl["id"], tomorrow["scheduled_at"])[0]
    assert new["assignee_user_id"] == "trainer-2"
    record = next(r for r in db[ctr.COLLECTION].rows if r["_id"] != "trs_other")
    assert record["task_id"] == tomorrow["id"] and record["superseded_by"] == "template_edit"
    assert not [e for e in db.task_events.rows if e["event_type"] == "task.reassignment_carried"]


def test_a_move_that_lands_while_the_edit_runs_is_carried_in_the_next_round(on, monkeypatch):
    db = _seeded_db()
    c = _client(db, MANAGER)
    tpl, body, tomorrow, start = _daily(db, c)
    later = sorted((t for t in db.tasks.rows if t.get("template_id") == tpl["id"]), key=lambda t: t["scheduled_at"])[2]
    key = _key("late", tid=later["id"])
    landed = {**_pending(key, {"assignee_user_id": "groom-1", "assignee_role": None},
                         {"assignee_user_id": "trainer-1", "assignee_role": None}), "task_id": later["id"]}
    landed.pop("_id")
    coll = type(db.tasks)
    real_delete = coll.delete_many
    left = {"n": 1}

    async def delete_many(self, query):
        if self.name == "tasks" and left["n"] and query.get("last_reassignment") == {"$exists": False}:
            left["n"] -= 1  # a lead's move lands on another occurrence just before the unstamped delete
            row = next(t for t in self.rows if t["id"] == later["id"])
            row.update(assignee_user_id="trainer-1", last_reassignment=landed)
        return await real_delete(self, query)

    monkeypatch.setattr(coll, "delete_many", delete_many)
    assert _edit_time(c, tpl, body, start).status_code == 200
    day = _day_tasks(db, tpl["id"], later["scheduled_at"])
    assert len(day) == 1 and day[0]["id"] != later["id"]
    assert day[0]["assignee_user_id"] == "trainer-1" and day[0]["last_reassignment"]["id"] == key
    record = next(r for r in db[ctr.COLLECTION].rows if r["_id"] == key)
    assert record["state"] == "committed" and record["task_id"] == day[0]["id"]


def _landed(key, task_id, before_user, after_user, reason="Covering"):
    row = {**_pending(key, {"assignee_user_id": before_user, "assignee_role": None},
                      {"assignee_user_id": after_user, "assignee_role": None}, reason), "task_id": task_id,
           "state": "committed"}
    row.pop("_id")
    return row


def test_a_newer_move_just_before_the_stamped_delete_is_the_one_carried(on, monkeypatch):
    db = _seeded_db()
    c = _client(db, MANAGER)
    tpl, body, tomorrow, start = _daily(db, c)
    _move(db, tid=tomorrow["id"], assignee_user_id="trainer-1", reason="Groom off sick")
    newer = _landed("trs_newer", tomorrow["id"], "trainer-1", "trainer-2")
    db.seed(ctr.COLLECTION, [{**newer, "_id": "trs_newer"}])
    coll = type(db.tasks)
    real_delete = coll.delete_many
    left = {"n": 1}

    async def delete_many(self, query):
        if self.name == "tasks" and left["n"] and "last_reassignment.id" in query:
            left["n"] -= 1  # another lead's move lands between the read and the delete
            row = next(t for t in self.rows if t["id"] == tomorrow["id"])
            row.update(assignee_user_id="trainer-2", last_reassignment=newer)
        return await real_delete(self, query)

    monkeypatch.setattr(coll, "delete_many", delete_many)
    assert _edit_time(c, tpl, body, start).status_code == 200
    day = _day_tasks(db, tpl["id"], tomorrow["scheduled_at"])
    assert len(day) == 1 and day[0]["assignee_user_id"] == "trainer-2"
    assert day[0]["last_reassignment"]["id"] == "trs_newer"


def test_a_move_just_before_the_carry_writes_keeps_the_new_task(on, monkeypatch):
    db = _seeded_db()
    c = _client(db, MANAGER)
    tpl, body, tomorrow, start = _daily(db, c)
    _move(db, tid=tomorrow["id"], assignee_user_id="trainer-1", reason="Groom off sick")
    coll = type(db.tasks)
    real_update = coll.update_one
    left = {"n": 1}

    async def update_one(self, query, update, *a, **k):
        if (self.name == "tasks" and left["n"] and query.get("last_reassignment") == {"$exists": False}
                and "id" in query and query["id"] != tomorrow["id"]):
            left["n"] -= 1  # a lead moves the re-made task first
            row = next(t for t in self.rows if t["id"] == query["id"])
            row.update(assignee_user_id="trainer-2",
                       last_reassignment=_landed("trs_first", query["id"], "groom-1", "trainer-2"))
        return await real_update(self, query, update, *a, **k)

    monkeypatch.setattr(coll, "update_one", update_one)
    assert _edit_time(c, tpl, body, start).status_code == 200
    day = _day_tasks(db, tpl["id"], tomorrow["scheduled_at"])
    assert len(day) == 1 and day[0]["assignee_user_id"] == "trainer-2"
    record = db[ctr.COLLECTION].rows[0]
    assert record["superseded_by"] == "template_edit" and record["task_id"] == tomorrow["id"]
    assert not [e for e in db.task_events.rows if e["event_type"] == "task.reassignment_carried"]



def test_a_failure_after_the_delete_is_carried_by_the_retry(on, monkeypatch):
    from task_engine import TaskEngine
    db = _seeded_db()
    c = _client(db, MANAGER)
    tpl, body, tomorrow, start = _daily(db, c)
    _move(db, tid=tomorrow["id"], assignee_user_id="trainer-1", reason="Groom off sick")
    _fail_once(monkeypatch, TaskEngine, "materialize_template")
    with pytest.raises(RuntimeError):
        _edit_time(c, tpl, body, start)
    assert not [t for t in db.tasks.rows if t["id"] == tomorrow["id"]]  # the old task is gone
    assert db[ctr.COLLECTION].rows[0].get("carry_pending")
    assert _edit_time(c, tpl, body, start).status_code == 200  # the lead saves again
    day = _day_tasks(db, tpl["id"], tomorrow["scheduled_at"])
    assert len(day) == 1 and day[0]["assignee_user_id"] == "trainer-1"
    record = db[ctr.COLLECTION].rows[0]
    assert "carry_pending" not in record and record["task_id"] == day[0]["id"]


def test_a_materialization_by_someone_else_during_the_edit_still_carries(on, monkeypatch):
    from task_engine import TaskEngine
    db = _seeded_db()
    c = _client(db, MANAGER)
    tpl, body, tomorrow, start = _daily(db, c)
    _move(db, tid=tomorrow["id"], assignee_user_id="trainer-1", reason="Groom off sick")
    coll = type(db.tasks)
    real_delete = coll.delete_many
    left = {"n": 1}

    async def delete_many(self, query):
        out = await real_delete(self, query)
        if self.name == "tasks" and left["n"] and "last_reassignment.id" in query:
            left["n"] -= 1  # the background materializer runs right after the delete, from the saved template
            saved = next(r for r in db.task_templates.rows if r["id"] == tpl["id"])
            await TaskEngine(db).materialize_template(dict(saved))
        return out

    monkeypatch.setattr(coll, "delete_many", delete_many)
    assert _edit_time(c, tpl, body, start).status_code == 200
    day = _day_tasks(db, tpl["id"], tomorrow["scheduled_at"])
    assert len(day) == 1 and day[0]["assignee_user_id"] == "trainer-1"
    assert "superseded_by" not in db[ctr.COLLECTION].rows[0]


def test_a_failure_before_the_delete_carries_once(on, monkeypatch):
    db = _seeded_db()
    c = _client(db, MANAGER)
    tpl, body, tomorrow, start = _daily(db, c)
    _move(db, tid=tomorrow["id"], assignee_user_id="trainer-1", reason="Groom off sick")
    coll = type(db.tasks)
    real_delete = coll.delete_many
    left = {"n": 1}

    async def delete_many(self, query):
        if self.name == "tasks" and left["n"] and "last_reassignment.id" in query:
            left["n"] -= 1
            raise RuntimeError("lost connection")  # carry written down, task not yet deleted
        return await real_delete(self, query)

    monkeypatch.setattr(coll, "delete_many", delete_many)
    with pytest.raises(RuntimeError):
        _edit_time(c, tpl, body, start)
    assert _edit_time(c, tpl, body, start).status_code == 200
    day = _day_tasks(db, tpl["id"], tomorrow["scheduled_at"])
    assert len(day) == 1 and day[0]["assignee_user_id"] == "trainer-1"
    record = db[ctr.COLLECTION].rows[0]
    assert "superseded_by" not in record and "carry_pending" not in record



def test_a_failure_inside_the_carry_is_finished_by_the_next_materialization(on, monkeypatch):
    from task_engine import TaskEngine
    db = _seeded_db()
    c = _client(db, MANAGER)
    tpl, body, tomorrow, start = _daily(db, c)
    _move(db, tid=tomorrow["id"], assignee_user_id="trainer-1", reason="Groom off sick")
    coll = type(db.tasks)
    real_update = coll.update_one
    left = {"n": 1}

    async def update_one(self, query, update, *a, **k):
        if self.name == "tasks" and left["n"] and query.get("last_reassignment") == {"$exists": False} and "id" in query:
            left["n"] -= 1
            raise RuntimeError("lost connection")  # the carry's write fails; the plan stays written down
        return await real_update(self, query, update, *a, **k)

    monkeypatch.setattr(coll, "update_one", update_one)
    with pytest.raises(RuntimeError):
        _edit_time(c, tpl, body, start)
    assert db[ctr.COLLECTION].rows[0].get("carry_pending")
    saved = next(r for r in db.task_templates.rows if r["id"] == tpl["id"])
    import asyncio
    asyncio.run(TaskEngine(db).materialize_template(dict(saved)))  # the background loop, no new edit
    day = _day_tasks(db, tpl["id"], tomorrow["scheduled_at"])
    assert len(day) == 1 and day[0]["assignee_user_id"] == "trainer-1"
    record = db[ctr.COLLECTION].rows[0]
    assert "carry_pending" not in record and record["task_id"] == day[0]["id"] and "superseded_by" not in record


def test_a_carry_that_landed_before_a_failure_is_finished_not_superseded(on, monkeypatch):
    from task_engine import TaskEngine
    db = _seeded_db()
    c = _client(db, MANAGER)
    tpl, body, tomorrow, start = _daily(db, c)
    _move(db, tid=tomorrow["id"], assignee_user_id="trainer-1", reason="Groom off sick")
    real_emit = TaskEngine.emit_event

    async def emit(self, *a, **k):
        if k.get("event_type") == "task.reassignment_carried" and not getattr(emit, "done", False):
            emit.done = True
            raise RuntimeError("lost connection")
        return await real_emit(self, *a, **k)

    monkeypatch.setattr(TaskEngine, "emit_event", emit)
    with pytest.raises(RuntimeError):
        _edit_time(c, tpl, body, start)
    saved = next(r for r in db.task_templates.rows if r["id"] == tpl["id"])
    import asyncio
    asyncio.run(TaskEngine(db).materialize_template(dict(saved)))
    day = _day_tasks(db, tpl["id"], tomorrow["scheduled_at"])
    assert len(day) == 1 and day[0]["assignee_user_id"] == "trainer-1"
    record = db[ctr.COLLECTION].rows[0]
    assert "superseded_by" not in record and record["task_id"] == day[0]["id"]
    assert sum(e["event_type"] == "task.reassignment_carried" for e in db.task_events.rows) == 1


def test_a_plan_whose_old_task_still_stands_waits_for_its_own_stamp(on, monkeypatch):
    import asyncio
    from task_engine import TaskEngine
    db = _seeded_db()
    c = _client(db, MANAGER)
    tpl, body, tomorrow, start = _daily(db, c)
    _move(db, tid=tomorrow["id"], assignee_user_id="trainer-1", reason="Groom off sick")
    coll = type(db.tasks)
    real_delete = coll.delete_many
    left = {"n": 1}

    async def delete_many(self, query):
        if self.name == "tasks" and left["n"] and "last_reassignment.id" in query:
            left["n"] -= 1
            raise RuntimeError("lost connection")  # plan written, old task not deleted
        return await real_delete(self, query)

    monkeypatch.setattr(coll, "delete_many", delete_many)
    with pytest.raises(RuntimeError):
        _edit_time(c, tpl, body, start)
    saved = next(r for r in db.task_templates.rows if r["id"] == tpl["id"])
    asyncio.run(TaskEngine(db).materialize_template(dict(saved)))  # the background loop
    assert [t for t in db.tasks.rows if t["id"] == tomorrow["id"]][0]["assignee_user_id"] == "trainer-1"
    assert db[ctr.COLLECTION].rows[0]["task_id"] == tomorrow["id"]  # not carried while its task stands
    assert not [t for t in db.tasks.rows if t["id"] != tomorrow["id"] and t.get("assignee_user_id") == "trainer-1"]
    assert _edit_time(c, tpl, body, start).status_code == 200
    day = _day_tasks(db, tpl["id"], tomorrow["scheduled_at"])
    assert len([t for t in day if t["assignee_user_id"] == "trainer-1"]) == 1
    assert "superseded_by" not in db[ctr.COLLECTION].rows[0]



def test_writing_a_plan_drops_an_older_plan_for_the_same_task(on):
    db = _seeded_db()
    c = _client(db, MANAGER)
    tpl, body, tomorrow, start = _daily(db, c)
    _move(db, tid=tomorrow["id"], assignee_user_id="trainer-1", reason="Groom off sick")
    stale = {**_landed("trs_stale", tomorrow["id"], None, "trainer-2"),
             "carry_pending": {"template_id": tpl["id"], "from_task_id": tomorrow["id"], "slot": ["x", 1],
                               "assignment": {"assignee_user_id": "trainer-2", "assignee_role": None}}}
    db.seed(ctr.COLLECTION, [{**stale, "_id": "trs_stale"}])
    assert _edit_time(c, tpl, body, start).status_code == 200
    assert "carry_pending" not in next(r for r in db[ctr.COLLECTION].rows if r["_id"] == "trs_stale")
    assert _day_tasks(db, tpl["id"], tomorrow["scheduled_at"])[0]["assignee_user_id"] == "trainer-1"


def test_a_reassigned_evening_task_carries_across_the_daylight_saving_change(on, monkeypatch):
    """US daylight saving ends 1 Nov 2026. A daily 18:00 (local) task reassigned for that day, then moved to
    19:00, is one task at 19:00 EST (00:00 UTC on 2 Nov) that keeps its reassigned person."""
    from datetime import datetime, timezone
    import task_engine
    fixed = datetime(2026, 10, 31, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(task_engine, "now_utc", lambda: fixed)
    db = _seeded_db()
    c = _client(db, MANAGER)
    body = {"category": "custom", "title": "Evening meds", "linked_horse_ids": ["horse-1"], "rrule": "FREQ=DAILY",
            "dtstart": "2026-10-31T22:00:00+00:00", "default_assignee_user_id": "groom-1"}  # 18:00 EDT
    tpl = c.post("/api/task-templates", json=body).json()["template"]
    nov1 = next(t for t in db.tasks.rows if t.get("template_id") == tpl["id"] and t["scheduled_at"].startswith("2026-11-01"))
    assert nov1["scheduled_at"] == "2026-11-01T23:00:00+00:00"  # still 18:00 local, now EST
    assert _move(db, tid=nov1["id"], assignee_user_id="trainer-1", reason="Groom off sick").status_code == 200
    edit = {**body, "title": "Evening meds HALF DOSE", "dtstart": "2026-10-31T23:00:00+00:00"}  # 19:00 EDT
    assert c.patch(f"/api/task-templates/{tpl['id']}", json=edit).status_code == 200
    day = _day_tasks(db, tpl["id"], nov1["scheduled_at"])
    assert len(day) == 1, day
    assert day[0]["scheduled_at"] == "2026-11-02T00:00:00+00:00"  # 19:00 EST on 1 Nov
    assert day[0]["assignee_user_id"] == "trainer-1" and day[0]["title"] == "Evening meds HALF DOSE"


def test_the_reassigned_event_keeps_when_its_reason_was_typed(on):
    """Owner transparency T4: a recovered move is emitted later, so the event carries the reason's own time."""
    db = _seeded_db()
    _task(db)["assignee_user_id"] = "trainer-1"
    assert _move(db, assignee_user_id="groom-1", reason="Trainer is at a show today").status_code == 200
    event = next(e for e in db.task_events.rows if e["event_type"] == "task.reassigned")
    record = db[ctr.COLLECTION].rows[0]
    assert record["reassigned_at"] and event["payload_snapshot"]["reassigned_at"] == record["reassigned_at"]


# --- the task board's switch (B22, lead's ruling C) ------------------------------------------------
# GET /tasks/today says whether the move is governed, so the board offers Reassign only then: off, the route
# moves a task with no reason, no staff check, no compare-and-set and no reassignment record (only the task's
# event log notes the move).

def _board(db, user=GROOM):
    r = _client(db, user).get("/api/tasks/today")
    assert r.status_code == 200, r.text[:300]
    return r.json()


def test_the_board_says_the_switch_is_off_when_it_is_off(monkeypatch):
    monkeypatch.delenv(ctr.ENV, raising=False)
    assert _board(_seeded_db())["care_reassignment_enabled"] is False
    for value in ("0", "false", "off", ""):
        monkeypatch.setenv(ctr.ENV, value)
        assert _board(_seeded_db())["care_reassignment_enabled"] is False, value


def test_the_board_says_the_switch_is_on_when_it_is_on(monkeypatch):
    for value in ("1", "true", "yes", "on", " TRUE "):
        monkeypatch.setenv(ctr.ENV, value)
        assert _board(_seeded_db(), MANAGER)["care_reassignment_enabled"] is True, value


def test_the_board_reads_the_switch_through_the_module_itself(monkeypatch):
    """No copy of the env parsing: the field is whatever care_task_reassignment.enabled() answers."""
    monkeypatch.delenv(ctr.ENV, raising=False)
    monkeypatch.setattr(ctr, "enabled", lambda env=None: True)
    assert _board(_seeded_db())["care_reassignment_enabled"] is True
    monkeypatch.setenv(ctr.ENV, "1")
    monkeypatch.setattr(ctr, "enabled", lambda env=None: False)
    assert _board(_seeded_db())["care_reassignment_enabled"] is False


def test_the_switch_field_is_only_a_boolean_beside_the_board(on):
    """The board answers exactly these keys, and the new field is a boolean (only the key set is compared)."""
    body = _board(_seeded_db())
    assert set(body) == {"anchor_date", "timezone", "local_date", "groups", "counts", "care_reassignment_enabled",
                         "manager_pulse_enabled",    # FF-29-R005: whether Today mounts the manager pulse
                         "earlier_days_not_shown"}   # G-062: older open tasks left out past the cap (0 here)
    assert body["earlier_days_not_shown"] == 0
    assert isinstance(body["care_reassignment_enabled"], bool)
