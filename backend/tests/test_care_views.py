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
         "completed_at": "2026-11-05T15:10:00+00:00", "voided": False},
        {"id": "c2", "tenant_id": "default", "barn_id": "barn-1", "task_id": "t-done", "outcome": "done",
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
    assert occ["t-done"]["outcome"] == "partial" and occ["t-done"]["status"] == "completed"
    for b in bodies:
        grouped = {oid for g in b["groups"] for oid in g["occurrence_ids"]}
        assert grouped == set(b["occurrence_ids"])  # every occurrence appears; none is invented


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
