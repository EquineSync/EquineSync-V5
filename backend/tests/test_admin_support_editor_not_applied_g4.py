"""G4 (R-487-D07): the three support editor commands on the not-applied contract.

Through the real admin portal router on the local Mongo database:

* each one whose canonical intent is refused before any effect answers a
  confirmed ``command_not_applied`` rejection from a sealed claim; a reload and
  the same request replay it, nothing changes, and a new request then completes;
* admission (D07-ACK-02): with a healthy canonical backend, an unread, missing,
  non-pending, malformed or mismatched stored receipt stops before the canonical
  handler, with zero handler and runner calls, zero claims, zero audit rows and
  no domain change; an admitted row uses its stored fingerprint;
* both ContextVars are set only after admission and restored on success, on an
  exception, on cancellation and around nested and sequential calls; a direct
  request after an alias sees no binding;
* lost acknowledgements, the strict positive observer, positive proof with
  unread or malformed seal evidence (held) and both kinds of evidence at once
  (integrity hold);
* a status or an assignee the ticket cannot take is refused before a receipt is
  stored, so it never leaves the ticket's controls locked;
* the facility commands are mapped too since G5 (the coverage test runs them); the user
  commands are not mapped yet and keep their own paths.
"""
from __future__ import annotations

import asyncio
import contextvars
import functools
import sys
from contextvars import ContextVar
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from bson import ObjectId
from fastapi.routing import APIRoute

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT / "backend", Path(__file__).resolve().parent):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from core import admin_action_claims as claims  # noqa: E402
from core import admin_editor_commands as aec  # noqa: E402
from core import audit  # noqa: E402
from core.editor_commands import COLLECTION as RECEIPTS  # noqa: E402
from core.editor_commands import _not_applied_editor_binding, identity  # noqa: E402
from audit_test_support import FakeAuditColl  # noqa: E402
from privileged_session_support import proven_verdict  # noqa: E402
from test_admin_editor_recovery import app_for  # noqa: E402
from test_onboarding_recovery_commands import run_db  # noqa: E402

pytestmark = pytest.mark.requires_mongo

OPERATOR = {"id": "d07-operator", "barn_id": "d07-own", "role": "admin", "platform_role": "super_admin"}
NOT_APPLIED = "command_not_applied"


class Audit(FakeAuditColl):
    def __init__(self):
        super().__init__()
        self.refuse = False

    async def insert_one(self, doc):
        if self.refuse:
            raise RuntimeError("synthetic: audit store refused")
        return await super().insert_one(doc)

    def intents(self, action):
        return [r for r in self.rows if r.get("action") == action + ".intent"]

    async def find_one(self, query, projection=None):  # audit.outcome_status reads the outcome row back
        def get(row, dotted):
            for part in dotted.split("."):
                row = row.get(part) if isinstance(row, dict) else None
            return row
        return next((dict(r) for r in self.rows if all(get(r, k) == v for k, v in query.items())), None)


@pytest.fixture
def sink(monkeypatch):
    store = Audit()
    monkeypatch.setattr(audit, "db", SimpleNamespace(audit_log=store))
    audit.reset_health_for_tests()
    return store


@pytest.fixture
def calls(monkeypatch):
    """Instrument every canonical admin endpoint (as the aliases bind it) and the runner."""
    seen = {"handler": 0, "run": 0, "inside": []}
    original_install, original_run = aec.install, claims.run

    def install(router, db, get_current_user):
        # The alias binds each canonical endpoint as its callback at install time;
        # it binds a counting wrapper, and the served routes keep their endpoints.
        originals = []
        for route in router.routes:
            if isinstance(route, APIRoute) and route.path.startswith("/admin/portal/"):
                def wrap(endpoint):
                    @functools.wraps(endpoint)
                    async def counted(*a, **k):
                        seen["handler"] += 1
                        return await endpoint(*a, **k)
                    return counted
                originals.append((route, route.endpoint))
                route.endpoint = wrap(route.endpoint)
        try:
            return original_install(router, db, get_current_user)
        finally:
            for route, endpoint in originals:
                route.endpoint = endpoint

    async def run(*a, **k):
        seen["run"] += 1
        seen["inside"].append((claims.alias_key.get(), claims.alias_binding.get()))
        hook = seen.get("hook")
        if hook is not None:
            await hook()
        return await original_run(*a, **k)

    monkeypatch.setattr(aec, "install", install)
    monkeypatch.setattr(claims, "run", run)
    return seen


def user():
    return {**OPERATOR, "_privileged_session": proven_verdict()}


# ---------------------------------------------------------------------------
# The three aliases: fixture rows, the command and the target document
# ---------------------------------------------------------------------------

