"""W1 legacy holds at the route boundary (review follow-up, 25 Oct 2026).

A feed task template carrying ``care_instruction_binding_id`` belongs to a
versioned care instruction. Every legacy writer refuses it with a clean 409
before writing anything; the Feed tab still opens and shows the meal as held
without restating a ration the instruction froze; every unmarked meal behaves
exactly as before. No such record can exist until W1 is activated, so these
tests seed one directly.
"""
from __future__ import annotations

import copy
import sys
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from routes.onboarding import build_router as build_onboarding_router  # noqa: E402
from tests.test_community_help import _matches  # noqa: E402
from tests.test_horse_feed_f35_6 import BARN, MANAGER, _client, _db, _no_audit  # noqa: E402

MARKED = {"id": "w1_template_x", "tenant_id": "default", "barn_id": BARN, "category": "feed",
          "title": "Hay care", "linked_horse_ids": ["horse-1"], "feed_horse_id": "horse-1",
          "feed_template_id": "meal-am", "active": True, "care_instruction_binding_id": "w1_binding_x"}


def _marked_db():
    db = _db()
    db.seed("task_templates", [dict(MARKED)])
    meals = db.feed_templates

    async def delete_one(query):
        # The shared fake has no delete; the wizard's meal delete needs one.
        for row in list(meals.rows):
            if _matches(row, query):
                meals.rows.remove(row)
                return
    meals.delete_one = delete_one
    return db


def _snapshot(db):
    return {name: copy.deepcopy(db[name].rows) for name in ("feed_templates", "task_templates", "tasks")}


def _onboarding_client(db) -> TestClient:
    async def get_current_user():
        return dict(MANAGER)
    app = FastAPI()
    app.include_router(build_onboarding_router(
        db=db, get_current_user=get_current_user, require_setup_role=lambda user: None, roles=[],
        list_collection=None, clean=lambda doc: doc, new_id=lambda: "new-id"), prefix="/api")
    return TestClient(app)


def test_feed_tab_opens_and_shows_only_the_marked_meal_as_held(monkeypatch):
    _no_audit(monkeypatch)
    r = _client(MANAGER, _marked_db()).get("/api/horses/horse-1/feed")
    assert r.status_code == 200, r.text
    am, pm = r.json()["meals"]
    assert am == {"feed_template_id": "meal-am", "meal": "morning", "time": "07:00", "ration": None,
                  "instructions": None, "on_schedule": True, "task_template_id": "w1_template_x",
                  "care_assignment_held": True}
    # The unmarked meal is byte-for-byte the legacy projection.
    assert pm == {"feed_template_id": "meal-pm", "meal": "evening", "time": "17:00",
                  "ration": "2 lb alfalfa, 0.5 lb oats", "instructions": None,
                  "on_schedule": False, "task_template_id": None}


def test_switching_a_marked_meal_is_a_clean_409_with_no_writes(monkeypatch):
    _no_audit(monkeypatch)
    db = _marked_db()
    before = _snapshot(db)
    client = _client(MANAGER, db)
    for on in (True, False):
        r = client.put("/api/horses/horse-1/feed/meal-am", json={"on": on})
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["code"] == "care_assignment_held"
    assert _snapshot(db) == before


def test_an_unmarked_meal_for_the_same_horse_still_switches(monkeypatch):
    _no_audit(monkeypatch)
    db = _marked_db()
    r = _client(MANAGER, db).put("/api/horses/horse-1/feed/meal-pm", json={"on": True})
    assert r.status_code == 200, r.text
    assert r.json()["changed"] is True
    assert next(t for t in db.task_templates.rows if t["id"] == "w1_template_x") == MARKED


def test_deleting_a_meal_a_care_instruction_uses_holds_before_the_meal_is_deleted(monkeypatch):
    _no_audit(monkeypatch)
    db = _marked_db()
    before = _snapshot(db)
    client = _onboarding_client(db)
    r = client.delete("/api/feed-templates/meal-am")
    assert r.status_code == 409, r.text
    assert r.json()["detail"]["code"] == "care_assignment_held"
    assert _snapshot(db) == before
    # A retry holds the same way; it never strands the instruction on a deleted meal.
    assert client.delete("/api/feed-templates/meal-am").status_code == 409
    assert any(m["id"] == "meal-am" for m in db.feed_templates.rows)


def test_deleting_an_unmarked_meal_is_unchanged(monkeypatch):
    _no_audit(monkeypatch)
    db = _marked_db()
    r = _onboarding_client(db).delete("/api/feed-templates/meal-pm")
    assert r.status_code == 200, r.text
    assert r.json() == {"ok": True, "retired_task_templates": 0}
    assert [m["id"] for m in db.feed_templates.rows] == ["meal-am"]
    assert next(t for t in db.task_templates.rows if t["id"] == "w1_template_x") == MARKED
