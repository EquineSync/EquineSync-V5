"""A feeding a changed or ended hay instruction took off the plan is no work (FF-08-R003/R004).

Changing an instruction cancels the feedings it replaces and keeps their rows, since a row holds its time's one slot and
is reopened if the time comes back. So no list of the day's work offers one, no count reads it as work done or to do,
and one that is recorded all the same, from a page read before the change, keeps its record. Nor is a feeding or a dose
cancelled for any other reason in the dashboard's count or on the old barn board (G-093); the turnout page shows a
cancelled move on purpose.
Real app, normal JWTs, real MongoDB; the clock is pinned as in test_pulse_today_barn_day_ff01_r003.py.
"""
from __future__ import annotations

import pytest

from core import care_task_outcomes as outcomes
from core.care_hay_change import CANCEL_REASON, END_REASON
from tests.test_pulse_today_barn_day_ff01_r003 import (  # noqa: F401  (clock is a fixture)
    CENTRAL, _moment, _on_the_barns_clock, _task, _today, _work, _world, clock)


@pytest.fixture
def evening(isolated_app_database, clock):  # noqa: F811
    """7 PM at the barn: this morning's feeding done, tonight's to come, and one of each kind of cancelled task."""
    db, now = isolated_app_database, clock(_moment("evening"))
    headers = _world(db)

    def at(hour):
        return _on_the_barns_clock(now, CENTRAL, 0, hour)

    _task(db, "fed", at(7), "completed")
    _task(db, "tonight", at(21))
    for tid, reason in (("replaced", CANCEL_REASON), ("ended", END_REASON), ("double", "merged_duplicate"), ("dropped", None)):
        _task(db, tid, at(20), "cancelled")
        if reason:
            db.tasks.update_one({"id": tid}, {"$set": {"cancel_reason": reason}})
    _task(db, "move", at(20), "cancelled", category="turnout_out")
    _task(db, "dose", at(20), category="medication")
    _task(db, "no-dose", at(20), "cancelled", category="medication")
    return db, headers


def _listed(client, headers, **params):
    response = client.get("/api/tasks", headers=headers, params=params)
    assert response.status_code == 200, response.text[:300]
    return sorted(t["id"] for t in response.json()["items"])


def corrected(client, db, task_id, completion_id, outcome, n=0):
    """One correction, on the app's own connection. Its route is mounted only by a server started with the switch on."""
    from core.db import db as app_db
    from task_engine import TaskEngine
    user = db.users.find_one({"role": "barn_manager"}, {"_id": 0})
    body = outcomes.CorrectionIn(client_correction_id=f"fix-number-{n}", completion_id=completion_id, outcome=outcome,
                                 reason="Asked the groom")

    async def run():
        return await outcomes.correct(app_db, TaskEngine(app_db), user=user, barn_id=user["barn_id"], task_id=task_id,
                                      body=body, is_lead=True)
    return client.portal.call(run)


def test_no_list_of_the_day_offers_it(client, evening):
    _, headers = evening
    assert sorted(t["id"] for t in _today(client, headers)[1]) == ["dose", "fed", "tonight"]
    assert _listed(client, headers, category="feed") == ["fed", "tonight"]
    assert _listed(client, headers, category="turnout_out") == ["move"]   # the turnout page's cancelled moves
    assert _listed(client, headers, open_only=True) == ["dose", "tonight"]


def test_asked_for_by_its_status_or_its_id_it_is_still_found(client, evening):
    _, headers = evening
    assert _listed(client, headers, status="cancelled") == ["double", "dropped", "ended", "move", "no-dose", "replaced"]
    assert _listed(client, headers, task_id="replaced") == ["replaced"]


def test_no_count_reads_it_as_work(client, evening):
    db, headers = evening
    _, done, total = _work(client, headers)
    db.tasks.delete_many({"id": {"$in": ["replaced", "ended"]}})
    assert (done, total) == _work(client, headers)[1:]   # the same with their rows gone


def test_the_dashboard_counts_and_the_old_board_lists_no_cancelled_feeding_or_dose(client, evening, monkeypatch):
    from routes import dashboard
    import task_engine
    db, headers = evening
    monkeypatch.setattr(dashboard, "_now_utc", lambda: task_engine.now_utc())
    tile = client.get("/api/dashboard/summary", headers=headers)
    assert tile.status_code == 200, tile.text[:300]
    assert tile.json()["feed_today_total"] == len(_listed(client, headers, category="feed")) == 2
    assert (tile.json()["feed_pending"], tile.json()["meds_due"]) == (1, 1)
    board = client.get("/api/dashboard/barn-board", headers=headers)   # by the UTC day, which holds this evening's
    assert board.status_code == 200, board.text[:300]
    assert [t["id"] for t in board.json()["feed"]] == ["tonight"]
    assert [t["id"] for t in board.json()["medications"]] == ["dose"]


@pytest.mark.parametrize("outcomes", [["done"], ["partial", "done"], ["partial"]], ids="+".join)
def test_one_recorded_all_the_same_keeps_its_record_and_withdrawn_it_is_off_the_plan_again(client, evening, outcomes):
    """Someone fed the horse from a page read before the change: that is what happened, so it is kept and shown."""
    db, headers = evening
    for n, outcome in enumerate(outcomes):
        made = client.post("/api/tasks/replaced/complete", headers=headers,
                           json={"client_completion_id": f"off-plan-{n}", "outcome": outcome, "notes": "half a flake left"})
        assert made.status_code == 200, made.text[:300]
    assert "replaced" in _listed(client, headers, category="feed")
    gone = client.post("/api/tasks/replaced/void", headers=headers, json={"reason": "wrong horse"})
    assert gone.status_code == 200, gone.text[:300]
    assert db.tasks.find_one({"id": "replaced"})["status"] == "cancelled"
    assert "replaced" not in _listed(client, headers, category="feed")


def test_a_task_cancelled_for_another_reason_is_voided_as_before(client, evening):
    db, headers = evening
    made = client.post("/api/tasks/double/complete", headers=headers, json={"client_completion_id": "off-plan-1", "outcome": "done"})
    assert made.status_code == 200, made.text[:300]
    assert client.post("/api/tasks/double/void", headers=headers, json={"reason": "wrong horse"}).status_code == 200
    assert db.tasks.find_one({"id": "double"})["status"] != "cancelled"


def test_a_partial_record_or_a_correction_to_one_never_puts_it_back_as_work(client, evening, monkeypatch):
    """With honest outcomes on, a partial leaves a feeding open. One off the plan keeps the record and stays off it."""
    db, headers = evening
    monkeypatch.setenv(outcomes.ENV, "true")

    def status(task_id):
        return db.tasks.find_one({"id": task_id})["status"]

    def recorded(task_id, outcome):
        made = client.post(f"/api/tasks/{task_id}/complete", headers=headers, json={
            "client_completion_id": f"off-plan-{task_id}", "outcome": outcome, "notes": "half a flake left"})
        assert made.status_code == 200, made.text[:300]
        return made.json()["completion"]["id"]
    recorded("replaced", "partial")
    assert status("replaced") == "cancelled" and db.task_completions.count_documents({"task_id": "replaced"}) == 1
    for task_id, now in (("ended", "cancelled"), ("tonight", outcomes.OPEN_STATUS)):
        corrected(client, db, task_id, recorded(task_id, "done"), "partial")
        assert status(task_id) == now, task_id
    assert _listed(client, headers, category="feed") == ["fed", "tonight"]