async def seed(db, adapter, action):
    """Insert the alias's target and return (subject_id, record_id, data, collection, query)."""
    await db.users.insert_one(dict(user()))
    if adapter.startswith("admin_facility_"):  # G5
        await db.barns.insert_one({"id": "d07-barn", "name": "Before",
                                   "status": "disabled" if action == "reenable" else "active"})
        record, data = {"edit": (None, {"name": "After"}), "disable": ("disable", {"reason_category": "other"}),
                        "reenable": ("reenable", {})}[action]
        return "d07-barn", record, data, "barns", {"id": "d07-barn"}
    if adapter == "admin_user_action_editor":  # G6: suspend and reactivate; FF-42-R002 (2): the review actions
        review = action in ("approve", "reject", "request-info")  # they act on an account waiting for review
        await db.users.insert_one({"id": "d07-account", "role": "horse_owner",
                                   "role_status": "pending" if review else "active",
                                   "email": "account@example.test",
                                   "account_status": "suspended" if action == "reactivate" else "active"})
        return "d07-account", action, {}, "users", {"id": "d07-account"}
    oid = ObjectId()
    await db.support_tickets.insert_one({"_id": oid, "id": "d07-ticket", "status": "new", "internal_notes": []})
    await db.users.insert_one({"id": "d07-helper", "platform_role": "support_admin", "email": "helper@example.test"})
    record = {"status": "status", "assign": "assignment", "notes": "note"}[action]
    data = {"status": {"status": "in_progress"}, "assign": {"assignee_user_id": "d07-helper"},
            "notes": {"body": "Private synthetic note"}}[action]
    return "st_" + str(oid), record, data, "support_tickets", {"_id": oid}


ALIASES = sorted(aec.ALIAS_MAP)


async def source(c, adapter, subject):
    r = await c.get("/editor-sources/" + adapter, params={"subject_id": subject})
    assert r.status_code == 200, r.text
    return r.json()["source_version"]


def envelope(subject, record, data, base, request_id):
    return {"request_id": request_id, "base_version": base, "data": data,
            "context": {"subject_id": subject, "source_version": "everyday-editor:v1", "record_id": record}}


async def client_for(db, who):
    app = await app_for(db, who)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
                             base_url="http://test")


def receipt_id(adapter, action, request_id):
    return identity(OPERATOR, adapter, action, request_id)["_id"]


# ---------------------------------------------------------------------------
# Coverage: every alias refused by audit is a confirmed not-applied rejection
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("adapter,action", ALIASES, ids=[f"{a}-{b}" for a, b in ALIASES])
def test_every_alias_refused_before_effect_is_a_confirmed_not_applied_rejection(_require_mongo, sink, calls,
                                                                                 adapter, action):
    async def check(db):
        subject, record, data, collection, query = await seed(db, adapter, action)
        async with await client_for(db, user()) as c:
            base = await source(c, adapter, subject)
            before = await db[collection].find_one(query)
            body = envelope(subject, record, data, base, "d07-refused-01")
            path = f"/editor-commands/{adapter}/{action}"
            sink.refuse = True
            refused = await c.post(path, json=body)
            sink.refuse = False
            answer = refused.json()
            assert refused.status_code == 200 and answer["state"] == "rejected", refused.text
            assert answer["rejection_code"] == NOT_APPLIED and answer["retry_with_new_request"] is True
            assert await db[collection].find_one(query) == before
            canonical, resource_type = aec.ALIAS_MAP[(adapter, action)]
            assert sink.intents(canonical) == [] and calls["run"] == 1 and calls["handler"] == 1

            rid = receipt_id(adapter, action, "d07-refused-01")
            row = await db[RECEIPTS].find_one({"_id": rid})
            sealed = await db[claims.COLLECTION].find({"proof_key": rid}).to_list(5)
            assert len(sealed) == 1 and sealed[0]["state"] == claims.SEALED
            claim = sealed[0]
            assert (claim["action"], claim["resource_type"]) == (canonical, resource_type)
            assert {k: claim["association"][k] for k in claims._EDITOR_FIELDS} == _not_applied_editor_binding(row)
            assert row["state"] == "rejected" and row["no_effect_proof"] == {
                "schema": claims.NOT_APPLIED_SCHEMA, "claim_id": claim["_id"], "action_id": claim["action_id"],
                "reason": "intent_refused", "sealed_at": claim["sealed_at"]}

            reload = await c.get(f"{path}/d07-refused-01")
            assert reload.status_code == 200 and reload.json() == answer, reload.text
            same = await c.post(path, json=body)
            assert same.status_code == 200 and same.json() == answer, same.text
            assert await db[collection].find_one(query) == before and sink.intents(canonical) == []

            fresh = await c.post(path, json=envelope(subject, record, data, base, "d07-new-01"))
            assert fresh.status_code == 200 and fresh.json()["state"] == "completed", fresh.text
            assert await db[collection].find_one(query) != before
            assert len(sink.intents(canonical)) == 1
    run_db(check)


