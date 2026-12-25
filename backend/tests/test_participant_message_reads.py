"""FF-28-R001: outside barn staff, GET /messages, a care request's messages and the message file download give out a
message that names a minor only as the participant inbox does (core/participant_message_reads). Everything else in them,
and barn staff, are as before.

Uses the participant inbox tests' people and records (test_participant_inbox_reads). Real MongoDB and the app's routes.
"""
from __future__ import annotations

import asyncio
import os

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from motor.motor_asyncio import AsyncIOMotorClient

from test_participant_inbox_reads import ACTORS, BARN, guardian_record, headers, list_body, membership, row, seed

GUARDIAN, TEEN, TRAINER, MANAGER = ("guardian", "parent"), ("teen", "rider"), ("trainer", "trainer"), ("manager", "barn_manager")
OWNER = ("owner", "horse_owner")
NOTICES = {"barn-notice", "role-notice"}


def listed(client, actor, **params):
    response = client.get("/api/messages", headers=headers(*actor), params=params)
    assert response.status_code == 200, response.text
    return {item["id"] for item in response.json()}


def opened(client, actor, message_id, attachment_id):
    return client.get(f"/api/messages/{message_id}/attachments/{attachment_id}/download", headers=headers(*actor))


def attach(db, message_id):
    """A sent file on the message, as a send leaves it."""
    file = {"id": "file-" + message_id, "filename": "Plan.pdf", "mime_type": "application/pdf", "byte_size": 12}
    db.message_attachments.insert_one({**file, "message_id": message_id, "barn_id": BARN, "status": "uploaded",
                                       "uploader_user_id": "trainer", "storage_key": "messages/" + message_id,
                                       "storage_provider": "local_dev_stub"})
    db.messages.update_one({"id": message_id}, {"$set": {"attachments": [file]}})
    return file["id"]


@pytest.fixture
def db(isolated_app_database):
    db = seed(isolated_app_database)
    db.users.insert_one({"id": "manager", "barn_id": BARN, "role": "barn_manager", "full_name": "Manager",
                         "email": "manager@example.invalid", "email_verified": True, "account_status": "active",
                         "role_status": "active", "minor_status": "adult"})
    membership(db, "manager", "barn_manager")
    guardian_record(db)
    student = {"student_profile_id": "student-teen", "student_profile_ids": ["student-teen"],
               "guardian_user_ids": ["guardian", "other-guardian"]}
    db.messages.insert_many([
        row("written-by-guardian", "trainer", from_user_id="guardian",
            participant_user_ids=["guardian", "trainer", "other-guardian"], **student),
        row("barn-notice", None, from_user_id="manager", visibility="owner_visible")])
    return db


def new_guardian(db):
    db.guardian_links.insert_one({"id": "new-link", "barn_id": BARN, "student_profile_id": "student-teen",
                                  "guardian_user_id": "owner", "status": "active", "authority_scopes": ["COMMUNICATION"],
                                  "version": 1})


def link_ended(db):
    db.guardian_links.update_one({"guardian_user_id": "guardian"}, {"$set": {"status": "revoked"}})


def student_ended(db):
    db.student_profiles.update_one({"id": "student-teen"}, {"$set": {"status": "archived"}})


def notices_held(db, guardian="guardian"):
    from core.safeguarding import REPORTS_COLLECTION, REPORT_OPEN
    db[REPORTS_COLLECTION].insert_one({"id": "source", "student_profile_id": "student-teen", "status": REPORT_OPEN,
                                       "guardian_notice_exception": True, "about_user_id": guardian})


# Reasons the participant inbox stops showing a guardian a message that names a minor.
CHANGES = [new_guardian, link_ended, student_ended, notices_held]


@pytest.mark.parametrize("actor", ACTORS, ids=[role for _, role in ACTORS])
def test_a_participants_list_is_their_inbox_and_the_messages_an_inbox_never_holds(client, db, actor):
    uid, role = actor
    db.messages.insert_many([
        row("role-notice", None, from_user_id="manager", to_role=role, visibility="owner_visible"),
        row("written", "trainer", from_user_id=uid), row("copied", "peer", participant_user_ids=["peer", uid]),
        row("a-minors-notice", None, from_user_id="teen", visibility="owner_visible"),   # names nobody but its sender
        row("from-a-provider", uid, visibility="provider"), row("another-persons", "peer"), row("another-barns", uid, barn_id="other-barn")])
    inbox = {item["conversation_id"] for item in list_body(client, actor)["items"]}
    own = {"incoming-" + uid, "written", "copied"} | ({"guarded", "written-by-guardian"} if uid == "guardian" else set())
    assert inbox == own
    # A provider's message and a notice were never the inbox's to show, and name no minor.
    assert listed(client, actor) == own | NOTICES | {"a-minors-notice", "from-a-provider"}


