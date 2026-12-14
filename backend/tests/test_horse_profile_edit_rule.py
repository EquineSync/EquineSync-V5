"""FU-HLC-01 PR 0: who may edit a horse's profile, and what stands around that rule.

``PATCH /horses/{id}`` against the real application and a real MongoDB replica set (the seed's guardian link and
the merge are transactions: on a standalone server most cases fail, they do not skip):

- barn management (admin, barn owner, barn manager) and a trainer edit any horse they can read, and management alone
  sets an assignment field;
- anyone else must be able to write as the horse's owner: the owner, a co-owner (founder C91), a minor owner's guardian
  (C104), never a known minor alone (C103). Staff who only read, a vet, a farrier, another owner in the barn, the
  horse's rider and a parent with no tie to the horse are refused, with the sentence the route gives;
- someone in one of those roles who owns a horse edits it as its owner, without the assignment fields;
- being named on the horse in another way gives nothing: its rider, its lessee, someone the owner lets view its
  ledger, the owner a transfer note names and someone management put in ``trainer_id`` are refused like anyone
  else, and the trainer a horse names does not set an assignment field;
- each of the four assignment fields is management's alone;
- the stored role is compared as it is written;
- the answer is the same when the edit carries a request id and base (FF-06-R010), and it comes before those are read;
- a merged profile (FF-06-R005) is refused after the person's own standing is decided and before the fields or the
  write controls are read, to management, a trainer and the owner alike; a correction and a passport write are
  refused in the same words;
- before any of that, in the handler: a session, the facility gate, the limited trial window, and the horse being one
  the person can read. A horse in another barn, or one the person was removed from, is not found, whoever asks and
  whatever they send. The router's payment gate is not this file's.

The merged profile is made by the real merge route and the limited trial by a real sign-up, with the product's own
clock hook moved past the window. The field edited is ``discipline``, which is not one of the identity fields an
owner decides. The limited trial case signs a new account up, so it needs ``ENFORCE_EMAIL_VERIFICATION`` off, which
is its default.

The rule is ``core.horse_profile_writes.require_profile_edit``. The last tests ask it and ``edits_as_manager``
directly, for 18 role values the rule does not name, and state what the rule leaves to its caller.
"""
from __future__ import annotations

import asyncio
import os
import uuid
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClient

from core import horse_profile_writes
from core.auth import create_token
from core.horse_ledger_grants import HORSE_FIELD as VIEWER_FIELD, REMOVED_FIELD
from core.leasee_grants import HORSE_FIELD as LESSEE_FIELD, MINOR_OWNER_MESSAGE

BARN = "barn_edit_rule"
ELSEWHERE = "barn_edit_rule_b"
REFUSED = "Only barn management, a trainer or the horse's owner can edit this horse"   # spelled out: the route's words
MERGED = {"code": "horse_merged", "message": "This profile was merged into another horse. Edit that horse instead."}
GUARDED = {"discipline": "jumping", "request_id": "edit-rule-request-1", "base": {"discipline": "dressage"}}
NOT_A_REQUEST_ID = {"discipline": "jumping", "request_id": "short", "base": {"discipline": "dressage"}}
NOBODYS_FIELD = {"owner_id": "er_owner"}

# id -> role. Everyone is in BARN except the two people of the other barn. The last two are not values of
# routes.auth.ROLES: they are two of them spelled another way.
PEOPLE = {
    "er_admin": "admin", "er_barn_owner": "barn_owner", "er_manager": "barn_manager", "er_trainer": "trainer",
    "er_groom": "groom", "er_student": "working_student", "er_vet": "veterinarian", "er_farrier": "farrier",
    "er_owner": "horse_owner", "er_co_owner": "horse_owner", "er_other_owner": "horse_owner", "er_minor": "horse_owner",
    "er_guardian": "parent", "er_stranger": "parent", "er_rider": "rider", "er_removed": "barn_manager",
    "er_outsider": "barn_manager", "er_far_groom": "groom",
    "er_odd_manager": "Barn_Manager", "er_odd_trainer": "Trainer",
}
MANAGEMENT = ["er_admin", "er_barn_owner", "er_manager"]
OWNERS_IN_OTHER_ROLES = ["er_groom", "er_student", "er_vet", "er_farrier", "er_rider"]   # each keeps a horse
ELSEWHERE_PEOPLE = ("er_outsider", "er_far_groom")