# ---------------------------------------------------------------------------
# Admission (D07-ACK-02): an unconfirmed stored receipt stops before anything canonical
# ---------------------------------------------------------------------------

class Tampered:
    """The receipts collection as the alias's admission read sees it (once)."""

    def __init__(self, real, rid, mode):
        self.real, self.rid, self.mode, self.used = real, rid, mode, False

    def __getattr__(self, name):
        return getattr(self.real, name)

    async def find_one(self, query, *a, **k):
        if self.used or query != {"_id": self.rid}:
            return await self.real.find_one(query, *a, **k)
        self.used = True
        if self.mode == "read_raises":
            raise RuntimeError("synthetic: receipt read failed")
        row = await self.real.find_one(query, *a, **k)
        return {"missing": None,
                "not_pending": {**row, "state": "completed"},
                "malformed": {**row, "fingerprint": "not-a-hash"},
                "identity_mismatch": {**row, "actor_id": "someone-else"},
                "context_mismatch": {**row, "context": {**row["context"], "source_version": "everyday-editor:v0"}},
                "base_mismatch": {**row, "base_version": "0" * 64}}[self.mode]


class Wrapped:
    """The local database with the receipts collection replaced. Claims are pinned
    to the real collection by ``real_claims`` (a wrapper is not a Motor database)."""

    def __init__(self, db, receipts):
        self._db, self._receipts = db, receipts

    def __getitem__(self, name):
        return self._receipts if name == RECEIPTS else self._db[name]

    def __getattr__(self, name):
        return self[name]


def real_claims(monkeypatch, db):
    monkeypatch.setattr(claims, "_store", lambda _any: db[claims.COLLECTION])


ADMISSION = ["read_raises", "missing", "not_pending", "malformed", "identity_mismatch", "context_mismatch",
             "base_mismatch"]


@pytest.mark.parametrize("adapter,action", [("admin_support_editor", "status"),
                                            ("admin_support_editor", "notes")])
@pytest.mark.parametrize("mode", ADMISSION)
def test_an_unconfirmed_stored_receipt_stops_before_the_canonical_handler(_require_mongo, sink, calls, mode,
                                                                          adapter, action, monkeypatch):
    async def check(db):
        real_claims(monkeypatch, db)
        subject, record, data, collection, query = await seed(db, adapter, action)
        rid = receipt_id(adapter, action, "d07-admit-01")
        wrapped = Wrapped(db, Tampered(db[RECEIPTS], rid, mode))
        async with await client_for(wrapped, user()) as c:
            body = envelope(subject, record, data, await source(c, adapter, subject), "d07-admit-01")
            before = await db[collection].find_one(query)
            r = await c.post(f"/editor-commands/{adapter}/{action}", json=body)
            assert r.status_code == 409, r.text
            assert r.json()["detail"]["code"] == "editor_receipt_pending"
            assert r.json()["detail"]["reason"] == "receipt_binding_unconfirmed"
            assert calls["handler"] == 0 and calls["run"] == 0
            assert await db[claims.COLLECTION].count_documents({}) == 0
            assert [x for x in sink.rows if x.get("action", "").startswith("admin.")] == []
            assert await db[collection].find_one(query) == before
            assert (await db[RECEIPTS].find_one({"_id": rid}))["state"] == "pending"
            # the attempt stays held: a later read finds no effect and no seal, and keeps it pending
            again = await c.get(f"/editor-commands/{adapter}/{action}/d07-admit-01")
            assert again.status_code == 200 and again.json()["state"] == "pending", again.text
            assert calls["handler"] == 0 and calls["run"] == 0
    run_db(check)


def test_an_admitted_receipt_runs_the_canonical_path_with_its_stored_fingerprint(_require_mongo, sink, calls):
    async def check(db):
        subject, record, data, collection, query = await seed(db, "admin_support_editor", "status")
        async with await client_for(db, user()) as c:
            body = envelope(subject, record, data, await source(c, "admin_support_editor", subject), "d07-admit-ok")
            r = await c.post("/editor-commands/admin_support_editor/status", json=body)
            assert r.status_code == 200 and r.json()["state"] == "completed", r.text
            assert calls["handler"] == 1 and calls["run"] == 1
            rid = receipt_id("admin_support_editor", "status", "d07-admit-ok")
            row = await db[RECEIPTS].find_one({"_id": rid})
            claim = await db[claims.COLLECTION].find_one({"proof_key": rid})
            assert claim["state"] == claims.COMPLETED
            assert claim["association"]["editor_fingerprint"] == row["fingerprint"]
            assert {k: claim["association"][k] for k in claims._EDITOR_FIELDS} == _not_applied_editor_binding(row)
            key, binding = calls["inside"][0]
            assert key == rid and dict(binding)["editor_fingerprint"] == row["fingerprint"]
    run_db(check)


# ---------------------------------------------------------------------------
# ContextVar lifetime
# ---------------------------------------------------------------------------

