"""P01-A (ADM-002): Assist user reads exclude secrets at the query (SR-01).

SR-01 (FD-2026-09-24-32): secret fields are excluded at the query, never
post-filtered. core/platform_assist.py reads users in four places (search,
account, horse trainer, facility members) and once through
horse_ledger_grants.horse_owner_user. These tests pin, in this order of
strength:

1. Query level (QL-1..QL-6): a recording collection captures the projection
   each user read sends. Every one must be inclusion-only with ``_id: 0`` and
   name none of USER_SECRET_FIELDS / SENSITIVE_KEYS. The fake used elsewhere
   ignores projections, so a response check alone could hide a full-row read.
2. Server level: against a real MongoDB (local, or the CI service), a pymongo
   command listener captures the ``find`` commands that reach the server.
3. Response and log level: no sentinel value appears in any Assist response,
   audit payload or log line, and the support fields are still there.
4. Defence in depth: scrub() alone removes every secret even from a full row.

Fixtures are synthetic; secret values are obvious SENTINEL-* markers.
"""
from __future__ import annotations

import asyncio
import copy
import logging
import os
import sys
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from privileged_session_support import proven_verdict  # noqa: E402  (P01-D: the verdict the auth layer attaches)

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017/test")
os.environ.setdefault("DB_NAME", "equinesync_test")

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from test_owner_sees_everything import _RichDB  # noqa: E402

from core import platform_assist as assist  # noqa: E402
from core.helpers import USER_SECRET_FIELDS  # noqa: E402
from core import audit as audit_mod  # noqa: E402
from routes.admin_portal import build_router  # noqa: E402

FORBIDDEN = (set(USER_SECRET_FIELDS) | set(assist.SENSITIVE_KEYS)) - {"_id"}
# P01-I (F-P01A-1) added exactly one field, minor_status, so horse_view can classify a minor owner's record.
OWNER_LOOKUP_PROJECTION = {"_id": 0, "id": 1, "role": 1, "barn_id": 1, "email": 1, "full_name": 1,
                           "minor_status": 1}

SUPPORT = {"id": "fx-p-sup", "role": "horse_owner", "platform_role": "support_admin", "_privileged_session": proven_verdict(), "barn_id": "fx-b-hq",
           "email": "support@fixtures.equinesync.invalid", "full_name": "Fixture Support"}

SECRET_USER = {
    "id": "fx-u-secret", "email": "secret@fixtures.equinesync.invalid", "full_name": "Fixture Secret",
    "role": "trainer", "role_status": "active", "barn_id": "fx-b-1", "account_status": "active",
    "email_verified": True, "workspace": "barn", "minor_status": "adult", "mfa_enabled": True,
    "created_at": "2026-10-01T00:00:00+00:00", "last_login_at": "2026-10-12T00:00:00+00:00",
    "profile": {"notes": "billing cus_1234567890abcdef on file"},
    "password_hash": "SENTINEL-password_hash-DO-NOT-RETURN",
    "mfa_secret": "SENTINEL-mfa_secret-DO-NOT-RETURN",
    "mfa_pending_secret": "SENTINEL-mfa_pending_secret-DO-NOT-RETURN",
    "mfa_recovery_hashes": ["SENTINEL-mfa_recovery_hashes-DO-NOT-RETURN"],
    "mfa_trusted_devices": [{"hash": "SENTINEL-trusted-device-hash-DO-NOT-RETURN", "label": "Fixture phone"}],
    "session_version": "SENTINEL-session_version-DO-NOT-RETURN",
    "refresh_tokens": ["SENTINEL-refresh_tokens-DO-NOT-RETURN"],
}
OWNER = {"id": "fx-u-owner", "email": "owner@fixtures.equinesync.invalid", "full_name": "Fixture Owner",
         "role": "horse_owner", "barn_id": "fx-b-1", "minor_status": "adult",
         "password_hash": "SENTINEL-owner-password_hash-DO-NOT-RETURN",
         "mfa_recovery_hashes": ["SENTINEL-owner-mfa_recovery_hashes-DO-NOT-RETURN"]}
BARN = {"id": "fx-b-1", "name": "Fixture Barn", "status": "active", "subscription_id": "sub_1234567890abcdef",
        "webhook_secret_hint": "not a user field"}
