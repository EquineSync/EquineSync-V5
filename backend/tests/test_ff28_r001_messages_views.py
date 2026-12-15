"""FF-28-R001 PR 1 (#1701 item 13), switched behind COMMS_FEATURES=messages_navigation: GET /messages/views tells the
side menu which Messages views to offer. With the switch on, everyone who reaches /messaging (barn staff, and horse
owners, parents and riders) is offered All and Drafts, and Unread too where the opened record is kept (opened_state).
With it off the route is not found, so the menu keeps its one Messages item.

Run on a real MongoDB through the real app.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from core.auth import create_token
from test_input_recovery import config, encrypted  # noqa: F401 (config: the recovery keys, an autouse fixture here too)

# What the drafts catalogue really answers for a message draft: frontend/src/pages/MessageDrafts.test.jsx reads it.
FIXTURE = Path(__file__).resolve().parents[2] / "frontend" / "src" / "pages" / "__fixtures__" / "message_drafts_catalogue.json"

BARN = "barn_views"
READERS = ["admin", "barn_owner", "barn_manager", "trainer", "groom", "working_student", "horse_owner", "parent", "rider"]
OTHERS = ["service_provider", "veterinarian", "farrier"]


def h(role, barn=BARN):
    return {"Authorization": f"Bearer {create_token(f'u_{role}', role, barn)}"}


@pytest.fixture
def db(isolated_app_database, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "messages_navigation")
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Views Barn", "status": "active"})
    # Adults, recorded as such: a rider with no age recorded is of unknown age, which the recipient rules treat as a minor
    # (FF-04-R008), and a minor participant is offered no views (below).
    for role in READERS + OTHERS:
        db.users.insert_one({"id": f"u_{role}", "email": f"{role}@example.test", "full_name": role.title(), "role": role,
                             "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                             "minor_status": "adult"})
    return db


def test_switched_off_the_route_is_not_found(client, db, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "")
    response = client.get("/api/messages/views", headers=h("barn_manager"))
    assert response.status_code == 404, response.text


def test_another_switch_on_is_not_this_one(client, db, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "opened_state,manager_pulse")
    assert client.get("/api/messages/views", headers=h("horse_owner")).status_code == 404


@pytest.mark.parametrize("role", READERS)
def test_everyone_who_reaches_messages_is_offered_all_and_drafts(client, db, role):
    response = client.get("/api/messages/views", headers=h(role))
    assert response.status_code == 200, response.text
    assert response.json() == {"views": ["all", "drafts"]}
    # Per reader and never cached: it changes with the switch.
    assert response.headers["cache-control"] == "no-store, private"


@pytest.mark.parametrize("role", ["rider", "groom"])
def test_unread_is_offered_only_with_opened_state_on_too(client, db, monkeypatch, role):
    # Unread is read from the opened record (FF-28-R009 PR 1), so it is offered only where that record is kept.
    assert client.get("/api/messages/views", headers=h(role)).json() == {"views": ["all", "drafts"]}
    monkeypatch.setenv("COMMS_FEATURES", "messages_navigation,opened_state")
    assert client.get("/api/messages/views", headers=h(role)).json() == {"views": ["all", "unread", "drafts"]}


@pytest.mark.parametrize("role", OTHERS)
def test_roles_without_messages_are_refused(client, db, role):
    response = client.get("/api/messages/views", headers=h(role))
    assert response.status_code == 403, response.text
    assert "views" not in response.text


def test_signed_out_is_refused(client, db):
    assert client.get("/api/messages/views").status_code == 401


def test_the_drafts_catalogue_lists_a_saved_message_draft_as_the_screens_expect(client, db, config):
    # The Drafts view reads GET /recovery-drafts/catalogue. A saved composer draft is listed as active, and the flag
    # `can_restore` is false for it: it is about restoring a discarded draft (core/recovery_custody.py restore_allowed).
    opened = client.post("/api/recovery-drafts/open", headers=h("barn_manager"), json={"adapter": "message_composer"})
    assert opened.status_code == 200, opened.text
    saved = client.put(f"/api/recovery-drafts/{opened.json()['draft_id']}", headers=h("barn_manager"),
                       json=encrypted(opened.json(), {"form": {"subject": "Hay delivery", "body": "Synthetic draft"}}))
    assert saved.status_code == 200, saved.text
    answer = client.get("/api/recovery-drafts/catalogue", headers=h("barn_manager"), params={"state": "active"})
    assert answer.status_code == 200, answer.text
    items = [item for item in answer.json()["items"] if item["adapter"] == "message_composer"]
    assert len(items) == 1 and items[0]["state"] == "active" and items[0]["can_restore"] is False
    served = {"items": items, "next_after": answer.json()["next_after"]}
    if os.environ.get("UPDATE_MESSAGE_DRAFTS_FIXTURE") == "1":
        FIXTURE.parent.mkdir(parents=True, exist_ok=True)
        FIXTURE.write_text(json.dumps(served, indent=1, sort_keys=True) + "\n")
    kept = json.loads(FIXTURE.read_text())
    # The screens' copy has the same fields, each of the same kind, and the same flags.
    assert sorted(kept["items"][0]) == sorted(items[0])
    for key, value in items[0].items():
        assert type(kept["items"][0][key]) is type(value), key
    for key in ("adapter", "state", "can_restore", "can_export", "subject_id", "record_id"):
        assert kept["items"][0][key] == items[0][key], key


# --- a minor (the lead, #1701 comment 7667143793): the inbox refuses a minor participant, so no view is offered --------

def membership(db, uid, role):
    db.account_memberships.insert_one({"id": f"member-{uid}-{BARN}", "user_id": uid, "account_id": BARN, "barn_id": BARN,
                                       "account_type": "facility", "role": role, "role_status": "active",
                                       "membership_status": "active"})


def person(db, uid, role, minor_status):
    db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role, "barn_id": BARN,
                         "email_verified": True, "account_status": "active", "role_status": "active",
                         "minor_status": minor_status})
    membership(db, uid, role)
    return {"Authorization": f"Bearer {create_token(uid, role, BARN)}"}


@pytest.mark.parametrize("role", ["rider", "horse_owner", "parent"])
def test_a_minor_participant_is_offered_no_views_as_the_inbox_refuses_them(client, db, monkeypatch, role):
    monkeypatch.setenv("COMMS_FEATURES", "messages_navigation,opened_state")
    minor, adult = person(db, f"teen_{role}", role, "minor_13_to_17"), person(db, f"grown_{role}", role, "adult")
    # Why: the inbox each view opens refuses a minor (participant_inbox.current_context), and serves the adult.
    assert client.get("/api/messages/inbox", headers=minor).status_code == 403
    assert client.get("/api/messages/inbox", headers=adult).status_code == 200
    refused = client.get("/api/messages/views", headers=minor)
    assert refused.status_code == 403, refused.text
    assert "views" not in refused.text
    assert client.get("/api/messages/views", headers=adult).json() == {"views": ["all", "unread", "drafts"]}


@pytest.mark.parametrize("role", ["horse_owner", "parent", "rider"])
def test_an_adult_whose_membership_here_has_ended_is_offered_no_views_as_the_inbox_refuses_them(client, db, role):
    # The route asks the inbox's own question (participant_inbox.current_context; the lead, #1701 comment 7694283878),
    # so every reader the inbox refuses is offered nothing, not only a minor: here an adult whose membership has ended.
    gone = person(db, f"left_{role}", role, "adult")
    db.account_memberships.update_one({"user_id": f"left_{role}"}, {"$set": {"membership_status": "ended"}})
    assert client.get("/api/messages/inbox", headers=gone).status_code == 403
    refused = client.get("/api/messages/views", headers=gone)
    assert refused.status_code == 403, refused.text
    assert refused.json() == {"detail": "Messages are not part of this account."}


def test_a_rider_of_unknown_age_is_offered_no_views_as_the_inbox_refuses_them(client, db):
    # FF-04-R008: a rider account with no age recorded anywhere is of unknown age, which the recipient rules treat as a
    # minor; the inbox refuses them, so no view is offered.
    db.users.insert_one({"id": "unsure", "email": "unsure@example.test", "full_name": "Unsure", "role": "rider",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active"})
    membership(db, "unsure", "rider")
    unsure = {"Authorization": f"Bearer {create_token('unsure', 'rider', BARN)}"}
    assert client.get("/api/messages/inbox", headers=unsure).status_code == 403
    assert client.get("/api/messages/views", headers=unsure).status_code == 403


@pytest.mark.parametrize("role", ["groom", "working_student"])
def test_a_minor_on_staff_keeps_their_views(client, db, role):
    # Staff Messaging serves a minor reader, showing only what names them (minor_communication.with_minor_reader).
    staff = person(db, f"teen_{role}", role, "minor_13_to_17")
    assert client.get("/api/messages", headers=staff).status_code == 200
    assert client.get("/api/messages/views", headers=staff).json() == {"views": ["all", "drafts"]}
