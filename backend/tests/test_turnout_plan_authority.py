"""FF-09-R004 PR 2 (CQ8): a turnout task's own plan is changed only under core.care_plan_authority.

Behind CARE_TURNOUT_EXCEPTIONS_ENABLED. With it on, a turnout task's or template's planned fields (the destination
``paddock``, ``group``, ``gear`` and ``bring_in_instruction``) are changed only by admin or barn_manager, or by
someone ``care_plan_authority.plan_editor`` admits for every horse the task links (#1700 7118287276: that is the only
gate; with C72 on, a trainer's change is a request, not an edit). Everyone on staff still records what happened, and
the rest of the task stays as today. Real MongoDB; no providers.
"""
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import FastAPI

from core import recovery_turnout
from task_engine import build_router as task_router
from test_turnout_truth import run

pytestmark = pytest.mark.requires_mongo

SWITCH = "CARE_TURNOUT_EXCEPTIONS_ENABLED"
# Approved for the card (#2339 8067061617): a turnout task can link one horse, several or none, and which go is part
# of its plan.
REFUSAL = ("Only someone who decides turnout can change this task's horses, destination, group, gear or bring-in "
           "instruction. You can still record what happened.")
PLAN = {"paddock": "Pasture A", "group": "Mares", "gear": ["Fly mask"], "bring_in_instruction": "In by 5 PM"}
PEOPLE = {
    "groom": {"id": "groom", "role": "groom", "full_name": "Pat Groom"},
    "manager": {"id": "manager", "role": "barn_manager", "full_name": "Sam Manager"},
    "admin": {"id": "admin", "role": "admin", "full_name": "Ada Admin"},
    "barn_owner": {"id": "owner_op", "role": "barn_owner", "full_name": "Olive Owner"},
    "trainer": {"id": "trainer", "role": "trainer", "full_name": "Tess Trainer"},
}


def _later(hours=2):
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).replace(microsecond=0).isoformat()


async def world(db, horses=("juniper",)):
    who = {"user": None}
    await db.barns.insert_one({"id": "barn", "status": "active"})
    await db.horses.insert_many([
        {"id": "juniper", "barn_id": "barn", "name": "Juniper", "status": "active", "trainer_id": "trainer"},
        {"id": "willow", "barn_id": "barn", "name": "Willow", "status": "active"}])
    for person in PEOPLE.values():
        await db.users.insert_one({**person, "barn_id": "barn", "account_status": "active"})
    task = {"id": "turnout", "tenant_id": "default", "barn_id": "barn", "title": "Morning turnout",
            "category": "turnout_out", "status": "scheduled", "linked_horse_ids": list(horses),
            "scheduled_at": _later(), "window_start": _later(1), "window_end": _later(4),
            "payload": dict(PLAN), "notes": None}
    await db.tasks.insert_one(dict(task))
    app = FastAPI()

    async def actor():
        return who["user"]
    app.include_router(task_router(db=db, get_current_user=actor), prefix="/api")

    def act(name):
        who["user"] = {**PEOPLE[name], "barn_id": "barn", "home_barn_id": "barn"}
    return task, app, act


