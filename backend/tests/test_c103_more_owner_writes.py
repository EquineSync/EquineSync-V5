"""C103 and C104, continued: stays, life facts, provider declines, access grants, and who can be named as an owner."""
from __future__ import annotations

import pytest

from core import hlc_features, horse_life_facts as life
from core import leasee_grants as owners
from core.auth import create_token
from routes import horse_stays as stay_routes

BARN = "barn_c103b"


def _headers(uid, role="horse_owner"):
    return {"Authorization": f"Bearer {create_token(uid, role, BARN)}"}


def _person(uid, role="horse_owner", **over):
    return {"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN, "email_verified": True,
            "account_status": "active", "role_status": "active", **over}


@pytest.fixture(autouse=True)
def switched_on(monkeypatch):
    monkeypatch.setenv(hlc_features.ENV_VAR, f"{stay_routes.FEATURE},{life.FEATURE}")


def _seed(db, client):
    db.barns.insert_one({"id": BARN, "name": "C103 B", "status": "active", "timezone": "America/Denver"})
    db.users.insert_many([_person("minor", minor_status="minor_13_to_17"), _person("adult", minor_status="adult"), _person("said_unknown", minor_status="unknown"),
                          _person("no_age", "rider"), _person("manager", "barn_manager", minor_status="adult"),
                          _person("guardian", "parent", minor_status="adult"), _person("stranger", "parent", minor_status="adult")])
    db.student_profiles.insert_one({"id": "stu_minor", "barn_id": BARN, "full_name": "Minor", "birthdate": "2011-05-01", "minor_status": "minor_13_17",
                                    "user_id": "minor", "status": "lesson_ready", "created_at": "2026-09-01T00:00:00+00:00"})
    linked = client.post("/api/student-profiles/stu_minor/guardian-links", headers=_headers("manager", "barn_manager"),
                         json={"guardian_user_id": "guardian", "relationship": "parent", "is_primary": True})
    assert linked.status_code in (200, 201), linked.text
    db.horses.insert_many([{"id": "h_minor", "barn_id": BARN, "name": "Minor's", "status": "active", "owner_id": "minor"},
                           {"id": "h_adult", "barn_id": BARN, "name": "Adult's", "status": "active", "owner_id": "adult"}])


def _end_link(db):
    db.guardian_links.update_many({"guardian_user_id": "guardian"}, {"$set": {"status": "revoked"}})


def _departure(client, uid, role, horse="h_minor", request_id="c103-stay-0001"):
    return client.post("/api/horse-stays", headers=_headers(uid, role), json={
        "horse_id": horse, "kind": "departure", "request_id": request_id, "departure_type": "physical_departure", "planned_date": "2030-06-03"})


