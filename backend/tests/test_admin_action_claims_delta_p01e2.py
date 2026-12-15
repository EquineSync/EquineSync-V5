"""P01-E2 second rework (Codex R-487-D04): one plan and one effect under competing owners.

Each case drives core.admin_action_claims.run directly with genuinely
overlapping tasks on the in-process claim store. The rest of that rework's
matrix drives later routes and comes with them.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT / "backend", Path(__file__).resolve().parent):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from core import admin_action_claims as claims  # noqa: E402
from core import audit  # noqa: E402
from audit_test_support import FakeAuditColl  # noqa: E402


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
        if isinstance(v, dict) and "$not" in v:  # the order clause: a missing field is not at or above the bound
            saved = row.get(claims.PROOF_FIELD, {}).get(k[len(claims.PROOF_FIELD) + 1:])
            return saved is None or not saved >= v["$not"]["$gte"]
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
