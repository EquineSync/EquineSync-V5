"""G6: the suspend and the reactivate under the durable action runner, on a real MongoDB.

Both store their audit intent before the write, carry an Idempotency-Key, and take
effect once. Each lands only over the account status its intent read, and they share
one order group, so an older one that arrives after a newer one landed is refused. A
suspension ends the account's privileged sessions in the action's completion: if that
write fails the action is uncertain, and the same key sent again settles it and ends
them again. The drawer's commands run the same actions under their receipt's id; one
that found nothing to change ends in its own state (``completed_no_change``), which
no seal takes. Every case goes through the assembled app; the overlapping ones hold a
request at an exact store call, as the G2, G4 and G5 suites do.
"""
from __future__ import annotations

import asyncio
import inspect
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from motor.motor_asyncio import AsyncIOMotorCollection
from pymongo.errors import AutoReconnect
from fastapi import HTTPException
from starlette.requests import Request

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT / "backend", Path(__file__).resolve().parent):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from core import admin_action_claims as claims  # noqa: E402
from core import admin_editor_commands, audit_policy, privileged_session  # noqa: E402
from core.db import db as app_db  # noqa: E402
from core.editor_commands import COLLECTION as RECEIPTS  # noqa: E402
from privileged_session_support import establish_privileged_session, proven_verdict  # noqa: E402
from test_admin_audit_p01e2 import _super_admin  # noqa: E402
from test_admin_webhook_note_runner_g2 import _entered, _Hold, _install  # noqa: E402

ACTIONS = {"suspend": "admin.user.suspend", "reactivate": "admin.user.reactivate"}
ROUTES = list(ACTIONS)
AFTER = {"suspend": "suspended", "reactivate": "active"}
BEFORE = {"suspend": "active", "reactivate": "suspended"}
DELETED = {"suspend": "This account was deleted, so it can't be suspended.",
           "reactivate": "This account was deleted, so it can't be reactivated."}
ADAPTER = "admin_user_action_editor"


@pytest.fixture
def acct(client, isolated_app_database):
    db = isolated_app_database
    uid, barn, headers = _super_admin(db)
    tag = uuid.uuid4().hex[:12]
    target = f"g6-user-{tag}"
    db.users.insert_one({"id": target, "email": f"g6-{tag}@example.test", "role": "horse_owner", "barn_id": barn,
                         "role_status": "active", "account_status": "active", "full_name": "G6 target",
                         "created_at": "2026-12-01T00:00:00+00:00"})
    return SimpleNamespace(db=db, client=client, uid=uid, barn=barn, headers=headers, target=target, tag=tag)


def _key(name):
    return f"g6-{name}-{uuid.uuid4().hex[:12]}"


def _path(acct, route, target=None):
    return f"/api/admin/portal/users/{target or acct.target}/{route}"


def _send(acct, route, key, target=None):
    return acct.client.post(_path(acct, route, target),
                            headers={**acct.headers, **({claims.HEADER: key} if key else {})})


def _row(acct, target=None):
    return acct.db.users.find_one({"id": target or acct.target}, {"_id": 0})


def _ready(acct, route):
    """The state each route acts on: the reactivate needs a suspended account."""
    acct.db.users.update_one({"id": acct.target}, {"$set": {"account_status": BEFORE[route]}})


def _claims(acct):
    return list(acct.db[claims.COLLECTION].find({"resource_id": acct.target}).sort("created_at", 1))


def _audit(acct, action_id, phase):
    return list(acct.db.audit_log.find({"metadata.action_id": action_id, "metadata.phase": phase}))


def _user_rows(acct):
    return acct.db.audit_log.count_documents({"action": {"$regex": "^admin\\.user\\.(suspend|reactivate)"},
                                              "resource_id": acct.target})


def _writes(status):
    """A hold on the users write that sets this account status."""
    def match(query, update, *rest):
        return (update.get("$set") or {}).get("account_status") == status
    return _Hold("users", "update_one", match)