LEAK: ContextVar = ContextVar("d07_same_context_probe", default=None)


def test_both_context_variables_are_restored_and_a_direct_request_sees_no_binding(_require_mongo, sink, calls):
    async def check(db):
        subject, record, data, collection, query = await seed(db, "admin_support_editor", "status")

        async def probe():  # positive control: the app runs in this test's context
            LEAK.set("seen")
        calls["hook"] = probe
        async with await client_for(db, user()) as c:
            base = await source(c, "admin_support_editor", subject)
            path = "/editor-commands/admin_support_editor/status"
            # nested: an outer value survives an alias call
            outer_key, outer_binding = claims.alias_key.set("outer-key-01"), claims.alias_binding.set("outer")
            ok = await c.post(path, json=envelope(subject, record, data, base, "d07-ctx-01"))
            assert ok.status_code == 200, ok.text
            assert LEAK.get() == "seen"
            assert (claims.alias_key.get(), claims.alias_binding.get()) == ("outer-key-01", "outer")
            claims.alias_binding.reset(outer_binding)
            claims.alias_key.reset(outer_key)
            # sequential: a sealed refusal, then an exception inside the canonical call
            base = await _src(c, subject)  # the source read is itself audited; read it while healthy
            sink.refuse = True
            refused = await c.post(path, json=envelope(subject, record, {"status": "waiting"},
                                                       base, "d07-ctx-02"))
            sink.refuse = False
            assert refused.status_code == 200 and refused.json()["rejection_code"] == NOT_APPLIED, refused.text
            assert (claims.alias_key.get(), claims.alias_binding.get()) == (None, None)

            async def boom():
                raise RuntimeError("synthetic: failure inside the canonical call")
            calls["hook"] = boom
            failed = await c.post(path, json=envelope(subject, record, {"status": "resolved"},
                                                      await _src(c, subject), "d07-ctx-03"))
            assert failed.status_code == 200 and failed.json()["rejection_code"] == NOT_APPLIED, failed.text
            assert (claims.alias_key.get(), claims.alias_binding.get()) == (None, None)
            calls["hook"] = None
            # a direct request after the alias calls: no binding, its own proof key
            ref = subject
            direct = await c.post(f"/admin/portal/support/{ref}/status", json={"status": "waiting"},
                                  headers={claims.HEADER: "d07-direct-key-01"})
            assert direct.status_code == 200, direct.text
            assert calls["inside"][-1] == (None, None)
            mine = await db[claims.COLLECTION].find({"proof_key": {"$regex": "^admin_action:"}}).to_list(5)
            assert len(mine) == 1 and "association" not in mine[0]
            for key, binding in calls["inside"][:-1]:
                assert key and binding is not None  # every alias call carried its admitted binding
    run_db(check)


async def _src(c, subject):
    return await source(c, "admin_support_editor", subject)


def test_cancellation_inside_the_canonical_call_restores_both_variables(_require_mongo, sink, calls):
    async def check(db):
        subject, record, data, collection, query = await seed(db, "admin_support_editor", "status")
        entered, never = asyncio.Event(), asyncio.Event()

        async def park():
            entered.set()
            await never.wait()
        async with await client_for(db, user()) as c:
            body = envelope(subject, record, data, await source(c, "admin_support_editor", subject), "d07-cancel-1")
            calls["hook"] = park
            observed = []

            async def call():
                k, b = claims.alias_key.set("outer-key-02"), claims.alias_binding.set("outer")
                try:
                    await c.post("/editor-commands/admin_support_editor/status", json=body)
                except asyncio.CancelledError:
                    observed.append((claims.alias_key.get(), claims.alias_binding.get()))
                    raise
                finally:
                    claims.alias_binding.reset(b)
                    claims.alias_key.reset(k)

            task = asyncio.create_task(call())
            await entered.wait()
            assert calls["inside"][-1][0] == receipt_id("admin_support_editor", "status", "d07-cancel-1")
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert observed == [("outer-key-02", "outer")]
            assert (await db.support_tickets.find_one(query))["status"] == "new"
    run_db(check)


# ---------------------------------------------------------------------------
# Lost acknowledgements, the strict positive observer, held and integrity answers
# ---------------------------------------------------------------------------

class LoseRejection:
    def __init__(self, real, mode):
        self.real, self.mode, self.fired = real, mode, False

    def __getattr__(self, name):
        return getattr(self.real, name)

    async def update_one(self, query, update, *a, **k):
        if not self.fired and (update.get("$set") or {}).get("state") == "rejected":
            self.fired = True
            if self.mode == "apply_then_raise":
                await self.real.update_one(query, update, *a, **k)
            raise TimeoutError("synthetic: rejection acknowledgement lost")
        return await self.real.update_one(query, update, *a, **k)


