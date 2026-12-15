"""G2: the billing webhook-event note under the durable action runner, on a real MongoDB.

The note is the runner's first consuming route. Most cases send requests to the
assembled application. The overlapping ones run two requests on its own event loop
and hold one of them at an exact store call, so the order of the writes is the one
each case names, not one that timing happened to give.
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from bson import ObjectId
from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorCollection
from pymongo.errors import AutoReconnect

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT / "backend", Path(__file__).resolve().parent):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from core import admin_action_claims as claims  # noqa: E402
from core import audit  # noqa: E402
from test_admin_action_claims_d07_p01e2 import direct_request  # noqa: E402
from test_admin_audit_p01e2 import _super_admin  # noqa: E402

ACTION = "admin.billing.webhook_event_note"
ORDER_FIELD = "order_admin_billing_webhook_event_note"
USER = {"id": "operator-g2", "platform_role": "super_admin", "role": "admin"}


@pytest.fixture
def actor(client, isolated_app_database):
    uid, barn, headers = _super_admin(isolated_app_database)
    return SimpleNamespace(db=isolated_app_database, client=client, uid=uid, barn=barn, headers=headers)


def _event(db, **over):
    oid, tag = ObjectId(), uuid.uuid4().hex[:12]
    db.billing_events.insert_one({"_id": oid, "id": f"evt_g2_{tag}", "stripe_event_id": f"evt_g2_{tag}",
                                  "event_type": "invoice.paid", "processing_status": "processed", **over})
    return oid, f"/api/admin/billing/webhook-events/ae_{oid}/note"


def _key(name):
    return f"g2-{name}-{uuid.uuid4().hex[:12]}"


def _post(actor, url, key, note):
    return actor.client.post(url, headers={**actor.headers, **({claims.HEADER: key} if key else {})}, json={"note": note})


def _row(actor, oid):
    return actor.db.billing_events.find_one({"_id": oid})


def _texts(actor, oid):
    return [n["note"] for n in _row(actor, oid).get("operator_notes") or []]


def _proofs(actor, oid):
    return [k for k in (_row(actor, oid).get(claims.PROOF_FIELD) or {}) if not k.startswith("order_")]


def _claim(actor, action_id):
    return actor.db[claims.COLLECTION].find_one({"action_id": action_id})


def _audit(actor, action_id, phase=None):
    query = {"metadata.action_id": action_id, **({"metadata.phase": phase} if phase else {})}
    return list(actor.db.audit_log.find(query))


# ---------------------------------------------------------------------------
# One note, its evidence, and what is refused

def test_a_note_without_a_key_is_refused_before_anything_is_written(actor):
    oid, url = _event(actor.db)
    before = _row(actor, oid)
    r = _post(actor, url, None, "no key")
    assert r.status_code == 428 and r.json()["detail"]["code"] == "admin_action_key_required", r.text
    assert _row(actor, oid) == before
    assert actor.db[claims.COLLECTION].count_documents({}) == 0
    assert actor.db.audit_log.count_documents({"action": {"$regex": "^" + ACTION.replace(".", r"\.")}}) == 0


def test_a_note_is_saved_once_under_its_key_and_its_text_stays_out_of_the_audit_trail(actor):
    oid, url = _event(actor.db)
    key = _key("once")
    first = _post(actor, url, key, "G2-PRIVATE-NOTE")
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["operator_note"] == "G2-PRIVATE-NOTE" and body["audit_outcome_recorded"] is True
    again = _post(actor, url, key, "G2-PRIVATE-NOTE")
    assert again.status_code == 200 and again.json()["replayed"] is True
    assert again.json()["operator_note_at"] == body["operator_note_at"]
    changed = _post(actor, url, key, "something else")
    assert changed.status_code == 409 and changed.json()["detail"]["code"] == "admin_action_mismatch"
    row = _row(actor, oid)
    assert (row["operator_note"], row["operator_note_at"], row["operator_note_by"]) == (
        "G2-PRIVATE-NOTE", body["operator_note_at"], actor.uid)
    assert row["operator_notes"] == [{"note": "G2-PRIVATE-NOTE", "at": body["operator_note_at"], "by": actor.uid,
                                      "action_id": body["audit_action_id"]}]
    assert len(_proofs(actor, oid)) == 1
    [intent] = _audit(actor, body["audit_action_id"], "intent")
    [outcome] = _audit(actor, body["audit_action_id"], "outcome")
    assert intent["metadata"]["note_length"] == len("G2-PRIVATE-NOTE") and intent["metadata"]["replaces_note"] is False
    assert outcome["outcome"] == "success"
    assert "G2-PRIVATE-NOTE" not in str(list(actor.db.audit_log.find({})))
    assert "G2-PRIVATE-NOTE" not in str(list(actor.db[claims.COLLECTION].find({})))


def test_a_second_note_replaces_the_first_on_the_screen_and_both_are_kept_on_the_event(actor):
    oid, url = _event(actor.db)
    assert _post(actor, url, _key("one"), "first").status_code == 200
    second = _post(actor, url, _key("two"), "second")
    assert second.status_code == 200, second.text
    assert _row(actor, oid)["operator_note"] == "second" and _texts(actor, oid) == ["first", "second"]
    [intent] = _audit(actor, second.json()["audit_action_id"], "intent")
    assert intent["metadata"]["replaces_note"] is True


def test_a_note_is_refused_while_the_audit_store_is_down_and_its_key_works_afterwards(actor, monkeypatch):
    oid, url = _event(actor.db)
    before, key = _row(actor, oid), _key("outage")

    class Refusing:
        async def insert_one(self, doc):
            raise RuntimeError("synthetic: audit store down")

    with monkeypatch.context() as down:
        down.setattr(audit, "db", SimpleNamespace(audit_log=Refusing()))
        r = _post(actor, url, key, "during")
    assert r.status_code == 503 and r.json()["detail"]["code"] == "audit_unavailable", r.text
    assert _row(actor, oid) == before
    assert _post(actor, url, key, "during").status_code == 200 and _texts(actor, oid) == ["during"]


# ---------------------------------------------------------------------------
# Two keys on one event: the later action stays, whenever the earlier one arrives

class _Hold:
    """Stops the first matching store call until it is let go."""

    def __init__(self, collection, method, match):
        self.collection, self.method, self.match = collection, method, match
        self.entered, self.go, self.used = asyncio.Event(), asyncio.Event(), False


def _install(monkeypatch, holds):
    for method in {h.method for h in holds}:
        original = getattr(AsyncIOMotorCollection, method)

        async def patched(self, *args, _original=original, _method=method, **kwargs):
            for hold in holds:
                if not hold.used and (hold.collection, hold.method) == (self.name, _method) and hold.match(*args):
                    hold.used = True
                    hold.entered.set()
                    await asyncio.wait_for(hold.go.wait(), 30)
            return await _original(self, *args, **kwargs)

        monkeypatch.setattr(AsyncIOMotorCollection, method, patched)


def _writes(note):
    return _Hold("billing_events", "update_one",
                 lambda query, update, *rest: (update.get("$set") or {}).get("operator_note") == note)


def _intends():
    return _Hold("audit_log", "insert_one", lambda doc, *rest: doc.get("action") == ACTION + ".intent")


async def _entered(hold, task):
    """Wait until ``task`` is held; a request that answers first fails here with its answer."""
    waiter = asyncio.ensure_future(hold.entered.wait())
    done, _ = await asyncio.wait({waiter, task}, timeout=30, return_when=asyncio.FIRST_COMPLETED)
    if waiter not in done:
        waiter.cancel()
        raise AssertionError(f"not held: {task.result().text if task in done else 'timed out'}")


def _overlap(actor, scenario):
    async def run():
        transport = httpx.ASGITransport(app=actor.client.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as api:
            def send(url, key, note):
                return asyncio.ensure_future(
                    api.post(url, headers={**actor.headers, claims.HEADER: key}, json={"note": note}))
            return await scenario(send)
    return actor.client.portal.call(run)


@pytest.mark.parametrize("held_at", ["write_lease_live", "write_lease_expired", "before_its_effect_is_marked"])
def test_an_older_note_that_arrives_after_a_newer_one_landed_is_not_applied(actor, monkeypatch, held_at):
    oid, url = _event(actor.db)
    old_key, new_key = _key("old"), _key("new")

    async def scenario(send):
        hold = _intends() if held_at == "before_its_effect_is_marked" else _writes("older")
        _install(monkeypatch, [hold])
        older = send(url, old_key, "older")
        await _entered(hold, older)
        [claim] = actor.db[claims.COLLECTION].find({})
        assert bool(claim["effect_started_at"]) is (held_at != "before_its_effect_is_marked")
        if held_at == "write_lease_expired":
            actor.db[claims.COLLECTION].update_one({"_id": claim["_id"]}, {"$set": {"lease_until": "2000-01-01T00:00:00.000000+00:00"}})
        newer = await send(url, new_key, "newer")
        seen = actor.db[claims.COLLECTION].find_one({"_id": claim["_id"]})
        hold.go.set()
        return claim, seen, newer, await older

    claim, seen, newer, older = _overlap(actor, scenario)
    assert newer.status_code == 200, newer.text
    # the newer action settles siblings only when the older lease has ended: the other two ways never see it
    assert seen["state"] == (claims.UNCERTAIN if held_at == "write_lease_expired" else claims.RUNNING)
    assert older.status_code == 409, older.text
    detail = older.json()["detail"]
    assert detail["code"] == "admin_action_not_applied", older.text
    assert detail["message"] == ("Not applied. A later action on this record was saved first. Review the current "
                                 "record; to apply this one, send a new key.")
    assert _row(actor, oid)["operator_note"] == "newer" and _texts(actor, oid) == ["newer"]
    closed = _claim(actor, claim["action_id"])
    assert (closed["state"], closed["unresolved"], closed["lease"]) == (claims.SUPERSEDED, None, None)
    assert [r["outcome"] for r in _audit(actor, claim["action_id"], "outcome")] == ["refused"]
    # the same key keeps its answer; a new key applies
    repeat = _post(actor, url, old_key, "older")
    assert repeat.status_code == 409 and repeat.json()["detail"]["code"] == "admin_action_not_applied"
    assert _texts(actor, oid) == ["newer"]
    assert _post(actor, url, _key("again"), "older").status_code == 200 and _texts(actor, oid) == ["newer", "older"]


def test_a_first_write_that_arrives_after_its_own_retry_landed_adds_no_second_note(actor, monkeypatch):
    """One key. While the first request holds the action a retry is told to wait; once its hold has
    ended the retry applies the note, and the first write, arriving last, matches nothing."""
    oid, url = _event(actor.db)
    key = _key("same")

    async def scenario(send):
        hold = _writes("once")
        _install(monkeypatch, [hold])
        first = send(url, key, "once")
        await _entered(hold, first)
        early = await send(url, key, "once")
        [claim] = actor.db[claims.COLLECTION].find({})
        actor.db[claims.COLLECTION].update_one({"_id": claim["_id"]}, {"$set": {"lease_until": "2000-01-01T00:00:00.000000+00:00"}})
        retry = await send(url, key, "once")
        hold.go.set()
        return early, retry, await first

    early, retry, first = _overlap(actor, scenario)
    assert early.status_code == 409 and early.json()["detail"]["code"] == "admin_action_in_progress", early.text
    assert retry.status_code == 200 and first.status_code == 200, (retry.text, first.text)
    assert retry.json()["audit_action_id"] == first.json()["audit_action_id"]
    assert _texts(actor, oid) == ["once"] and len(_proofs(actor, oid)) == 1
    assert _claim(actor, first.json()["audit_action_id"])["state"] == claims.COMPLETED


def test_an_older_note_that_lands_while_the_newer_is_only_admitted_is_kept_once_and_the_newer_stays(actor, monkeypatch):
    oid, url = _event(actor.db)

    async def scenario(send):
        first, second = _writes("older"), _writes("newer")
        _install(monkeypatch, [first, second])
        older = send(url, _key("old"), "older")
        await _entered(first, older)
        newer = send(url, _key("new"), "newer")
        await _entered(second, newer)  # admitted and marked, not landed: it cancels nothing
        first.go.set()
        older = await older
        shown = _row(actor, oid)["operator_note"]
        second.go.set()
        return older, shown, await newer

    older, shown, newer = _overlap(actor, scenario)
    assert older.status_code == 200, older.text
    assert shown == "older" and newer.status_code == 200, newer.text
    assert _row(actor, oid)["operator_note"] == "newer" and _texts(actor, oid) == ["older", "newer"]
    assert len(_proofs(actor, oid)) == 2


def test_an_older_note_whose_request_was_lost_is_closed_by_the_next_action_on_the_event(actor, monkeypatch):
    """The older write never reached the server and the newer one landed over it. The next
    action on the event reads the older claim, sees it can never land, and is not held by it."""
    oid, url = _event(actor.db)
    original, state = AsyncIOMotorCollection.update_one, {"armed": True}

    async def lose(self, *args, **kwargs):
        if state["armed"] and self.name == "billing_events":
            state["armed"] = False
            raise AutoReconnect("synthetic: the request never reached the server")
        return await original(self, *args, **kwargs)

    monkeypatch.setattr(AsyncIOMotorCollection, "update_one", lose)
    lost = _post(actor, url, _key("lost"), "lost")
    assert lost.status_code == 503, lost.text
    aid = lost.json()["detail"]["action_id"]
    assert _post(actor, url, _key("next"), "next").status_code == 200
    assert _claim(actor, aid)["state"] == claims.UNCERTAIN  # read before the newer one landed
    assert _post(actor, url, _key("third"), "third").status_code == 200
    closed = _claim(actor, aid)
    assert (closed["state"], closed["unresolved"]) == (claims.SUPERSEDED, None)
    assert _texts(actor, oid) == ["next", "third"]
    # its last word in the audit trail is that it was not applied, not that nobody knows
    assert [r["outcome"] for r in _audit(actor, aid, "outcome")] == ["uncertain"]
    assert [r["outcome"] for r in _audit(actor, aid, "resolution")] == ["refused"]


def test_a_new_note_by_another_operator_first_settles_the_landed_one_in_its_own_operators_name(actor, monkeypatch):
    oid, url = _event(actor.db)
    _lose_the_notes_answer(actor, monkeypatch, url, _key("first"), "first")
    [lost] = actor.db[claims.COLLECTION].find({})
    uid, barn, headers = _super_admin(actor.db)
    second = _post(SimpleNamespace(client=actor.client, headers=headers), url, _key("second"), "second")
    assert second.status_code == 200, second.text
    settled = _claim(actor, lost["action_id"])
    assert (settled["state"], settled["outcome"], settled["unresolved"]) == (claims.COMPLETED, "success", None)
    [row] = _audit(actor, lost["action_id"], "resolution")
    assert row["outcome"] == "success"
    assert (row["metadata"]["initiated_by"], row["metadata"]["resolved_by"]) == (actor.uid, uid)
    notes = _row(actor, oid)["operator_notes"]
    assert [(n["note"], n["by"]) for n in notes] == [("first", actor.uid), ("second", uid)]


def test_a_lost_outcome_row_is_written_as_a_resolution_when_the_note_is_sent_again(actor, monkeypatch):
    oid, url = _event(actor.db)
    key, store = _key("outcome"), audit.db.audit_log

    class LosesOutcomes:
        async def insert_one(self, doc):
            if doc.get("metadata", {}).get("phase") == "outcome":
                raise RuntimeError("synthetic: outcome row lost")
            return await store.insert_one(doc)

    with monkeypatch.context() as down:
        down.setattr(audit, "db", SimpleNamespace(audit_log=LosesOutcomes()))
        first = _post(actor, url, key, "kept")
    assert first.status_code == 200 and first.json()["audit_outcome_recorded"] is False, first.text
    aid = first.json()["audit_action_id"]
    assert not _audit(actor, aid, "outcome")
    for _ in range(2):
        again = _post(actor, url, key, "kept")
        assert again.status_code == 200 and again.json()["replayed"] is True
        assert again.json()["audit_outcome_recorded"] is True
    assert [r["outcome"] for r in _audit(actor, aid, "resolution")] == ["success"]
    assert _texts(actor, oid) == ["kept"]


@pytest.mark.requires_mongo
@pytest.mark.parametrize("stored,lands", [
    ("no_container", True), ("no_order", True), ("another_group", True),
    ("earlier", True), ("equal", False), ("later", False)])
def test_the_order_clause_on_a_real_database(_require_mongo, stored, lands):
    """The write itself, with no read before it: what MongoDB makes of ``$not``/``$gte`` when the
    proof container, the order or only this group's order is missing, and at the boundary."""
    from test_onboarding_recovery_commands import run_db
    at = "2026-12-15T12:00:00.000000+00:00"
    attempt = claims.Attempt({"_id": "claim-5", "action_id": "act-5", "created_at": at, "order_group": "g"},
                             "filter-key-0001", same_input=True)
    container = {"no_container": None, "no_order": {"admin_action:other": {"action_id": "x"}},
                 "another_group": {"order_h": "9999"}, "earlier": {"order_g": f"{at}|claim-4"},
                 "equal": {"order_g": attempt.order}, "later": {"order_g": f"{at}|claim-6"}}[stored]

    async def check(db):
        row = {"_id": "r1", "status": "start", **({claims.PROOF_FIELD: container} if container is not None else {})}
        await db.records.insert_one(dict(row))
        wrote = await db.records.update_one({"_id": "r1", **attempt.absent()}, attempt.stamp({"$set": {"status": "set"}}))
        after = await db.records.find_one({"_id": "r1"})
        assert claims.matched(wrote) is lands
        if not lands:
            assert after == row
            return
        assert after["status"] == "set" and after[claims.PROOF_FIELD]["order_g"] == attempt.order
        assert after[claims.PROOF_FIELD][attempt.proof_key]["action_id"] == "act-5"
        assert {k: after[claims.PROOF_FIELD][k] for k in container or {} if k != "order_g"} == {
            k: v for k, v in (container or {}).items() if k != "order_g"}
        # a second send of the same write matches nothing
        again = await db.records.update_one({"_id": "r1", **attempt.absent()}, attempt.stamp({"$set": {"status": "twice"}}))
        assert claims.matched(again) is False and await db.records.find_one({"_id": "r1"}) == after

    run_db(check)


