"""Founder answer 18 (9 Nov 2026), as the lead read it: "should the horse's owner not be enrolled, or is inactive then it
goes to whomever made the profile (trainer or facility owner/ mangarer)". A new horse records who made it, off the horse
(core/horse_profile_creators). While the owner on file has no active account, an identity change request goes to that
person, while they are still a barn owner, manager or trainer there, and they decide it; otherwise the barn's owner and
managers do. Nobody decides their own request. An owner who can be reached still decides. Behind
HLC_FEATURES=identity_authority. Real app and Mongo.
"""
from __future__ import annotations

from core import horse_profile_creators as creators
from core.auth import create_token
from test_ff06_r002_identity_requests import (ADMIN, BARN, OWNER, TRAINER, URL, _admin, _ask, _headers, _owner, _rid, _seed,
                                              _trainer, switched_on)  # noqa: F401 (switched_on is a fixture)

MAKER = "r002_maker"


def _maker(db, role="trainer"):
    db.users.insert_one({"id": MAKER, "email": "maker@example.com", "full_name": "Mae Maker", "role": role, "barn_id": BARN,
                         "email_verified": True, "account_status": "active", "role_status": "active", "minor_status": "adult"})
    db[creators.COLLECTION].insert_one({"horse_id": "h_comet", "barn_id": BARN, "created_by_user_id": MAKER,
                                        "created_by_role": "trainer", "created_at": "2026-11-01T00:00:00+00:00"})


def _owner_not_enrolled(db):
    """An owner on file (an owner record) with no EquineSync account behind it."""
    _seed(db, owner="own_rec")
    db.owners.insert_one({"id": "own_rec", "barn_id": BARN, "full_name": "Pat Owner"})


def _told(db, uid):
    return db.notifications.find_one({"user_id": uid, "event_type": "horse_identity.requested"})