@pytest.mark.parametrize("mode", ["apply_then_raise", "raise"])
def test_a_lost_rejection_acknowledgement_is_confirmed_by_readback_or_held_then_converges(_require_mongo, sink,
                                                                                           calls, mode, monkeypatch):
    async def check(db):
        real_claims(monkeypatch, db)
        subject, record, data, collection, query = await seed(db, "admin_support_editor", "status")
        wrapped = Wrapped(db, LoseRejection(db[RECEIPTS], mode))
        async with await client_for(wrapped, user()) as c:
            body = envelope(subject, record, data, await source(c, "admin_support_editor", subject), "d07-lost-01")
            path = "/editor-commands/admin_support_editor/status"
            sink.refuse = True
            first = await c.post(path, json=body)
            sink.refuse = False
            if mode == "apply_then_raise":
                assert first.status_code == 200 and first.json()["rejection_code"] == NOT_APPLIED, first.text
            else:
                assert first.status_code == 409 and first.json()["detail"]["code"] == "editor_receipt_pending"
            later = await c.get(f"{path}/d07-lost-01")
            assert later.status_code == 200 and later.json()["rejection_code"] == NOT_APPLIED, later.text
            assert (await db.support_tickets.find_one(query))["status"] == "new"
            assert calls["run"] == 1
    run_db(check)


async def _completed(db, c, sink, request_id="d07-done-01"):
    subject, record, data, collection, query = await seed(db, "admin_support_editor", "status")
    body = envelope(subject, record, data, await source(c, "admin_support_editor", subject), request_id)
    r = await c.post("/editor-commands/admin_support_editor/status", json=body)
    assert r.status_code == 200 and r.json()["state"] == "completed", r.text
    rid = receipt_id("admin_support_editor", "status", request_id)
    # the final acknowledgement is lost: the receipt is pending again with no result
    await db[RECEIPTS].update_one({"_id": rid}, {"$set": {"state": "pending"}, "$unset": {"result": ""}})
    return rid, query


def test_positive_proof_with_a_malformed_seal_record_is_held_never_completed(_require_mongo, sink, calls):
    async def check(db):
        async with await client_for(db, user()) as c:
            rid, _ = await _completed(db, c, sink)
            await db[claims.COLLECTION].update_one({"proof_key": rid}, {"$set": {"association.base_version": "0" * 64}})
            r = await c.get("/editor-commands/admin_support_editor/status/d07-done-01")
            assert r.status_code == 409 and r.json()["detail"]["code"] == "editor_receipt_pending", r.text
            assert (await db[RECEIPTS].find_one({"_id": rid}))["state"] == "pending"
    run_db(check)


def test_positive_proof_with_an_unread_seal_record_is_held_never_completed(_require_mongo, sink, calls,
                                                                           monkeypatch):
    async def check(db):
        async with await client_for(db, user()) as c:
            rid, _ = await _completed(db, c, sink)

            class Unreadable:
                def find(self, *a, **k):
                    raise RuntimeError("synthetic: claim store unreadable")
            monkeypatch.setattr(claims, "_store", lambda _db: Unreadable())
            r = await c.get("/editor-commands/admin_support_editor/status/d07-done-01")
            assert r.status_code == 409 and r.json()["detail"]["code"] == "editor_receipt_pending", r.text
            assert (await db[RECEIPTS].find_one({"_id": rid}))["state"] == "pending"
    run_db(check)


def test_positive_proof_and_a_seal_together_are_an_integrity_hold(_require_mongo, sink, calls):
    async def check(db):
        async with await client_for(db, user()) as c:
            rid, _ = await _completed(db, c, sink)
            await db[claims.COLLECTION].update_one({"proof_key": rid}, {"$set": {
                "state": claims.SEALED, "reason": "intent_refused", "sealed_at": "2026-10-24T00:00:00+00:00",
                "lease": None, "lease_until": None, "effect_started_at": None}})
            r = await c.get("/editor-commands/admin_support_editor/status/d07-done-01")
            assert r.status_code == 409 and r.json()["detail"]["reason"] == "integrity_review", r.text
            assert (await db[RECEIPTS].find_one({"_id": rid}))["state"] == "pending"
    run_db(check)


def test_the_positive_observer_completes_from_exact_proof_and_holds_on_a_malformed_one(_require_mongo, sink, calls):
    async def check(db):
        async with await client_for(db, user()) as c:
            rid, query = await _completed(db, c, sink)
            r = await c.get("/editor-commands/admin_support_editor/status/d07-done-01")
            assert r.status_code == 200 and r.json()["state"] == "completed", r.text
            assert r.json()["result"]["audit_outcome_recorded"] is True  # settled by the one exact re-read
            assert calls["run"] == 1  # reconciliation replays nothing
            await db[RECEIPTS].update_one({"_id": rid}, {"$set": {"state": "pending"}, "$unset": {"result": ""}})
            good = (await db.support_tickets.find_one(query))["_editor_command_proofs"][rid]
            for bad in ({**good, "ok": False}, {**good, "id": "st_another"}, {**good, "audit_action_id": " "},
                        {**good, "audit_action_id": None}, "done", None):
                await db.support_tickets.update_one(query, {"$set": {f"_editor_command_proofs.{rid}": bad}})
                held = await c.get("/editor-commands/admin_support_editor/status/d07-done-01")
                assert held.status_code == 409 and held.json()["detail"]["code"] == "editor_receipt_pending", (bad, held.text)
                assert (await db[RECEIPTS].find_one({"_id": rid}))["state"] == "pending", bad
    run_db(check)


