"""Founder 14b (9 Nov 2026): "If the underlying field changes while a request is pending, require renewed review before
applying that request." A pending horse identity change request goes stale as soon as the detail it asks about changes,
by the owner's edit, another accepted request or a management correction, and its requester is told, with a link to
their receipt. Requests about other details stay pending. Behind HLC_FEATURES=identity_authority. Real app and Mongo.
"""
from __future__ import annotations

from core import horse_identity_requests as requests
from test_ff06_r002_identity_requests import (ADMIN, BARN, OWNER, TRAINER, URL, _admin, _ask, _owner, _rid, _seed,
                                              _trainer, switched_on)  # noqa: F401 (switched_on is a fixture)


def _status(db, rid):
    return db[requests.COLLECTION].find_one({"id": rid}, {"_id": 0})


def _edit(client, updates, note="Checked the registry papers"):
    view = client.get(f"{URL}/authority", headers=_owner()).json()
    return client.post(f"{URL}/edit", json={"version": view["version"], "updates": updates, "note": note}, headers=_owner())


def _told_stale(db, rid):
    return db.notifications.find_one({"user_id": TRAINER, "event_type": "horse_identity.stale",
                                      "event_id": f"identity_request:{rid}:stale"})


def test_the_owners_edit_stales_a_pending_request_about_that_detail_and_tells_its_requester(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    breed = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    color = _rid(_ask(client, _trainer(), {"color": "Bay"}))
    edited = _edit(client, {"breed": "Thoroughbred"})
    assert edited.status_code == 200, edited.text
    row = _status(db, breed)
    assert row["status"] == "stale" and row["stale_fields"] == ["breed"] and row["decided_by_user_id"] == OWNER
    told = _told_stale(db, breed)
    assert told and told["link"] == f"/my-requests?request={breed}"
    assert _status(db, color)["status"] == "pending" and not _told_stale(db, color)
    receipt = {r["id"]: r for r in client.get("/api/me/identity-requests", headers=_trainer()).json()["items"]}[breed]
    assert receipt["status"] == "stale"


def test_accepting_one_request_stales_another_about_the_same_detail_but_not_itself(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    trainers = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    admins = _rid(_ask(client, _admin(), {"breed": "Mustang"}))
    accepted = client.post(f"{URL}/requests/{admins}/accept", json={}, headers=_owner())
    assert accepted.status_code == 200, accepted.text
    assert _status(db, admins)["status"] == "accepted"
    assert _status(db, trainers)["status"] == "stale"
    assert db.horses.find_one({"id": "h_comet"})["breed"] == "Mustang"


def test_a_birth_change_stales_a_request_about_the_date_of_birth(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    asked = _rid(_ask(client, _trainer(), {"date_of_birth": "2016"}))
    edited = _edit(client, {"age_range": {"low": "8", "high": "10"}})
    assert edited.status_code == 200, edited.text
    assert _status(db, asked)["status"] == "stale" and _status(db, asked)["stale_fields"] == ["date_of_birth"]


def test_a_management_correction_with_no_owner_on_file_stales_a_trainers_request(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, owner=None)
    asked = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    corrected = client.post("/api/horses/h_comet/corrections", json={"reason": "Registry", "updates": {"breed": "Mustang"}},
                            headers=_admin())
    assert corrected.status_code == 200, corrected.text
    assert _status(db, asked)["status"] == "stale" and _status(db, asked)["decided_by_user_id"] == ADMIN


def test_a_change_to_nothing_a_request_asks_about_leaves_it_waiting(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    asked = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    assert _edit(client, {"name": "Comet II"}).status_code == 200
    assert _status(db, asked)["status"] == "pending"


def test_which_details_a_stored_change_touches():
    assert requests.requested_fields_changed(["dob"]) == ["date_of_birth"]
    assert requests.requested_fields_changed(["age_range", "date_of_birth_precision"]) == ["date_of_birth"]
    assert requests.requested_fields_changed(["breed", "updated_at", "profile_version"]) == ["breed"]
    assert requests.requested_fields_changed([]) == []


def test_a_correction_that_restates_todays_value_leaves_the_request_waiting(client, isolated_app_database):
    """Only a real change makes a request stale: a correction writing the value the request was asked against changes
    nothing, so nobody is told it no longer applies."""
    db = isolated_app_database
    _seed(db, owner=None)
    asked = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    restated = client.post("/api/horses/h_comet/corrections", json={"reason": "Registry", "updates": {"breed": "Morgan"}},
                           headers=_admin())
    assert restated.status_code == 200, restated.text
    assert _status(db, asked)["status"] == "pending" and not _told_stale(db, asked)


def test_acting_on_a_stale_request_says_so_with_its_fields(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    asked = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    assert _edit(client, {"breed": "Thoroughbred"}).status_code == 200
    for path, headers in ((f"{URL}/requests/{asked}/accept", _owner()), (f"{URL}/requests/{asked}/withdraw", _trainer())):
        refused = client.post(path, json={}, headers=headers)
        assert refused.status_code == 409 and refused.json()["detail"]["code"] == "identity_request_stale", refused.text
        assert refused.json()["detail"]["fields"] == ["breed"]


def test_the_stale_notice_names_the_horse_as_it_is_now(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    asked = _rid(_ask(client, _trainer(), {"name": "Starlight"}))
    assert _edit(client, {"name": "Comet II"}).status_code == 200
    assert "Comet II" in _told_stale(db, asked)["title"]


def test_with_the_switch_off_nothing_goes_stale(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db, owner=None)
    asked = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    monkeypatch.setenv("HLC_FEATURES", "")
    assert client.post("/api/horses/h_comet/corrections", json={"reason": "Registry", "updates": {"breed": "Mustang"}},
                       headers=_admin()).status_code == 200
    assert _status(db, asked)["status"] == "pending"
