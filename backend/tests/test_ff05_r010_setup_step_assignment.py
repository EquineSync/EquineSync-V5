"""FF-05-R010 (founder C86): an assignment is an explicit record, never adds authority, and personal setup can't be handed
over. Behind HLC_FEATURES=setup_step_assignment. In-process, on the real app and its database."""
from __future__ import annotations

import pytest

from core import hlc_features
from core.auth import create_token

BARN = "barn_r010"
OWNER, MANAGER, TRAINER, HORSE_OWNER = "r010_owner", "r010_manager", "r010_trainer", "r010_horse_owner"
URL = "/api/onboarding/assignments"


def _headers(uid, role, barn=BARN):
    return {"Authorization": f"Bearer {create_token(uid, role, barn)}"}


def _owner(): return _headers(OWNER, "barn_owner")


@pytest.fixture(autouse=True)
def switched_on(monkeypatch):
    monkeypatch.setenv(hlc_features.ENV_VAR, "setup_step_assignment")


def _seed(db):
    db.barns.insert_one({"id": BARN, "name": "R010 Barn", "status": "active"})
    for uid, role in ((OWNER, "barn_owner"), (MANAGER, "barn_manager"), (TRAINER, "trainer"), (HORSE_OWNER, "horse_owner")):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active", "minor_status": "adult"})


def test_nothing_is_reachable_with_the_switch_off(client, isolated_app_database, monkeypatch):
    _seed(isolated_app_database)
    monkeypatch.delenv(hlc_features.ENV_VAR, raising=False)
    assert client.get(URL, headers=_owner()).status_code == 404
    assert client.put(f"{URL}/horses", json={"assignee_user_id": MANAGER}, headers=_owner()).status_code == 404


def test_an_assignment_is_recorded_shown_told_and_audited(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    assert client.get(URL, headers=_owner()).json()["assignments"] == []   # a role alone is not an assignment
    response = client.put(f"{URL}/horses", json={"assignee_user_id": MANAGER}, headers=_owner())
    assert response.status_code == 200, response.text
    row = response.json()["assignments"][0]
    assert (row["step_id"], row["assignee_user_id"]) == ("horses", MANAGER)
    told = db.notifications.find_one({"user_id": MANAGER, "event_type": "setup_step.assigned"})
    assert told["link"] == "/setup/facility" and "Horse Profiles" in told["title"] and told["barn_id"] == BARN
    assert client.get(URL, headers=_headers(MANAGER, "barn_manager")).json()["assignments"][0]["step_id"] == "horses"
    assert client.put(f"{URL}/horses", json={"assignee_user_id": OWNER}, headers=_owner()).json()["assignments"][0]["assignee_user_id"] == OWNER
    assert db.setup_step_assignments.count_documents({"barn_id": BARN}) == 1   # one holder per step
    assert client.delete(f"{URL}/horses", headers=_owner()).json()["assignments"] == []


def test_it_never_adds_authority(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    for person in (TRAINER, HORSE_OWNER, "nobody"):
        refused = client.put(f"{URL}/horses", json={"assignee_user_id": person}, headers=_owner())
        assert refused.status_code == 422 and refused.json()["detail"]["code"] == "assignee_not_allowed"
    assert {p["id"] for p in client.get(URL, headers=_owner()).json()["people"]} == {OWNER, MANAGER}
    # A record written for someone without the role opens nothing: the setup routes go by role.
    db.setup_step_assignments.insert_one({"_id": f"{BARN}:locations", "barn_id": BARN, "step_id": "locations", "assignee_user_id": TRAINER})
    trainer = _headers(TRAINER, "trainer")
    assert client.post("/api/locations", json={"type": "stall", "name": "A1"}, headers=trainer).status_code == 403
    assert client.get(URL, headers=trainer).status_code == 403


def test_only_the_barns_setup_roles_assign(client, isolated_app_database):
    _seed(isolated_app_database)
    for uid, role in ((TRAINER, "trainer"), (HORSE_OWNER, "horse_owner")):
        assert client.put(f"{URL}/horses", json={"assignee_user_id": OWNER}, headers=_headers(uid, role)).status_code == 403


@pytest.mark.parametrize("step", ["review", "schedules", "horse_editor", "owner_intake"])
def test_launching_and_personal_setup_cannot_be_handed_over(client, isolated_app_database, step):
    _seed(isolated_app_database)
    refused = client.put(f"{URL}/{step}", json={"assignee_user_id": MANAGER}, headers=_owner())
    assert refused.status_code == 422 and refused.json()["detail"]["code"] == "step_not_assignable"


def test_someone_who_loses_the_role_reads_as_unassigned(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    client.put(f"{URL}/horses", json={"assignee_user_id": MANAGER}, headers=_owner())
    db.users.update_one({"id": MANAGER}, {"$set": {"role": "groom"}})
    assert client.get(URL, headers=_owner()).json()["assignments"] == []


def test_a_manager_here_by_a_membership_can_be_given_a_step(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.users.insert_one({"id": "r010_guest", "email": "guest@example.test", "full_name": "Guest", "role": "groom", "barn_id": "barn_home",
                         "email_verified": True, "account_status": "active", "role_status": "active", "minor_status": "adult"})
    db.account_memberships.insert_one({"user_id": "r010_guest", "barn_id": BARN, "account_type": "facility", "membership_status": "active",
                                       "role": "barn_manager", "role_status": "active"})
    assert client.put(f"{URL}/inventory", json={"assignee_user_id": "r010_guest"}, headers=_owner()).status_code == 200


def test_readiness_says_who_has_a_step(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    client.put(f"{URL}/horses", json={"assignee_user_id": MANAGER}, headers=_owner())
    readiness = client.get("/api/onboarding/readiness", headers=_owner()).json()
    steps = {step["id"]: step for step in readiness["required_steps"]}
    assert steps["horses"]["assigned_to"] == MANAGER and "assigned_to" not in steps["locations"]


def test_clearing_nothing_is_not_an_event(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    assert client.delete(f"{URL}/horses", headers=_owner()).status_code == 200
    assert db.audit_log.count_documents({"action": "setup_step.unassigned"}) == 0


def test_a_manager_acting_at_their_second_barn_works_on_that_barn(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.barns.insert_one({"id": "barn_home", "name": "Home", "status": "active"})
    db.users.insert_one({"id": "r010_guest", "email": "guest2@example.test", "full_name": "Guest", "role": "groom", "barn_id": "barn_home",
                         "email_verified": True, "account_status": "active", "role_status": "active", "minor_status": "adult"})
    db.account_memberships.insert_one({"id": "am-g", "user_id": "r010_guest", "barn_id": BARN, "account_id": BARN, "account_type": "facility",
                                       "membership_status": "active", "role": "barn_manager", "role_status": "active"})
    headers = {**_headers("r010_guest", "groom", "barn_home"), "X-Active-Barn": BARN}
    response = client.put(f"{URL}/horses", json={"assignee_user_id": MANAGER}, headers=headers)
    assert response.status_code == 200, response.text
    assert db.setup_step_assignments.find_one({"barn_id": BARN, "step_id": "horses"})
    assert client.get(URL, headers=_headers("r010_guest", "groom", "barn_home")).status_code == 403   # at home, a groom
