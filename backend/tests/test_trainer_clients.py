"""C72 slice c (FACILITY_FEATURES=trainer_authority). Founder, 3 Nov 2026: a trainer has authority for a horse "if the
horse owner's profile is attached to the trainer's profile"; Q1: the trainer invites the owner as a client and the owner
accepts, a two-way link either side can end. A minor's verified guardian stands in; a minor's own account never acts.
Real app and MongoDB."""
from __future__ import annotations

import asyncio
import os

import pytest

from core.auth import create_token

BARN = "barn_tcl"
ROOT = "/api/trainer-authority/clients"
USERS = {"owner_o": "horse_owner", "owner_q": "horse_owner", "trainer_t": "trainer", "trainer_u": "trainer",
         "mgr_m": "barn_manager", "parent_p": "parent", "groom_g": "groom"}


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}", "Content-Type": "application/json"}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Clients Barn", "status": "active"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.replace("_", " ").title(),
                             "role": role, "barn_id": BARN, "email_verified": True, "account_status": "active",
                             "role_status": "active"})
    db.horses.insert_many([{"id": "h_ace", "barn_id": BARN, "name": "Ace", "owner_id": "owner_o"},
                           {"id": "h_bo", "barn_id": BARN, "name": "Bo", "owner_id": "owner_q"}])
    return db


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "trainer_authority")


def roster(db, trainer="trainer_t"):
    async def run():
        from motor.motor_asyncio import AsyncIOMotorClient
        from core import community_help
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await community_help.trainer_roster_horse_ids(motor[db.name], BARN, trainer)
        finally:
            motor.close()
    return asyncio.run(run())


def invite(client, who="owner_o", trainer="trainer_t", **extra):
    return client.post(ROOT, headers=h(trainer), json={"client_user_id": who, **extra})


def act(client, user, link, action):
    return client.post(f"{ROOT}/{link['id']}/{action}", headers=h(user), json={"version": link["version"]})


def test_with_the_switch_off_nothing_runs(client, db):
    assert client.get(ROOT, headers=h("trainer_t")).status_code == 404
    assert invite(client).status_code == 404


def test_an_accepted_invitation_brings_the_clients_horses_and_ending_it_takes_them_away(client, db, on):
    names = [c["user_id"] for c in client.get(f"{ROOT}/candidates", headers=h("trainer_t")).json()["candidates"]]
    assert "owner_o" in names and "groom_g" not in names and "trainer_t" not in names
    link = invite(client).json()
    assert (link["state"], link["side"], link["can_withdraw"]) == ("invited", "trainer", True)
    told = db.notifications.find_one({"user_id": "owner_o", "event_type": "trainer_client.invited"})
    assert told and told["link"] == "/trainer-connections"
    assert "owner_o" not in [c["user_id"] for c in client.get(f"{ROOT}/candidates", headers=h("trainer_t")).json()["candidates"]]
    assert roster(db) == set()                                                         # not yet: an invitation only
    mine = client.get(ROOT, headers=h("owner_o")).json()["links"][0]
    assert (mine["side"], mine["can_accept"], mine["can_withdraw"]) == ("client", True, False)
    accepted = act(client, "owner_o", link, "accept").json()
    assert accepted["state"] == "active" and roster(db) == {"h_ace"}
    assert db.notifications.count_documents({"user_id": "trainer_t", "event_type": "trainer_client.active"}) == 1
    assert act(client, "owner_o", accepted, "end").json()["state"] == "ended" and roster(db) == set()
    assert db.notifications.count_documents({"user_id": "trainer_t", "event_type": "trainer_client.ended"}) == 1


def test_either_side_ends_and_only_the_right_side_answers(client, db, on):
    link = invite(client).json()
    assert act(client, "trainer_t", link, "accept").status_code == 403            # the trainer cannot accept
    assert act(client, "owner_o", link, "withdraw").status_code == 403            # the client cannot withdraw
    assert act(client, "trainer_u", link, "accept").status_code == 404            # not a party
    assert act(client, "owner_o", {**link, "version": 9}, "accept").json()["detail"]["code"] == "connection_changed"
    active = act(client, "owner_o", link, "accept").json()
    assert act(client, "trainer_t", active, "end").json()["state"] == "ended"      # the trainer ends it too
    again = invite(client).json()                                                  # and may invite afresh
    assert act(client, "trainer_t", again, "withdraw").json()["state"] == "withdrawn"
    third = invite(client).json()
    assert act(client, "owner_o", third, "decline").json()["state"] == "declined" and roster(db) == set()


