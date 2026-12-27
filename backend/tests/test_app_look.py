"""The person's own colours for the app (founder, 17 Dec 2026): PUT /api/account/look keeps the choice on the account, and
/auth/me gives it back on every device. Real app and MongoDB; synthetic people only."""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "look_barn"


def _person(db, uid, role="barn_manager"):
    if not db.barns.find_one({"id": BARN}):
        db.barns.insert_one({"id": BARN, "name": "Look Barn", "status": "active", "owner_user_id": "look_owner"})
    db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                         "email_verified": True, "account_status": "active", "role_status": "active"})
    return {"Authorization": f"Bearer {create_token(uid, role, BARN)}"}


@pytest.mark.parametrize("role", ["barn_manager", "trainer", "groom", "horse_owner", "rider", "parent", "service_provider"])
def test_each_role_can_choose_and_the_account_returns_it(app_client, isolated_app_database, role):
    db = isolated_app_database
    headers, other = _person(db, f"look_{role}", role), _person(db, f"look_other_{role}", role)
    before = app_client.get("/api/auth/me", headers=headers).json()
    assert "app_look" not in before and before["choose_look"] is True
    for look in ("lagoon", "lilac", "blue-grey"):
        saved = app_client.put("/api/account/look", json={"look": look}, headers=headers)
        assert saved.status_code == 200, saved.text
        assert app_client.get("/api/auth/me", headers=headers).json()["app_look"] == look
    assert "choose_look" not in app_client.get("/api/auth/me", headers=headers).json()
    assert "app_look" not in app_client.get("/api/auth/me", headers=other).json()


@pytest.mark.parametrize("body", [{"look": "sage"}, {"look": "dark"}, {"look": ""}, {"look": None}, {}, {"look": {"$ne": 1}}])
def test_anything_else_is_refused_and_nothing_is_stored(app_client, isolated_app_database, body):
    headers = _person(isolated_app_database, "look_refused")
    assert app_client.put("/api/account/look", json=body, headers=headers).status_code == 422
    assert "app_look" not in isolated_app_database.users.find_one({"id": "look_refused"})


def test_signed_out_is_refused(app_client, isolated_app_database):
    assert app_client.put("/api/account/look", json={"look": "lilac"}).status_code in (401, 403)


def test_the_choice_is_in_the_persons_own_export(app_client, isolated_app_database):
    headers = _person(isolated_app_database, "look_export")
    app_client.put("/api/account/look", json={"look": "lilac"}, headers=headers)
    assert app_client.get("/api/account/export", headers=headers).json()["account"]["app_look"] == "lilac"


def test_deleting_the_account_removes_the_choice(app_client, isolated_app_database):
    headers = _person(isolated_app_database, "look_deleted", "horse_owner")
    app_client.put("/api/account/look", json={"look": "lagoon"}, headers=headers)
    assert isolated_app_database.users.find_one({"id": "look_deleted"})["app_look"] == "lagoon"
    gone = app_client.post("/api/account/delete", json={"confirm": True}, headers=headers)
    assert gone.status_code == 200, gone.text
    row = isolated_app_database.users.find_one({"id": "look_deleted"})
    assert row["account_status"] == "deleted" and "app_look" not in row


@pytest.mark.parametrize("change", [{"barn": {"dunning_restricted": True}}, {"user": {"role_status": "pending_review"}}])
def test_a_read_only_barn_or_a_pending_person_can_still_choose(app_client, isolated_app_database, change):
    db = isolated_app_database
    headers = _person(db, "look_held")
    db.barns.update_one({"id": BARN}, {"$set": change.get("barn", {"name": "Look Barn"})})
    db.users.update_one({"id": "look_held"}, {"$set": change.get("user", {"full_name": "Held"})})
    assert app_client.put("/api/account/look", json={"look": "lagoon"}, headers=headers).status_code == 200
    assert db.users.find_one({"id": "look_held"})["app_look"] == "lagoon"
