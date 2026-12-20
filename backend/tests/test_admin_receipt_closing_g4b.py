"""An editor receipt closes as "not applied" when its action applied nothing and never can
(issue 1953), through the assembled app on a real MongoDB.

An editor command never runs a request twice, so a receipt left pending keeps the screen's
controls locked. Each case here stops a command at one exact point, then checks its receipt.
"""
from __future__ import annotations

import asyncio
import inspect
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import APIRouter, HTTPException
from motor.motor_asyncio import AsyncIOMotorCollection
from pymongo.errors import AutoReconnect

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT / "backend", Path(__file__).resolve().parent):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from core import admin_action_claims as claims  # noqa: E402
from core import admin_editor_commands as commands  # noqa: E402
from core import audit, editor_commands  # noqa: E402
from core.editor_commands import COLLECTION as RECEIPTS  # noqa: E402
from test_admin_support_runner_g4 import (  # noqa: E402
    ACTIONS, COMMAND, EXPIRED, NOTE, ROUTES, _audit, _claims, _envelope, _key, _post, _row, _value, desk)
from test_admin_audit_p01e2 import _super_admin  # noqa: E402
from test_admin_webhook_note_runner_g2 import _entered, _Hold, _install  # noqa: E402

AGAIN = "Nothing was saved by this action. Submit it again."
REVIEW = "Nothing was saved by this action. Review the current records before another."
__all__ = ["desk"]


def _send(desk, route, envelope):
    return desk.client.post(COMMAND + route, headers=desk.headers, json=envelope)


def _check(desk, route, envelope):
    return desk.client.get(f"{COMMAND}{route}/{envelope['request_id']}", headers=desk.headers)


def _receipt(desk, envelope):
    return desk.db[RECEIPTS].find_one({"request_id": envelope["request_id"]})


def _claim(desk, envelope):
    return desk.db[claims.COLLECTION].find_one({"proof_key": _receipt(desk, envelope)["_id"]})