def _state_callbacks(db, value, hold=None):
    async def prepare():
        return {"intent": {}}

    async def effect(attempt):
        if hold is not None:
            hold["entered"].set()
            await asyncio.wait_for(hold["go"].wait(), 30)
        return claims.matched(await db.records.update_one(
            {"_id": "r1", **attempt.absent()}, attempt.stamp({"$set": {"status": value}})))

    async def complete(attempt):
        return {"ok": True}

    async def landed(attempt):
        return await claims.landed_on(db.records, {"_id": "r1"}, attempt)

    return dict(prepare=prepare, effect=effect, complete=complete, receipt=complete, landed=landed)


@pytest.mark.requires_mongo
@pytest.mark.parametrize("shared", [True, False], ids=["one_shared_group", "each_its_own_group"])
def test_two_actions_that_write_the_same_field_are_ordered_only_in_one_shared_group(_require_mongo, monkeypatch, shared):
    """Disable and reenable are two actions on one field. They never settle each other (the
    sibling read is by action), so only a shared group keeps the older from replacing the newer."""
    from test_onboarding_recovery_commands import run_db

    async def check(db):
        monkeypatch.setattr(audit, "db", db)
        await db.records.insert_one({"_id": "r1", "status": "start"})
        hold = {"entered": asyncio.Event(), "go": asyncio.Event()}

        def act(action, value, held=None):
            return claims.run(db, request=direct_request(_key(value)), user=USER, action=action,
                              resource_type="record", resource_id="r1", payload={"v": value},
                              order_group="record_status" if shared else None, **_state_callbacks(db, value, held))

        older = asyncio.ensure_future(act("test.record.disable", "disabled", hold))
        await asyncio.wait_for(hold["entered"].wait(), 30)
        assert (await act("test.record.reenable", "active"))["ok"] is True
        hold["go"].set()
        if shared:
            with pytest.raises(HTTPException) as refused:
                await older
            assert refused.value.status_code == 409 and refused.value.detail["code"] == "admin_action_not_applied"
        else:
            assert (await older)["ok"] is True
        row = await db.records.find_one({"_id": "r1"})
        assert row["status"] == ("active" if shared else "disabled")
        assert ("order_record_status" in row[claims.PROOF_FIELD]) is shared

    run_db(check)


