"""Local transaction contract for the refresh writer and its HTTP response."""
import asyncio
import hashlib
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClientSession, AsyncIOMotorCollection
from pymongo.errors import OperationFailure
from pymongo.results import UpdateResult

from auth_security import issue_refresh_token


def digest(raw):
    return hashlib.sha256(raw.encode()).hexdigest()


@pytest.fixture
def session_proof(client, isolated_app_database):
    from core.db import db

    uid = "synthetic-rotation-user"
    isolated_app_database.users.insert_one({
        "id": uid, "email": "rotation@example.invalid", "role": "rider",
        "email_verified": True, "account_status": "active", "session_version": 3,
    })

    async def issue():
        return await issue_refresh_token(db, uid, session_version=3)

    return client.portal.call(issue)


def refresh(client, parent):
    return client.post("/api/auth/refresh", json={"refresh_token": parent})


def test_commit_links_to_successor_record_and_replay_keeps_it_usable(client, isolated_app_database, session_proof):
    db = isolated_app_database
    response = refresh(client, session_proof)
    assert response.status_code == 200
    raw = response.json()["refresh_token"]
    child = db.refresh_tokens.find_one({"token_hash": digest(raw)})
    parent = db.refresh_tokens.find_one({"token_hash": digest(session_proof)})
    assert parent["revoked"] is True and child["revoked"] is False
    assert parent["rotated_to"] == child["id"]
    assert raw not in repr(child)
    assert refresh(client, session_proof).status_code == 401
    assert db.refresh_tokens.count_documents({}) == 2
    assert db.audit_log.count_documents({"action": "auth.token.refreshed"}) == 1
    assert refresh(client, raw).status_code == 200


@pytest.mark.parametrize("contenders", [2, 5])
def test_same_parent_has_one_committed_successor(client, isolated_app_database, session_proof, monkeypatch, contenders):
    """Concurrent storage calls on the app loop, synchronized only at the transactional claim."""
    from auth_security import rotate_refresh_token
    from core.db import db

    update = AsyncIOMotorCollection.update_one
    arrived = set()
    ready = asyncio.Event()

    async def claim(collection, query, change, **kwargs):
        if collection.name == "refresh_tokens" and "rotated_to" in change.get("$set", {}):
            session_id = id(kwargs["session"])
            if session_id not in arrived:
                arrived.add(session_id)
                if len(arrived) == contenders:
                    ready.set()
                await asyncio.wait_for(ready.wait(), timeout=10)
        return await update(collection, query, change, **kwargs)

    monkeypatch.setattr(AsyncIOMotorCollection, "update_one", claim)

    async def rotate():
        return await asyncio.gather(*(rotate_refresh_token(db, session_proof, user_agent=None, ip=None)
                                      for _ in range(contenders)), return_exceptions=True)

    results = client.portal.call(rotate)
    winners = [result for result in results if isinstance(result, dict)]
    losers = [result for result in results if isinstance(result, HTTPException)]
    assert len(arrived) == contenders
    assert len(winners) == 1
    assert [err.status_code for err in losers] == [401] * (contenders - 1)
    assert {err.detail for err in losers} == {"Invalid refresh token"}
    parent = isolated_app_database.refresh_tokens.find_one({"token_hash": digest(session_proof)})
    child = isolated_app_database.refresh_tokens.find_one({"token_hash": digest(winners[0]["refresh_token"])})
    assert parent["revoked"] is True and parent["rotated_to"] == child["id"]
    assert isolated_app_database.refresh_tokens.count_documents({}) == 2
    assert refresh(client, winners[0]["refresh_token"]).status_code == 200


@pytest.mark.parametrize("interruption", ["unmatched", "unsupported", "write_failure", "abort", "retry", "commit_reply_lost"])
def test_transaction_outcomes(client, isolated_app_database, session_proof, monkeypatch, interruption):
    """Inject a driver outcome and inspect the real committed database after the request."""
    db = isolated_app_database
    original = AsyncIOMotorClientSession.with_transaction
    insert = AsyncIOMotorCollection.insert_one
    update = AsyncIOMotorCollection.update_one
    candidates = []
    from routes import auth
    create = auth.create_token
    signed = []

    def sign(*args, **kwargs):
        signed.append(True)
        return create(*args, **kwargs)

    async def observe_insert(collection, doc, **kwargs):
        if collection.name == "refresh_tokens":
            assert kwargs.get("session") is not None
            candidates.append((doc["id"], doc["token_hash"], doc["session_version"]))
            if interruption == "write_failure":
                raise OperationFailure("Synthetic insert failure")
        return await insert(collection, doc, **kwargs)

    async def claim(collection, query, change, **kwargs):
        if interruption == "unmatched" and collection.name == "refresh_tokens":
            return UpdateResult({"n": 0, "nModified": 0}, True)
        return await update(collection, query, change, **kwargs)

    async def transaction(session, callback, **kwargs):
        if interruption == "unsupported":
            raise NotImplementedError("Synthetic unsupported topology")

        async def attempt(active_session):
            result = await callback(active_session)
            if interruption == "abort":
                raise OperationFailure("Synthetic abort after both writes")
            if interruption == "retry" and len(candidates) == 1:
                raise OperationFailure("Synthetic write conflict", 112, {"errorLabels": ["TransientTransactionError"]})
            return result

        result = await original(session, attempt, **kwargs)
        if interruption == "commit_reply_lost":
            raise OperationFailure("Synthetic lost reply", 50, {"errorLabels": ["UnknownTransactionCommitResult"]})
        return result

    with monkeypatch.context() as patch:
        patch.setattr(auth, "create_token", sign)
        patch.setattr(AsyncIOMotorCollection, "insert_one", observe_insert)
        patch.setattr(AsyncIOMotorCollection, "update_one", claim)
        patch.setattr(AsyncIOMotorClientSession, "with_transaction", transaction)
        response = refresh(client, session_proof)
    parent = db.refresh_tokens.find_one({"token_hash": digest(session_proof)})
    if interruption == "retry":
        assert response.status_code == 200
        assert len(candidates) == 2 and candidates[0] == candidates[1]
        assert candidates[1][1] == digest(response.json()["refresh_token"])
        assert signed == [True] and parent["rotated_to"] == candidates[1][0]
        assert db.audit_log.count_documents({"action": "auth.token.refreshed"}) == 1
    else:
        assert response.status_code == (401 if interruption == "unmatched" else 503)
        assert not signed and set(response.json()) == {"detail"}
        assert db.audit_log.count_documents({"action": "auth.token.refreshed"}) == 0
        assert len(candidates) == (0 if interruption in {"unmatched", "unsupported"} else 1)
    if interruption in {"retry", "commit_reply_lost"}:
        assert parent["revoked"] is True and parent["rotated_to"] == candidates[0][0]
        assert db.refresh_tokens.count_documents({}) == 2
        assert refresh(client, session_proof).status_code == 401
    else:
        assert parent["revoked"] is False and parent["rotated_to"] is None
        assert db.refresh_tokens.count_documents({}) == 1


