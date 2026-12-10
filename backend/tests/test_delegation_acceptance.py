"""FF-04-R004 PR 1 (Identity plan #1672, row 3): a delegation is offered, then accepted.

With ``IDENTITY_FEATURES=delegation_acceptance`` on, a new delegation is an offer: it is stored ``pending`` and grants
nothing until the person it names accepts it with ``POST /delegations/{id}/respond``. Accepting makes it ``active``,
so the readers that match ``active`` (the session merge, training programs, lesson cover) see it as they see any
delegation; declining makes it ``declined``. Only that person answers, and only once. An offer nobody answered lapses
at its ``ends_at``. The delegator or a manager can withdraw one before it is answered. An ended account and a departed
member of staff end the offers they gave or received, as they end ``active`` ones.

A new delegation's window is stored in UTC whatever the switch says (#1761), so the readers that compare its
``ends_at`` text agree with the moment its end falls. With the switch off, a delegation is ``active`` at once, and the
respond route answers 404 to a signed-in caller with a valid body. (The route exists with the switch off,
so it answers 401 and 422 as any route does, and is listed in the API schema.) An offer left ``pending`` from a time the switch
was on can still be withdrawn with it off. Delegations that are already ``active`` when the switch comes on stay
``active``.

Run in-process through the real app, on real MongoDB. What a delegation grants is read from the delegate's own
``active_for_me``. The account-end, staff-end and offboarding-preview steps are called directly."""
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
TRAINER = ("d_trainer", "trainer")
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
                                    (TRAINER, "Tess Trainer", BARN),
                                    (GROOM, "Gus Groom", BARN), (OWNER, "Olive Owner", BARN),
                                    (ELSEWHERE, "Elle Elsewhere", OTHER_BARN)):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": name, "role": role,
                             "barn_id": barn, "email_verified": True, "account_status": "active",
                             "role_status": "active", "minor_status": "adult"})


