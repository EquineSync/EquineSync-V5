"""FF-02-R006 (independent onboarding gates), clause 2 (IDENTITY_FEATURES=onboarding_gates; core/onboarding_gates.py):
the setup card shows no percentage, and Resume opens the first unfinished step.

With the switch on, ``GET /api/onboarding/progress`` also names ``resume_step``: the first step, in the setup's
order, that is neither complete nor skipped, among the steps the setup page shows (the deferred schedules step is
hidden there). With every shown step complete or skipped, the first skipped one; with all complete, none. With the
switch off the answer is as before. The real app over a real MongoDB; synthetic people only.
"""
from __future__ import annotations

import pytest

from core import onboarding_gates
from core.auth import create_token

BARN = "barn-resume"
SHOWN = ["barn", "locations", "owners", "horses", "riders", "feed_templates", "inventory", "operations_setup", "staff",
         "review"]


def _switch(monkeypatch, on):
    monkeypatch.setenv("IDENTITY_FEATURES", onboarding_gates.FEATURE if on else "")


@pytest.fixture
def owner(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Synthetic Barn", "status": "active"})
    db.users.insert_one({"id": "resume-owner", "barn_id": BARN, "role": "barn_owner", "full_name": "Synthetic Owner",
                         "email": "resume-owner@example.invalid", "email_verified": True, "account_status": "active",
                         "role_status": "active", "session_version": 0})
    return db


def _progress(client, db, steps):
    db.onboarding_progress.delete_many({"user_id": "resume-owner"})
    db.onboarding_progress.insert_one({"user_id": "resume-owner", "barn_id": BARN, "steps": steps,
                                       "current_step": "barn", "completed": False})
    got = client.get("/api/onboarding/progress",
                     headers={"Authorization": "Bearer " + create_token("resume-owner", "barn_owner", BARN)})
    assert got.status_code == 200, got.text
    return got.json()


def test_the_switch_is_its_own_token():
    assert onboarding_gates.enabled({"IDENTITY_FEATURES": "audit_context, onboarding_gates"}) is True
    assert onboarding_gates.enabled({"IDENTITY_FEATURES": "audit_context"}) is False
    assert onboarding_gates.enabled({}) is False


@pytest.mark.parametrize("statuses, step", [
    ({}, "barn"),
    ({"barn": "complete", "locations": "in_progress"}, "locations"),
    ({"barn": "complete", "locations": "skipped", "owners": "pending"}, "owners"),     # a skipped step is passed over
    ({s: "complete" for s in SHOWN[:-1]}, "review"),
    ({**{s: "complete" for s in SHOWN}, "riders": "skipped", "staff": "skipped"}, "riders"),   # then the first skipped
    ({s: "complete" for s in SHOWN}, None),
])
def test_the_step_to_resume(statuses, step):
    assert onboarding_gates.resume_step(SHOWN, statuses) == step


def test_with_the_switch_off_the_progress_is_as_before(client, owner, monkeypatch):
    _switch(monkeypatch, False)
    body = _progress(client, owner, {"barn": "complete"})
    assert "resume_step" not in body and body["percent"] == 9


def test_with_the_switch_on_the_progress_names_the_step_to_resume(client, owner, monkeypatch):
    _switch(monkeypatch, True)
    body = _progress(client, owner, {"barn": "complete", "locations": "skipped", "owners": "in_progress"})
    assert (body["resume_step"], body["percent"]) == ("owners", 9)


def test_the_hidden_schedules_step_is_never_the_one_to_resume(client, owner, monkeypatch):
    _switch(monkeypatch, True)
    every_other = {s: "complete" for s in SHOWN if s != "review"}
    assert _progress(client, owner, every_other)["resume_step"] == "review"   # schedules (pending) is passed over
    assert _progress(client, owner, {**every_other, "review": "complete"})["resume_step"] is None
