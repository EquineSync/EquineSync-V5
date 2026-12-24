"""KYC-2 — practice-level Connected Accounts.

Founder decision, 8 Sep 2026 (expanded launch scope, item 3): the practice-
level payout architecture is designed now and flagged off unless a launch
provider is a clinic, farrier group, or multi-practitioner business.
docs/PROVIDER_KYC_PRACTICE_ARCHITECTURE.md §6 lists the tests KYC-2 must
carry; each is here by name:

  * attestation required before account creation;
  * the last-representative rule;
  * membership status rules;
  * 404 for everything with the flag off;
  * tenancy stamping.

Plus: the account.updated webhook routes a practice account to the practice
row and notifies its Authorized Representative; the admin roster, detail,
review, and override accept kind `practice`; reminders reach the
representative; the flag is documented where operators look.

Same fake DB, fake Stripe, and fake mailer as the KYC-1 tests; no network.
"""
from __future__ import annotations

import asyncio
import json
import sys
from datetime import timedelta
from pathlib import Path
from typing import Any, Dict, Optional

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
if str(BACKEND / "tests") not in sys.path:
    sys.path.insert(0, str(BACKEND / "tests"))

from test_provider_kyc_eligibility import (  # noqa: E402
    BILLING_ADMIN, NOW, OWNER, SUPPORT_ADMIN, VET, _DB, _FakeStripe, _RetrieveStripe, _account, _capture_audit,
    _client, _webhook_client,
)

from idempotency_test_support import auto_keyed  # noqa: E402
from core import provider_kyc as kyc  # noqa: E402
from core import provider_practices as practices  # noqa: E402
from routes.admin_billing_actions import build_router as build_admin_router  # noqa: E402
from routes.provider_practices import build_router as build_practice_router  # noqa: E402

FLAG = "PROVIDER_PRACTICE_ACCOUNTS_ENABLED"

VET2 = {"id": "vet-2", "role": "veterinarian", "barn_id": "barn-2", "email": "vet2@example.test",
        "full_name": "Dr. Locum"}
FARRIER = {"id": "farrier-1", "role": "farrier", "barn_id": "barn-1", "email": "fay@example.test", "full_name": "Fay"}
CREATE = {"name": "Willow Vet Group", "legal_name": "Willow Veterinary Group LLC", "category": "vet"}
ATTEST = {"full_name": "Dr. Vet", "title": "Managing partner", "accept_terms": True}


def _on(monkeypatch) -> None:
    monkeypatch.setenv(FLAG, "true")


def _seed_users(db: _DB, *users: Dict[str, Any]) -> None:
    for u in users:
        db.users.rows.append(dict(u))


def _practice_row(db: _DB) -> Dict[str, Any]:
    return db.provider_practices.rows[0]


def _membership(db: _DB, user_id: str, practice_id: Optional[str] = None) -> Dict[str, Any]:
    pid = practice_id or _practice_row(db)["id"]
    return next(m for m in db.provider_practice_memberships.rows if m["user_id"] == user_id and m["practice_id"] == pid)


def _create(db: _DB, user=VET) -> str:
    r = _client(build_practice_router, user, db).post("/api/service-provider/practices", json=CREATE)
    assert r.status_code == 200, r.text
    return r.json()["practice"]["id"]


def _attest(db: _DB, pid: str, user=VET, **over) -> Dict[str, Any]:
    r = _client(build_practice_router, user, db).post(
        f"/api/service-provider/practices/{pid}/authorized-representative", json={**ATTEST, **over})
    assert r.status_code == 200, r.text
    return r.json()


def _onboard(db: _DB, pid: str, monkeypatch, user=VET) -> Any:
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_kyc2_proof")
    calls: list = []
    monkeypatch.setattr("routes.provider_practices.stripe_client", lambda api_key=None: _FakeStripe(calls))
    r = _client(build_practice_router, user, db).post(f"/api/service-provider/practices/{pid}/connect/onboarding-link")
    return r, calls


def _invite(db: _DB, pid: str, target: Dict[str, Any], role: str = "practitioner", by=VET) -> Any:
    return _client(build_practice_router, by, db).post(
        f"/api/service-provider/practices/{pid}/members", json={"user_id": target["id"], "role": role})


def _accept(db: _DB, pid: str, who: Dict[str, Any]) -> Any:
    return _client(build_practice_router, who, db).post(f"/api/service-provider/practices/{pid}/members/accept")


def _apply(db: _DB, account: Dict[str, Any], now=None) -> Optional[Dict[str, Any]]:
    return asyncio.run(kyc.apply_account_update(db, account, now=now or NOW))


def _practice_account(pid: str, **over) -> Dict[str, Any]:
    return _account(id=over.pop("id", "acct_prac"), metadata={"equinesync_practice_id": pid}, **over)


def _kyc_notes(db: _DB) -> list:
    return [n for n in db.notifications.rows if n.get("event_type", "").startswith("provider.kyc.")]


# ---------------------------------------------------------------------------
# Flag off: 404 for everything
# ---------------------------------------------------------------------------

