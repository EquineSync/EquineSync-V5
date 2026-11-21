"""P01-E2 second rework (Codex R-487-D01 … D07): the acceptance matrix.

Each case reproduces one of Codex's delta findings through the real
application on the local database (D04 drives core.admin_action_claims.run
directly with genuinely overlapping tasks) and asserts the repaired contract:
current authority on every path and read-only replays (D01), completion from
the original plan and actor (D02), fenced writes against late delivery (D03),
one plan and one effect under competing owners (D04), complete sibling
discovery (D05), held re-derivations and a generation-bounded reset (D06),
and an alias released after a refused intent (D07).
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from bson import ObjectId
from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT / "backend", Path(__file__).resolve().parent):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from core import admin_action_claims as claims  # noqa: E402
from core import audit  # noqa: E402
from idempotency_test_support import auto_keyed  # noqa: E402
from audit_test_support import FakeAuditColl  # noqa: E402
from test_admin_action_claims_p01e2 import _fault, _hdr, _ledger, _provider, _rows, _ticket  # noqa: E402
from test_admin_audit_p01e2 import _Flaky, _super_admin  # noqa: E402


@pytest.fixture
def actor(client, isolated_app_database):
    uid, barn, headers = _super_admin(isolated_app_database)
    # P01-E2 (R-487-D08): every mutating call names one operation; `raw` sends exactly what a test gives it
    return SimpleNamespace(db=isolated_app_database, client=auto_keyed(client), raw=client, uid=uid, barn=barn,
                           headers=headers)


def _customer(db, **over):
    uid = uuid.uuid4().hex
    db.users.insert_one({"id": uid, "email": f"c-{uid[:8]}@example.com", "role": "horse_owner",
                         "role_status": "active", "account_status": "active", "full_name": "Customer", **over})
    return uid


def _iso(offset_seconds=0):
    return datetime.fromtimestamp(datetime.now(timezone.utc).timestamp() + offset_seconds, timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# D01: authority on every path; a completed replay writes nothing

def test_d01_a_replay_by_a_demoted_operator_is_refused_like_a_fresh_request(actor):
    db = actor.db
    cust = _customer(db)
    key = "d01a-" + uuid.uuid4().hex[:10]
    url = f"/api/admin/portal/users/{cust}/suspend"
    assert actor.client.post(url, headers=_hdr(actor, key)).status_code == 200
    db.users.update_one({"id": cust}, {"$set": {"account_status": "active", "suspended_at": None}})
    db.users.update_one({"id": actor.uid}, {"$set": {"platform_role": "support_admin"}})
    replay = actor.client.post(url, headers=_hdr(actor, key))
    assert replay.status_code == 403, replay.text
    fresh = actor.client.post(url, headers=_hdr(actor, "d01a-fresh-" + uuid.uuid4().hex[:8]))
    assert fresh.status_code == 403
    assert db.users.find_one({"id": cust})["account_status"] == "active"


def test_d01_a_completed_suspend_replay_never_revokes_sessions_issued_after_a_reactivation(actor):
    db = actor.db
    cust = _customer(db)
    db.refresh_tokens.insert_one({"id": "old", "user_id": cust, "token_hash": uuid.uuid4().hex, "revoked_at": None, "created_at": _iso(-60)})
    key = "d01b-" + uuid.uuid4().hex[:10]
    url = f"/api/admin/portal/users/{cust}/suspend"
    assert actor.client.post(url, headers=_hdr(actor, key)).status_code == 200
    assert db.refresh_tokens.find_one({"id": "old"})["revoked_at"]  # the suspension revoked what existed
    db.users.update_one({"id": cust}, {"$set": {"account_status": "active", "suspended_at": None}})
    db.refresh_tokens.insert_one({"id": "new", "user_id": cust, "token_hash": uuid.uuid4().hex, "revoked_at": None, "created_at": _iso(1)})
    replay = actor.client.post(url, headers=_hdr(actor, key))
    assert replay.status_code == 200 and replay.json()["replayed"] is True
    assert db.refresh_tokens.find_one({"id": "new"})["revoked_at"] is None
    assert db.users.find_one({"id": cust})["account_status"] == "active"


def test_d01_a_completed_kyc_review_replay_does_not_move_the_pointer_back(actor):
    db = actor.db
    vet = _customer(db, role="veterinarian", stripe_connect_account_id="acct_d01c", stripe_connect_status="pending")
    url = f"/api/admin/billing/kyc/accounts/individual/{vet}/review"
    key_a = "d01c-a-" + uuid.uuid4().hex[:8]
    a = actor.client.post(url, headers=_hdr(actor, key_a), json={"outcome": "cleared", "note": "review A"})
    b = actor.client.post(url, headers=actor.headers, json={"outcome": "cleared", "note": "review B"})
    assert a.status_code == 200 and b.status_code == 200, (a.text, b.text)
    pointer = lambda: db.users.find_one({"id": vet})["payout_eligibility"]["last_admin_action_id"]  # noqa: E731
    assert pointer() == b.json()["action"]["id"]
    replay = actor.client.post(url, headers=_hdr(actor, key_a), json={"outcome": "cleared", "note": "review A"})
    assert replay.status_code == 200 and replay.json()["replayed"] is True
    assert pointer() == b.json()["action"]["id"]
    ids = [a.json()["review"]["id"], b.json()["review"]["id"]]
    assert len(set(ids)) == 2 and db.provider_kyc_reviews.count_documents({"id": {"$in": ids}}) == 2


# ---------------------------------------------------------------------------
# D02: an earlier action is completed from its own plan and its own actor

def test_d02_a_later_request_settles_an_earlier_assignment_with_the_earlier_inputs_and_actor(actor, client, isolated_app_database, monkeypatch):
    db = actor.db
    vet, url = _provider(db)
    _fault(monkeypatch, "users", mode="after")
    first = actor.client.put(url, headers=actor.headers, json={"tier": "pro", "reason": "first operator"})
    assert first.status_code == 503
    aid = first.json()["detail"]["action_id"]

    second_uid, _, second_headers = _super_admin(isolated_app_database)
    second = auto_keyed(client).put(url, headers=second_headers, json={"tier": "standard", "reason": "second operator"})
    assert second.status_code == 200, second.text
    ledger = {row["audit_action_id"]: row for row in _ledger(db, vet)}
    assert len(ledger) == 2
    a = ledger[aid]
    assert (a["previous_fee_tier"], a["new_fee_tier"], a["reason"], a["performed_by"]) == \
        ("standard", "pro", "first operator", actor.uid)
    b = ledger[second.json()["audit_action_id"]]
    assert (b["previous_fee_tier"], b["new_fee_tier"], b["reason"], b["performed_by"]) == \
        ("pro", "standard", "second operator", second_uid)
    resolution = _rows(db, "admin.billing.fee_tier.assign", action_id=aid, phase="resolution")
    assert len(resolution) == 1
    assert resolution[0]["metadata"]["initiated_by"] == actor.uid and resolution[0]["metadata"]["resolved_by"] == second_uid
    assert resolution[0]["metadata"]["new_fee_tier"] == "pro" and resolution[0]["metadata"]["reason"] == "first operator"


# ---------------------------------------------------------------------------
# D03: a write delivered late, after the action applied and after a newer action, matches nothing

def _families(actor):
    db = actor.db
    oid, _ = _ticket(db)
    barn = uuid.uuid4().hex
    db.barns.insert_one({"id": barn, "name": "Start", "status": "active"})
    vet, fee_url = _provider(db)
    ev = ObjectId()
    db.billing_events.insert_one({"_id": ev, "type": "invoice.paid"})
    support = f"/api/admin/portal/support/st_{oid}"
    return [
        ("support_tickets", "POST", support + "/status", {"status": "in_progress"}, {"status": "resolved"},
         lambda: db.support_tickets.find_one({"_id": oid})["status"]),
        ("support_tickets", "POST", support + "/assign", {"assignee_user_id": actor.uid}, {"assignee_user_id": None},
         lambda: db.support_tickets.find_one({"_id": oid}).get("assignee_user_id")),
        ("barns", "PATCH", f"/api/admin/portal/facilities/{barn}", {"name": "Delayed"}, {"name": "Newest"},
         lambda: db.barns.find_one({"id": barn})["name"]),
        ("users", "PUT", fee_url, {"tier": "pro", "reason": "d03"}, {"tier": "standard", "reason": "d03 later"},
         lambda: db.users.find_one({"id": vet})["provider_billing_tier"]),
        ("billing_events", "POST", f"/api/admin/billing/webhook-events/ae_{ev}/note", {"note": "delayed"},
         {"note": "newest"}, lambda: db.billing_events.find_one({"_id": ev})["operator_note"]),
    ]


@pytest.mark.parametrize("index", range(5))
def test_d03_a_delayed_set_write_matches_nothing_after_keyed_recovery_and_a_newer_action(actor, monkeypatch, index):
    collection, method, url, body_a, body_b, read = _families(actor)[index]
    send = {"POST": actor.client.post, "PUT": actor.client.put, "PATCH": actor.client.patch}[method]
    state = _fault(monkeypatch, collection, mode="before")
    key = "d03-" + uuid.uuid4().hex[:10]
    assert send(url, headers=_hdr(actor, key), json=body_a).status_code == 503
    retry = send(url, headers=_hdr(actor, key), json=body_a)
    assert retry.status_code == 200, retry.text
    later = send(url, headers=actor.headers, json=body_b)
    assert later.status_code == 200, later.text
    newest = read()
    (args, kwargs) = state["delayed"]
    assert actor.db[collection].update_one(*args, **kwargs).matched_count == 0
    assert read() == newest


# ---------------------------------------------------------------------------
# D04: genuinely overlapping owners on one claim (core runner, in-process store)

class _Records:
    """A domain collection with deterministic inserts and proof-fenced updates."""

    def __init__(self):
        self.rows = {}
        self.applied = 0

    async def insert_one(self, doc):
        if doc["_id"] in self.rows:
            raise DuplicateKeyError("duplicate")
        self.rows[doc["_id"]] = dict(doc)

    async def find_one(self, query, projection=None):
        for row in self.rows.values():
            if all(self._ok(row, k, v) for k, v in query.items()):
                return dict(row)
        return None

    async def update_one(self, query, update):
        for row in self.rows.values():
            if all(self._ok(row, k, v) for k, v in query.items()):
                for k, v in update.get("$set", {}).items():
                    if k.startswith(claims.PROOF_FIELD + "."):  # nested, as MongoDB stores a dotted $set
                        row.setdefault(claims.PROOF_FIELD, {})[k[len(claims.PROOF_FIELD) + 1:]] = v
                    else:
                        row[k] = v
                self.applied += 1
                return SimpleNamespace(matched_count=1)
        return SimpleNamespace(matched_count=0)

    @staticmethod
    def _ok(row, k, v):
        if isinstance(v, dict) and "$exists" in v:
            present = k.startswith(claims.PROOF_FIELD + ".") and k[len(claims.PROOF_FIELD) + 1:] in row.get(claims.PROOF_FIELD, {})
            return present == bool(v["$exists"])
        return row.get(k) == v


class _DB:
    def __init__(self):
        self.records = _Records()


USER = {"id": "operator-d04", "platform_role": "super_admin", "role": "admin"}
KEY = "d04-shared-key"


async def _reached(event, task, timeout=30.0):
    """Wait for ``event`` while ``task`` runs; fail fast and clean up if the task
    ends first (its exception surfaces) or neither happens before the deadline."""
    waiter = asyncio.ensure_future(event.wait())
    done, _ = await asyncio.wait({waiter, task}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
    if waiter in done:
        return
    waiter.cancel()
    try:
        await waiter  # the cancelled waiter is awaited on every failure path
    except asyncio.CancelledError:
        pass
    if task in done:
        task.result()  # re-raises the first owner's own failure
        raise AssertionError("the first owner finished before reaching its gate")
    task.cancel()
    try:
        await task
    except BaseException:
        pass
    raise AssertionError("the first owner did not reach its gate in time")


def _expire(db):
    store = claims._store(db)
    for row in store.rows.values():
        row["lease_until"] = "2000-01-01T00:00:00+00:00"


async def _run(db, *, prepare, effect, landed):
    claims.alias_key.set(KEY)

    async def complete(attempt):
        return {"rid": attempt.plan.get("rid")}

    return await claims.run(db, request=None, user=USER, action="test.d04", resource_type="record", resource_id="r1",
                            payload={"x": 1}, prepare=prepare, effect=effect, complete=complete, receipt=complete,
                            landed=landed)


def _insert_callbacks(db, name, effects, gate=None, entered=None):
    async def prepare():
        if gate is not None:
            entered.set()
            await gate.wait()
        return {"intent": {}, "rid": f"review-{name}"}

    async def effect(attempt):
        await claims.insert_once(db.records, {"_id": attempt.plan["rid"], "by": name})
        effects.append((name, attempt.plan["rid"]))
        return True

    async def landed(attempt):
        rid = attempt.plan.get("rid")
        return (await claims.exists(db.records, {"_id": rid})) if rid else False

    return prepare, effect, landed


def test_d04_an_owner_paused_in_preparation_is_fenced_after_a_takeover(monkeypatch):
    monkeypatch.setattr(audit, "db", SimpleNamespace(audit_log=FakeAuditColl()))

    async def scenario():
        db, effects = _DB(), []
        gate, entered = asyncio.Event(), asyncio.Event()
        names = ("prepare", "effect", "landed")
        a = asyncio.create_task(_run(db, **dict(zip(names, _insert_callbacks(db, "A", effects, gate, entered)))))
        await _reached(entered, a)
        _expire(db)
        b = await _run(db, **dict(zip(("prepare", "effect", "landed"), _insert_callbacks(db, "B", effects))))
        gate.set()
        with pytest.raises(HTTPException) as fenced:
            await a
        return db, effects, b, fenced.value

    db, effects, b, fenced = asyncio.run(scenario())
    assert fenced.status_code == 409 and fenced.detail["code"] == "admin_action_in_progress"
    assert effects == [("B", "review-B")] and set(db.records.rows) == {"review-B"}
    assert b["rid"] == "review-B"
    plans = [row["plan"]["rid"] for row in claims._store(db).rows.values()]
    assert plans == ["review-B"]


def test_d04_a_taker_adopts_the_first_stored_plan_and_the_stalled_owner_applies_nothing(monkeypatch):
    class _PausingAudit(FakeAuditColl):
        def __init__(self):
            super().__init__()
            self.gate, self.entered, self.paused = asyncio.Event(), asyncio.Event(), False

        async def insert_one(self, doc):
            if doc.get("action", "").endswith(".intent") and not self.paused:
                self.paused = True
                self.entered.set()
                await self.gate.wait()
            return await super().insert_one(doc)

    async def scenario():
        store = _PausingAudit()
        monkeypatch.setattr(audit, "db", SimpleNamespace(audit_log=store))
        db, effects = _DB(), []
        a = asyncio.create_task(_run(db, **dict(zip(("prepare", "effect", "landed"), _insert_callbacks(db, "A", effects)))))
        await _reached(store.entered, a)  # A stored its plan and is writing its intent
        _expire(db)
        b = await _run(db, **dict(zip(("prepare", "effect", "landed"), _insert_callbacks(db, "B", effects))))
        store.gate.set()
        with pytest.raises(HTTPException) as fenced:
            await a
        return db, effects, b, fenced.value

    db, effects, b, fenced = asyncio.run(scenario())
    assert fenced.status_code == 409
    assert effects == [("B", "review-A")]  # one effect, written from the first stored plan
    assert set(db.records.rows) == {"review-A"} and b["rid"] == "review-A"


def test_d04_an_owner_resuming_its_write_after_a_takeover_applied_it_matches_nothing(monkeypatch):
    monkeypatch.setattr(audit, "db", SimpleNamespace(audit_log=FakeAuditColl()))

    async def scenario():
        db = _DB()
        db.records.rows["target"] = {"_id": "target", "id": "target", "value": 0}
        gate, entered = asyncio.Event(), asyncio.Event()

        def callbacks(pause):
            async def prepare():
                return {"intent": {}, "value": 7}

            async def effect(attempt):
                if pause:
                    entered.set()
                    await gate.wait()
                return claims.matched(await db.records.update_one(
                    {"id": "target", **attempt.absent()}, attempt.stamp({"$set": {"value": attempt.plan["value"]}})))

            async def landed(attempt):
                return await claims.landed_on(db.records, {"id": "target"}, attempt)

            return {"prepare": prepare, "effect": effect, "landed": landed}

        a = asyncio.create_task(_run(db, **callbacks(True)))
        await _reached(entered, a)  # A marked its effect and is about to write
        _expire(db)
        b = await _run(db, **callbacks(False))
        gate.set()
        a_result = await a
        return db, a_result, b

    db, a_result, b = asyncio.run(scenario())
    assert db.records.applied == 1 and db.records.rows["target"]["value"] == 7
    assert a_result["audit_action_id"] == b["audit_action_id"]


# ---------------------------------------------------------------------------
# D05: sibling discovery is complete, whatever history sits ahead of it

def test_d05_history_ahead_of_an_uncertain_assignment_never_hides_it(actor, monkeypatch):
    db = actor.db
    vet, url = _provider(db, tier="pro")
    for i in range(21):  # ordinary no-ops: the terms already hold
        assert actor.client.put(url, headers=actor.headers, json={"tier": "pro", "reason": f"noop {i}"}).json()["noop"]
    target = f"admin.billing.fee_tier.assign|provider_fee_tier|{vet}"
    for i in range(25):  # unsettled claims on the record whose writes never landed
        cid = f"seeded-{i:02d}-" + uuid.uuid4().hex[:8]
        db[claims.COLLECTION].insert_one({
            "_id": cid, "action": "admin.billing.fee_tier.assign", "resource_type": "provider_fee_tier",
            "resource_id": vet, "actor": {"id": actor.uid, "platform_role": "super_admin"}, "fingerprint": "x",
            "proof_key": f"admin_action:{cid}", "action_id": uuid.uuid4().hex, "state": claims.UNCERTAIN,
            "lease": None, "lease_until": None, "attempts": 1, "unresolved": target, "plan": {"intent": {}},
            "effect_started_at": _iso(-120), "evidence": {}})
    _fault(monkeypatch, "users", mode="after")
    lost = actor.client.put(url, headers=actor.headers, json={"tier": "standard", "reason": "d05"})
    assert lost.status_code == 503
    aid = lost.json()["detail"]["action_id"]
    assert _ledger(db, vet) == []

    later = actor.client.put(url, headers=actor.headers, json={"tier": "standard", "reason": "d05 again"})
    assert later.status_code == 200 and later.json()["noop"] is True
    ledger = _ledger(db, vet)
    assert len(ledger) == 1 and ledger[0]["audit_action_id"] == aid and ledger[0]["reason"] == "d05"
    assert db[claims.COLLECTION].count_documents({"unresolved": target, "state": claims.UNCERTAIN}) == 25


# ---------------------------------------------------------------------------
# D07: an alias whose intent is refused is sealed as a confirmed not-applied rejection

def _alias(actor, oid, request_id, status):
    src = actor.client.get("/api/editor-sources/admin_support_editor", headers=actor.headers,
                           params={"subject_id": f"st_{oid}"})
    assert src.status_code == 200, src.text
    return {"request_id": request_id, "base_version": src.json()["source_version"],
            "context": {"subject_id": f"st_{oid}", "source_version": "everyday-editor:v1", "record_id": "status"},
            "data": {"status": status}}


def test_d07_an_alias_refused_by_audit_is_sealed_not_applied_and_a_new_request_then_completes(actor, monkeypatch):
    # R-487-D07 (Care contract + ACK corrections 1-2): the refused alias claim is sealed
    # under its own lease and the editor attempt becomes a confirmed not-applied rejection.
    db = actor.db
    oid, _ = _ticket(db)
    envelope = _alias(actor, oid, "d07-" + uuid.uuid4().hex[:10], "in_progress")
    flaky = _Flaky(audit.db.audit_log)
    flaky.refuse = True
    monkeypatch.setattr(audit, "db", SimpleNamespace(audit_log=flaky))
    path = "/api/editor-commands/admin_support_editor/status"
    refused = actor.client.post(path, headers=actor.headers, json=envelope)
    body = refused.json()
    assert refused.status_code == 200 and body["state"] == "rejected", refused.text
    assert body["rejection_code"] == "command_not_applied" and body["retry_with_new_request"] is True
    assert db.support_tickets.find_one({"_id": oid})["status"] == "new"
    from core.editor_commands import COLLECTION as EDITOR_RECEIPTS
    receipt_row = db[EDITOR_RECEIPTS].find_one({"request_id": envelope["request_id"], "adapter": "admin_support_editor"})
    sealed = list(db[claims.COLLECTION].find({"proof_key": receipt_row["_id"]}))
    assert len(sealed) == 1 and sealed[0]["state"] == claims.SEALED and sealed[0]["reason"] == "intent_refused"
    assert sealed[0]["effect_started_at"] is None and sealed[0]["lease"] is None and sealed[0]["lease_until"] is None

    flaky.refuse = False  # a receipt read is itself an audited admin read
    reread = actor.client.get(f"{path}/{envelope['request_id']}", headers=actor.headers)
    assert reread.status_code == 200 and reread.json() == body, reread.text
    same = actor.client.post(path, headers=actor.headers, json=envelope)
    assert same.status_code == 200 and same.json() == body, same.text
    assert db.support_tickets.find_one({"_id": oid})["status"] == "new"
    fresh = _alias(actor, oid, "d07n-" + uuid.uuid4().hex[:10], "in_progress")
    done = actor.client.post(path, headers=actor.headers, json=fresh)
    assert done.status_code == 200 and done.json()["state"] == "completed", done.text
    assert db.support_tickets.find_one({"_id": oid})["status"] == "in_progress"


def test_d07_a_lost_domain_acknowledgement_on_an_alias_stays_held_and_reconciles_without_a_second_write(actor, monkeypatch):
    db = actor.db
    oid, _ = _ticket(db)
    envelope = _alias(actor, oid, "d07b-" + uuid.uuid4().hex[:10], "waiting")
    _fault(monkeypatch, "support_tickets", mode="after")
    path = "/api/editor-commands/admin_support_editor/status"
    lost = actor.client.post(path, headers=actor.headers, json=envelope)
    assert lost.status_code >= 400 and (lost.json().get("detail") or {}).get("code") != "editor_command_rejected"
    assert db.support_tickets.find_one({"_id": oid})["status"] == "waiting"
    receipt = actor.client.get(f"{path}/{envelope['request_id']}", headers=actor.headers)
    assert receipt.status_code == 200 and receipt.json()["state"] == "completed", receipt.text
    again = actor.client.post(path, headers=actor.headers, json=envelope)
    assert again.status_code == 200 and again.json()["state"] == "completed"
    assert len(_rows(db, "admin.portal.support.status_change.intent")) == 1


# ---------------------------------------------------------------------------
# D02 (narrowed): historical evidence comes from the original action, not later live state

def test_d02_a_scheduled_barn_fee_settled_after_its_activation_keeps_its_own_as_of_ledger(actor, monkeypatch):
    import routes.admin_billing_actions as billing
    from core import barn_platform_fee as bf
    db = actor.db
    db.barns.update_one({"id": actor.barn}, {"$set": {"stripe_connect_account_id": "acct_d02b"}})
    start = datetime.now(timezone.utc)
    body = {"mode": "override", "bps": 50, "cap_cents": 1000, "reason": "d02 scheduled",
            "effective_from": datetime.fromtimestamp(start.timestamp() + 1800, timezone.utc).isoformat()}
    url = f"/api/admin/billing/barns/{actor.barn}/platform-fee"
    _fault(monkeypatch, "barns", mode="after")
    key = "d02b-" + uuid.uuid4().hex[:10]
    first = actor.client.put(url, headers=_hdr(actor, key), json=body)
    assert first.status_code == 503, first.text

    class _Later(datetime):  # the billing module's clock moves past the activation
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + timedelta(hours=1)
    monkeypatch.setattr(billing, "datetime", _Later)
    retry = actor.client.put(url, headers=_hdr(actor, key), json=body)
    assert retry.status_code == 200 and retry.json()["reconciled"] is True, retry.text
    entry = db.billing_actions.find_one({"action": "barn_platform_fee.assign", "barn_id": actor.barn})
    default = bf.default_policy()
    assert (entry["effective_bps"], entry["effective_cap_cents"], entry["scheduled"]) == \
        (default["bps"], default["cap_cents"], True)
    assert len(db.barns.find_one({"id": actor.barn}).get(bf.HISTORY_FIELD) or []) == 1


def test_d02_a_rejection_settled_by_a_later_approval_records_its_own_after_state(actor, monkeypatch):
    db = actor.db
    target = _customer(db, role_status="pending_review")
    _fault(monkeypatch, "users", mode="after")
    key = "d02u-" + uuid.uuid4().hex[:10]
    reject_url = f"/api/admin/portal/users/{target}/reject"
    first = actor.client.post(reject_url, headers=_hdr(actor, key), json={"review_note": "a"})
    assert first.status_code == 503
    aid = first.json()["detail"]["action_id"]
    approve = actor.client.post(f"/api/admin/portal/users/{target}/approve", headers=actor.headers, json={})
    assert approve.status_code == 200, approve.text
    retry = actor.client.post(reject_url, headers=_hdr(actor, key), json={"review_note": "a"})
    assert retry.status_code == 200 and retry.json()["reconciled"] is True, retry.text
    resolution = _rows(db, "admin.user.reject", action_id=aid, phase="resolution")
    assert len(resolution) == 1
    assert resolution[0]["metadata"]["after"]["role_status"] == "rejected"      # its own write
    assert resolution[0]["metadata"]["observed_now"]["role_status"] == "active"  # the live record, named as such
    outcome = _rows(db, "admin.user.approve", action_id=approve.json()["audit_action_id"])
    assert outcome[-1]["metadata"]["after"]["role_status"] == "active"
    assert db.users.find_one({"id": target})["role_status"] == "active"


# ---------------------------------------------------------------------------
# D06 (delta-3): the reset is refused, so no record created around it can be removed

def test_d06_a_reset_around_a_preallocated_id_insert_removes_nothing(actor, monkeypatch):
    """Codex's schedule: an ObjectId allocated ten seconds before the reset, the
    row inserted after the reset is requested with a later created_at. The reset
    is refused before any effect, so both the original and the new row remain."""
    db = actor.db
    monkeypatch.setenv("ALLOW_SEED_ROUTE", "true")
    early = ObjectId.from_datetime(datetime.now(timezone.utc) - timedelta(seconds=10))
    db.horses.insert_one({"id": "original"})
    r = actor.client.post("/api/seed", headers=actor.headers, json={"confirm": "SEED"})
    db.horses.insert_one({"_id": early, "id": "preallocated", "created_at": datetime.now(timezone.utc).isoformat()})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "starter_reset_unavailable"
    assert {h["id"] for h in db.horses.find({})} == {"original", "preallocated"}


# ---------------------------------------------------------------------------
# D02 (delta-3): the frozen terms survive a configuration change before settlement

@pytest.mark.parametrize("mode", ["scheduled_override", "default_policy"])
def test_d02_a_barn_fee_settled_after_a_default_configuration_change_keeps_its_frozen_terms(actor, monkeypatch, mode):
    import routes.admin_billing_actions as billing
    from core import barn_platform_fee as bf
    db = actor.db
    monkeypatch.setenv(bf.ENV_BPS, "75")
    monkeypatch.setenv(bf.ENV_CAP_CENTS, "2500")
    url = f"/api/admin/billing/barns/{actor.barn}/platform-fee"
    start = datetime.now(timezone.utc)
    if mode == "default_policy":  # the barn starts on an override and is moved back to the default
        db.barns.update_one({"id": actor.barn}, {"$set": {bf.POLICY_FIELD: {"mode": "override", "bps": 40, "cap_cents": 900,
                                                                              "effective_from": None}}})
        body = {"mode": "default", "reason": "d02 back to default"}
    else:
        body = {"mode": "override", "bps": 50, "cap_cents": 1000, "reason": "d02 scheduled",
                "effective_from": datetime.fromtimestamp(start.timestamp() + 1800, timezone.utc).isoformat()}
    _fault(monkeypatch, "barns", mode="after")
    key = "d02c-" + uuid.uuid4().hex[:10]
    assert actor.client.put(url, headers=_hdr(actor, key), json=body).status_code == 503

    monkeypatch.setenv(bf.ENV_BPS, "100")  # the platform default changes before settlement
    monkeypatch.setenv(bf.ENV_CAP_CENTS, "3000")

    class _Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + timedelta(hours=1)
    monkeypatch.setattr(billing, "datetime", _Later)
    retry = actor.client.put(url, headers=_hdr(actor, key), json=body)
    assert retry.status_code == 200 and retry.json()["reconciled"] is True, retry.text
    entry = db.billing_actions.find_one({"action": "barn_platform_fee.assign", "barn_id": actor.barn})
    assert (entry["effective_bps"], entry["effective_cap_cents"]) == (75, 2500)
    assert entry["historical_terms_recorded"] is True
    assert entry["scheduled"] is (mode == "scheduled_override")
    current = retry.json()["current"]["effective"]  # the receipt's live view stays live and separate
    assert current["bps"] == (100 if mode == "default_policy" else 50)
