"""The missed-care sweep and a closing record, and a sweep that stops part way (G-122).

The sweep (core.care_lifecycle.sweep_missed_care) records a miss for each task still owed once its window has closed
plus the grace, and tells barn management and the horse's trainer (C79). These tests pin what holds when its work is
interrupted:

* A closing record stored while its task's status is not yet written closes the task: the sweep records no miss and
  tells nobody. A part-given record or a voided one leaves the task owed, as before.
* A task no longer owed by the time the sweep claims it is left unstamped, as before: a turnout whose plan staff
  delete after the sweep has read it records no miss and tells nobody.
* The stamp on the task and its miss row are written together. A sweep that stops between them leaves the task owed,
  and the next sweep records its miss and tells everyone.
* A sweep that stops while telling leaves the miss owing its notices. A sweep at least ten minutes later tells each
  person not yet told, once, in a notice that keeps the first sweep's moment and its miss (the Manager pulse matches
  a notice to its misses by those). A sweep sooner than that leaves it to the sweep that recorded it, so two sweeps at
  once never both tell it. Once everyone is told, no later sweep tells anyone again. Telling never changes the miss
  row, which the acknowledge editor holds whole.
* A miss acknowledged before a later sweep takes it up owes nothing more: its notice would ask for an acknowledgement
  already given.
* A sweep that stops says so (the loop logs it and marks the job failed), as before.

Real app and MongoDB (a replica set: the stamp and the miss row are one transaction).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from motor.motor_asyncio import AsyncIOMotorCollection
from pymongo.errors import AutoReconnect

import task_engine
from core import care_lifecycle
from core.auth import create_token

BARN = "barn_g122"
USERS = {"mgr": "barn_manager", "adm": "admin", "tr": "trainer"}
TOLD = sorted(USERS)   # barn management and the horse's trainer
NOW = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)
AT = "2026-01-01T09:00:00+00:00"   # the window closed three hours before NOW, well past the grace


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": BARN, "status": "active"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role,
                             "barn_id": BARN, "email_verified": True, "account_status": "active",
                             "role_status": "active"})
    db.horses.insert_one({"id": "h1", "barn_id": BARN, "name": "Clover", "trainer_id": "tr"})
    return db


def _task(db, tid, status="scheduled", category="feed"):
    db.tasks.insert_one({"id": tid, "tenant_id": "default", "barn_id": BARN, "title": f"Feed {tid}",
                         "category": category, "status": status, "scheduled_at": AT, "window_start": AT,
                         "window_end": AT, "missed_at": None, "linked_horse_ids": ["h1"]})


def _sweep(client, minutes=0):
    from core.db import db as app_db

    async def go():
        return await care_lifecycle.sweep_missed_care(app_db, tenant_id="default",
                                                      now=NOW + timedelta(minutes=minutes))
    return client.portal.call(go)


def _misses(db, tid):
    return list(db.care_misses.find({"task_id": tid}, {"_id": 0}))


def _naming(db, uid, tid):
    """The person's missed-care notices that name this task."""
    return [n for n in db.notifications.find({"user_id": uid, "event_type": "care.missed"}, {"_id": 0})
            if f"Feed {tid}" in n["summary"]]


def _everyone_told_once(db, tid):
    [miss] = _misses(db, tid)
    for uid in TOLD:
        assert len(_naming(db, uid, tid)) == 1, uid
    return miss


def _failing_once(monkeypatch, collection, skip=0):
    """The store refuses one write to this collection (after `skip` that land), as a lost connection does."""
    original, seen = AsyncIOMotorCollection.insert_one, []

    async def insert_one(self, doc, *args, **kwargs):
        if self.name == collection:
            seen.append(True)
            if len(seen) == skip + 1:
                raise AutoReconnect("synthetic: the connection was lost")
        return await original(self, doc, *args, **kwargs)
    monkeypatch.setattr(AsyncIOMotorCollection, "insert_one", insert_one)
    return seen


def test_a_closing_record_stored_before_its_status_is_written_leaves_no_miss(client, db, monkeypatch):
    """The sweep runs while a record is being stored: the record is in, the task's status not yet written (it is
    written after the record's evidence, task_engine.TaskEngine.complete_task). The task is done: no miss, no notice."""
    _task(db, "t1")
    original, swept = task_engine.TaskEngine._record_task_evidence, []

    async def evidence_then_sweep(self, *args, **kwargs):
        result = await original(self, *args, **kwargs)
        swept.append(await care_lifecycle.sweep_missed_care(self.db, tenant_id="default", now=NOW))
        return result
    monkeypatch.setattr(task_engine.TaskEngine, "_record_task_evidence", evidence_then_sweep)
    headers = {"Authorization": f"Bearer {create_token('mgr', 'barn_manager', BARN)}"}
    done = client.post("/api/tasks/t1/complete", headers=headers,
                       json={"client_completion_id": "g122-done", "outcome": "done"})
    assert done.status_code == 200, done.text[:300]
    assert swept == [0]
    task = db.tasks.find_one({"id": "t1"})
    assert (task["status"], task.get("missed_at")) == ("completed", None)
    assert _misses(db, "t1") == []
    assert [_naming(db, uid, "t1") for uid in TOLD] == [[], [], []]


