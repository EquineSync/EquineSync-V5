"""Service Provider Premium — entitlement enforcement (founder decision, 8 Sep 2026).

Premium is a real provider business tier, with the launch constraint that
any Premium capability without route-level enforcement, UI gating, audit
coverage, and QA evidence stays disabled until verified. These tests are
the QA evidence for the first verified capability (visit notes / client
notes) and pin the constraint itself: an unverified capability is granted
to nobody, Premium included.

Fake DB, no network. Reuses the provider-center harness from
test_service_provider_premium_readiness.py.
"""
from __future__ import annotations

import asyncio
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi import HTTPException

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017/test")
os.environ.setdefault("DB_NAME", "equinesync_test")

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from core import provider_entitlements as pe  # noqa: E402
from test_service_provider_premium_readiness import (  # noqa: E402
    FREE,
    PREMIUM,
    _CenterDB,
    _Coll,
    _center_client,
    _provider,
)


class _DB(_CenterDB):
    def __init__(self):
        super().__init__()
        self.subscriptions = _Coll()


def _grant(db: _DB, user_id: str = "prov-1") -> None:
    db.horse_provider_assignments.rows.append({
        "id": f"grant-{user_id}", "horse_id": "horse-1", "barn_id": "barn-1",
        "provider_user_id": user_id, "category": "vet", "status": "active",
    })


def _sub_row(status: str, **overrides) -> Dict[str, Any]:
    row = {"id": f"sub_{status}", "owner_user_id": "prov-1", "barn_id": "barn-1",
           "plan_tier_code": PREMIUM, "status": status, "updated_at": "2026-09-08T00:00:00+00:00"}
    row.update(overrides)
    return row


def _capture_audit(monkeypatch) -> List[Dict[str, Any]]:
    captured: List[Dict[str, Any]] = []

    async def record(**kwargs):
        captured.append(kwargs)

    monkeypatch.setattr("core.audit.record", record)
    return captured


NOTE = {"horse_id": "horse-1", "category": "vet", "title": "Post-visit check"}


# ---------------------------------------------------------------------------
# Route-level enforcement + audit coverage
# ---------------------------------------------------------------------------

def test_free_provider_cannot_author_visit_notes_and_the_denial_is_audited(monkeypatch):
    captured = _capture_audit(monkeypatch)
    db = _DB()
    _grant(db)
    client = _center_client(_provider(FREE), db)

    r = client.post("/api/service-provider/visit-notes", json=NOTE)

    assert r.status_code == 403, r.text
    detail = r.json()["detail"]
    assert detail["code"] == "premium_required"
    assert detail["capability"] == "client_notes"
    assert detail["state"] == "locked"
    assert detail["plan_code"] == FREE
    assert db.provider_visit_notes.rows == []
    assert [c["action"] for c in captured] == ["provider.capability_denied"]
    assert captured[0]["outcome"] == "denied" and captured[0]["status_code"] == 403
    assert captured[0]["metadata"]["capability"] == "client_notes"

    # The grant still lets the Free provider SEE the horse; only authoring is Premium.
    body = client.get("/api/service-provider/operating-center").json()
    assert body["counts"]["shared_horses"] == 1
    assert body["entitlements"]["plan_code"] == FREE
    assert body["entitlements"]["premium"] is False
    assert body["entitlements"]["capabilities"]["client_notes"] == "locked"


def test_premium_provider_via_subscription_row_can_author_notes_and_it_is_audited(monkeypatch):
    captured = _capture_audit(monkeypatch)
    db = _DB()
    _grant(db)
    db.subscriptions.rows.append(_sub_row("active"))
    # The user row says Free: the subscription row is the truth after Checkout.
    client = _center_client(_provider(FREE), db)

    r = client.post("/api/service-provider/visit-notes", json=NOTE)

    assert r.status_code == 200, r.text
    assert db.provider_visit_notes.rows[0]["horse_id"] == "horse-1"
    assert [c["action"] for c in captured] == ["provider.visit_note.created"]
    assert captured[0]["resource_type"] == "provider_visit_note"
    assert captured[0]["metadata"]["capability"] == "client_notes"
    ent = client.get("/api/service-provider/operating-center").json()["entitlements"]
    assert ent["plan_code"] == PREMIUM and ent["premium"] is True and ent["source"] == "subscriptions"
    assert ent["capabilities"]["client_notes"] == "granted"