def _age(desk, envelope, seconds=claims.LEASE_SECONDS + 1):
    old = (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()
    desk.db[RECEIPTS].update_one({"request_id": envelope["request_id"]}, {"$set": {"started_at": old}})


def _closed(desk, envelope, answer, reason, message=REVIEW):
    """The answer, the receipt and the claim all say the same, and the person may send a new request."""
    assert answer.status_code == 200, answer.text
    assert answer.json() == {
        "state": "rejected", "request_id": envelope["request_id"], "adapter": "admin_support_editor",
        "action": _receipt(desk, envelope)["action"], "rejection_code": "command_not_applied",
        "retry_with_new_request": True, "message": message}
    claim, receipt = _claim(desk, envelope), _receipt(desk, envelope)
    assert (claim["state"], claim["reason"], claim["lease"]) == (claims.SEALED, reason, None)
    assert receipt["no_effect_proof"] == {"schema": claims.NOT_APPLIED_SCHEMA, "claim_id": claim["_id"],
                                          "action_id": claim["action_id"], "reason": reason,
                                          "sealed_at": claim["sealed_at"]}


def _pending(answer):
    assert answer.status_code == 200 and answer.json()["state"] == "pending", answer.text


def _failing(monkeypatch, collection, method, when, *, after=False):
    """One database error at one write: before it reaches the server, or after it was stored."""
    original, state = getattr(AsyncIOMotorCollection, method), {"armed": True}

    async def fail(self, *args, **kwargs):
        if state["armed"] and self.name == collection and when(*args):
            state["armed"] = False
            if after:
                await original(self, *args, **kwargs)
            raise AutoReconnect("synthetic: no answer from the server")
        return await original(self, *args, **kwargs)

    monkeypatch.setattr(AsyncIOMotorCollection, method, fail)
    return state


def _unread_audit(monkeypatch):
    """The audit log takes rows, but an action's rows cannot be read back."""
    real, state = AsyncIOMotorCollection.find, {"failed": 0}

    def unread(self, query=None, *args, **kwargs):
        if self.name == "audit_log" and "metadata.action_id" in (query or {}):
            state["failed"] += 1
            raise AutoReconnect("synthetic: no answer from the server")
        return real(self, query, *args, **kwargs)

    monkeypatch.setattr(AsyncIOMotorCollection, "find", unread)
    return state


def _left_open(desk, monkeypatch, route="status", request_id="left-open"):
    """A refused command whose receipt was not closed, as the code before this change left it: its
    claim released open, its refused outcome row written."""
    envelope = _envelope(desk, route, desk.bodies[route][0], _key(request_id))

    async def nothing(*args):
        return None

    # Another write lands after the command's last read of the ticket.
    real, state = commands.GuardedCollection.update_one, {"moved": False}

    async def moved(self, *args, **kwargs):
        if not state["moved"]:
            state["moved"] = True
            desk.db.support_tickets.update_one({"_id": desk.oid}, {"$set": {"description": "changed meanwhile"}})
        return await real(self, *args, **kwargs)

    with monkeypatch.context() as before:
        before.setattr(commands, "_closed_after", nothing)
        before.setattr(commands.GuardedCollection, "update_one", moved)
        refused = _send(desk, route, envelope)
    assert refused.status_code == 409 and _receipt(desk, envelope)["state"] == "pending", refused.text
    claim = _claim(desk, envelope)
    assert (claim["state"], claim["lease"], claim["effect_started_at"]) == (claims.OPEN, None, None)
    return envelope


def _stopped_after_intent(desk, monkeypatch, until=EXPIRED):
    """The same claim as a process leaves it when it stops between the intent row and the effect marker."""
    envelope = _left_open(desk, monkeypatch, request_id="stopped")
    claim = _claim(desk, envelope)
    desk.db[claims.COLLECTION].update_one({"_id": claim["_id"]}, {"$set": {
        "state": claims.RUNNING, "lease": "gone", "lease_until": until}})
    desk.db.audit_log.delete_many({"metadata.action_id": claim["action_id"], "metadata.phase": "outcome"})
    assert len(_audit(desk, claim["action_id"], "intent")) == 1
    return envelope, claim["action_id"]


# ---------------------------------------------------------------------------
# 1. Refused before its write, or its one write matched nothing

def test_a_claim_released_before_this_change_is_closed_by_the_next_check(desk, monkeypatch):
    envelope = _left_open(desk, monkeypatch)
    before, action_id = _row(desk), _claim(desk, envelope)["action_id"]
    _closed(desk, envelope, _check(desk, "status", envelope), claims.REFUSED_REASON)
    assert _row(desk) == before
    assert _audit(desk, action_id, "resolution") == []  # its refusal was already recorded
    for answer in (_check(desk, "status", envelope), _send(desk, "status", envelope)):
        _closed(desk, envelope, answer, claims.REFUSED_REASON)


def test_the_same_request_sent_again_closes_it_too(desk, monkeypatch):
    envelope = _left_open(desk, monkeypatch)
    _closed(desk, envelope, _send(desk, "status", envelope), claims.REFUSED_REASON)


def test_a_command_refused_behind_an_unsettled_action_closes_at_once_and_leaves_that_action_as_it_is(desk, monkeypatch):
    first = _envelope(desk, "status", {"status": "in_progress"}, _key("first"))
    with monkeypatch.context() as lost:
        _failing(lost, "support_tickets", "update_one", lambda *a: True, after=True)
        assert _send(desk, "status", first).status_code == 503
    assert _check(desk, "status", first).json()["state"] == "completed"
    assert _claim(desk, first)["state"] == claims.UNCERTAIN
    second = _envelope(desk, "status", {"status": "waiting"}, _key("second"))

    class Refusing:
        def __getattr__(self, name):
            return getattr(real, name)

        async def insert_one(self, doc):
            raise RuntimeError("synthetic: audit store down")

    real = audit.db.audit_log
    with monkeypatch.context() as down:
        down.setattr(audit, "db", SimpleNamespace(audit_log=Refusing()))
        _closed(desk, second, _send(desk, "status", second), claims.REFUSED_REASON)
    assert _claim(desk, first)["state"] == claims.UNCERTAIN and _row(desk)["status"] == "in_progress"


def test_a_plan_that_could_not_be_saved_closes_the_receipt(desk, monkeypatch):
    envelope, before = _envelope(desk, "status", {"status": "waiting"}, _key("plan")), _row(desk)
    _failing(monkeypatch, claims.COLLECTION, "update_one", lambda q, u, *a: "plan" in (u.get("$set") or {}))
    _closed(desk, envelope, _send(desk, "status", envelope), claims.REFUSED_REASON)
    assert _row(desk) == before


def test_an_order_ahead_of_this_servers_clock_closes_the_receipt(desk):
    assert _post(desk, "status", _key("now"), {"status": "in_progress"}).status_code == 200
    proofs = _row(desk)[claims.PROOF_FIELD]
    [order] = [k for k in proofs if k.startswith("order_")]
    desk.db.support_tickets.update_one({"_id": desk.oid}, {"$set": {f"{claims.PROOF_FIELD}.{order}": "2999|ahead"}})
    envelope = _envelope(desk, "status", {"status": "waiting"}, _key("behind"))
    _closed(desk, envelope, _send(desk, "status", envelope), claims.REFUSED_REASON)
    assert _row(desk)["status"] == "in_progress"


def test_an_action_that_stopped_after_its_intent_is_closed_and_its_intent_is_answered(desk, monkeypatch):
    envelope, action_id = _stopped_after_intent(desk, monkeypatch)
    _closed(desk, envelope, _check(desk, "status", envelope), claims.REFUSED_REASON)
    [row] = _audit(desk, action_id, "resolution")
    assert (row["action"], row["outcome"], row["resource_id"]) == (ACTIONS["status"], "refused", desk.ticket)
    assert row["metadata"]["not_applied"] is True


def test_a_resolution_row_that_cannot_be_stored_does_not_keep_the_receipt_pending(desk, monkeypatch):
    envelope, action_id = _stopped_after_intent(desk, monkeypatch)
    state = _failing(monkeypatch, "audit_log", "insert_one",
                     lambda doc, *a: (doc.get("metadata") or {}).get("phase") == "resolution")
    _closed(desk, envelope, _check(desk, "status", envelope), claims.REFUSED_REASON)
    assert state["armed"] is False and _audit(desk, action_id, "resolution") == []


def test_an_audit_log_that_cannot_be_read_does_not_lose_the_resolution_row(desk, monkeypatch):
    envelope, action_id = _stopped_after_intent(desk, monkeypatch)
    with monkeypatch.context() as broken:
        state = _unread_audit(broken)
        _closed(desk, envelope, _check(desk, "status", envelope), claims.REFUSED_REASON)
    assert state["failed"] == 1 and len(_audit(desk, action_id, "resolution")) == 1


def test_an_intent_that_was_stored_although_its_answer_was_lost_is_answered(desk, monkeypatch):
    envelope, before = _envelope(desk, "status", {"status": "waiting"}, _key("intent")), _row(desk)
    _failing(monkeypatch, "audit_log", "insert_one",
             lambda doc, *a: (doc.get("metadata") or {}).get("phase") == "intent", after=True)
    _closed(desk, envelope, _send(desk, "status", envelope), claims.NOT_APPLIED_REASON, AGAIN)
    action_id = _claim(desk, envelope)["action_id"]
    assert len(_audit(desk, action_id, "intent")) == 1 and _row(desk) == before
    [row] = _audit(desk, action_id, "resolution")
    assert (row["outcome"], _audit(desk, action_id, "outcome")) == ("refused", [])


@pytest.mark.parametrize("route", ROUTES)
def test_a_record_that_cannot_be_read_just_before_its_write_closes_the_receipt(desk, monkeypatch, route):
    envelope, before = _envelope(desk, route, desk.bodies[route][0], _key("unread")), _row(desk)
    state = _failing(monkeypatch, "support_tickets", "find_one", lambda q, *a: "$and" in q)
    _closed(desk, envelope, _send(desk, route, envelope), claims.REFUSED_REASON)
    assert state["armed"] is False and _row(desk) == before


@pytest.mark.parametrize("route", ROUTES)
def test_a_record_that_cannot_be_read_just_after_its_write_is_not_called_not_applied(desk, monkeypatch, route):
    envelope = _envelope(desk, route, desk.bodies[route][0], _key("landed"))
    state = _failing(monkeypatch, "support_tickets", "find_one",
                     lambda q, *a: list(q) == ["_id"] and claims.PROOF_FIELD in _row(desk))
    answer = _send(desk, route, envelope)
    assert state["armed"] is False and answer.status_code == 503, answer.text
    assert _check(desk, route, envelope).json()["state"] == "completed"


def test_a_live_lease_keeps_the_receipt_pending(desk, monkeypatch):
    live = (datetime.now(timezone.utc) + timedelta(seconds=60)).isoformat()
    envelope, action_id = _stopped_after_intent(desk, monkeypatch, until=live)
    _age(desk, envelope)
    before = _claim(desk, envelope)
    _pending(_check(desk, "status", envelope))
    assert _claim(desk, envelope) == before and _audit(desk, action_id, "resolution") == []


@pytest.mark.parametrize("after", [False, True], ids=["not stored", "stored, answer lost"])
def test_a_seal_that_is_not_confirmed_is_settled_by_a_later_check(desk, monkeypatch, after):
    envelope, action_id = _stopped_after_intent(desk, monkeypatch)
    with monkeypatch.context() as broken:
        state = _failing(broken, claims.COLLECTION, "update_one",
                         lambda q, u, *a: (u.get("$set") or {}).get("state") == claims.SEALED, after=after)
        first = _check(desk, "status", envelope)
        assert state["armed"] is False
    if after:  # it is read back before anything is said
        _closed(desk, envelope, first, claims.REFUSED_REASON)
    else:
        _pending(first)
        _closed(desk, envelope, _check(desk, "status", envelope), claims.REFUSED_REASON)
    assert len(_audit(desk, action_id, "resolution")) == 1


def test_a_command_still_running_after_its_receipt_was_closed_cannot_write(desk, monkeypatch):
    """Held after its claim is stored, before its effect marker; its lease ends and the check closes it."""
    envelope, before = _envelope(desk, "status", {"status": "waiting"}, _key("slow")), _row(desk)

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=desk.client.app),
                                     base_url="http://testserver") as api:
            hold = _Hold(claims.COLLECTION, "update_one", lambda q, u, *a: "effect_started_at" in (u.get("$set") or {}))
            _install(monkeypatch, [hold])
            slow = asyncio.ensure_future(api.post(COMMAND + "status", headers=desk.headers, json=envelope))
            await _entered(hold, slow)
            desk.db[claims.COLLECTION].update_many({}, {"$set": {"lease_until": EXPIRED}})
            checked = await api.get(f"{COMMAND}status/{envelope['request_id']}", headers=desk.headers)
            hold.go.set()
            return checked, await slow

    checked, slow = desk.client.portal.call(run)
    for answer in (checked, slow):
        _closed(desk, envelope, answer, claims.REFUSED_REASON)
    assert _row(desk) == before