HORSE = {"id": "fx-h-1", "barn_id": "fx-b-1", "name": "Fixture Horse", "primary_owner_id": "fx-u-owner",
         "trainer_id": "fx-u-secret"}
SUBSCRIPTION = {"id": "sub_fx_1", "barn_id": "fx-b-1", "status": "active", "plan_tier_code": "fx_plan_1",
                "billing_cycle": "monthly", "stripe_subscription_id": "sub_1234567890abcdef",
                "stripe_customer_id": "cus_1234567890abcdef"}

SENTINEL = "SENTINEL-"


def _project(row: Dict[str, Any], projection: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Apply a projection with MongoDB's semantics: none = whole row; inclusion keeps the
    named fields; exclusion (including ``{"_id": 0}`` alone) drops the named fields."""
    if not projection:
        return copy.deepcopy(row)
    included = {k for k, v in projection.items() if v and k != "_id"}
    if included:
        return {k: copy.deepcopy(v) for k, v in row.items() if k in included}
    excluded = {k for k, v in projection.items() if not v}
    return {k: copy.deepcopy(v) for k, v in row.items() if k not in excluded}


class _Rec:
    """Wraps a fake collection: records (filter, projection) and applies the projection."""

    def __init__(self, inner, log: List[Tuple[str, str, Any, Any]]):
        self._inner = inner
        self._log = log

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def find(self, query=None, projection=None):
        self._log.append((self._inner.name, "find", query, projection))
        cursor = self._inner.find(query, projection)
        cursor.rows = [_project(r, projection) for r in cursor.rows]
        return cursor

    async def find_one(self, query, projection=None):
        self._log.append((self._inner.name, "find_one", query, projection))
        row = await self._inner.find_one(query, projection)
        return None if row is None else _project(row, projection)


def _db(record: bool = True):
    db = _RichDB()
    db.users.rows += [dict(SUPPORT), copy.deepcopy(SECRET_USER), copy.deepcopy(OWNER)]
    db.barns.rows.append(dict(BARN))
    db.horses.rows.append(dict(HORSE))
    db.subscriptions.rows.append(dict(SUBSCRIPTION))
    db.support_tickets.rows.append({"id": "t-1", "barn_id": "fx-b-1", "status": "open", "title": "help"})
    log: List[Tuple[str, str, Any, Any]] = []
    if record:
        colls = object.__getattribute__(db, "_colls")
        for name in ("users", "barns", "subscriptions"):
            colls[name] = _Rec(colls[name], log)
    return db, log


def _user_projections(log) -> List[Any]:
    return [proj for coll, _op, _q, proj in log if coll == "users"]


def _assert_safe_projection(proj: Any) -> None:
    assert isinstance(proj, dict) and proj, f"QL-6: projection must not be empty or None: {proj!r}"
    assert proj.get("_id") == 0, proj
    included = [k for k in proj if k != "_id"]
    # {"_id": 0} alone means every field but _id: a full-row read.
    assert included, f"QL-6: projection must name at least one field: {proj!r}"
    assert all(proj[k] == 1 for k in included), f"inclusion-only required: {proj!r}"
    assert not FORBIDDEN.intersection(proj), sorted(FORBIDDEN.intersection(proj))


# ---------------------------------------------------------------------------
# 1. Query level
# ---------------------------------------------------------------------------

def test_ql1_search_reads_users_with_the_summary_projection():
    db, log = _db()
    rows = asyncio.run(assist.search_accounts(db, "Fixture Secret"))
    projs = _user_projections(log)
    assert projs and all(p == assist.SUMMARY_PROJECTION for p in projs)
    for p in projs:
        _assert_safe_projection(p)
    assert rows and rows[0]["id"] == "fx-u-secret" and SENTINEL not in repr(rows)


def test_ql2_account_view_reads_the_user_with_the_account_projection():
    db, log = _db()
    view = asyncio.run(assist.account_view(db, "fx-u-secret"))
    projs = _user_projections(log)
    assert projs == [assist.ACCOUNT_PROJECTION]
    _assert_safe_projection(projs[0])
    assert SENTINEL not in repr(view)


def test_ql3_horse_view_reads_the_trainer_with_the_summary_projection():
    db, log = _db()
    view = asyncio.run(assist.horse_view(db, "fx-h-1"))
    trainer_reads = [proj for coll, _op, q, proj in log if coll == "users" and q == {"id": "fx-u-secret"}]
    assert trainer_reads == [assist.SUMMARY_PROJECTION]
    for p in _user_projections(log):
        _assert_safe_projection(p)
    assert view["trainer"]["id"] == "fx-u-secret" and SENTINEL not in repr(view)


def test_ql4_facility_view_reads_members_with_the_member_projection():
    db, log = _db()
    view = asyncio.run(assist.facility_view(db, "fx-b-1"))
    assert _user_projections(log) == [assist.MEMBER_PROJECTION]
    _assert_safe_projection(assist.MEMBER_PROJECTION)
    barn_and_sub = [proj for coll, _op, _q, proj in log if coll in ("barns", "subscriptions")]
    assert barn_and_sub == [assist.BARN_PROJECTION, assist.SUBSCRIPTION_PROJECTION]
    assert {m["id"] for m in view["members"]} == {"fx-u-secret", "fx-u-owner"}
    assert SENTINEL not in repr(view)
    assert "subscription_id" not in view["facility"] and "webhook_secret_hint" not in view["facility"]
    assert view["subscription_source"]["billing_provider"] == "stripe"  # provider fields survive the projection


def test_ql5_owner_lookup_projection_is_preserved_unchanged():
    """The shared owner lookup sends exactly the expected inclusion list (P01-A list plus P01-I's minor_status)."""
    db, log = _db()
    asyncio.run(assist.horse_view(db, "fx-h-1"))
    owner_reads = [proj for coll, _op, q, proj in log if coll == "users" and q == {"id": "fx-u-owner"}]
    assert owner_reads == [OWNER_LOOKUP_PROJECTION]
    _assert_safe_projection(owner_reads[0])


def test_ql6_every_assist_projection_constant_is_safe_and_the_builder_refuses_unsafe_lists():
    for proj in (assist.SUMMARY_PROJECTION, assist.ACCOUNT_PROJECTION, assist.MEMBER_PROJECTION,
                 assist.BARN_PROJECTION, assist.SUBSCRIPTION_PROJECTION):
        _assert_safe_projection(proj)
    for field in sorted(FORBIDDEN):
        with pytest.raises(RuntimeError):
            assist._inclusion(("id", field))
    with pytest.raises(RuntimeError):
        assist._inclusion(())


# ---------------------------------------------------------------------------
# 3. Response and log level, through the real admin-portal router
# ---------------------------------------------------------------------------

@pytest.fixture
def _captured_audit(monkeypatch):
    captured = []

    async def record(**kwargs):
        captured.append(kwargs)

    # P01-E (D-08): the Assist customer-data reads use the fail-closed tier;
    # capture it in the same shape so the assertions below see every read.
    async def record_required(**kwargs):
        captured.append(kwargs)
        kwargs.pop("_db", None)
        kwargs.pop("entry_id", None)  # P01-E2 (R-487-01): a durable action's deterministic row id
        return audit_mod.build_entry(**kwargs)

    monkeypatch.setattr("core.audit.record", record)
    monkeypatch.setattr("core.audit.record_required", record_required)
    return captured


def _client(db) -> TestClient:
    async def get_current_user():
        return dict(SUPPORT)

    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=get_current_user), prefix="/api")
    return TestClient(app)