def test_a_present_null_proof_container_is_held_before_anything_canonical(_require_mongo, sink, calls):
    # R-487-D07-03: "_editor_command_proofs" absent is no proof; present and not a
    # mapping (an explicit null) is malformed evidence: held, nothing canonical runs.
    async def check(db):
        from core.editor_commands import version
        subject, record, data, collection, query = await seed(db, "admin_support_editor", "status")
        async with await client_for(db, user()) as c:
            base = await source(c, "admin_support_editor", subject)
            body = envelope(subject, record, data, base, "d07-null-01")
            key = identity(OPERATOR, "admin_support_editor", "status", "d07-null-01")
            context = {"adapter": "admin_support_editor", **body["context"]}
            await db[RECEIPTS].insert_one({**key, "context": context, "base_version": base, "state": "pending",
                                           "fingerprint": version({"context": context, "data": data,
                                                                   "base_version": base}),
                                           "started_at": "2026-10-24T00:00:00+00:00"})
            await db.support_tickets.update_one(query, {"$set": {"_editor_command_proofs": None}})
            before = await db[collection].find_one(query)
            path = "/editor-commands/admin_support_editor/status"
            got = await c.get(f"{path}/d07-null-01")
            assert got.status_code == 409 and got.json()["detail"]["code"] == "editor_receipt_pending", got.text
            again = await c.post(path, json=body)
            assert again.status_code == 409 and again.json()["detail"]["code"] == "editor_receipt_pending", again.text
            assert calls["handler"] == 0 and calls["run"] == 0
            assert await db[claims.COLLECTION].count_documents({}) == 0
            assert [x for x in sink.rows if x.get("action", "").startswith("admin.")] == []
            assert await db[collection].find_one(query) == before
            assert (await db[RECEIPTS].find_one({"_id": key["_id"]}))["state"] == "pending"
            # control: the absent container is no proof, and the attempt stays pending
            await db.support_tickets.update_one(query, {"$unset": {"_editor_command_proofs": ""}})
            absent = await c.get(f"{path}/d07-null-01")
            assert absent.status_code == 200 and absent.json()["state"] == "pending", absent.text
            assert calls["handler"] == 0 and calls["run"] == 0
    run_db(check)


# ---------------------------------------------------------------------------
# R-487-D07-04: direct requests under an editor receipt id, in every order

STATUS = "/editor-commands/admin_support_editor/status"


def _direct(subject):
    return f"/admin/portal/support/{subject}/status"


async def _claims(db):
    rows = await db[claims.COLLECTION].find({}).to_list(10)
    return {("direct" if r["proof_key"].startswith("admin_action:") else "alias"): r for r in rows}


def test_a_direct_request_after_admission_is_held_and_the_alias_completes(_require_mongo, sink, calls):
    async def check(db):
        subject, record, data, collection, query = await seed(db, "admin_support_editor", "status")
        rid = receipt_id("admin_support_editor", "status", "d07-race-01")
        seen = {}
        async with await client_for(db, user()) as c:
            async def direct_in_window():  # runs after admission, before the alias's runner
                calls["hook"] = None
                # a separate request is a separate task with its own context (nested
                # in this task it would inherit the alias's context variables)
                seen["direct"] = await asyncio.create_task(
                    c.post(_direct(subject), json={"status": "resolved"}, headers={claims.HEADER: rid}),
                    context=contextvars.Context())
            calls["hook"] = direct_in_window
            r = await c.post(STATUS, json=envelope(subject, record, data, await source(c, "admin_support_editor",
                                                                                     subject), "d07-race-01"))
            assert r.status_code == 200 and r.json()["state"] == "completed", r.text
            held = seen["direct"]
            assert held.status_code == 409 and held.json()["detail"]["code"] == "admin_action_unresolved", held.text
            assert (await db.support_tickets.find_one(query))["status"] == "in_progress"  # the alias's value only
            mine = await _claims(db)
            assert set(mine) == {"alias"} and mine["alias"]["association"]["proof_key"] == rid
            assert len(sink.intents("admin.portal.support.status_change")) == 1
    run_db(check)