def test_premium_provider_via_user_row_is_honoured(monkeypatch):
    _capture_audit(monkeypatch)
    db = _DB()
    _grant(db)
    client = _center_client(_provider(PREMIUM, subscription_status="active"), db)
    assert client.post("/api/service-provider/visit-notes", json=NOTE).status_code == 200
    ent = client.get("/api/service-provider/operating-center").json()["entitlements"]
    assert ent["premium"] is True and ent["source"] == "user_row"


def test_premium_signup_that_never_completed_checkout_is_not_premium(monkeypatch):
    _capture_audit(monkeypatch)
    db = _DB()
    _grant(db)
    # routes/auth.py writes pending_payment for a modern Stripe plan at signup.
    client = _center_client(_provider(PREMIUM, subscription_status="pending_payment"), db)
    r = client.post("/api/service-provider/visit-notes", json=NOTE)
    assert r.status_code == 403 and r.json()["detail"]["code"] == "premium_required"


def test_subscription_status_lifecycle(monkeypatch):
    _capture_audit(monkeypatch)
    for status, expected in (("active", 200), ("trialing", 200), ("past_due", 200),
                             ("canceled", 403), ("cancelled", 403), ("incomplete", 403), ("unpaid", 403)):
        db = _DB()
        _grant(db)
        db.subscriptions.rows.append(_sub_row(status))
        client = _center_client(_provider(FREE), db)
        r = client.post("/api/service-provider/visit-notes", json=NOTE)
        assert r.status_code == expected, (status, r.text)


def test_a_newer_active_subscription_beats_an_older_canceled_one(monkeypatch):
    _capture_audit(monkeypatch)
    db = _DB()
    _grant(db)
    db.subscriptions.rows.append(_sub_row("canceled", id="sub_old", updated_at="2026-08-01T00:00:00+00:00"))
    db.subscriptions.rows.append(_sub_row("active", id="sub_new", updated_at="2026-09-01T00:00:00+00:00"))
    client = _center_client(_provider(FREE), db)
    assert client.post("/api/service-provider/visit-notes", json=NOTE).status_code == 200
    # ...and a lone canceled row does not become Premium because the user row
    # still says Premium-but-canceled either.
    db2 = _DB()
    _grant(db2)
    db2.subscriptions.rows.append(_sub_row("canceled"))
    client2 = _center_client(_provider(PREMIUM, subscription_status="canceled"), db2)
    assert client2.post("/api/service-provider/visit-notes", json=NOTE).status_code == 403


def test_premium_never_widens_access_beyond_grants(monkeypatch):
    _capture_audit(monkeypatch)
    db = _DB()   # no grant
    db.subscriptions.rows.append(_sub_row("active"))
    client = _center_client(_provider(PREMIUM, subscription_status="active"), db)
    r = client.post("/api/service-provider/visit-notes", json=NOTE)
    assert r.status_code == 404
    assert db.provider_visit_notes.rows == []


# ---------------------------------------------------------------------------
# The launch constraint, as code
# ---------------------------------------------------------------------------

def test_unverified_capabilities_are_granted_to_nobody_premium_included(monkeypatch):
    captured = _capture_audit(monkeypatch)
    db = _DB()
    db.subscriptions.rows.append(_sub_row("active"))
    premium_user = _provider(PREMIUM, subscription_status="active")

    ent = asyncio.run(pe.resolve_provider_entitlements(db, premium_user))
    assert ent["premium"] is True
    for flag in pe.PREMIUM_CAPABILITIES:
        if flag in pe.VERIFIED_CAPABILITIES:
            assert ent["capabilities"][flag] == "granted", flag
        else:
            assert ent["capabilities"][flag] == "disabled_pending_verification", flag
    assert ent["verified_capabilities"] == ["advanced_reporting", "branded_invoices", "care_reminders", "client_invites", "client_notes", "document_uploads", "messaging", "recurring_invoices"]
    # FD-2026-09-18-05 verified the four launch capabilities; FD-2026-09-28-38
    # approved four more for the Provider plan, each pending until built.
    # Every item of FD-2026-09-28-38 is built and verified as of 29 Sep 2026.
    assert ent["unverified_capabilities"] == []

    free_user = _provider(FREE)
    with pytest.raises(HTTPException) as ex:
        asyncio.run(pe.require_provider_capability(_DB(), free_user, "messaging"))  # no subscription row
    assert ex.value.status_code == 403
    assert ex.value.detail["state"] == "locked"
    assert captured[-1]["action"] == "provider.capability_denied"

    with pytest.raises(KeyError):
        asyncio.run(pe.require_provider_capability(db, premium_user, "not_a_capability"))