@pytest.mark.parametrize("record", [True, False], ids=["projection-applied", "projection-ignored-scrub-only"])
def test_responses_audit_and_logs_carry_no_secret_and_keep_support_fields(record, _captured_audit, caplog):
    db, _log = _db(record=record)
    c = _client(db)
    caplog.set_level(logging.DEBUG)
    bodies = {
        "search": c.get("/api/admin/portal/assist/search?q=Fixture"),
        "account": c.get("/api/admin/portal/assist/accounts/fx-u-secret?reason=ticket%20FX-T-NEW"),
        "horse": c.get("/api/admin/portal/assist/horses/fx-h-1?reason=ticket%20FX-T-NEW"),
        "facility": c.get("/api/admin/portal/assist/facilities/fx-b-1?reason=ticket%20FX-T-NEW"),
    }
    for name, r in bodies.items():
        assert r.status_code == 200, (name, r.text)
        assert SENTINEL not in r.text, name
    assert SENTINEL not in repr(_captured_audit)
    assert SENTINEL not in caplog.text
    account = bodies["account"].json()
    user = account["user"]
    for field in ("id", "email", "role", "role_status", "account_status", "email_verified", "minor_status",
                  "mfa_enabled", "profile"):
        assert field in user, field
    assert not set(user).intersection(FORBIDDEN | {"session_version", "mfa_trusted_devices"})
    assert user["profile"]["notes"] == "billing [stripe_id_redacted] on file"
    for key in ("memberships", "horses", "support_tickets", "recent_audit"):
        assert key in account