def test_every_practice_route_is_404_with_the_flag_off(monkeypatch):
    """Required: 404 for everything with the flag off. Includes the admin
    kind, and a practice row that already exists is invisible too."""
    _capture_audit(monkeypatch)
    monkeypatch.delenv(FLAG, raising=False)
    assert practices.practice_accounts_enabled() is False
    db = _DB()
    _seed_users(db, VET)
    db.provider_practices.rows.append({"id": "prac_x", "name": "Ghost", "barn_id": "barn-1"})
    db.provider_practice_memberships.rows.append({"id": "pm_x", "practice_id": "prac_x", "user_id": "vet-1",
                                                  "role": "owner", "status": "active"})
    c = _client(build_practice_router, VET, db)
    assert c.post("/api/service-provider/practices", json=CREATE).status_code == 404
    assert c.get("/api/service-provider/practices").status_code == 404
    assert c.get("/api/service-provider/practices/prac_x").status_code == 404
    assert c.post("/api/service-provider/practices/prac_x/authorized-representative", json=ATTEST).status_code == 404
    assert c.post("/api/service-provider/practices/prac_x/connect/onboarding-link").status_code == 404
    assert c.get("/api/service-provider/practices/prac_x/connect/status").status_code == 404
    assert c.post("/api/service-provider/practices/prac_x/members",
                  json={"user_id": "x", "role": "billing"}).status_code == 404
    assert c.post("/api/service-provider/practices/prac_x/members/accept").status_code == 404
    assert c.patch("/api/service-provider/practices/prac_x/members/vet-1", json={"role": "billing"}).status_code == 404
    assert c.delete("/api/service-provider/practices/prac_x/members/vet-1").status_code == 404
    assert len(db.provider_practices.rows) == 1 and "provider_practices" not in db.written

    admin = _client(build_admin_router, BILLING_ADMIN, db)
    roster = admin.get("/api/admin/billing/kyc/accounts").json()
    assert roster["practice_accounts_enabled"] is False
    assert all(i["kind"] == "individual" for i in roster["items"])
    assert admin.get("/api/admin/billing/kyc/accounts/practice/prac_x").status_code == 404
    assert admin.post("/api/admin/billing/kyc/accounts/practice/prac_x/review",
                      json={"outcome": "cleared", "note": "fine"}).status_code == 404
    assert admin.post("/api/admin/billing/kyc/accounts/practice/prac_x/override",
                      json={"action": "hold", "reason": "hold it"}).status_code == 404

    # The eligibility object on an existing practice row is still maintained:
    # Stripe's view of an account must never go stale because of a flag.
    db.provider_practices.rows[0]["stripe_connect_account_id"] = "acct_prac"
    assert _apply(db, _practice_account("prac_x"))["status"] == kyc.ELIGIBLE
    assert db.provider_practices.rows[0]["stripe_connect_status"] == "active"


# ---------------------------------------------------------------------------
# Creation and tenancy stamping
# ---------------------------------------------------------------------------

def test_create_practice_stamps_tenancy_and_makes_the_creator_an_active_owner(monkeypatch):
    """Required: tenancy stamping. The row carries the founding provider's
    barn_id via stamp_barn, business_type is fixed to company, and the
    creator is the first active owner."""
    captured = _capture_audit(monkeypatch)
    _on(monkeypatch)
    db = _DB()
    _seed_users(db, VET, OWNER)
    c = _client(build_practice_router, VET, db)
    r = c.post("/api/service-provider/practices", json=CREATE)
    assert r.status_code == 200, r.text
    body = r.json()
    row = _practice_row(db)
    assert row["id"].startswith("prac_") and row["barn_id"] == "barn-1"
    assert row["business_type"] == "company" and row["stripe_connect_business_type"] == "company"
    assert row["category"] == "vet" and row["legal_name"] == "Willow Veterinary Group LLC"
    assert row["stripe_connect_account_id"] is None and row["stripe_connect_status"] == "not_started"
    assert row["authorized_representative"] is None and "payout_eligibility" not in row
    m = _membership(db, "vet-1")
    assert m["role"] == "owner" and m["status"] == "active" and m["joined_at"] and m["barn_id"] == "barn-1"
    assert body["my_membership"]["can_manage"] is True and body["my_membership"]["is_attested"] is False
    assert body["payout_eligibility"]["status"] == kyc.NOT_STARTED
    assert body["payout_eligibility"]["next_action"] == "attest_authorized_representative"
    assert body["counts"] == {"active": 1, "invited": 0, "attested": 0}
    assert [a["action"] for a in captured] == ["practice.created"]

    # Category is fixed to the grant categories; only providers may create.
    assert c.post("/api/service-provider/practices", json={**CREATE, "category": "clinic"}).status_code == 422
    assert _client(build_practice_router, OWNER, db).post(
        "/api/service-provider/practices", json=CREATE).status_code == 403
    # A provider may belong to several practices; listing shows both.
    assert c.post("/api/service-provider/practices", json={**CREATE, "name": "Second"}).status_code == 200
    mine = c.get("/api/service-provider/practices").json()
    assert mine["count"] == 2 and {i["practice"]["name"] for i in mine["items"]} == {"Willow Vet Group", "Second"}
    # Non-members cannot read a practice.
    _seed_users(db, VET2)
    assert _client(build_practice_router, VET2, db).get(
        f"/api/service-provider/practices/{row['id']}").status_code == 403


# ---------------------------------------------------------------------------
# Attestation gates account creation
# ---------------------------------------------------------------------------

