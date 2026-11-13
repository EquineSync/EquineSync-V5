"""FF-06-R001 (founder C83, C84; the lead's rulings, 4 Nov 2026): the owner changes identity with no approval, a change to
breed, age, sex or date of birth needs a note kept with the passport, and with no owner on file barn management acts as
the owner and the history says so. Behind HLC_FEATURES=identity_authority.
In-process, on the real app and its database."""
from __future__ import annotations

import pytest

from core import hlc_features
from core.auth import create_token

BARN = "barn_r001"
OWNER, ADMIN, MANAGER, TRAINER, RIDER, MINOR = "r001_owner", "r001_admin", "r001_manager", "r001_trainer", "r001_rider", "r001_minor"
URL = "/api/horses/h_comet/identity"


def _headers(user_id: str, role: str, barn: str = BARN):
    return {"Authorization": f"Bearer {create_token(user_id, role, barn)}"}


def _user(db, uid, role, *, barn=BARN, minor_status="adult"):
    db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": barn,
                         "email_verified": True, "account_status": "active", "role_status": "active",
                         "minor_status": minor_status})


def _horse(owner=OWNER, **extra):
    fields = {"owner_id": owner, "primary_owner_id": owner} if owner else {}
    return {"id": "h_comet", "barn_id": BARN, "name": "Comet", "status": "active", "breed": "Morgan", "age": 9,
            "profile_version": 3, **fields, **extra}


@pytest.fixture
def switched_on(monkeypatch):
    monkeypatch.setenv(hlc_features.ENV_VAR, "identity_authority")


def _seed(db, **horse):
    db.barns.insert_one({"id": BARN, "name": "R001 Barn", "status": "active", "timezone": "America/Denver"})
    for uid, role in ((OWNER, "horse_owner"), (ADMIN, "admin"), (MANAGER, "barn_manager"), (TRAINER, "trainer"), (RIDER, "rider")):
        _user(db, uid, role)
    db.horses.insert_one(_horse(**horse))


def _edit(client, headers, updates, *, note=None, version=3):
    return client.post(f"{URL}/edit", json={"version": version, "updates": updates, "note": note}, headers=headers)


def _owner(): return _headers(OWNER, "horse_owner")


