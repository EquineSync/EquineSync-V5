"""C103: a minor never asks for a lesson by their own login, and a service request is one more way to ask.

A minor lessee's care request stays theirs. An appointment that doesn't say what it's for may be a lesson, so a client
that sends no marker doesn't get one through. Real app and MongoDB.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from core import lesson_booking_requests, service_editor_commands
from test_c103_minor_owner_writes import BARN, _headers, _person, _seed


def lease(db, uid="minor"):
    db.horses.update_one({"id": "h_adult"}, {"$set": {"lessee_user_ids": [uid]}})
    db.horse_access_grants.insert_one({"id": "g_lease", "horse_id": "h_adult", "barn_id": BARN, "grant_type": "lessee", "status": "active", "grantee_user_id": uid,
                                       "user_id": uid, "expires_at": None})


@pytest.fixture
def world(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    return db


def service_request(client, uid, role, horse, kind="lesson"):
    return client.post("/api/service-requests", headers=_headers(uid, role), json={"horse_id": horse, "type": kind})


def owner_request(client, uid, role, horse, rid, **extra):
    return client.post(f"/api/horse-ledger/{horse}/owner-service-requests", headers=_headers(uid, role),
                       json={"request_type": "appointment_request", "message": "Service type: lesson", "preferred_contact": "app", "request_id": rid, **extra})


def test_a_minor_rider_can_t_ask_by_a_service_request(client, world):
    world.horses.update_one({"id": "h_adult"}, {"$set": {"rider_user_id": "minor_rider"}})
    refused = service_request(client, "minor_rider", "rider", "h_adult")
    assert refused.status_code == 403 and "guardian" in refused.json()["detail"].lower()
    assert world.service_requests.count_documents({}) == 0


@pytest.mark.parametrize("kind", [" Lesson ", "private_lesson", "Private Lesson", "lessons", "group_lesson"])
def test_a_lesson_is_a_lesson_however_the_type_is_written(client, world, kind):
    world.horses.update_one({"id": "h_adult"}, {"$set": {"rider_user_id": "minor_rider"}})
    assert service_request(client, "minor_rider", "rider", "h_adult", kind).status_code == 403


def test_a_minor_on_the_staff_is_still_a_minor(client, world):
    world.users.insert_one(_person("minor_student", "working_student", minor_status="minor_13_to_17"))
    assert service_request(client, "minor_student", "working_student", "h_adult").status_code == 403
    assert service_request(client, "minor_student", "working_student", "h_adult", "grooming").status_code == 200


def test_a_minor_by_their_profile_can_t_ask_either(client, world):
    world.users.insert_one(_person("profile_minor", "rider"))
    world.student_profiles.insert_one({"id": "s_pm", "barn_id": BARN, "minor_status": "minor_13_to_17", "linked_user_id": "profile_minor"})
    world.horses.update_one({"id": "h_adult"}, {"$set": {"rider_user_id": "profile_minor"}})
    assert service_request(client, "profile_minor", "rider", "h_adult").status_code == 403


def test_a_minor_rider_s_other_requests_stay_theirs(client, world):
    world.horses.update_one({"id": "h_adult"}, {"$set": {"rider_user_id": "minor_rider"}})
    made = service_request(client, "minor_rider", "rider", "h_adult", "grooming")
    assert made.status_code == 200, made.text


def test_an_adult_owner_still_asks(client, world):
    made = service_request(client, "adult", "horse_owner", "h_adult")
    assert made.status_code == 200, made.text


def test_staff_still_raise_a_lesson_request(client, world):
    made = service_request(client, "manager", "barn_manager", "h_adult")
    assert made.status_code == 200, made.text


@pytest.mark.parametrize("extra", [{"service_type": "lesson"}, {}], ids=["marked", "old-client"])
def test_a_minor_lessee_s_lesson_ask_is_refused_and_an_old_client_doesn_t_get_through(client, world, extra):
    lease(world)
    refused = owner_request(client, "minor", "horse_owner", "h_adult", "c103-lessee-0001", **extra)
    assert refused.status_code == 403 and "guardian" in refused.json()["detail"].lower()
    assert world.service_requests.count_documents({}) == 0


@pytest.mark.parametrize("kind", ["care", "hauling", "show_prep"])
def test_a_minor_lessee_s_other_appointments_stay_theirs(client, world, kind):
    lease(world)
    made = owner_request(client, "minor", "horse_owner", "h_adult", f"c103-lessee-{kind}", service_type=kind)
    assert made.status_code == 200, made.text
    assert world.service_requests.find_one({"horse_id": "h_adult"})["service_type"] == kind


def test_a_minor_lessee_s_care_question_stays_theirs(client, world):
    lease(world)
    made = client.post("/api/horse-ledger/h_adult/owner-service-requests", headers=_headers("minor"),
                       json={"request_type": "care_follow_up", "message": "Hello", "preferred_contact": "app", "request_id": "c103-lessee-care"})
    assert made.status_code == 200, made.text


def test_an_adult_owner_s_lesson_appointment_still_goes_through(client, world):
    made = owner_request(client, "adult", "horse_owner", "h_adult", "c103-adult-0001", service_type="lesson")
    assert made.status_code == 200, made.text
    legacy = owner_request(client, "adult", "horse_owner", "h_adult", "c103-adult-0002")
    assert legacy.status_code == 200, legacy.text


@pytest.mark.parametrize("request_type, kind", [("appointment_request", "anything"), ("care_follow_up", "lesson")])
def test_a_marker_that_isn_t_ours_or_isn_t_for_an_appointment_is_refused(client, world, request_type, kind):
    made = client.post("/api/horse-ledger/h_adult/owner-service-requests", headers=_headers("adult"),
                       json={"request_type": request_type, "message": "Hello", "preferred_contact": "app", "request_id": "c103-bad-0001", "service_type": kind})
    assert made.status_code == 422


@pytest.fixture
def portal(monkeypatch):
    """The portal command's own handlers, as the module registers them, around a stand-in for the route."""
    handlers, sent = {}, []

    async def allow(*_args, **_kwargs):
        return None

    async def a_horse_of_someone_elses(*_args, **_kwargs):
        return {"id": "h_adult"}

    async def route(horse_id, data, user):
        sent.append(data)
        return {"id": "osr_1"}

    monkeypatch.setattr(service_editor_commands, "register_editor_command", lambda *_a, **kw: handlers.update(kw))
    monkeypatch.setattr(service_editor_commands, "verify_source", allow)
    monkeypatch.setattr(service_editor_commands, "authorize_horse", a_horse_of_someone_elses)
    service_editor_commands.register_owner(None, None, None, route, None)
    return handlers, sent, allow