def test_direct_success_before_any_receipt_then_the_alias_completes_separately(_require_mongo, sink, calls):
    async def check(db):
        subject, record, data, collection, query = await seed(db, "admin_support_editor", "status")
        rid = receipt_id("admin_support_editor", "status", "d07-first-01")
        async with await client_for(db, user()) as c:
            direct = await c.post(_direct(subject), json={"status": "in_progress"}, headers={claims.HEADER: rid})
            assert direct.status_code == 200, direct.text
            before = await _claims(db)
            assert set(before) == {"direct"} and "association" not in before["direct"]
            r = await c.post(STATUS, json=envelope(subject, record, {"status": "waiting"},
                                                   await source(c, "admin_support_editor", subject), "d07-first-01"))
            assert r.status_code == 200 and r.json()["state"] == "completed", r.text
            after = await _claims(db)
            assert after["direct"] == before["direct"]  # not taken, released, settled or sealed
            assert after["alias"]["_id"] != before["direct"]["_id"] and after["alias"]["state"] == claims.COMPLETED
            assert (await db[RECEIPTS].find_one({"_id": rid}))["state"] == "completed"  # not stranded
            assert (await db.support_tickets.find_one(query))["status"] == "waiting"
            assert len(sink.intents("admin.portal.support.status_change")) == 2  # one per request
    run_db(check)


def test_direct_audit_refusal_first_then_the_alias_retry_completes(_require_mongo, sink, calls):
    async def check(db):
        subject, record, data, collection, query = await seed(db, "admin_support_editor", "status")
        rid = receipt_id("admin_support_editor", "status", "d07-first-02")
        async with await client_for(db, user()) as c:
            base = await source(c, "admin_support_editor", subject)
            sink.refuse = True
            refused = await c.post(_direct(subject), json={"status": "resolved"}, headers={claims.HEADER: rid})
            sink.refuse = False
            assert refused.status_code == 503, refused.text
            before = await _claims(db)
            assert before["direct"]["state"] == claims.OPEN
            r = await c.post(STATUS, json=envelope(subject, record, data, base, "d07-first-02"))
            assert r.status_code == 200 and r.json()["state"] == "completed", r.text
            after = await _claims(db)
            assert after["direct"] == before["direct"] and after["alias"]["state"] == claims.COMPLETED
            assert (await db[RECEIPTS].find_one({"_id": rid}))["state"] == "completed"
            assert (await db.support_tickets.find_one(query))["status"] == "in_progress"
            assert len(sink.intents("admin.portal.support.status_change")) == 1  # the alias's only
    run_db(check)


class DirectBeforeAdmission:
    """The receipts collection: the alias's admission read first lets a direct
    request run (the receipt is already stored, admission not yet reserved)."""

    def __init__(self, real, rid, act):
        self.real, self.rid, self.act, self.fired = real, rid, act, False

    def __getattr__(self, name):
        return getattr(self.real, name)

    async def find_one(self, query, *a, **k):
        if not self.fired and query == {"_id": self.rid} and not a and not k:
            self.fired = True
            await self.act()
        return await self.real.find_one(query, *a, **k)


def test_a_direct_request_after_the_receipt_is_stored_is_held(_require_mongo, sink, calls, monkeypatch):
    async def check(db):
        real_claims(monkeypatch, db)
        subject, record, data, collection, query = await seed(db, "admin_support_editor", "status")
        rid = receipt_id("admin_support_editor", "status", "d07-race-02")
        seen = {}
        holder = {}

        async def direct():
            seen["direct"] = await asyncio.create_task(
                holder["c"].post(_direct(subject), json={"status": "resolved"}, headers={claims.HEADER: rid}),
                context=contextvars.Context())
        wrapped = Wrapped(db, DirectBeforeAdmission(db[RECEIPTS], rid, direct))
        async with await client_for(wrapped, user()) as c:
            holder["c"] = c
            r = await c.post(STATUS, json=envelope(subject, record, data, await source(c, "admin_support_editor",
                                                                                     subject), "d07-race-02"))
            assert r.status_code == 200 and r.json()["state"] == "completed", r.text
            held = seen["direct"]
            assert held.status_code == 409 and held.json()["detail"]["code"] == "admin_action_unresolved", held.text
            assert (await db.support_tickets.find_one(query))["status"] == "in_progress"
            mine = await _claims(db)
            assert set(mine) == {"alias"} and len(sink.intents("admin.portal.support.status_change")) == 1
    run_db(check)