def test_every_verified_capability_has_a_route_gate_and_a_ui_gate():
    """Adding a capability to VERIFIED_CAPABILITIES without both gates must fail here."""
    route_src = (BACKEND / "routes" / "service_provider_center.py").read_text(encoding="utf-8")
    # provider_documents.py gates through the module constant pdocs.CAPABILITY.
    route_src += (BACKEND / "routes" / "provider_documents.py").read_text(encoding="utf-8").replace(
        "pdocs.CAPABILITY", '"document_uploads"')
    route_src += (BACKEND / "routes" / "provider_messaging.py").read_text(encoding="utf-8").replace(
        "pm.CAPABILITY", '"messaging"')
    route_src += (BACKEND / "routes" / "provider_client_requests.py").read_text(encoding="utf-8").replace(
        "pcr.CAPABILITY", '"client_invites"')
    route_src += (BACKEND / "routes" / "provider_care_reminders.py").read_text(encoding="utf-8").replace(
        "pcr.CAPABILITY", '"care_reminders"')
    route_src += (BACKEND / "routes" / "service_provider_payments.py").read_text(encoding="utf-8").replace(
        "prec.CAPABILITY", '"recurring_invoices"').replace("branding.CAPABILITY", '"branded_invoices"')
    ui_src = (ROOT / "frontend" / "src" / "features" / "dashboards" / "ServiceProviderDashboard.jsx").read_text(encoding="utf-8")
    for capability in pe.VERIFIED_CAPABILITIES:
        assert re.search(rf'require_provider_capability\([^)]*"{capability}"', route_src), capability
        assert f"capabilities.{capability}" in ui_src, capability
    # client_notes: visit notes. advanced_reporting: provider reports
    # (core/provider_reports.py, test_service_provider_advanced_reporting.py).
    # document_uploads: provider documents, verified 19 Sep 2026 after the
    # Gate D bucket proof (test_service_provider_document_uploads.py).
    # messaging: provider messaging (core/provider_messaging.py, test_service_provider_messaging.py), G1 A8.
    # client_invites verified 29 Sep 2026 (FD-2026-09-28-38 item 3, Phase A).
    # care_reminders verified 29 Sep 2026 (FD-2026-09-28-38 item 4).
    # recurring_invoices verified 29 Sep 2026 (FD-2026-09-28-38 item 5).
    # branded_invoices verified 29 Sep 2026 (FD-2026-09-28-38 item 6).
    assert pe.VERIFIED_CAPABILITIES == frozenset({"client_notes", "advanced_reporting", "document_uploads", "messaging", "client_invites", "care_reminders", "recurring_invoices", "branded_invoices"})
    # The four launch capabilities (FD-2026-09-18-05) plus the four approved for
    # the Provider plan by FD-2026-09-28-38 (items 3 to 6), pending verification.
    assert set(pe.PREMIUM_CAPABILITIES) == {"client_notes", "advanced_reporting", "document_uploads", "messaging",
                                            "client_invites", "care_reminders", "recurring_invoices", "branded_invoices"}


def test_non_provider_users_resolve_to_free_without_touching_subscriptions():
    db = _DB()
    db.subscriptions.rows.append(_sub_row("active", owner_user_id="owner-9"))
    ent = asyncio.run(pe.resolve_provider_entitlements(db, {"id": "owner-9", "role": "horse_owner",
                                                            "membership_tier": PREMIUM,
                                                            "subscription_status": "active"}))
    assert ent["premium"] is False and ent["plan_code"] == FREE and ent["source"] == "free_default"
