"""Founder C91: co-owners each hold a single owner's standing, so each hears what a single owner hears of a transfer, and the
page a notice opens shows it to them. A minor co-owner's rules still apply: their guardian is told."""
from __future__ import annotations

from core import hlc_features
from test_c103_minor_owner_writes import _headers, _person, _seed, _told, _transfer


def _with_co_owner(db, client, *secondary):
    _seed(db, client)
    db.users.insert_one({**_person("co", minor_status="adult")})
    db.horses.update_one({"id": "h_both"}, {"$set": {"secondary_owner_ids": list(secondary)}})


def _far_buyer(db):
    db.users.insert_one({**_person("far_buyer", minor_status="adult"), "barn_id": "barn_c103_b"})


def _accepting(client, transfer_id):
    return client.post(f"/api/horse-transfers/{transfer_id}/accept", headers=_headers("buyer"), json={"request_id": f"c91-accept-{transfer_id}"})


def _row(db):
    return db.horse_transfer_requests.find_one({"horse_id": "h_both"})


def test_each_owner_hears_the_horse_has_a_new_owner(client, isolated_app_database):
    db = isolated_app_database
    _with_co_owner(db, client, "co", "minor")
    assert _transfer(client, "adult", "h_both").status_code in (200, 201)
    assert _accepting(client, _row(db)["id"]).status_code == 200
    told = _told(db, "accepted")
    assert {"adult", "co", "guardian"} <= set(told) and "buyer" not in told
    assert "has a new owner" in told["co"]["title"]


def test_each_owner_hears_it_was_canceled(client, isolated_app_database):
    db = isolated_app_database
    _with_co_owner(db, client, "co")
    assert _transfer(client, "adult", "h_both").status_code in (200, 201)
    row = _row(db)
    assert client.post(f"/api/horse-transfers/{row['id']}/cancel", headers=_headers("adult"), json={}).status_code == 200
    told = _told(db, "canceled")
    assert {"co", "buyer"} <= set(told) and "adult" not in told
    assert told["co"]["summary"] == "Ownership has not changed."


def test_a_co_owner_hears_of_approval_and_the_page_shows_it_to_them(client, isolated_app_database):
    db = isolated_app_database
    _with_co_owner(db, client, "co", "minor")
    _far_buyer(db)
    assert _transfer(client, "adult", "h_both", to="far_buyer").status_code in (200, 201)
    row = _row(db)
    approved = client.post(f"/api/horse-transfers/{row['id']}/barn-approve", headers=_headers("manager", "barn_manager"), json={})
    assert approved.status_code == 200, approved.text
    told = _told(db, "barn_approved_from")
    assert told["co"]["summary"] == "The new owner can accept it now."
    assert told["guardian"]["title"] == "The barn approved a transfer for a young rider you look after" and "no_link" not in told["guardian"]
    listed = client.get("/api/horse-transfers/pending", headers=_headers("co")).json()["items"]
    assert [(t["id"], t["horse_name"]) for t in listed] == [(row["id"], "Both")]
    assert client.get(f"/api/horse-transfers/{row['id']}", headers=_headers("co")).status_code == 200