def _overlap(acct, scenario):
    async def run():
        transport = httpx.ASGITransport(app=acct.client.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as api:
            def send(route, key):
                return asyncio.ensure_future(api.post(_path(acct, route), headers={**acct.headers, claims.HEADER: key}))
            return await scenario(send)
    return acct.client.portal.call(run)


def _lose_users_write(monkeypatch):
    """The users write lands and its answer is lost, once."""
    original, state = AsyncIOMotorCollection.update_one, {"armed": True}

    async def lose(self, *args, **kwargs):
        result = await original(self, *args, **kwargs)
        if state["armed"] and self.name == "users":
            state["armed"] = False
            raise AutoReconnect("synthetic: the answer was lost")
        return result
    monkeypatch.setattr(AsyncIOMotorCollection, "update_one", lose)
    return state


# ---------------------------------------------------------------------------
# One action, its evidence, and what is refused

@pytest.mark.parametrize("route", ROUTES)
def test_a_user_action_without_a_key_is_refused_before_anything_is_written(acct, route):
    _ready(acct, route)
    before = _row(acct)
    r = _send(acct, route, None)
    assert r.status_code == 428 and r.json()["detail"]["code"] == "admin_action_key_required", r.text
    assert _row(acct) == before and _claims(acct) == [] and _user_rows(acct) == 0


@pytest.mark.parametrize("route", ROUTES)
def test_a_user_action_is_saved_once_and_its_key_answers_the_same_again(acct, route):
    _ready(acct, route)
    key = _key("once")
    first = _send(acct, route, key)
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["account_status"] == AFTER[route] and body["id"] == acct.target and not body.get("_noop")
    assert body["idempotency_key"] == key and body["audit_outcome_recorded"] is True
    landed = _row(acct)
    assert landed["account_status"] == AFTER[route]
    assert landed[f"{'suspended' if route == 'suspend' else 'reactivated'}_by"] == acct.uid
    again = _send(acct, route, key)
    assert again.status_code == 200 and again.json()["replayed"] is True, again.text
    assert again.json()["audit_action_id"] == body["audit_action_id"]
    assert _row(acct) == landed  # nothing is written again, the time included
    [claim] = _claims(acct)
    assert (claim["action"], claim["resource_type"], claim["state"]) == (ACTIONS[route], "user", claims.COMPLETED)
    assert acct.db.audit_log.count_documents({"action": ACTIONS[route] + ".intent"}) == 1


@pytest.mark.parametrize("route", ROUTES)
def test_the_audit_rows_say_what_the_action_did_and_carry_no_address(acct, route):
    _ready(acct, route)
    r = _send(acct, route, _key("rows"))
    assert r.status_code == 200, r.text
    aid = r.json()["audit_action_id"]
    [intent] = _audit(acct, aid, "intent")
    [outcome] = _audit(acct, aid, "outcome")
    assert outcome["outcome"] == "success"
    meta = outcome["metadata"]
    assert meta["before"]["account_status"] == BEFORE[route] and meta["after"]["account_status"] == AFTER[route]
    email = _row(acct)["email"]
    assert email not in str(intent) and email not in str(outcome)
    assert meta["target_email_masked"] == email.split("@")[0][:3] + "…"


@pytest.mark.parametrize("route", ROUTES)
def test_an_account_already_in_that_state_answers_as_before_and_leaves_no_action(acct, route):
    acct.db.users.update_one({"id": acct.target}, {"$set": {"account_status": AFTER[route]}})
    before = _row(acct)
    r = _send(acct, route, _key("noop"))
    assert r.status_code == 200 and r.json().get("_noop") is True, r.text
    assert r.json()["account_status"] == AFTER[route]
    assert _row(acct) == before and _user_rows(acct) == 0
    # A direct request keeps today's release: its claim is released open, with nothing started.
    [claim] = _claims(acct)
    assert claim["state"] == claims.OPEN and claim["effect_started_at"] is None


@pytest.mark.parametrize("route", ROUTES)
def test_a_missing_account_is_not_found_and_leaves_no_action(acct, route):
    r = _send(acct, route, _key("missing"), target="g6-nobody")
    assert r.status_code == 404 and r.json()["detail"] == "User not found.", r.text
    assert acct.db.audit_log.count_documents({"resource_id": "g6-nobody"}) == 0


@pytest.mark.parametrize("route", ROUTES)
def test_a_deleted_account_is_refused_with_its_own_words(acct, route):
    acct.db.users.update_one({"id": acct.target}, {"$set": {"account_status": "deleted",
                                                            "deleted_at": "2026-12-01T00:00:00+00:00"}})
    r = _send(acct, route, _key("deleted"))
    assert (r.status_code, r.json()["detail"]) == (409, DELETED[route]), r.text
    assert _row(acct)["account_status"] == "deleted" and _user_rows(acct) == 0


@pytest.mark.parametrize("route", ROUTES)
def test_an_account_deleted_after_the_read_is_refused_with_the_deleted_words(acct, monkeypatch, route):
    _ready(acct, route)

    async def scenario(send):
        hold = _writes(AFTER[route])
        _install(monkeypatch, [hold])
        task = send(route, _key("gone"))
        await _entered(hold, task)
        acct.db.users.update_one({"id": acct.target}, {"$set": {"account_status": "deleted"}})
        hold.go.set()
        return await task

    r = _overlap(acct, scenario)
    assert (r.status_code, r.json()["detail"]) == (409, DELETED[route]), r.text
    assert _row(acct)["account_status"] == "deleted"


@pytest.mark.parametrize("route,moved", [("suspend", "pending"), ("reactivate", "active")])
def test_a_status_change_planned_over_a_status_that_has_since_changed_is_refused(acct, monkeypatch, route, moved):
    """Something outside the runner moves the status between the plan and the write."""
    _ready(acct, route)

    async def scenario(send):
        hold = _writes(AFTER[route])
        _install(monkeypatch, [hold])
        task = send(route, _key("moved"))
        await _entered(hold, task)
        acct.db.users.update_one({"id": acct.target}, {"$set": {"account_status": moved}})
        hold.go.set()
        return await task

    r = _overlap(acct, scenario)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "admin_action_target_changed", r.text
    assert _row(acct)["account_status"] == moved


@pytest.mark.parametrize("older", ["reactivate", "suspend"])
def test_an_older_status_change_that_arrives_after_newer_ones_landed_is_not_applied(acct, monkeypatch, older):
    """The newer pair puts back the status the older change was planned over, so only the order stops it."""
    _ready(acct, older)
    start = _row(acct)["account_status"]
    newer = ["suspend", "reactivate"] if older == "suspend" else ["reactivate", "suspend"]

    async def scenario(send):
        hold = _writes(AFTER[older])
        _install(monkeypatch, [hold])
        task = send(older, _key("old"))
        await _entered(hold, task)
        landed = [await send(route, _key("new")) for route in newer]
        hold.go.set()
        return await task, landed

    late, landed = _overlap(acct, scenario)
    assert [r.status_code for r in landed] == [200, 200], [r.text for r in landed]
    assert late.status_code == 409 and late.json()["detail"]["code"] == "admin_action_not_applied", late.text
    assert _row(acct)["account_status"] == start


@pytest.mark.parametrize("older", ROUTES)
def test_an_older_status_change_is_refused_by_the_other_actions_newer_landing_alone(acct, monkeypatch, older):
    """Suspend and reactivate share one order group. The only runner write that lands meanwhile is the other
    action's (the status is first moved outside the runner, so that action can run), and it puts back the status
    the older change was planned over: nothing but the shared order stops the older change."""
    _ready(acct, older)
    start = _row(acct)["account_status"]
    other = "reactivate" if older == "suspend" else "suspend"

    async def scenario(send):
        hold = _writes(AFTER[older])
        _install(monkeypatch, [hold])
        task = send(older, _key("old"))
        await _entered(hold, task)
        acct.db.users.update_one({"id": acct.target}, {"$set": {"account_status": AFTER[older]}})
        landed = await send(other, _key("new"))
        hold.go.set()
        return await task, landed

    late, landed = _overlap(acct, scenario)
    assert landed.status_code == 200, landed.text
    assert _row(acct)["account_status"] == start  # the other action put back the status the older one read
    assert late.status_code == 409 and late.json()["detail"]["code"] == "admin_action_not_applied", late.text
    assert _row(acct)["account_status"] == start


@pytest.mark.parametrize("route", ROUTES)
def test_a_landed_action_whose_answer_was_lost_is_uncertain_then_settled_and_not_made_twice(acct, monkeypatch, route):
    _ready(acct, route)
    key = _key("lost")
    with monkeypatch.context() as once:
        state = _lose_users_write(once)
        lost = _send(acct, route, key)
    assert state["armed"] is False, "the write was not reached"
    assert lost.status_code == 503, lost.text
    detail = lost.json()["detail"]
    assert (detail["code"], detail["idempotency_key"], detail["audit_outcome"]) == (
        "admin_action_uncertain", key, "uncertain") and detail["action_id"]
    landed = _row(acct)
    assert landed["account_status"] == AFTER[route]
    settled = _send(acct, route, key)
    assert settled.status_code == 200 and settled.json()["reconciled"] is True, settled.text
    assert _row(acct) == landed
    aid = settled.json()["audit_action_id"]
    assert aid == detail["action_id"]
    assert [r["outcome"] for r in _audit(acct, aid, "outcome") + _audit(acct, aid, "resolution")] == [
        "uncertain", "success"]
    assert _audit(acct, aid, "outcome")[0]["metadata"]["external_started_at"]  # the write was started
    assert acct.db.audit_log.count_documents({"action": ACTIONS[route] + ".intent"}) == 1


@pytest.mark.parametrize("route", ROUTES)
def test_a_landed_action_whose_read_after_the_write_failed_is_uncertain_then_settled(acct, monkeypatch, route):
    """The write landed and the read of the account after it failed: nothing says what landed, so uncertain."""
    _ready(acct, route)
    key = _key("readback")
    write, read = AsyncIOMotorCollection.update_one, AsyncIOMotorCollection.find_one
    state = {"landed": False, "armed": True}

    async def lands(self, *args, **kwargs):
        result = await write(self, *args, **kwargs)
        if self.name == "users" and ((args[1] if len(args) > 1 else {}).get("$set") or {}).get("account_status"):
            state["landed"] = True
        return result

    async def fails_after(self, *args, **kwargs):
        projection = args[1] if len(args) > 1 else kwargs.get("projection")
        # the route's read of the account it answers with (its safe fields), not a follow-up's own read
        if state["landed"] and state["armed"] and self.name == "users" and "reactivated_at" in (projection or {}):
            state["armed"] = False
            raise AutoReconnect("synthetic: the read after the write failed")
        return await read(self, *args, **kwargs)
    with monkeypatch.context() as once:
        once.setattr(AsyncIOMotorCollection, "update_one", lands)
        once.setattr(AsyncIOMotorCollection, "find_one", fails_after)
        lost = _send(acct, route, key)
    assert state["armed"] is False, "the read after the write was not reached"
    assert lost.status_code == 503 and lost.json()["detail"]["code"] == "admin_action_uncertain", lost.text
    aid = lost.json()["detail"]["action_id"]
    [outcome] = _audit(acct, aid, "outcome")
    assert outcome["outcome"] == "uncertain" and outcome["metadata"]["external_started_at"]
    landed = _row(acct)
    assert landed["account_status"] == AFTER[route]
    settled = _send(acct, route, key)
    assert settled.status_code == 200 and settled.json()["reconciled"] is True, settled.text
    assert _row(acct) == landed


# ---------------------------------------------------------------------------
# What a suspension ends

def _admin_target(acct):
    """An admin account with its own privileged session and refresh token."""
    acct.db.users.update_one({"id": acct.target}, {"$set": {"role": "admin", "platform_role": "platform_admin",
                                                            "email_verified": True}})
    token = establish_privileged_session(acct.db, acct.target, role="admin", barn_id=acct.barn)
    acct.db.refresh_tokens.insert_one({"user_id": acct.target, "token_hash": "g6-" + acct.tag, "revoked": False})
    return {"Authorization": f"Bearer {token}"}


def _sessions_open(acct):
    return acct.db[privileged_session.COLLECTION].count_documents({"user_id": acct.target, "revoked_at": None})


def test_a_suspension_ends_every_privileged_session_and_refresh_token(acct):
    _admin_target(acct)
    assert _sessions_open(acct) == 1
    r = _send(acct, "suspend", _key("ends"))
    assert r.status_code == 200, r.text
    assert _sessions_open(acct) == 0
    row = acct.db[privileged_session.COLLECTION].find_one({"user_id": acct.target})
    assert row["revoked_reason"] == "admin.user.suspend"
    assert acct.db.refresh_tokens.find_one({"user_id": acct.target})["revoked"] is True


def test_a_reactivated_admin_has_to_sign_in_again(acct):
    own = _admin_target(acct)
    assert acct.client.get("/api/admin/portal/me", headers=own).status_code == 200
    assert _send(acct, "suspend", _key("off")).status_code == 200
    assert acct.client.get("/api/admin/portal/me", headers=own).status_code == 401  # suspended: refused per request
    assert _send(acct, "reactivate", _key("on")).status_code == 200
    back = acct.client.get("/api/admin/portal/me", headers=own)
    assert back.status_code == 403 and back.headers.get(privileged_session.HEADER) == "revoked", back.text


def test_a_session_end_that_fails_makes_the_suspension_uncertain_and_the_same_key_ends_them(acct, monkeypatch):
    _admin_target(acct)
    key, original, state = _key("revoke"), privileged_session.revoke_all, {"armed": True}

    async def fails_once(*args, **kwargs):
        if state["armed"]:
            state["armed"] = False
            raise AutoReconnect("synthetic: the session write failed")
        return await original(*args, **kwargs)
    monkeypatch.setattr(privileged_session, "revoke_all", fails_once)
    first = _send(acct, "suspend", key)
    assert first.status_code == 503 and first.json()["detail"]["code"] == "admin_action_uncertain", first.text
    assert _row(acct)["account_status"] == "suspended" and _sessions_open(acct) == 1
    settled = _send(acct, "suspend", key)
    assert settled.status_code == 200 and settled.json()["reconciled"] is True, settled.text
    assert _sessions_open(acct) == 0
    assert acct.db.audit_log.count_documents({"action": ACTIONS["suspend"] + ".intent"}) == 1


def test_a_refresh_token_revoke_that_fails_does_not_fail_the_suspension(acct, monkeypatch):
    _admin_target(acct)
    original = AsyncIOMotorCollection.update_many

    async def refuses_tokens(self, *args, **kwargs):
        if self.name == "refresh_tokens":
            raise AutoReconnect("synthetic: the refresh-token write failed")
        return await original(self, *args, **kwargs)
    monkeypatch.setattr(AsyncIOMotorCollection, "update_many", refuses_tokens)
    r = _send(acct, "suspend", _key("best-effort"))
    assert r.status_code == 200 and r.json()["account_status"] == "suspended", r.text
    assert _sessions_open(acct) == 0


# ---------------------------------------------------------------------------
# The drawer's path: the two editor commands run the same actions under their receipt's id

def _envelope(acct, route, request_id):
    base = acct.client.get(f"/api/editor-sources/{ADAPTER}", headers=acct.headers,
                           params={"subject_id": acct.target})
    assert base.status_code == 200, base.text
    return {"request_id": request_id, "base_version": base.json()["source_version"], "data": {},
            "context": {"subject_id": acct.target, "source_version": "everyday-editor:v1", "record_id": route}}


def _command(acct, route, envelope):
    return acct.client.post(f"/api/editor-commands/{ADAPTER}/{route}", headers=acct.headers, json=envelope)


def _check(acct, route, envelope):
    return acct.client.get(f"/api/editor-commands/{ADAPTER}/{route}/{envelope['request_id']}", headers=acct.headers)


def _receipt(acct, envelope):
    return acct.db[RECEIPTS].find_one({"request_id": envelope["request_id"], "adapter": ADAPTER})


@pytest.mark.parametrize("route", ROUTES)
def test_an_editor_command_is_one_action_under_its_receipts_id(acct, route):
    _ready(acct, route)
    envelope = _envelope(acct, route, _key("alias"))
    r = _command(acct, route, envelope)
    assert r.status_code == 200 and r.json()["state"] == "completed", r.text
    [claim] = _claims(acct)
    assert (claim["action"], claim["resource_type"], claim["state"]) == (ACTIONS[route], "user", claims.COMPLETED)
    assert claim["proof_key"] == _receipt(acct, envelope)["_id"]
    assert acct.db.audit_log.count_documents({"action": ACTIONS[route] + ".intent"}) == 1
    again = _command(acct, route, envelope)
    assert again.status_code == 200 and again.json() == r.json(), again.text
    assert len(_claims(acct)) == 1


@pytest.mark.parametrize("route", ROUTES)
def test_an_editor_command_whose_answer_was_lost_is_uncertain_and_its_receipt_confirms_it(acct, monkeypatch, route):
    _ready(acct, route)
    envelope = _envelope(acct, route, _key("alias-lost"))
    with monkeypatch.context() as once:
        state = _lose_users_write(once)
        lost = _command(acct, route, envelope)
    assert state["armed"] is False, "the write was not reached"
    assert lost.status_code == 503 and lost.json()["detail"]["code"] == "admin_action_uncertain", lost.text
    landed = _row(acct)
    check = _check(acct, route, envelope)
    assert check.status_code == 200 and check.json()["state"] == "completed", check.text
    assert _row(acct) == landed
    assert acct.db.audit_log.count_documents({"action": ACTIONS[route] + ".intent"}) == 1


@pytest.mark.parametrize("route", ROUTES)
def test_an_editor_command_with_nothing_to_change_ends_in_its_own_state_that_no_seal_takes(acct, route):
    acct.db.users.update_one({"id": acct.target}, {"$set": {"account_status": AFTER[route]}})
    envelope = _envelope(acct, route, _key("alias-noop"))
    r = _command(acct, route, envelope)
    assert r.status_code == 200 and r.json()["state"] == "completed", r.text
    [claim] = _claims(acct)
    assert claim["state"] == claims.NO_CHANGE and claim["no_change_status"] == AFTER[route]
    assert claim["effect_started_at"] is None and claim["lease"] is None and claim["lease_until"] is None
    assert _user_rows(acct) == 0
    # Condition A: a seal attempt on it does nothing.
    acct.client.portal.call(claims.seal_unapplied, app_db[claims.COLLECTION], claim)
    assert acct.db[claims.COLLECTION].find_one({"_id": claim["_id"]})["state"] == claims.NO_CHANGE
    assert _check(acct, route, envelope).json()["state"] == "completed"


async def _alias_again(acct, route, envelope):
    """The alias's own action asked again under its receipt's id, as the command runs it (admitted first)."""
    actor = {**await app_db.users.find_one({"id": acct.uid}, {"_id": 0}), "_privileged_session": proven_verdict()}
    stored = await app_db[RECEIPTS].find_one({"request_id": envelope["request_id"], "adapter": ADAPTER})
    key, binding = await admin_editor_commands.admit(app_db, actor, ADAPTER, route, stored["context"],
                                                     stored["base_version"], envelope["request_id"])
    endpoint = next(r.endpoint for r in acct.client.app.routes
                    if getattr(r, "path", "") == "/api/admin/portal/users/{user_id}/" + route)
    request = Request({"type": "http", "method": "POST", "path": _path(acct, route), "headers": [],
                       "query_string": b"", "client": ("127.0.0.1", 1), "server": ("testserver", 80)})
    key_token, binding_token = claims.alias_key.set(key), claims.alias_binding.set(binding)
    try:
        return await endpoint(user_id=acct.target, request=request, user=actor)
    except HTTPException as error:  # an answer, not a crash: the test compares it
        return {"status_code": error.status_code, "detail": error.detail}
    finally:
        claims.alias_binding.reset(binding_token)
        claims.alias_key.reset(key_token)


@pytest.mark.parametrize("route", ROUTES)
def test_a_no_change_answered_again_says_the_status_it_found_and_reads_the_rest_fresh(acct, monkeypatch, route):
    """Condition B: the claim keeps only the status the no-op read; a replay reads every other field now."""
    acct.db.users.update_one({"id": acct.target}, {"$set": {"account_status": AFTER[route]}})
    envelope = _envelope(acct, route, _key("alias-replay"))
    assert _command(acct, route, envelope).status_code == 200
    [claim] = _claims(acct)
    assert {k for k in claim if k.startswith("no_change")} == {"no_change_status", "no_change_at"}
    assert not {"full_name", "email", "role", "barn_id"} & set(claim)
    acct.db.users.update_one({"id": acct.target}, {"$set": {"account_status": BEFORE[route], "full_name": "Renamed"}})
    acct.db[RECEIPTS].update_one({"_id": claim["proof_key"]}, {"$set": {"state": "pending"}})
    monkeypatch.setattr(privileged_session, "enforce_step_up", lambda user: None)
    answer = acct.client.portal.call(_alias_again, acct, route, envelope)
    assert answer.get("_noop") is True and answer.get("replayed") is True, answer
    assert answer["account_status"] == AFTER[route] and answer["full_name"] == "Renamed"
    assert _row(acct)["account_status"] == BEFORE[route]  # nothing was written
    assert len(_claims(acct)) == 1 and _claims(acct)[0]["state"] == claims.NO_CHANGE and _user_rows(acct) == 0


@pytest.mark.parametrize("route", ROUTES)
def test_a_pending_receipt_whose_action_found_nothing_to_change_is_completed_by_its_check(acct, route):
    """The command stopped after its claim ended in NO_CHANGE and before the no-op wrote its proof."""
    acct.db.users.update_one({"id": acct.target}, {"$set": {"account_status": AFTER[route]}})
    envelope = _envelope(acct, route, _key("alias-stopped"))
    assert _command(acct, route, envelope).status_code == 200
    receipt = _receipt(acct, envelope)
    acct.db.users.update_one({"id": acct.target}, {"$unset": {f"_editor_command_proofs.{receipt['_id']}": ""}})
    acct.db[RECEIPTS].update_one({"_id": receipt["_id"]}, {"$set": {"state": "pending"},
                                                           "$unset": {"result": "", "completed_at": ""}})
    check = _check(acct, route, envelope)
    assert check.status_code == 200 and check.json()["state"] == "completed", check.text
    assert _receipt(acct, envelope)["state"] == "completed"
    assert acct.db[claims.COLLECTION].find_one({"proof_key": receipt["_id"]})["state"] == claims.NO_CHANGE


def test_the_user_commands_are_aliases():
    # FF-42-R002 (2): approve, reject and request-info joined the two status commands (test_admin_user_review_runner).
    mapped = {action for adapter, action in admin_editor_commands.ALIAS_MAP if adapter == ADAPTER}
    assert mapped == {"suspend", "reactivate", "approve", "reject", "request-info"}
    assert admin_editor_commands.ALIAS_MAP[(ADAPTER, "suspend")] == ("admin.user.suspend", "user")
    assert admin_editor_commands.ALIAS_MAP[(ADAPTER, "reactivate")] == ("admin.user.reactivate", "user")


def test_reactivate_is_an_access_change_and_suspend_stays_critical():
    route = ("POST", "/api/admin/portal/users/{user_id}/reactivate")
    alias = ("POST", f"/api/editor-commands/{ADAPTER}/reactivate")
    assert audit_policy.ACTION_CLASS[route] == audit_policy.ACTION_CLASS[alias] == "access_change"
    assert route not in audit_policy.UNRESOLVED and alias not in audit_policy.UNRESOLVED
    suspend = ("POST", "/api/admin/portal/users/{user_id}/suspend")
    assert audit_policy.ACTION_CLASS[suspend] == "critical" and suspend in audit_policy.FAIL_CLOSED_ACTIONS
    for action in ("approve", "reject", "request-info"):  # FF-42-R002 (2): fail-closed actions now
        assert ("POST", f"/api/editor-commands/{ADAPTER}/{action}") not in audit_policy.UNRESOLVED


def test_the_reactivate_command_still_asks_for_a_step_up_as_it_did():
    """The class change adds no gate: the step-up list already named the reactivate and its command."""
    paths = privileged_session.STEP_UP_ACTIONS
    assert ("POST", "/api/admin/portal/users/{user_id}/reactivate") in paths
    source = inspect.getsource(privileged_session)
    assert f'"/api/editor-commands/{ADAPTER}/reactivate": "/api/admin/portal/users/{{user_id}}/reactivate"' in source
