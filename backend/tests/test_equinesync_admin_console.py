"""FD-2026-09-09-31 — the EquineSync admin surface.

Founder decision, 10 Sep 2026: EquineSync employees and the founder can
reach any account and any information on the platform to assist users,
gain detailed insight into each feature's function and usability, and
resolve issues; "Admin" means an EquineSync employee (platform role) and
"Barn Admin" means a client facility administrator, named distinctly
everywhere. These tests pin core/platform_assist.py and
routes/admin_portal/assist.py through the real admin-portal router:
platform-role gating, the required reason, the audit entry on every read,
cross-tenant reach, secret stripping, the minor-data flag, the feature
usability report, and the naming split on both sides.

Fake DB (the widened launch-migrations harness), no Mongo, no network.
"""
from __future__ import annotations

import asyncio
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from privileged_session_support import proven_verdict  # noqa: E402  (P01-D: the verdict the auth layer attaches)

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017/test")
os.environ.setdefault("DB_NAME", "equinesync_test")

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
if str(BACKEND / "tests") not in sys.path:
    sys.path.insert(0, str(BACKEND / "tests"))

from test_owner_sees_everything import _RichDB  # noqa: E402

from core import platform_assist as assist  # noqa: E402
from core.constants import ROLE_LABELS  # noqa: E402
from core.rf4_feature_completion_certification import FEATURE_MODULE_CLASSIFICATIONS  # noqa: E402
from core import audit as audit_mod  # noqa: E402
from routes.admin_portal import build_router  # noqa: E402
from routes.admin_portal._helpers import SECTION_CAPABILITIES  # noqa: E402

NOW = datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc)


def _iso(days_ago: float) -> str:
    return (NOW - timedelta(days=days_ago)).isoformat()


SUPPORT = {"id": "es-support", "role": "horse_owner", "platform_role": "support_admin", "_privileged_session": proven_verdict(), "barn_id": "barn-1",
           "email": "support@equinesync.test", "full_name": "Sam Support"}
PLATFORM = {**SUPPORT, "id": "es-platform", "platform_role": "platform_admin", "_privileged_session": proven_verdict(), "email": "p@equinesync.test"}
SUPER = {**SUPPORT, "id": "es-super", "platform_role": "super_admin", "_privileged_session": proven_verdict(), "email": "s@equinesync.test"}
AUDITOR = {**SUPPORT, "id": "es-auditor", "platform_role": "read_only_auditor", "_privileged_session": proven_verdict(), "email": "a@equinesync.test"}
BILLING = {**SUPPORT, "id": "es-billing", "platform_role": "billing_admin", "_privileged_session": proven_verdict(), "email": "b@equinesync.test"}
BARN_ADMIN = {"id": "barn-admin-2", "role": "admin", "barn_id": "barn-2", "email": "ba@x.test", "full_name": "Ada"}
OWNER = {"id": "owner-2", "role": "horse_owner", "barn_id": "barn-2", "email": "olive@x.test", "full_name": "Olive",
         "password_hash": "$2b$12$secret", "refresh_tokens": ["rt_abc"], "minor_status": "adult",
         "profile": {"notes": "billing cus_1234567890abcdef on file"}}
MINOR_RIDER = {"id": "rider-3", "role": "rider", "barn_id": "barn-3", "email": "kid@x.test", "full_name": "Kit",
               "minor_status": "minor_13_to_17"}


