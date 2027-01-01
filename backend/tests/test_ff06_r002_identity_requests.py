"""FF-06-R002 (founder C83, C84; the lead's rulings, 4 Nov 2026): with an owner on file, barn management, a barn owner and a
trainer ask, and the owner side accepts or declines. A plain edit or a correction can't change identity. Behind
HLC_FEATURES=identity_authority. In-process, on the real app and its database."""
from __future__ import annotations

import pytest

from core import hlc_features
from core.auth import create_token

BARN = "barn_r002"
OWNER, ADMIN, TRAINER, RIDER = "r002_owner", "r002_admin", "r002_trainer", "r002_rider"
URL = "/api/horses/h_comet/identity"


def _headers(user_id, role):
    return {"Authorization": f"Bearer {create_token(user_id, role, BARN)}"}


def _owner(): return _headers(OWNER, "horse_owner")
def _admin(): return _headers(ADMIN, "admin")
def _trainer(): return _headers(TRAINER, "trainer")


@pytest.fixture(autouse=True)
def switched_on(monkeypatch):
    monkeypatch.setenv(hlc_features.ENV_VAR, "identity_authority")


def _seed(db, *, owner=OWNER):
    db.barns.insert_one({"id": BARN, "name": "R002 Barn", "status": "active", "timezone": "America/Denver"})
    for uid, role in ((OWNER, "horse_owner"), (ADMIN, "admin"), (TRAINER, "trainer"), (RIDER, "rider")):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active",
                             "minor_status": "adult"})
    owners = {"owner_id": owner, "primary_owner_id": owner} if owner else {}
    db.horses.insert_one({"id": "h_comet", "barn_id": BARN, "name": "Comet", "status": "active", "breed": "Morgan", "age": 9,
                          "microchip_number": "111", "profile_version": 3, **owners})


def _ask(client, headers, updates, reason="The registry paper says so"):
    return client.post(f"{URL}/requests", json={"updates": updates, "reason": reason}, headers=headers)


def _rid(response):
    assert response.status_code == 200, response.text
    return response.json()["id"]