def test_reason_is_still_required_and_customers_are_still_refused(_captured_audit):
    db, _log = _db()
    assert _client(db).get("/api/admin/portal/assist/accounts/fx-u-secret").status_code == 422

    async def customer():
        return {"id": "fx-u-owner", "role": "horse_owner", "barn_id": "fx-b-1"}

    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=customer), prefix="/api")
    r = TestClient(app).get("/api/admin/portal/assist/accounts/fx-u-secret?reason=ticket%20FX-T-NEW")
    assert r.status_code == 403


# ---------------------------------------------------------------------------
# 4. Defence in depth
# ---------------------------------------------------------------------------

def test_scrub_alone_removes_every_user_secret_at_any_depth():
    cleaned = assist.scrub({"user": copy.deepcopy(SECRET_USER), "nested": [{"deep": copy.deepcopy(SECRET_USER)}]})
    assert SENTINEL not in repr(cleaned)
    assert cleaned["user"]["profile"]["notes"] == "billing [stripe_id_redacted] on file"


# ---------------------------------------------------------------------------
# 2. Server level (real MongoDB; skipped locally without one, fails in CI)
# ---------------------------------------------------------------------------

def test_projections_reach_the_server_and_mongodb_returns_no_secret(_require_mongo, _captured_audit):
    from motor.motor_asyncio import AsyncIOMotorClient
    from pymongo import monitoring

    class Listener(monitoring.CommandListener):
        def __init__(self):
            self.finds: List[Dict[str, Any]] = []

        def started(self, event):
            if event.command_name == "find":
                self.finds.append({"collection": event.command.get("find"),
                                   "filter": dict(event.command.get("filter") or {}),
                                   "projection": dict(event.command.get("projection") or {})})

        def succeeded(self, event):
            pass

        def failed(self, event):
            pass

    async def run():
        listener = Listener()
        client = AsyncIOMotorClient(os.environ.get("MONGO_URL", "mongodb://localhost:27017"),
                                    serverSelectionTimeoutMS=5000, event_listeners=[listener])
        name = f"equinesync_test_p01a_{uuid.uuid4().hex[:8]}"
        mdb = client[name]
        try:
            await mdb.users.insert_many([dict(SUPPORT), copy.deepcopy(SECRET_USER), copy.deepcopy(OWNER)])
            await mdb.barns.insert_one(dict(BARN))
            await mdb.horses.insert_one(dict(HORSE))
            await mdb.subscriptions.insert_one(dict(SUBSCRIPTION))
            listener.finds.clear()
            views = [await assist.search_accounts(mdb, "Fixture Secret"),
                     await assist.account_view(mdb, "fx-u-secret"),
                     await assist.horse_view(mdb, "fx-h-1"),
                     await assist.facility_view(mdb, "fx-b-1")]
            raw = await mdb.users.find_one({"id": "fx-u-secret"}, assist.ACCOUNT_PROJECTION)
            return listener.finds, views, raw
        finally:
            await client.drop_database(name)
            client.close()

    finds, views, raw = asyncio.run(run())
    user_finds = [f for f in finds if f["collection"] == "users"]
    assert len(user_finds) >= 5, user_finds  # search, account, owner, trainer, members (+ the raw check)
    for f in user_finds:
        _assert_safe_projection(f["projection"])
    assert OWNER_LOOKUP_PROJECTION in [f["projection"] for f in user_finds]
    assert raw and SENTINEL not in repr(raw) and not set(raw).intersection(FORBIDDEN)
    assert SENTINEL not in repr(views)