def _offer(client, *, by=ADMIN, to=GROOM[0], days=2, cap=CAP, ends_at=None, starts_at=None):
    end = ends_at or (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()
    body = {"to_user_id": to, "capabilities": [cap], "ends_at": end, "reason": REASON}
    if starts_at:
        body["starts_at"] = starts_at
    return client.post("/api/delegations", headers=_headers(by), json=body)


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
        assert r.json()["detail"] == "This delegation is not awaiting an answer"
        assert _row(db, offered["id"]) == settled
    # Answered, and then past its end: still reported as answered, not as lapsed.
    offered = _offer(client).json()
    assert _respond(client, offered["id"], "decline").status_code == 200
    db.delegations.update_one({"id": offered["id"]},
                              {"$set": {"ends_at": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()}})
    r = _respond(client, offered["id"], "accept")
    assert r.status_code == 409 and r.json()["detail"] == "This delegation is not awaiting an answer", r.text


def test_an_answer_that_loses_to_a_withdrawal_changes_nothing(client, isolated_app_database, monkeypatch):
    """The answer is written only while the offer is still pending. A withdrawal that lands after the read and before
    the write wins, and the answer is refused."""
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
    assert r.json()["detail"] == "This delegation is not awaiting an answer"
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
    # At the very moment of its end, it has lapsed.
    from core import delegation
    edge = _offer(client).json()
    end = datetime.fromisoformat(_row(db, edge["id"])["ends_at"])
    monkeypatch.setattr(delegation, "_now", lambda: end)
    r = _respond(client, edge["id"], "accept")
    assert r.status_code == 409 and r.json()["detail"] == "This offer has lapsed", r.text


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
    # A trainer who is not a manager withdraws their own offer.
    offered = _offer(client, by=TRAINER, cap="training:write").json()
    assert offered["status"] == "pending", offered
    r = _revoke(client, offered["id"], who=TRAINER)
    assert r.status_code == 200 and r.json()["status"] == "revoked", r.text
    # Another member may not withdraw one, as they may not revoke a live one.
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


def test_a_withdrawal_that_loses_to_an_answer_changes_nothing(client, isolated_app_database, monkeypatch):
    """With the switch on, a withdrawal is written only while the row holds the status it was read with. An answer
    that lands after the read and before the write wins, and the withdrawal is refused."""
    from core import delegation

    db = isolated_app_database
    _seed(db)
    _switch(monkeypatch, True)
    offered = _offer(client).json()
    write = delegation.access_update

    async def declined_first(*args, **kwargs):
        db.delegations.update_one({"id": offered["id"]}, {"$set": {"status": "declined", "decline_reason": "Race"}})
        return await write(*args, **kwargs)

    monkeypatch.setattr(delegation, "access_update", declined_first)
    r = _revoke(client, offered["id"])
    monkeypatch.setattr(delegation, "access_update", write)
    assert r.status_code == 409, r.text
    assert r.json()["detail"] == "This delegation changed before it could be revoked; nothing was changed"
    row = _row(db, offered["id"])
    assert row["status"] == "declined" and "revoked_at" not in row
    assert _audited(db, offered["id"]) == ["delegation.offered"]


def test_an_offer_lapses_at_its_real_end_whatever_offset_it_was_given_in(client, isolated_app_database, monkeypatch):
    """A row whose ``ends_at`` carries another offset (written here by hand: new offers are stored in UTC) lapses at
    its real end. The lapse is decided on the moment, not on the text: an offer whose end passed half an hour ago
    reads as lapsed even when its stored text sorts after the time now."""
    db = isolated_app_database
    _seed(db)
    _switch(monkeypatch, True)
    offered = _offer(client).json()
    plus_five = timezone(timedelta(hours=5))
    ended = (datetime.now(timezone.utc) - timedelta(minutes=30)).astimezone(plus_five).isoformat()
    assert ended > datetime.now(timezone.utc).isoformat()  # the text alone would call it current
    db.delegations.update_one({"id": offered["id"]}, {"$set": {"ends_at": ended}})
    r = _respond(client, offered["id"], "accept")
    assert r.status_code == 409 and r.json()["detail"] == "This offer has lapsed", r.text
    assert {d["id"]: d for d in _listing(client, GROOM)["delegations"]}[offered["id"]]["lapsed"] is True
    # And one whose end, in the same offset, is still ahead is current.
    later = (datetime.now(timezone.utc) + timedelta(hours=1)).astimezone(plus_five).isoformat()
    db.delegations.update_one({"id": offered["id"]}, {"$set": {"ends_at": later}})
    assert {d["id"]: d for d in _listing(client, GROOM)["delegations"]}[offered["id"]]["lapsed"] is False
    assert _respond(client, offered["id"], "accept").status_code == 200


def test_a_staff_end_left_part_way_is_still_owed_while_an_offer_it_should_end_is_open(client, isolated_app_database,
                                                                                    monkeypatch):
    """A staff end that failed after the move is still owed while anything it ends is still open, so the barn can
    finish it. An offer not yet answered is one of those, whether or not the switch is on now (one can be left from a
    time it was on), and the offboarding preview lists it with what will happen to it."""
    from core import barn_staff_end, staff_offboarding

    db = isolated_app_database
    _seed(db)
    _switch(monkeypatch, True)
    end = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
    db.delegations.insert_many([
        {"id": "dlg_to_departed", "barn_id": BARN, "status": "pending", "from_user_id": ADMIN[0],
         "to_user_id": "d_departed", "capabilities": [CAP], "starts_at": datetime.now(timezone.utc).isoformat(),
         "ends_at": end, "reason": REASON},
        {"id": "dlg_from_departed", "barn_id": BARN, "status": "pending", "from_user_id": "d_departed",
         "to_user_id": GROOM[0], "capabilities": [CAP], "starts_at": datetime.now(timezone.utc).isoformat(),
         "ends_at": end, "reason": REASON}])
    # Left the staff list for a private workspace; the end here did not finish.
    departed = {"id": "d_departed", "barn_id": "private-d_departed", "workspace": "private",
                "staff_ended_from_barn_id": BARN}

    async def check():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=3000)
        try:
            store = motor[db.name]
            owed = await barn_staff_end.resumable(store, departed, BARN)
            _switch(monkeypatch, False)
            owed_off = await barn_staff_end.resumable(store, departed, BARN)
            _switch(monkeypatch, True)
            access = await staff_offboarding._access(store, BARN, "d_departed", set())
            await store.delegations.update_many({"id": {"$in": ["dlg_to_departed", "dlg_from_departed"]}},
                                                {"$set": {"status": "revoked"}})
            settled = await barn_staff_end.resumable(store, departed, BARN)
            return owed, owed_off, access, settled
        finally:
            motor.close()

    owed, owed_off, access, settled = asyncio.run(check())
    assert owed is True and owed_off is True and settled is False
    listed = {(i["kind"], i["id"]): i for i in access["received"] + access["given"]}
    assert listed[("delegation", "dlg_to_departed")]["status"] == "pending"
    assert listed[("delegation", "dlg_from_departed")]["status"] == "pending"
    assert (listed[("delegation", "dlg_to_departed")]["on_account_end"],
            listed[("delegation", "dlg_from_departed")]["on_account_end"]) == ("ends", "ends")