def test_a_trainer_asks_and_the_owner_is_told_and_accepts(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    told = db.notifications.find_one({"user_id": OWNER, "event_type": "horse_identity.requested"})
    assert told and told["barn_id"] == BARN and told["link"] == "/owner/horses/h_comet"
    assert db.horses.find_one({"id": "h_comet"})["breed"] == "Morgan"   # nothing changes until the owner says so
    seen = client.get(f"{URL}/authority", headers=_owner()).json()["requests"]
    assert [row["id"] for row in seen] == [rid] and seen[0]["previous"] == {"breed": "Morgan"}

    accepted = client.post(f"{URL}/requests/{rid}/accept", json={}, headers=_owner())
    assert accepted.status_code == 200, accepted.text
    horse = db.horses.find_one({"id": "h_comet"})
    assert (horse["breed"], horse["profile_version"]) == ("Arabian", 4)
    assert db.horse_identity_requests.find_one({"id": rid})["status"] == "accepted"
    notes = db.horse_passports.find_one({"horse_id": "h_comet"})["identity_notes"]
    assert notes[0]["note"] == "The registry paper says so"
    row = db.horse_corrections.find_one({"horse_id": "h_comet"})
    assert row["request_id"] == rid and row["requester_user_id"] == TRAINER and row["created_by_user_id"] == OWNER
    items = client.get("/api/horses/h_comet/timeline", headers=_owner()).json()["items"]
    assert [e["payload_snapshot"]["title"] for e in items] == ["Changed by the owner, at the barn's request: breed"]
    assert db.notifications.find_one({"user_id": TRAINER, "event_type": "horse_identity.accepted"})


def test_declined_and_withdrawn_change_nothing_and_a_second_decision_is_refused(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    rid = _rid(_ask(client, _admin(), {"breed": "Arabian"}))
    declined = client.post(f"{URL}/requests/{rid}/decline", json={"note": "He is a Morgan"}, headers=_owner())
    assert declined.status_code == 200, declined.text
    assert db.horses.find_one({"id": "h_comet"})["breed"] == "Morgan"
    assert db.horse_identity_requests.find_one({"id": rid})["decision_note"] == "He is a Morgan"
    assert db.notifications.find_one({"user_id": ADMIN, "event_type": "horse_identity.declined"})
    assert client.post(f"{URL}/requests/{rid}/accept", json={}, headers=_owner()).status_code == 409

    second = _rid(_ask(client, _trainer(), {"age": 10}))
    assert client.post(f"{URL}/requests/{second}/withdraw", headers=_admin()).status_code == 403
    assert client.post(f"{URL}/requests/{second}/withdraw", headers=_trainer()).status_code == 200
    assert client.get(f"{URL}/authority", headers=_owner()).json()["requests"] == []


def test_only_the_owner_side_decides(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    for headers in (_admin(), _trainer()):
        assert client.post(f"{URL}/requests/{rid}/accept", json={}, headers=headers).status_code == 403
        assert client.post(f"{URL}/requests/{rid}/decline", json={}, headers=headers).status_code == 403
    assert client.post(f"{URL}/requests/{rid}/accept", json={}, headers=_headers(RIDER, "rider")).status_code == 404


def test_a_trainer_sees_only_their_own_requests_and_management_sees_all(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _rid(_ask(client, _admin(), {"color": "Bay"}))
    trainers = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    assert [r["id"] for r in client.get(f"{URL}/authority", headers=_trainer()).json()["requests"]] == [trainers]
    assert len(client.get(f"{URL}/authority", headers=_admin()).json()["requests"]) == 2


def test_a_request_needs_a_reason_a_change_and_one_open_request_per_field(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    assert _ask(client, _trainer(), {"breed": "Arabian"}, reason=" ").json()["detail"]["code"] == "identity_reason_required"
    assert _ask(client, _trainer(), {"breed": "Morgan"}).status_code == 422
    _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    again = _ask(client, _trainer(), {"breed": "Barb"})
    assert again.status_code == 409 and again.json()["detail"]["code"] == "identity_request_open"
    assert _ask(client, _admin(), {"breed": "Barb"}).status_code == 200   # someone else may ask
    assert _ask(client, _owner(), {"breed": "Barb"}).json()["detail"]["code"] == "identity_edit_directly"


def test_a_field_changed_since_the_request_is_not_replaced_unseen(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    assert client.post(f"{URL}/edit", json={"version": 3, "updates": {"breed": "Barb"}, "note": "Owner knows"}, headers=_owner()).status_code == 200
    stale = client.post(f"{URL}/requests/{rid}/accept", json={}, headers=_owner())
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "identity_request_stale"
    assert db.horses.find_one({"id": "h_comet"})["breed"] == "Barb"
    assert db.horse_identity_requests.find_one({"id": rid})["status"] == "stale"


def test_a_failed_note_leaves_the_request_open_and_the_horse_as_it_was(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    db.horse_passports.insert_one({"horse_id": "other", "barn_id": BARN, "identity_notes": [{"fields": ["breed"]}]})
    db.horse_passports.create_index("identity_notes.fields", unique=True, name="r002_note_clash")
    try:
        assert client.post(f"{URL}/requests/{rid}/accept", json={}, headers=_owner()).status_code == 409
        assert db.horses.find_one({"id": "h_comet"})["breed"] == "Morgan"
        assert db.horse_identity_requests.find_one({"id": rid})["status"] == "pending"
    finally:
        db.horse_passports.drop_index("r002_note_clash")


def test_a_plain_edit_cannot_change_identity_whoever_sends_it(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    for headers in (_admin(), _trainer(), _owner()):
        refused = client.patch("/api/horses/h_comet", json={"breed": "Arabian"}, headers=headers)
        assert refused.status_code == 409 and refused.json()["detail"]["code"] == "identity_use_request"
    assert client.patch("/api/horses/h_comet", json={"breed": "Morgan", "age": "9", "stall": "A1"}, headers=_admin()).status_code == 200
    horse = db.horses.find_one({"id": "h_comet"})
    assert (horse["breed"], horse["stall"]) == ("Morgan", "A1")


def test_with_the_switch_off_the_old_paths_work_as_ever(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    monkeypatch.delenv(hlc_features.ENV_VAR, raising=False)
    assert client.patch("/api/horses/h_comet", json={"breed": "Arabian"}, headers=_admin()).status_code == 200
    assert client.post("/api/horses/h_comet/corrections", json={"reason": "Fixed", "updates": {"sex": "Mare"}}, headers=_admin()).status_code == 200
    assert client.post(f"{URL}/requests", json={"updates": {"age": 1}, "reason": "x"}, headers=_admin()).status_code == 404


def test_a_correction_goes_to_the_owner_when_there_is_one(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    body = {"reason": "Registry", "updates": {"sex": "Mare"}}
    refused = client.post("/api/horses/h_comet/corrections", json=body, headers=_admin())
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "identity_use_request"
    assert client.get(URL, headers=_admin()).json()["corrections_open"] is False


def test_with_no_owner_a_correction_stands_and_a_trainers_request_goes_to_management(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, owner=None)
    assert client.get(URL, headers=_admin()).json()["corrections_open"] is True
    assert client.post("/api/horses/h_comet/corrections", json={"reason": "Registry", "updates": {"sex": "Mare"}}, headers=_admin()).status_code == 200
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    told = db.notifications.find_one({"user_id": ADMIN, "event_type": "horse_identity.requested"})
    assert told and told["link"] == "/horses/h_comet?tab=identity"
    assert client.post(f"{URL}/requests/{rid}/accept", json={}, headers=_admin()).status_code == 200
    items = client.get("/api/horses/h_comet/timeline", headers=_admin()).json()["items"]
    assert items[0]["payload_snapshot"]["title"] == "Changed by the barn, no owner on file, at the barn's request: breed"


def test_a_passport_upload_keeps_the_document_and_asks_about_a_differing_value(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    response = client.post("/api/horses/h_comet/passport", json={"passport_number": "P-1", "microchip_number": "222"}, headers=_admin())
    assert response.status_code == 200, response.text
    assert response.json()["microchip_number"] == "222"
    assert db.horses.find_one({"id": "h_comet"})["microchip_number"] == "111"
    row = db.horse_identity_requests.find_one({"horse_id": "h_comet"})
    assert row["updates"] == {"microchip_number": "222"} and row["source"] == "passport" and row["status"] == "pending"
    # The same document again doesn't ask twice, and a matching value doesn't ask at all.
    assert client.post("/api/horses/h_comet/passport", json={"passport_number": "P-1", "microchip_number": "222"}, headers=_admin()).status_code == 200
    assert db.horse_identity_requests.count_documents({"horse_id": "h_comet"}) == 1


def test_accepting_applies_only_what_the_owner_reads_and_the_day_an_age_was_stated(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.horses.update_one({"id": "h_comet"}, {"$set": {"color": "Bay"}})
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian", "color": "Bay"}))
    assert db.horse_identity_requests.find_one({"id": rid})["fields"] == ["breed"]
    assert client.post(f"{URL}/edit", json={"version": 3, "updates": {"color": "Grey"}}, headers=_owner()).status_code == 200
    assert client.post(f"{URL}/requests/{rid}/accept", json={}, headers=_owner()).status_code == 200
    horse = db.horses.find_one({"id": "h_comet"})
    assert (horse["breed"], horse["color"]) == ("Arabian", "Grey")   # the colour nobody asked about stays
    span = _rid(_ask(client, _trainer(), {"age_range": {"low": 18, "high": 20}}))
    db.horse_identity_requests.update_one({"id": span}, {"$set": {"also.age_range.as_of": "2026-01-02"}})
    assert client.post(f"{URL}/requests/{span}/accept", json={}, headers=_owner()).status_code == 200
    assert db.horses.find_one({"id": "h_comet"})["age_range"]["as_of"] == "2026-01-02"


def test_a_stale_close_tells_the_person_who_asked(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    assert client.post(f"{URL}/edit", json={"version": 3, "updates": {"breed": "Barb"}, "note": "Mine"}, headers=_owner()).status_code == 200
    assert client.post(f"{URL}/requests/{rid}/accept", json={}, headers=_owner()).status_code == 409
    told = db.notifications.find_one({"user_id": TRAINER, "event_type": "horse_identity.stale"})
    assert told and "has changed since you asked" in told["title"]


def _minor_owned(db, status):
    _seed(db, owner="r002_kid")
    db.users.insert_many([
        {"id": "r002_kid", "email": "kid@example.test", "full_name": "Kit", "role": "horse_owner", "barn_id": BARN, "email_verified": True,
         "account_status": "active", "role_status": "active", "minor_status": status, "student_profile_id": "sp-kid"},
        {"id": "r002_parent", "email": "parent@example.test", "full_name": "Dan", "role": "parent", "barn_id": BARN, "email_verified": True,
         "account_status": "active", "role_status": "active", "minor_status": "adult"}])
    db.student_profiles.insert_one({"id": "sp-kid", "barn_id": BARN, "user_id": "r002_kid", "linked_user_id": "r002_kid", "minor_status": status})
    db.guardian_links.insert_one({"id": "gl-kid", "student_profile_id": "sp-kid", "guardian_user_id": "r002_parent", "barn_id": BARN,
                                  "status": "active", "authority_scopes": ["RELATIONSHIP_ADMINISTRATION"]})


def test_a_guardian_is_told_once_where_they_can_open_it_and_decides_for_a_minor_owner(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _minor_owned(db, "minor_13_to_17")
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    rows = list(db.notifications.find({"user_id": "r002_parent", "event_type": "horse_identity.requested"}))
    assert len(rows) == 1 and rows[0]["link"] == "/owner-portal?horse=h_comet"
    kid = db.notifications.find_one({"user_id": "r002_kid", "event_type": "horse_identity.requested"})
    assert kid["summary"] == "Your guardian decides this." and "waiting for you" not in kid["title"]
    assert client.post(f"{URL}/requests/{rid}/accept", json={}, headers=_headers("r002_kid", "horse_owner")).status_code == 404
    parent = _headers("r002_parent", "parent")
    assert client.post(f"{URL}/requests/{rid}/accept", json={}, headers=parent).status_code == 200
    assert db.horses.find_one({"id": "h_comet"})["breed"] == "Arabian"


def test_a_person_on_an_owner_record_is_told(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, owner="rec-1")
    db.owners.insert_one({"id": "rec-1", "barn_id": BARN, "account_user_id": OWNER})
    _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    assert db.notifications.find_one({"user_id": OWNER, "event_type": "horse_identity.requested"})


def test_links_are_pages_each_role_can_open():
    from core.horse_identity_requests import link_for
    assert link_for("horse_owner", "h") == link_for("rider", "h") == "/owner/horses/h"
    assert link_for("parent", "h") == "/owner-portal?horse=h"
    assert link_for("groom", "h") == link_for("working_student", "h") == "/horses/h?tab=owner"
    for role in ("admin", "barn_owner", "barn_manager", "trainer"):
        assert link_for(role, "h") == "/horses/h?tab=identity"


def test_a_link_follows_the_role_held_at_this_barn(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.users.update_one({"id": OWNER}, {"$set": {"barn_id": "barn_home"}})
    db.account_memberships.insert_one({"user_id": OWNER, "barn_id": BARN, "account_type": "facility", "membership_status": "active",
                                       "role": "trainer", "role_status": "active"})
    _rid(_ask(client, _admin(), {"breed": "Arabian"}))
    told = db.notifications.find_one({"user_id": OWNER, "event_type": "horse_identity.requested"})
    assert told["link"] == "/horses/h_comet?tab=identity"


def test_a_co_owner_edits_the_horse_as_an_owner_does(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.users.insert_one({"id": "r002_co", "email": "co@example.test", "full_name": "Co", "role": "horse_owner", "barn_id": BARN,
                         "email_verified": True, "account_status": "active", "role_status": "active", "minor_status": "adult"})
    db.horses.update_one({"id": "h_comet"}, {"$set": {"secondary_owner_ids": ["r002_co"]}})
    response = client.patch("/api/horses/h_comet", json={"stall": "B2"}, headers=_headers("r002_co", "horse_owner"))
    assert response.status_code == 200, response.text
    assert client.patch("/api/horses/h_comet", json={"stall": "B3"}, headers=_headers(RIDER, "rider")).status_code == 403


def test_a_decline_stays_in_the_history_and_an_open_request_is_a_dispute(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    monkeypatch.setenv(hlc_features.ENV_VAR, "identity_authority,passport_projection")
    passport = "/api/horses/h_comet/passport?purpose=owner_view"
    assert client.get(passport, headers=_owner()).json()["fields"]["breed"]["disputed"] is False
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    field = client.get(passport, headers=_owner()).json()["fields"]["breed"]
    assert field["disputed"] is True and "waiting for the owner" in field["disputed_reason"]
    assert client.post(f"{URL}/requests/{rid}/decline", json={"note": "He is a Morgan"}, headers=_owner()).status_code == 200
    assert client.get(passport, headers=_owner()).json()["fields"]["breed"]["disputed"] is False
    staff = client.get("/api/horses/h_comet/timeline", headers=_admin()).json()["items"][0]["payload_snapshot"]
    assert staff == {"title": "A requested change was declined: breed", "notes": "He is a Morgan"}
    owner = client.get("/api/horses/h_comet/timeline", headers=_owner()).json()["items"][0]["payload_snapshot"]
    assert owner == {"title": "A requested change was declined: breed"}


def test_the_owner_list_says_which_horses_are_owned(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.horses.insert_one({"id": "h_ridden", "barn_id": BARN, "name": "Dot", "status": "active", "rider_user_id": RIDER})
    db.horses.insert_one({"id": "h_own", "barn_id": BARN, "name": "Mine", "status": "active", "owner_id": RIDER})
    items = client.get("/api/owner/horses", headers=_headers(RIDER, "rider")).json()["items"]
    assert {row["id"]: row.get("owned") for row in items} == {"h_ridden": None, "h_own": True}


def test_a_rider_who_owns_the_horse_reads_its_owner_page_and_one_who_doesnt_never_does(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.horses.insert_many([
        {"id": "h_own", "barn_id": BARN, "name": "Mine", "status": "active", "owner_id": RIDER},
        {"id": "h_ridden", "barn_id": BARN, "name": "Dot", "status": "active", "rider_user_id": RIDER, "owner_id": OWNER},
    ])
    rider = _headers(RIDER, "rider")
    assert client.get("/api/horse-ledger/h_own/owner-summary", headers=rider).status_code == 200
    assert client.get("/api/horse-ledger/h_ridden/owner-summary", headers=rider).status_code == 404
    assert client.get("/api/horse-ledger/h_comet/owner-summary", headers=rider).status_code == 404
    assert client.get("/api/horse-ledger/h_own/owner-service-requests", headers=rider).status_code == 200
    assert client.get("/api/horse-ledger/h_ridden/owner-service-requests", headers=rider).status_code == 404


def test_an_active_lessee_who_rides_keeps_the_answer_they_had(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.horses.update_one({"id": "h_comet"}, {"$set": {"lessee_user_ids": [RIDER]}})
    db.horse_access_grants.insert_one({"id": "g1", "horse_id": "h_comet", "barn_id": BARN, "grant_type": "lessee",
                                       "grantee_user_id": RIDER, "status": "active"})
    rider = _headers(RIDER, "rider")
    assert client.get("/api/horse-ledger/h_comet/owner-summary", headers=rider).status_code == 404
    assert client.get("/api/horse-ledger/h_comet/owner-service-requests", headers=rider).status_code == 404


def test_a_rider_co_owner_reads_every_owners_requests_but_not_the_note_on_another_owners(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.horses.update_one({"id": "h_comet"}, {"$set": {"secondary_owner_ids": [RIDER]}})
    base = {"horse_id": "h_comet", "barn_id": BARN, "source": "owner_care_ledger", "status": "open", "created_at": "2026-11-01T12:00:00+00:00"}
    db.service_requests.insert_many([{**base, "id": "theirs", "owner_user_id": OWNER, "staff_note": "Private note", "subject": "Primary"},
                                     {**base, "id": "mine", "owner_user_id": RIDER, "subject": "Mine"}])
    rider = _headers(RIDER, "rider")
    summary = client.get("/api/horse-ledger/h_comet/owner-summary", headers=rider)
    assert summary.status_code == 200, summary.text
    assert "Private note" not in summary.text and "theirs" in summary.text
    listed = client.get("/api/horse-ledger/h_comet/owner-service-requests", headers=rider).text
    assert "mine" in listed and "theirs" in listed and "Private note" not in listed   # founder C97
    assert client.get("/api/horse-ledger/h_comet", headers=rider).status_code == 200
    assert client.get("/api/horse-ledger/h_comet/care-plan-changes", headers=rider).status_code == 200


def test_a_rider_owner_has_the_care_plan_history_a_rider_who_doesnt_own_doesnt(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.horses.insert_one({"id": "h_own", "barn_id": BARN, "name": "Mine", "status": "active", "owner_user_ids": [RIDER]})
    rider = _headers(RIDER, "rider")
    assert client.get("/api/owner/horses", headers=rider).json()["items"][0]["owned"] is True
    for path in ("h_own/owner-summary", "h_own", "h_own/care-plan-changes", "h_own/owner-service-requests"):
        assert client.get(f"/api/horse-ledger/{path}", headers=rider).status_code == 200, path
    for path in ("h_comet/owner-summary", "h_comet", "h_comet/care-plan-changes", "h_comet/owner-service-requests"):
        assert client.get(f"/api/horse-ledger/{path}", headers=rider).status_code == 404, path


def test_ff06_r007_each_notice_names_its_request(client, isolated_app_database):
    """The person can name the request to the barn: asked for, then decided."""
    db = isolated_app_database
    _seed(db)
    rid = _rid(_ask(client, _admin(), {"breed": "Arabian"}))
    asked = db.notifications.find_one({"user_id": OWNER, "event_type": "horse_identity.requested"})
    assert asked["summary"].endswith(f"Request {rid}.")
    assert client.post(f"{URL}/requests/{rid}/decline", json={"note": "He is a Morgan"}, headers=_owner()).status_code == 200
    decided = db.notifications.find_one({"user_id": ADMIN, "event_type": "horse_identity.declined"})
    assert decided["summary"] == f"The change to breed was declined. Request {rid}."


def test_ff06_r007_withdrawing_tells_whoever_was_asked_to_decide(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    rid = _rid(_ask(client, _trainer(), {"age": 10}))
    assert client.post(f"{URL}/requests/{rid}/withdraw", headers=_trainer()).status_code == 200
    told = db.notifications.find_one({"user_id": OWNER, "event_type": "horse_identity.withdrawn"})
    assert told and told["link"] == "/owner/horses/h_comet" and "nothing to decide" in told["summary"] and rid in told["summary"]
    assert not db.notifications.find_one({"user_id": TRAINER, "event_type": "horse_identity.withdrawn"})


def test_ff06_r007_with_no_owner_a_withdrawal_tells_management(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, owner=None)
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    assert client.post(f"{URL}/requests/{rid}/withdraw", headers=_trainer()).status_code == 200
    told = db.notifications.find_one({"user_id": ADMIN, "event_type": "horse_identity.withdrawn"})
    assert told and told["link"] == "/horses/h_comet?tab=identity"


def test_ff06_r007_a_decline_and_its_history_land_together_or_not_at_all(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    rid = _rid(_ask(client, _admin(), {"breed": "Arabian"}))
    db.horse_lifecycle_events.insert_one({"id": "clash", "horse_id": "h_comet", "event_type": "horse.identity_request_declined"})
    db.horse_lifecycle_events.create_index([("horse_id", 1), ("event_type", 1)], unique=True, name="r007_history_clash")
    try:
        refused = client.post(f"{URL}/requests/{rid}/decline", json={"note": "No"}, headers=_owner())
        assert refused.status_code == 409 and refused.json()["detail"]["code"] == "identity_decline_retry"
        assert db.horse_identity_requests.find_one({"id": rid})["status"] == "pending"
        assert not db.notifications.find_one({"user_id": ADMIN, "event_type": "horse_identity.declined"})
    finally:
        db.horse_lifecycle_events.drop_index("r007_history_clash")
    assert client.post(f"{URL}/requests/{rid}/decline", json={"note": "No"}, headers=_owner()).status_code == 200


@pytest.mark.parametrize("owner,offered", [(OWNER, False), (None, True)])
def test_ff06_r007_the_capability_table_says_management_corrects_only_with_no_owner(client, isolated_app_database, owner, offered):
    db = isolated_app_database
    _seed(db, owner=owner)
    rows = {r["action"]: r for r in client.get("/api/horses/h_comet/identity-capabilities", headers=_admin()).json()["actions"]}
    assert rows["identity_correction"]["available_to_you"] is offered
    assert rows["identity_correction"]["who"] == "barn management, while no owner is on file"



def test_correction_access_explains_only_the_current_readers_readable_horses(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.horses.insert_many([
        {"id": "no_owner", "barn_id": BARN, "name": "Juniper", "status": "active"},
        {"id": "elsewhere", "barn_id": "another-barn", "name": "Fern", "status": "active",
         "owner_id": OWNER},
    ])
    headers = _admin()

    def read(horse_id):
        return client.get(f"/api/horses/{horse_id}/identity-capabilities", headers=headers)

    def correction(horse_id):
        result = read(horse_id)
        assert result.status_code == 200
        assert result.json()["horse_id"] == horse_id
        row, = [r for r in result.json()["actions"] if r["action"] == "identity_correction"]
        assert row["available"] is True
        assert "assignable" not in row
        return row

    allowed = correction("no_owner")
    assert allowed["available_to_you"] is True
    assert "denial_reason" not in allowed
    withheld = correction("h_comet")
    assert withheld["available_to_you"] is False
    assert withheld["denial_reason"] == "An owner is on file, so identity changes require owner review."
    for horse_id in ("elsewhere", "missing"):
        refusal = read(horse_id)
        assert refusal.status_code == 404
        assert refusal.json() == {"detail": "Horse not found"}


def test_provider_owner_needs_current_horse_access_to_read_correction_capabilities(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.users.update_one({"id": OWNER}, {"$set": {"role": "veterinarian"}})
    headers = _headers(OWNER, "veterinarian")
    detail = "/api/horses/h_comet"
    capabilities = f"{detail}/identity-capabilities"

    def assert_horse_withheld():
        for path in (detail, capabilities):
            response = client.get(path, headers=headers)
            assert response.status_code == 404, path
            assert response.json() == {"detail": "Horse not found"}, path

    assert_horse_withheld()
    assignment = db.horse_provider_assignments.insert_one({
        "barn_id": BARN, "horse_id": "h_comet", "provider_user_id": OWNER,
        "category": "vet", "status": "active",
    })
    horse = client.get(detail, headers=headers)
    assert horse.status_code == 200
    assert horse.json()["id"] == "h_comet"
    response = client.get(capabilities, headers=headers)
    assert response.status_code == 200
    assert response.json()["horse_id"] == "h_comet"
    correction, = [row for row in response.json()["actions"] if row["action"] == "identity_correction"]
    assert correction["available_to_you"] is False
    assert correction["denial_reason"] == "Direct corrections require barn management access."

    db.horse_provider_assignments.update_one({"_id": assignment.inserted_id}, {"$set": {"status": "ended"}})
    assert_horse_withheld()