@pytest.mark.parametrize("change", CHANGES, ids=[c.__name__ for c in CHANGES])
def test_a_message_the_inbox_stops_showing_leaves_the_list_and_its_file_stops_opening(client, db, change):
    files = {mid: attach(db, mid) for mid in ("guarded", "written-by-guardian", "incoming-guardian")}
    staff = {actor: listed(client, actor) for actor in (TRAINER, MANAGER)}
    assert listed(client, GUARDIAN) == {"incoming-guardian", "guarded", "written-by-guardian", "barn-notice"}
    assert [opened(client, GUARDIAN, mid, fid).status_code for mid, fid in files.items()] == [200, 200, 200]

    change(db)
    assert listed(client, GUARDIAN) == {"incoming-guardian", "barn-notice"}
    missing = opened(client, GUARDIAN, "no-such-message", "no-such-file")
    for mid in ("guarded", "written-by-guardian"):
        refused = opened(client, GUARDIAN, mid, files[mid])
        assert (refused.status_code, refused.json()) == (missing.status_code, missing.json()) == (404, {"detail": "Attachment not found"})
    assert opened(client, GUARDIAN, "incoming-guardian", files["incoming-guardian"]).status_code == 200

    # Barn staff read as before: the same rows and the same files.
    assert {actor: listed(client, actor) for actor in staff} == staff
    assert {"guarded", "written-by-guardian"} <= staff[TRAINER] and {"guarded", "written-by-guardian"} <= staff[MANAGER]
    assert [opened(client, actor, "guarded", files["guarded"]).status_code for actor in staff] == [200, 200]


@pytest.mark.parametrize("change", [new_guardian, student_ended], ids=["new_guardian", "student_ended"])
def test_a_minors_own_login_lists_a_message_only_while_its_guardian_rule_holds(client, db, change):
    """The inbox refuses a minor altogether, so for their own login this list is the one read, by the same check."""
    assert "guarded" in listed(client, TEEN)
    change(db)
    assert "guarded" not in listed(client, TEEN)


def test_the_unread_view_follows_the_same_check(client, db, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "messages_navigation,opened_state")
    assert listed(client, GUARDIAN, view="unread") == {"incoming-guardian", "guarded"}
    staff = listed(client, TRAINER, view="unread")
    new_guardian(db)
    assert listed(client, GUARDIAN, view="unread") == {"incoming-guardian"}
    assert listed(client, TRAINER, view="unread") == staff and "written-by-guardian" in staff


def test_a_check_that_fails_is_an_error_not_a_shorter_list(client, db, monkeypatch):
    from core import participant_inbox
    file = attach(db, "guarded")

    async def unavailable(*args, **kwargs):
        raise HTTPException(503, "Try again.")
    monkeypatch.setattr(participant_inbox, "authorize_minors", unavailable)
    assert client.get("/api/messages", headers=headers(*GUARDIAN)).status_code == 503
    assert opened(client, GUARDIAN, "guarded", file).status_code == 503
    assert "guarded" in listed(client, TRAINER)


def age_corrected(db, uid, age):
    db.users.update_one({"id": uid}, {"$set": {"minor_status": age}})


def test_a_list_reads_each_persons_age_once_however_many_messages_they_are_on(client, db, monkeypatch):
    """Whether each message passes is still its own: two about the same rider, with and without their guardians."""
    from core import minor_communication
    read, reads = minor_communication._age_source, []

    async def counted(*args):
        reads.append(args[1:])
        return await read(*args)
    monkeypatch.setattr(minor_communication, "_age_source", counted)

    def add(number):
        everyone = ["trainer", "guardian", "teen", "other-guardian"]
        db.messages.insert_many([
            row(f"adults-{number}", "guardian", participant_user_ids=["trainer", "guardian", "peer"]),
            row(f"complete-{number}", "guardian", participant_user_ids=everyone,
                guardian_user_ids=["guardian", "other-guardian"]),
            row(f"incomplete-{number}", "guardian", participant_user_ids=everyone[:3], guardian_user_ids=["guardian"])])
    add(0)
    first = listed(client, GUARDIAN)
    assert {"adults-0", "complete-0"} <= first and "incomplete-0" not in first
    once = len(reads)
    for number in range(1, 8):
        add(number)
    reads.clear()
    assert listed(client, GUARDIAN) == first | {f"{kind}-{n}" for kind in ("adults", "complete") for n in range(1, 8)}
    assert once and len(reads) == once, "the list read an age again for another message"


def test_the_next_list_follows_an_age_corrected_since_for_every_reader(client, db):
    """An age is remembered for one list only."""
    db.messages.insert_one(row("with-peer", "owner", participant_user_ids=["trainer", "owner", "guardian", "peer"]))
    readers = (OWNER, GUARDIAN)
    for age, shown in (("adult", True), ("minor_13_to_17", False), ("adult", True)):
        age_corrected(db, "peer", age)
        assert [("with-peer" in listed(client, reader)) for reader in readers] == [shown, shown], age


