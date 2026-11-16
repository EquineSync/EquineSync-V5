"""FD-2026-10-05-50: one sign-in, several barns. The client names the barn in
`X-Active-Barn`; the membership is checked on every request and the request
then runs in that barn with that membership's role."""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException

os.environ.setdefault("MONGO_URL", "mongodb" + "://127.0.0.1:27017/?serverSelectionTimeoutMS=3000")
os.environ.setdefault("DB_NAME", "test_database")
BACKEND = Path(__file__).resolve().parents[1]
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from test_owner_sees_everything import _RichDB  # noqa: E402
from core import active_barn as ab  # noqa: E402


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def _db() -> _RichDB:
    db = _RichDB()
    db.barns.rows += [{"id": "barn-a", "name": "Alder Farm"}, {"id": "barn-b", "name": "Birch Stables"}, {"id": "barn-c", "name": "Cedar Yard"}]
    db.account_memberships.rows += [
        {"id": "am-mirror", "user_id": "olive", "source": "users_mirror", "account_type": "facility", "barn_id": "barn-a", "account_id": "barn-a",
         "role": "horse_owner", "membership_status": "active"},
        {"id": "am-b", "user_id": "olive", "source": "invite", "account_type": "facility", "barn_id": "barn-b", "account_id": "barn-b",
         "role": "trainer", "membership_status": "active"},
        {"id": "am-c", "user_id": "olive", "source": "invite", "account_type": "facility", "barn_id": "barn-c", "account_id": "barn-c",
         "role": "horse_owner", "membership_status": "suspended"},
        {"id": "am-other", "user_id": "otto", "source": "invite", "account_type": "facility", "barn_id": "barn-c", "account_id": "barn-c",
         "role": "admin", "membership_status": "active"},
    ]
    return db


def _olive():
    return {"id": "olive", "role": "horse_owner", "barn_id": "barn-a", "workspace": "barn"}


def test_with_no_header_the_person_is_in_their_home_barn():
    for requested in (None, "", "  ", "barn-a"):
        user = _olive()
        _run(ab.apply_active_barn(_db(), user, requested))
        assert (user["barn_id"], user["role"], user["home_barn_id"]) == ("barn-a", "horse_owner", "barn-a")


def test_a_member_acts_in_the_other_barn_with_that_memberships_role():
    user = _olive()
    _run(ab.apply_active_barn(_db(), user, "barn-b"))
    assert (user["barn_id"], user["role"]) == ("barn-b", "trainer")
    assert (user["home_barn_id"], user["home_role"], user["active_membership_id"]) == ("barn-a", "horse_owner", "am-b")


def test_a_switch_keeps_the_home_workspace_beside_the_home_barn_and_role():
    user = {**_olive(), "workspace": "private"}
    _run(ab.apply_active_barn(_db(), user, "barn-b"))
    assert (user["workspace"], user["home_workspace"]) == ("barn", "private")


@pytest.mark.parametrize("requested", ["barn-c", "barn-nowhere", "primary"])
def test_the_header_grants_nothing_a_membership_does_not(requested):
    """A suspended membership, another person's membership and a barn that
    does not exist are all refused; the header is never trusted alone."""
    user = _olive()
    with pytest.raises(HTTPException) as exc:
        _run(ab.apply_active_barn(_db(), user, requested))
    assert exc.value.status_code == 403 and exc.value.detail == ab.NOT_A_MEMBER
    assert user["barn_id"] == "barn-a" and user["role"] == "horse_owner"


def test_the_switcher_lists_home_first_and_marks_the_active_barn():
    db = _db()
    user = _olive()
    _run(ab.apply_active_barn(db, user, "barn-b"))
    barns = _run(ab.barns_for(db, user))
    assert [(b["barn_id"], b["name"], b["role"], b["home"], b["active"]) for b in barns] == [
        ("barn-a", "Alder Farm", "horse_owner", True, False), ("barn-b", "Birch Stables", "trainer", False, True)]
    solo = {"id": "otto-2", "role": "rider", "barn_id": "barn-a"}
    _run(ab.apply_active_barn(db, solo, None))
    assert len(_run(ab.barns_for(db, solo))) == 1