def _db() -> _RichDB:
    db = _RichDB()
    db.users.rows += [dict(u) for u in (SUPPORT, PLATFORM, SUPER, AUDITOR, BILLING, BARN_ADMIN, OWNER, MINOR_RIDER)]
    db.barns.rows += [{"id": "barn-1", "name": "EquineSync HQ"},
                      {"id": "barn-2", "name": "Willow Barn", "subscription_id": "sub_1234567890abcdef",
                       "subscription_status": "active"},
                      {"id": "barn-3", "name": "Far Hills"}]
    db.account_memberships.rows.append({"id": "am-1", "user_id": "owner-2", "account_type": "individual_owner",
                                        "barn_id": None, "membership_status": "active"})
    db.horses.rows += [
        {"id": "h-bella", "barn_id": "barn-2", "name": "Bella", "primary_owner_id": "owner-2", "trainer_id": "trainer-2",
         "insurance": "Acme 123", "microchip_number": "985112004444"},
        {"id": "h-far", "barn_id": "barn-3", "name": "Far Horse", "owner_id": "someone-else",
         "ledger_viewer_user_ids": ["owner-2"], "rider_user_ids": ["rider-3"]},
    ]
    db.farrier_history.rows.append({"id": "fh-1", "horse_id": "h-bella", "date": "2026-08-01",
                                    "notes": "Repeated abscess; foundering history"})
    db.horse_access_grants.rows += [
        {"id": "hlg-1", "horse_id": "h-far", "grant_type": "ledger_view", "category": "prospective_buyer",
         "grantee_user_id": "owner-2", "granted_by_user_id": "someone-else", "status": "active"},
        {"id": "hlg-2", "horse_id": "h-bella", "grant_type": "ledger_view", "category": "provider",
         "grantee_user_id": "vet-9", "granted_by_user_id": "owner-2", "status": "active"},
    ]
    db.provider_invoices.rows.append({"id": "inv-1", "owner_user_id": "owner-2", "provider_user_id": "vet-9",
                                      "status": "due", "amount_cents": 18000,
                                      "stripe_note": "pi_1234567890abcdef pending"})
    db.support_tickets.rows += [
        {"id": "t-1", "user_id": "owner-2", "barn_id": "barn-2", "status": "open", "category": "payments",
         "title": "Invoice will not pay"},
        {"id": "t-2", "user_id": "rider-3", "barn_id": "barn-3", "status": "resolved", "category": "farrier-history",
         "title": "old"},
        {"id": "t-3", "user_id": "barn-admin-2", "barn_id": "barn-2", "status": "open", "feature": "farrier-history",
         "title": "Farrier history missing a visit"},
    ]
    db.notifications.rows += [{"id": "n-1", "user_id": "owner-2"}, {"id": "n-2", "user_id": "owner-2"}]
    db.audit_log.rows += [
        {"id": "a-1", "ts": _iso(1), "action": "payment.captured", "outcome": "success", "actor_user_id": "owner-2"},
        {"id": "a-2", "ts": _iso(2), "action": "provider_invoice.created", "outcome": "success", "resource_id": "owner-2"},
        {"id": "a-3", "ts": _iso(3), "action": "payment.refused", "outcome": "denied", "actor_user_id": "owner-2"},
        {"id": "a-4", "ts": _iso(60), "action": "payment.captured", "outcome": "success"},  # outside the window
        {"id": "a-5", "ts": _iso(5), "action": "farrier.visit_logged", "outcome": "success"},
        {"id": "a-6", "ts": _iso(0.5), "action": "auth.login.success", "outcome": "success", "actor_user_id": "owner-2"},
    ]
    return db


def _client(db, user: Dict[str, Any]) -> TestClient:
    async def get_current_user():
        return dict(user)

    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=get_current_user), prefix="/api")
    return TestClient(app)


@pytest.fixture(autouse=True)
def _quiet_audit(monkeypatch):
    captured = []

    async def record(**kwargs):
        captured.append(kwargs)

    # P01-E (D-08): the Assist customer-data reads use the fail-closed tier;
    # capture it in the same shape so _assist_reads sees every read.
    async def record_required(**kwargs):
        captured.append(kwargs)
        kwargs.pop("_db", None)
        kwargs.pop("entry_id", None)  # P01-E2 (R-487-01): a durable action's deterministic row id
        return audit_mod.build_entry(**kwargs)

    monkeypatch.setattr("core.audit.record", record)
    monkeypatch.setattr("core.audit.record_required", record_required)
    return captured