def test_attestation_is_required_before_the_account_can_be_created(monkeypatch):
    """Required: attestation required before account creation. The Express
    account is company-typed and carries the practice id in metadata."""
    captured = _capture_audit(monkeypatch)
    _on(monkeypatch)
    db = _DB()
    _seed_users(db, VET)
    pid = _create(db)

    r, calls = _onboard(db, pid, monkeypatch)
    assert r.status_code == 409 and "Authorized Representative" in r.text
    assert calls == [] and _practice_row(db)["stripe_connect_account_id"] is None

    # accept_terms must be an explicit true.
    c = _client(build_practice_router, VET, db)
    assert c.post(f"/api/service-provider/practices/{pid}/authorized-representative",
                  json={**ATTEST, "accept_terms": False}).status_code == 422

    out = _attest(db, pid)
    rep = _practice_row(db)["authorized_representative"]
    assert rep["user_id"] == "vet-1" and rep["full_name"] == "Dr. Vet" and rep["title"] == "Managing partner"
    assert rep["attestation_version"] == practices.ATTESTATION_VERSION and rep["attested_at"]
    assert out["my_membership"]["role"] == "owner" and out["my_membership"]["is_attested"] is True
    assert out["counts"]["attested"] == 1
    assert _actions(captured)[-2:] == ["practice.authorized_representative.attested",
                                       "practice.authorized_representative.changed"]

    r, calls = _onboard(db, pid, monkeypatch)
    assert r.status_code == 200, r.text
    assert [c_["kind"] for c_ in calls] == ["account", "account_link"]
    params = calls[0]["params"]
    assert params["type"] == "express" and params["business_type"] == "company"
    assert params["company"] == {"name": "Willow Veterinary Group LLC"}
    assert params["business_profile"] == {"name": "Willow Vet Group"}
    assert params["metadata"]["equinesync_practice_id"] == pid
    assert params["metadata"]["equinesync_representative_user_id"] == "vet-1"
    assert calls[1]["params"]["type"] == "account_onboarding"
    assert calls[1]["params"]["return_url"].endswith(f"/service-provider/practices/{pid}/connect/complete")
    row = _practice_row(db)
    assert row["stripe_connect_account_id"] == "acct_new" and row["stripe_connect_status"] == "not_started"
    assert row["payout_eligibility"]["status"] == kyc.ONBOARDING and row["stripe_connect_created_at"]
    assert r.json()["payout_eligibility"]["status"] == kyc.ONBOARDING
    assert r.json()["payout_eligibility"]["next_action"] == "finish_onboarding"
    assert captured[-1]["action"] == "practice.connect.onboarding_link_created"
    assert captured[-1]["metadata"] == {"practice_id": pid, "is_live": False, "account_created": True,
                                        "business_type": "company", "authorized_representative_user_id": "vet-1"}

    # A second link reuses the account; after details are submitted it is an account_update link.
    _apply(db, _practice_account(pid, id="acct_new", charges_enabled=False, payouts_enabled=False))
    r, calls = _onboard(db, pid, monkeypatch)
    assert r.status_code == 200 and [c_["kind"] for c_ in calls] == ["account_link"]
    assert calls[0]["params"]["type"] == "account_update"
    assert captured[-1]["metadata"]["account_created"] is False

    status = c.get(f"/api/service-provider/practices/{pid}/connect/status").json()
    assert status["business_type"] == "company" and status["authorized_representative"]["user_id"] == "vet-1"
    assert status["payout_eligibility"]["status"] == kyc.PENDING_VERIFICATION


def test_owner_keeps_owner_role_when_attesting_and_others_become_representatives(monkeypatch):
    _capture_audit(monkeypatch)
    _on(monkeypatch)
    db = _DB()
    _seed_users(db, VET, VET2)
    pid = _create(db)
    assert _invite(db, pid, VET2).status_code == 200
    assert _accept(db, pid, VET2).status_code == 200
    _attest(db, pid, user=VET2, full_name="Dr. Locum", title="Partner")
    assert _membership(db, "vet-2")["role"] == "authorized_representative"
    assert _membership(db, "vet-2")["attestation"]["full_name"] == "Dr. Locum"
    assert _practice_row(db)["authorized_representative"]["user_id"] == "vet-2"
    # The representative may now manage: create the account.
    r, calls = _onboard(db, pid, monkeypatch, user=VET2)
    assert r.status_code == 200 and calls[0]["params"]["metadata"]["equinesync_representative_user_id"] == "vet-2"
    # The owner attesting later keeps owner and does not displace the current representative.
    _attest(db, pid)
    assert _membership(db, "vet-1")["role"] == "owner" and _membership(db, "vet-1")["attestation"]
    assert _practice_row(db)["authorized_representative"]["user_id"] == "vet-2"
    assert len(practices.active_attested(db.provider_practice_memberships.rows)) == 2


# ---------------------------------------------------------------------------
# Last-representative rule
# ---------------------------------------------------------------------------