def form(kind):
    return SimpleNamespace(type=kind, details="", horse_id="h_adult")


@pytest.mark.parametrize("kind, request_type, marker", [("lesson", "appointment_request", "lesson"), ("hauling", "appointment_request", "hauling"),
                                                        ("show_prep", "appointment_request", "show_prep"), ("grooming", "care_follow_up", None)])
def test_the_portal_option_says_what_it_is(portal, monkeypatch, kind, request_type, marker):
    handlers, sent, allow = portal
    monkeypatch.setattr(lesson_booking_requests, "refuse_a_minor", allow)
    asyncio.run(handlers["execute"](form(kind), None, {"id": "adult", "role": "horse_owner"}, None, "base", "req-portal-0001"))
    assert sent[0]["request_type"] == request_type and sent[0].get("service_type") == marker


def test_the_portal_refuses_a_minor_s_private_lesson_before_it_sends_anything(portal):
    handlers, sent, _ = portal
    minor = {"id": "minor", "role": "horse_owner", "minor_status": "minor_13_to_17"}
    with pytest.raises(HTTPException) as refused:
        asyncio.run(handlers["preflight"](form("lesson"), minor, None, "base"))
    assert refused.value.status_code == 403 and sent == []


def test_the_portal_leaves_a_minor_s_other_requests_alone(portal):
    handlers, sent, _ = portal
    minor = {"id": "minor", "role": "horse_owner", "minor_status": "minor_13_to_17"}
    asyncio.run(handlers["preflight"](form("hauling"), minor, None, "base"))
    asyncio.run(handlers["preflight"](form("grooming"), minor, None, "base"))


def test_the_care_ledger_form_sends_the_body_that_says_what_an_appointment_is():
    source = (Path(__file__).resolve().parents[2] / "frontend/src/pages/OwnerCareLedger.jsx").read_text()
    assert "const body = ownerRequestBody(type, message, contact);" in source


def test_an_appointment_from_the_care_ledger_goes_through_for_a_minor_lessee(client, world):
    lease(world)
    made = owner_request(client, "minor", "horse_owner", "h_adult", "c103-ledger-0001", service_type="care", message="Farrier visit")
    assert made.status_code == 200, made.text
