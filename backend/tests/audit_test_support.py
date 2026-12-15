"""Test support for the audit store (P01-E, ADM-005, D-08).

Before P01-E every audit write was ``core.audit.record`` and fail-open, so a
suite could ignore the store entirely (a Motor failure under TestClient was
swallowed) or stub ``record`` to capture calls. The fail-closed tier
(``record_required`` / ``required_action``) refuses when the store does not
acknowledge, so a suite that exercises an Assist read or a money, messaging
or critical action needs one of these:

* ``fake_audit_store(monkeypatch)`` — an in-memory, acknowledging
  ``audit_log`` on ``core.audit.db``. Rows are kept on the returned object.
  Use when the suite does not care about audit calls.
* ``capture_audit(monkeypatch, sink)`` — patches ``record`` **and**
  ``record_required`` to append the built entry to ``sink`` (what the old
  ``record``-only stubs did, extended to the fail-closed tier) and installs
  the fake store for ``required_action``'s intent/outcome rows.
"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict, List

from core import audit


class _Ack:
    acknowledged = True
    inserted_id = "fake"


class FakeAuditColl:
    def __init__(self):
        self.rows: List[Dict[str, Any]] = []

    async def insert_one(self, doc):
        self.rows.append(dict(doc))
        return _Ack()

    def by_action(self, action: str) -> List[Dict[str, Any]]:
        return [r for r in self.rows if r.get("action") == action]


def fake_audit_store(monkeypatch) -> FakeAuditColl:
    coll = FakeAuditColl()
    monkeypatch.setattr(audit, "db", SimpleNamespace(audit_log=coll))
    audit.reset_health_for_tests()
    return coll


def capture_audit(monkeypatch, sink: List[Dict[str, Any]]) -> FakeAuditColl:
    coll = fake_audit_store(monkeypatch)

    async def record(**kwargs):
        kwargs.pop("_db", None)
        sink.append(audit.build_entry(**kwargs))
        return None

    async def record_required(**kwargs):
        kwargs.pop("_db", None)
        kwargs.pop("entry_id", None)  # a durable admin action's fixed row id (core/admin_action_claims.py)
        entry = audit.build_entry(**kwargs)
        sink.append(entry)
        return entry

    monkeypatch.setattr("core.audit.record", record)
    monkeypatch.setattr("core.audit.record_required", record_required)
    return coll