def test_last_representative_rule_freezes_the_practice_to_restricted(monkeypatch):
    """Required: last-representative rule. Removing the last attested member
    freezes an otherwise eligible practice to restricted with reason
    no_authorized_representative until someone attests again."""
    captured = _capture_audit(monkeypatch)
    _on(monkeypatch)
    db = _DB()
    _seed_users(db, VET, VET2)
    pid = _create(db)
    assert _invite(db, pid, VET2).status_code == 200 and _accept(db, pid, VET2).status_code == 200
    _attest(db, pid, user=VET2, full_name="Dr. Locum", title="Partner")
    _onboard(db, pid, monkeypatch, user=VET2)
    _apply(db, _practice_account(pid, id="acct_new"))
    row = _practice_row(db)
    assert practices.practice_status(row) == kyc.ELIGIBLE
    assert practices.checkout_block_reason(row) is None

    owner = _client(build_practice_router, VET, db)
    r = owner.delete(f"/api/service-provider/practices/{pid}/members/vet-2")
    assert r.status_code == 200, r.text
    assert r.json()["authorized_representative"] is None and r.json()["status"] == kyc.RESTRICTED
    row = _practice_row(db)
    assert row["authorized_representative"] is None
    assert practices.practice_status(row) == kyc.RESTRICTED
    assert practices.practice_reasons(row) == [practices.NO_AUTHORIZED_REPRESENTATIVE]
    assert practices.checkout_block_reason(row) == "This practice has no Authorized Representative on file."
    view = owner.get(f"/api/service-provider/practices/{pid}").json()["payout_eligibility"]
    assert view["status"] == kyc.RESTRICTED and view["has_authorized_representative"] is False
    assert view["next_action"] == "attest_authorized_representative"
    assert view["stripe_status"] == kyc.ELIGIBLE  # Stripe's own view is untouched
    assert _actions(captured)[-2:] == ["practice.member.removed", "practice.authorized_representative.lost"]
    assert captured[-1]["metadata"]["status"] == kyc.RESTRICTED
    assert _membership(db, "vet-2")["status"] == "left" and _membership(db, "vet-2")["attestation"] is None

    # Someone attests again: the freeze lifts to Stripe's view.
    _attest(db, pid)
    row = _practice_row(db)
    assert row["authorized_representative"]["user_id"] == "vet-1"
    assert practices.practice_status(row) == kyc.ELIGIBLE and practices.checkout_block_reason(row) is None
    assert captured[-1]["action"] == "practice.authorized_representative.changed"

    # Demoting or suspending the attested member drops their attestation the same way.
    _seed_users(db, FARRIER)
    assert _invite(db, pid, FARRIER, role="owner").status_code == 200 and _accept(db, pid, FARRIER).status_code == 200
    r = owner.patch(f"/api/service-provider/practices/{pid}/members/vet-1", json={"status": "suspended"})
    assert r.status_code == 200, r.text
    assert r.json()["authorized_representative"] is None
    assert practices.practice_status(_practice_row(db)) == kyc.RESTRICTED
    # An admin hold or a closed account is never masked by the overlay.
    _apply(db, _practice_account(pid, id="acct_new", charges_enabled=False, payouts_enabled=False,
                                 requirements={"disabled_reason": "rejected.fraud"}))
    assert practices.practice_status(_practice_row(db)) == kyc.DISABLED


# ---------------------------------------------------------------------------
# Membership status rules
# ---------------------------------------------------------------------------

def test_an_invitation_answers_the_same_for_no_account_and_an_account_that_is_not_a_provider(monkeypatch):
    """Lead's ruling, 13 Nov 2026: a 404 for no account and a 409 for a non-provider account told a practice manager
    whether any address they typed had an EquineSync account. Both now get one 404 with the same words."""
    _on(monkeypatch)
    db = _DB()
    rider = {"id": "rider-1", "role": "horse_owner", "barn_id": "barn-1", "email": "rider@example.test",
             "full_name": "Riley Rider"}
    _seed_users(db, VET, rider)
    pid = _create(db)
    owner = _client(build_practice_router, VET, db)
    members = f"/api/service-provider/practices/{pid}/members"
    by_email = [owner.post(members, json={"email": email, "role": "billing"})
                for email in ("nobody@example.test", "RIDER@example.test")]
    by_id = [owner.post(members, json={"user_id": uid, "role": "billing"}) for uid in ("no-such-user", rider["id"])]
    for no_account, not_a_provider in (by_email, by_id):
        assert (no_account.status_code, no_account.json()) == (not_a_provider.status_code, not_a_provider.json())
        assert no_account.status_code == 404
        assert no_account.json() == {"detail": "No provider account matches that invitation"}
    assert [m["user_id"] for m in db.provider_practice_memberships.rows] == [VET["id"]]   # nobody invited
    assert not [n for n in db.notifications.rows if n.get("user_id") == rider["id"]]