def test_nothing_is_reachable_with_the_switch_off(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    monkeypatch.delenv(hlc_features.ENV_VAR, raising=False)
    assert client.get(f"{URL}/authority", headers=_owner()).status_code == 404
    assert _edit(client, _owner(), {"name": "Star"}).status_code == 404
    assert db.horses.find_one({"id": "h_comet"})["name"] == "Comet"


def test_each_person_is_told_what_they_can_do(client, isolated_app_database, switched_on):
    db = isolated_app_database
    _seed(db)
    owner = client.get(f"{URL}/authority", headers=_owner()).json()
    assert set(owner["authority"].values()) == {"edit"} and len(owner["authority"]) == 10
    assert owner["acting"] == "owner" and owner["version"] == 3 and owner["values"]["breed"] == "Morgan"
    for uid, role in ((ADMIN, "admin"), (MANAGER, "barn_manager"), (TRAINER, "trainer")):
        staff = client.get(f"{URL}/authority", headers=_headers(uid, role)).json()
        assert set(staff["authority"].values()) == {"request"} and staff["acting"] is None
    assert client.get(f"{URL}/authority", headers=_headers(RIDER, "rider")).status_code == 404


def test_management_cannot_change_identity_directly_when_there_is_an_owner(client, isolated_app_database, switched_on):
    db = isolated_app_database
    _seed(db)
    for uid, role in ((ADMIN, "admin"), (TRAINER, "trainer")):
        response = _edit(client, _headers(uid, role), {"name": "Star"})
        assert response.status_code == 403 and response.json()["detail"]["code"] == "identity_owner_only"
    assert db.horses.find_one({"id": "h_comet"})["name"] == "Comet"


def test_a_name_saves_at_once_with_no_note_and_joins_the_history(client, isolated_app_database, switched_on):
    db = isolated_app_database
    _seed(db)
    response = _edit(client, _owner(), {"name": "Star", "color": "Bay"})
    assert response.status_code == 200, response.text
    horse = db.horses.find_one({"id": "h_comet"})
    assert (horse["name"], horse["color"], horse["profile_version"]) == ("Star", "Bay", 4)
    row = db.horse_corrections.find_one({"horse_id": "h_comet"})
    assert row["previous"] == {"name": "Comet", "color": None} and row["acting"] == "owner" and row["status"] == "applied"
    assert db.horse_passports.find_one({"horse_id": "h_comet"}) is None   # nothing to keep: no note was asked for
    items = client.get("/api/horses/h_comet/timeline", headers=_owner()).json()["items"]
    assert [e["payload_snapshot"]["title"] for e in items] == ["Changed by the owner: color, name"]


@pytest.mark.parametrize("updates", [{"breed": "Arabian"}, {"age": 10}, {"sex": "Mare"}, {"date_of_birth": "2015"}, {"age_range": {"low": 18, "high": 20}}])
def test_breed_age_sex_and_birth_need_a_note_kept_with_the_passport(client, isolated_app_database, switched_on, updates):
    db = isolated_app_database
    _seed(db)
    refused = _edit(client, _owner(), updates, note="  ")
    assert refused.status_code == 422 and refused.json()["detail"]["code"] == "identity_note_required"
    assert db.horses.find_one({"id": "h_comet"})["profile_version"] == 3
    saved = _edit(client, _owner(), updates, note="The registry paper says so")
    assert saved.status_code == 200, saved.text
    notes = db.horse_passports.find_one({"horse_id": "h_comet"})["identity_notes"]
    assert [row["note"] for row in notes] == ["The registry paper says so"] and notes[0]["created_by_user_id"] == OWNER
    shown = client.get(f"{URL}/authority", headers=_owner()).json()
    assert shown["notes"][0]["note"] == "The registry paper says so"


def test_a_change_to_the_same_value_is_not_a_change(client, isolated_app_database, switched_on):
    db = isolated_app_database
    _seed(db)
    assert _edit(client, _owner(), {"breed": "Morgan", "age": "9"}).status_code == 422
    assert db.horses.find_one({"id": "h_comet"})["profile_version"] == 3


def test_a_horse_keeps_its_name(client, isolated_app_database, switched_on):
    db = isolated_app_database
    _seed(db)
    assert _edit(client, _owner(), {"name": "  "}).status_code == 422


def test_a_version_older_code_wrote_as_text_reads_as_zero(client, isolated_app_database, switched_on):
    db = isolated_app_database
    _seed(db, profile_version="draft")
    response = client.get(f"{URL}/authority", headers=_owner())
    assert response.status_code == 200 and response.json()["version"] == 0


def test_a_row_with_only_notes_is_not_a_recorded_passport(client, isolated_app_database, switched_on, monkeypatch):
    db = isolated_app_database
    _seed(db)
    assert _edit(client, _owner(), {"breed": "Arabian"}, note="Registry paper").status_code == 200
    identity = client.get(URL, headers=_headers(ADMIN, "admin")).json()
    assert identity["passport"] is None and identity["identity_notes"][0]["note"] == "Registry paper"
    # Management reads the notes; a trainer, who cannot read the passport, does not; nobody gets the replaced values.
    seen = client.get(f"{URL}/authority", headers=_headers(ADMIN, "admin")).json()
    assert [row["note"] for row in seen["notes"]] == ["Registry paper"] and "previous" not in seen["notes"][0]
    assert client.get(f"{URL}/authority", headers=_headers(TRAINER, "trainer")).json()["notes"] == []
    # The history is the same: the trainer sees that it changed, and management sees why.
    def history(headers):
        return client.get("/api/horses/h_comet/timeline", headers=headers).json()["items"][0]["payload_snapshot"]
    assert history(_headers(TRAINER, "trainer")) == {"title": "Changed by the owner: breed"}
    assert history(_headers(ADMIN, "admin"))["notes"] == "Registry paper"
    monkeypatch.setenv(hlc_features.ENV_VAR, "identity_authority,passport_projection")
    projected = client.get("/api/horses/h_comet/passport?purpose=owner_view", headers=_owner()).json()
    assert projected["passport_recorded"] is False and projected["identity_notes"][0]["note"] == "Registry paper"
    # Recording the passport keeps the notes, and it is a recorded passport from then on.
    saved = client.post("/api/horses/h_comet/passport", json={"passport_number": "P-1"}, headers=_headers(ADMIN, "admin"))
    assert saved.status_code == 200, saved.text
    assert saved.json()["identity_notes"][0]["note"] == "Registry paper"
    assert client.get("/api/horses/h_comet/passport?purpose=owner_view", headers=_owner()).json()["passport_recorded"] is True


def test_a_change_the_trial_would_refuse_is_refused_here_too(client, isolated_app_database, switched_on, monkeypatch):
    db = isolated_app_database
    _seed(db)
    from fastapi import HTTPException
    from core import limited_trial

    async def expired(db, user):
        raise HTTPException(402, "Trial over")

    monkeypatch.setattr(limited_trial, "require_write_allowed", expired)
    assert _edit(client, _owner(), {"name": "Star"}).status_code == 402


def test_a_stale_screen_is_refused(client, isolated_app_database, switched_on):
    db = isolated_app_database
    _seed(db)
    response = _edit(client, _owner(), {"name": "Star"}, version=2)
    assert response.status_code == 409 and response.json()["detail"]["code"] == "horse_changed"


def test_a_failed_note_saves_nothing(client, isolated_app_database, switched_on):
    db = isolated_app_database
    _seed(db)
    db.horse_passports.insert_one({"horse_id": "other", "barn_id": BARN, "identity_notes": [{"fields": ["breed"]}]})
    db.horse_passports.create_index("identity_notes.fields", unique=True, name="r001_note_clash")
    try:
        response = _edit(client, _owner(), {"breed": "Arabian"}, note="Changed")
        assert response.status_code == 409, response.text
        assert db.horses.find_one({"id": "h_comet"})["breed"] == "Morgan"
        assert db.horse_corrections.count_documents({"horse_id": "h_comet"}) == 0
        assert db.horse_lifecycle_events.count_documents({"horse_id": "h_comet"}) == 0
    finally:
        db.horse_passports.drop_index("r001_note_clash")


def test_a_date_of_birth_is_a_date_a_year_or_a_two_year_age_range(client, isolated_app_database, switched_on):
    db = isolated_app_database
    _seed(db, dob="2010-01-01")

    def birth(version, **updates):
        response = _edit(client, _owner(), updates, note="Checked", version=version)
        assert response.status_code == 200, response.text
        return db.horses.find_one({"id": "h_comet"})

    horse = birth(3, age_range={"low": 18, "high": 20})
    assert horse["age_range"]["low"] == 18 and horse["age_range"]["as_of"] and horse["date_of_birth_precision"] == "age_range"
    assert horse["date_of_birth"] is None and horse["dob"] == "18 to 20 years"   # older readers still say it
    row = db.horse_corrections.find_one({"horse_id": "h_comet"})
    assert row["updates"] == {"date_of_birth": "18 to 20 years"}   # the history names the range, not a blank
    assert client.get(URL, headers=_headers(ADMIN, "admin")).json()["horse"]["date_of_birth"] == "18 to 20 years"
    horse = birth(4, date_of_birth="2008")
    assert (horse["date_of_birth"], horse["date_of_birth_precision"], horse["age_range"]) == ("2008", "year", None)
    assert horse["dob"] == "2008"
    horse = birth(5, date_of_birth="2008-04-02")
    assert (horse["date_of_birth"], horse["date_of_birth_precision"]) == ("2008-04-02", "day")
    for bad in ({"date_of_birth": "2008-04"}, {"date_of_birth": "2999"}, {"date_of_birth": "2015-02-30"},
                {"age_range": {"low": 18, "high": 25}}, {"age_range": {"low": 20, "high": 18}}, {"age_range": "18-20"},
                {"date_of_birth": "2008", "age_range": {"low": 1, "high": 2}}):
        assert _edit(client, _owner(), bad, note="Checked", version=6).status_code == 422, bad
    assert _edit(client, _owner(), {"nickname": "Star"}, version=6).status_code == 422


def test_a_stated_range_is_credited_and_a_later_correction_replaces_it(client, isolated_app_database, switched_on, monkeypatch):
    db = isolated_app_database
    _seed(db, owner=None)   # with an owner on file a correction goes to them as a request (FF-06-R002)
    admin = _headers(ADMIN, "admin")
    assert _edit(client, admin, {"age_range": {"low": 18, "high": 20}}, note="Vet estimate").status_code == 200
    monkeypatch.setenv(hlc_features.ENV_VAR, "identity_authority,passport_projection")
    field = client.get("/api/horses/h_comet/passport?purpose=owner_view", headers=admin).json()["fields"]["date_of_birth"]
    assert field["value"].startswith("18 to 20 years, as of ") and field["source"] == "correction"
    corrected = client.post("/api/horses/h_comet/corrections", json={"reason": "Papers found", "updates": {"date_of_birth": "2008-04-02"}},
                            headers=admin)
    assert corrected.status_code == 200, corrected.text
    horse = db.horses.find_one({"id": "h_comet"})
    assert (horse["date_of_birth"], horse["dob"], horse["age_range"]) == ("2008-04-02", "2008-04-02", None)


def test_the_same_age_range_is_not_a_change(client, isolated_app_database, switched_on):
    db = isolated_app_database
    _seed(db, age_range={"low": 18, "high": 20, "as_of": "2025-01-01"}, date_of_birth_precision="age_range")
    assert _edit(client, _owner(), {"age_range": {"low": 18, "high": 20}}, note="Same").status_code == 422


def test_with_no_owner_on_file_the_barn_acts_as_owner_and_the_history_says_so(client, isolated_app_database, switched_on):
    db = isolated_app_database
    _seed(db, owner=None)
    manager = _headers(MANAGER, "barn_manager")
    seen = client.get(f"{URL}/authority", headers=manager).json()
    assert seen["acting"] == "management_for_no_owner" and set(seen["authority"].values()) == {"edit"}
    assert _edit(client, manager, {"name": "Star"}).status_code == 200
    items = client.get("/api/horses/h_comet/timeline", headers=manager).json()["items"]
    assert [e["payload_snapshot"]["title"] for e in items] == ["Changed by the barn, no owner on file: name"]
    assert not any(db.horses.find_one({"id": "h_comet"}).get(f) for f in ("owner_id", "primary_owner_id"))   # still owner needed
    # A trainer is not management: they still ask.
    assert client.get(f"{URL}/authority", headers=_headers(TRAINER, "trainer")).json()["acting"] is None


def test_a_verified_guardian_edits_and_the_minor_owner_does_not(client, isolated_app_database, switched_on):
    db = isolated_app_database
    _seed(db, owner=MINOR)
    _user(db, MINOR, "horse_owner", minor_status="under_13")
    db.users.update_one({"id": MINOR}, {"$set": {"student_profile_id": "sp-kid"}})
    _user(db, "r001_parent", "parent")
    db.student_profiles.insert_one({"id": "sp-kid", "barn_id": BARN, "user_id": MINOR, "linked_user_id": MINOR,
                                    "minor_status": "under_13"})
    db.guardian_links.insert_one({"id": "gl-kid", "student_profile_id": "sp-kid", "guardian_user_id": "r001_parent",
                                  "barn_id": BARN, "status": "active", "authority_scopes": ["RELATIONSHIP_ADMINISTRATION"]})
    assert _edit(client, _headers(MINOR, "horse_owner"), {"name": "Star"}).status_code == 404   # the panel never shows
    assert db.horses.find_one({"id": "h_comet"})["name"] == "Comet"
    parent = _headers("r001_parent", "parent")
    assert client.get(f"{URL}/authority", headers=parent).json()["acting"] == "owner"
    response = _edit(client, parent, {"name": "Star"})
    assert response.status_code == 200, response.text


def test_another_barn_and_a_merged_profile_get_the_404_of_any_other_horse(client, isolated_app_database, switched_on):
    db = isolated_app_database
    _seed(db)
    _user(db, "r001_other", "admin", barn="barn_other")
    db.barns.insert_one({"id": "barn_other", "name": "Other", "status": "active"})
    assert client.get(f"{URL}/authority", headers=_headers("r001_other", "admin", "barn_other")).status_code == 404
    db.horses.update_one({"id": "h_comet"}, {"$set": {"lifecycle_state": "merged"}})
    assert client.get(f"{URL}/authority", headers=_owner()).status_code == 404
    assert _edit(client, _owner(), {"name": "Star"}).status_code == 404
