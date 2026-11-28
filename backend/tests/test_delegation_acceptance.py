"""FF-04-R004 PR 1 (Identity plan #1672, row 3): a delegation is offered, then accepted.

With ``IDENTITY_FEATURES=delegation_acceptance`` on, a new delegation is an offer: it is stored ``pending`` and grants
nothing until the person it names accepts it with ``POST /delegations/{id}/respond``. Accepting makes it ``active``,
so the readers that match ``active`` (the session merge, training programs, lesson cover) see it as they see any
delegation; declining makes it ``declined``. Only that person answers, and only once. An offer nobody answered lapses
at its ``ends_at``. The delegator or a manager can withdraw one before it is answered. An ended account and a departed
member of staff end the offers they gave or received, as they end live delegations.

With the switch off, a delegation is ``active`` at once, the respond route is not found, and revoke refuses anything
that is not ``active``, as today. Delegations that are already ``active`` when the switch comes on stay ``active``.

Run in-process through the real app and the permission core, on real MongoDB."""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone

from motor.motor_asyncio import AsyncIOMotorClient

from core.auth import create_token

BARN = "barn_r004"
OTHER_BARN = "barn_r004_other"
SWITCH = "delegation_acceptance"
CAP = "incident:resolve"
REASON = "Cover while away"

ADMIN = ("d_admin", "admin")
MANAGER = ("d_manager", "barn_manager")
GROOM = ("d_groom", "groom")
OWNER = ("d_owner", "horse_owner")
ELSEWHERE = ("d_elsewhere", "groom")


def _switch(monkeypatch, on: bool) -> None:
    """Add or remove only this PR's token, so any other identity switch the run has set is left as it was."""
    tokens = [t.strip() for t in os.environ.get("IDENTITY_FEATURES", "").split(",") if t.strip() and t.strip() != SWITCH]
    if on:
        tokens.append(SWITCH)
    if tokens:
        monkeypatch.setenv("IDENTITY_FEATURES", ",".join(tokens))
    else:
        monkeypatch.delenv("IDENTITY_FEATURES", raising=False)


def _headers(who, barn=BARN):
    uid, role = who
    return {"Authorization": f"Bearer {create_token(uid, role, barn)}"}


def _seed(db):
    db.barns.insert_many([{"id": BARN, "name": "R004 Barn", "status": "active"},
                          {"id": OTHER_BARN, "name": "Other Barn", "status": "active"}])
    for (uid, role), name, barn in ((ADMIN, "Ada Admin", BARN), (MANAGER, "Max Manager", BARN),
                                    (GROOM, "Gus Groom", BARN), (OWNER, "Olive Owner", BARN),
                                    (ELSEWHERE, "Elle Elsewhere", OTHER_BARN)):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": name, "role": role,
                             "barn_id": barn, "email_verified": True, "account_status": "active",
                             "role_status": "active", "minor_status": "adult"})


