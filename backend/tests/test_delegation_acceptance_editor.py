"""FF-04-R004 PR 1: the editor-command path the delegation card uses (``care_editor_access_delegation``).

With ``IDENTITY_FEATURES=delegation_acceptance`` on, its grant stores an offer with its window in UTC, and its revoke
withdraws one. A revoke whose reviewed row has changed since (an acceptance saved in between) is held by the editor
layer, as any editor command on a changed row is, and changes nothing: the delegator sees it held and sends it again.
With the switch off, its grant is ``active`` at once, as today. PR 2: an offer made through it tells the person it
names in-app, once, even when the command is retried; with the switch off nothing is written to the bell. On real MongoDB, through the editor-command harness the
access editor tests use."""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from test_care_editor_recovery import run_db, quiet_audit  # noqa: F401  (autouse fixture)
from test_input_recovery import config, encrypted  # noqa: F401  (autouse fixture)
from test_access_editor_recovery import access_seed, access_app
from test_access_stale_editor_restrictions import _command, _version

SWITCH = "delegation_acceptance"
MANAGER = {"id": "manager", "barn_id": "barn", "role": "barn_manager"}


def _switch(monkeypatch, on: bool) -> None:
    tokens = [t.strip() for t in os.environ.get("IDENTITY_FEATURES", "").split(",") if t.strip() and t.strip() != SWITCH]
    if on:
        tokens.append(SWITCH)
    if tokens:
        monkeypatch.setenv("IDENTITY_FEATURES", ",".join(tokens))
    else:
        monkeypatch.delenv("IDENTITY_FEATURES", raising=False)