# ---------------------------------------------------------------------------
# What the ticket cannot take is refused before a receipt; what is not mapped is unchanged
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("action,data", [
    ("assign", {"assignee_user_id": "no-such-user"}),
    ("assign", {"assignee_user_id": "d07-billing"}),
    ("status", {"status": "archived"}),
], ids=["unknown-assignee", "assignee-without-support-access", "unknown-status"])
def test_a_change_the_ticket_cannot_take_is_refused_before_a_receipt_is_stored(_require_mongo, sink, calls, action,
                                                                               data):
    async def check(db):
        subject, record, good, collection, query = await seed(db, "admin_support_editor", action)
        await db.users.insert_one({"id": "d07-billing", "platform_role": "billing_admin", "email": "b@example.test"})
        path = f"/editor-commands/admin_support_editor/{action}"
        async with await client_for(db, user()) as c:
            base = await source(c, "admin_support_editor", subject)
            before = await db[collection].find_one(query)
            refused = await c.post(path, json=envelope(subject, record, data, base, "d07-typo-01"))
            assert refused.status_code == 400, refused.text
            # no receipt is stored, so nothing is left unconfirmed to lock the ticket's controls
            assert await db[RECEIPTS].count_documents({}) == 0
            assert calls["handler"] == 0 and calls["run"] == 0
            assert await db[claims.COLLECTION].count_documents({}) == 0
            assert await db[collection].find_one(query) == before
            # the same request id is free for the corrected change
            fixed = await c.post(path, json=envelope(subject, record, good, base, "d07-typo-01"))
            assert fixed.status_code == 200 and fixed.json()["state"] == "completed", fixed.text
    run_db(check)


def test_a_proof_saved_before_the_runner_still_completes_its_receipt(_require_mongo, sink, calls):
    """Before G4 a support command stamped a proof with no action id. Its receipt must still finish."""
    async def check(db):
        from core.editor_commands import version
        subject, record, data, collection, query = await seed(db, "admin_support_editor", "status")
        path = "/editor-commands/admin_support_editor/status"
        async with await client_for(db, user()) as c:
            base = await source(c, "admin_support_editor", subject)
            key = identity(OPERATOR, "admin_support_editor", "status", "d07-before-g4")
            context = {"adapter": "admin_support_editor", "subject_id": subject, "record_id": record,
                       "source_version": "everyday-editor:v1"}
            await db[RECEIPTS].insert_one({**key, "context": context, "base_version": base, "state": "pending",
                                           "fingerprint": version({"context": context, "data": data,
                                                                   "base_version": base}),
                                           "started_at": "2026-12-15T00:00:00+00:00"})
            await db.support_tickets.update_one(query, {"$set": {
                "status": "in_progress", f"_editor_command_proofs.{key['_id']}": {"id": subject, "ok": True}}})
            got = await c.get(f"{path}/d07-before-g4")
            assert got.status_code == 200 and got.json()["state"] == "completed", got.text
            assert got.json()["result"] == {"id": subject, "ok": True}
            assert calls["handler"] == 0 and calls["run"] == 0
    run_db(check)


def test_the_support_facility_and_user_commands_run_under_their_receipt(_require_mongo, sink, calls):
    async def check(db):
        assert aec.ALIAS_MAP == {
            ("admin_support_editor", "status"): ("admin.portal.support.status_change", "support_ticket"),
            ("admin_support_editor", "assign"): ("admin.portal.support.assign", "support_ticket"),
            ("admin_support_editor", "notes"): ("admin.portal.support.add_note", "support_ticket"),
            ("admin_facility_editor", "edit"): ("admin.facility.updated", "facility"),
            ("admin_facility_status_editor", "disable"): ("admin.facility.disabled", "facility"),
            ("admin_facility_status_editor", "reenable"): ("admin.facility.reenabled", "facility"),
            ("admin_user_action_editor", "suspend"): ("admin.user.suspend", "user"),
            ("admin_user_action_editor", "reactivate"): ("admin.user.reactivate", "user"),
            # FF-42-R002 (2): the three review commands joined.
            ("admin_user_action_editor", "approve"): ("admin.user.approve", "user"),
            ("admin_user_action_editor", "reject"): ("admin.user.reject", "user"),
            ("admin_user_action_editor", "request-info"): ("admin.user.request_info", "user")}
        await db.users.insert_one(dict(user()))
        await db.users.insert_one({"id": "d07-applicant", "role": "horse_owner", "role_status": "pending",
                                   "account_status": "active", "email": "applicant@example.test"})
        async with await client_for(db, user()) as c:
            base = await source(c, "admin_user_action_editor", "d07-applicant")
            r = await c.post("/editor-commands/admin_user_action_editor/approve",
                             json=envelope("d07-applicant", "approve", {}, base, "d07-user-1"))
            assert r.status_code == 200 and r.json()["state"] == "completed", r.text
            assert (await db.users.find_one({"id": "d07-applicant"}))["role_status"] == "active"
            # FF-42-R002 (2): the approve runs under the runner now, its claim keyed by the receipt.
            assert calls["handler"] == 1 and calls["run"] == 1
            [claim] = await db[claims.COLLECTION].find({}).to_list(5)
            assert (claim["action"], claim["resource_type"], claim["state"]) == (
                "admin.user.approve", "user", claims.COMPLETED)
            assert claim["proof_key"] == receipt_id("admin_user_action_editor", "approve", "d07-user-1")
    run_db(check)