def test_membership_status_rules(monkeypatch):
    """Required: membership status rules. invited -> active only by the
    invitee; managers suspend/reactivate/re-role/remove; members leave; the
    last active owner or representative can never be removed; only provider
    users may join; authorized_representative is never assigned."""
    captured = _capture_audit(monkeypatch)
    _on(monkeypatch)
    db = _DB()
    _seed_users(db, VET, VET2, FARRIER, OWNER)
    pid = _create(db)
    owner = _client(build_practice_router, VET, db)

    # Invitations: manager only, provider users only, never the representative role.
    assert _invite(db, pid, VET2, by=VET2).status_code == 403
    assert _invite(db, pid, OWNER).status_code == 404   # the same answer as no account at all
    assert _client(build_practice_router, VET, db).post(
        f"/api/service-provider/practices/{pid}/members", json={"user_id": "vet-2", "role": "authorized_representative"}
    ).status_code == 422
    assert owner.post(f"/api/service-provider/practices/{pid}/members", json={"role": "billing"}).status_code == 422
    assert owner.post(f"/api/service-provider/practices/{pid}/members",
                      json={"email": "nobody@example.test", "role": "billing"}).status_code == 404
    r = owner.post(f"/api/service-provider/practices/{pid}/members",
                   json={"email": "VET2@example.test", "role": "practitioner"})
    assert r.status_code == 200, r.text
    assert r.json()["membership"]["status"] == "invited" and r.json()["membership"]["email"] == "vet2@example.test"
    assert _invite(db, pid, VET2).status_code == 409  # already invited
    invite_note = next(n for n in db.notifications.rows if n["user_id"] == "vet-2")
    assert invite_note["event_type"] == "practice.membership.invited" and "Willow Vet Group" in invite_note["title"]
    assert invite_note["category"] == "provider_practice"

    # An invited member can read the practice but not act; a manager cannot activate them.
    invitee = _client(build_practice_router, VET2, db)
    assert invitee.get(f"/api/service-provider/practices/{pid}").status_code == 200
    assert invitee.post(f"/api/service-provider/practices/{pid}/authorized-representative",
                        json=ATTEST).status_code == 403
    assert owner.patch(f"/api/service-provider/practices/{pid}/members/vet-2",
                       json={"status": "active"}).status_code == 409
    assert _accept(db, pid, FARRIER).status_code == 409  # no invitation
    assert _accept(db, pid, VET2).status_code == 200
    m = _membership(db, "vet-2")
    assert m["status"] == "active" and m["joined_at"] and m["can_invoice"] if "can_invoice" in m else True
    assert practices.can_invoice(m) and not practices.can_manage(m)
    assert _accept(db, pid, VET2).status_code == 409  # already active

    # A practitioner cannot manage; suspended members can do nothing.
    assert _invite(db, pid, FARRIER, by=VET2).status_code == 403
    r = owner.patch(f"/api/service-provider/practices/{pid}/members/vet-2",
                    json={"status": "suspended", "reason": "leave"})
    assert r.status_code == 200 and _membership(db, "vet-2")["suspended_at"]
    assert invitee.get(f"/api/service-provider/practices/{pid}").status_code == 403
    assert invitee.post(f"/api/service-provider/practices/{pid}/authorized-representative",
                        json=ATTEST).status_code == 403
    r = owner.patch(f"/api/service-provider/practices/{pid}/members/vet-2", json={"status": "active", "role": "owner"})
    assert r.status_code == 200 and _membership(db, "vet-2")["role"] == "owner"
    assert _membership(db, "vet-2")["suspended_at"] is None
    assert owner.patch(f"/api/service-provider/practices/{pid}/members/vet-2",
                       json={"role": "owner"}).json()["noop"] is True
    assert owner.patch(f"/api/service-provider/practices/{pid}/members/vet-2", json={}).status_code == 422
    assert owner.patch(f"/api/service-provider/practices/{pid}/members/farrier-1",
                       json={"role": "owner"}).status_code == 404

    # Never orphan the practice: the last active owner/representative cannot go.
    assert owner.delete(f"/api/service-provider/practices/{pid}/members/vet-2").status_code == 200  # two owners: fine
    assert _membership(db, "vet-2")["status"] == "left" and _membership(db, "vet-2")["ended_at"]
    assert owner.delete(f"/api/service-provider/practices/{pid}/members/vet-1").status_code == 409
    assert owner.patch(f"/api/service-provider/practices/{pid}/members/vet-1",
                       json={"role": "billing"}).status_code == 409
    assert owner.patch(f"/api/service-provider/practices/{pid}/members/vet-1",
                       json={"status": "suspended"}).status_code == 409
    assert owner.delete(f"/api/service-provider/practices/{pid}/members/vet-2").status_code == 404  # already left

    # Re-inviting someone who left reuses the row; leaving is the member's own action.
    r = _invite(db, pid, VET2, role="billing")
    assert r.status_code == 200 and r.json()["membership"]["status"] == "invited"
    assert len([m for m in db.provider_practice_memberships.rows if m["user_id"] == "vet-2"]) == 1
    assert _accept(db, pid, VET2).status_code == 200
    assert invitee.delete(f"/api/service-provider/practices/{pid}/members/vet-2").status_code == 200
    assert _membership(db, "vet-2")["status"] == "left"
    assert invitee.get("/api/service-provider/practices").json()["count"] == 0
    assert invitee.get(f"/api/service-provider/practices/{pid}").status_code == 403

    # Nothing was written outside the two KYC-2 collections, the users' inboxes, and audit.
    assert db.written <= {"provider_practices", "provider_practice_memberships", "notifications"}
    expected = {"practice.created", "practice.member.invited", "practice.member.accepted", "practice.member.updated",
                "practice.member.removed", "practice.member.left"}
    assert expected <= set(_actions(captured))


# ---------------------------------------------------------------------------
# Webhook routing and step-up to the representative
# ---------------------------------------------------------------------------