# ---------------------------------------------------------------------------
# The completion must be confirmed, on the first answer and when a retry settles

def _lose_completion(monkeypatch, mode):
    """One fault on the write that stores a claim completed.

    ``answer_lost``: it applied and its answer was lost. ``not_applied``: it never reached
    the server. ``unreadable``: it applied, its answer was lost, and so was the read back."""
    update, find = AsyncIOMotorCollection.update_one, AsyncIOMotorCollection.find_one
    state = {"armed": True, "blind": False}

    async def update_one(self, query, change, *args, **kwargs):
        if state["armed"] and self.name == claims.COLLECTION and (change.get("$set") or {}).get("state") == claims.COMPLETED:
            state["armed"] = False
            if mode != "not_applied":
                await update(self, query, change, *args, **kwargs)
            state["blind"] = mode == "unreadable"
            raise AutoReconnect("synthetic: completion not confirmed")
        return await update(self, query, change, *args, **kwargs)

    async def find_one(self, *args, **kwargs):
        if state["blind"] and self.name == claims.COLLECTION:
            state["blind"] = False
            raise AutoReconnect("synthetic: read back failed")
        return await find(self, *args, **kwargs)

    monkeypatch.setattr(AsyncIOMotorCollection, "update_one", update_one)
    monkeypatch.setattr(AsyncIOMotorCollection, "find_one", find_one)
    return state