async def _grant(client, request_id, end=None):
    end = end or (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
    version = await _version(client, "", "access_delegation", "barn")
    return await _command(client, "", "access_delegation", "grant", "barn", version,
                          {"to_user_id": "trainer", "capabilities": ["training:write"], "ends_at": end,
                           "reason": "Synthetic coverage"}, request_id)


@pytest.mark.requires_mongo
def test_with_the_switch_on_the_editor_grant_stores_an_offer_and_the_editor_revoke_withdraws_it(_require_mongo,
                                                                                             monkeypatch):
    _switch(monkeypatch, True)

    async def check(db):
        await access_seed(db)
        transport = httpx.ASGITransport(app=access_app(db, MANAGER))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            end = datetime.now(timezone.utc) + timedelta(days=2)
            r = await _grant(client, "r004-grant", end.astimezone(timezone(timedelta(hours=5))).isoformat())
            assert r.status_code in (200, 201), r.text
            row = await db.delegations.find_one({"to_user_id": "trainer"}, {"_id": 0})
            assert row["status"] == "pending" and row["ends_at"] == end.isoformat(), row
            # PR 2: the person it names is told, once.
            notices = await db.notifications.find({}, {"_id": 0}).to_list(None)
            assert [(n["user_id"], n["event_type"], n["event_id"]) for n in notices] == [
                ("trainer", "delegation.offered", row["id"])], notices
            version = await _version(client, "", "access_delegation", "barn")
            r = await _command(client, "", "access_delegation", "revoke", "barn", version,
                               {"delegation_id": row["id"], "reason": "Not needed"}, "r004-revoke")
            assert r.status_code in (200, 201), r.text
            assert (await db.delegations.find_one({"id": row["id"]}, {"_id": 0}))["status"] == "revoked"

    run_db(check)


@pytest.mark.requires_mongo
def test_an_editor_revoke_whose_row_was_accepted_since_its_review_is_held_and_changes_nothing(_require_mongo,
                                                                                           monkeypatch):
    from core import delegation

    _switch(monkeypatch, True)

    async def check(db):
        await access_seed(db)
        transport = httpx.ASGITransport(app=access_app(db, MANAGER))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            assert (await _grant(client, "r004-grant-race")).status_code in (200, 201)
            row = await db.delegations.find_one({"to_user_id": "trainer"}, {"_id": 0})
            write = delegation.access_update

            async def accepted_first(*args, **kwargs):
                await db.delegations.update_one({"id": row["id"]}, {"$set": {"status": "active", "accepted_at": "now"}})
                return await write(*args, **kwargs)

            monkeypatch.setattr(delegation, "access_update", accepted_first)
            version = await _version(client, "", "access_delegation", "barn")
            r = await _command(client, "", "access_delegation", "revoke", "barn", version,
                               {"delegation_id": row["id"], "reason": "Not needed"}, "r004-revoke-race")
            monkeypatch.setattr(delegation, "access_update", write)
            assert r.status_code == 409, r.text
            after = await db.delegations.find_one({"id": row["id"]}, {"_id": 0})
            assert after["status"] == "active" and "revoked_at" not in after, after

    run_db(check)


@pytest.mark.requires_mongo
def test_with_the_switch_off_the_editor_grant_is_active_at_once(_require_mongo, monkeypatch):
    _switch(monkeypatch, False)

    async def check(db):
        await access_seed(db)
        transport = httpx.ASGITransport(app=access_app(db, MANAGER))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r = await _grant(client, "r004-grant-off")
            assert r.status_code in (200, 201), r.text
            row = await db.delegations.find_one({"to_user_id": "trainer"}, {"_id": 0})
            assert row["status"] == "active" and "offered_at" not in row, row
            assert await db.notifications.count_documents({}) == 0

    run_db(check)


@pytest.mark.requires_mongo
def test_a_retried_editor_grant_is_answered_from_its_receipt_with_one_offer_and_one_notice(_require_mongo, monkeypatch):
    """PR 2: the editor layer answers a retried command from its receipt rather than running the grant again, so a
    retry adds neither an offer nor a notice."""
    _switch(monkeypatch, True)

    async def check(db):
        await access_seed(db)
        transport = httpx.ASGITransport(app=access_app(db, MANAGER))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            end = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
            version = await _version(client, "", "access_delegation", "barn")
            data = {"to_user_id": "trainer", "capabilities": ["training:write"], "ends_at": end,
                    "reason": "Synthetic coverage"}
            first = await _command(client, "", "access_delegation", "grant", "barn", version, data, "r004-retry")
            again = await _command(client, "", "access_delegation", "grant", "barn", version, data, "r004-retry")
            assert first.status_code in (200, 201) and again.status_code in (200, 201), (first.text, again.text)
            assert again.json() == first.json()
            assert await db.delegations.count_documents({"to_user_id": "trainer"}) == 1
            assert await db.notifications.count_documents({"event_type": "delegation.offered"}) == 1

    run_db(check)


@pytest.mark.requires_mongo
def test_an_editor_grant_whose_notice_cannot_be_written_saves_no_offer(_require_mongo, monkeypatch):
    """PR 2: through the editor too, the offer and its notice are written in one transaction, so a notice that cannot
    be written leaves no offer behind (nor the offer's proof for the receipt to find). The caller is told to check the
    list; the receipt stays unconfirmed, as for any editor command whose outcome the server could not confirm, so a
    retry of the same input reads pending and runs nothing."""
    from pymongo.errors import OperationFailure

    from core import in_app_notices

    _switch(monkeypatch, True)
    write = in_app_notices.insert_one

    async def broken(*args, **kwargs):
        await write(*args, **kwargs)
        raise OperationFailure("notice store unavailable")

    async def check(db):
        await access_seed(db)
        monkeypatch.setattr(in_app_notices, "insert_one", broken)
        transport = httpx.ASGITransport(app=access_app(db, MANAGER))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            end = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
            version = await _version(client, "", "access_delegation", "barn")
            data = {"to_user_id": "trainer", "capabilities": ["training:write"], "ends_at": end,
                    "reason": "Synthetic coverage"}
            r = await _command(client, "", "access_delegation", "grant", "barn", version, data, "r004-grant-unsaved")
            assert r.status_code == 503, r.text
            assert r.json()["detail"] == "The offer could not be confirmed as saved. Check the list before offering again."
            assert await db.delegations.count_documents({"to_user_id": "trainer"}) == 0
            assert await db.notifications.count_documents({}) == 0
            monkeypatch.setattr(in_app_notices, "insert_one", write)
            again = await _command(client, "", "access_delegation", "grant", "barn", version, data, "r004-grant-unsaved")
            assert again.status_code == 200 and again.json()["state"] == "pending", again.text
            assert await db.delegations.count_documents({"to_user_id": "trainer"}) == 0
            assert await db.notifications.count_documents({}) == 0

    run_db(check)


@pytest.mark.requires_mongo
def test_an_editor_offer_by_a_delegator_who_is_not_current_here_is_refused_before_its_receipt(_require_mongo,
                                                                                             monkeypatch):
    """PR 2: with the switch on, grant's refusal of a delegator its acceptance would refuse is made before the editor
    claims the command's receipt, so the delegator sees it refused, not held."""
    _switch(monkeypatch, True)

    async def check(db):
        await access_seed(db)
        await db.users.update_one({"id": "manager"}, {"$set": {"role_status": "suspended"}})
        transport = httpx.ASGITransport(app=access_app(db, MANAGER))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            end = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
            version = await _version(client, "", "access_delegation", "barn")
            data = {"to_user_id": "trainer", "capabilities": ["training:write"], "ends_at": end,
                    "reason": "Synthetic coverage"}
            r = await _command(client, "", "access_delegation", "grant", "barn", version, data, "r004-not-current")
            assert r.status_code == 403, r.text
            assert r.json()["detail"] == {"code": "editor_command_rejected",
                                          "message": "Only a current member here who holds each capability can offer it"}, r.text
            assert await db.registered_editor_command_receipts.count_documents({"request_id": "r004-not-current"}) == 0
            assert await db.delegations.count_documents({}) == 0

    run_db(check)


@pytest.mark.requires_mongo
@pytest.mark.parametrize("switch", ["on", "off"])
def test_an_editor_grant_whose_capabilities_are_not_a_list_is_refused_as_before(_require_mongo, monkeypatch, switch):
    """PR 2's validator check reads the capabilities only with the switch on and only when they are a list, so a
    malformed request is refused by the editor's field check before any receipt, whatever the switch says."""
    _switch(monkeypatch, switch == "on")

    async def check(db):
        await access_seed(db)
        transport = httpx.ASGITransport(app=access_app(db, MANAGER))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            version = await _version(client, "", "access_delegation", "barn")
            for n, caps in enumerate((5, True, 1.5)):
                data = {"to_user_id": "trainer", "capabilities": caps, "reason": "Synthetic coverage",
                        "ends_at": (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()}
                r = await _command(client, "", "access_delegation", "grant", "barn", version, data, f"r004-bad-{n}")
                assert r.status_code == 422, (caps, r.text)
                assert "Review the required fields for this access action." in r.text, r.text
            assert await db.registered_editor_command_receipts.count_documents(
                {"request_id": {"$regex": "^r004-bad-"}}) == 0
            assert await db.delegations.count_documents({}) == 0

    run_db(check)


@pytest.mark.requires_mongo
def test_with_the_switch_off_an_editor_grant_by_a_manager_whose_role_is_suspended_is_unchanged(_require_mongo,
                                                                                              monkeypatch):
    """The validator's check is for offers only: with the switch off the editor grant is as on main."""
    _switch(monkeypatch, False)

    async def check(db):
        await access_seed(db)
        await db.users.update_one({"id": "manager"}, {"$set": {"role_status": "suspended"}})
        transport = httpx.ASGITransport(app=access_app(db, MANAGER))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r = await _grant(client, "r004-off-suspended")
            assert r.status_code in (200, 201), r.text
            row = await db.delegations.find_one({"to_user_id": "trainer"}, {"_id": 0})
            assert row["status"] == "active", row

    run_db(check)


@pytest.mark.requires_mongo
def test_an_editor_offer_of_a_capability_the_session_does_not_hold_keeps_grants_own_words(_require_mongo,
                                                                                         monkeypatch):
    """The validator refuses only where grant's own role and capability checks on the session would pass, so a
    trainer offering a capability their role does not hold hears grant's own refusal, even while not current here."""
    _switch(monkeypatch, True)
    trainer = {"id": "trainer", "barn_id": "barn", "role": "trainer"}

    async def check(db):
        await access_seed(db)
        await db.users.update_one({"id": "trainer"}, {"$set": {"role_status": "suspended"}})
        transport = httpx.ASGITransport(app=access_app(db, trainer))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            version = await _version(client, "", "access_delegation", "barn")
            data = {"to_user_id": "manager", "capabilities": ["safety_stop:lift"], "reason": "Synthetic coverage",
                    "ends_at": (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()}
            r = await _command(client, "", "access_delegation", "grant", "barn", version, data, "r004-own-words")
            assert r.status_code == 403, r.text
            assert "You do not hold safety_stop:lift yourself" in r.text, r.text
            assert "Only a current member here" not in r.text, r.text
            assert await db.delegations.count_documents({}) == 0

    run_db(check)


@pytest.mark.requires_mongo
@pytest.mark.parametrize("failure", ["no server answered", "the read failed"])
def test_an_editor_offer_whose_eligibility_cannot_be_read_is_refused_before_its_receipt(_require_mongo, monkeypatch,
                                                                                       failure):
    """#1778, the lead's hold of 6 Dec on 0c7a6cb1: with the switch on, a store failure while the grant's eligibility
    is read before the receipt is claimed comes back as a refusal the client releases (editor_command_rejected:
    useRegisteredEditor releases an attempt on that code only), not as an error that leaves the attempt held with no
    receipt to recover. Nothing is claimed, offered or noticed, and once the store answers a new attempt is offered."""
    from pymongo.errors import OperationFailure, ServerSelectionTimeoutError

    from core import delegation

    _switch(monkeypatch, True)
    real = delegation.may_offer

    async def broken(*args, **kwargs):
        if failure == "no server answered":
            raise ServerSelectionTimeoutError("localhost:27017: timed out")
        raise OperationFailure("read failed")

    async def check(db):
        await access_seed(db)
        monkeypatch.setattr(delegation, "may_offer", broken)
        transport = httpx.ASGITransport(app=access_app(db, MANAGER))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r = await _grant(client, "r004-unchecked")
            assert r.status_code == 503, r.text
            assert r.json()["detail"] == {"code": "editor_command_rejected", "message": delegation.NOT_CHECKED}, r.text
            assert await db.registered_editor_command_receipts.count_documents({"request_id": "r004-unchecked"}) == 0
            assert await db.delegations.count_documents({}) == 0
            assert await db.notifications.count_documents({}) == 0
            monkeypatch.setattr(delegation, "may_offer", real)
            again = await _grant(client, "r004-unchecked-again")
            assert again.status_code in (200, 201), again.text
            assert [(row["to_user_id"], row["status"]) for row in await db.delegations.find({}, {"_id": 0}).to_list(None)] == [
                ("trainer", "pending")]

    run_db(check)


@pytest.mark.requires_mongo
def test_an_editor_offer_whose_eligibility_check_fails_otherwise_is_not_reported_as_refused(_require_mongo,
                                                                                            monkeypatch):
    """Only a store failure is a known pre-claim refusal: any other error from that check is not turned into one, so
    the client keeps its attempt held, as for any outcome the server did not classify. Nothing is claimed or offered."""
    from core import delegation

    _switch(monkeypatch, True)

    async def broken(*args, **kwargs):
        raise RuntimeError("unexpected")

    async def check(db):
        await access_seed(db)
        monkeypatch.setattr(delegation, "may_offer", broken)
        transport = httpx.ASGITransport(app=access_app(db, MANAGER))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            with pytest.raises(RuntimeError, match="unexpected"):
                await _grant(client, "r004-unexpected")
            assert await db.registered_editor_command_receipts.count_documents({"request_id": "r004-unexpected"}) == 0
            assert await db.delegations.count_documents({}) == 0

    run_db(check)


@pytest.mark.requires_mongo
def test_an_editor_offer_whose_eligibility_read_fails_after_its_receipt_is_claimed_stays_held(_require_mongo,
                                                                                              monkeypatch):
    """The same store failure after the receipt is claimed (grant's own check, inside the command) is not a pre-claim
    refusal: the receipt stays pending, so the client keeps the attempt held, and a retry of the same input reads it
    pending and runs nothing."""
    from pymongo.errors import ServerSelectionTimeoutError

    from core import delegation

    _switch(monkeypatch, True)
    real = delegation.may_offer
    calls = []

    async def second_fails(*args, **kwargs):
        calls.append(args)
        if len(calls) == 2:
            raise ServerSelectionTimeoutError("localhost:27017: timed out")
        return await real(*args, **kwargs)

    async def check(db):
        await access_seed(db)
        monkeypatch.setattr(delegation, "may_offer", second_fails)
        transport = httpx.ASGITransport(app=access_app(db, MANAGER))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            end = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
            version = await _version(client, "", "access_delegation", "barn")
            data = {"to_user_id": "trainer", "capabilities": ["training:write"], "ends_at": end,
                    "reason": "Synthetic coverage"}
            with pytest.raises(ServerSelectionTimeoutError):
                await _command(client, "", "access_delegation", "grant", "barn", version, data, "r004-claimed")
            assert len(calls) == 2
            receipt = await db.registered_editor_command_receipts.find_one({"request_id": "r004-claimed"}, {"_id": 0})
            assert receipt and receipt["state"] == "pending", receipt
            assert await db.delegations.count_documents({}) == 0
            again = await _command(client, "", "access_delegation", "grant", "barn", version, data, "r004-claimed")
            assert again.status_code == 200 and again.json()["state"] == "pending", again.text
            assert len(calls) == 2 and await db.delegations.count_documents({}) == 0

    run_db(check)


def _fail_own_delegations_read(monkeypatch, user_id):
    """The store fails one read only: user_id's own live delegations (the read behind their delegated capabilities)."""
    from motor.motor_asyncio import AsyncIOMotorCollection
    from pymongo.errors import ServerSelectionTimeoutError

    real = AsyncIOMotorCollection.find

    def find(self, *args, **kwargs):
        query = args[0] if args else kwargs.get("filter")
        if (self.name == "delegations" and isinstance(query, dict) and query.get("to_user_id") == user_id
                and query.get("status") == "active"):
            raise ServerSelectionTimeoutError("localhost:27017: timed out")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(AsyncIOMotorCollection, "find", find)


@pytest.mark.requires_mongo
def test_an_editor_offer_by_a_delegator_whose_own_delegations_cannot_be_read_is_refused_as_unchecked(_require_mongo,
                                                                                                    monkeypatch):
    """The independent review of the hold's fix: a delegator who holds the capability only by a delegation of their
    own. A store failure reading that delegation before the claim is refused as not checked (the client releases the
    attempt), not as their not being a current member who holds it, which would be untrue. The session's own reading of
    delegated capabilities still treats such a failure as holding none. Once the store answers, the offer is made."""
    from core import delegation

    _switch(monkeypatch, True)
    trainer = {"id": "trainer", "barn_id": "barn", "role": "trainer", "delegated_capabilities": ["safety_stop:lift"]}

    async def check(db):
        await access_seed(db)
        now = datetime.now(timezone.utc)
        await db.delegations.insert_one({"id": "dlg_upstream", "barn_id": "barn", "status": "active",
                                         "from_user_id": "manager", "to_user_id": "trainer",
                                         "capabilities": ["safety_stop:lift"], "reason": "Cover",
                                         "starts_at": (now - timedelta(hours=1)).isoformat(),
                                         "ends_at": (now + timedelta(days=1)).isoformat()})
        transport = httpx.ASGITransport(app=access_app(db, trainer))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            version = await _version(client, "", "access_delegation", "barn")
            data = {"to_user_id": "manager", "capabilities": ["safety_stop:lift"], "reason": "Synthetic coverage",
                    "ends_at": (now + timedelta(hours=12)).isoformat()}
            with monkeypatch.context() as failing:
                _fail_own_delegations_read(failing, "trainer")
                assert await delegation.active_delegated_capabilities(db, trainer) == []
                r = await _command(client, "", "access_delegation", "grant", "barn", version, data, "r004-own-unread")
                assert r.status_code == 503, r.text
                assert r.json()["detail"] == {"code": "editor_command_rejected", "message": delegation.NOT_CHECKED}, r.text
            assert await db.registered_editor_command_receipts.count_documents({"request_id": "r004-own-unread"}) == 0
            assert await db.delegations.count_documents({"from_user_id": "trainer"}) == 0
            again = await _command(client, "", "access_delegation", "grant", "barn", version, data, "r004-own-read")
            assert again.status_code in (200, 201), again.text
            assert [r["status"] for r in await db.delegations.find({"from_user_id": "trainer"}, {"_id": 0}).to_list(None)] == [
                "pending"]

    run_db(check)