def test_account_updated_routes_to_the_practice_row_and_step_up_notifies_the_representative(monkeypatch):
    captured = _capture_audit(monkeypatch)
    _on(monkeypatch)
    monkeypatch.delenv("STRIPE_PROVIDER_WEBHOOK_SECRET", raising=False)
    monkeypatch.delenv("PROVIDER_KYC_EXTERNAL_NOTIFICATIONS_ENABLED", raising=False)
    db = _DB()
    _seed_users(db, VET, VET2)
    pid = _create(db)
    assert _invite(db, pid, VET2).status_code == 200 and _accept(db, pid, VET2).status_code == 200
    _attest(db, pid, user=VET2, full_name="Dr. Locum", title="Partner")
    _onboard(db, pid, monkeypatch, user=VET2)

    hook = _webhook_client(db)
    r = hook.post("/api/webhook/stripe-provider-payments", json={
        "id": "evt_p1", "type": "account.updated",
        "data": {"object": _account(id="acct_new", metadata={"equinesync_practice_id": pid})},
    })
    assert r.status_code == 200, r.text
    row = _practice_row(db)
    assert row["stripe_connect_status"] == "active" and row["payout_eligibility"]["status"] == kyc.ELIGIBLE
    assert row["stripe_connect_updated_at"]
    assert all(r_["id"] == "vet-1" or "payout_eligibility" not in r_ for r_ in db.users.rows)  # no user row touched
    assert _kyc_notes(db) == []

    # Step-up: the representative (vet-2), not the owner, is told; email is withheld.
    r = hook.post("/api/webhook/stripe-provider-payments", json={
        "id": "evt_p2", "type": "account.updated",
        "data": {"object": _account(id="acct_new", metadata={"equinesync_practice_id": pid},
                                    requirements={"currently_due": ["company.tax_id"],
                                                  "current_deadline": 1789000000})},
    })
    assert r.status_code == 200
    assert _practice_row(db)["payout_eligibility"]["status"] == kyc.PENDING_VERIFICATION
    notes = _kyc_notes(db)
    assert [n["user_id"] for n in notes] == ["vet-2"]
    assert notes[0]["event_type"] == "provider.kyc.step_up_required"
    assert notes[0]["summary"].startswith("Willow Vet Group: Stripe needs company.tax_id by 2026-09-10")
    assert "Practice" in notes[0]["summary"]
    assert db.provider_kyc_notification_log.rows[-1]["status"] == "withheld_staged_automation"
    assert db.provider_kyc_notification_log.rows[-1]["user_id"] == "vet-2"
    step = next(c for c in captured if c["action"] == "provider.kyc.step_up_required")
    assert step["metadata"]["practice_id"] == pid and step["metadata"]["kind"] == "practice"
    assert step["metadata"]["recipient_user_ids"] == ["vet-2"] and "user_id" not in step["metadata"]
    assert step["barn_id"] == "barn-1"

    # Idempotent: the same snapshot again changes nothing and notifies nobody.
    before = len(notes)
    assert hook.post("/api/webhook/stripe-provider-payments", json={
        "id": "evt_p3", "type": "account.updated",
        "data": {"object": _account(id="acct_new", metadata={"equinesync_practice_id": pid},
                                    requirements={"currently_due": ["company.tax_id"],
                                                  "current_deadline": 1789000000})},
    }).status_code == 200
    assert len(_kyc_notes(db)) == before

    # No representative on file: every active manager is told instead.
    owner = _client(build_practice_router, VET, db)
    assert owner.delete(f"/api/service-provider/practices/{pid}/members/vet-2").status_code == 200
    _apply(db, _practice_account(pid, id="acct_new"))  # clears the cycle
    _apply(db, _practice_account(pid, id="acct_new", requirements={"currently_due": ["company.tax_id"]}))
    assert [n["user_id"] for n in _kyc_notes(db)[before:]] == ["vet-1"]

    # An individual's account is still matched first, exactly as before.
    db.users.rows.append({**FARRIER, "stripe_connect_account_id": "acct_f"})
    _apply(db, _account(id="acct_f"))
    assert next(u for u in db.users.rows if u["id"] == "farrier-1")["payout_eligibility"]["status"] == kyc.ELIGIBLE


def test_deadline_reminders_reach_the_practice_representative(monkeypatch):
    captured = _capture_audit(monkeypatch)
    _on(monkeypatch)
    monkeypatch.delenv("PROVIDER_KYC_EXTERNAL_NOTIFICATIONS_ENABLED", raising=False)
    db = _DB()
    _seed_users(db, VET, VET2)
    pid = _create(db)
    _attest(db, pid)
    _onboard(db, pid, monkeypatch)
    deadline = NOW + timedelta(days=5)
    _apply(db, _practice_account(pid, id="acct_new",
                                 requirements={"currently_due": ["company.tax_id"],
                                               "current_deadline": deadline.isoformat()}))
    db.notifications.rows.clear()
    out = asyncio.run(kyc.run_provider_kyc_reminder_tick(db, now=NOW))
    assert out["stats"] == {"scanned": 1, "reminded": 1}
    assert out["sent"] == [{"practice_id": pid, "offset_days": 7, "email": "withheld_staged_automation"}]
    assert [n["user_id"] for n in db.notifications.rows] == ["vet-1"]
    assert db.notifications.rows[0]["summary"].startswith("Willow Vet Group: Stripe still needs company.tax_id")
    assert _practice_row(db)["payout_eligibility"]["reminders_sent"] == ["7d"]
    assert captured[-1]["metadata"]["practice_id"] == pid and captured[-1]["metadata"]["offset_days"] == 7
    # Once per offset.
    assert asyncio.run(kyc.run_provider_kyc_reminder_tick(db, now=NOW))["stats"]["reminded"] == 0


