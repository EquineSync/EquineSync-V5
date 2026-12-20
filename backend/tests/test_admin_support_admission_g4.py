"""G4: what admission itself refuses and reserves, with the checks behind it out of the way.

Each of these is also covered by a second check, so a test of the answer alone passes without it:

* a whole, valid receipt of another person is refused by admission's own comparison. The binding check
  before it recomputes the receipt's id from the same row, so it accepts such a row;
* the receipt's id is this command's key from admission on, not only from its runner: a direct request in
  between is refused by the key's owner, even when the stored receipt is not found by that id.
"""
from __future__ import annotations

import asyncio
import contextvars

import pytest

from core import admin_action_claims as claims
from core.editor_commands import COLLECTION as RECEIPTS
from core.editor_commands import _not_applied_editor_binding, identity
from test_admin_support_editor_not_applied_g4 import (  # noqa: F401  (calls and sink are fixtures)
    STATUS, Wrapped, _claims, _direct, calls, client_for, envelope, real_claims, receipt_id, seed, sink, source, user)
from test_onboarding_recovery_commands import run_db

pytestmark = pytest.mark.requires_mongo

ALIAS = ("admin_support_editor", "status")


class SomebodyElses:
    """The receipts collection, answering the admission read with another person's whole, valid receipt."""

    def __init__(self, real, rid):
        self.real, self.rid, self.served = real, rid, None

    def __getattr__(self, name):
        return getattr(self.real, name)

    async def find_one(self, query, *a, **k):
        row = await self.real.find_one(query, *a, **k)
        if self.served is not None or query != {"_id": self.rid}:
            return row
        other = identity({**user(), "id": "someone-else"}, row["adapter"], row["action"], row["request_id"])
        self.served = {**row, **other}
        return self.served


def test_another_persons_whole_receipt_is_refused_by_admission(_require_mongo, sink, calls, monkeypatch):  # noqa: F811
    async def check(db):
        real_claims(monkeypatch, db)
        subject, record, data, collection, query = await seed(db, *ALIAS)
        rid = receipt_id(*ALIAS, "d07-other-01")
        receipts = SomebodyElses(db[RECEIPTS], rid)
        async with await client_for(Wrapped(db, receipts), user()) as c:
            body = envelope(subject, record, data, await source(c, ALIAS[0], subject), "d07-other-01")
            before = await db[collection].find_one(query)
            r = await c.post(STATUS, json=body)
        assert receipts.served["_id"] != rid
        _not_applied_editor_binding(receipts.served)  # valid on its own: only the comparison can refuse it
        assert calls["handler"] == 0 and calls["run"] == 0
        assert r.status_code == 409 and r.json()["detail"]["reason"] == "receipt_binding_unconfirmed", r.text
        assert await db[claims.KEYS_COLLECTION].count_documents({}) == 0  # refused before the key is reserved
        assert await db[claims.COLLECTION].count_documents({}) == 0
        assert await db[collection].find_one(query) == before
    run_db(check)


def test_the_receipts_id_is_reserved_before_the_runner_starts(_require_mongo, sink, calls, monkeypatch):  # noqa: F811
    async def check(db):
        async def not_found(*_):
            return False
        monkeypatch.setattr(claims, "_names_editor_receipt", not_found)
        subject, record, data, _collection, query = await seed(db, *ALIAS)
        rid = receipt_id(*ALIAS, "d07-owner-01")
        seen = {}
        async with await client_for(db, user()) as c:
            async def in_the_window():  # after admission, before the command's own runner reserves it again
                calls["hook"] = None
                seen["owners"] = [k["protocol"] for k in await db[claims.KEYS_COLLECTION].find({}).to_list(5)]
                seen["direct"] = await asyncio.create_task(
                    c.post(_direct(subject), json={"status": "resolved"}, headers={claims.HEADER: rid}),
                    context=contextvars.Context())
            calls["hook"] = in_the_window
            r = await c.post(STATUS, json=envelope(subject, record, data, await source(c, ALIAS[0], subject),
                                                   "d07-owner-01"))
        assert seen["owners"] == [claims.ALIAS_PROTOCOL]
        held = seen["direct"]
        assert held.status_code == 409 and held.json()["detail"]["code"] == "admin_action_unresolved", held.text
        assert r.status_code == 200 and r.json()["state"] == "completed", r.text
        assert (await db.support_tickets.find_one(query))["status"] == "in_progress"
        assert set(await _claims(db)) == {"alias"}
    run_db(check)
