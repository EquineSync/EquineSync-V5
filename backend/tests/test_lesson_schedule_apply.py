"""FF-38-R007 (AI package T4): the lesson's own trainer applies a held schedule proposal.

Actual operations router (the scheduling route's own write), synthetic DB; behind
AI_FEATURES=assistant_lesson_schedule.
"""
from copy import deepcopy

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from types import SimpleNamespace

from routes.operations import build_router
import test_ai_care_checklists as care_tests


class Collection(care_tests.Collection):
    """The shared fake, with update_one matching like find_one (the move's compare-and-set
    guard uses $exists and $or)."""
    async def update_one(self, query, update, upsert=False, **kwargs):
        for row in self.rows:
            if care_tests.matches(row, query):
                row.update(update.get("$set", {}))
                for key in update.get("$unset", {}):
                    row.pop(key, None)
                return SimpleNamespace(matched_count=1, modified_count=1)
        return SimpleNamespace(matched_count=0, modified_count=0)


class DB(care_tests.DB):
    def __getitem__(self, name):
        if name not in self:
            self[name] = Collection()
        return dict.__getitem__(self, name)

ROOT = "/api/lesson-change-proposals"


def setup(role="trainer", *, minor=False, trainer_id="trainer"):
    db = DB()
    actor = {"id": "trainer", "barn_id": "barn", "role": role, "email_verified": True}
    db.users.rows = [deepcopy(actor)]
    db.barns.rows = [{"id": "barn", "status": "active", "timezone": "UTC"}]
    db.lessons.rows = [{"id": "lesson", "barn_id": "barn", "trainer_id": trainer_id, "rider_id": "rider", "horse_id": "horse",
                        "start_time": "2026-11-02T10:00:00+00:00", "duration_min": 30, "status": "scheduled", "updated_at": "v1"}]
    db.riders.rows = [{"id": "rider", "barn_id": "barn", "full_name": "Synthetic rider",
                       **({"birthdate": "2014-01-01", "minor_status": "under_13"} if minor else
                          {"birthdate": "1990-01-01", "minor_status": "adult"})}]
    db.ai_draft_sources.rows = [{"id": "source", "user_id": "trainer", "barn_id": "barn", "source_type": "lesson_schedule",
                                 "sha256": "a" * 64, "status": "uploaded"}]
    db.ai_draft_jobs.rows = [{"id": "job", "user_id": "trainer", "barn_id": "barn", "source_type": "lesson_schedule", "source_id": "source",
                              "source_sha256": "a" * 64, "status": "draft_ready",
                              "draft_result": {"draft_schedule_candidates": [{"date": "2026-11-02", "start_time": "11:15", "duration": 45}]}}]

    async def current():
        return deepcopy(actor)

    async def lists(*args, **kwargs):
        return []
    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=current, list_collection=lists, clean=lambda x: x,
                                    new_id=lambda: "event-id"), prefix="/api")
    return db, actor, TestClient(app)


SELECTION = {"job_id": "job", "lesson_id": "lesson", "candidate_index": 0, "proposed_date": "2026-11-02",
             "proposed_time": "11:15", "duration_min": 45, "arena_name": "Indoor", "reason": "Rider asked for later."}


def held(client):
    view = client.post(ROOT + "/context", json=SELECTION).json()
    made = client.post(ROOT + "/confirm", json={**SELECTION, "request_id": "request-one", "confirm_review": True,
                                                "expected_output_version": view["output_version"], "context_version": view["context_version"]})
    assert made.status_code == 201 and made.json()["state"] == "held_for_agreement", made.text
    return made.json()["id"]


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("AI_FEATURES", "assistant_lesson_schedule")


def test_switch_off_hides_apply(monkeypatch):
    _, _, client = setup()
    pid = held(client)
    assert client.get(f"{ROOT}/{pid}/apply").status_code == 404
    assert client.post(f"{ROOT}/{pid}/apply", json={"context_version": "0" * 64, "confirm_apply": True}).status_code == 404