# ---------------------------------------------------------------------------
# Admin: roster, detail, review, override for kind practice
# ---------------------------------------------------------------------------

def test_admin_roster_detail_review_and_override_cover_practices(monkeypatch):
    captured = _capture_audit(monkeypatch)
    _on(monkeypatch)
    db = _DB()
    _seed_users(db, VET, VET2)
    db.users.rows[0].update({"stripe_connect_account_id": "acct_1", "stripe_connect_status": "pending"})
    _apply(db, _account())  # the individual vet is eligible
    pid = _create(db)
    assert _invite(db, pid, VET2).status_code == 200 and _accept(db, pid, VET2).status_code == 200
    _attest(db, pid, user=VET2, full_name="Dr. Locum", title="Partner")
    _onboard(db, pid, monkeypatch, user=VET2)
    _apply(db, _practice_account(pid, id="acct_new",
                                 requirements={"currently_due": ["company.tax_id"], "current_deadline": 1789000000}))
    admin = auto_keyed(_client(build_admin_router, BILLING_ADMIN, db))

    roster = admin.get("/api/admin/billing/kyc/accounts").json()
    assert roster["practice_accounts_enabled"] is True and roster["count"] == 3
    prac = next(i for i in roster["items"] if i["kind"] == "practice")
    assert prac["id"] == pid and prac["practice_id"] == pid and prac["full_name"] == "Willow Vet Group"
    assert prac["business_type"] == "company" and prac["category"] == "vet" and prac["user_id"] is None
    assert prac["status"] == kyc.PENDING_VERIFICATION and prac["reasons"] == ["currently_due:company.tax_id"]
    assert prac["authorized_representative"]["user_id"] == "vet-2"
    assert roster["counts_by_status"] == {kyc.ELIGIBLE: 1, kyc.PENDING_VERIFICATION: 1, kyc.NOT_STARTED: 1}
    only = admin.get("/api/admin/billing/kyc/accounts?status=pending_verification").json()
    assert [i["kind"] for i in only["items"]] == ["practice"] and only["counts_by_status"][kyc.ELIGIBLE] == 1

    detail = admin.get(f"/api/admin/billing/kyc/accounts/practice/{pid}").json()
    assert detail["kind"] == "practice" and detail["eligibility"]["currently_due"] == ["company.tax_id"]
    assert {m["user_id"]: m["role"] for m in detail["memberships"]} == {
        "vet-1": "owner", "vet-2": "authorized_representative"}
    assert next(m for m in detail["memberships"] if m["user_id"] == "vet-2")["email"] == "vet2@example.test"
    assert detail["authorized_representative"]["user_id"] == "vet-2"
    assert [(h["from"], h["to"]) for h in detail["history"]] == [(kyc.ONBOARDING, kyc.PENDING_VERIFICATION)]
    assert admin.get("/api/admin/billing/kyc/accounts/practice/prac_missing").status_code == 404

    r = admin.post(f"/api/admin/billing/kyc/accounts/practice/{pid}/review",
                   json={"outcome": "escalate", "note": "Legal name differs from the state registry"})
    assert r.status_code == 200, r.text
    review = r.json()["review"]
    assert review["kind"] == "practice" and review["practice_id"] == pid and review["user_id"] is None
    assert review["status_at_review"] == kyc.PENDING_VERIFICATION
    ledger = db.billing_actions.rows[-1]
    assert ledger["action"] == "kyc.review" and ledger["practice_id"] == pid and ledger["provider_user_id"] is None
    assert _practice_row(db)["payout_eligibility"]["last_admin_action_id"] == ledger["id"]
    assert captured[-1]["action"] == "admin.billing.kyc.review"
    assert captured[-1]["metadata"]["practice_id"] == pid and captured[-1]["metadata"]["kind"] == "practice"
    detail = admin.get(f"/api/admin/billing/kyc/accounts/practice/{pid}").json()
    assert [rv["outcome"] for rv in detail["reviews"]] == ["escalate"]
    assert [a["action"] for a in detail["actions"]] == ["kyc.review"]
    # The individual's detail does not pick up the practice's review or ledger rows.
    vet_detail = admin.get("/api/admin/billing/kyc/accounts/individual/vet-1").json()
    assert vet_detail["reviews"] == [] and vet_detail["actions"] == []

    r = admin.post(f"/api/admin/billing/kyc/accounts/practice/{pid}/override",
                   json={"action": "hold", "reason": "Registry mismatch under review"})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == kyc.ADMIN_HOLD and r.json()["eligibility"]["status"] == kyc.ADMIN_HOLD
    row = _practice_row(db)
    assert practices.practice_status(row) == kyc.ADMIN_HOLD
    assert practices.checkout_block_reason({**row, "stripe_connect_status": "active"}) == \
        "This provider can't take new payments while EquineSync reviews the account."
    assert db.billing_actions.rows[-1]["action"] == "kyc.override.hold"
    assert db.billing_actions.rows[-1]["practice_id"] == pid
    r = admin.post(f"/api/admin/billing/kyc/accounts/practice/{pid}/override",
                   json={"action": "lift", "reason": "Registry updated"})
    assert r.status_code == 200 and r.json()["status"] == kyc.PENDING_VERIFICATION
    assert practices.practice_status(_practice_row(db)) == kyc.PENDING_VERIFICATION
    # No verb widens: the override body still only knows hold and lift.
    assert admin.post(f"/api/admin/billing/kyc/accounts/practice/{pid}/override",
                      json={"action": "eligible", "reason": "no"}).status_code == 422

    # Platform billing authority is required for the practice kind as for individuals.
    for who in (SUPPORT_ADMIN, VET):
        c = _client(build_admin_router, who, db)
        assert c.get(f"/api/admin/billing/kyc/accounts/practice/{pid}").status_code == 403
        assert c.post(f"/api/admin/billing/kyc/accounts/practice/{pid}/review",
                      json={"outcome": "cleared", "note": "fine"}).status_code == 403
        assert c.post(f"/api/admin/billing/kyc/accounts/practice/{pid}/override",
                      json={"action": "hold", "reason": "hold it"}).status_code == 403
    assert "Jane" not in json.dumps(detail)