def _lose_the_notes_answer(actor, monkeypatch, url, key, note):
    """The note lands and its answer is lost, so the next request under the key settles it."""
    original, state = AsyncIOMotorCollection.update_one, {"armed": True}

    async def lose(self, *args, **kwargs):
        result = await original(self, *args, **kwargs)
        if state["armed"] and self.name == "billing_events":
            state["armed"] = False
            raise AutoReconnect("synthetic: the note's answer was lost")
        return result

    with monkeypatch.context() as once:
        once.setattr(AsyncIOMotorCollection, "update_one", lose)
        r = _post(actor, url, key, note)
    assert r.status_code == 503 and r.json()["detail"]["audit_outcome"] == "uncertain", r.text


@pytest.mark.parametrize("caller", ["first_answer", "settling_retry"])
@pytest.mark.parametrize("mode", ["answer_lost", "not_applied", "unreadable"])
def test_success_is_answered_only_when_the_completion_is_confirmed(actor, monkeypatch, mode, caller):
    oid, url = _event(actor.db)
    key = _key(mode)
    if caller == "settling_retry":
        _lose_the_notes_answer(actor, monkeypatch, url, key, "kept once")
    state = _lose_completion(monkeypatch, mode)
    r = _post(actor, url, key, "kept once")
    assert state["armed"] is False, "the completion write was not reached"
    [claim] = actor.db[claims.COLLECTION].find({})
    if mode == "answer_lost":
        assert r.status_code == 200, r.text
        assert claim["state"] == claims.COMPLETED
    else:
        assert r.status_code == 503, r.text
        detail = r.json()["detail"]
        assert detail["code"] == "admin_action_uncertain", r.text
        # the outcome row was stored: the answer says so, and never calls it uncertain
        assert (detail["audit_outcome"], detail["audit_outcome_recorded"]) == ("success", True)
        assert detail["action_id"] == claim["action_id"] and detail["idempotency_key"] == key
        if mode == "not_applied":  # released at once, so the retry below is not told it is in progress
            assert (claim["state"], claim["lease"]) == (claims.UNCERTAIN, None)
    retry = _post(actor, url, key, "kept once")
    assert retry.status_code == 200, retry.text
    assert retry.json()["audit_action_id"] == claim["action_id"]
    assert retry.json().get("reconciled" if mode == "not_applied" else "replayed") is True
    assert _claim(actor, claim["action_id"])["state"] == claims.COMPLETED
    assert _texts(actor, oid) == ["kept once"] and len(_proofs(actor, oid)) == 1
    assert len(_audit(actor, claim["action_id"], "intent")) == 1


