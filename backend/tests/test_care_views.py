"""One day's care work in three views (FF-09-R001, FF-21-R010), behind
CARE_VIEWS_ENABLED. Fake DB, no network, no Mongo.
"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import care_views as cv
from routes.care_views import build_router

from .test_community_help import GROOM, MANAGER, OWNER, _seeded_db, _task, _user

DAY = "2026-11-05"  # America/New_York: 15:00Z is 10:00 local
AT = "2026-11-05T15:00:00+00:00"


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv(cv.ENV, "1")


def _client(db, user):
    async def current():
        return dict(user)
    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=current), prefix="/api")
    return TestClient(app)


def _db():
    db = _seeded_db()
    db.tasks.rows = []
    db.seed("tasks", [
        {**_task("t-feed", "feed", ["horse-1", "horse-2"]), "scheduled_at": AT, "assignee_user_id": "groom-1"},
        {**_task("t-turn", "turnout_out", ["horse-3"]), "scheduled_at": AT, "assignee_role": "groom"},
        {**_task("t-done", "stall_clean", ["horse-1"], status="completed"), "scheduled_at": AT},
        {**_task("t-plain", "custom", []), "scheduled_at": AT},
        {**_task("t-ghost", "custom", ["horse-4"]), "scheduled_at": AT},
        {**_task("t-other-day", "feed", ["horse-1"]), "scheduled_at": "2026-11-07T15:00:00+00:00"},
        {**_task("t-other-barn", "feed", ["horse-1"]), "scheduled_at": AT, "barn_id": "barn-2"},
    ])
    db.seed("task_completions", [
        {"id": "c1", "tenant_id": "default", "barn_id": "barn-1", "task_id": "t-done", "outcome": "partial",
         "completed_at": "2026-11-05T15:10:00+00:00", "server_received_at": "2026-11-05T15:10:01+00:00",
         "voided": False, "progress_record": True},
        {"id": "c3", "tenant_id": "default", "barn_id": "barn-1", "task_id": "t-done", "outcome": "done",
         "completed_at": "2026-11-05T14:00:00+00:00", "server_received_at": "2026-11-05T16:00:00+00:00",
         "voided": False},  # an offline "done", stamped earlier, synced later: it closed the task
        {"id": "c2", "tenant_id": "default", "barn_id": "barn-1", "task_id": "t-done", "outcome": "skipped",
         "completed_at": "2026-11-05T15:20:00+00:00", "voided": True},  # voided: does not stand
    ])
    db.seed("horses", [{"id": "horse-4", "barn_id": "barn-1", "name": "Ghost"}])  # no stall, no turnout
    db.seed("stall_assignments", [{"id": "s1", "barn_id": "barn-1", "data": {"horse_name": "Comet", "stall_id": "A4"}}])
    db.seed("pasture_schedules", [
        {"id": "p1", "barn_id": "barn-1", "data": {"pasture": "North field", "horse_names": "Duke", "status": "active"}},
        {"id": "p2", "barn_id": "barn-1", "data": {"pasture": "South field", "horse_names": "Comet, Bella",
                                                   "status": "planned"}},
    ])
    return db


def _get(db, view, user=MANAGER):
    r = _client(db, user).get("/api/care/views", params={"view": view, "date": DAY})
    assert r.status_code == 200, r.text
    return r.json()


def _groups(body):
    return {g["label"]: g["occurrence_ids"] for g in body["groups"]}


def test_every_view_names_the_same_occurrences_with_the_same_outcomes(on):
    db = _db()
    bodies = [_get(db, v) for v in cv.VIEWS]
    ids = {tuple(b["occurrence_ids"]) for b in bodies}
    assert ids == {("t-done", "t-feed", "t-ghost", "t-plain", "t-turn")}  # this barn, this day only
    assert len({str(sorted(b["occurrences"].items())) for b in bodies}) == 1
    occ = bodies[0]["occurrences"]
    assert occ["t-done"]["outcome"] == "done" and occ["t-done"]["status"] == "completed"  # the closing completion
    for b in bodies:
        grouped = {oid for g in b["groups"] for oid in g["occurrence_ids"]}
        assert grouped == set(b["occurrence_ids"])  # every occurrence appears; none is invented


def test_a_feeding_a_changed_hay_instruction_took_off_the_plan_is_in_no_view(on):
    """Cancelled for any other reason it is listed as before, and recorded all the same it is work that was done."""
    from core.care_hay_change import CANCEL_REASON
    db = _db()
    db.seed("tasks", [{**_task(tid, "feed", ["horse-1"], status=status), "scheduled_at": AT, **why} for tid, status, why in (
        ("t-off", "cancelled", {"cancel_reason": CANCEL_REASON}), ("t-double", "cancelled", {"cancel_reason": "merged_duplicate"}),
        ("t-fed-anyway", "completed", {"cancel_reason": CANCEL_REASON}))])
    for view in cv.VIEWS:
        listed = {oid for group in _get(db, view)["groups"] for oid in group["occurrence_ids"]}
        assert "t-off" not in listed and {"t-double", "t-fed-anyway", "t-feed"} <= listed, view


def test_by_horse_lists_a_shared_task_under_each_of_its_horses(on):
    g = _groups(_get(_db(), "horse"))
    assert g["Comet"] == ["t-feed", "t-done"] and g["Bella"] == ["t-feed"] and g["Duke"] == ["t-turn"]
    assert g[cv.NO_HORSE] == ["t-plain"] and g["Ghost"] == ["t-ghost"]


def test_by_location_uses_where_the_horse_is_and_never_makes_up_a_stall(on):
    body = _get(_db(), "location")
    g = _groups(body)
    assert g["A4"] == ["t-feed", "t-done"]  # Comet's stall; the planned South field turnout is only a plan
    assert g["North field"] == ["t-turn"]  # Duke lives out: an active turnout is where he is
    assert set(g[cv.NO_LOCATION]) == {"t-feed", "t-plain", "t-ghost"}  # Bella: only a plan; Ghost: nothing recorded
    a4 = next(x for x in body["groups"] if x["label"] == "A4")
    assert a4["planned_for_horse"]["horse-1"]["pasture"] == "South field"
    unknown = next(x for x in body["groups"] if x["label"] == cv.NO_LOCATION)
    assert unknown["kind"] == "unknown" and unknown["planned_for_horse"]["horse-2"]["status"] == "planned"


def test_by_assignee_groups_people_roles_and_unassigned(on):
    g = _groups(_get(_db(), "assignee"))
    assert g["Groom 1"] == ["t-feed"] and g["Any groom"] == ["t-turn"]
    assert g[cv.UNASSIGNED] == ["t-done", "t-plain", "t-ghost"]


def test_staff_only_and_bad_input(on):
    db = _db()
    assert _client(db, OWNER).get("/api/care/views", params={"date": DAY}).status_code == 403
    assert _client(db, MANAGER).get("/api/care/views", params={"view": "pasture", "date": DAY}).status_code == 422
    assert _client(db, MANAGER).get("/api/care/views", params={"view": "horse", "date": "05/11/2026"}).status_code == 422


def test_another_barns_staff_see_only_their_own_barn(on):
    db = _db()
    other = _user("manager-b2", "barn_manager", barn_id="barn-2")
    body = _get(db, "horse", other)
    assert body["occurrence_ids"] == ["t-other-barn"]
    assert _groups(body) == {cv.NO_HORSE: ["t-other-barn"]}  # barn-1's horse is not named to barn-2


def test_the_last_view_is_remembered_per_person_and_grants_nothing(on):
    db = _db()
    c = _client(db, GROOM)
    assert c.get("/api/care/views", params={"date": DAY}).json()["view"] == "horse"  # the default
    assert c.put("/api/care/views/preference", json={"view": "location"}).json() == {"view": "location"}
    assert c.get("/api/care/views", params={"date": DAY}).json()["view"] == "location"
    assert _client(db, MANAGER).get("/api/care/views", params={"date": DAY}).json()["view"] == "horse"
    assert c.put("/api/care/views/preference", json={"view": "everything"}).status_code == 422
    assert _client(db, OWNER).put("/api/care/views/preference", json={"view": "horse"}).status_code == 403
    assert db.written <= {cv.PREFERENCES}  # reading writes nothing; the preference is the only write



def _loc(db, user=MANAGER, date=DAY):
    r = _client(db, user).get("/api/care/views", params={"view": "location", "date": date})
    assert r.status_code == 200, r.text
    return r.json()


def test_a_shared_name_is_never_given_another_horses_stall(on):
    db = _db()
    db.seed("horses", [{"id": "horse-5", "barn_id": "barn-1", "name": "Comet", "barn_name": "Junior"}])
    db.seed("tasks", [{**_task("t-junior", "custom", ["horse-5"]), "scheduled_at": AT}])
    body = _loc(db)
    g = _groups(body)
    assert "t-junior" in g[cv.NO_LOCATION] and "t-junior" not in g.get("A4", [])
    assert "t-feed" not in g.get("A4", [])  # Comet is now ambiguous too: neither horse takes the shared stall
    unknown = next(x for x in body["groups"] if x["label"] == cv.NO_LOCATION)
    assert {"horse-1", "horse-5"} <= set(unknown["ambiguous_name_horse_ids"])


def test_an_active_turnout_under_a_nickname_wins_over_a_stall_under_the_name(on):
    db = _db()
    db.seed("horses", [{"id": "horse-6", "barn_id": "barn-1", "name": "Thunder", "barn_name": "T"}])
    db.seed("tasks", [{**_task("t-thunder", "custom", ["horse-6"]), "scheduled_at": AT}])
    db.seed("stall_assignments", [{"id": "s6", "barn_id": "barn-1", "data": {"horse_name": "Thunder", "stall_id": "A1"}}])
    db.seed("pasture_schedules", [{"id": "p6", "barn_id": "barn-1",
                                   "data": {"pasture": "East field", "horse_names": "T", "status": "active"}}])
    g = _groups(_loc(db))
    assert g["East field"] == ["t-thunder"] and "t-thunder" not in g.get("A1", [])


def test_a_stall_not_occupied_is_stale_not_a_place(on):
    db = _db()
    db.stall_assignments.rows[0]["data"]["status"] = "maintenance"
    body = _loc(db)
    g = _groups(body)
    assert "A4" not in g and "t-done" in g[cv.NO_LOCATION]
    unknown = next(x for x in body["groups"] if x["label"] == cv.NO_LOCATION)
    assert unknown["stale_for_horse"]["horse-1"]["status"] == "maintenance"


def test_an_active_turnout_past_its_end_time_today_is_stale(on, clock):
    db = _db()
    db.seed("tasks", [{**_task("t-now", "custom", ["horse-3"]), "scheduled_at": "2026-11-05T19:00:00+00:00"}])
    db.pasture_schedules.rows[0]["data"].update(start_time="08:00", end_time="12:00")  # ended at noon
    db.pasture_schedules.rows[0]["updated_at"] = CLOCK
    body = _loc(db)
    g = _groups(body)
    assert "North field" not in g and "t-now" in g[cv.NO_LOCATION]


def test_another_days_locations_say_they_are_todays_board(on, clock):
    assert _loc(_db())["location_basis"] == "current board"  # the clock is on DAY
    assert _loc(_db(), date="2026-11-09")["location_basis"] == "current board, not this day's"


def test_stalls_with_one_number_in_two_areas_stay_apart(on):
    db = _db()
    db.stall_assignments.rows[0]["data"].update(stall_id="1", barn_area="Main")
    db.seed("stall_assignments", [{"id": "s2", "barn_id": "barn-1",
                                   "data": {"horse_name": "Bella", "stall_id": "1", "barn_area": "Annex"}}])
    g = _groups(_loc(db))
    assert g["Main · 1"] == ["t-feed", "t-done"] and g["Annex · 1"] == ["t-feed"]


def test_a_removed_custodian_or_archived_horse_is_not_named(on):
    db = _db()
    next(h for h in db.horses.rows if h["id"] == "horse-3")["removed_custodian_user_ids"] = ["manager-1"]
    db.seed("tasks", [{**_task("t-duke-brush", "custom", ["horse-3"]), "scheduled_at": AT}])
    next(h for h in db.horses.rows if h["id"] == "horse-2")["archived_at"] = "2026-10-01T00:00:00+00:00"
    body = _get(db, "horse")
    g = _groups(body)
    assert "Duke" not in g and "Bella" not in g
    assert "t-turn" not in body["occurrence_ids"]  # the board's own turnout filter: no turnout for a fenced horse
    assert "t-duke-brush" in g[cv.NO_HORSE]  # the task stays on the board, as on /api/tasks; the horse is not named



CLOCK = "2026-11-05T20:00:00+00:00"  # 15:00 in New York on DAY


@pytest.fixture
def clock(monkeypatch):
    from datetime import datetime
    monkeypatch.setattr(cv, "_now", lambda: datetime.fromisoformat(CLOCK))


def _thunder(db, stall_rows, turnout, set_on=CLOCK):
    db.seed("horses", [{"id": "horse-6", "barn_id": "barn-1", "name": "Thunder"}])
    db.seed("tasks", [{**_task("t-thunder", "custom", ["horse-6"]), "scheduled_at": AT}])
    db.seed("stall_assignments", [{"id": f"st{i}", "barn_id": "barn-1", "data": {"horse_name": "Thunder", **r}}
                                  for i, r in enumerate(stall_rows)])
    if turnout:
        db.seed("pasture_schedules", [{"id": "p-th", "barn_id": "barn-1", "updated_at": set_on,
                                       "data": {"horse_names": "Thunder", "status": "active", **turnout}}])


def test_a_stale_turnout_leaves_the_horse_in_its_stall(on, clock):
    db = _db()
    _thunder(db, [{"stall_id": "A1"}], {"pasture": "North", "start_time": "08:00", "end_time": "12:00"})
    body = _loc(db)
    g = _groups(body)
    assert g["A1"] == ["t-thunder"]
    a1 = next(x for x in body["groups"] if x["label"] == "A1")
    assert a1["stale_for_horse"]["horse-6"]["pasture"] == "North"


def test_a_turnout_running_now_is_where_the_horse_is(on, clock):
    db = _db()
    _thunder(db, [{"stall_id": "A1"}], {"pasture": "North", "start_time": "13:00", "end_time": "17:00"})
    assert _groups(_loc(db))["North"] == ["t-thunder"]


def test_an_overnight_turnout_set_last_evening_runs_until_its_end(on, monkeypatch):
    from datetime import datetime
    monkeypatch.setattr(cv, "_now", lambda: datetime.fromisoformat("2026-11-06T10:30:00+00:00"))  # 05:30 local
    db = _db()
    _thunder(db, [{"stall_id": "A1"}], {"pasture": "Night field", "start_time": "18:00", "end_time": "06:00"},
             set_on="2026-11-05T23:00:00+00:00")  # 18:00 local the evening before
    assert _groups(_loc(db))["Night field"] == ["t-thunder"]
    monkeypatch.setattr(cv, "_now", lambda: datetime.fromisoformat("2026-11-06T12:30:00+00:00"))  # 07:30 local
    assert _groups(_loc(db))["A1"] == ["t-thunder"]


def test_a_daytime_turnout_left_active_from_yesterday_is_over(on, monkeypatch):
    from datetime import datetime
    monkeypatch.setattr(cv, "_now", lambda: datetime.fromisoformat("2026-11-06T12:00:00+00:00"))  # 07:00 local
    db = _db()
    _thunder(db, [{"stall_id": "A1"}], {"pasture": "North", "start_time": "08:00", "end_time": "12:00"},
             set_on="2026-11-05T13:00:00+00:00")  # set yesterday morning
    body = _loc(db)
    assert _groups(body)["A1"] == ["t-thunder"]
    assert next(x for x in body["groups"] if x["label"] == "A1")["stale_for_horse"]["horse-6"]["pasture"] == "North"


def test_an_occupied_stall_wins_over_another_unoccupied_row(on, clock):
    db = _db()
    _thunder(db, [{"stall_id": "B9", "status": "maintenance"}, {"stall_id": "A1", "status": "occupied"}], None)
    assert _groups(_loc(db))["A1"] == ["t-thunder"]
    db2 = _db()
    _thunder(db2, [{"stall_id": "A1", "status": "occupied"}, {"stall_id": "B9", "status": "maintenance"}], None)
    assert _groups(_loc(db2))["A1"] == ["t-thunder"]  # whatever order the rows are read in


def test_the_same_board_gives_the_same_places_whatever_day_is_viewed(on, clock):
    db = _db()
    _thunder(db, [{"stall_id": "A1"}], {"pasture": "North", "start_time": "08:00", "end_time": "12:00"})
    db.seed("tasks", [{**_task("t-thunder-later", "custom", ["horse-6"]), "scheduled_at": "2026-11-09T15:00:00+00:00"}])
    assert _groups(_loc(db))["A1"] == ["t-thunder"]
    assert _groups(_loc(db, date="2026-11-09"))["A1"] == ["t-thunder-later"]



def test_the_preference_read_says_the_views_are_on_and_reads_no_day(on):
    """FF-09-R009: the Care link shows only where this answers; it reads the reader's own last view, nothing else."""
    db = _seeded_db()
    c = _client(db, GROOM)
    assert c.get("/api/care/views/preference").json() == {"view": None}
    c.put("/api/care/views/preference", json={"view": "assignee"})
    assert c.get("/api/care/views/preference").json() == {"view": "assignee"}
    assert _client(db, OWNER).get("/api/care/views/preference").status_code == 403