# ---------------------------------------------------------------------------
# Wiring and documentation
# ---------------------------------------------------------------------------

def test_server_registers_the_practice_router_behind_the_facility_gate():
    server = (BACKEND / "server.py").read_text(encoding="utf-8")
    assert "from routes.provider_practices import build_router as build_provider_practices_router" in server
    block = server.split("# KYC-2 — practice-level Connected Accounts", 1)[1]
    block = block.split("# G1 — barn invoice collection", 1)[0]
    assert "build_provider_practices_router(" in block and "dependencies=PRODUCT_FACILITY_DEPS)" in block
    assert "PRODUCT_FACILITY_DEPS_OPTIONAL_AUTH" not in block  # no anonymous route lives here
    # Outside the BN13 intake span those tests scan for the facility gate.
    assert server.index("# KYC-2 — practice-level Connected Accounts") > server.index("# Notifications")
    lifespan = (BACKEND / "core" / "lifespan.py").read_text(encoding="utf-8")
    assert ('db.provider_practice_memberships.create_index(\n'
            '                [("practice_id", 1), ("user_id", 1)], unique=True') in lifespan


def test_practice_flag_is_documented_where_operators_look():
    assert (BACKEND / ".env.example").read_text(encoding="utf-8").count(FLAG) == 1
    plan = (ROOT / "docs" / "V5_PRODUCTION_CUTOVER_PLAN.md").read_text(encoding="utf-8")
    assert f"`{FLAG}`" in plan and "Practice-level Connected Accounts" in plan
    doc = (ROOT / "docs" / "PROVIDER_KYC_PRACTICE_ARCHITECTURE.md").read_text(encoding="utf-8")
    # KYC-3 shipped after KYC-2 (FD-2026-09-09-09); test_provider_practice_payee.py pins its own status.
    assert "KYC-2 BUILT" in doc and "KYC-3 BUILT" in doc
    assert "backend/tests/test_provider_practices.py" in doc
    for role in practices.ROLES:
        assert f"`{role}`" in doc
    for status in practices.STATUSES:
        assert f"`{status}`" in doc
    assert f"`{practices.NO_AUTHORIZED_REPRESENTATIVE}`" in doc
    # Stripe's free-text error reason is never stored by the practice code either.
    for path in ("core/provider_practices.py", "routes/provider_practices.py"):
        assert 'get("reason")' not in (BACKEND / path).read_text(encoding="utf-8")


def _actions(captured):
    return [c["action"] for c in captured]


def test_a_practice_account_is_read_again_from_stripe(monkeypatch):
    """FF-33-R004: the resync covers the practice kind, ledgered against the practice."""
    captured = _capture_audit(monkeypatch)
    _on(monkeypatch)
    db = _DB()
    _seed_users(db, VET, VET2)
    pid = _create(db)
    assert _invite(db, pid, VET2).status_code == 200 and _accept(db, pid, VET2).status_code == 200
    _attest(db, pid, user=VET2, full_name="Dr. Locum", title="Partner")
    _onboard(db, pid, monkeypatch, user=VET2)
    _apply(db, _practice_account(pid, id="acct_new", requirements={"currently_due": ["company.tax_id"]}))
    assert practices.practice_status(_practice_row(db)) == kyc.PENDING_VERIFICATION
    monkeypatch.setenv("FINANCE_FEATURES", "connect_resync")
    fake = _RetrieveStripe(_practice_account(pid, id="acct_new"))
    monkeypatch.setattr("routes.admin_billing_actions.stripe_client", lambda *a, **k: fake)
    admin = _client(build_admin_router, BILLING_ADMIN, db)
    r = admin.post(f"/api/admin/billing/kyc/accounts/practice/{pid}/resync", json={"reason": "Webhook lost"},
                   headers={"Idempotency-Key": "practice-resync-1"})  # it runs under the action runner
    assert r.status_code == 200, r.text
    assert (r.json()["previous_status"], r.json()["status"]) == (kyc.PENDING_VERIFICATION, kyc.ELIGIBLE)
    assert fake.calls == ["acct_new"] and practices.practice_status(_practice_row(db)) == kyc.ELIGIBLE
    entry = db.billing_actions.rows[-1]
    assert (entry["action"], entry["practice_id"], entry["provider_user_id"]) == ("kyc.resync", pid, None)
    assert captured[-1]["action"] == "admin.billing.kyc.resync" and captured[-1]["metadata"]["practice_id"] == pid
