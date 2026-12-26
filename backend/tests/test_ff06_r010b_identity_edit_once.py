"""FF-06-R010 (b): the owner's direct identity change is one intended effect. Sent with an operation id, the same change
sent again (a retry after a lost answer) answers as the saved change did and never changes the horse twice; the same id
with another change is refused. A change that meets a newer profile version keeps its 409's code and message (what an
older app copy matches and shows) and names the identity fields changed since, with their values now. An app copy that
sends no operation id is answered as before. In-process, on the real app and its database."""
from __future__ import annotations

import pytest

from core import hlc_features
from core.auth import create_token

BARN = "barn_r010b"
OWNER, TRAINER = "r010b_owner", "r010b_trainer"
URL = "/api/horses/h_comet/identity/edit"
CHANGED = "This horse changed while you were editing. Reload it and try again."


def _headers(user_id: str, role: str):
    return {"Authorization": f"Bearer {create_token(user_id, role, BARN)}"}


@pytest.fixture(autouse=True)
def switched_on(monkeypatch):
    monkeypatch.setenv(hlc_features.ENV_VAR, "identity_authority")


def _seed(db):
    db.barns.insert_one({"id": BARN, "name": "R010b Barn", "status": "active", "timezone": "America/Denver"})
    for uid, role in ((OWNER, "horse_owner"), (TRAINER, "trainer")):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active",
                             "minor_status": "adult"})
    db.horses.insert_one({"id": "h_comet", "barn_id": BARN, "name": "Comet", "status": "active", "breed": "Morgan",
                          "age": 9, "color": "bay", "profile_version": 3, "owner_id": OWNER, "primary_owner_id": OWNER})


def _edit(client, updates, *, version=3, operation_id=None):
    body = {"version": version, "updates": updates, "note": None}
    if operation_id:
        body["operation_id"] = operation_id
    return client.post(URL, json=body, headers=_headers(OWNER, "horse_owner"))


def _horse(db):
    return db.horses.find_one({"id": "h_comet"}, {"_id": 0})


def test_the_same_change_sent_again_answers_as_it_did_and_changes_the_horse_once(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    first = _edit(client, {"name": "Star"}, operation_id="op-star-1")
    assert first.status_code == 200, first.text
    again = _edit(client, {"name": "Star"}, operation_id="op-star-1")   # its answer was lost, so the app sends it again
    assert again.status_code == 200, again.text
    assert again.json() == first.json()
    assert db.horse_corrections.count_documents({"horse_id": "h_comet"}) == 1
    assert db.horse_lifecycle_events.count_documents({"horse_id": "h_comet"}) == 1
    assert _horse(db)["name"] == "Star" and _horse(db)["profile_version"] == 4


def test_the_same_operation_id_with_another_change_is_refused_and_changes_nothing(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    assert _edit(client, {"name": "Star"}, operation_id="op-star-2").status_code == 200
    other = _edit(client, {"name": "Nova"}, version=4, operation_id="op-star-2")
    assert other.status_code == 409, other.text
    assert other.json()["detail"]["code"] == "operation_id_reused"
    assert _horse(db)["name"] == "Star" and _horse(db)["profile_version"] == 4
    assert db.horse_corrections.count_documents({"horse_id": "h_comet"}) == 1


def test_a_change_that_meets_a_newer_version_names_the_identity_fields_changed_since(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    # Another change lands first (version 3 to 4), then a profile edit that changes no identity field (4 to 5).
    assert _edit(client, {"color": "grey"}).status_code == 200
    edited = client.patch("/api/horses/h_comet", json={"discipline": "Hunter"}, headers=_headers(TRAINER, "trainer"))
    assert edited.status_code == 200, edited.text
    stale = _edit(client, {"name": "Star"}, operation_id="op-star-3")   # read at version 3
    assert stale.status_code == 409, stale.text
    detail = stale.json()["detail"]
    assert detail["code"] == "horse_changed" and detail["message"] == CHANGED
    assert detail["changed_fields"] == ["color"]
    assert detail["current"] == {"color": "grey"}
    assert _horse(db)["name"] == "Comet"
    # Read again, the change saves.
    assert _edit(client, {"name": "Star"}, version=5, operation_id="op-star-4").status_code == 200
    assert _horse(db)["name"] == "Star"


def test_a_profile_edit_that_changed_no_identity_field_names_none(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    edited = client.patch("/api/horses/h_comet", json={"discipline": "Hunter"}, headers=_headers(TRAINER, "trainer"))
    assert edited.status_code == 200, edited.text
    stale = _edit(client, {"name": "Star"}, operation_id="op-star-5")
    assert stale.status_code == 409, stale.text
    detail = stale.json()["detail"]
    assert detail.get("code") == "horse_changed" and detail.get("message") == CHANGED
    assert detail["changed_fields"] == [] and detail["current"] == {}


def test_an_app_copy_that_sends_no_operation_id_is_answered_as_before(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    first = _edit(client, {"name": "Star"})
    assert first.status_code == 200, first.text
    assert first.json()["updates"] == {"name": "Star"}
    again = _edit(client, {"name": "Star"})   # with no id, a second send is a stale screen, as ever
    assert again.status_code == 409, again.text
    assert again.json()["detail"]["code"] == "horse_changed" and again.json()["detail"]["message"] == CHANGED
    assert db.horse_corrections.count_documents({"horse_id": "h_comet"}) == 1
    assert "operation_id" not in db.horse_corrections.find_one({"horse_id": "h_comet"})
