"""Role-scoping audit, batch 1 (2 Oct 2026). docs/ROLE_SCOPING_AUDIT_2026-10-02.md.

X1 to X4: routes that reach every barn answer to platform roles, never to a
barn's own ``admin``. A0: an account awaiting review (or rejected) holds none
of its role's powers. Finding 1: a horse edit is for management, a trainer or
the horse's owner, on named fields, and never changes ownership. Finding 10:
invoice issue remains for barn staff; scoped delegates may prepare drafts.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Dict

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from privileged_session_support import proven_verdict  # noqa: E402  (P01-D: the verdict the auth layer attaches)

os.environ.setdefault("MONGO_URL", "mongodb" + "://127.0.0.1:27017/?serverSelectionTimeoutMS=3000")
os.environ.setdefault("DB_NAME", "test_database")
BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from test_barn_invoice_payments import _FakeDB  # noqa: E402
from test_removed_custodian_fence import MANAGER, OWNER, _client as _horse_client, _db as _horse_db  # noqa: E402
from core import auth as core_auth  # noqa: E402
from routes import admin as admin_routes  # noqa: E402
from routes import admin_billing, admin_review, subscription_emails  # noqa: E402

BARN_ADMIN = {"id": "adm-1", "role": "admin", "barn_id": "barn-1", "email": "a@x.test"}
SUPER = {**BARN_ADMIN, "id": "plat-1", "platform_role": "super_admin", "_privileged_session": proven_verdict()}
BILLING = {**BARN_ADMIN, "id": "plat-2", "platform_role": "billing_admin", "_privileged_session": proven_verdict()}
SUPPORT = {**BARN_ADMIN, "id": "plat-3", "platform_role": "support_admin", "_privileged_session": proven_verdict()}


@pytest.fixture(autouse=True)
def _quiet_audit(monkeypatch):
    async def record(**kwargs):
        return None
    monkeypatch.setattr("core.audit.record", record)
    monkeypatch.setattr("core.audit.record_denial", lambda *a, **k: None)

    # G1e: the admin billing reads write a required access row; these tests are about role scoping
    async def record_required(**kwargs):
        return {"id": "audit-1", **kwargs}
    monkeypatch.setattr("core.audit.record_required", record_required)


def _client(user: Dict[str, Any], db=None) -> TestClient:
    db = db or _FakeDB()

    async def get_current_user():
        return dict(user)

    async def track(*_a, **_k):
        return None

    async def run_seed(_db):
        return {}

    app = FastAPI()
    app.include_router(admin_billing.build_router(db=db, get_current_user=get_current_user), prefix="/api")
    app.include_router(admin_review.build_router(db=db, get_current_user=get_current_user), prefix="/api")
    app.include_router(subscription_emails.build_router(db=db, get_current_user=get_current_user), prefix="/api")
    app.include_router(admin_routes.build_router(db=db, get_current_user=get_current_user, track=track, run_seed=run_seed), prefix="/api")
    return TestClient(app)


CROSS_BARN_ROUTES = [
    ("get", "/api/admin/billing/overview", None),
    ("get", "/api/admin/billing/subscriptions", None),
    ("get", "/api/admin/billing/subscriptions/sub-1", None),
    ("get", "/api/admin/billing/stuck-events", None),
    ("get", "/api/admin/billing/stuck-emails", None),
    ("get", "/api/admin/barns", None),
    ("post", "/api/admin/subscriptions/email-pass", None),
    ("get", "/api/admin/review-queue", None),
    ("get", "/api/admin/review-queue/history", None),
    ("post", "/api/admin/review-queue/u-1/approve", None),
    ("post", "/api/admin/review-queue/u-1/reject", {"reason": "test"}),
    ("post", "/api/admin/tenant-reset", {"confirm": "RESET", "scope": "all_setup_data"}),
]


@pytest.mark.parametrize("method,path,body", CROSS_BARN_ROUTES)
def test_a_barn_admin_is_refused_on_every_cross_barn_route(method, path, body):
    db = _FakeDB()
    db.barn_profile.rows.append({"id": "bp-1", "barn_id": "barn-2"})
    client = _client(BARN_ADMIN, db)
    r = getattr(client, method)(path, **({"json": body} if body is not None else {}))
    assert r.status_code == 403, (path, r.status_code, r.text)
    assert "latform" in r.json()["detail"]
    assert len(db.barn_profile.rows) == 1


def test_the_review_queue_opens_to_review_roles_and_never_returns_secret_fields():
    db = _FakeDB()
    db.users.rows.append({"id": "u-1", "email": "p@x.test", "role": "trainer", "role_status": "pending_review",
                          "signup_source": "marketplace", "password_hash": "x", "totp_secret": "y",
                          "created_at": "2026-10-01T00:00:00+00:00"})
    assert _client(BILLING, db).get("/api/admin/review-queue").status_code == 403
    r = _client(SUPPORT, db).get("/api/admin/review-queue")
    assert r.status_code == 200
    src = (BACKEND / "routes" / "admin_review.py").read_text()
    assert '"password_hash": 0}' not in src
    assert src.count("_SAFE_USER_PROJECTION") >= 5


def test_tenant_reset_is_the_super_admins_and_is_refused_in_production(monkeypatch):
    db = _FakeDB()
    db.onboarding_progress.rows.append({"id": "op-1", "barn_id": "barn-2"})
    monkeypatch.setattr(admin_routes, "is_production", lambda: True)
    r = _client(SUPER, db).post("/api/admin/tenant-reset", json={"confirm": "RESET", "scope": "onboarding"})
    assert r.status_code == 403 and "production" in r.json()["detail"]
    assert len(db.onboarding_progress.rows) == 1
    assert _client(BILLING, db).post("/api/admin/tenant-reset", json={"confirm": "RESET", "scope": "onboarding"}).status_code == 403


def test_billing_reads_open_to_platform_billing_roles():
    assert _client(BILLING).get("/api/admin/billing/stuck-emails").status_code == 200


# ---- A0: pending and rejected accounts ------------------------------------

@pytest.mark.parametrize("status", ["pending_review", "rejected", " Pending_Review "])
def test_a_pending_or_rejected_account_is_blocked_outside_the_short_list(status):
    user = {"id": "u", "role": "trainer", "role_status": status}
    for path in ("/api/horses", "/api/riders", "/api/invoices", "/api/messages", "/api/admin/barns", None):
        assert core_auth.pending_account_blocked(user, path) is True, path
    for path in ("/api/auth/me", "/api/auth/logout", "/api/trainer-intake/status", "/api/account/export",
                 "/api/support/tickets", "/api/billing/subscription", "/api/notifications"):
        assert core_auth.pending_account_blocked(user, path) is False, path


def test_an_active_account_is_never_blocked_by_the_pending_rule():
    for status in ("active", "approved", "", None):
        assert core_auth.pending_account_blocked({"role_status": status}, "/api/horses") is False


def test_get_current_user_applies_the_pending_rule_after_the_verification_check():
    src = (BACKEND / "core" / "auth.py").read_text()
    body = src[src.index("async def get_current_user"):]
    assert body.index("user_verification_ok(user)") < body.index("pending_account_blocked(user,") < body.index('user["barn_id"] = resolve_barn_id(user)')
    assert "raise HTTPException(status_code=403, detail=PENDING_REFUSAL)" in body


# ---- Finding 1: horse edits ------------------------------------------------

GROOM = {"id": "groom-1", "role": "groom", "barn_id": "barn-1", "email": "g@x.test"}
OTHER_OWNER = {"id": "owner-2", "role": "horse_owner", "barn_id": "barn-1", "email": "o2@x.test"}
TRAINER = {"id": "tr-1", "role": "trainer", "barn_id": "barn-1", "email": "t@x.test"}


def _horse(db, hid="h-duke"):
    return next(h for h in db.horses.rows if h["id"] == hid)


def test_a_barn_member_who_is_not_management_trainer_or_the_owner_cannot_edit_a_horse():
    db = _horse_db()
    for user in (GROOM, OTHER_OWNER):
        r = _horse_client(db, user).patch("/api/horses/h-duke", json={"stall": "Z-9"})
        assert r.status_code in (403, 404), (user["role"], r.status_code)
    assert _horse(db).get("stall") is None


def test_nobody_changes_ownership_or_an_unknown_field_through_the_edit_route():
    db = _horse_db()
    for user in (MANAGER, OWNER, TRAINER):
        for body in ({"owner_id": user["id"]}, {"primary_owner_id": user["id"]}, {"barn_id": "barn-9", "owner_id": "x"},
                     {"horse_ledger_removed_custodians": []}, {"anything_else": 1}):
            r = _horse_client(db, user).patch("/api/horses/h-duke", json=body)
            assert r.status_code == 422, (user["role"], body, r.status_code)
    assert _horse(db)["owner_id"] == "owner-1" and _horse(db)["barn_id"] == "barn-1"


def test_the_owner_and_a_trainer_edit_descriptive_fields_and_only_management_assigns():
    db = _horse_db()
    assert _horse_client(db, OWNER).patch("/api/horses/h-duke", json={"color": "bay", "stall": "A-1"}).status_code == 200
    assert _horse(db)["color"] == "bay"
    assert _horse_client(db, TRAINER).patch("/api/horses/h-duke", json={"training_goals": "flatwork"}).status_code == 200
    for user in (OWNER, TRAINER):
        assert _horse_client(db, user).patch("/api/horses/h-duke", json={"trainer_id": "tr-1"}).status_code == 422
    assert _horse_client(db, MANAGER).patch("/api/horses/h-duke", json={"trainer_id": "tr-1", "status": "active"}).status_code == 200
    assert _horse(db)["trainer_id"] == "tr-1"


# ---- Finding 10: invoice creation -----------------------------------------

def test_invoice_creation_checks_current_draft_authority_before_business_records(monkeypatch):
    from unittest.mock import AsyncMock
    from fastapi import HTTPException
    from core import billing_draft_preparation
    from core.helpers import clean, new_id
    from routes.billing import build_router

    class NoBusinessReads:
        def __getattr__(self, name):
            raise AssertionError(f"Unauthorized invoice creation touched {name}")

    db = NoBusinessReads()
    denied = AsyncMock(side_effect=HTTPException(403, "Current draft authority required"))
    monkeypatch.setattr(billing_draft_preparation, "require", denied)

    async def current_user():
        return dict(OWNER)

    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=current_user,
                                   list_collection=None, clean=clean, new_id=new_id), prefix="/api")
    result = TestClient(app).post("/api/invoices", json={
        "status": "draft", "owner_id": OWNER["id"],
        "items": [{"description": "Synthetic service", "quantity": 1, "unit_amount": 25}],
    })
    assert result.status_code == 403
    denied.assert_awaited_once_with(db, OWNER)


# ---- The reachable surfaces -------------------------------------------------

def test_the_legacy_admin_pages_redirect_and_the_reset_panel_is_the_super_admins():
    app_js = (ROOT / "frontend" / "src" / "App.js").read_text()
    assert '<Route path="/admin/review-queue" element={<Navigate to="/admin/portal/approvals" replace />} />' in app_js
    assert '<Route path="/admin/billing" element={<Navigate to="/admin/portal/billing" replace />} />' in app_js
    assert "AdminBillingDashboard" not in app_js and "AdminReviewQueue" not in app_js
    settings = (ROOT / "frontend" / "src" / "pages" / "Settings.jsx").read_text()
    assert 'user?.platform_role === "super_admin" && (' in settings


# ---- F-30 follow-ups (Cowork's production sizing read, 2 Oct 2026) ---------

def test_a_marketplace_signup_with_no_role_status_is_pending_and_an_invited_account_is_not():
    damaged = {"id": "u", "role": "trainer", "signup_source": "marketplace"}
    assert core_auth.pending_account_blocked(damaged, "/api/horses") is True
    assert core_auth.pending_account_blocked(damaged, "/api/auth/me") is False
    assert core_auth.pending_account_blocked({"id": "u", "role": "trainer"}, "/api/horses") is False  # invited: no field
    assert core_auth.pending_account_blocked({"id": "u", "role": "horse_owner", "signup_source": "marketplace"}, "/api/horses") is False
    assert core_auth.pending_account_blocked({**damaged, "role_status": "approved"}, "/api/horses") is False


def test_a_review_decision_is_written_to_the_audit_log(monkeypatch):
    seen = []

    async def record(**kwargs):
        seen.append(kwargs)
    monkeypatch.setattr("core.audit.record", record)
    from test_owner_sees_everything import _RichDB
    db = _RichDB()
    db.users.rows += [
        {"id": "u-1", "role": "trainer", "barn_id": "primary", "role_status": "pending_review"},
        {"id": "u-2", "role": "barn_owner", "barn_id": "primary", "role_status": "pending_review"},
    ]
    client = _client(SUPPORT, db)
    assert client.post("/api/admin/review-queue/u-1/approve").status_code == 200
    assert client.post("/api/admin/review-queue/u-2/reject", json={"reason": "duplicate"}).status_code == 200
    assert [(r["action"], r["resource_id"], r["barn_id"]) for r in seen] == [
        ("admin.review_queue.approved", "u-1", "primary"), ("admin.review_queue.rejected", "u-2", "primary")]


def test_a_system_audit_row_belongs_to_no_barn():
    from core import audit as core_audit
    assert core_audit.build_entry(action="retention.dry_run_completed")["barn_id"] == "platform"
    assert core_audit.build_entry(action="x", user={"id": "u", "barn_id": "barn-7"})["barn_id"] == "barn-7"
    assert core_audit.build_entry(action="x", barn_id="barn-9")["barn_id"] == "barn-9"