def _assist_reads(captured):
    return [c for c in captured if c["action"].startswith("admin.assist.read.")]


# ---------------------------------------------------------------------------
# Gating and the required reason
# ---------------------------------------------------------------------------

def test_assist_reads_need_a_platform_role_and_a_reason_and_are_audited(_quiet_audit):
    db = _db()
    # No platform role, and a client's Barn Admin, get nothing.
    for who in ({"id": "u", "role": "horse_owner", "barn_id": "barn-2"}, BARN_ADMIN):
        c = _client(db, who)
        assert c.get("/api/admin/portal/assist/search?q=olive").status_code == 403
        assert c.get("/api/admin/portal/assist/accounts/owner-2?reason=support%20ticket").status_code == 403
        assert c.get("/api/admin/portal/assist/features").status_code == 403
    # Auditors and billing admins keep their own surfaces: features and naming, not accounts.
    for who in (AUDITOR, BILLING):
        c = _client(db, who)
        assert c.get("/api/admin/portal/assist/accounts/owner-2?reason=support%20ticket").status_code == 403
        assert c.get("/api/admin/portal/assist/search?q=olive").status_code == 403
        assert c.get("/api/admin/portal/assist/features").status_code == 200
        assert c.get("/api/admin/portal/assist/naming").status_code == 200
    # Support work needs a stated reason.
    c = _client(db, SUPPORT)
    r = c.get("/api/admin/portal/assist/accounts/owner-2")
    assert r.status_code == 422 and r.json()["detail"]["code"] == "assist_reason_required"
    assert c.get("/api/admin/portal/assist/accounts/owner-2?reason=hi").status_code == 422
    account_reads = [e for e in _assist_reads(_quiet_audit) if e["action"] == "admin.assist.read.account"]
    assert not account_reads  # refused reads write no assist entry
    for who in (SUPPORT, PLATFORM, SUPER):
        r = _client(db, who).get("/api/admin/portal/assist/accounts/owner-2?reason=Ticket%20t-1%3A%20invoice")
        assert r.status_code == 200, (who["platform_role"], r.text)
    reads = [e for e in _assist_reads(_quiet_audit) if e["action"] == "admin.assist.read.account"]
    assert len(reads) == 3
    entry = reads[0]
    assert entry["action"] == "admin.assist.read.account" and entry["user"]["id"] == "es-support"
    assert entry["resource_type"] == "user" and entry["resource_id"] == "owner-2"
    assert entry["metadata"]["reason"] == "Ticket t-1: invoice"
    assert entry["metadata"]["decision"] == "FD-2026-09-09-31"
    assert entry["metadata"]["operator_platform_role"] == "support_admin"
    assert entry["metadata"]["includes_minor_data"] is False
    # The sidebar follows the same split.
    me = _client(db, SUPPORT).get("/api/admin/portal/me").json()
    assert "assist" in me["sections"] and "features" in me["sections"]
    me = _client(db, AUDITOR).get("/api/admin/portal/me").json()
    assert "assist" not in me["sections"] and "features" in me["sections"]
    assert SECTION_CAPABILITIES["assist"] == list(assist.ASSIST_ROLES)


# ---------------------------------------------------------------------------
# Any account, any horse, any facility, across barns
# ---------------------------------------------------------------------------

