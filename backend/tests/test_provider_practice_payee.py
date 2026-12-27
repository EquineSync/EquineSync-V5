"""KYC-3 — practice as payee (FD-2026-09-09-09, FD-2026-09-09-10).

Founder decisions, 9 Sep 2026: the practice flag and KYC-3 are launch
scope; a practice member may invoice either individually or through the
practice, with the choice captured per invoice, auditable, and visible to
admins. docs/PROVIDER_KYC_PRACTICE_ARCHITECTURE.md §6 lists the tests KYC-3
must carry; each is here by name:

  * resolution rules per §3.5 including the multi-practice choice;
  * refund reverses from the stored payee;
  * fee tier on the practice applied at checkout;
  * nothing changes with the flag off.

Plus: the owner-facing "billed by", the admin view of every invoice's payee,
the practice fee-tier endpoint, and the wiring. Same fake DB, fake Stripe,
and captured audit as the KYC-1 and KYC-2 tests; no network.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
if str(BACKEND / "tests") not in sys.path:
    sys.path.insert(0, str(BACKEND / "tests"))

from idempotency_test_support import auto_keyed  # noqa: E402
import test_provider_kyc_eligibility as K  # noqa: E402
from test_provider_kyc_eligibility import (  # noqa: E402
    BILLING_ADMIN, OWNER, SUPPORT_ADMIN, VET, _account, _capture_audit, _client,
)
from test_provider_practices import (  # noqa: E402
    FARRIER, _accept, _apply, _attest, _create, _invite, _on, _onboard, _practice_account,
)

from core import provider_kyc as kyc  # noqa: E402
from core import provider_payee as payee  # noqa: E402
from core import provider_practices as practices  # noqa: E402
from routes.admin_billing_actions import build_router as build_admin_router  # noqa: E402
from routes.provider_practices import build_router as build_practice_router  # noqa: E402
from routes.service_provider_payments import build_router as build_provider_router  # noqa: E402

FLAG = "PROVIDER_PRACTICE_ACCOUNTS_ENABLED"
INVOICES = "/api/service-provider/invoices"
PRACTICE_NAME = "Willow Vet Group"
# A second practitioner in the same barn as the owner and the horse (the
# KYC-2 fixture's VET2 lives in barn-2, and invoices are barn-stamped).
VET2 = {"id": "vet-2", "role": "veterinarian", "barn_id": "barn-1", "email": "vet2@example.test",
        "full_name": "Dr. Locum"}


@pytest.fixture(autouse=True)
def _quiet_audit(monkeypatch):
    """Every write here is audited; keep the audit off the real Motor client
    (tests that need the entries call _capture_audit, which replaces this)."""
    async def record(**kwargs):
        return None

    monkeypatch.setattr("core.audit.record", record)


# ---------------------------------------------------------------------------
# Harness: the KYC fake DB, with list-form sort (the invoice routes use it)
# and a fake Stripe that also answers refunds.
# ---------------------------------------------------------------------------

class _Cursor(K._Cursor):
    def sort(self, field, direction=1):
        if isinstance(field, list):
            field, direction = field[0]
        return super().sort(field, direction)


class _Coll(K._Coll):
    def find(self, query=None, projection=None):
        return _Cursor([r for r in self.rows if K._matches(r, query or {})])


class _DB(K._DB):
    def __getitem__(self, name):
        colls = object.__getattribute__(self, "_colls")
        if name not in colls:
            colls[name] = _Coll(name, self)
        return colls[name]

    def touched(self, name: str) -> bool:
        return name in object.__getattribute__(self, "_colls")


class _Stripe(K._FakeStripe):
    def __init__(self, calls):
        super().__init__(calls)
        self.refunds = type("R", (), {"create": self._refund_create})()

    def _refund_create(self, params, options=None):
        self.calls.append({"kind": "refund", "params": params, "options": options})
        # a Stripe refund object always carries amount, payment_intent and status; the route judges them (R-420-D02)
        return K._FakeStripeObj({"id": "re_test_1", "status": "succeeded", "amount": params.get("amount"),
                                 "payment_intent": params.get("payment_intent")})


def _stripe(monkeypatch) -> List[Dict[str, Any]]:
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_kyc3_proof")
    calls: List[Dict[str, Any]] = []
    for target in ("routes.service_provider_payments.stripe_client", "routes.admin_billing_actions.stripe_client",
                   "routes.provider_practices.stripe_client"):
        monkeypatch.setattr(target, lambda api_key=None, calls=calls: _Stripe(calls))
    return calls


def _seed(db: _DB, *users: Dict[str, Any]) -> None:
    for u in users:
        if not any(r["id"] == u["id"] for r in db.users.rows):
            db.users.rows.append(dict(u))


def _seed_vet_account(db: _DB, user=VET, account_id="acct_1", **over) -> None:
    _seed(db, {**user, "stripe_connect_account_id": account_id, "stripe_connect_status": "pending", **over})
    _apply(db, _account(id=account_id, metadata={"equinesync_user_id": user["id"]}))


def _horse(db: _DB, provider=VET, horse_id="horse-1", name="Bella") -> None:
    if not any(h["id"] == horse_id for h in db.horses.rows):
        db.horses.rows.append({"id": horse_id, "barn_id": "barn-1", "owner_id": OWNER["id"], "name": name})
    db.horse_provider_assignments.rows.append({
        "id": f"hpa-{provider['id']}-{horse_id}", "horse_id": horse_id, "barn_id": "barn-1",
        "provider_user_id": provider["id"], "status": "active",
        "category": practices.CATEGORY_BY_ROLE.get(provider["role"], "service"),
    })


def _eligible_practice(db: _DB, monkeypatch, *, owner=VET, account_id="acct_prac", name=PRACTICE_NAME,
                       members=()) -> str:
    """A practice with an attested owner, an Express account, and Stripe
    saying eligible; ``members`` join as practitioners."""
    _seed(db, owner)
    client = _client(build_practice_router, owner, db)
    r = client.post("/api/service-provider/practices",
                    json={"name": name, "legal_name": f"{name} LLC", "category": "vet"})
    assert r.status_code == 200, r.text
    pid = r.json()["practice"]["id"]
    _attest(db, pid, user=owner)
    _onboard(db, pid, monkeypatch, user=owner)
    _practice(db, pid)["stripe_connect_account_id"] = account_id  # the fake Stripe always mints acct_new
    _apply(db, _practice_account(pid, id=account_id))
    for member in members:
        _seed(db, member)
        assert _invite(db, pid, member, by=owner).status_code == 200
        assert _accept(db, pid, member).status_code == 200
    assert practices.practice_status(_practice(db, pid)) == kyc.ELIGIBLE
    return pid


def _practice(db: _DB, pid: str) -> Dict[str, Any]:
    return next(p for p in db.provider_practices.rows if p["id"] == pid)


def _invoice(db: _DB, user, **extra) -> Any:
    body = {"horse_id": "horse-1", "items": [{"description": "Exam", "amount": 100}], **extra}
    return _client(build_provider_router, user, db).post(INVOICES, json=body)


def _payee_of(r) -> Dict[str, Any]:
    assert r.status_code == 200, r.text
    return {k: r.json().get(k) for k in payee.INVOICE_PAYEE_FIELDS}


def _paid_practice_invoice(db: _DB, pid: str, **over) -> Dict[str, Any]:
    row = {
        "id": "pinv-paid", "barn_id": "barn-1", "owner_id": OWNER["id"], "provider_user_id": VET["id"],
        "provider_name": "Dr. Vet", "horse_name": "Bella", "total": 100.0, "status": "paid",
        "stripe_payment_intent_id": "pi_test_1", "refunded_amount_cents": 0,
        "payee_kind": "practice", "payee_id": pid, "payee_name": PRACTICE_NAME,
        "payee_connect_account_id": "acct_prac", "payee_choice": "requested", "billed_by": PRACTICE_NAME,
        **over,
    }
    db.provider_invoices.rows.append(row)
    return row


# ---------------------------------------------------------------------------
# Required: nothing changes with the flag off
# ---------------------------------------------------------------------------

def test_nothing_changes_with_the_flag_off(monkeypatch):
    monkeypatch.delenv(FLAG, raising=False)
    captured = _capture_audit(monkeypatch)
    calls = _stripe(monkeypatch)
    db = _DB()
    _seed_vet_account(db)
    _horse(db)

    r = _invoice(db, VET)
    assert _payee_of(r) == {
        "payee_kind": "individual", "payee_id": "vet-1", "payee_name": "Dr. Vet",
        "payee_connect_account_id": "acct_1", "payee_choice": "default_individual",
        "payee_membership_role": None, "billed_by": "Dr. Vet",
    }
    assert captured[-1]["action"] == "provider_invoice.created"
    assert captured[-1]["metadata"]["payee_kind"] == "individual"
    assert captured[-1]["metadata"]["payee_choice"] == "default_individual"
    # The practice collections were never consulted.
    assert not db.touched("provider_practice_memberships") and not db.touched("provider_practices")
    # A practice payee is as unknown as every other practice surface; an
    # explicit individual choice is recorded as such.
    assert _invoice(db, VET, payee={"kind": "practice", "practice_id": "prac_x"}).status_code == 404
    assert _payee_of(_invoice(db, VET, payee={"kind": "individual"}))["payee_choice"] == "requested"
    options = _client(build_provider_router, VET, db).get("/api/service-provider/payee-options").json()
    assert options["practice_accounts_enabled"] is False and options["practices"] == []
    assert options["default"] == {"kind": "individual", "choice": "default_individual"}
    assert options["individual"]["status"] == kyc.ELIGIBLE

    # Checkout pays the practitioner's own account, exactly as before.
    invoice_id = r.json()["id"]
    c = _client(build_provider_router, OWNER, db).post(f"/api/provider-invoices/{invoice_id}/checkout")
    assert c.status_code == 200, c.text
    params = calls[-1]["params"]
    assert params["payment_intent_data"]["transfer_data"]["destination"] == "acct_1"
    assert params["payment_intent_data"]["application_fee_amount"] == 600  # FD-2026-09-28-39: 6% of $100, tiers retired
    assert params["payment_intent_data"]["metadata"]["payee_kind"] == "individual"
    assert params["line_items"][0]["price_data"]["product_data"]["name"] == "Dr. Vet — Bella"
    row = next(i for i in db.provider_invoices.rows if i["id"] == invoice_id)
    assert row["payee_connect_account_id"] == "acct_1" and row["payee_kind"] == "individual"
    # An invoice from before KYC-3 (no payee fields at all) still checks out to the practitioner.
    db.provider_invoices.rows.append({"id": "pinv-legacy", "barn_id": "barn-1", "owner_id": OWNER["id"],
                                      "provider_user_id": "vet-1", "provider_name": "Dr. Vet",
                                      "horse_name": "Bella", "total": 50.0, "status": "open"})
    c = _client(build_provider_router, OWNER, db).post("/api/provider-invoices/pinv-legacy/checkout")
    assert c.status_code == 200, c.text
    assert calls[-1]["params"]["payment_intent_data"]["transfer_data"]["destination"] == "acct_1"


# ---------------------------------------------------------------------------
# Required: resolution rules per §3.5
# ---------------------------------------------------------------------------

def test_resolution_rules_per_3_5(monkeypatch):
    _on(monkeypatch)
    captured = _capture_audit(monkeypatch)
    _stripe(monkeypatch)
    db = _DB()
    _seed_vet_account(db)
    _seed_vet_account(db, VET2, account_id="acct_2")
    _seed(db, FARRIER)
    _horse(db)
    _horse(db, VET2)
    _horse(db, FARRIER)
    pid = _eligible_practice(db, monkeypatch, members=(VET2,))

    # 1. One eligible practice and no choice: the practice, recorded as the §3.5 default.
    r = _invoice(db, VET)
    assert _payee_of(r) == {
        "payee_kind": "practice", "payee_id": pid, "payee_name": PRACTICE_NAME,
        "payee_connect_account_id": "acct_prac", "payee_choice": "only_eligible_practice",
        "payee_membership_role": "owner", "billed_by": PRACTICE_NAME,
    }
    assert r.json()["provider_user_id"] == "vet-1" and r.json()["provider_name"] == "Dr. Vet"
    assert captured[-1]["action"] == "provider_invoice.created"
    assert captured[-1]["metadata"]["payee_kind"] == "practice" and captured[-1]["metadata"]["payee_id"] == pid
    assert captured[-1]["metadata"]["payee_choice"] == "only_eligible_practice"

    # 2. The practitioner chooses per invoice (FD-2026-09-09-10).
    solo = _payee_of(_invoice(db, VET2, payee={"kind": "individual"}))
    assert solo["payee_kind"] == "individual" and solo["payee_id"] == "vet-2"
    assert solo["payee_connect_account_id"] == "acct_2" and solo["payee_choice"] == "requested"
    through = _payee_of(_invoice(db, VET2, payee={"kind": "practice", "practice_id": pid}))
    assert through["payee_kind"] == "practice" and through["payee_choice"] == "requested"
    assert through["payee_membership_role"] == "practitioner"

    # 3. Not a member: the individual, by default and on request; naming the practice is refused.
    assert _payee_of(_invoice(db, FARRIER))["payee_choice"] == "default_individual"
    assert _invoice(db, FARRIER, payee={"kind": "practice", "practice_id": pid}).status_code == 403

    # 4. A billing-role member may not invoice through the practice.
    assert _invite(db, pid, FARRIER, role="billing").status_code == 200
    assert _accept(db, pid, FARRIER).status_code == 200
    assert _payee_of(_invoice(db, FARRIER))["payee_kind"] == "individual"
    assert _invoice(db, FARRIER, payee={"kind": "practice", "practice_id": pid}).status_code == 403

    # 5. A suspended practitioner falls back to individual until reactivated.
    owner = _client(build_practice_router, VET, db)
    assert owner.patch(f"/api/service-provider/practices/{pid}/members/vet-2",
                       json={"status": "suspended"}).status_code == 200
    assert _payee_of(_invoice(db, VET2))["payee_kind"] == "individual"
    assert _invoice(db, VET2, payee={"kind": "practice", "practice_id": pid}).status_code == 403

    # 6. Malformed requests.
    assert _invoice(db, VET, payee={"kind": "practice"}).status_code == 422
    assert _invoice(db, VET, payee={"kind": "practice", "practice_id": "prac_nope"}).status_code == 404
    assert _invoice(db, VET, payee={"kind": "bogus"}).status_code == 422

    # The options endpoint tells the form the same thing.
    options = _client(build_provider_router, VET2, db).get("/api/service-provider/payee-options").json()
    assert options["practice_accounts_enabled"] is True
    assert options["practices"] == []  # suspended: no invoicing membership
    assert options["default"]["kind"] == "individual"
    options = _client(build_provider_router, VET, db).get("/api/service-provider/payee-options").json()
    assert [p["practice_id"] for p in options["practices"]] == [pid]
    assert options["practices"][0]["eligible"] is True and options["practices"][0]["membership_role"] == "owner"
    assert options["default"] == {"kind": "practice", "practice_id": pid, "choice": "only_eligible_practice"}


def test_an_ineligible_practice_never_becomes_the_payee(monkeypatch):
    _on(monkeypatch)
    _stripe(monkeypatch)
    db = _DB()
    _seed_vet_account(db)
    _horse(db)
    pid = _create(db)  # owner membership, no attestation, no account

    assert _payee_of(_invoice(db, VET))["payee_kind"] == "individual"
    r = _invoice(db, VET, payee={"kind": "practice", "practice_id": pid})
    assert r.status_code == 409 and "payout eligibility: not_started" in r.json()["detail"]
    options = _client(build_provider_router, VET, db).get("/api/service-provider/payee-options").json()
    assert options["practices"][0]["eligible"] is False and options["practices"][0]["status"] == kyc.NOT_STARTED
    assert options["default"]["kind"] == "individual"

    # Eligible after attestation, account, and Stripe's say-so...
    _attest(db, pid)
    _onboard(db, pid, monkeypatch)
    _apply(db, _practice_account(pid, id="acct_new"))
    assert _payee_of(_invoice(db, VET))["payee_kind"] == "practice"
    # ...and back to individual the moment the last representative is gone
    # (restricted) or an admin holds the practice.
    _seed(db, VET2)
    _horse(db, VET2)
    assert _invite(db, pid, VET2, role="owner").status_code == 200 and _accept(db, pid, VET2).status_code == 200
    r = _client(build_practice_router, VET2, db).patch(
        f"/api/service-provider/practices/{pid}/members/vet-1", json={"status": "suspended"})
    assert r.status_code == 200, r.text
    assert practices.practice_status(_practice(db, pid)) == kyc.RESTRICTED
    assert _payee_of(_invoice(db, VET2))["payee_kind"] == "individual"
    r = _invoice(db, VET2, payee={"kind": "practice", "practice_id": pid})
    assert r.status_code == 409 and "payout eligibility: restricted" in r.json()["detail"]
    _attest(db, pid, user=VET2, full_name="Dr. Locum", title="Partner")
    assert _payee_of(_invoice(db, VET2))["payee_kind"] == "practice"
    hold = auto_keyed(_client(build_admin_router, BILLING_ADMIN, db)).post(
        f"/api/admin/billing/kyc/accounts/practice/{pid}/override", json={"action": "hold", "reason": "Dispute", "operation_id": "op-test-00001"})
    assert hold.status_code == 200, hold.text
    assert _payee_of(_invoice(db, VET2))["payee_kind"] == "individual"


# ---------------------------------------------------------------------------
# Required: the multi-practice choice
# ---------------------------------------------------------------------------

def test_two_eligible_practices_require_an_explicit_choice(monkeypatch):
    _on(monkeypatch)
    _stripe(monkeypatch)
    db = _DB()
    _seed_vet_account(db)
    _horse(db)
    first = _eligible_practice(db, monkeypatch)
    second = _eligible_practice(db, monkeypatch, account_id="acct_prac2", name="Locum Vets")

    r = _invoice(db, VET)
    assert r.status_code == 422, r.text
    detail = r.json()["detail"]
    assert detail["code"] == "payee_choice_required"
    assert [(o["kind"], o.get("practice_id")) for o in detail["options"]] == [
        ("individual", None), ("practice", first), ("practice", second)]
    assert db.provider_invoices.rows == []
    options = _client(build_provider_router, VET, db).get("/api/service-provider/payee-options").json()
    assert options["default"] == {"kind": None, "choice": "payee_choice_required"}

    chosen = _payee_of(_invoice(db, VET, payee={"kind": "practice", "practice_id": second}))
    assert chosen["payee_id"] == second and chosen["billed_by"] == "Locum Vets"
    assert chosen["payee_connect_account_id"] == "acct_prac2" and chosen["payee_choice"] == "requested"
    assert _payee_of(_invoice(db, VET, payee={"kind": "individual"}))["payee_kind"] == "individual"


# ---------------------------------------------------------------------------
# Required: fee tier on the practice applied at checkout
# ---------------------------------------------------------------------------

def test_checkout_pays_the_practice_with_its_own_tier_and_block_rule(monkeypatch):
    _on(monkeypatch)
    captured = _capture_audit(monkeypatch)
    calls = _stripe(monkeypatch)
    db = _DB()
    _seed_vet_account(db, provider_billing_tier="free")  # the practitioner's own tier: 2.0%
    _horse(db)
    pid = _eligible_practice(db, monkeypatch)
    admin = auto_keyed(_client(build_admin_router, BILLING_ADMIN, db))
    assert admin.put(f"/api/admin/billing/practices/{pid}/fee-tier",
                     json={"tier": "pro", "reason": "Group contract"}).status_code == 200

    through = _invoice(db, VET).json()
    solo = _invoice(db, VET, payee={"kind": "individual"}).json()
    owner = _client(build_provider_router, OWNER, db)

    c = owner.post(f"/api/provider-invoices/{through['id']}/checkout")
    assert c.status_code == 200, c.text
    params = calls[-1]["params"]
    assert params["payment_intent_data"]["transfer_data"]["destination"] == "acct_prac"
    assert params["payment_intent_data"]["application_fee_amount"] == 600  # FD-2026-09-28-39: one rate, the practice's tier is retired
    assert params["payment_intent_data"]["metadata"] == {"provider_invoice_id": through["id"], "payee_kind": "practice"}
    # FF-33-R001 (Q35 on #1670): the session names the account it pays, the practice's, for the checkout lookup.
    assert params["metadata"]["provider_connect_account_id"] == "acct_prac"
    assert params["line_items"][0]["price_data"]["product_data"]["name"] == f"{PRACTICE_NAME} — Bella"
    row = next(i for i in db.provider_invoices.rows if i["id"] == through["id"])
    assert row["payee_connect_account_id"] == "acct_prac" and row["platform_fee_cents"] == 600
    assert captured[-1]["action"] == "provider_invoice.checkout_created"
    assert captured[-1]["metadata"]["payee_kind"] == "practice" and captured[-1]["metadata"]["payee_id"] == pid

    c = owner.post(f"/api/provider-invoices/{solo['id']}/checkout")
    assert c.status_code == 200, c.text
    params = calls[-1]["params"]
    assert params["payment_intent_data"]["transfer_data"]["destination"] == "acct_1"
    assert params["payment_intent_data"]["application_fee_amount"] == 600  # FD-2026-09-28-39: one rate whatever the practitioner's tier
    assert params["line_items"][0]["price_data"]["product_data"]["name"] == "Dr. Vet — Bella"

    # The practice's block rule: the last-representative freeze, then an admin hold.
    later = _invoice(db, VET).json()
    _seed(db, VET2)
    assert _invite(db, pid, VET2, role="owner").status_code == 200 and _accept(db, pid, VET2).status_code == 200
    r = _client(build_practice_router, VET2, db).patch(
        f"/api/service-provider/practices/{pid}/members/vet-1", json={"status": "suspended"})
    assert r.status_code == 200, r.text
    before = len(calls)
    c = owner.post(f"/api/provider-invoices/{later['id']}/checkout")
    assert c.status_code == 409 and c.json()["detail"] == "This practice has no Authorized Representative on file."
    _attest(db, pid, user=VET2, full_name="Dr. Locum", title="Partner")
    hold = admin.post(f"/api/admin/billing/kyc/accounts/practice/{pid}/override",
                      json={"action": "hold", "reason": "Dispute", "operation_id": "op-test-00002"})
    assert hold.status_code == 200, hold.text
    c = owner.post(f"/api/provider-invoices/{later['id']}/checkout")
    assert c.status_code == 409 and c.json()["detail"] == \
        "This provider can't take new payments while EquineSync reviews the account."
    assert len(calls) == before  # no Stripe call while blocked
    # The practitioner's own account is untouched by the practice's hold.
    c = owner.post(f"/api/provider-invoices/{_invoice(db, VET, payee={'kind': 'individual'}).json()['id']}/checkout")
    assert c.status_code == 200, c.text
    assert calls[-1]["params"]["payment_intent_data"]["transfer_data"]["destination"] == "acct_1"


# ---------------------------------------------------------------------------
# Required: refund reverses from the stored payee
# ---------------------------------------------------------------------------

def test_refunds_reverse_from_the_stored_payee(monkeypatch):
    _on(monkeypatch)
    captured = _capture_audit(monkeypatch)
    calls = _stripe(monkeypatch)
    db = _DB()
    _seed_vet_account(db)
    pid = _eligible_practice(db, monkeypatch)
    _paid_practice_invoice(db, pid)

    # Provider tier: the practitioner who issued it refunds it.
    r = _client(build_provider_router, VET, db).post("/api/service-provider/invoices/pinv-paid/refund",
                                                     json={"amount_cents": 2500, "reason": "Overcharge", "operation_id": "op-test-00003"})
    assert r.status_code == 200, r.text
    refund = calls[-1]
    assert refund["kind"] == "refund"
    assert refund["params"]["reverse_transfer"] is True and refund["params"]["refund_application_fee"] is True
    assert refund["params"]["metadata"]["payee_kind"] == "practice"
    assert refund["params"]["metadata"]["payee_id"] == pid
    assert refund["params"]["metadata"]["payee_connect_account_id"] == "acct_prac"
    ledger = db.provider_billing_actions.rows[-1]
    assert ledger["tier"] == "provider" and ledger["action"] == "refund"
    assert ledger["payee_kind"] == "practice" and ledger["payee_connect_account_id"] == "acct_prac"
    assert captured[-1]["action"] == "provider_invoice.refund"

    # Platform tier: the same record, and an invoice from before KYC-3 is
    # reversed from the practitioner it was always paid to.
    db.provider_invoices.rows.append({
        "id": "pinv-old", "barn_id": "barn-1", "owner_id": OWNER["id"], "provider_user_id": "vet-1",
        "provider_name": "Dr. Vet", "horse_name": "Bella", "total": 80.0, "status": "paid",
        "stripe_payment_intent_id": "pi_old", "refunded_amount_cents": 0,
    })
    admin = _client(build_admin_router, BILLING_ADMIN, db)
    r = admin.post("/api/admin/billing/provider-invoices/pinv-paid/refund", json={"reason": "Dispute settled", "operation_id": "op-test-00004"})
    assert r.status_code == 200, r.text
    assert calls[-1]["params"]["amount"] == 7500
    assert calls[-1]["params"]["metadata"]["payee_connect_account_id"] == "acct_prac"
    assert db.provider_billing_actions.rows[-1]["tier"] == "platform"
    assert db.provider_billing_actions.rows[-1]["payee_id"] == pid
    r = admin.post("/api/admin/billing/provider-invoices/pinv-old/refund", json={"reason": "Dispute settled", "operation_id": "op-test-00005"})
    assert r.status_code == 200, r.text
    meta = calls[-1]["params"]["metadata"]
    assert meta["payee_kind"] == "individual" and meta["payee_id"] == "vet-1" and meta["payee_connect_account_id"] == ""


# ---------------------------------------------------------------------------
# FD-2026-09-09-10: the choice is visible to admins; the owner sees "billed by"
# ---------------------------------------------------------------------------

def test_admins_see_every_invoice_payee_and_owners_see_billed_by(monkeypatch):
    _on(monkeypatch)
    _stripe(monkeypatch)
    db = _DB()
    _seed_vet_account(db)
    _seed_vet_account(db, VET2, account_id="acct_2")
    _horse(db)
    _horse(db, VET2)
    pid = _eligible_practice(db, monkeypatch, members=(VET2,))
    a = _invoice(db, VET).json()["id"]                                  # practice, defaulted
    b = _invoice(db, VET2, payee={"kind": "individual"}).json()["id"]   # individual, requested
    c = _invoice(db, VET2, payee={"kind": "practice", "practice_id": pid}).json()["id"]
    db.provider_invoices.rows.append({"id": "pinv-old", "barn_id": "barn-1", "owner_id": OWNER["id"],
                                      "provider_user_id": "vet-1", "provider_name": "Dr. Vet",
                                      "horse_name": "Bella", "total": 20.0, "status": "paid"})

    admin = _client(build_admin_router, BILLING_ADMIN, db)
    everything = admin.get("/api/admin/billing/provider-invoices").json()
    assert everything["count"] == 4 and everything["counts_by_payee_kind"] == {"practice": 2, "individual": 2}
    by_id = {i["id"]: i["payee"] for i in everything["items"]}
    assert by_id[a] == {"kind": "practice", "id": pid, "name": PRACTICE_NAME, "billed_by": PRACTICE_NAME,
                        "choice": "only_eligible_practice", "membership_role": "owner",
                        "connect_account_id": "acct_prac", "practitioner_user_id": "vet-1",
                        "practitioner_name": "Dr. Vet"}
    assert by_id[b]["kind"] == "individual" and by_id[b]["choice"] == "requested"
    assert by_id[c]["kind"] == "practice" and by_id[c]["membership_role"] == "practitioner"
    assert by_id["pinv-old"] == {"kind": "individual", "id": "vet-1", "name": "Dr. Vet", "billed_by": "Dr. Vet",
                                 "choice": None, "membership_role": None, "connect_account_id": None,
                                 "practitioner_user_id": "vet-1", "practitioner_name": "Dr. Vet"}
    assert {i["id"] for i in admin.get(f"/api/admin/billing/provider-invoices?practice_id={pid}").json()["items"]} \
        == {a, c}
    assert {i["id"] for i in admin.get("/api/admin/billing/provider-invoices?payee_kind=individual").json()["items"]} \
        == {b, "pinv-old"}
    assert [i["id"] for i in admin.get("/api/admin/billing/provider-invoices?provider_user_id=vet-2&payee_kind=practice"
                                       ).json()["items"]] == [c]
    assert admin.get("/api/admin/billing/provider-invoices?status=paid").json()["count"] == 1
    assert admin.get("/api/admin/billing/provider-invoices?payee_kind=bogus").status_code == 422
    assert _client(build_admin_router, SUPPORT_ADMIN, db).get("/api/admin/billing/provider-invoices").status_code == 403

    # The owner's own list carries the "billed by" line and who did the work.
    mine = _client(build_provider_router, OWNER, db).get("/api/provider-invoices").json()
    assert {i["id"]: (i.get("billed_by"), i.get("provider_name")) for i in mine} == {
        a: (PRACTICE_NAME, "Dr. Vet"), b: ("Dr. Locum", "Dr. Locum"), c: (PRACTICE_NAME, "Dr. Locum"),
        "pinv-old": (None, "Dr. Vet")}
    assert payee.billed_by(next(i for i in mine if i["id"] == "pinv-old")) == "Dr. Vet"


# ---------------------------------------------------------------------------
# Fee tier on a practice: the same rule, ledger, and audit as an individual
# ---------------------------------------------------------------------------

def test_practice_fee_tier_endpoint(monkeypatch):
    _on(monkeypatch)
    captured = _capture_audit(monkeypatch)
    _stripe(monkeypatch)
    db = _DB()
    _seed_vet_account(db)
    pid = _eligible_practice(db, monkeypatch)
    admin = auto_keyed(_client(build_admin_router, BILLING_ADMIN, db))
    url = f"/api/admin/billing/practices/{pid}/fee-tier"

    view = admin.get(url).json()
    assert view["practice_id"] == pid and view["kind"] == "practice" and view["full_name"] == PRACTICE_NAME
    assert view["tier"] == "standard" and view["assigned"] is False and view["effective_bps"] == 150
    assert "user_id" not in view

    r = admin.put(url, json={"tier": "pro", "reason": "Group contract"})
    assert r.status_code == 200, r.text
    assert r.json()["previous"]["assigned"] is False and r.json()["current"]["tier"] == "pro"
    assert r.json()["current"]["practice_id"] == pid and r.json()["current"]["effective_bps"] == 100
    row = _practice(db, pid)
    assert row["provider_billing_tier"] == "pro" and row["provider_billing_fee_bps_override"] is None
    assert row["provider_billing_tier_updated_by"] == BILLING_ADMIN["id"]
    entry = db.billing_actions.rows[-1]
    assert entry["action"] == "fee_tier.assign" and entry["tier"] == "platform"
    assert entry["practice_id"] == pid and entry["provider_user_id"] is None and entry["provider_role"] is None
    assert (entry["previous_fee_tier"], entry["new_fee_tier"], entry["effective_bps"]) == (None, "pro", 100)
    assert captured[-1]["action"] == "admin.billing.fee_tier.assign"
    assert captured[-1]["resource_id"] == pid and captured[-1]["metadata"]["practice_id"] == pid
    assert admin.put(url, json={"tier": "pro", "reason": "again"}).json()["noop"] is True
    assert len(db.billing_actions.rows) == 1
    # The validation rules are the shared ones.
    assert admin.put(url, json={"tier": "pro", "override_bps": 60, "reason": "x"}).status_code == 422
    r = admin.put(url, json={"tier": "enterprise", "override_bps": 60, "reason": "Contract E-3"})
    assert r.status_code == 200 and r.json()["current"]["effective_bps"] == 60
    assert admin.put("/api/admin/billing/practices/prac_nope/fee-tier",
                     json={"tier": "pro", "reason": "x"}).status_code == 404
    assert _client(build_admin_router, SUPPORT_ADMIN, db).get(url).status_code == 403

    # The individual endpoint is unchanged and its ledger row carries no practice.
    r = admin.put("/api/admin/billing/providers/vet-1/fee-tier", json={"tier": "pro", "reason": "Solo"})
    assert r.status_code == 200, r.text
    assert r.json()["current"]["user_id"] == "vet-1"
    assert db.billing_actions.rows[-1]["provider_user_id"] == "vet-1"
    assert db.billing_actions.rows[-1]["practice_id"] is None
    assert "practice_id" not in captured[-1]["metadata"]

    monkeypatch.delenv(FLAG, raising=False)
    assert admin.get(url).status_code == 404
    assert admin.put(url, json={"tier": "pro", "reason": "x"}).status_code == 404


# ---------------------------------------------------------------------------
# Wiring, index, docs
# ---------------------------------------------------------------------------

def test_wiring_index_and_docs():
    lifespan = (BACKEND / "core" / "lifespan.py").read_text(encoding="utf-8")
    assert 'db.provider_invoices.create_index([("payee_kind", 1), ("payee_id", 1)])' in lifespan
    doc = (ROOT / "docs" / "PROVIDER_KYC_PRACTICE_ARCHITECTURE.md").read_text(encoding="utf-8")
    assert "KYC-3 BUILT" in doc and "KYC-3 DESIGNED_NOT_BUILT" not in doc
    for needle in ("`GET /service-provider/payee-options`", "/admin/billing/practices/{practice_id}/fee-tier",
                   "`GET /admin/billing/provider-invoices`", "test_provider_practice_payee.py"):
        assert needle in doc, needle
    assert payee.PAYEE_KINDS == ("individual", "practice")
    assert payee.CHOICES == ("requested", "only_eligible_practice", "default_individual")
    assert payee.INVOICE_PAYEE_FIELDS == ("payee_kind", "payee_id", "payee_name", "payee_connect_account_id",
                                          "payee_choice", "payee_membership_role", "billed_by")


def test_provider_invoice_page_offers_the_payee_choice_and_shows_billed_by():
    """The invoice form (frontend/src/pages/ProviderInvoices.jsx) offers the
    options the payee-options endpoint reports, sends the choice, handles the
    choice-required refusal, and shows who billed each invoice."""
    page = (ROOT / "frontend" / "src" / "pages" / "ProviderInvoices.jsx").read_text(encoding="utf-8")
    for needle in ('api.get("/service-provider/payee-options", requestConfig)', 'editor.execute("create", { payload: body })',
                   'api.get("/service-provider/invoices", requestConfig)', "payee_choice_required",
                   'return { kind: "individual" }', 'return { kind: "practice", practice_id: payee.slice',
                   "practice_accounts_enabled", "cannot receive payments yet", "Billed by {inv.billed_by",
                   "provider-invoice-payee-individual", 'editor.execute("void", { target_id: inv.id, payload:',
                   'editor.execute("refund", { target_id: inv.id, payload: body })'):
        assert needle in page, needle
    # With the flag off (no practices reported) the form sends no payee and the backend default applies.
    assert "if (!showPayeeChoice) return undefined;" in page
    app = (ROOT / "frontend" / "src" / "App.js").read_text(encoding="utf-8")
    route = ('path="/service-provider/invoices" '
             'element={permit(<ProviderInvoices />, ROLE_DASHBOARD_ROLES.serviceProvider)}')
    assert route in app
    dashboard = (ROOT / "frontend" / "src" / "features" / "dashboards" / "ServiceProviderDashboard.jsx").read_text(
        encoding="utf-8")
    assert 'to="/service-provider/invoices"' in dashboard


# P01-E (ADM-005, D-08): the fail-closed audit tier (Assist reads; money,
# messaging and critical actions) refuses unless the store acknowledges the
# row. Give it an in-memory acknowledging store; nothing here asserts on it.
@pytest.fixture(autouse=True)
def _p01e_audit_store(monkeypatch):
    from audit_test_support import fake_audit_store
    fake_audit_store(monkeypatch)