def _barn(uid):
    return ELSEWHERE if uid in ELSEWHERE_PEOPLE else BARN


def _headers(uid):
    return {"Authorization": f"Bearer {create_token(uid, PEOPLE[uid], _barn(uid))}"}


def _person(uid, **over):
    return {"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": PEOPLE[uid], "barn_id": _barn(uid),
            "email_verified": True, "account_status": "active", "role_status": "active", "minor_status": "adult",
            **over}


def _seed(db, client):
    db.barns.insert_many([{"id": BARN, "name": "Edit Rule Barn", "status": "active", "timezone": "America/Denver"},
                          {"id": ELSEWHERE, "name": "Another Barn", "status": "active", "timezone": "America/Denver"}])
    db.users.insert_many([_person(uid, **({"minor_status": "minor_13_to_17"} if uid == "er_minor" else {}))
                          for uid in PEOPLE])
    today = date.today()
    fifteen = today.replace(year=today.year - 15, day=1).isoformat()   # from today, never a fixed date
    db.student_profiles.insert_one({"id": "er_stu_minor", "barn_id": BARN, "full_name": "Minor", "birthdate": fifteen,
                                    "minor_status": "minor_13_to_17", "user_id": "er_minor", "status": "lesson_ready",
                                    "created_at": "2026-09-01T00:00:00+00:00"})
    linked = client.post("/api/student-profiles/er_stu_minor/guardian-links", headers=_headers("er_manager"),
                         json={"guardian_user_id": "er_guardian", "relationship": "parent", "is_primary": True})
    assert linked.status_code in (200, 201), linked.text

    def horse(horse_id, name, **more):
        return {"id": horse_id, "barn_id": BARN, "name": name, "status": "active", "discipline": "dressage", **more}
    # secondary_owner_ids is how a stored horse names a co-owner (core.leasee_grants.OWNER_LIST_FIELDS). The two Comets
    # are one horse entered twice, with the same owner. The owner took er_removed off the fenced horse. Management or a
    # trainer names the owner when adding a horse, and the create route takes any member of the barn, so staff keep
    # horses too. The screen's list of owners leaves out vets and farriers: those two keep one only through the API.
    db.horses.insert_many([
        horse("er_h_owned", "Owned", owner_id="er_owner", secondary_owner_ids=["er_co_owner"], rider_id="er_rider"),
        horse("er_h_minor", "Minor's", owner_id="er_minor"),
        horse("er_h_other", "Other's", owner_id="er_other_owner"),
        horse("er_h_kept", "Comet", owner_id="er_owner"),
        horse("er_h_gone", "comet", owner_id="er_owner"),
        horse("er_h_fenced", "Fenced", owner_id="er_owner", **{REMOVED_FIELD: ["er_removed"]}),
        horse("er_h_odd", "Odd", owner_id="er_odd_manager"),
        *(horse(f"er_h_of_{uid}", f"Kept by {uid}", owner_id=uid) for uid in OWNERS_IN_OTHER_ROLES),
    ])


def _edit(client, uid, horse="er_h_owned", **body):
    return client.patch(f"/api/horses/{horse}", headers=_headers(uid), json=body or {"discipline": "jumping"})


def _discipline(db, horse="er_h_owned"):
    return db.horses.find_one({"id": horse})["discipline"]


# ---- the rule: who may edit ----

@pytest.mark.parametrize("uid", MANAGEMENT + ["er_trainer"])
def test_barn_management_and_a_trainer_edit_a_horse_they_do_not_own(client, isolated_app_database, uid):
    db = isolated_app_database
    _seed(db, client)
    saved = _edit(client, uid)
    assert saved.status_code == 200, saved.text
    assert saved.json()["discipline"] == "jumping" and _discipline(db) == "jumping"