@pytest.mark.parametrize("expires", ["malformed", "naive", "expired", "future_with_offset"])
def test_expiration_is_timezone_aware(client, isolated_app_database, session_proof, expires):
    now = datetime.now(timezone.utc)
    dates = {"malformed": "invalid", "naive": now.replace(tzinfo=None).isoformat(),
             "expired": (now - timedelta(minutes=1)).isoformat(),
             "future_with_offset": (now + timedelta(minutes=5)).astimezone(timezone(-timedelta(hours=9))).isoformat()}
    isolated_app_database.refresh_tokens.update_one({"token_hash": digest(session_proof)}, {"$set": {"expires_at": dates[expires]}})
    assert refresh(client, session_proof).status_code == (200 if expires == "future_with_offset" else 401)


def test_independent_sessions_rotate_through_the_route(client, isolated_app_database, session_proof):
    from concurrent.futures import ThreadPoolExecutor
    from core.db import db

    async def second_session():
        return await issue_refresh_token(db, "synthetic-rotation-user", session_version=3)

    parents = (session_proof, client.portal.call(second_session))
    with ThreadPoolExecutor(max_workers=2) as executor:
        responses = list(executor.map(lambda parent: refresh(client, parent), parents))
    assert [response.status_code for response in responses] == [200, 200]
    rows = isolated_app_database.refresh_tokens
    assert rows.count_documents({"revoked": False}) == 2
    assert rows.count_documents({"revoked": True}) == 2
    for old, response in zip(parents, responses):
        child = rows.find_one({"token_hash": digest(response.json()["refresh_token"])})
        assert rows.find_one({"token_hash": digest(old)})["rotated_to"] == child["id"]


@pytest.mark.parametrize("reset_marker", [True, False], ids=["password_reset", "epoch_bump"])
def test_epoch_change_between_attempts_keeps_legacy_proof_ended(client, isolated_app_database, session_proof, monkeypatch, reset_marker):
    db = isolated_app_database
    db.refresh_tokens.update_one({"token_hash": digest(session_proof)}, {"$unset": {"session_version": ""}})
    original = AsyncIOMotorClientSession.with_transaction

    async def interrupted(session, callback, **kwargs):
        async def abort(active_session):
            await callback(active_session)
            raise OperationFailure("Synthetic abort")

        with pytest.raises(OperationFailure):
            await original(session, abort, **kwargs)
        change = {"$inc": {"session_version": 1}}
        if reset_marker:
            change["$set"] = {"password_reset_session_version": 4}
        db.users.update_one({"id": "synthetic-rotation-user"}, change)
        return await original(session, callback, **kwargs)

    monkeypatch.setattr(AsyncIOMotorClientSession, "with_transaction", interrupted)
    assert refresh(client, session_proof).status_code == 401
    assert db.refresh_tokens.count_documents({}) == 1
    parent = db.refresh_tokens.find_one({"token_hash": digest(session_proof)})
    assert parent["revoked"] is True and parent["revoked_reason"] == "session_version"
    assert parent["rotated_to"] is None


def test_ended_account_retains_denial_audit_and_revocation(client, isolated_app_database, session_proof):
    db = isolated_app_database
    db.users.update_one({"id": "synthetic-rotation-user"}, {"$set": {"disabled": True}})
    assert refresh(client, session_proof).status_code == 401
    assert db.refresh_tokens.count_documents({}) == 1
    assert db.refresh_tokens.find_one({"token_hash": digest(session_proof)})["revoked"] is True
    assert db.audit_log.count_documents({"action": "auth.token.refresh_denied", "metadata.reason": "account_disabled"}) == 1
    assert db.audit_log.count_documents({"action": "auth.token.refreshed"}) == 0