@pytest.mark.parametrize("fails", ["once", "always"])
@pytest.mark.parametrize("status", [404, 503])
def test_an_age_that_could_not_be_read_is_asked_again_for_the_next_message(client, db, monkeypatch, status, fails):
    """Both messages are with a minor and without their guardians. An error is the whole list's, "unavailable" one message's."""
    from core import minor_communication
    age_corrected(db, "peer", "minor_13_to_17")
    db.messages.insert_many([row(mid, "owner", participant_user_ids=["trainer", "owner", "peer"]) for mid in ("one", "two")])
    read, failed = minor_communication.resolve_minor_recipients, []

    async def failing(store, *, barn_id, user_ids):
        if "peer" in user_ids and (fails == "always" or not failed):
            failed.append(1)
            raise HTTPException(status, "Try again.")
        return await read(store, barn_id=barn_id, user_ids=user_ids)
    monkeypatch.setattr(minor_communication, "resolve_minor_recipients", failing)
    if status == 503:
        assert client.get("/api/messages", headers=headers(*OWNER)).status_code == 503
        assert len(failed) == 1
        if fails == "always":
            assert client.get("/api/messages", headers=headers(*OWNER)).status_code == 503
            return
    shown = listed(client, OWNER)
    assert "incoming-owner" in shown and not {"one", "two"} & shown
    assert len(failed) == (2 if fails == "always" else 1)


def care_conversation(db, uid):
    """A care request's messages, by its own route. The app mounts that only when its switch is on as it starts."""
    from routes.care_owner_requests import build_router

    async def read():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        app = FastAPI()
        app.include_router(build_router(db=mongo[db.name], get_current_user=lambda: db.users.find_one({"id": uid}, {"_id": 0})), prefix="/api")
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                return await client.get("/api/horses/pony/care-requests/asked/messages")
        finally:
            mongo.close()
    response = asyncio.run(read())
    assert response.status_code == 200, response.text
    return [item["id"] for item in response.json()["items"]]


@pytest.mark.parametrize("change", CHANGES, ids=[c.__name__ for c in CHANGES])
def test_a_care_requests_messages_follow_the_inbox_for_the_owner_who_asked(db, change):
    """The person who asked owns the horse with the rider they are a guardian of, so the request stays theirs."""
    from core import care_owner_requests as requests
    db.horses.insert_one({"id": "pony", "barn_id": BARN, "name": "Pony", "status": "active", "owner_id": "guardian",
                          "secondary_owner_ids": ["teen"]})
    db[requests.COLLECTION].insert_one({"_id": "asked", "id": "asked", "barn_id": BARN, "horse_id": "pony", "category": "service",
                                        "status": "submitted", "requested_by": {"user_id": "guardian"},
                                        "created_at": "2026-10-19T00:00:00Z"})
    db.messages.insert_one(row("to-the-owner", "guardian", care_owner_request_id="asked", created_at="2026-10-19T00:30:00Z"))
    db.messages.update_one({"id": "guarded"}, {"$set": {"care_owner_request_id": "asked"}})
    assert care_conversation(db, "guardian") == care_conversation(db, "manager") == ["to-the-owner", "guarded"]
    change(db)
    assert care_conversation(db, "guardian") == ["to-the-owner"]
    assert care_conversation(db, "manager") == ["to-the-owner", "guarded"]


def care_request(db):
    from core import care_owner_requests as requests
    db.horses.insert_one({"id": "pony", "barn_id": BARN, "name": "Pony", "status": "active", "owner_id": "owner"})
    db[requests.COLLECTION].insert_one({"_id": "asked", "id": "asked", "barn_id": BARN, "horse_id": "pony", "category": "service",
                                        "status": "submitted", "requested_by": {"user_id": "owner"},
                                        "created_at": "2026-10-19T00:00:00Z"})


@pytest.mark.parametrize("names", [{"student_profile_id": "student-peer"}, {"student_profile_ids": ["student-peer"]}],
                         ids=["student", "students"])