def test_the_barn_is_chosen_where_every_request_gets_its_barn():
    src = (BACKEND / "core" / "auth.py").read_text()
    body = src[src.index("async def get_current_user"):]
    assert body.index('user["barn_id"] = resolve_barn_id(user)') < body.index("await apply_active_barn(db, user,") < body.index("active_delegated_capabilities(db, user)")
    assert "request.headers.get(_ACTIVE_BARN_HEADER) if request is not None else None" in body


def test_through_the_real_sign_in_path_the_header_moves_the_whole_request(client, isolated_app_database):
    """The same account, the same token: with the header it reads barn B's
    horses with barn B's role; without it, barn A's; a barn it does not belong
    to is refused."""
    import uuid
    from core.auth import create_token, hash_pwd
    db = isolated_app_database
    a, b, c = (f"barn_{uuid.uuid4().hex[:8]}" for _ in range(3))
    db.barns.insert_many([{"id": a, "name": "Alder Farm"}, {"id": b, "name": "Birch Stables"}, {"id": c, "name": "Cedar Yard"}])
    uid = f"u_{uuid.uuid4().hex[:10]}"
    db.users.insert_one({"id": uid, "email": f"{uid}@example.com", "full_name": "Two Barns", "role": "barn_manager", "barn_id": a,
                         "password_hash": hash_pwd("securepass1"), "email_verified": True})
    db.account_memberships.insert_one({"id": f"am_{uuid.uuid4().hex[:10]}", "compatibility_key": f"invite:{b}:{uid}:trainer", "user_id": uid,
                                       "source": "invite", "account_type": "facility", "account_id": b, "barn_id": b, "role": "trainer",
                                       "membership_status": "active", "is_primary": False})
    db.horses.insert_many([{"id": f"h_a_{uid}", "barn_id": a, "name": "At Alder"}, {"id": f"h_b_{uid}", "barn_id": b, "name": "At Birch", "trainer_id": uid}])
    token = {"Authorization": f"Bearer {create_token(uid, 'barn_manager', a)}"}

    # a person in a private workspace reads their own (empty) workspace, not a 404
    from core import barn_joining
    solo = f"u_{uuid.uuid4().hex[:10]}"
    db.users.insert_one({"id": solo, "email": f"{solo}@example.com", "full_name": "Solo", "role": "horse_owner",
                         "password_hash": hash_pwd("securepass1"), "email_verified": True, **barn_joining.signup_workspace_fields({"id": solo})})
    solo_token = {"Authorization": f"Bearer {create_token(solo, 'horse_owner', None)}"}
    assert client.get("/api/horses", headers=solo_token).status_code == 200
    assert client.get("/api/horses", headers=solo_token).json() == []

    home = client.get("/api/auth/me", headers=token).json()
    assert (home["barn_id"], home["role"], home["barn_name"]) == (a, "barn_manager", "Alder Farm")
    assert [(x["barn_id"], x["home"], x["active"]) for x in home["barns"]] == [(a, True, True), (b, False, False)]
    assert [h["name"] for h in client.get("/api/horses", headers=token).json()] == ["At Alder"]

    away = {**token, "X-Active-Barn": b}
    there = client.get("/api/auth/me", headers=away).json()
    assert (there["barn_id"], there["role"], there["barn_name"]) == (b, "trainer", "Birch Stables")
    assert not {"home_role", "home_workspace", "active_membership_id"} & set(there)   # internal to the request
    assert [(x["barn_id"], x["active"]) for x in there["barns"]] == [(a, False), (b, True)]
    assert [h["name"] for h in client.get("/api/horses", headers=away).json()] == ["At Birch"]
    # the role is the membership's: a trainer in barn B cannot read barn B's staff invitations as a manager would
    assert client.get("/api/staff-invites", headers=away).status_code == 403
    assert client.get("/api/staff-invites", headers=token).status_code == 200

    refused = client.get("/api/horses", headers={**token, "X-Active-Barn": c})
    assert refused.status_code == 403 and refused.json()["detail"] == "You are not a member of that barn"
    assert db.users.find_one({"id": uid})["barn_id"] == a  # nothing about the account was rewritten