@pytest.mark.parametrize("record, status", [
    ({"progress_record": True, "outcome": "partial"}, "in_progress"),   # part given: the task stays open
    ({"voided": True, "outcome": "done"}, "due"),                       # voided: the task is set back
])
def test_a_part_given_or_voided_record_leaves_the_task_owed(client, db, record, status):
    """Passes on main too: neither record closes the task, so the sweep records its miss and tells everyone."""
    _task(db, "t1", status=status)
    db.task_completions.insert_one({"id": "c1", "task_id": "t1", "tenant_id": "default", "barn_id": BARN,
                                    "completed_at": AT, **record})
    assert _sweep(client) == 1
    _everyone_told_once(db, "t1")


def test_a_turnout_whose_plan_is_deleted_after_the_sweep_reads_it_is_left_unstamped(client, db, monkeypatch):
    """Passes on main too. Staff delete a turnout's plan after the sweep has read the turnout and before its claim
    writes. The delete cancels it and stamps the moment (task_engine's delete_template, written here as it writes them),
    and a cancelled turnout is never owed (care_lifecycle._owed). The claim checks that again as it writes, so it
    stamps nothing: no miss, no notice."""
    _task(db, "t1", category="turnout_out")
    original, deleted = AsyncIOMotorCollection.update_one, []

    async def update_one(self, query, *args, **kwargs):
        if self.name == "tasks" and query.get("id") == "t1" and "missed_at" in query and not deleted:
            deleted.append(True)   # the plan's delete lands now: after the sweep's read, before the claim's update
            stamp = (NOW + timedelta(seconds=1)).isoformat()
            cancel = {"status": "cancelled", care_lifecycle.PLAN_DELETED_FIELD: stamp, "updated_at": stamp}
            await original(self, {"id": "t1"}, {"$set": cancel})
        return await original(self, query, *args, **kwargs)
    monkeypatch.setattr(AsyncIOMotorCollection, "update_one", update_one)
    assert _sweep(client) == 0
    assert deleted == [True]
    task = db.tasks.find_one({"id": "t1"})
    assert (task["status"], task.get("missed_at")) == ("cancelled", None)
    assert _misses(db, "t1") == []
    assert [_naming(db, uid, "t1") for uid in TOLD] == [[], [], []]


def test_a_stop_between_the_stamp_and_the_miss_row_leaves_the_task_for_the_next_sweep(client, db, monkeypatch):
    _task(db, "t1")
    with monkeypatch.context() as once:
        refused = _failing_once(once, "care_misses")
        with pytest.raises(AutoReconnect):
            _sweep(client)
    assert refused, "the miss row's write was not reached"
    assert _sweep(client, minutes=15) == 1
    miss = _everyone_told_once(db, "t1")
    assert db.tasks.find_one({"id": "t1"})["missed_at"] == miss["missed_at"]


def test_a_stop_while_telling_tells_each_person_not_yet_told_once_later(client, db, monkeypatch):
    _task(db, "t1")
    with monkeypatch.context() as once:
        refused = _failing_once(once, "notifications", skip=1)   # the first person is told, the second is not
        with pytest.raises(AutoReconnect):
            _sweep(client)
    assert len(refused) >= 2, "the second notice was not reached"
    [miss] = _misses(db, "t1")
    untold = [uid for uid in TOLD if not _naming(db, uid, "t1")]
    assert untold and len(untold) < len(TOLD), untold   # someone was told, someone was not
    # Sooner than ten minutes on, the miss is the first sweep's to tell: a sweep now leaves it.
    _sweep(client, minutes=5)
    assert [_naming(db, uid, "t1") for uid in untold] == [[] for _ in untold]
    _sweep(client, minutes=15)
    _everyone_told_once(db, "t1")
    for uid in untold:
        [late] = _naming(db, uid, "t1")
        assert (late["occurred_at"], late["event_id"]) == (miss["missed_at"], miss["id"]), uid
    assert _misses(db, "t1") == [miss], "telling changed the miss row"
    # Everyone is told: no later sweep tells anyone again, and the miss owes nothing.
    _sweep(client, minutes=30)
    _everyone_told_once(db, "t1")
    assert db.care_miss_notices_owed.count_documents({}) == 0


def test_a_miss_acknowledged_before_a_later_sweep_takes_it_up_tells_nobody_more(client, db, monkeypatch):
    """Passes on main too, which never takes a miss up again: the later sweep leaves a miss acknowledged since."""
    _task(db, "t1")
    with monkeypatch.context() as once:
        _failing_once(once, "notifications", skip=1)
        with pytest.raises(AutoReconnect):
            _sweep(client)
    [miss] = _misses(db, "t1")
    untold = [uid for uid in TOLD if not _naming(db, uid, "t1")]
    assert untold, "everyone was told"
    headers = {"Authorization": f"Bearer {create_token('mgr', 'barn_manager', BARN)}"}
    acked = client.post(f"/api/care/missed/{miss['id']}/acknowledge", headers=headers,
                        json={"reason": "The evening groom was off sick", "action_taken": "Fed late and checked"})
    assert acked.status_code == 200, acked.text[:300]
    _sweep(client, minutes=15)
    assert [_naming(db, uid, "t1") for uid in untold] == [[] for _ in untold]
    assert db.care_miss_notices_owed.count_documents({}) == 0