@pytest.mark.parametrize("age,stays", [("adult", True), ("unknown", False), ("minor_13_to_17", False)])
def test_a_message_naming_an_adult_rider_stays_when_their_record_ends(client, db, age, stays, names):
    """The inbox leaves it out, as before. One naming a rider who isn't known to be an adult is left out everywhere."""
    care_request(db)
    db.student_profiles.insert_one({"id": "student-peer", "barn_id": BARN, "user_id": "peer", "minor_status": "adult"})
    db.messages.insert_one(row("about-peer", "owner", care_owner_request_id="asked", **names))
    file = attach(db, "about-peer")

    def shown():
        inbox = {item["conversation_id"] for item in list_body(client, OWNER)["items"]}
        return ("about-peer" in inbox, "about-peer" in listed(client, OWNER), opened(client, OWNER, "about-peer", file).status_code,
                care_conversation(db, "owner"))
    assert shown() == (True, True, 200, ["about-peer"])
    db.student_profiles.update_one({"id": "student-peer"}, {"$set": {"status": "archived", "minor_status": age}})
    assert shown() == ((False, True, 200, ["about-peer"]) if stays else (False, False, 404, []))


@pytest.mark.parametrize("names_a_minor", [False, True], ids=["no_minor", "a_minor"])
def test_a_message_to_more_than_fifty_people_is_given_out_by_the_same_rule(client, db, names_a_minor):
    care_request(db)
    people = ["trainer", "owner", "guardian", "other-guardian", *("person-%d" % n for n in range(60))]
    about = {"student_profile_id": "student-teen", "guardian_user_ids": ["guardian", "other-guardian"]} if names_a_minor else {}
    db.messages.insert_one(row("to-many", "trainer", from_user_id="manager", participant_user_ids=people,
                               care_owner_request_id="asked", **about))
    file = attach(db, "to-many")
    assert "to-many" in listed(client, OWNER) and opened(client, OWNER, "to-many", file).status_code == 200
    assert care_conversation(db, "owner") == ["to-many"]
    inbox = {item["conversation_id"] for item in list_body(client, OWNER)["items"]}
    assert "incoming-owner" in inbox and "to-many" not in inbox   # the inbox keeps its own limit
    student_ended(db)
    assert ("to-many" in listed(client, OWNER)) is not names_a_minor


@pytest.mark.parametrize("actor", ACTORS, ids=[role for _, role in ACTORS])
@pytest.mark.parametrize("names", [{"student_profile_id": "student-teen"}, {"student_profile_ids": ["student-teen"]},
                                   {"participant_user_ids": ["trainer", "teen"]}, {"participant_user_ids": "teen"}],
                         ids=["student", "students", "a_minor", "not_a_list"])
def test_a_message_naming_a_minor_without_their_guardians_is_not_listed(client, db, actor, names):
    """However it names them, addressed to the reader or to nobody. One whose people can't be told is not listed either."""
    db.messages.insert_many([row("to-the-reader", actor[0], **names), row("to-nobody", None, visibility="owner_visible", **names)])
    assert not {"to-the-reader", "to-nobody"} & listed(client, actor)
    assert "barn-notice" in listed(client, actor) and {"to-the-reader", "to-nobody"} <= listed(client, MANAGER)


@pytest.mark.parametrize("actor", ACTORS, ids=[role for _, role in ACTORS])
def test_a_message_sent_to_a_minor_without_their_guardians_is_not_listed_for_the_others_on_it(client, db, actor):
    db.messages.insert_one(row("to-a-minor", "teen", participant_user_ids=["trainer", actor[0]]))
    assert "to-a-minor" not in listed(client, actor) and "to-a-minor" in listed(client, MANAGER)


def test_a_person_named_only_as_a_guardian_reads_it_only_while_they_are_one(client, db):
    """An owner's login, not a parent's, so what they are to the rider is all that lets them read it."""
    everyone = ["guardian", "other-guardian", "owner"]
    new_guardian(db)
    db.messages.insert_one(row("about-the-rider", "teen", guardian_user_ids=everyone, participant_user_ids=["trainer", "teen"],
                               student_profile_id="student-teen"))
    owner = ACTORS[0]
    assert "about-the-rider" in listed(client, owner)
    db.guardian_links.update_one({"id": "new-link"}, {"$set": {"status": "revoked"}})
    assert "about-the-rider" not in listed(client, owner) and "about-the-rider" in listed(client, GUARDIAN)


def test_a_guardian_the_riders_message_rules_dont_copy_isnt_given_it_though_they_take_part(client, db):
    """An owner's login that takes part, so nothing else refuses them. For a parent's login the guardians' check would too."""
    everyone, owner = ["guardian", "other-guardian", "owner"], ACTORS[0]
    new_guardian(db)
    db.messages.insert_one(row("about-the-rider", "teen", guardian_user_ids=everyone, participant_user_ids=["trainer", "teen", *everyone],
                               student_profile_id="student-teen"))
    file = attach(db, "about-the-rider")
    assert "about-the-rider" in listed(client, owner) and opened(client, owner, "about-the-rider", file).status_code == 200
    notices_held(db, "owner")
    assert "about-the-rider" not in listed(client, owner)
    assert opened(client, owner, "about-the-rider", file).status_code == 404
    assert "about-the-rider" in listed(client, MANAGER)