# ---------------------------------------------------------------------------
# What the billing reads return after a note, and the index the runner reads by

def test_the_two_whole_row_billing_reads_return_the_note_and_never_the_action_proofs(actor):
    from routes.admin_billing import RETRY_STATUSES
    sub = f"sub_g2_{uuid.uuid4().hex[:10]}"
    actor.db.subscriptions.insert_one({"id": sub, "stripe_subscription_id": sub, "owner_user_id": actor.uid,
                                       "barn_id": actor.barn, "status": "active", "tier_code": "starter_barn"})
    oid, url = _event(actor.db, subscription_id=sub, processing_status=RETRY_STATUSES[0],
                      created_at="2026-01-01T00:00:00+00:00", updated_at="2026-01-01T00:00:00+00:00")
    assert _post(actor, url, _key("read"), "seen by both").status_code == 200
    assert set(_row(actor, oid)[claims.PROOF_FIELD]) == {*_proofs(actor, oid), ORDER_FIELD}
    stuck = actor.client.get("/api/admin/billing/stuck-events", headers=actor.headers)
    detail = actor.client.get(f"/api/admin/billing/subscriptions/{sub}", headers=actor.headers)
    assert stuck.status_code == 200 and detail.status_code == 200, (stuck.text[:200], detail.text[:200])
    for name, rows in (("stuck", stuck.json()["items"]), ("detail", detail.json()["billing_events"])):
        [event] = rows
        assert event["operator_note"] == "seen by both", name
        assert claims.PROOF_FIELD not in event, name


def test_the_unsettled_claims_read_uses_its_partial_index(actor):
    """What matters is the plan, so the filter's own text is not pinned: an index the planner
    cannot use would still be listed."""
    assert "partialFilterExpression" in actor.db[claims.COLLECTION].index_information()["unresolved_partial"]
    plan = actor.db.command("explain", {"find": claims.COLLECTION, "filter": {
        "unresolved": f"{ACTION}|billing_event|ae_x", "state": {"$in": [claims.UNCERTAIN, claims.RUNNING]}}},
        verbosity="queryPlanner")
    assert "unresolved_partial" in str(plan["queryPlanner"]["winningPlan"])
