"""FF-26-R007: a practice's Authorized Representative counts only while their
own account is current (core/provider_practices.with_current_representative).

The practice row's pointer is re-pointed on membership changes only; an
account suspension, deletion or termination does not touch the membership.
Same fake DB, fake Stripe and quiet audit as the KYC-3 tests; no network.
"""
from __future__ import annotations

import asyncio
import copy

import pytest

from test_provider_practice_payee import (  # noqa: F401  (autouse fixture)
    BILLING_ADMIN, OWNER, VET, VET2, _DB, _attest, _accept, _client, _eligible_practice, _horse, _invite, _invoice,
    _on, _practice, _quiet_audit, _seed, _seed_vet_account, _stripe,
)
from core import provider_kyc as kyc
from core import provider_payee as payee
from core import provider_practices as practices
from routes.admin_billing_actions import build_router as build_admin_router
from routes.provider_practices import build_router as build_practice_router
from routes.service_provider_payments import build_router as build_provider_router
from audit_test_support import fake_audit_store


@pytest.fixture(autouse=True)
def _acknowledging_audit_store(monkeypatch):
    """D-08a (G1c): the KYC roster and account reads are fail-closed reads; their access row must be acknowledged before the answer leaves, so the fake
    app gets an in-memory acknowledging audit store. The read is refused with 503 otherwise."""
    return fake_audit_store(monkeypatch)

NOT_CURRENT = [{"account_status": "suspended"}, {"disabled": True}, {"account_status": "deleted"},
               {"status": "suspended"}, {"role_status": "pending_review"}]


def _user(db, uid):
    return next(u for u in db.users.rows if u["id"] == uid)


def _setup(monkeypatch, *, second_attester=False):
    _on(monkeypatch)
    calls = _stripe(monkeypatch)
    db = _DB()
    _seed_vet_account(db)
    _horse(db)
    pid = _eligible_practice(db, monkeypatch)
    if second_attester:
        _seed(db, VET2)
        assert _invite(db, pid, VET2, role="practitioner").status_code == 200
        assert _accept(db, pid, VET2).status_code == 200
        _attest(db, pid, user=VET2, full_name="Dr. Locum", title="Partner")
        _horse(db, VET2)
        assert _practice(db, pid)["authorized_representative"]["user_id"] == VET["id"]
    return db, pid, calls


@pytest.mark.parametrize("change", NOT_CURRENT)
def test_a_representative_who_is_no_longer_current_freezes_the_practice(monkeypatch, change):
    db, pid, calls = _setup(monkeypatch)
    invoice = _invoice(db, VET).json()
    assert invoice["payee_kind"] == "practice"
    stored = copy.deepcopy(_practice(db, pid))
    _user(db, VET["id"]).update(change)

    seen = asyncio.run(practices.with_current_representative(db, _practice(db, pid)))
    assert seen["authorized_representative"] is None
    assert practices.practice_status(seen) == kyc.RESTRICTED
    assert practices.practice_reasons(seen)[-1] == practices.NO_AUTHORIZED_REPRESENTATIVE
    assert _practice(db, pid) == stored  # read-time overlay only; nothing is written

    before = len(calls)
    checkout = _client(build_provider_router, OWNER, db).post(f"/api/provider-invoices/{invoice['id']}/checkout")
    assert checkout.status_code == 409
    assert checkout.json()["detail"] == "This practice has no Authorized Representative on file."
    assert len(calls) == before

    choices = asyncio.run(payee.practice_choices(db, VET2 | {"id": VET["id"]}))
    assert [(p["id"], ok) for p, _, ok in choices] == [(pid, False)]


def test_another_current_attester_keeps_the_practice_payable(monkeypatch):
    db, pid, calls = _setup(monkeypatch, second_attester=True)
    invoice = _invoice(db, VET2, payee={"kind": "practice", "practice_id": pid}).json()
    _user(db, VET["id"]).update({"account_status": "suspended"})
    seen = asyncio.run(practices.with_current_representative(db, _practice(db, pid)))
    assert seen["authorized_representative"]["user_id"] == VET2["id"]
    assert practices.practice_status(seen) == kyc.ELIGIBLE
    checkout = _client(build_provider_router, OWNER, db).post(f"/api/provider-invoices/{invoice['id']}/checkout")
    assert checkout.status_code == 200, checkout.text
    assert calls[-1]["params"]["payment_intent_data"]["transfer_data"]["destination"] == "acct_prac"


def test_a_current_representative_leaves_the_row_untouched(monkeypatch):
    db, pid, _ = _setup(monkeypatch, second_attester=True)
    row = _practice(db, pid)
    assert asyncio.run(practices.with_current_representative(db, row)) is row


def test_reinstatement_restores_eligibility(monkeypatch):
    db, pid, _ = _setup(monkeypatch)
    _user(db, VET["id"]).update({"account_status": "suspended"})
    assert practices.practice_status(asyncio.run(practices.with_current_representative(
        db, _practice(db, pid)))) == kyc.RESTRICTED
    _user(db, VET["id"]).update({"account_status": "active"})
    assert practices.practice_status(asyncio.run(practices.with_current_representative(
        db, _practice(db, pid)))) == kyc.ELIGIBLE