def test_a_check_that_read_the_claim_before_its_write_started_cannot_close_it(desk, monkeypatch):
    """The check is held at its seal; the write's marker is stored meanwhile, under the same state and lease."""
    envelope = _envelope(desk, "status", {"status": "waiting"}, _key("race"))

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=desk.client.app),
                                     base_url="http://testserver") as api:
            marker = _Hold(claims.COLLECTION, "update_one", lambda q, u, *a: "effect_started_at" in (u.get("$set") or {}))
            seal = _Hold(claims.COLLECTION, "update_one", lambda q, u, *a: (u.get("$set") or {}).get("state") == claims.SEALED)
            write = _Hold("support_tickets", "update_one", lambda *a: True)
            _install(monkeypatch, [marker, seal, write])
            url = f"{COMMAND}status/{envelope['request_id']}"
            slow = asyncio.ensure_future(api.post(COMMAND + "status", headers=desk.headers, json=envelope))
            await _entered(marker, slow)
            desk.db[claims.COLLECTION].update_many({}, {"$set": {"lease_until": EXPIRED}})
            check = asyncio.ensure_future(api.get(url, headers=desk.headers))
            await _entered(seal, check)
            marker.go.set()
            await _entered(write, slow)
            seal.go.set()
            checked, during = await check, _claim(desk, envelope)
            write.go.set()
            return checked, during, await slow, await api.get(url, headers=desk.headers)

    checked, during, slow, later = desk.client.portal.call(run)
    _pending(checked)
    assert during["state"] == claims.RUNNING and during["effect_started_at"]
    for answer in (slow, later):
        assert answer.status_code == 200 and answer.json()["state"] == "completed", answer.text
    assert _row(desk)["status"] == "waiting" and _claim(desk, envelope)["state"] == claims.COMPLETED