def test_a_withdrawal_that_loses_to_an_acceptance_still_ends_it(client, isolated_app_database, monkeypatch):
    """A withdrawal ends whatever is still open: an acceptance that lands after the read and before the write does
    not keep the capability the delegator meant to withdraw."""
    from core import delegation

    db = isolated_app_database
    _seed(db)
    _switch(monkeypatch, True)
    offered = _offer(client).json()
    write = delegation.access_update

    async def accepted_first(*args, **kwargs):
        db.delegations.update_one({"id": offered["id"]}, {"$set": {"status": "active", "accepted_at": "now"}})
        return await write(*args, **kwargs)

    monkeypatch.setattr(delegation, "access_update", accepted_first)
    r = _revoke(client, offered["id"])
    monkeypatch.setattr(delegation, "access_update", write)
    assert r.status_code == 200, r.text
    assert _row(db, offered["id"])["status"] == "revoked"
    assert _listing(client, GROOM)["active_for_me"] == []


def test_with_the_switch_on_a_window_is_stored_in_utc_so_what_it_grants_agrees_with_its_end(client,
                                                                                            isolated_app_database,
                                                                                            monkeypatch):
    """The readers that grant (the session merge, training programs, the training log, lesson cover) compare the
    stored ``starts_at`` and ``ends_at`` text with the time now in UTC. An offer's window given in another offset is
    stored in UTC, so once accepted it grants and is listed live while its real window is open."""
    db = isolated_app_database
    _seed(db)
    _switch(monkeypatch, True)
    for hours in (-5, 5):
        zone = timezone(timedelta(hours=hours))
        start = datetime.now(timezone.utc) - timedelta(minutes=1)
        end = datetime.now(timezone.utc) + timedelta(hours=3)
        offered = _offer(client, starts_at=start.astimezone(zone).isoformat(),
                         ends_at=end.astimezone(zone).isoformat()).json()
        stored = _row(db, offered["id"])
        assert stored["starts_at"] == start.isoformat() and stored["ends_at"] == end.isoformat(), (hours, stored)
        assert _respond(client, offered["id"], "accept").status_code == 200
        assert _listing(client, GROOM)["active_for_me"] == [CAP], hours
        listed = {d["id"]: d for d in _listing(client, GROOM)["delegations"]}
        assert listed[offered["id"]]["live"] is True, hours
        assert _revoke(client, offered["id"]).status_code == 200


def test_respond_answers_only_accept_or_decline(client, isolated_app_database, monkeypatch):
    from core import delegation

    db = isolated_app_database
    _seed(db)
    _switch(monkeypatch, True)
    offered = _offer(client).json()
    assert _respond(client, offered["id"], "maybe").status_code == 422  # the route's own check

    async def call():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=3000)
        try:
            await delegation.respond(motor[db.name], {"id": GROOM[0], "barn_id": BARN}, offered["id"],
                                     decision="maybe")
        finally:
            motor.close()

    import pytest
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as refused:
        asyncio.run(call())
    assert refused.value.status_code == 422
    assert _row(db, offered["id"])["status"] == "pending"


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
    assert granted["status"] == "active" and "offered_at" not in granted
    zone = timezone(timedelta(hours=-5))
    end = datetime.now(timezone.utc) + timedelta(hours=3)
    sent = _offer(client, ends_at=end.astimezone(zone).isoformat())
    assert sent.json()["ends_at"] == end.isoformat(), sent.text  # #1761: stored in UTC whatever the switch
    assert _listing(client, GROOM)["active_for_me"] == [CAP]
    assert all("lapsed" not in d for d in _listing(client, GROOM)["delegations"])
    assert _audited(db, granted["id"]) == ["delegation.granted"]
    r = _respond(client, granted["id"], "accept")
    assert r.status_code == 404, r.text
    assert _row(db, granted["id"]) == granted