def test_assist_reaches_any_account_any_horse_and_any_facility_across_barns(_quiet_audit):
    db = _db()
    c = _client(db, SUPPORT)  # an EquineSync employee whose own barn is barn-1
    found = c.get("/api/admin/portal/assist/search?q=OLIVE").json()
    assert [row["id"] for row in found["items"]] == ["owner-2"] and found["items"][0]["email"] == "olive@x.test"
    assert c.get("/api/admin/portal/assist/search?q=x.test").json()["count"] == 3

    acct = c.get("/api/admin/portal/assist/accounts/owner-2?reason=support%20ticket%20t-1").json()
    assert acct["user"]["email"] == "olive@x.test" and acct["barn"]["name"] == "Willow Barn"
    assert acct["memberships"][0]["account_type"] == "individual_owner"
    assert [h["id"] for h in acct["horses"]["owned"]] == ["h-bella"]
    assert [h["id"] for h in acct["horses"]["followed"]] == ["h-far"]  # a grant in another barn
    assert [g["id"] for g in acct["grants"]["held"]] == ["hlg-1"] and [g["id"] for g in acct["grants"]["issued"]] == ["hlg-2"]
    assert acct["invoices"][0]["amount_cents"] == 18000
    assert [t["id"] for t in acct["support_tickets"]] == ["t-1"]
    assert acct["notifications_count"] == 2
    assert {a["id"] for a in acct["recent_audit"]} == {"a-1", "a-2", "a-3", "a-6"}

    horse = c.get("/api/admin/portal/assist/horses/h-bella?reason=support%20ticket%20t-3").json()
    assert horse["horse"]["insurance"] == "Acme 123" and horse["owner"]["id"] == "owner-2"
    assert horse["barn"]["name"] == "Willow Barn"
    ident = horse["ledger"]["identity"]
    assert ident["primary_owner_id"] == "owner-2" and ident["microchip_number"] == "985112004444"  # no redaction
    assert "foundering" in horse["ledger"]["farrier_history"][0]["notes"]
    assert [g["id"] for g in horse["grants"]] == ["hlg-2"]

    fac = c.get("/api/admin/portal/assist/facilities/barn-2?reason=facility%20review").json()
    assert fac["facility"]["name"] == "Willow Barn" and fac["barn_admin_label"] == "Barn Admin"
    assert [m["id"] for m in fac["barn_admins"]] == ["barn-admin-2"]
    assert fac["member_count"] == 2 and fac["horse_count"] == 1
    assert [t["id"] for t in fac["support_tickets_open"]] == ["t-1", "t-3"]

    for path in ("accounts/nobody", "horses/h-none", "facilities/barn-none"):
        assert c.get(f"/api/admin/portal/assist/{path}?reason=looking%20for%20it").status_code == 404
    scopes = [e["action"] for e in _assist_reads(_quiet_audit)]
    assert scopes[:2] == ["admin.assist.read.search", "admin.assist.read.search"]
    assert scopes[2:5] == ["admin.assist.read.account", "admin.assist.read.horse", "admin.assist.read.facility"]


# ---------------------------------------------------------------------------
# What never crosses, and what is flagged
# ---------------------------------------------------------------------------

def test_assist_strips_secrets_and_flags_minor_data(_quiet_audit):
    db = _db()
    c = _client(db, PLATFORM)
    r = c.get("/api/admin/portal/assist/accounts/owner-2?reason=password%20reset%20help")
    text = r.text
    assert "$2b$12$secret" not in text and "rt_abc" not in text and "password_hash" not in text
    assert "cus_1234567890abcdef" not in text and "pi_1234567890abcdef" not in text
    assert "[stripe_id_redacted]" in r.json()["user"]["profile"]["notes"]
    fac = c.get("/api/admin/portal/assist/facilities/barn-2?reason=billing%20question").json()
    assert "subscription_id" not in fac["facility"]
    # A minor's record is flagged in the response and in the audit entry.
    minor = c.get("/api/admin/portal/assist/accounts/rider-3?reason=guardian%20asked").json()
    assert minor["includes_minor_data"] is True
    assert _assist_reads(_quiet_audit)[-1]["metadata"]["includes_minor_data"] is True
    fac3 = c.get("/api/admin/portal/assist/facilities/barn-3?reason=guardian%20asked").json()
    assert fac3["includes_minor_data"] is True
    assert assist.scrub({"a": {"token": "x", "ok": "sub_1234567890abcdef"}, "_id": 1}) == {"a": {"ok": "[stripe_id_redacted]"}}


# ---------------------------------------------------------------------------
# Feature usability insight
# ---------------------------------------------------------------------------