@pytest.mark.parametrize("route", ROUTES)
def test_after_the_answer_the_version_last_read_is_refused_before_a_receipt_is_stored(desk, monkeypatch, route):
    first = _left_open(desk, monkeypatch, route)  # the ticket changed while it was refused
    _closed(desk, first, _check(desk, route, first), claims.REFUSED_REASON)
    before, again = _row(desk), {**first, "request_id": _key("again")}
    refused = _send(desk, route, again)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "editor_command_rejected", refused.text
    assert _receipt(desk, again) is None and len(_claims(desk)) == 1 and _row(desk) == before
    reviewed = _envelope(desk, route, first["data"], _key("reviewed"))
    assert reviewed["base_version"] != first["base_version"]
    assert _send(desk, route, reviewed).json()["state"] == "completed"


# ---------------------------------------------------------------------------
# 2. No claim was ever stored

@pytest.mark.parametrize("collection", [claims.KEYS_COLLECTION, claims.COLLECTION])
def test_a_command_that_could_not_store_its_key_or_its_claim_closes_at_once(desk, monkeypatch, collection):
    envelope, before = _envelope(desk, "notes", {"body": NOTE}, _key("unstored")), _row(desk)
    state = _failing(monkeypatch, collection, "insert_one", lambda *a: True)
    answer = _send(desk, "notes", envelope)
    assert state["armed"] is False
    _closed(desk, envelope, answer, claims.UNRECORDED_REASON)
    assert _row(desk) == before and len(_claims(desk)) == 1
    claim = _claim(desk, envelope)
    assert claim["fingerprint"] == claims.UNKNOWN_INPUT and NOTE not in str(claim)
    assert _audit(desk, claim["action_id"], "resolution") == []  # there is no intent to answer