def test_the_trainer_applies_once_through_the_scheduling_write_and_it_is_recorded_as_ai_proposed(on):
    db, _, client = setup()
    pid = held(client)
    view = client.get(f"{ROOT}/{pid}/apply").json()
    assert view["can_apply"] is True and view["blockers"] == [] and view["arena_booking_moved"] is False
    applied = client.post(f"{ROOT}/{pid}/apply", json={"context_version": view["context_version"], "confirm_apply": True})
    assert applied.status_code == 200, applied.text
    body = applied.json()
    assert body["lesson"]["start_time"] == "2026-11-02T11:15:00+00:00" and body["lesson"]["duration_min"] == 45
    assert body["proposal"]["state"] == "applied" and body["messages_sent"] is False
    lesson = db.lessons.rows[0]
    entry = lesson["reschedule_history"][-1]
    assert entry["from"] == "2026-11-02T10:00:00+00:00" and entry["provenance"]["basis"] == "ai_proposed_trainer_applied"
    assert entry["provenance"]["proposal_id"] == pid
    event = db.lesson_training_events.rows[-1]
    assert event["event_type"] == "lesson.rescheduled" and event["metadata"]["provenance"]["basis"] == "ai_proposed_trainer_applied"
    again = client.post(f"{ROOT}/{pid}/apply", json={"context_version": view["context_version"], "confirm_apply": True})
    assert again.status_code == 200 and again.json()["replayed"] is True
    assert len(db.lessons.rows[0]["reschedule_history"]) == 1  # moved exactly once


def test_a_guardian_rule_blocks_the_move_with_no_override(on):
    db, _, client = setup(minor=True)
    pid = held(client)
    before = deepcopy(db.lessons.rows)
    view = client.get(f"{ROOT}/{pid}/apply").json()
    assert view["can_apply"] is False and "guardian_agreement_required" in view["blockers"]
    refused = client.post(f"{ROOT}/{pid}/apply", json={"context_version": view["context_version"], "confirm_apply": True})
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "schedule_conflict_review_required"
    assert db.lessons.rows == before
    assert client.get(f"{ROOT}/receipts/request-one").json()["state"] == "held_for_agreement"


def test_an_arena_conflict_blocks_the_move(on):
    db, _, client = setup()
    db.arena_schedule_blocks.rows = [{"id": "block", "barn_id": "barn", "data": {"date": "2026-11-02", "arena_name": "Indoor",
                                      "start_time": "11:00", "end_time": "12:00", "status": "approved", "title": "Other"}}]
    pid = held(client)
    before = deepcopy(db.lessons.rows)
    view = client.get(f"{ROOT}/{pid}/apply").json()
    refused = client.post(f"{ROOT}/{pid}/apply", json={"context_version": view["context_version"], "confirm_apply": True})
    assert refused.status_code == 409 and "arena_agreement_required" in refused.json()["detail"]["blockers"]
    assert db.lessons.rows == before


def test_one_confirmation_against_the_current_context_is_required(on):
    db, _, client = setup()
    pid = held(client)
    before = deepcopy(db.lessons.rows)
    view = client.get(f"{ROOT}/{pid}/apply").json()
    assert client.post(f"{ROOT}/{pid}/apply", json={"context_version": view["context_version"], "confirm_apply": False}).status_code == 422
    db.lessons.rows[0]["updated_at"] = "v2"  # the lesson changed after the trainer looked
    stale = client.post(f"{ROOT}/{pid}/apply", json={"context_version": view["context_version"], "confirm_apply": True})
    assert stale.status_code == 409
    assert db.lessons.rows[0]["start_time"] == before[0]["start_time"]


def test_never_another_trainers_lesson_and_only_trainers_apply(on):
    _, _, manager = setup(role="barn_manager")
    pid = held(manager)
    assert manager.get(f"{ROOT}/{pid}/apply").status_code == 403
    db, _, client = setup()
    pid = held(client)
    db.lessons.rows[0]["substitute_trainer_id"] = "someone-else"  # another trainer now teaches it
    db.lessons.rows[0]["substitution_state"] = "active"
    assert client.get(f"{ROOT}/{pid}/apply").status_code == 404