def test_a_new_horse_records_who_made_it_and_the_horse_never_carries_it(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    made = client.post("/api/horses", headers=_trainer(), json={"name": "Nova", "owner_id": OWNER})
    assert made.status_code in (200, 201), made.text
    horse_id = made.json()["id"]
    row = db[creators.COLLECTION].find_one({"horse_id": horse_id}, {"_id": 0})
    assert row["created_by_user_id"] == TRAINER and row["created_by_role"] == "trainer" and row["barn_id"] == BARN
    assert not {k for k in db.horses.find_one({"id": horse_id}) if k.startswith("created_by")}
    assert "created_by" not in client.get(f"/api/horses/{horse_id}", headers=_trainer()).text


def test_with_the_owner_not_enrolled_whoever_made_the_profile_is_told_and_decides(client, isolated_app_database):
    db = isolated_app_database
    _owner_not_enrolled(db)
    _maker(db)
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    assert _told(db, MAKER) and "can't be reached in EquineSync, so you decide" in _told(db, MAKER)["summary"]
    assert not _told(db, ADMIN)   # the maker is still here: they decide, not the barn
    view = client.get(f"{URL}/authority", headers=_headers(MAKER, "trainer")).json()
    assert view["decides_for_owner"] is True and [r["id"] for r in view["requests"]] == [rid]
    assert client.post(f"{URL}/requests/{rid}/accept", json={}, headers=_admin()).status_code == 403
    accepted = client.post(f"{URL}/requests/{rid}/accept", json={}, headers=_headers(MAKER, "trainer"))
    assert accepted.status_code == 200, accepted.text
    assert db.horses.find_one({"id": "h_comet"})["breed"] == "Arabian"
    kept = db.horse_corrections.find_one({"request_id": rid})
    assert kept["acting"] == "profile_manager_for_unreachable_owner"


def test_an_owner_whose_account_is_not_active_counts_as_not_reachable(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _maker(db)
    db.users.update_one({"id": OWNER}, {"$set": {"account_status": "suspended"}})
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    assert client.post(f"{URL}/requests/{rid}/decline", json={"note": "Papers say Morgan"},
                       headers=_headers(MAKER, "trainer")).status_code == 200


def test_a_maker_who_is_no_longer_a_barn_lead_leaves_it_to_the_barns_owner_and_managers(client, isolated_app_database):
    db = isolated_app_database
    _owner_not_enrolled(db)
    _maker(db, role="groom")
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    assert _told(db, ADMIN) and not _told(db, MAKER)
    assert client.post(f"{URL}/requests/{rid}/accept", json={}, headers=_headers(MAKER, "groom")).status_code in (403, 404)
    assert client.post(f"{URL}/requests/{rid}/accept", json={}, headers=_admin()).status_code == 200


def test_nobody_decides_their_own_request(client, isolated_app_database):
    """The maker asks: the barn's owner and managers decide, and the maker can't accept it."""
    db = isolated_app_database
    _owner_not_enrolled(db)
    _maker(db)
    rid = _rid(_ask(client, _headers(MAKER, "trainer"), {"breed": "Arabian"}))
    assert _told(db, ADMIN)
    assert client.post(f"{URL}/requests/{rid}/accept", json={}, headers=_headers(MAKER, "trainer")).status_code == 403
    assert client.post(f"{URL}/requests/{rid}/accept", json={}, headers=_admin()).status_code == 200


def test_an_owner_who_can_be_reached_still_decides(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _maker(db)
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    assert _told(db, OWNER) and not _told(db, MAKER)
    view = client.get(f"{URL}/authority", headers=_headers(MAKER, "trainer")).json()
    assert view["decides_for_owner"] is False
    assert client.post(f"{URL}/requests/{rid}/accept", json={}, headers=_headers(MAKER, "trainer")).status_code == 403
    assert client.post(f"{URL}/requests/{rid}/accept", json={}, headers=_owner()).status_code == 200


def test_a_horse_made_before_this_falls_back_to_the_barns_owner_and_managers(client, isolated_app_database):
    db = isolated_app_database
    _owner_not_enrolled(db)   # no creator on record
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    assert _told(db, ADMIN)
    assert client.post(f"{URL}/requests/{rid}/accept", json={}, headers=_admin()).status_code == 200


def test_the_barn_sees_the_buttons_when_the_maker_asked(client, isolated_app_database):
    """Who may decide depends on who asked: the maker's own request goes to the barn, and the barn's identity view says
    it may decide that one, so the screen shows the barn its buttons."""
    db = isolated_app_database
    _owner_not_enrolled(db)
    _maker(db)
    rid = _rid(_ask(client, _headers(MAKER, "trainer"), {"breed": "Arabian"}))
    barn = client.get(f"{URL}/authority", headers=_admin()).json()
    assert [(r["id"], r["can_decide"]) for r in barn["requests"]] == [(rid, True)] and barn["decides_for_owner"] is True
    maker = client.get(f"{URL}/authority", headers=_headers(MAKER, "trainer")).json()
    assert [(r["id"], r["can_decide"]) for r in maker["requests"]] == [(rid, False)]


def test_another_trainer_who_did_not_make_the_profile_never_decides(client, isolated_app_database):
    db = isolated_app_database
    _owner_not_enrolled(db)
    _maker(db)
    db.users.insert_one({"id": "r002_other", "email": "other@example.com", "full_name": "Otto", "role": "trainer", "barn_id": BARN,
                         "email_verified": True, "account_status": "active", "role_status": "active", "minor_status": "adult"})
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    assert client.post(f"{URL}/requests/{rid}/accept", json={}, headers=_headers("r002_other", "trainer")).status_code == 403
    assert client.get(f"{URL}/authority", headers=_headers("r002_other", "trainer")).json()["decides_for_owner"] is False


def test_a_maker_who_moved_to_another_barn_leaves_it_to_this_barn(client, isolated_app_database):
    db = isolated_app_database
    _owner_not_enrolled(db)
    _maker(db)
    db.users.update_one({"id": MAKER}, {"$set": {"barn_id": "barn_elsewhere"}})
    _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    assert _told(db, ADMIN) and not _told(db, MAKER)


def test_an_inactive_owner_is_not_told_and_the_maker_is(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _maker(db)
    db.users.update_one({"id": OWNER}, {"$set": {"account_status": "suspended"}})
    _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    assert _told(db, MAKER) and not _told(db, OWNER) and not _told(db, ADMIN)


def test_a_minor_owners_standing_guardian_makes_the_owner_reachable(client, isolated_app_database, monkeypatch):
    """A minor owner whose own account isn't active, with a standing guardian: the guardian decides, as before; the
    request never goes to the profile's maker."""
    from test_ff06_r002_identity_requests import _minor_owned
    db = isolated_app_database
    _minor_owned(db, "minor_13_to_17")
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    db.users.update_one({"id": "r002_kid"}, {"$set": {"account_status": "suspended"}})
    _maker(db)
    _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    assert not _told(db, MAKER) and not _told(db, ADMIN)
    assert db.notifications.find_one({"user_id": "r002_parent", "event_type": "horse_identity.requested"})


def test_a_guardian_who_asks_never_makes_the_owner_reachable_for_their_own_request(client, isolated_app_database, monkeypatch):
    """The trainer is the minor owner's only standing guardian and the minor's own account isn't active. Their request
    can't be decided by them, so the owner is unreachable for it: it goes to the profile's maker, who decides."""
    from test_ff06_r002_identity_requests import _minor_owned
    db = isolated_app_database
    _minor_owned(db, "minor_13_to_17")
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    db.users.update_one({"id": "r002_kid"}, {"$set": {"account_status": "suspended"}})
    db.guardian_links.update_one({"id": "gl-kid"}, {"$set": {"guardian_user_id": TRAINER}})
    _maker(db)
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    assert _told(db, MAKER)
    assert client.post(f"{URL}/requests/{rid}/accept", json={}, headers=_headers(MAKER, "trainer")).status_code == 200