@pytest.mark.parametrize("uid, horse", [("er_owner", "er_h_owned"), ("er_co_owner", "er_h_owned"),
                                        ("er_guardian", "er_h_minor")],
                         ids=["the owner", "a co-owner", "a minor owner's guardian"])
def test_someone_who_may_write_as_the_owner_edits_the_horse(client, isolated_app_database, uid, horse):
    db = isolated_app_database
    _seed(db, client)
    saved = _edit(client, uid, horse)
    assert saved.status_code == 200, saved.text
    assert _discipline(db, horse) == "jumping"


@pytest.mark.parametrize("uid, horse", [("er_groom", "er_h_owned"), ("er_student", "er_h_owned"),
                                        ("er_vet", "er_h_owned"), ("er_farrier", "er_h_owned"),
                                        ("er_other_owner", "er_h_owned"), ("er_rider", "er_h_owned"),
                                        ("er_stranger", "er_h_minor"), ("er_guardian", "er_h_owned")],
                         ids=["a groom", "a working student", "a vet", "a farrier", "another horse's owner",
                              "the horse's rider",
                              "a parent with no tie to the horse", "a guardian on a horse their child does not own"])
def test_anyone_else_is_refused_with_the_routes_sentence_and_nothing_is_written(
        client, isolated_app_database, uid, horse):
    db = isolated_app_database
    _seed(db, client)
    refused = _edit(client, uid, horse)
    assert refused.status_code == 403, refused.text
    assert refused.json()["detail"] == REFUSED
    assert _discipline(db, horse) == "dressage"