def test_a_claim_stored_without_an_answer_is_the_one_that_is_judged(desk, monkeypatch):
    envelope = _envelope(desk, "status", {"status": "waiting"}, _key("half"))
    _failing(monkeypatch, claims.COLLECTION, "insert_one", lambda *a: True, after=True)
    assert _send(desk, "status", envelope).status_code == 503
    _age(desk, envelope)
    _pending(_check(desk, "status", envelope))  # its lease is live
    desk.db[claims.COLLECTION].update_many({}, {"$set": {"lease_until": EXPIRED}})
    _closed(desk, envelope, _check(desk, "status", envelope), claims.REFUSED_REASON)
    assert len(_claims(desk)) == 1


def _unclaimed(desk, monkeypatch):
    """A receipt whose process stopped before it stored a claim."""
    envelope = _envelope(desk, "status", {"status": "waiting"}, _key("unclaimed"))

    async def stopped(*args, **kwargs):
        raise commands.BindingUnconfirmed(409, "synthetic: stopped here")

    with monkeypatch.context() as stop:
        stop.setattr(commands, "admit", stopped)
        assert _send(desk, "status", envelope).status_code == 409
    assert _receipt(desk, envelope)["state"] == "pending" and _claim(desk, envelope) is None
    return envelope


def test_a_receipt_without_a_claim_closes_only_after_the_lease_time(desk, monkeypatch):
    envelope = _unclaimed(desk, monkeypatch)
    _pending(_check(desk, "status", envelope))
    _age(desk, envelope, claims.LEASE_SECONDS - 20)
    _pending(_check(desk, "status", envelope))
    assert _claim(desk, envelope) is None
    _age(desk, envelope)
    _closed(desk, envelope, _check(desk, "status", envelope), claims.UNRECORDED_REASON)


def test_an_action_that_was_never_recorded_gets_no_audit_row_of_its_own(desk, monkeypatch):
    envelope = _unclaimed(desk, monkeypatch)
    _age(desk, envelope)
    with monkeypatch.context() as broken:
        _unread_audit(broken)
        _closed(desk, envelope, _check(desk, "status", envelope), claims.UNRECORDED_REASON)
    assert desk.db.audit_log.count_documents({"metadata.action_id": _claim(desk, envelope)["action_id"]}) == 0