def client_for(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test")


def _refused(response):
    assert response.status_code == 403, response.text
    detail = response.json().get("detail") or {}
    # The sentence sits in detail beside the code, where the app's refusal helpers read it (detail.message).
    assert isinstance(detail, dict) and detail.get("code") == "turnout_plan_authority", detail
    assert detail.get("message") == REFUSAL, detail


async def _payload(db, task_id="turnout"):
    return (await db.tasks.find_one({"id": task_id}, {"_id": 0, "payload": 1}) or {}).get("payload")


def _switch(monkeypatch, on=True, facility=""):
    if on:
        monkeypatch.setenv(SWITCH, "1")
    else:
        monkeypatch.delenv(SWITCH, raising=False)
    if facility:
        monkeypatch.setenv("FACILITY_FEATURES", facility)
    else:
        monkeypatch.delenv("FACILITY_FEATURES", raising=False)


def test_with_the_switch_off_anyone_on_staff_changes_the_plan_as_today(_require_mongo, monkeypatch):
    _switch(monkeypatch, on=False)

    async def check(db):
        _, app, act = await world(db)
        act("groom")
        async with client_for(app) as client:
            response = await client.patch("/api/tasks/turnout", json={"payload": {**PLAN, "paddock": "Pasture B"}})
        assert response.status_code == 200, response.text
        assert (await _payload(db))["paddock"] == "Pasture B"
    run(check)


@pytest.mark.parametrize("key,value", [("paddock", "Pasture B"), ("group", "Geldings"), ("gear", ["Rug"]),
                                       ("bring_in_instruction", "In by 3 PM")])
def test_a_groom_cannot_change_a_planned_field_and_nothing_is_stored(_require_mongo, monkeypatch, key, value):
    _switch(monkeypatch)

    async def check(db):
        _, app, act = await world(db)
        act("groom")
        async with client_for(app) as client:
            response = await client.patch("/api/tasks/turnout", json={"payload": {**PLAN, key: value}})
        _refused(response)
        assert await _payload(db) == PLAN
    run(check)


# 8055598049, addition 1: a planned key left out is never a change and never an erasure; an explicit null or empty
# value for a stored one is a change, and is gated.
@pytest.mark.parametrize("name", ["groom", "manager"])
def test_a_payload_that_leaves_planned_keys_out_keeps_the_stored_plan(_require_mongo, monkeypatch, name):
    _switch(monkeypatch)

    async def check(db):
        _, app, act = await world(db)
        act(name)
        async with client_for(app) as client:
            response = await client.patch("/api/tasks/turnout", json={"payload": {"weather_note": "Light rain"}})
        assert response.status_code == 200, response.text
        assert await _payload(db) == {**PLAN, "weather_note": "Light rain"}
    run(check)


@pytest.mark.parametrize("key,value", [("paddock", None), ("paddock", ""), ("gear", [])],
                         ids=["null", "empty_text", "empty_list"])
def test_a_null_or_empty_planned_value_is_a_change_and_is_refused(_require_mongo, monkeypatch, key, value):
    _switch(monkeypatch)

    async def check(db):
        _, app, act = await world(db)
        act("groom")
        async with client_for(app) as client:
            response = await client.patch("/api/tasks/turnout", json={"payload": {**PLAN, key: value}})
        _refused(response)
        assert await _payload(db) == PLAN
    run(check)


def test_with_the_switch_off_a_payload_is_written_whole_as_today(_require_mongo, monkeypatch):
    _switch(monkeypatch, on=False)

    async def check(db):
        _, app, act = await world(db)
        act("groom")
        async with client_for(app) as client:
            response = await client.patch("/api/tasks/turnout", json={"payload": {"weather_note": "Light rain"}})
        assert response.status_code == 200, response.text
        assert await _payload(db) == {"weather_note": "Light rain"}
    run(check)


def test_a_groom_still_changes_the_rest_of_the_task(_require_mongo, monkeypatch):
    _switch(monkeypatch)

    async def check(db):
        _, app, act = await world(db)
        act("groom")
        async with client_for(app) as client:
            response = await client.patch("/api/tasks/turnout", json={
                "notes": "Gate latch is stiff", "title": "Early turnout",
                "payload": {**PLAN, "weather_note": "Light rain"}})
        assert response.status_code == 200, response.text
        task = await db.tasks.find_one({"id": "turnout"}, {"_id": 0})
        assert task["notes"] == "Gate latch is stiff" and task["title"] == "Early turnout"
        assert task["payload"] == {**PLAN, "weather_note": "Light rain"}
    run(check)


@pytest.mark.parametrize("name", ["manager", "admin"])
def test_barn_management_changes_the_plan(_require_mongo, monkeypatch, name):
    _switch(monkeypatch)

    async def check(db):
        _, app, act = await world(db)
        act(name)
        async with client_for(app) as client:
            response = await client.patch("/api/tasks/turnout", json={"payload": {**PLAN, "paddock": "Pasture B"}})
        assert response.status_code == 200, response.text
        assert (await _payload(db))["paddock"] == "Pasture B"
    run(check)


@pytest.mark.parametrize("facility,allowed", [("turnout_plans", True), ("", False)])
def test_a_barn_owner_changes_it_only_where_care_plan_authority_admits_them(
        _require_mongo, monkeypatch, facility, allowed):
    _switch(monkeypatch, facility=facility)

    async def check(db):
        _, app, act = await world(db)
        act("barn_owner")
        async with client_for(app) as client:
            response = await client.patch("/api/tasks/turnout", json={"payload": {**PLAN, "group": "Geldings"}})
        if allowed:
            assert response.status_code == 200, response.text
            assert (await _payload(db))["group"] == "Geldings"
        else:
            _refused(response)
            assert await _payload(db) == PLAN
    run(check)


def test_a_trainer_changes_the_plan_for_a_horse_on_their_roster(_require_mongo, monkeypatch):
    _switch(monkeypatch, facility="turnout_plans")

    async def check(db):
        _, app, act = await world(db)
        act("trainer")
        async with client_for(app) as client:
            response = await client.patch("/api/tasks/turnout", json={"payload": {**PLAN, "gear": ["Rug"]}})
        assert response.status_code == 200, response.text
        assert (await _payload(db))["gear"] == ["Rug"]
    run(check)


def test_a_trainer_cannot_change_a_shared_turnout_with_a_horse_off_their_roster(_require_mongo, monkeypatch):
    _switch(monkeypatch, facility="turnout_plans")

    async def check(db):
        _, app, act = await world(db, horses=("juniper", "willow"))
        act("trainer")
        async with client_for(app) as client:
            response = await client.patch("/api/tasks/turnout", json={"payload": {**PLAN, "gear": ["Rug"]}})
        _refused(response)
        assert await _payload(db) == PLAN
    run(check)


@pytest.mark.parametrize("facility", ["turnout_plans,trainer_authority", ""],
                         ids=["c72_on_change_is_a_request", "turnout_plans_off"])
def test_a_trainer_s_change_is_refused_where_they_are_not_a_plan_editor(_require_mongo, monkeypatch, facility):
    _switch(monkeypatch, facility=facility)

    async def check(db):
        _, app, act = await world(db)
        act("trainer")
        async with client_for(app) as client:
            response = await client.patch("/api/tasks/turnout", json={"payload": {**PLAN, "gear": ["Rug"]}})
        _refused(response)
        assert await _payload(db) == PLAN
    run(check)


def _new_task(hours=30, **over):
    # A day or more from the morning turnout, so no schedule conflict is in the way.
    return {"title": "Extra turnout", "category": "turnout_out", "linked_horse_ids": ["juniper"],
            "scheduled_at": _later(hours), "payload": dict(PLAN), **over}


def test_a_groom_creating_a_turnout_with_a_plan_is_refused_and_nothing_is_stored(_require_mongo, monkeypatch):
    _switch(monkeypatch)

    async def check(db):
        _, app, act = await world(db)
        act("groom")
        async with client_for(app) as client:
            response = await client.post("/api/tasks", json=_new_task())
        _refused(response)
        assert await db.tasks.count_documents({"title": "Extra turnout"}) == 0
    run(check)


def test_a_groom_still_creates_a_turnout_with_no_plan_or_any_other_task(_require_mongo, monkeypatch):
    _switch(monkeypatch)

    async def check(db):
        _, app, act = await world(db)
        act("groom")
        async with client_for(app) as client:
            bare = await client.post("/api/tasks", json=_new_task(payload={"weather_note": "Wind"}))
            feed = await client.post("/api/tasks", json=_new_task(60, title="Hay", category="feed"))
        assert bare.status_code == 200, bare.text
        assert feed.status_code == 200, feed.text
    run(check)


@pytest.mark.parametrize("name,allowed", [("trainer", False), ("barn_owner", True)])
def test_a_turnout_with_no_horse_needs_barn_wide_authority(_require_mongo, monkeypatch, name, allowed):
    _switch(monkeypatch, facility="turnout_plans")

    async def check(db):
        _, app, act = await world(db)
        act(name)
        async with client_for(app) as client:
            response = await client.post("/api/tasks", json=_new_task(linked_horse_ids=[]))
        if allowed:
            assert response.status_code == 200, response.text
        else:
            _refused(response)
            assert await db.tasks.count_documents({"title": "Extra turnout"}) == 0
    run(check)


def _template(**over):
    return {"category": "turnout_out", "title": "Daily turnout", "linked_horse_ids": ["willow"],
            "rrule": "FREQ=DAILY", "time_of_day": "08:00", "payload_defaults": dict(PLAN), **over}


def test_a_trainer_cannot_set_a_template_s_plan_for_a_horse_off_their_roster(_require_mongo, monkeypatch):
    _switch(monkeypatch, facility="turnout_plans")

    async def check(db):
        _, app, act = await world(db)
        act("trainer")
        async with client_for(app) as client:
            refused = await client.post("/api/task-templates", json=_template())
            allowed = await client.post("/api/task-templates", json=_template(linked_horse_ids=["juniper"]))
        _refused(refused)
        assert allowed.status_code == 200, allowed.text
        assert await db.task_templates.count_documents({"linked_horse_ids": ["willow"]}) == 0
    run(check)


@pytest.mark.parametrize("change", ["gear", "to_feed"])
def test_with_c72_on_a_trainer_s_template_plan_change_is_refused(_require_mongo, monkeypatch, change):
    _switch(monkeypatch, facility="turnout_plans,trainer_authority")

    async def check(db):
        _, app, act = await world(db)
        await db.task_templates.insert_one({**_template(linked_horse_ids=["juniper"]), "id": "tpl",
                                            "tenant_id": "default", "barn_id": "barn", "active": True})
        act("trainer")
        body = _template(linked_horse_ids=["juniper"], payload_defaults={**PLAN, "gear": ["Rug"]})
        if change == "to_feed":
            body = _template(linked_horse_ids=["juniper"], category="feed", payload_defaults={})
        async with client_for(app) as client:
            response = await client.patch("/api/task-templates/tpl", json=body)
        _refused(response)
        stored = await db.task_templates.find_one({"id": "tpl"}, {"_id": 0})
        assert stored["payload_defaults"] == PLAN and stored["category"] == "turnout_out"
    run(check)


def test_recording_a_turnout_stays_open_and_leaves_the_plan_as_it_was(_require_mongo, monkeypatch):
    _switch(monkeypatch)

    async def check(db):
        task, app, act = await world(db)
        act("groom")
        body = {"client_completion_id": "quick-done-turnout", "outcome": "done",
                "turnout_source_version": recovery_turnout.source_version(task),
                "completed_at": datetime.now(timezone.utc).isoformat()}
        async with client_for(app) as client:
            response = await client.post("/api/tasks/turnout/complete", json=body)
        assert response.status_code == 200, response.text
        stored = await db.tasks.find_one({"id": "turnout"}, {"_id": 0})
        assert stored["status"] == "completed" and stored["payload"] == PLAN
    run(check)


def test_a_template_edit_needs_authority_for_the_horses_it_had(_require_mongo, monkeypatch):
    """Moving a turnout template off a horse changes that horse's plan too."""
    _switch(monkeypatch, facility="turnout_plans")

    async def check(db):
        _, app, act = await world(db)
        await db.task_templates.insert_one({**_template(), "id": "tpl", "tenant_id": "default", "barn_id": "barn",
                                            "active": True})
        act("trainer")
        body = _template(linked_horse_ids=["juniper"], payload_defaults={**PLAN, "paddock": "Pasture B"})
        async with client_for(app) as client:
            response = await client.patch("/api/task-templates/tpl", json=body)
        _refused(response)
        stored = await db.task_templates.find_one({"id": "tpl"}, {"_id": 0})
        assert stored["linked_horse_ids"] == ["willow"] and stored["payload_defaults"] == PLAN
    run(check)


def test_a_template_edit_that_keeps_its_plan_is_not_refused(_require_mongo, monkeypatch):
    _switch(monkeypatch, facility="turnout_plans,trainer_authority")

    async def check(db):
        _, app, act = await world(db)
        await db.task_templates.insert_one({**_template(linked_horse_ids=["juniper"]), "id": "tpl",
                                            "tenant_id": "default", "barn_id": "barn", "active": True})
        act("trainer")
        body = _template(linked_horse_ids=["juniper"], title="Daily turnout, east gate")
        async with client_for(app) as client:
            response = await client.patch("/api/task-templates/tpl", json=body)
        assert response.status_code == 200, response.text
        assert (await db.task_templates.find_one({"id": "tpl"}, {"_id": 0}))["title"] == "Daily turnout, east gate"
    run(check)


def test_a_template_edit_that_leaves_its_plan_out_keeps_it(_require_mongo, monkeypatch):
    _switch(monkeypatch, facility="turnout_plans,trainer_authority")

    async def check(db):
        _, app, act = await world(db)
        await db.task_templates.insert_one({**_template(linked_horse_ids=["juniper"]), "id": "tpl",
                                            "tenant_id": "default", "barn_id": "barn", "active": True})
        act("trainer")
        body = _template(linked_horse_ids=["juniper"], title="Daily turnout, west gate", payload_defaults={})
        async with client_for(app) as client:
            response = await client.patch("/api/task-templates/tpl", json=body)
        assert response.status_code == 200, response.text
        stored = await db.task_templates.find_one({"id": "tpl"}, {"_id": 0})
        assert stored["payload_defaults"] == PLAN and stored["title"] == "Daily turnout, west gate"
    run(check)


# #1700 8061616819, question 1: which horses go is part of the plan once a task or template has one.
def test_a_template_edit_that_changes_only_its_horses_is_a_plan_change(_require_mongo, monkeypatch):
    _switch(monkeypatch, facility="turnout_plans")

    async def check(db):
        _, app, act = await world(db)
        await db.task_templates.insert_one({**_template(linked_horse_ids=["juniper"]), "id": "tpl",
                                            "tenant_id": "default", "barn_id": "barn", "active": True})
        act("trainer")
        async with client_for(app) as client:
            response = await client.patch("/api/task-templates/tpl",
                                          json=_template(linked_horse_ids=["juniper", "willow"]))
        _refused(response)
        assert response.json()["detail"]["fields"] == ["horses"]
        assert (await db.task_templates.find_one({"id": "tpl"}, {"_id": 0}))["linked_horse_ids"] == ["juniper"]
    run(check)


def test_with_no_stored_plan_a_template_s_horses_change_as_today(_require_mongo, monkeypatch):
    _switch(monkeypatch, facility="turnout_plans")

    async def check(db):
        _, app, act = await world(db)
        await db.task_templates.insert_one({**_template(linked_horse_ids=["juniper"], payload_defaults={}),
                                            "id": "tpl", "tenant_id": "default", "barn_id": "barn", "active": True})
        act("trainer")
        body = _template(linked_horse_ids=["juniper", "willow"], payload_defaults={})
        async with client_for(app) as client:
            response = await client.patch("/api/task-templates/tpl", json=body)
        assert response.status_code == 200, response.text
        stored = await db.task_templates.find_one({"id": "tpl"}, {"_id": 0})
        assert stored["linked_horse_ids"] == ["juniper", "willow"]
    run(check)


def test_the_same_horses_in_another_order_are_not_a_change(_require_mongo, monkeypatch):
    _switch(monkeypatch, facility="turnout_plans,trainer_authority")

    async def check(db):
        _, app, act = await world(db)
        await db.task_templates.insert_one({**_template(linked_horse_ids=["juniper", "willow"]), "id": "tpl",
                                            "tenant_id": "default", "barn_id": "barn", "active": True})
        act("trainer")
        body = _template(linked_horse_ids=["willow", "juniper"], title="Daily turnout, both mares")
        async with client_for(app) as client:
            response = await client.patch("/api/task-templates/tpl", json=body)
        assert response.status_code == 200, response.text
    run(check)


def test_a_task_edit_never_changes_its_horses(_require_mongo, monkeypatch):
    """PATCH /tasks/{id} has no linked_horse_ids field (TaskPatch drops what it doesn't name), so a groom can't
    change which horses a planned turnout takes. Pinned, so a field added later meets this gate."""
    _switch(monkeypatch)

    async def check(db):
        _, app, act = await world(db)
        act("groom")
        async with client_for(app) as client:
            response = await client.patch("/api/tasks/turnout", json={"notes": "Gate latch is stiff",
                                                                      "linked_horse_ids": ["willow"]})
        assert response.status_code == 200, response.text
        stored = await db.tasks.find_one({"id": "turnout"}, {"_id": 0})
        assert stored["linked_horse_ids"] == ["juniper"] and stored["payload"] == PLAN
    run(check)


def test_the_template_route_s_refusal_reads_the_approved_line_in_full(_require_mongo, monkeypatch):
    """#2339 8067763525: the approved sentence, written out here rather than read from any constant."""
    _switch(monkeypatch, facility="turnout_plans")

    async def check(db):
        _, app, act = await world(db)
        await db.task_templates.insert_one({**_template(linked_horse_ids=["juniper"]), "id": "tpl",
                                            "tenant_id": "default", "barn_id": "barn", "active": True})
        act("trainer")
        async with client_for(app) as client:
            response = await client.patch("/api/task-templates/tpl",
                                          json=_template(linked_horse_ids=["juniper", "willow"]))
        assert response.status_code == 403, response.text
        assert response.json()["detail"]["message"] == (
            "Only someone who decides turnout can change this task's horses, destination, group, gear or "
            "bring-in instruction. You can still record what happened.")
    run(check)