def test_a_minor_owner_is_refused_and_told_why(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    refused = _edit(client, "er_minor", "er_h_minor")
    assert refused.status_code == 403, refused.text
    assert refused.json()["detail"] == MINOR_OWNER_MESSAGE
    assert _discipline(db, "er_h_minor") == "dressage"


@pytest.mark.parametrize("uid", MANAGEMENT)
def test_management_sets_an_assignment_field(client, isolated_app_database, uid):
    db = isolated_app_database
    _seed(db, client)
    saved = _edit(client, uid, trainer_id="er_trainer")
    assert saved.status_code == 200, saved.text
    assert db.horses.find_one({"id": "er_h_owned"})["trainer_id"] == "er_trainer"


@pytest.mark.parametrize("uid, horse", [("er_trainer", "er_h_owned"), ("er_owner", "er_h_owned"),
                                        ("er_co_owner", "er_h_owned"), ("er_guardian", "er_h_minor")],
                         ids=["a trainer", "the owner", "a co-owner", "a minor owner's guardian"])
def test_someone_who_edits_without_being_management_is_refused_an_assignment_field(
        client, isolated_app_database, uid, horse):
    db = isolated_app_database
    _seed(db, client)
    refused = _edit(client, uid, horse, trainer_id="er_trainer")
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"] == "These fields cannot be changed here: trainer_id"
    assert "trainer_id" not in db.horses.find_one({"id": horse})


@pytest.mark.parametrize("uid", OWNERS_IN_OTHER_ROLES,
                         ids=["a groom", "a working student", "a vet", "a farrier", "a rider"])
def test_someone_in_another_role_who_owns_a_horse_edits_it_without_the_assignment_fields(
        client, isolated_app_database, uid):
    """They edit as the owner, and the assignment fields stay management's."""
    db = isolated_app_database
    _seed(db, client)
    horse = f"er_h_of_{uid}"
    saved = _edit(client, uid, horse)
    assert saved.status_code == 200, saved.text
    assert _discipline(db, horse) == "jumping"
    refused = _edit(client, uid, horse, trainer_id="er_trainer")
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"] == "These fields cannot be changed here: trainer_id"
    assert "trainer_id" not in db.horses.find_one({"id": horse})


def test_the_horses_lessee_is_refused(client, isolated_app_database):
    """A lease gives its holder the horse to read and to ask about. It does not make them an owner. The owner grants
    it through its route; it starts at once while ``lease_agreement_activation`` is off, which is its default."""
    db = isolated_app_database
    _seed(db, client)
    leased = client.post("/api/horses/er_h_owned/leasee-grants", headers=_headers("er_owner"),
                         json={"user_id": "er_other_owner"})
    assert leased.status_code == 200, leased.text
    assert leased.json()["grant"]["status"] == "active"
    assert db.horses.find_one({"id": "er_h_owned"})[LESSEE_FIELD] == ["er_other_owner"]
    refused = _edit(client, "er_other_owner")
    assert refused.status_code == 403, refused.text
    assert refused.json()["detail"] == REFUSED
    assert _discipline(db) == "dressage"


def test_someone_management_names_as_the_horses_trainer_is_not_thereby_an_editor(client, isolated_app_database):
    """``trainer_id`` takes the id management sends. Being named there is not being a trainer."""
    db = isolated_app_database
    _seed(db, client)
    assert _edit(client, "er_manager", trainer_id="er_groom").status_code == 200
    assert db.horses.find_one({"id": "er_h_owned"})["trainer_id"] == "er_groom"
    refused = _edit(client, "er_groom")
    assert refused.status_code == 403, refused.text
    assert refused.json()["detail"] == REFUSED
    assert _discipline(db) == "dressage"


def test_the_trainer_a_horse_names_does_not_set_an_assignment_field(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    assert _edit(client, "er_manager", trainer_id="er_trainer").status_code == 200
    assert db.horses.find_one({"id": "er_h_owned"})["trainer_id"] == "er_trainer"
    refused = _edit(client, "er_trainer", rider_id="er_groom")
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"] == "These fields cannot be changed here: rider_id"
    assert db.horses.find_one({"id": "er_h_owned"})["rider_id"] == "er_rider"


def test_the_owner_a_transfer_note_names_is_not_yet_an_editor(client, isolated_app_database):
    """A transfer note puts the incoming owner in ``pending_owner_id``. Until it completes, they own nothing."""
    db = isolated_app_database
    _seed(db, client)
    noted = client.post("/api/horses/er_h_owned/transfer", headers=_headers("er_manager"),
                        json={"to_owner_id": "er_other_owner", "reason": "Sale agreed"})
    assert noted.status_code == 200, noted.text
    assert db.horses.find_one({"id": "er_h_owned"})["pending_owner_id"] == "er_other_owner"
    refused = _edit(client, "er_other_owner")
    assert refused.status_code == 403, refused.text
    assert refused.json()["detail"] == REFUSED
    assert _discipline(db) == "dressage"


def test_someone_the_owner_lets_view_the_horses_ledger_is_refused(client, isolated_app_database):
    """A ledger viewing grant puts its holder in the horse's ``ledger_viewer_user_ids``. Written here as that list
    alone, without the grant behind it."""
    db = isolated_app_database
    _seed(db, client)
    db.horses.update_one({"id": "er_h_owned"}, {"$set": {VIEWER_FIELD: ["er_stranger"]}})
    refused = _edit(client, "er_stranger")
    assert refused.status_code == 403, refused.text
    assert refused.json()["detail"] == REFUSED
    assert _discipline(db) == "dressage"


ASSIGNMENTS = {"trainer_id": "er_trainer", "rider_id": "er_groom", "status": "rehab", "wellness_score": 71}


@pytest.mark.parametrize("field", sorted(ASSIGNMENTS))
def test_each_assignment_field_is_managements_alone(client, isolated_app_database, field):
    db = isolated_app_database
    _seed(db, client)
    before = db.horses.find_one({"id": "er_h_owned"}).get(field)
    assert before != ASSIGNMENTS[field]
    for uid in ("er_trainer", "er_owner"):
        refused = _edit(client, uid, **{field: ASSIGNMENTS[field]})
        assert refused.status_code == 422, (uid, refused.text)
        assert refused.json()["detail"] == f"These fields cannot be changed here: {field}"
        assert db.horses.find_one({"id": "er_h_owned"}).get(field) == before
    saved = _edit(client, "er_manager", **{field: ASSIGNMENTS[field]})
    assert saved.status_code == 200, saved.text
    assert db.horses.find_one({"id": "er_h_owned"})[field] == ASSIGNMENTS[field]


def test_a_stored_role_is_compared_as_it_is_written(client, isolated_app_database):
    """An account whose role is "Barn_Manager" or "Trainer" is not management or a trainer here, and never has been.
    It edits a horse only as that horse's owner, and then without the assignment fields."""
    db = isolated_app_database
    _seed(db, client)
    for uid in ("er_odd_manager", "er_odd_trainer"):
        refused = _edit(client, uid)
        assert refused.status_code == 403, refused.text
        assert refused.json()["detail"] == REFUSED
    assert _discipline(db) == "dressage"
    assert _edit(client, "er_odd_manager", "er_h_odd").status_code == 200
    refused = _edit(client, "er_odd_manager", "er_h_odd", trainer_id="er_trainer")
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"] == "These fields cannot be changed here: trainer_id"


# ---- an edit that carries a request id and base (FF-06-R010) ----

def test_the_answer_is_the_same_when_the_edit_carries_a_request_id(client, isolated_app_database):
    """The guarded write checks what changed, never who is asking: the rule in front of it is what refuses."""
    db = isolated_app_database
    _seed(db, client)
    refused = _edit(client, "er_groom", **GUARDED)
    assert refused.status_code == 403, refused.text
    assert refused.json()["detail"] == REFUSED
    assert _discipline(db) == "dressage"
    saved = _edit(client, "er_manager", **GUARDED)
    assert saved.status_code == 200, saved.text
    assert _discipline(db) == "jumping"


def test_who_may_edit_is_decided_before_the_write_controls_are_read(client, isolated_app_database):
    """A request id that is not one is a 422 for someone who may edit; someone who may not is told that instead."""
    db = isolated_app_database
    _seed(db, client)
    assert _edit(client, "er_manager", **NOT_A_REQUEST_ID).status_code == 422
    refused = _edit(client, "er_groom", **NOT_A_REQUEST_ID)
    assert refused.status_code == 403, refused.text
    assert refused.json()["detail"] == REFUSED
    assert _discipline(db) == "dressage"


# ---- a merged profile ----

EDITORS_OF_COMET = ["er_manager", "er_trainer", "er_owner"]
UNREADABLE = {"a field nobody may set here": NOBODYS_FIELD, "a request id that is not one": NOT_A_REQUEST_ID}


def _merge(client, db):
    done = client.post("/api/horses/er_h_kept/merge", headers=_headers("er_admin"),
                       json={"source_horse_id": "er_h_gone", "reason": "Entered twice"})
    assert done.status_code == 200, done.text
    assert db.horses.find_one({"id": "er_h_gone"})["lifecycle_state"] == "merged"


@pytest.mark.parametrize("uid", MANAGEMENT + ["er_trainer", "er_owner"])
def test_a_merged_profile_is_refused_to_someone_who_may_edit(client, isolated_app_database, uid):
    db = isolated_app_database
    _seed(db, client)
    _merge(client, db)
    refused = _edit(client, uid, "er_h_gone")
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"] == MERGED
    assert _discipline(db, "er_h_gone") == "dressage"


@pytest.mark.parametrize("uid, body", [(uid, body) for uid in EDITORS_OF_COMET for body in UNREADABLE.values()],
                         ids=[f"{uid} with {label}" for uid in EDITORS_OF_COMET for label in UNREADABLE])
def test_a_merged_profile_is_refused_before_its_fields_or_write_controls_are_read(
        client, isolated_app_database, uid, body):
    """Each body is a 422 on a live profile; on a merged one the answer is still that it was merged."""
    db = isolated_app_database
    _seed(db, client)
    assert _edit(client, uid, "er_h_kept", **body).status_code == 422
    _merge(client, db)
    refused = _edit(client, uid, "er_h_gone", **body)
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"] == MERGED


@pytest.mark.parametrize("uid", EDITORS_OF_COMET)
def test_a_merged_profile_is_refused_when_the_edit_carries_a_request_id(client, isolated_app_database, uid):
    db = isolated_app_database
    _seed(db, client)
    _merge(client, db)
    refused = _edit(client, uid, "er_h_gone", **GUARDED)
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"] == MERGED
    assert _discipline(db, "er_h_gone") == "dressage"


def test_someone_who_may_not_edit_is_told_that_first_on_a_merged_profile(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    _merge(client, db)
    refused = _edit(client, "er_groom", "er_h_gone")
    assert refused.status_code == 403, refused.text
    assert refused.json()["detail"] == REFUSED


@pytest.mark.parametrize("path, body", [("corrections", {"reason": "Checked", "updates": {"breed": "Arabian"}}),
                                        ("passport", {"passport_number": "P-1"})],
                         ids=["a correction", "a passport write"])
def test_the_other_writes_to_a_merged_profile_are_refused_in_the_same_words(client, isolated_app_database, path, body):
    db = isolated_app_database
    _seed(db, client)
    _merge(client, db)
    refused = client.post(f"/api/horses/er_h_gone/{path}", headers=_headers("er_admin"), json=body)
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"] == MERGED


# ---- what stands before the rule ----

def test_no_session_is_refused(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    assert client.patch("/api/horses/er_h_owned", json={"discipline": "jumping"}).status_code == 401
    assert _discipline(db) == "dressage"


@pytest.mark.parametrize("uid, body", [("er_outsider", {}), ("er_outsider", NOBODYS_FIELD), ("er_far_groom", {})],
                         ids=["a manager", "a manager sending a field nobody may set", "a groom"])
def test_a_horse_in_another_barn_is_not_found(client, isolated_app_database, uid, body):
    """Not found, whoever asks and whatever they send: nothing says the horse exists."""
    db = isolated_app_database
    _seed(db, client)
    missing = _edit(client, uid, **body)
    assert missing.status_code == 404, missing.text
    assert missing.json()["detail"] == "Horse not found"
    assert _discipline(db) == "dressage"


@pytest.mark.parametrize("body", [{}, NOBODYS_FIELD], ids=["an edit", "a field nobody may set"])
def test_a_horse_the_person_was_removed_from_is_not_found(client, isolated_app_database, body):
    """The owner took this manager off the horse (horse_scope's fence). To them it is not there; to another manager
    it is."""
    db = isolated_app_database
    _seed(db, client)
    missing = _edit(client, "er_removed", "er_h_fenced", **body)
    assert missing.status_code == 404, missing.text
    assert missing.json()["detail"] == "Horse not found"
    assert _discipline(db, "er_h_fenced") == "dressage"
    assert _edit(client, "er_manager", "er_h_fenced").status_code == 200


def test_a_disabled_facility_refuses_the_edit(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    db.barns.update_one({"id": BARN}, {"$set": {"status": "disabled"}})
    refused = _edit(client, "er_manager")
    assert refused.status_code == 403, refused.text
    assert refused.json()["detail"] == "Facility unavailable"
    assert _discipline(db) == "dressage"


def test_a_limited_trial_owner_is_refused_once_the_window_closes_before_the_horse_is_looked_for(
        client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    signed = client.post("/api/auth/signup", json={
        "email": f"edit_rule_{uuid.uuid4().hex[:10]}@example.com", "password": "longenough1",
        "full_name": "Pat Prospect", "phone": "555-0100", "country": "US", "state": "KY", "accept_terms": True,
        "accept_privacy": True, "profile_type": "prospective_horse_owner",
        "profile": {"ownership_interest": "A schoolmaster for second level"}})
    assert signed.status_code == 200, signed.text
    auth = {"Authorization": f"Bearer {signed.json()['token']}"}
    made = client.post("/api/horses", headers=auth, json={"name": "Bella"})
    assert made.status_code == 200, made.text
    horse_id = made.json()["id"]
    assert client.patch(f"/api/horses/{horse_id}", headers=auth, json={"discipline": "dressage"}).status_code == 200

    later = datetime.now(timezone.utc) + timedelta(days=8)   # the window is seven days from sign-up
    monkeypatch.setattr("core.limited_trial.now_utc", lambda: later)
    for target in (horse_id, "no_such_horse"):
        refused = client.patch(f"/api/horses/{target}", headers=auth, json={"discipline": "jumping"})
        assert refused.status_code == 402, refused.text
        assert refused.json()["detail"]["code"] == "limited_trial_expired"
    assert db.horses.find_one({"id": horse_id})["discipline"] == "dressage"


# ---- the rule and its helper, asked directly ----

# The other eight values of routes.auth.ROLES, two more that barn_scope names, three of the four the rule names
# spelled or spaced another way, and None.
OTHER_ROLES = ["groom", "working_student", "horse_owner", "rider", "parent", "veterinarian", "farrier",
               "service_provider", "vet", "staff", "Trainer", " trainer", "trainer ", "Barn_Manager", "barn_manager ",
               "ADMIN", " admin", None]


def _role_id(role):
    if role is None:
        return "no role"
    if role != role.lstrip():
        return role.strip() + " with a leading space"
    return role.strip() + " with a trailing space" if role != role.rstrip() else role


OTHER_ROLE_IDS = [_role_id(role) for role in OTHER_ROLES]


def _ask(user, horse_id="er_h_owned"):
    """``require_profile_edit`` for this person and the stored horse, on the application's own database."""
    async def ask():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            db = mongo[os.environ["DB_NAME"]]
            horse = await db.horses.find_one({"id": horse_id}, {"_id": 0})
            await horse_profile_writes.require_profile_edit(db, user, horse)
        finally:
            mongo.close()
    asyncio.run(ask())


@pytest.mark.parametrize("role", OTHER_ROLES, ids=OTHER_ROLE_IDS)
def test_no_other_role_edits_by_role(client, isolated_app_database, role):
    """The rule names four roles, as written. Anyone in another must be the owner. Only the role is in question here,
    so the horse is read plainly and the person is not stored."""
    _seed(isolated_app_database, client)
    with pytest.raises(HTTPException) as refused:
        _ask({"id": "er_nobody", "role": role, "barn_id": BARN})
    assert (refused.value.status_code, refused.value.detail) == (403, REFUSED)


def test_the_rule_does_not_look_at_the_barn(client, isolated_app_database):
    """What the rule leaves to its caller, stated as a test: a manager of another barn, handed this horse, is not
    refused here. PATCH never hands it over (``test_a_horse_in_another_barn_is_not_found``); another caller must read
    the horse through ``horse_read_filter`` too."""
    _seed(isolated_app_database, client)
    _ask({"id": "er_outsider", "role": "barn_manager", "barn_id": ELSEWHERE})   # returns: it is not refused here


def test_an_account_with_no_role_is_not_management_and_must_be_the_owner(client, isolated_app_database):
    _seed(isolated_app_database, client)
    assert horse_profile_writes.edits_as_manager({}) is False
    with pytest.raises(HTTPException) as refused:
        _ask({"id": "er_nobody", "barn_id": BARN})
    assert (refused.value.status_code, refused.value.detail) == (403, REFUSED)


@pytest.mark.parametrize("role", OTHER_ROLES + ["trainer"], ids=OTHER_ROLE_IDS + ["trainer"])
def test_only_barn_management_edits_as_a_manager(role):
    assert horse_profile_writes.edits_as_manager({"role": role}) is False


@pytest.mark.parametrize("role", ["admin", "barn_owner", "barn_manager"])
def test_barn_management_edits_as_a_manager(role):
    assert horse_profile_writes.edits_as_manager({"role": role}) is True


def test_barn_management_is_the_three_roles_the_route_held():
    """``edits_as_manager`` reads barn_scope's set, which other features read too. A role added there would edit every
    horse in its barn and set the assignment fields: this test fails when that happens."""
    assert horse_profile_writes.BARN_MANAGEMENT_ROLES == {"admin", "barn_owner", "barn_manager"}