@pytest.mark.parametrize("stored", [None, {}, {"runner": "another"}], ids=["none", "empty", "another"])
def test_a_receipt_that_does_not_say_it_runs_under_the_runner_stays_pending(desk, monkeypatch, stored):
    """A receipt from before its command moved has no claim either, and its write may have run."""
    envelope = _unclaimed(desk, monkeypatch)
    assert _receipt(desk, envelope)["operation"] == commands.RUNS_UNDER
    desk.db[RECEIPTS].update_one({"request_id": envelope["request_id"]},
                                 {"$unset": {"operation": ""}} if stored is None else {"$set": {"operation": stored}})
    _age(desk, envelope)
    _pending(_check(desk, "status", envelope))
    assert _claim(desk, envelope) is None


def test_a_check_about_to_close_an_unclaimed_receipt_gives_way_to_the_command(desk, monkeypatch):
    envelope = _envelope(desk, "notes", {"body": NOTE}, _key("first"))

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=desk.client.app),
                                     base_url="http://testserver") as api:
            original = _Hold(claims.COLLECTION, "insert_one", lambda doc, *a: doc.get("state") == claims.RUNNING)
            sealed = _Hold(claims.COLLECTION, "insert_one", lambda doc, *a: doc.get("state") == claims.SEALED)
            _install(monkeypatch, [original, sealed])
            command = asyncio.ensure_future(api.post(COMMAND + "notes", headers=desk.headers, json=envelope))
            await _entered(original, command)
            _age(desk, envelope)
            check = asyncio.ensure_future(api.get(f"{COMMAND}notes/{envelope['request_id']}", headers=desk.headers))
            await _entered(sealed, check)
            original.go.set()
            done = await command
            sealed.go.set()
            return done, await check

    for answer in desk.client.portal.call(run):
        assert answer.status_code == 200 and answer.json()["state"] == "completed", answer.text
    assert _value(desk, "notes") == [{"body": NOTE}]
    assert [c["state"] for c in _claims(desk)] == [claims.COMPLETED]


def test_a_command_that_arrives_after_its_receipt_was_closed_is_not_applied(desk, monkeypatch):
    envelope, before = _envelope(desk, "notes", {"body": NOTE}, _key("late")), _row(desk)

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=desk.client.app),
                                     base_url="http://testserver") as api:
            hold = _Hold(claims.COLLECTION, "insert_one", lambda doc, *a: doc.get("state") == claims.RUNNING)
            _install(monkeypatch, [hold])
            late = asyncio.ensure_future(api.post(COMMAND + "notes", headers=desk.headers, json=envelope))
            await _entered(hold, late)
            _age(desk, envelope)
            checked = await api.get(f"{COMMAND}notes/{envelope['request_id']}", headers=desk.headers)
            hold.go.set()
            return checked, await late

    checked, late = desk.client.portal.call(run)
    for answer in (checked, late):
        _closed(desk, envelope, answer, claims.UNRECORDED_REASON)
    assert _row(desk) == before and len(_claims(desk)) == 1


# ---------------------------------------------------------------------------
# 3. Superseded; and what stays as it is

def _lost(desk, monkeypatch, route):
    envelope = _envelope(desk, route, desk.bodies[route][0], _key("lost"))
    with monkeypatch.context() as lost:
        _failing(lost, "support_tickets", "update_one", lambda *a: True)
        assert _send(desk, route, envelope).status_code == 503
    return envelope


def test_a_lost_write_that_a_later_action_overtook_is_closed(desk, monkeypatch):
    envelope = _lost(desk, monkeypatch, "status")
    _pending(_check(desk, "status", envelope))
    assert _post(desk, "status", _key("later"), {"status": "resolved"}).status_code == 200
    assert _post(desk, "status", _key("last"), {"status": "waiting"}).status_code == 200
    claim, before = _claim(desk, envelope), _row(desk)
    assert claim["state"] == claims.SUPERSEDED
    _closed(desk, envelope, _check(desk, "status", envelope), claims.SUPERSEDED_REASON)
    assert _claim(desk, envelope)["effect_started_at"] == claim["effect_started_at"] is not None
    assert _row(desk) == before