def test_feature_usability_reports_function_activity_failures_and_support(_quiet_audit):
    db = _db()
    report = asyncio.run(assist.feature_usability(db, days=30, now=NOW))
    rows = {f["feature"]: f for f in report["features"]}
    assert set(rows) == set(FEATURE_MODULE_CLASSIFICATIONS)
    payments = rows["payments"]
    assert payments["classification"] == "readiness"
    assert payments["activity"] == 3 and payments["failures"] == 1 and payments["failure_share"] == 0.333
    assert payments["open_support_tickets"] == 1 and payments["signal"] == "failing"
    farrier = rows["farrier-history"]
    assert farrier["activity"] == 1 and farrier["failures"] == 0 and farrier["open_support_tickets"] == 1
    assert farrier["signal"] == "support_load"
    assert rows["waitlist"]["activity"] == 0 and rows["waitlist"]["signal"] == "no_activity"
    assert report["features"][0]["feature"] == "payments"  # the most failing first
    assert report["audit_rows_considered"] == 5  # a-4 is outside the window
    wide = asyncio.run(assist.feature_usability(db, days=90, now=NOW))
    assert {f["feature"]: f for f in wide["features"]}["payments"]["activity"] == 4
    r = _client(db, AUDITOR).get("/api/admin/portal/assist/features?days=7")
    assert r.status_code == 200 and r.json()["window_days"] == 7 and r.json()["decision"] == "FD-2026-09-09-31"
    assert _assist_reads(_quiet_audit)[-1]["action"] == "admin.assist.read.features"


# ---------------------------------------------------------------------------
# Admin versus Barn Admin
# ---------------------------------------------------------------------------

def test_admin_and_barn_admin_are_named_distinctly():
    assert ROLE_LABELS["admin"] == "Barn Admin (Stable Owner)"
    assert assist.ADMIN_LABEL == "Admin (EquineSync)" and assist.BARN_ADMIN_LABEL == "Barn Admin"
    assert assist.PORTAL_NAME == "EquineSync Admin"
    rule = assist.naming()
    assert rule["facility_admin_role"] == "admin" and "EquineSync employee" in rule["rule"]
    db = _db()
    acct = _client(db, SUPPORT).get("/api/admin/portal/assist/accounts/barn-admin-2?reason=who%20is%20this").json()
    assert acct["label"] == "Barn Admin"
    acct = _client(db, SUPPORT).get("/api/admin/portal/assist/accounts/es-platform?reason=who%20is%20this").json()
    assert acct["label"] == "Admin (EquineSync)"
    sidebar = (ROOT / "frontend" / "src" / "pages" / "admin" / "AdminSidebar.jsx").read_text(encoding="utf-8")
    assert "EquineSync Admin" in sidebar and 'key: "assist"' in sidebar and 'key: "features"' in sidebar
    staff = (ROOT / "frontend" / "src" / "components" / "onboarding" / "StaffStep.jsx").read_text(encoding="utf-8")
    assert '{ v: "admin",           l: "Barn Admin" }' in staff
    perms = (ROOT / "frontend" / "src" / "lib" / "permissions.js").read_text(encoding="utf-8")
    assert 'assist:        ["super_admin", "platform_admin", "support_admin"]' in perms
    assist_page = (ROOT / "frontend" / "src" / "pages" / "admin" / "AdminAssist.jsx").read_text(encoding="utf-8")
    assert "EquineSync Admin" in assist_page and "Barn Admin" in assist_page and "assist-reason" in assist_page
    app = (ROOT / "frontend" / "src" / "App.js").read_text(encoding="utf-8")
    assert '<Route path="assist" element={<AdminAssist />} />' in app
    doc = (ROOT / "docs" / "EQUINESYNC_ADMIN.md").read_text(encoding="utf-8")
    for needle in ('"Admin" means an EquineSync employee', '"Barn Admin" means a client facility administrator',
                   "minors", "reason"):
        assert needle in doc, needle