def test_a_minor_reads_a_departure_and_cant_plan_or_change_one(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    assert _departure(client, "minor", "horse_owner").status_code == 403
    made = _departure(client, "manager", "barn_manager")
    assert made.status_code in (200, 201), made.text
    stay = made.json()
    read = client.get(f"/api/horse-stays/{stay['id']}", headers=_headers("minor"))
    assert read.status_code == 200
    seen = read.json()
    items = [i for stage in seen["stages"] for i in stage["items"]]
    assert items and seen["my_roles"] == ["owner"] and list(seen["role_views"]) == ["owner"]   # the same items an owner reads
    assert seen["can_change_plan"] is False and not [i["key"] for i in items if i["can_update"]]
    as_manager = client.get(f"/api/horse-stays/{stay['id']}", headers=_headers("manager", "barn_manager")).json()
    assert as_manager["can_change_plan"] is True
    changed = client.post(f"/api/horse-stays/{stay['id']}/plan", headers=_headers("minor"), json={"request_id": "c103-plan-0001", "version": stay["version"], "planned_date": "2030-07-01"})
    assert changed.status_code == 403


def test_a_guardian_plans_a_departure_and_sees_the_case(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    made = _departure(client, "guardian", "parent")
    assert made.status_code in (200, 201), made.text
    listed = client.get("/api/horse-stays", headers=_headers("guardian", "parent"))
    rows = listed.json()["items"] if isinstance(listed.json(), dict) else listed.json()
    assert [row["id"] for row in rows] == [made.json()["id"]]
    assert made.json()["can_change_plan"] is True   # they hold the owner's place
    assert _departure(client, "stranger", "parent", request_id="c103-stay-0002").status_code == 404
    _end_link(db)
    assert client.get(f"/api/horse-stays/{made.json()['id']}", headers=_headers("guardian", "parent")).status_code == 404


def _fact(client, uid, role, horse="h_minor", request_id="c103-fact-0001"):
    return client.post(f"/api/horses/{horse}/life-facts", headers=_headers(uid, role), json={
        "request_id": request_id, "event": "retirement", "source": "reported", "asserted_date": "2024", "source_detail": "Told in person"})


def test_a_minor_reads_life_facts_and_records_none_and_their_guardian_records(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    read = client.get("/api/horses/h_minor/life-facts", headers=_headers("minor"))
    assert read.status_code == 200 and read.json()["can_record"] is False
    assert _fact(client, "minor", "horse_owner").status_code == 403
    assert client.get("/api/horses/h_minor/life-facts", headers=_headers("guardian", "parent")).json()["can_record"] is True
    done = _fact(client, "guardian", "parent")
    assert done.status_code in (200, 201), done.text
    assert _fact(client, "stranger", "parent", request_id="c103-fact-0002").status_code == 404
    assert _fact(client, "adult", "horse_owner", horse="h_adult", request_id="c103-fact-0003").status_code in (200, 201)


def test_the_capability_table_says_what_the_routes_do(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    rows = client.get("/api/horses/h_minor/identity-capabilities", headers=_headers("minor")).json()["actions"]
    yours = {r["action"]: r["available_to_you"] for r in rows}
    assert yours["ownership_transfer"] is False and yours["life_events"] is False
    table = client.get("/api/horses/h_minor/identity-capabilities", headers=_headers("manager", "barn_manager")).json()["actions"]
    assert {r["action"]: r["available_to_you"] for r in table}["life_events"] is True


def test_a_minor_cant_decline_a_provider_and_an_adult_can(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    db.provider_client_requests.insert_many([{"id": "r_minor", "owner_user_id": "minor", "provider_user_id": "p", "status": "pending"},
                                             {"id": "r_adult", "owner_user_id": "adult", "provider_user_id": "p", "status": "pending"}])
    assert client.post("/api/me/client-requests/r_minor/decline", headers=_headers("minor"), json={}).status_code == 403
    assert db.provider_client_requests.find_one({"id": "r_minor"})["status"] == "pending"
    assert client.post("/api/me/client-requests/r_adult/decline", headers=_headers("adult"), json={}).status_code != 403


def test_nobody_names_a_minor_as_a_horses_owner(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    own = client.post("/api/horses", headers=_headers("minor"), json={"name": "Mine"})
    assert own.status_code == 403 and "guardian" in own.json()["detail"]
    named = client.post("/api/horses", headers=_headers("manager", "barn_manager"), json={"name": "Theirs", "owner_id": "minor"})
    assert named.status_code == 409 and "Set their guardian as the owner" in named.json()["detail"]
    assert db.horses.count_documents({"name": {"$in": ["Mine", "Theirs"]}}) == 0
    fine = client.post("/api/horses", headers=_headers("manager", "barn_manager"), json={"name": "Guardian's", "owner_id": "guardian"})
    assert fine.status_code in (200, 201), fine.text


def test_a_management_transfer_cant_name_a_minor(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    refused = client.post("/api/horses/h_adult/transfer", headers=_headers("manager", "barn_manager"), json={"to_owner_id": "minor", "reason": "Sold", "status": "completed"})
    assert refused.status_code == 409 and db.horses.find_one({"id": "h_adult"})["owner_id"] == "adult"


def test_an_owner_record_standing_for_a_minor_counts(client, isolated_app_database):
    import asyncio
    from motor.motor_asyncio import AsyncIOMotorClient
    db = isolated_app_database
    _seed(db, client)
    db.owners.insert_one({"id": "rec_minor", "barn_id": BARN, "full_name": "Minor", "user_id": "minor"})
    db.owners.insert_one({"id": "rec_none", "barn_id": BARN, "full_name": "Nobody linked"})
    db.owners.insert_one({"id": "rec_family", "barn_id": BARN, "full_name": "Family", "user_id": "adult", "user_ids": ["minor"]})

    async def go():
        motor = AsyncIOMotorClient(db.client.address[0], db.client.address[1], directConnection=True)
        try:
            return [await owners.names_a_minor(motor[db.name], i, BARN) for i in ("rec_minor", "rec_none", "adult", "rec_family")]
        finally:
            motor.close()

    assert asyncio.run(go()) == [True, False, False, False]   # an adult on the record stands


def test_a_guardian_grants_access_and_a_minor_doesnt(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    assert owners.GUARDIAN_GRANT_AUTHORITY_SCOPE == "RELATIONSHIP_ADMINISTRATION"
    seen = client.get("/api/horses/h_minor/ledger-access", headers=_headers("guardian", "parent"))
    assert seen.status_code == 200 and seen.json()["owner_controls"] is True
    assert client.get("/api/horses/h_minor/ledger-access", headers=_headers("minor")).json()["owner_controls"] is False
    _end_link(db)
    assert client.get("/api/horses/h_minor/ledger-access", headers=_headers("guardian", "parent")).status_code in (403, 404)


def test_an_explicit_unknown_age_doesnt_act_on_grants(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    db.horses.insert_one({"id": "h_unknown", "barn_id": BARN, "name": "Unknown", "status": "active", "owner_id": "said_unknown"})
    assert client.get("/api/horses/h_unknown/ledger-access", headers=_headers("said_unknown")).json()["owner_controls"] is False


def test_a_guardian_who_also_works_at_the_barn_holds_the_owners_place(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    db.users.update_one({"id": "guardian"}, {"$set": {"role": "groom"}})
    made = _departure(client, "guardian", "groom")
    assert made.status_code in (200, 201), made.text
    assert "owner" in made.json()["my_roles"] and "care_staff" in made.json()["my_roles"]


def test_a_guardian_is_told_about_a_departure_as_the_owner_is(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    assert _departure(client, "manager", "barn_manager").status_code in (200, 201)
    assert db.notifications.count_documents({"user_id": "guardian"}) >= 1
    assert db.notifications.count_documents({"user_id": "stranger"}) == 0


def test_a_guardian_reads_the_capability_table_for_the_horse(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    seen = client.get("/api/horses/h_minor/identity-capabilities", headers=_headers("guardian", "parent"))
    assert seen.status_code == 200 and {r["action"]: r["available_to_you"] for r in seen.json()["actions"]}["life_events"] is True


def test_a_refused_quick_add_leaves_the_form_free_to_try_again(client, isolated_app_database):
    """Quick Add claims a receipt first. A refusal that held it would leave the form pending, and a corrected retry refused."""
    db = isolated_app_database
    _seed(db, client)
    quick = lambda rid, body: client.post("/api/horses", headers={**_headers("manager", "barn_manager"), "X-Editor-Request-ID": rid}, json=body)
    refused = quick("req-c103-0001", {"name": "Theirs", "owner_id": "minor"})
    assert refused.status_code == 409 and "Set their guardian as the owner" in str(refused.json())
    assert db.quick_add_command_receipts.count_documents({}) == 0 and db.horses.count_documents({"name": "Theirs"}) == 0
    assert quick("req-c103-0001", {"name": "Theirs", "owner_id": "guardian"}).status_code in (200, 201)


def test_the_onboarding_command_refuses_before_its_receipt(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    body = {"request_id": "request-c103-1", "base_version": "new", "data": {"name": "Theirs", "owner_id": "minor"}}
    refused = client.post("/api/onboarding/commands/horses", headers=_headers("manager", "barn_manager"), json=body)
    assert refused.status_code == 409 and "Set their guardian as the owner" in str(refused.json())
    assert db.onboarding_command_receipts.count_documents({}) == 0