def test_an_overtaken_write_still_on_its_way_when_its_receipt_is_closed_changes_nothing(desk, monkeypatch):
    envelope = _envelope(desk, "status", {"status": "in_progress"}, _key("slow"))

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=desk.client.app),
                                     base_url="http://testserver") as api:
            write = _Hold("support_tickets", "update_one", lambda *a: True)
            _install(monkeypatch, [write])
            slow = asyncio.ensure_future(api.post(COMMAND + "status", headers=desk.headers, json=envelope))
            await _entered(write, slow)
            desk.db[claims.COLLECTION].update_many({}, {"$set": {"lease_until": EXPIRED}})
            for value in ("resolved", "waiting"):
                later = await api.post(desk.url + "status", json={"status": value},
                                       headers={**desk.headers, claims.HEADER: _key(value)})
                assert later.status_code == 200, later.text
            checked, before = await api.get(f"{COMMAND}status/{envelope['request_id']}", headers=desk.headers), _row(desk)
            write.go.set()
            return checked, before, await slow

    checked, before, slow = desk.client.portal.call(run)
    for answer in (checked, slow):
        _closed(desk, envelope, answer, claims.SUPERSEDED_REASON)
    assert _row(desk) == before and before["status"] == "waiting"


@pytest.mark.parametrize("route", ROUTES)
def test_a_write_that_started_and_was_never_answered_stays_pending(desk, monkeypatch, route):
    envelope = _lost(desk, monkeypatch, route)
    _age(desk, envelope)
    for _ in range(2):
        _pending(_check(desk, route, envelope))
    assert _claim(desk, envelope)["state"] == claims.UNCERTAIN


def test_a_write_that_landed_completes_its_receipt_and_is_never_sealed(desk, monkeypatch):
    envelope = _envelope(desk, "notes", {"body": NOTE}, _key("landed"))
    _failing(monkeypatch, "support_tickets", "update_one", lambda *a: True, after=True)
    assert _send(desk, "notes", envelope).status_code == 503
    _age(desk, envelope)
    assert _check(desk, "notes", envelope).json()["state"] == "completed"
    assert _claim(desk, envelope)["state"] == claims.UNCERTAIN and _value(desk, "notes") == [{"body": NOTE}]


def test_a_proof_on_the_ticket_is_read_before_anything_is_sealed(desk, monkeypatch):
    """The claim alone would read as refused; the ticket says it landed."""
    envelope = _left_open(desk, monkeypatch)
    receipt, claim = _receipt(desk, envelope), _claim(desk, envelope)
    desk.db.support_tickets.update_one({"_id": desk.oid}, {"$set": {f"{claims.PROOF_FIELD}.{receipt['_id']}": {
        "id": f"st_{desk.oid}", "ok": True, "audit_action_id": claim["action_id"]}}})
    assert _check(desk, "status", envelope).json()["state"] == "completed"
    assert _claim(desk, envelope) == claim


@pytest.mark.parametrize("status", [401, 403])
def test_a_person_who_lost_access_gets_that_answer_and_the_receipt_is_left_for_a_check(desk, monkeypatch, status):
    envelope = _envelope(desk, "status", {"status": "waiting"}, _key("access"))

    async def lost(*args, **kwargs):
        raise HTTPException(status, "synthetic: access ended")

    with monkeypatch.context() as ended:
        ended.setattr(claims, "run", lost)
        refused = _send(desk, "status", envelope)
    assert refused.status_code == status and _receipt(desk, envelope)["state"] == "pending", refused.text
    assert _claim(desk, envelope) is None
    _age(desk, envelope)
    _closed(desk, envelope, _check(desk, "status", envelope), claims.UNRECORDED_REASON)


def test_another_administrators_check_finds_no_receipt_and_closes_nothing(desk, monkeypatch):
    envelope = _left_open(desk, monkeypatch)
    _, _, other = _super_admin(desk.db)
    receipt, claim = _receipt(desk, envelope), _claim(desk, envelope)
    answer = desk.client.get(f"{COMMAND}status/{envelope['request_id']}", headers=other)
    assert answer.status_code == 404, answer.text
    assert (_receipt(desk, envelope), _claim(desk, envelope)) == (receipt, claim)