def test_an_owner_who_owns_through_a_record_is_a_person_here(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    _far_buyer(db)
    db.owners.insert_one({"id": "rec_kid", "barn_id": "barn_c103", "name": "Kid", "user_id": "minor"})
    db.horses.insert_one({"id": "h_rec", "barn_id": "barn_c103", "name": "Record", "status": "active", "owner_id": "rec_kid"})
    made = client.post("/api/horse-transfers", headers=_headers("guardian", "parent"), json={"horse_id": "h_rec", "new_owner_user_id": "far_buyer"})
    assert made.status_code in (200, 201), made.text
    row = db.horse_transfer_requests.find_one({"horse_id": "h_rec"})
    assert client.post(f"/api/horse-transfers/{row['id']}/barn-approve", headers=_headers("manager", "barn_manager"), json={}).status_code == 200
    assert _told(db, "barn_approved_from")["guardian"]["title"] == "The barn approved a transfer for a young rider you look after"


def test_a_retry_still_tells_owners_the_acceptance_took_off_the_horse(client, isolated_app_database):
    db = isolated_app_database
    _with_co_owner(db, client, "co")
    assert _transfer(client, "adult", "h_both").status_code in (200, 201)
    row = _row(db)
    assert _accepting(client, row["id"]).status_code == 200
    assert db.horses.find_one({"id": "h_both"})["secondary_owner_ids"] == []
    db.notifications.delete_many({"event_id": row["id"], "event_type": "horse_transfer.accepted"})
    db.horse_transfer_requests.update_one({"id": row["id"]}, {"$set": {"acceptance_notices": "due"}})
    _accepting(client, row["id"])
    assert "co" in _told(db, "accepted")


def test_the_staged_accept_tells_them_too(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv(hlc_features.ENV_VAR, hlc_features.STAGED_TRANSFERS)
    db = isolated_app_database
    _with_co_owner(db, client, "co")
    assert _transfer(client, "adult", "h_both").status_code in (200, 201)
    row = _row(db)
    preview = client.get(f"/api/horse-transfers/{row['id']}/continuity-preview", headers=_headers("buyer"))
    assert preview.status_code == 200, preview.text
    accepted = client.post(f"/api/horse-transfers/{row['id']}/accept", headers=_headers("buyer"), json={
        "request_id": "c91-staged-accept-01", "review_version": preview.json()["review_version"]})
    assert accepted.status_code == 200, accepted.text
    assert "co" in _told(db, "accepted")


def test_a_co_owner_receiving_the_horse_isnt_told_it_has_a_new_owner(client, isolated_app_database):
    db = isolated_app_database
    _with_co_owner(db, client, "minor")
    assert _transfer(client, "adult", "h_both", to="minor").status_code in (200, 201)
    row = _row(db)
    accepted = client.post(f"/api/horse-transfers/{row['id']}/accept", headers=_headers("guardian", "parent"), json={"request_id": "c91-accept-minor"})
    assert accepted.status_code == 200, accepted.text
    told = _told(db, "accepted")
    assert "adult" in told and "minor" not in told   # their guardian took it for them, and the horse is theirs


def test_an_owner_on_no_horse_any_more_sees_nothing_on_the_page(client, isolated_app_database):
    db = isolated_app_database
    _with_co_owner(db, client, "co")
    _far_buyer(db)
    assert _transfer(client, "adult", "h_both", to="far_buyer").status_code in (200, 201)
    row = _row(db)
    db.horses.update_one({"id": "h_both"}, {"$set": {"secondary_owner_ids": []}})
    assert client.get(f"/api/horse-transfers/{row['id']}", headers=_headers("co")).status_code == 404
    assert client.get("/api/horse-transfers/pending", headers=_headers("co")).json()["items"] == []


def test_a_stranger_sees_nothing(client, isolated_app_database):
    db = isolated_app_database
    _with_co_owner(db, client, "co")
    assert _transfer(client, "adult", "h_both").status_code in (200, 201)
    assert client.get("/api/horse-transfers/pending", headers=_headers("stranger", "parent")).json()["items"] == []


def test_a_co_owner_based_at_another_barn_sees_the_horses_name(client, isolated_app_database):
    from core.auth import create_token
    db = isolated_app_database
    _with_co_owner(db, client, "co")
    db.users.update_one({"id": "co"}, {"$set": {"barn_id": "barn_c103_b"}})
    assert _transfer(client, "adult", "h_both").status_code in (200, 201)
    listed = client.get("/api/horse-transfers/pending", headers={"Authorization": f"Bearer {create_token('co', 'horse_owner', 'barn_c103_b')}"})
    assert [t["horse_name"] for t in listed.json()["items"]] == ["Both"]