def test_practice_views_show_the_freeze_and_the_next_action(monkeypatch):
    db, pid, _ = _setup(monkeypatch, second_attester=True)
    _user(db, VET["id"]).update({"disabled": True})
    _user(db, VET2["id"]).update({"account_status": "suspended"})
    # A third member, still current, reads the practice.
    third = {"id": "vet-3", "role": "veterinarian", "barn_id": "barn-1", "email": "vet3@example.test",
             "full_name": "Dr. Third"}
    _seed(db, third)
    assert _invite(db, pid, third, by=VET).status_code == 200 and _accept(db, pid, third).status_code == 200
    client = _client(build_practice_router, third, db)
    detail = client.get(f"/api/service-provider/practices/{pid}").json()
    assert detail["payout_eligibility"]["status"] == kyc.RESTRICTED
    assert detail["payout_eligibility"]["has_authorized_representative"] is False
    assert detail["payout_eligibility"]["next_action"] == "attest_authorized_representative"
    listed = client.get("/api/service-provider/practices").json()["items"][0]
    assert listed["payout_eligibility"]["status"] == kyc.RESTRICTED


def test_onboarding_link_needs_an_attester_whose_account_is_current(monkeypatch):
    _on(monkeypatch)
    _stripe(monkeypatch)
    db = _DB()
    _seed(db, VET)
    client = _client(build_practice_router, VET, db)
    pid = client.post("/api/service-provider/practices",
                      json={"name": "Solo Vets", "legal_name": "Solo Vets LLC", "category": "vet"}).json()["practice"]["id"]
    _attest(db, pid, user=VET)
    # The stored user row the attestation belongs to stops being current; the
    # session gate is the router's fake here, so only the new check refuses.
    _user(db, VET["id"]).update({"account_status": "suspended"})
    r = client.post(f"/api/service-provider/practices/{pid}/connect/onboarding-link")
    assert r.status_code == 409 and "Authorized Representative" in r.json()["detail"]


def test_step_up_notices_go_only_to_current_managers(monkeypatch):
    db, pid, _ = _setup(monkeypatch, second_attester=True)
    _user(db, VET["id"]).update({"account_status": "suspended"})
    recipients = asyncio.run(kyc.practice_recipients(db, _practice(db, pid)))
    assert [u["id"] for u in recipients] == [VET2["id"]]
    _user(db, VET2["id"]).update({"disabled": True})
    # No current representative: the fallback to managers also skips non-current accounts.
    assert asyncio.run(kyc.practice_recipients(db, _practice(db, pid))) == []


def test_admin_roster_and_detail_show_the_current_status(monkeypatch):
    db, pid, _ = _setup(monkeypatch)
    _user(db, VET["id"]).update({"account_status": "suspended"})
    admin = _client(build_admin_router, BILLING_ADMIN, db)
    roster = admin.get("/api/admin/billing/kyc/accounts", params={"status": kyc.RESTRICTED})
    assert roster.status_code == 200, roster.text
    item = next(i for i in roster.json()["items"] if i.get("practice_id") == pid)
    assert item["authorized_representative"] is None
    detail = admin.get(f"/api/admin/billing/kyc/accounts/practice/{pid}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["status"] == kyc.RESTRICTED
    assert practices.NO_AUTHORIZED_REPRESENTATIVE in detail.json()["reasons"]
    # The detail keeps the stored pointer, so an admin sees who attested.
    assert detail.json()["authorized_representative"]["user_id"] == VET["id"]
    assert _practice(db, pid)["authorized_representative"]["user_id"] == VET["id"]  # stored row unchanged


def test_a_representative_with_no_user_row_fails_closed(monkeypatch):
    db, pid, _ = _setup(monkeypatch)
    db.users.rows[:] = [u for u in db.users.rows if u["id"] != VET["id"]]
    seen = asyncio.run(practices.with_current_representative(db, _practice(db, pid)))
    assert practices.practice_status(seen) == kyc.RESTRICTED


def test_payee_resolution_and_options_see_the_freeze(monkeypatch):
    db, pid, _ = _setup(monkeypatch)
    _user(db, VET["id"]).update({"account_status": "suspended"})
    asking = dict(_user(db, VET["id"]))
    with pytest.raises(payee.PayeeError) as refused:
        asyncio.run(payee.resolve_payee(db, asking, {"kind": "practice", "practice_id": pid}))
    assert refused.value.status == 409 and "restricted" in refused.value.message
    options = asyncio.run(payee.payee_options(db, asking))
    assert options["default"]["kind"] == "individual"
    assert [p["status"] for p in options["practices"]] == [kyc.RESTRICTED]


def test_an_existing_practice_invoice_stays_frozen_with_the_flag_off(monkeypatch):
    db, pid, calls = _setup(monkeypatch)
    invoice = _invoice(db, VET).json()
    _user(db, VET["id"]).update({"account_status": "suspended"})
    monkeypatch.delenv("PROVIDER_PRACTICE_ACCOUNTS_ENABLED")
    before = len(calls)
    checkout = _client(build_provider_router, OWNER, db).post(f"/api/provider-invoices/{invoice['id']}/checkout")
    assert checkout.status_code == 409 and len(calls) == before