def test_a_direct_request_is_never_sealed_and_its_key_still_works(desk, monkeypatch):
    key = _key("direct")
    with monkeypatch.context() as broken:
        _failing(broken, claims.COLLECTION, "update_one", lambda q, u, *a: "plan" in (u.get("$set") or {}))
        assert _post(desk, "status", key, {"status": "waiting"}).status_code == 409
    assert _claims(desk)[0]["state"] == claims.OPEN
    assert _post(desk, "status", key, {"status": "waiting"}).status_code == 200


# ---------------------------------------------------------------------------
# The rule's edges

def test_a_failed_read_before_any_guarded_write_is_a_refusal_and_sends_nothing():
    """Facility and user commands use the same guard, and their receipt stays pending: no word of trying again."""
    sent = []

    class Raw:
        async def find_one(self, *args):
            raise AutoReconnect("synthetic: no answer from the server")

        async def update_one(self, *args):
            sent.append(args)

    async def run():
        token = commands._guard.set({"collection": "barns", "row": {"_id": 1}, "proof_key": "k", "proof": {}})
        try:
            await commands.GuardedCollection(Raw(), "barns").update_one({"_id": 1}, {"$set": {"name": "x"}})
        finally:
            commands._guard.reset(token)

    with pytest.raises(HTTPException) as refused:
        asyncio.run(run())
    assert (refused.value.status_code, refused.value.detail) == (
        503, "The current record could not be read, so nothing was changed.")
    assert sent == []


def test_both_lists_of_reasons_are_the_same_and_each_has_its_message():
    assert editor_commands._NOT_APPLIED_REASONS == {
        claims.NOT_APPLIED_REASON: AGAIN, claims.REFUSED_REASON: REVIEW,
        claims.UNRECORDED_REASON: REVIEW, claims.SUPERSEDED_REASON: REVIEW}
    assert claims.NOT_APPLIED_REASONS == set(editor_commands._NOT_APPLIED_REASONS)


def test_no_support_handler_answers_that_nothing_needed_to_change(desk):
    """Such an answer is a success, so an aliased handler that gives it needs its own claim state: released open,
    its claim would look refused and a seal would take it. The support and facility handlers answer no such thing.
    The user suspend and reactivate (G6) do, on an account already in that state: their alias's claim ends in
    NO_CHANGE, and a seal leaves it so."""
    from core.db import db as app_db
    from routes.admin_portal import facilities, support, users
    handlers = {"admin_support_editor": support, "admin_facility_editor": facilities,
                "admin_facility_status_editor": facilities, "admin_user_action_editor": users}
    assert {adapter for adapter, _ in commands.ALIAS_MAP} == set(handlers)
    for module in (support, facilities):
        source = inspect.getsource(module)
        assert "NoEffect" not in source and "_noop" not in source, module.__name__
    adapter = "admin_user_action_editor"
    for action, status in (("suspend", "suspended"), ("reactivate", "active")):
        target = f"g4b-account-{action}-{desk.tag}"
        desk.db.users.insert_one({"id": target, "role": "horse_owner", "role_status": "active",
                                  "account_status": status, "email": f"{target}@example.test"})
        base = desk.client.get(f"/api/editor-sources/{adapter}", headers=desk.headers, params={"subject_id": target})
        envelope = {"request_id": f"g4b-{action}", "base_version": base.json()["source_version"], "data": {},
                    "context": {"subject_id": target, "source_version": "everyday-editor:v1", "record_id": action}}
        r = desk.client.post(f"/api/editor-commands/{adapter}/{action}", headers=desk.headers, json=envelope)
        assert r.status_code == 200 and r.json()["state"] == "completed", r.text
        claim = desk.db[claims.COLLECTION].find_one({"resource_id": target})
        assert claim["state"] == claims.NO_CHANGE, (action, claim["state"])
        desk.client.portal.call(claims.seal_unapplied, app_db[claims.COLLECTION], claim)
        assert desk.db[claims.COLLECTION].find_one({"_id": claim["_id"]})["state"] == claims.NO_CHANGE, action


def test_closing_needs_the_strict_observer():
    async def callback(*args):
        return None
    with pytest.raises(ValueError, match="strict no-effect observer"):
        editor_commands.register_editor_command(
            APIRouter(), db=None, get_current_user=callback, adapter="a", action="b", model=dict, authorize=callback,
            execute=callback, reconcile=callback, close_not_applied=callback)