def test_who_may_invite_and_whom(client, db, on):
    assert invite(client, trainer="mgr_m").status_code == 403
    assert invite(client, who="groom_g").status_code == 422
    assert invite(client, who="trainer_t").status_code == 422
    first = invite(client, request_id="req-tcl-0001").json()
    again = invite(client, request_id="req-tcl-0001").json()
    assert again["replayed"] is True and again["id"] == first["id"]
    assert invite(client, who="owner_q", request_id="req-tcl-0001").json()["detail"]["code"] == "request_id_reused"
    assert invite(client).json()["detail"]["code"] == "already_linked"
    assert invite(client, trainer="trainer_u").status_code == 200                 # another trainer's own link


def test_a_minors_own_account_is_not_invited_and_the_guardian_brings_the_minors_horses(client, db, on, monkeypatch):
    async def resolve(db_, *, barn_id, user_ids):
        return [{"user_id": "owner_q", "guardian_user_ids": ["parent_p"]}] if "owner_q" in list(user_ids) else []
    monkeypatch.setattr("core.minor_communication.resolve_minor_recipients", resolve)
    assert invite(client, who="owner_q").status_code == 422
    from core import care_item_instructions as ci

    async def guarded(db_, user, barn_id):
        return ["h_bo"] if user.get("id") == "parent_p" else []
    monkeypatch.setattr(ci, "guardian_horse_ids", guarded)
    link = invite(client, who="parent_p").json()
    act(client, "parent_p", link, "accept")
    assert roster(db) == {"h_bo"}


def test_a_client_who_is_no_longer_a_member_brings_nothing(client, db, on):
    link = invite(client).json()
    act(client, "owner_o", link, "accept")
    assert roster(db) == {"h_ace"}
    db.users.update_one({"id": "owner_o"}, {"$set": {"account_status": "suspended"}})
    assert roster(db) == set()


def test_a_minor_cannot_accept_and_a_guardians_archived_or_lapsed_horses_do_not_count(client, db, on, monkeypatch):
    link = invite(client, who="owner_q").json()
    async def resolve(db_, *, barn_id, user_ids):                                   # owner_q now reads as a minor
        return [{"user_id": "owner_q", "guardian_user_ids": ["parent_p"]}] if "owner_q" in list(user_ids) else []
    monkeypatch.setattr("core.minor_communication.resolve_minor_recipients", resolve)
    assert act(client, "owner_q", link, "accept").status_code == 403
    from core import care_item_instructions as ci
    guarded = {"ids": ["h_bo", "h_gone"]}

    async def guardian_horses(db_, user, barn_id):
        return guarded["ids"] if user.get("id") == "parent_p" else []
    monkeypatch.setattr(ci, "guardian_horse_ids", guardian_horses)
    db.horses.insert_one({"id": "h_gone", "barn_id": BARN, "name": "Gone", "owner_id": "owner_q",
                          "archived_at": "2026-11-01T00:00:00+00:00"})
    act(client, "parent_p", invite(client, who="parent_p").json(), "accept")
    assert roster(db) == {"h_bo"}                                                  # the archived horse is not counted
    guarded["ids"] = []                                                            # the guardian link lapsed
    assert roster(db) == set()


def test_another_barns_member_never_reaches_a_link_and_a_trainer_no_longer_a_trainer_holds_nothing(client, db, on):
    link = invite(client).json()
    db.users.insert_one({"id": "owner_x", "email": "owner_x@example.test", "full_name": "Owner X", "role": "horse_owner",
                         "barn_id": "barn_x", "email_verified": True, "account_status": "active", "role_status": "active"})
    other = {"Authorization": f"Bearer {create_token('owner_x', 'horse_owner', 'barn_x')}"}
    assert client.post(f"{ROOT}/{link['id']}/accept", headers=other, json={"version": 1}).status_code == 404
    act(client, "owner_o", link, "accept")
    assert roster(db) == {"h_ace"}
    db.users.update_one({"id": "trainer_t"}, {"$set": {"role": "groom"}})
    assert roster(db) == set()


def test_withdrawing_tells_the_invited_person(client, db, on):
    link = invite(client).json()
    act(client, "trainer_t", link, "withdraw")
    told = db.notifications.find_one({"user_id": "owner_o", "event_type": "trainer_client.withdrawn"})
    assert told and told["category"] == "trainer_clients"
