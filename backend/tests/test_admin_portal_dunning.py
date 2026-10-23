"""G1 (second slice) — GET /admin/portal/dunning, the admin dunning view.

The rest of routes/admin_portal/* is covered by live-integration tests
(test_admin_portal_admin*.py, which need a running server + real Mongo and
aren't runnable in this sandbox). This one new endpoint gets its own
fake-DB/TestClient unit test instead, mirroring the style already
established across this session's Stripe-surface tests -- calling
routes.admin_portal.portal.build_router directly (the same factory
server.py uses) is safe here because registering a surface only defines
route closures; nothing touches `db` until a request actually lands on
that surface's own endpoint.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Dict, List

from fastapi import FastAPI
from fastapi.testclient import TestClient
from privileged_session_support import proven_verdict  # noqa: E402  (P01-D: the verdict the auth layer attaches)

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017/test")
os.environ.setdefault("DB_NAME", "equinesync_test")

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core import dunning  # noqa: E402
from routes.admin_portal.portal import build_router  # noqa: E402


# ---------------------------------------------------------------------------
# Fake DB primitives (mirrors tests/test_dunning_engine.py)
# ---------------------------------------------------------------------------

def _value(doc: Dict[str, Any], key: str) -> Any:
    actual: Any = doc
    for part in key.split("."):
        if not isinstance(actual, dict):
            return None
        actual = actual.get(part)
    return actual


_OPERATOR_KEYS = {"$in", "$exists", "$ne"}


def _matches(doc: Dict[str, Any], query: Dict[str, Any]) -> bool:
    for key, expected in (query or {}).items():
        actual = _value(doc, key)
        if isinstance(expected, dict) and set(expected) & _OPERATOR_KEYS:
            if "$in" in expected and actual not in expected["$in"]:
                return False
            if "$exists" in expected:
                present = key in doc and doc[key] is not None
                if present != expected["$exists"]:
                    return False
            if "$ne" in expected and actual == expected["$ne"]:
                return False
        elif actual != expected:
            return False
    return True


def _project(doc: Dict[str, Any], projection: Dict[str, Any] | None) -> Dict[str, Any]:
    if not projection:
        return {k: v for k, v in doc.items() if k != "_id"}
    # Real Mongo/Motor includes `_id` by default unless the caller
    # explicitly excludes it (`_id: 0`) -- an explicit `_id: 1` in the
    # projection (as _SUBSCRIPTION_SAFE_FIELDS uses, for _attach_admin_ref
    # to mint a ref from) must survive here too.
    included = {k for k, v in projection.items() if v}
    return {k: doc.get(k) for k in included if k in doc}


class _Cursor:
    def __init__(self, rows: List[Dict[str, Any]], projection=None):
        self.rows = rows
        self.projection = projection

    def sort(self, field, direction=-1):
        if isinstance(field, list):
            field, direction = field[0]
        self.rows.sort(key=lambda row: str(_value(row, field) or ""), reverse=direction < 0)
        return self

    def skip(self, n):
        self.rows = self.rows[n:]
        return self

    def limit(self, n):
        self.rows = self.rows[:n]
        return self

    async def to_list(self, length=None):
        return [_project(row, self.projection) for row in self.rows]


class _Collection:
    def __init__(self, rows=None):
        self.rows = list(rows or [])

    async def find_one(self, query, projection=None):
        for row in self.rows:
            if _matches(row, query or {}):
                return _project(row, projection)
        return None

    def find(self, query=None, projection=None):
        return _Cursor([row for row in self.rows if _matches(row, query or {})], projection)

    async def count_documents(self, query=None):
        return len([row for row in self.rows if _matches(row, query or {})])


class _FakeDB:
    def __init__(self):
        self.subscriptions = _Collection([])
        self.barns = _Collection([])

    def __getitem__(self, name):
        return getattr(self, name)


import pytest  # noqa: E402
from audit_test_support import fake_audit_store  # noqa: E402


@pytest.fixture(autouse=True)
def _acknowledging_audit_store(monkeypatch):
    """P01-E2 (D-08a): the dunning view is a fail-closed read; its access row must be
    acknowledged before the page is answered, so the fake app gets an in-memory store."""
    return fake_audit_store(monkeypatch)


def _client(user: Dict[str, Any], db: _FakeDB):
    async def get_current_user():
        return dict(user)

    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=get_current_user), prefix="/api")
    return TestClient(app)


def _sub_row(**overrides):
    row = {
        "_id": "oid_sub_dunning_admin_1",  # real Mongo auto-assigns this; the
        "id": "sub_dunning_admin_1",       # fake DB does not, so it's set explicitly.
        "stripe_subscription_id": "sub_dunning_admin_1",
        "barn_id": "barn-1",
        "status": "past_due",
        "dunning_stage": dunning.STAGE_WARNING,
        "dunning_started_at": "2026-08-01T00:00:00+00:00",
        "dunning_last_transition_at": "2026-08-01T00:00:00+00:00",
        "dunning_fee_cents": None,
    }
    row.update(overrides)
    return row


def test_dunning_view_requires_platform_role():
    db = _FakeDB()
    client = _client({"id": "u", "role": "barn_manager"}, db)
    r = client.get("/api/admin/portal/dunning")
    assert r.status_code == 403


def test_dunning_view_blocks_support_admin():
    """Decision 2a's billing-tab role gate applies here too, same as
    payments/billing-events."""
    db = _FakeDB()
    client = _client({"id": "u", "platform_role": "support_admin", "_privileged_session": proven_verdict()}, db)
    r = client.get("/api/admin/portal/dunning")
    assert r.status_code == 403


def test_dunning_view_lists_mid_dunning_subscriptions():
    db = _FakeDB()
    db.subscriptions.rows.append(_sub_row())
    db.subscriptions.rows.append(_sub_row(
        _id="oid_sub_dunning_admin_2", id="sub_dunning_admin_2", stripe_subscription_id="sub_dunning_admin_2",
        barn_id="barn-2", dunning_stage=dunning.STAGE_RESTRICTED,
        dunning_fee_cents=dunning.REINSTATEMENT_FEE_CENTS,
    ))
    db.subscriptions.rows.append(_sub_row(
        id="sub_active", stripe_subscription_id="sub_active",
        barn_id="barn-3", status="active", dunning_stage=dunning.STAGE_NONE,
    ))
    db.barns.rows.append({"id": "barn-1", "name": "Barn One"})
    db.barns.rows.append({"id": "barn-2", "name": "Barn Two"})
    client = _client({"id": "u", "platform_role": "billing_admin", "_privileged_session": proven_verdict()}, db)

    r = client.get("/api/admin/portal/dunning")

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 2  # the active/none-stage sub is excluded
    assert body["stage_counts"][dunning.STAGE_WARNING] == 1
    assert body["stage_counts"][dunning.STAGE_RESTRICTED] == 1
    assert body["stage_counts"][dunning.STAGE_SUSPENDED] == 0
    facility_names = {row["facility_name"] for row in body["items"]}
    assert facility_names == {"Barn One", "Barn Two"}
    # No raw Stripe-shaped subscription id anywhere in the response.
    for row in body["items"]:
        assert "id" not in row
        assert "stripe_subscription_id" not in row
        assert row.get("admin_ref")


def test_dunning_view_filters_by_stage():
    db = _FakeDB()
    db.subscriptions.rows.append(_sub_row())
    db.subscriptions.rows.append(_sub_row(
        _id="oid_sub_dunning_admin_2", id="sub_dunning_admin_2", stripe_subscription_id="sub_dunning_admin_2",
        barn_id="barn-2", dunning_stage=dunning.STAGE_RESTRICTED,
    ))
    client = _client({"id": "u", "platform_role": "billing_admin", "_privileged_session": proven_verdict()}, db)

    r = client.get(f"/api/admin/portal/dunning?stage={dunning.STAGE_RESTRICTED}")

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 1
    assert len(body["items"]) == 1