def _offer(client, *, by=ADMIN, to=GROOM[0], days=2):
    end = (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()
    return client.post("/api/delegations", headers=_headers(by),
                       json={"to_user_id": to, "capabilities": [CAP], "ends_at": end, "reason": REASON})


def _respond(client, delegation_id, decision, *, who=GROOM, barn=BARN, reason=None):
    body = {"decision": decision}
    if reason is not None:
        body["reason"] = reason
    return client.post(f"/api/delegations/{delegation_id}/respond", headers=_headers(who, barn), json=body)


def _revoke(client, delegation_id, *, who=ADMIN):
    return client.post(f"/api/delegations/{delegation_id}/revoke", headers=_headers(who), json={"reason": "Not needed"})


def _listing(client, who):
    r = client.get("/api/delegations", headers=_headers(who))
    assert r.status_code == 200, r.text
    return r.json()


def _row(db, delegation_id):
    return db.delegations.find_one({"id": delegation_id}, {"_id": 0})


def _audited(db, delegation_id):
    return [a["action"] for a in db.audit_log.find({"resource_type": "delegation", "resource_id": delegation_id})]


# ----------------------------------------------------------------------------- switch on


def test_with_the_switch_on_a_new_delegation_is_an_offer_that_grants_nothing(client, isolated_app_database,
                                                                              monkeypatch):
    db = isolated_app_database
    _seed(db)
    _switch(monkeypatch, True)
    r = _offer(client)
    assert r.status_code == 201, r.text
    offered = r.json()
    assert offered["status"] == "pending" and "_id" not in offered
    assert _row(db, offered["id"])["status"] == "pending"
    assert _listing(client, GROOM)["active_for_me"] == []
    listed = {d["id"]: d for d in _listing(client, GROOM)["delegations"]}
    assert listed[offered["id"]]["live"] is False and listed[offered["id"]]["lapsed"] is False
    assert _audited(db, offered["id"]) == ["delegation.offered"]


def test_the_delegate_accepts_and_holds_the_capability_until_it_ends(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    _switch(monkeypatch, True)
    offered = _offer(client).json()
    r = _respond(client, offered["id"], "accept")
    assert r.status_code == 200, r.text
    accepted = r.json()
    assert accepted["status"] == "active" and accepted["accepted_at"] and "_id" not in accepted
    assert accepted == _row(db, offered["id"])
    assert _listing(client, GROOM)["active_for_me"] == [CAP]
    assert _audited(db, offered["id"]) == ["delegation.offered", "delegation.accepted"]
    # It ends at its ends_at like any delegation.
    db.delegations.update_one({"id": offered["id"]},
                              {"$set": {"ends_at": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()}})
    assert _listing(client, GROOM)["active_for_me"] == []


def test_the_delegate_declines_and_holds_nothing(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    _switch(monkeypatch, True)
    offered = _offer(client).json()
    r = _respond(client, offered["id"], "decline", reason="I am away that week too")
    assert r.status_code == 200, r.text
    declined = r.json()
    assert declined["status"] == "declined" and declined["declined_at"]
    assert declined["decline_reason"] == "I am away that week too"
    assert declined == _row(db, offered["id"])
    assert _listing(client, GROOM)["active_for_me"] == []
    assert _audited(db, offered["id"]) == ["delegation.offered", "delegation.declined"]


def test_only_the_person_it_names_answers_an_offer(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    _switch(monkeypatch, True)
    offered = _offer(client).json()
    for who in (ADMIN, MANAGER, OWNER):  # in the barn: the delegator, a manager, another member
        r = _respond(client, offered["id"], "accept", who=who)
        assert r.status_code == 403, (who, r.status_code, r.text)
        assert r.json()["detail"] == "Only the person this delegation is offered to can answer it"
    r = _respond(client, offered["id"], "accept", who=ELSEWHERE, barn=OTHER_BARN)  # another barn: not found
    assert r.status_code == 404, r.text
    assert _row(db, offered["id"])["status"] == "pending"
    assert _listing(client, GROOM)["active_for_me"] == []
    assert _audited(db, offered["id"]) == ["delegation.offered"]


def test_an_offer_is_answered_once(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    _switch(monkeypatch, True)
    for first, second in (("accept", "accept"), ("accept", "decline"), ("decline", "accept"), ("decline", "decline")):
        offered = _offer(client).json()
        assert _respond(client, offered["id"], first).status_code == 200
        settled = _row(db, offered["id"])
        r = _respond(client, offered["id"], second)
        assert r.status_code == 409, (first, second, r.text)
        assert r.json()["detail"] == "This offer has already been answered or withdrawn"
        assert _row(db, offered["id"]) == settled
    # Answered, and then past its end: still reported as answered, not as lapsed.
    offered = _offer(client).json()
    assert _respond(client, offered["id"], "decline").status_code == 200
    db.delegations.update_one({"id": offered["id"]},
                              {"$set": {"ends_at": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()}})
    r = _respond(client, offered["id"], "accept")
    assert r.status_code == 409 and r.json()["detail"] == "This offer has already been answered or withdrawn", r.text


def test_an_answer_that_loses_to_a_withdrawal_changes_nothing(client, isolated_app_database, monkeypatch):
    """The answer is written only while the offer is still pending as it was read. A withdrawal that lands after the
    read and before the write wins, and the answer is refused."""
    from core import delegation

    db = isolated_app_database
    _seed(db)
    _switch(monkeypatch, True)
    offered = _offer(client).json()
    write = delegation.access_update

    async def withdrawn_first(*args, **kwargs):
        db.delegations.update_one({"id": offered["id"]}, {"$set": {"status": "revoked", "revoke_reason": "Race"}})
        return await write(*args, **kwargs)

    monkeypatch.setattr(delegation, "access_update", withdrawn_first)
    r = _respond(client, offered["id"], "accept")
    monkeypatch.setattr(delegation, "access_update", write)
    assert r.status_code == 409, r.text
    assert r.json()["detail"] == "This offer has already been answered or withdrawn"
    assert _row(db, offered["id"])["status"] == "revoked" and "accepted_at" not in _row(db, offered["id"])
    assert _listing(client, GROOM)["active_for_me"] == []
    assert _audited(db, offered["id"]) == ["delegation.offered"]


def test_an_offer_nobody_answered_lapses_at_its_ends_at(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    _switch(monkeypatch, True)
    offered = _offer(client).json()
    db.delegations.update_one({"id": offered["id"]},
                              {"$set": {"ends_at": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()}})
    r = _respond(client, offered["id"], "accept")
    assert r.status_code == 409, r.text
    assert r.json()["detail"] == "This offer has lapsed"
    assert _row(db, offered["id"])["status"] == "pending"
    listed = {d["id"]: d for d in _listing(client, GROOM)["delegations"]}
    assert listed[offered["id"]]["lapsed"] is True and listed[offered["id"]]["live"] is False
    assert _listing(client, GROOM)["active_for_me"] == []


def test_the_delegator_or_a_manager_withdraws_an_unanswered_offer(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    _switch(monkeypatch, True)
    for who in (ADMIN, MANAGER):
        offered = _offer(client).json()
        r = _revoke(client, offered["id"], who=who)
        assert r.status_code == 200, (who, r.text)
        assert r.json()["status"] == "revoked" and _row(db, offered["id"])["status"] == "revoked"
        r = _respond(client, offered["id"], "accept")
        assert r.status_code == 409, r.text
        assert _listing(client, GROOM)["active_for_me"] == []
        assert _audited(db, offered["id"]) == ["delegation.offered", "delegation.revoked"]
    # Another member may not withdraw it, as they may not revoke a live one.
    offered = _offer(client).json()
    assert _revoke(client, offered["id"], who=OWNER).status_code == 403
    assert _row(db, offered["id"])["status"] == "pending"


def test_a_live_delegation_stays_live_when_the_switch_comes_on(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    _switch(monkeypatch, False)
    granted = _offer(client).json()
    assert granted["status"] == "active"
    _switch(monkeypatch, True)
    assert _row(db, granted["id"])["status"] == "active"
    assert _listing(client, GROOM)["active_for_me"] == [CAP]
    r = _respond(client, granted["id"], "decline")  # nothing to answer: it was granted under the old rule
    assert r.status_code == 409, r.text
    assert _row(db, granted["id"])["status"] == "active"


def test_an_ended_account_or_departed_staff_ends_the_offers_it_gave_or_received(client, isolated_app_database,
                                                                                monkeypatch):
    from core import barn_staff_end
    from core.delegation import end_for_account

    db = isolated_app_database
    _seed(db)
    _switch(monkeypatch, True)
    admin_to_owner = _offer(client, by=ADMIN, to=OWNER[0]).json()
    admin_to_groom = _offer(client, by=ADMIN, to=GROOM[0]).json()
    manager_to_groom = _offer(client, by=MANAGER, to=GROOM[0]).json()
    manager_to_owner = _offer(client, by=MANAGER, to=OWNER[0]).json()
    now = datetime.now(timezone.utc).isoformat()

    async def end():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=3000)
        try:
            store = motor[db.name]
            ended = await end_for_account(store, ADMIN[0], now=now)  # the admin's account ends: it gave two
            # The groom leaves the barn's staff: of what is left, they received one.
            staff = await barn_staff_end._end_grants_here(store, GROOM[0], BARN,
                                                          {"id": MANAGER[0], "full_name": "Max Manager"}, now)
            return ended, staff
        finally:
            motor.close()

    ended, staff = asyncio.run(end())
    assert ended == 2 and staff["delegations"] == 1
    rows = (admin_to_owner, admin_to_groom, manager_to_groom, manager_to_owner)
    assert [_row(db, d["id"])["status"] for d in rows] == ["revoked", "revoked", "revoked", "pending"]
    assert _respond(client, manager_to_groom["id"], "accept").status_code == 409


# ----------------------------------------------------------------------------- switch off


def test_with_the_switch_off_a_delegation_is_active_at_once_and_there_is_no_answer_to_give(client,
                                                                                           isolated_app_database,
                                                                                           monkeypatch):
    db = isolated_app_database
    _seed(db)
    _switch(monkeypatch, False)
    r = _offer(client)
    assert r.status_code == 201, r.text
    granted = r.json()
    assert granted["status"] == "active"
    assert _listing(client, GROOM)["active_for_me"] == [CAP]
    assert _audited(db, granted["id"]) == ["delegation.granted"]
    r = _respond(client, granted["id"], "accept")
    assert r.status_code == 404, r.text
    assert _row(db, granted["id"]) == granted


def test_with_the_switch_off_revoke_still_refuses_a_delegation_that_is_not_active(client, isolated_app_database,
                                                                                  monkeypatch):
    """An offer made while the switch was on, seen after it is turned off: it grants nothing (it is not ``active``)
    and revoke answers as it does today for anything not ``active``."""
    db = isolated_app_database
    _seed(db)
    _switch(monkeypatch, True)
    offered = _offer(client).json()
    _switch(monkeypatch, False)
    r = _revoke(client, offered["id"])
    assert r.status_code == 409, r.text
    assert r.json()["detail"] == "Delegation is not active"
    assert _row(db, offered["id"])["status"] == "pending"
    assert _listing(client, GROOM)["active_for_me"] == []