def test_with_the_switch_off_a_leftover_offer_grants_nothing_and_can_still_be_withdrawn(client,
                                                                                       isolated_app_database,
                                                                                       monkeypatch):
    """An offer made while the switch was on, seen after it is turned off: it grants nothing (it is not ``active``),
    and the delegator can still withdraw it, so it cannot be accepted if the switch comes back on. A declined one is
    refused as today for anything not open."""
    db = isolated_app_database
    _seed(db)
    _switch(monkeypatch, True)
    offered = _offer(client).json()
    declined = _offer(client).json()
    assert _respond(client, declined["id"], "decline").status_code == 200
    _switch(monkeypatch, False)
    assert _listing(client, GROOM)["active_for_me"] == []
    r = _revoke(client, offered["id"])
    assert r.status_code == 200 and r.json()["status"] == "revoked", r.text
    r = _revoke(client, declined["id"])
    assert r.status_code == 409 and r.json()["detail"] == "Delegation is not active", r.text
    assert _row(db, declined["id"])["status"] == "declined"


# ----------------------------------------------------------------------------- the signed-in user (limit 13 of #1778)


def test_the_delegate_holds_an_accepted_capability_on_their_next_read_of_auth_me_with_the_same_token(
        client, isolated_app_database, monkeypatch):
    """The card has the signed-in user read again once an accept is saved (limit 13 of #1778), so screens gated on
    ``delegated_capabilities`` show it without a new sign-in. This pins what that read answers: the capability, on the
    delegate's next ``/auth/me`` with the token they already hold. An offer not yet answered, or declined, hands
    nothing over; one accepted for a window not yet started hands it over only from its start (its stored start is
    moved into the past here, as the clock would)."""
    db = isolated_app_database
    _seed(db)
    _switch(monkeypatch, True)
    session = _headers(GROOM)

    def held():
        r = client.get("/api/auth/me", headers=session)
        assert r.status_code == 200, r.text
        assert r.json()["id"] == GROOM[0]
        return r.json()["delegated_capabilities"]

    later = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    accepted = _offer(client).json()
    declined = _offer(client, cap="training:write").json()
    scheduled = _offer(client, cap="staff:read", starts_at=later).json()
    assert held() == []
    assert _respond(client, declined["id"], "decline").status_code == 200
    assert held() == []
    assert _respond(client, scheduled["id"], "accept").status_code == 200
    assert held() == []
    assert _respond(client, accepted["id"], "accept").status_code == 200
    assert held() == [CAP]
    assert _listing(client, GROOM)["active_for_me"] == [CAP]
    started = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    db.delegations.update_one({"id": scheduled["id"]}, {"$set": {"starts_at": started}})
    assert sorted(held()) == sorted([CAP, "staff:read"])


def test_with_the_switch_off_a_grant_shows_on_the_delegates_next_read_of_auth_me(client, isolated_app_database,
                                                                               monkeypatch):
    """With the switch off nothing is accepted, so the card reads nothing again: a delegation applies at once and the
    delegate's next ``/auth/me`` reports it, as the card's copy says ("it applies on their next request")."""
    db = isolated_app_database
    _seed(db)
    _switch(monkeypatch, False)
    session = _headers(GROOM)
    assert client.get("/api/auth/me", headers=session).json()["delegated_capabilities"] == []
    r = _offer(client)
    assert r.status_code == 201, r.text
    assert r.json()["status"] == "active"
    assert client.get("/api/auth/me", headers=session).json()["delegated_capabilities"] == [CAP]
