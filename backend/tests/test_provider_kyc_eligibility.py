"""KYC-1 — payout eligibility for individual Connected Accounts.

Founder decision, 8 Sep 2026 (expanded launch scope, item 3): individual
provider Connected Accounts are launch-required, with a payout-eligibility
status, onboarding visibility, an admin review/override path, and step-up
verification handling. docs/PROVIDER_KYC_PRACTICE_ARCHITECTURE.md §6 lists
the tests KYC-1 must carry; each is here by name:

  * the derivation table (every Stripe combination -> status);
  * redaction (field names and error codes only, never values);
  * webhook idempotency;
  * checkout 409 on `restricted` and `admin_hold`, and NOT on a step-up
    while Stripe keeps payouts enabled;
  * an override can hold or lift, never widen;
  * notifications queued only when the staged-automation policy allows;
  * audit and ledger on every admin action.

Fake DB, fake Stripe client, fake mailer, no network.
"""
from __future__ import annotations

import asyncio
import copy
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest
import stripe
from fastapi import FastAPI
from fastapi.testclient import TestClient
from privileged_session_support import proven_verdict  # noqa: E402  (P01-D: the verdict the auth layer attaches)

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017/test")
os.environ.setdefault("DB_NAME", "equinesync_test")

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from idempotency_test_support import auto_keyed  # noqa: E402
from core import audit as audit_mod  # noqa: E402
from core import provider_kyc as kyc  # noqa: E402
from core import provider_payments as pp  # noqa: E402
from routes.admin_billing_actions import build_router as build_admin_router  # noqa: E402
from routes.service_provider_payments import build_router as build_provider_router  # noqa: E402
from routes.trainer_billing_packages import build_router as build_trainer_router  # noqa: E402

NOW = datetime(2026, 9, 9, 12, 0, tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# Fake Mongo (dotted paths, $set/$unset, lazy collections)
# ---------------------------------------------------------------------------

def _get(doc: Any, key: str):
    cur = doc
    for part in key.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur


def _set_path(doc: Dict[str, Any], key: str, value: Any) -> None:
    parts = key.split(".")
    cur = doc
    for part in parts[:-1]:
        if not isinstance(cur.get(part), dict):
            cur[part] = {}
        cur = cur[part]
    cur[parts[-1]] = copy.deepcopy(value)


def _match_value(actual: Any, expected: Any) -> bool:
    if isinstance(expected, dict) and any(k.startswith("$") for k in expected):
        for op, arg in expected.items():
            if op == "$in":
                ok = any(a in arg for a in actual) if isinstance(actual, list) else actual in arg
            elif op == "$nin":
                ok = not (any(a in arg for a in actual) if isinstance(actual, list) else actual in arg)
            elif op == "$ne":
                ok = actual != arg
            elif op == "$exists":
                ok = (actual is not None) == bool(arg)
            elif op == "$not" and set(arg) == {"$gte"}:  # a durable admin action's order; a missing field matches
                ok = actual is None or not actual >= arg["$gte"]
            else:
                raise NotImplementedError(op)
            if not ok:
                return False
        return True
    if isinstance(actual, list) and not isinstance(expected, list):
        return expected in actual
    return actual == expected


def _matches(doc: Dict[str, Any], query: Dict[str, Any]) -> bool:
    for key, expected in (query or {}).items():
        if key == "$or":
            if not any(_matches(doc, c) for c in expected):
                return False
            continue
        if key == "$and":
            if not all(_matches(doc, c) for c in expected):
                return False
            continue
        if not _match_value(_get(doc, key), expected):
            return False
    return True


class _Cursor:
    def __init__(self, rows):
        self.rows = rows

    def limit(self, count):
        self.rows = self.rows[:count]
        return self

    def sort(self, field, direction=1):
        self.rows.sort(key=lambda r: str(_get(r, field) or ""), reverse=direction < 0)
        return self

    async def to_list(self, length=None):
        rows = self.rows if length is None else self.rows[:length]
        return [copy.deepcopy(r) for r in rows]


class _Coll:
    def __init__(self, name, db):
        self.name = name
        self.db = db
        self.rows: List[Dict[str, Any]] = []
        self.indexes = {}

    async def index_information(self):
        return copy.deepcopy(self.indexes)

    async def create_index(self, keys, **options):
        name = options.get("name", "_".join(f"{key}_{direction}" for key, direction in keys))
        self.indexes[name] = {"key": keys, **options}
        return name

    async def count_documents(self, query):
        return len(self.find(query).rows)

    def find(self, query=None, projection=None):
        return _Cursor([r for r in self.rows if _matches(r, query or {})])

    async def find_one(self, query, projection=None, **_options):   # sort= etc. accepted and ignored
        for r in self.rows:
            if _matches(r, query or {}):
                return copy.deepcopy(r)
        return None

    async def insert_one(self, doc, session=None):
        self.db.written.add(self.name)
        self.rows.append(copy.deepcopy(doc))

    async def update_one(self, query, update, upsert=False, session=None):
        self.db.written.add(self.name)
        for row in self.rows:
            if _matches(row, query or {}):
                for k, v in (update.get("$set") or {}).items():
                    _set_path(row, k, v)
                for k in (update.get("$unset") or {}):
                    row.pop(k, None)
                for k, v in (update.get("$push") or {}).items():
                    values = _get(row, k) or []
                    if isinstance(v, dict) and "$each" in v:  # only ever with a negative $slice: the newest are kept
                        _set_path(row, k, (values + copy.deepcopy(v["$each"]))[v["$slice"]:])
                    else:
                        _set_path(row, k, values + [copy.deepcopy(v)])
                return type("R", (), {"matched_count": 1})()
        if upsert:
            row = dict(query or {})
            for k, v in (update.get("$set") or {}).items():
                _set_path(row, k, v)
            self.rows.append(row)
        return type("R", (), {"matched_count": 0})()


class _Session:
    """As Motor's client session, for this in-memory store (FF-31-R012 PR 2: every send with a request id stores in a
    transaction): a write inside the transaction applies at once, and an abort puts every collection back as it was
    when the transaction started."""

    def __init__(self, db):
        self._db = db
        self._before = None
        self.delegate = self   # what core.provider_messaging ends the session through

    @property
    def in_transaction(self) -> bool:
        return self._before is not None

    def start_transaction(self, **_options) -> None:
        colls = object.__getattribute__(self._db, "_colls")
        self._before = {name: copy.deepcopy(coll.rows) for name, coll in colls.items()}

    async def commit_transaction(self) -> None:
        self._before = None

    async def abort_transaction(self) -> None:
        if self._before is None:
            return
        for name, coll in object.__getattribute__(self._db, "_colls").items():
            coll.rows[:] = self._before.get(name, [])
        self._before = None

    def end_session(self) -> None:
        self._before = None


class _Client:
    """One per store, as Motor's ``db.client`` is one client."""

    def __init__(self, db):
        self._db = db

    async def start_session(self, **_options) -> _Session:
        return _Session(self._db)


class _DB:
    def __init__(self):
        object.__setattr__(self, "_colls", {})
        object.__setattr__(self, "written", set())
        object.__setattr__(self, "client", _Client(self))

    def __getattr__(self, name):
        return self[name]

    def __getitem__(self, name):
        colls = object.__getattribute__(self, "_colls")
        if name not in colls:
            colls[name] = _Coll(name, self)
        return colls[name]


class _FakeStripeObj(dict):
    def to_dict(self):
        return dict(self)


class _FakeStripe:
    def __init__(self, calls):
        self.calls = calls
        self.v1 = self
        self.accounts = type("A", (), {"create": self._account_create})()
        self.account_links = type("L", (), {"create": self._link_create})()
        self.checkout = type("C", (), {"sessions": type("S", (), {"create": self._checkout_create})()})()

    def _account_create(self, params):
        self.calls.append({"kind": "account", "params": params})
        return _FakeStripeObj({"id": "acct_new", "charges_enabled": False, "payouts_enabled": False})

    def _link_create(self, params):
        self.calls.append({"kind": "account_link", "params": params})
        return _FakeStripeObj({"url": "https://connect.stripe.com/setup/test"})

    def _checkout_create(self, params, options=None):
        self.calls.append({"kind": "checkout_session", "params": params, "options": options})
        return _FakeStripeObj({"id": "cs_test_1", "url": "https://checkout.stripe.com/c/test"})


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

VET = {"id": "vet-1", "role": "veterinarian", "barn_id": "barn-1", "email": "vet@example.test", "full_name": "Dr. Vet"}
TRAINER = {"id": "trainer-1", "role": "trainer", "barn_id": "barn-1", "email": "t@example.test", "full_name": "Tess"}
OWNER = {"id": "owner-1", "role": "horse_owner", "barn_id": "barn-1"}
BILLING_ADMIN = {"id": "billing-admin-1", "platform_role": "billing_admin", "_privileged_session": proven_verdict(), "role": "admin", "barn_id": "primary"}
SUPPORT_ADMIN = {"id": "support-1", "platform_role": "support_admin", "_privileged_session": proven_verdict(), "role": "admin", "barn_id": "primary"}


def _account(**over) -> Dict[str, Any]:
    acct = {"id": "acct_1", "details_submitted": True, "charges_enabled": True, "payouts_enabled": True,
            "requirements": {"currently_due": [], "past_due": [], "eventually_due": [], "pending_verification": [],
                             "errors": [], "disabled_reason": None, "current_deadline": None}}
    req = over.pop("requirements", None)
    acct.update(over)
    if req is not None:
        acct["requirements"] = {**acct["requirements"], **req}
    return acct


def _client(router_builder, user, db: _DB) -> TestClient:
    async def get_current_user():
        return dict(user)

    app = FastAPI()
    app.include_router(router_builder(db=db, get_current_user=get_current_user), prefix="/api")
    return TestClient(app)


def _webhook_client(db: _DB) -> TestClient:
    async def get_current_user():
        return {}

    app = FastAPI()
    app.include_router(build_provider_router(db=db, get_current_user=get_current_user), prefix="/api")
    return TestClient(app)


def _capture_audit(monkeypatch) -> List[Dict[str, Any]]:
    captured: List[Dict[str, Any]] = []

    async def record(**kwargs):
        captured.append(kwargs)

    # P01-E (D-08): the KYC reminders run is a fail-closed messaging action;
    # capture its tier in the same shape and give its outcome row a store.
    async def record_required(**kwargs):
        captured.append(kwargs)
        kwargs.pop("_db", None)
        kwargs.pop("entry_id", None)  # a durable admin action's fixed row id
        return audit_mod.build_entry(**kwargs)

    from audit_test_support import fake_audit_store
    fake_audit_store(monkeypatch)
    monkeypatch.setattr("core.audit.record", record)
    monkeypatch.setattr("core.audit.record_required", record_required)
    return captured


def _actions(captured):
    return [c["action"] for c in captured]


def _apply(db: _DB, account: Dict[str, Any], now: Optional[datetime] = None) -> Dict[str, Any]:
    return asyncio.run(kyc.apply_account_update(db, account, now=now or NOW))


def _seed_vet(db: _DB, account: Optional[Dict[str, Any]] = None, **over) -> Dict[str, Any]:
    row = {**VET, "stripe_connect_account_id": "acct_1", "stripe_connect_status": "pending", **over}
    db.users.rows.append(row)
    if account is not None:
        _apply(db, account)
    return db.users.rows[-1]


def _vet_row(db: _DB) -> Dict[str, Any]:
    return next(r for r in db.users.rows if r["id"] == "vet-1")


def _invoice(db: _DB) -> None:
    db.provider_invoices.rows.append({
        "id": "pinv-1", "barn_id": "barn-1", "owner_id": "owner-1", "provider_user_id": "vet-1",
        "provider_name": "Dr. Vet", "horse_name": "Bella", "total": 100.0, "status": "open",
    })


def _checkout(db: _DB, monkeypatch) -> Any:
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_kyc_proof")
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.service_provider_payments.stripe_client", lambda api_key=None: _FakeStripe(calls))
    _invoice(db)
    return _client(build_provider_router, OWNER, db).post("/api/provider-invoices/pinv-1/checkout")


# ---------------------------------------------------------------------------
# Derivation table
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("account, expected, legacy", [
    ({}, kyc.NOT_STARTED, pp.CONNECT_STATUS_PENDING),
    (_account(details_submitted=False, charges_enabled=False, payouts_enabled=False), kyc.ONBOARDING,
     pp.CONNECT_STATUS_PENDING),
    # Onboarding unfinished even with requirements listed: still onboarding.
    (_account(details_submitted=False, charges_enabled=False, payouts_enabled=False,
              requirements={"currently_due": ["individual.dob.day"]}), kyc.ONBOARDING, pp.CONNECT_STATUS_PENDING),
    # Submitted, Stripe still verifying, nothing due.
    (_account(charges_enabled=False, payouts_enabled=False), kyc.PENDING_VERIFICATION, pp.CONNECT_STATUS_RESTRICTED),
    # Step-up: new requirement with a future deadline while payouts stay enabled.
    (_account(requirements={"currently_due": ["individual.id_number"], "current_deadline": 1789000000}),
     kyc.PENDING_VERIFICATION, pp.CONNECT_STATUS_ACTIVE),
    (_account(), kyc.ELIGIBLE, pp.CONNECT_STATUS_ACTIVE),
    # Stripe paused it: past due, or a disabled reason.
    (_account(payouts_enabled=False, requirements={"past_due": ["individual.verification.document"]}),
     kyc.RESTRICTED, pp.CONNECT_STATUS_RESTRICTED),
    (_account(charges_enabled=False, payouts_enabled=False, requirements={"disabled_reason": "requirements.past_due"}),
     kyc.RESTRICTED, pp.CONNECT_STATUS_RESTRICTED),
    (_account(charges_enabled=False, payouts_enabled=False, requirements={"disabled_reason": "under_review"}),
     kyc.RESTRICTED, pp.CONNECT_STATUS_RESTRICTED),
    # Closed or rejected, whatever else the payload says.
    (_account(charges_enabled=False, payouts_enabled=False, requirements={"disabled_reason": "rejected.fraud"}),
     kyc.DISABLED, pp.CONNECT_STATUS_RESTRICTED),
    (_account(details_submitted=False, charges_enabled=False, payouts_enabled=False,
              requirements={"disabled_reason": "rejected.terms_of_service"}), kyc.DISABLED, pp.CONNECT_STATUS_PENDING),
    (_account(deleted=True, charges_enabled=False, payouts_enabled=False), kyc.DISABLED, pp.CONNECT_STATUS_RESTRICTED),
])
def test_derivation_table_every_stripe_combination_maps_to_one_status(account, expected, legacy):
    """Required: derivation table. The legacy four-value status keeps the
    exact mapping connect_status_from_account always had."""
    assert kyc.derive_status(account) == expected
    assert pp.connect_status_from_account(account) == legacy
    assert kyc.derive_status(account) != kyc.ADMIN_HOLD  # ours, never Stripe's


def test_the_seven_states_are_exactly_the_documented_ones():
    assert kyc.STATUSES == ("not_started", "onboarding", "pending_verification", "eligible", "restricted",
                            "admin_hold", "disabled")
    doc = (ROOT / "docs" / "PROVIDER_KYC_PRACTICE_ARCHITECTURE.md").read_text(encoding="utf-8")
    for status in kyc.STATUSES:
        assert f"`{status}`" in doc, status
    assert "KYC-1 BUILT" in doc


# ---------------------------------------------------------------------------
# Redaction
# ---------------------------------------------------------------------------

def test_redaction_keeps_field_names_and_error_codes_never_values():
    """Required: redaction (no values, only field names)."""
    account = _account(
        payouts_enabled=False,
        individual={"first_name": "Jane", "last_name": "Doe", "ssn_last_4": "1234", "dob": {"day": 4}},
        external_accounts={"data": [{"last4": "6789", "routing_number": "110000000"}]},
        requirements={
            "currently_due": ["individual.id_number", "individual.verification.document", "individual.id_number"],
            "past_due": ["external_account"],
            "eventually_due": ["individual.address.line1", 42],
            "pending_verification": ["individual.dob.day"],
            "errors": [{"requirement": "individual.verification.document", "code": "verification_document_failed",
                        "reason": "The document for Jane Doe could not be read"}, "junk"],
            "disabled_reason": "requirements.past_due",
            "current_deadline": 1789000000,
        },
    )
    elig = kyc.build_eligibility(account, now=NOW)
    serialized = json.dumps(elig)
    for forbidden in ("Jane", "Doe", "1234", "6789", "110000000", "could not be read", "ssn"):
        assert forbidden not in serialized, forbidden
    assert elig["currently_due"] == ["individual.id_number", "individual.verification.document"]
    assert elig["past_due"] == ["external_account"]
    assert elig["eventually_due"] == ["individual.address.line1"]
    assert elig["errors"] == [{"requirement": "individual.verification.document", "code": "verification_document_failed"}]
    assert elig["disabled_reason"] == "requirements.past_due"
    assert elig["current_deadline"] == "2026-09-10T00:26:40+00:00"
    assert elig["reasons"] == ["disabled_reason:requirements.past_due", "past_due:external_account",
                               "currently_due:individual.id_number", "currently_due:individual.verification.document"]
    assert elig["status"] == kyc.RESTRICTED and elig["stripe_snapshot_at"] == kyc.iso(NOW)


# ---------------------------------------------------------------------------
# Webhook: eligibility object + legacy status, idempotent
# ---------------------------------------------------------------------------

def test_account_updated_writes_eligibility_and_the_legacy_status(monkeypatch):
    captured = _capture_audit(monkeypatch)
    monkeypatch.delenv("STRIPE_PROVIDER_WEBHOOK_SECRET", raising=False)
    db = _DB()
    _seed_vet(db)
    client = _webhook_client(db)
    r = client.post("/api/webhook/stripe-provider-payments", json={
        "id": "evt_1", "type": "account.updated", "data": {"object": _account()},
    })
    assert r.status_code == 200, r.text
    row = _vet_row(db)
    assert row["stripe_connect_status"] == "active"
    elig = row["payout_eligibility"]
    assert elig["status"] == kyc.ELIGIBLE and elig["stripe_status"] == kyc.ELIGIBLE
    assert elig["charges_enabled"] and elig["payouts_enabled"] and elig["details_submitted"]
    assert [h["to"] for h in elig["history"]] == [kyc.ELIGIBLE]
    assert elig["history"][0]["source"] == "stripe.account.updated"
    assert db.notifications.rows == [] and captured == []  # eligible is benign: no noise

    # A user found through account metadata when the account id is not yet on the row.
    db.users.rows.append({**TRAINER, "id": "trainer-9", "stripe_connect_account_id": None})
    out = _apply(db, _account(id="acct_meta", metadata={"equinesync_user_id": "trainer-9"}))
    assert out["status"] == kyc.ELIGIBLE
    assert next(r for r in db.users.rows if r["id"] == "trainer-9")["payout_eligibility"]["status"] == kyc.ELIGIBLE

    # No matching user: nothing written, nothing raised.
    before = len(db.users.rows)
    assert _apply(db, _account(id="acct_unknown")) is None and len(db.users.rows) == before


def test_webhook_is_idempotent_for_eligibility(monkeypatch):
    """Required: webhook idempotency. The same event twice is a duplicate;
    the same Stripe snapshot under a new event id changes nothing and
    notifies nobody."""
    captured = _capture_audit(monkeypatch)
    monkeypatch.delenv("STRIPE_PROVIDER_WEBHOOK_SECRET", raising=False)
    db = _DB()
    _seed_vet(db)
    client = _webhook_client(db)
    step_up = _account(requirements={"currently_due": ["individual.id_number"], "current_deadline": 1789000000})
    body = {"id": "evt_stepup", "type": "account.updated", "data": {"object": step_up}}
    assert client.post("/api/webhook/stripe-provider-payments", json=body).json() == {"ok": True}
    assert client.post("/api/webhook/stripe-provider-payments", json=body).json() == {"ok": True, "duplicate": True}
    assert client.post("/api/webhook/stripe-provider-payments", json={**body, "id": "evt_stepup_again"}).json() == {"ok": True}

    row = _vet_row(db)
    assert len(row["payout_eligibility"]["history"]) == 1
    assert len(db.notifications.rows) == 1
    assert _actions(captured) == ["provider.kyc.step_up_required"]


# ---------------------------------------------------------------------------
# Step-up verification and staged-automation notifications
# ---------------------------------------------------------------------------

def test_step_up_notifies_in_app_and_withholds_email_under_staged_automation(monkeypatch):
    """Required: notifications queued only when the staged-automation policy
    allows. In-app always; email withheld while the flag is off."""
    captured = _capture_audit(monkeypatch)
    monkeypatch.delenv("PROVIDER_KYC_EXTERNAL_NOTIFICATIONS_ENABLED", raising=False)
    sent: List[Dict[str, Any]] = []

    async def fake_send(**kwargs):
        sent.append(kwargs)
        return {"status": "sent"}

    monkeypatch.setattr("mailer.send", fake_send)
    db = _DB()
    _seed_vet(db, _account())
    assert _vet_row(db)["payout_eligibility"]["status"] == kyc.ELIGIBLE

    elig = _apply(db, _account(requirements={"currently_due": ["individual.id_number"],
                                             "current_deadline": 1789000000}))
    assert elig["status"] == kyc.PENDING_VERIFICATION
    assert _vet_row(db)["stripe_connect_status"] == "active"  # payouts still enabled: money keeps moving
    inbox = db.notifications.rows
    assert len(inbox) == 1 and inbox[0]["event_type"] == "provider.kyc.step_up_required"
    assert inbox[0]["user_id"] == "vet-1" and "individual.id_number" in inbox[0]["summary"]
    assert "2026-09-10" in inbox[0]["summary"]
    assert sent == []
    assert [log["status"] for log in db.provider_kyc_notification_log.rows] == ["withheld_staged_automation"]
    assert _actions(captured) == ["provider.kyc.step_up_required"]
    assert captured[0]["metadata"]["email"] == "withheld_staged_automation"
    assert captured[0]["metadata"]["reasons"] == ["currently_due:individual.id_number"]
    assert kyc.external_notifications_enabled() is False

    # Same requirement cycle repeated: no second notification.
    _apply(db, _account(requirements={"currently_due": ["individual.id_number"], "current_deadline": 1789000000}))
    assert len(db.notifications.rows) == 1

    # Requirement cleared, then a NEW cycle: notified again.
    _apply(db, _account())
    assert _vet_row(db)["payout_eligibility"]["status"] == kyc.ELIGIBLE
    _apply(db, _account(requirements={"currently_due": ["individual.verification.document"]}))
    assert len(db.notifications.rows) == 2


def test_step_up_email_is_sent_when_the_flag_allows(monkeypatch):
    _capture_audit(monkeypatch)
    monkeypatch.setenv("PROVIDER_KYC_EXTERNAL_NOTIFICATIONS_ENABLED", "true")
    sent: List[Dict[str, Any]] = []

    async def fake_send(**kwargs):
        sent.append(kwargs)
        return {"status": "sent"}

    monkeypatch.setattr("mailer.send", fake_send)
    db = _DB()
    _seed_vet(db, _account())
    _apply(db, _account(requirements={"currently_due": ["individual.id_number"]}))
    assert len(sent) == 1 and sent[0]["to"] == "vet@example.test"
    assert "verification" in sent[0]["subject"].lower()
    for forbidden in ("acct_1", "Dr. Vet"):
        assert forbidden not in sent[0]["text"]
    assert [log["status"] for log in db.provider_kyc_notification_log.rows] == ["sent"]


def test_restricted_is_audited_and_checkout_refuses_while_stripe_pauses_payouts(monkeypatch):
    """Required: checkout 409 on `restricted`."""
    captured = _capture_audit(monkeypatch)
    db = _DB()
    _seed_vet(db, _account())
    elig = _apply(db, _account(payouts_enabled=False,
                               requirements={"past_due": ["individual.verification.document"],
                                             "disabled_reason": "requirements.past_due"}))
    assert elig["status"] == kyc.RESTRICTED
    assert _vet_row(db)["stripe_connect_status"] == "restricted"
    assert "provider.kyc.restricted" in _actions(captured)
    r = _checkout(db, monkeypatch)
    assert r.status_code == 409 and "not completed payment onboarding" in r.json()["detail"]
    assert db.provider_invoices.rows[0].get("stripe_checkout_session_id") is None


def test_checkout_continues_during_step_up_while_payouts_stay_enabled(monkeypatch):
    """Money movement is never paused by EquineSync ahead of Stripe."""
    _capture_audit(monkeypatch)
    db = _DB()
    _seed_vet(db, _account())
    _apply(db, _account(requirements={"currently_due": ["individual.id_number"], "current_deadline": 1789000000}))
    assert _vet_row(db)["payout_eligibility"]["status"] == kyc.PENDING_VERIFICATION
    r = _checkout(db, monkeypatch)
    assert r.status_code == 200, r.text
    assert db.provider_invoices.rows[0]["stripe_checkout_session_id"] == "cs_test_1"


# ---------------------------------------------------------------------------
# Admin hold: blocks checkout, lifts back to Stripe's state, never widens
# ---------------------------------------------------------------------------

HOLD = "/api/admin/billing/kyc/accounts/individual/vet-1/override"


def test_admin_hold_blocks_checkout_and_lift_restores_the_stripe_state(monkeypatch):
    """Required: checkout 409 on `admin_hold`; audit and ledger on every
    admin action."""
    captured = _capture_audit(monkeypatch)
    db = _DB()
    _seed_vet(db, _account())
    admin = auto_keyed(_client(build_admin_router, BILLING_ADMIN, db))

    r = admin.post(HOLD, json={"action": "hold", "reason": "Identity mismatch reported by a barn"})
    assert r.status_code == 200, r.text
    assert r.json()["previous_status"] == kyc.ELIGIBLE and r.json()["status"] == kyc.ADMIN_HOLD
    row = _vet_row(db)
    assert row["payout_eligibility"]["status"] == kyc.ADMIN_HOLD
    assert row["payout_eligibility"]["stripe_status"] == kyc.ELIGIBLE  # Stripe's view is kept
    assert row["stripe_connect_status"] == "active"  # legacy field untouched: the hold is ours
    hold = row["payout_eligibility"]["admin_hold"]
    assert hold["active"] is True and hold["placed_by"] == "billing-admin-1" and hold["expires_at"] is None
    ledger = db.billing_actions.rows
    assert [e["action"] for e in ledger] == ["kyc.override.hold"]
    assert ledger[0]["previous_status"] == kyc.ELIGIBLE and ledger[0]["new_status"] == kyc.ADMIN_HOLD
    assert row["payout_eligibility"]["last_admin_action_id"] == ledger[0]["id"]
    assert _actions(captured)[-1] == "admin.billing.kyc.override.hold"

    blocked = _checkout(db, monkeypatch)
    assert blocked.status_code == 409 and blocked.json()["detail"] == \
        "This provider can't take new payments while EquineSync reviews the account."

    # A Stripe update during the hold keeps the hold.
    _apply(db, _account())
    assert _vet_row(db)["payout_eligibility"]["status"] == kyc.ADMIN_HOLD

    # Holding twice is a no-op, not a second ledger entry.
    assert admin.post(HOLD, json={"action": "hold", "reason": "again"}).json()["noop"] is True
    assert len(db.billing_actions.rows) == 1

    r = admin.post(HOLD, json={"action": "lift", "reason": "Cleared with the barn"})
    assert r.status_code == 200 and r.json()["status"] == kyc.ELIGIBLE
    row = _vet_row(db)
    assert row["payout_eligibility"]["admin_hold"]["active"] is False
    assert row["payout_eligibility"]["admin_hold"]["lifted_by"] == "billing-admin-1"
    assert [e["action"] for e in db.billing_actions.rows] == ["kyc.override.hold", "kyc.override.lift"]
    assert _actions(captured)[-1] == "admin.billing.kyc.override.lift"
    assert [h["source"] for h in row["payout_eligibility"]["history"]] == [
        "stripe.account.updated", "admin.override.hold", "admin.override.lift"]
    db.provider_invoices.rows.clear()
    assert _checkout(db, monkeypatch).status_code == 200


def test_override_can_only_hold_or_lift_and_never_widens(monkeypatch):
    """Required: override cannot widen. Lifting a hold on a restricted
    account leaves it restricted; there is no verb that marks it eligible."""
    _capture_audit(monkeypatch)
    db = _DB()
    _seed_vet(db, _account(payouts_enabled=False, requirements={"past_due": ["external_account"]}))
    admin = auto_keyed(_client(build_admin_router, BILLING_ADMIN, db))
    for verb in ("eligible", "clear", "approve", "widen", ""):
        assert admin.post(HOLD, json={"action": verb, "reason": "please"}).status_code == 422, verb
    assert db.billing_actions.rows == []

    assert admin.post(HOLD, json={"action": "hold", "reason": "review"}).json()["status"] == kyc.ADMIN_HOLD
    lifted = admin.post(HOLD, json={"action": "lift", "reason": "done"}).json()
    assert lifted["status"] == kyc.RESTRICTED and lifted["eligibility"]["status"] == kyc.RESTRICTED
    assert _vet_row(db)["stripe_connect_status"] == "restricted"
    assert _checkout(db, monkeypatch).status_code == 409

    # Lifting when nothing is held is a no-op; holding an account that never
    # started onboarding is refused.
    assert admin.post(HOLD, json={"action": "lift", "reason": "nothing held"}).json()["noop"] is True
    db.users.rows.append({**TRAINER, "id": "trainer-2"})
    r = admin.post("/api/admin/billing/kyc/accounts/individual/trainer-2/override",
                   json={"action": "hold", "reason": "nothing to hold"})
    assert r.status_code == 409


def test_hold_expiry_lifts_automatically_and_bad_expiry_is_refused(monkeypatch):
    _capture_audit(monkeypatch)
    db = _DB()
    _seed_vet(db, _account())
    admin = auto_keyed(_client(build_admin_router, BILLING_ADMIN, db))
    assert admin.post(HOLD, json={"action": "hold", "reason": "48h check", "expires_at": "not-a-date"}).status_code == 422
    past = {"action": "hold", "reason": "48h check", "expires_at": "2020-01-01T00:00:00Z"}
    assert admin.post(HOLD, json=past).status_code == 422
    future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    r = admin.post(HOLD, json={"action": "hold", "reason": "48h check", "expires_at": future})
    assert r.status_code == 200 and r.json()["status"] == kyc.ADMIN_HOLD
    row = _vet_row(db)
    later = datetime.now(timezone.utc) + timedelta(hours=2)
    assert kyc.effective_status(row["payout_eligibility"]) == kyc.ADMIN_HOLD
    assert kyc.effective_status(row["payout_eligibility"], later) == kyc.ELIGIBLE
    assert kyc.checkout_block_reason(row) is not None
    assert kyc.checkout_block_reason(row, now=later) is None
    assert kyc.eligibility_view(row, now=later)["status"] == kyc.ELIGIBLE


# ---------------------------------------------------------------------------
# Admin roster, detail, review; authority
# ---------------------------------------------------------------------------

def test_admin_roster_and_detail_give_onboarding_visibility_and_reviews_are_recorded(monkeypatch):
    captured = _capture_audit(monkeypatch)
    db = _DB()
    _seed_vet(db, _account(requirements={"currently_due": ["individual.id_number"], "current_deadline": 1789000000}))
    db.users.rows.append({**TRAINER, "stripe_connect_account_id": "acct_t", "stripe_connect_status": "pending"})
    _apply(db, _account(id="acct_t", payouts_enabled=False, charges_enabled=False,
                        requirements={"disabled_reason": "rejected.fraud"}))
    db.users.rows.append({**OWNER})  # never on the roster
    db.users.rows.append({**VET, "id": "farrier-1", "role": "farrier", "full_name": "Fay"})  # no account yet
    admin = auto_keyed(_client(build_admin_router, BILLING_ADMIN, db))

    roster = admin.get("/api/admin/billing/kyc/accounts").json()
    assert roster["count"] == 3 and {i["user_id"] for i in roster["items"]} == {"vet-1", "trainer-1", "farrier-1"}
    assert roster["counts_by_status"] == {kyc.PENDING_VERIFICATION: 1, kyc.DISABLED: 1, kyc.NOT_STARTED: 1}
    vet = next(i for i in roster["items"] if i["user_id"] == "vet-1")
    assert vet["kind"] == "individual" and vet["current_deadline"] == "2026-09-10T00:26:40+00:00"
    assert vet["reasons"] == ["currently_due:individual.id_number"]
    assert roster["external_notifications_enabled"] is False
    only = admin.get("/api/admin/billing/kyc/accounts?status=disabled").json()
    assert [i["user_id"] for i in only["items"]] == ["trainer-1"] and only["counts_by_status"][kyc.DISABLED] == 1

    r = admin.post("/api/admin/billing/kyc/accounts/individual/vet-1/review",
                   json={"outcome": "needs_follow_up", "note": "Asked the vet for the ID scan"})
    assert r.status_code == 200, r.text
    assert r.json()["review"]["status_at_review"] == kyc.PENDING_VERIFICATION
    assert [e["action"] for e in db.billing_actions.rows] == ["kyc.review"]
    assert db.billing_actions.rows[0]["outcome"] == "needs_follow_up"
    assert _actions(captured)[-1] == "admin.billing.kyc.review"
    assert admin.post("/api/admin/billing/kyc/accounts/individual/vet-1/review",
                      json={"outcome": "rubber_stamp", "note": "no"}).status_code == 422

    detail = admin.get("/api/admin/billing/kyc/accounts/individual/vet-1").json()
    assert detail["status"] == kyc.PENDING_VERIFICATION
    assert detail["eligibility"]["currently_due"] == ["individual.id_number"]
    assert detail["reviews"][0]["outcome"] == "needs_follow_up"
    assert detail["actions"][0]["action"] == "kyc.review"
    assert detail["eligibility"]["last_admin_action_id"] == db.billing_actions.rows[0]["id"]
    assert [h["to"] for h in detail["history"]] == [kyc.PENDING_VERIFICATION]
    assert "Jane" not in json.dumps(detail)

    assert admin.get("/api/admin/billing/kyc/accounts/practice/vet-1").status_code == 404
    assert admin.get("/api/admin/billing/kyc/accounts/individual/owner-1").status_code == 409
    assert admin.get("/api/admin/billing/kyc/accounts/individual/nobody").status_code == 404


def test_every_kyc_admin_route_requires_platform_billing_authority(monkeypatch):
    _capture_audit(monkeypatch)
    db = _DB()
    _seed_vet(db, _account())
    for who in (SUPPORT_ADMIN, VET, {**OWNER, "role": "admin"}):
        c = _client(build_admin_router, who, db)
        assert c.get("/api/admin/billing/kyc/accounts").status_code == 403, who
        assert c.get("/api/admin/billing/kyc/accounts/individual/vet-1").status_code == 403
        assert c.post("/api/admin/billing/kyc/accounts/individual/vet-1/review",
                      json={"outcome": "cleared", "note": "fine"}).status_code == 403
        assert c.post(HOLD, json={"action": "hold", "reason": "hold it"}).status_code == 403
        assert c.post("/api/admin/billing/kyc/reminders/run").status_code == 403
    assert db.billing_actions.rows == [] and db.provider_kyc_reviews.rows == []


# ---------------------------------------------------------------------------
# Provider-facing status and onboarding link type
# ---------------------------------------------------------------------------

def test_status_endpoints_expose_eligibility_and_the_next_action(monkeypatch):
    _capture_audit(monkeypatch)
    db = _DB()
    fresh = _client(build_provider_router, VET, db).get("/api/service-provider/connect/status").json()
    assert fresh["status"] == "not_started"
    assert fresh["payout_eligibility"]["status"] == kyc.NOT_STARTED
    assert fresh["payout_eligibility"]["next_action"] == "start_onboarding"
    assert fresh["payout_eligibility"]["onboarding_link_type"] == "account_onboarding"

    _seed_vet(db, _account(requirements={"currently_due": ["individual.id_number"], "current_deadline": 1789000000}))
    row = _vet_row(db)
    body = _client(build_provider_router, row, db).get("/api/service-provider/connect/status").json()
    assert body["status"] == "active"
    pe = body["payout_eligibility"]
    assert pe["status"] == kyc.PENDING_VERIFICATION and pe["next_action"] == "complete_verification"
    assert pe["onboarding_link_type"] == "account_update" and pe["onboarding_link_available"] is True
    assert pe["currently_due"] == ["individual.id_number"] and pe["current_deadline"] == "2026-09-10T00:26:40+00:00"
    assert pe["admin_hold"] is None
    assert "history" not in pe and "placed_by" not in json.dumps(pe)

    admin = auto_keyed(_client(build_admin_router, BILLING_ADMIN, db))
    admin.post(HOLD, json={"action": "hold", "reason": "Identity mismatch reported by a barn"})
    held = _client(build_provider_router, _vet_row(db), db).get("/api/service-provider/connect/status").json()
    assert held["payout_eligibility"]["status"] == kyc.ADMIN_HOLD
    assert held["payout_eligibility"]["next_action"] == "contact_support"
    assert held["payout_eligibility"]["onboarding_link_available"] is False
    assert held["payout_eligibility"]["admin_hold"] == {
        "active": True, "reason": "Identity mismatch reported by a barn", "expires_at": None}

    trainer = {**TRAINER, "stripe_connect_account_id": "acct_t", "stripe_connect_status": "pending",
               "payout_eligibility": kyc.initial_eligibility(NOW)}
    t = _client(build_trainer_router, trainer, db).get("/api/trainer/connect/status").json()
    assert t["payout_eligibility"]["status"] == kyc.ONBOARDING and t["payout_eligibility"]["next_action"] == "finish_onboarding"


def test_onboarding_link_switches_to_account_update_after_details_are_submitted(monkeypatch):
    _capture_audit(monkeypatch)
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_kyc_proof")
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.service_provider_payments.stripe_client", lambda api_key=None: _FakeStripe(calls))
    monkeypatch.setattr("routes.trainer_billing_packages.stripe_client", lambda api_key=None: _FakeStripe(calls))
    db = _DB()
    db.users.rows.append(dict(VET))
    r = _client(build_provider_router, VET, db).post("/api/service-provider/connect/onboarding-link")
    assert r.status_code == 200, r.text
    assert calls[0]["kind"] == "account" and calls[0]["params"]["metadata"] == {"equinesync_user_id": "vet-1"}
    assert calls[1]["params"]["type"] == "account_onboarding"
    assert _vet_row(db)["payout_eligibility"]["status"] == kyc.ONBOARDING

    _apply(db, _account(id="acct_new", requirements={"currently_due": ["individual.id_number"]}))
    calls.clear()
    r = _client(build_provider_router, _vet_row(db), db).post("/api/service-provider/connect/onboarding-link")
    assert r.status_code == 200 and calls[0]["kind"] == "account_link"
    assert calls[0]["params"]["type"] == "account_update" and calls[0]["params"]["account"] == "acct_new"

    calls.clear()
    db.users.rows.append(dict(TRAINER))
    assert _client(build_trainer_router, TRAINER, db).post("/api/trainer/connect/onboarding-link").status_code == 200
    assert calls[1]["params"]["type"] == "account_onboarding"


def test_trainer_purchase_uses_the_same_block_rule_before_any_stripe_call():
    src = (BACKEND / "routes" / "trainer_billing_packages.py").read_text(encoding="utf-8")
    purchase = src[src.index("async def purchase_package"):src.index("async def trainer_packages_webhook")]
    assert "kyc.checkout_block_reason(trainer)" in purchase
    assert purchase.index("kyc.checkout_block_reason(trainer)") < purchase.index("client.v1.checkout")
    held = {"stripe_connect_account_id": "acct_t", "stripe_connect_status": "active",
            "payout_eligibility": kyc.place_hold(kyc.build_eligibility(_account(id="acct_t"), now=NOW), reason="r",
                                                 actor_id="a", action_id="x", expires_at=None, now=NOW)}
    assert kyc.checkout_block_reason(held) == \
        "This provider can't take new payments while EquineSync reviews the account."
    assert kyc.checkout_block_reason({"stripe_connect_account_id": "acct_t", "stripe_connect_status": "active",
                                      "payout_eligibility": kyc.build_eligibility(_account(id="acct_t"), now=NOW)}) is None
    assert kyc.checkout_block_reason({}) is not None
    provider_src = (BACKEND / "routes" / "service_provider_payments.py").read_text(encoding="utf-8")
    assert provider_src.count("kyc.apply_account_update(db, obj") == 1 and src.count("kyc.apply_account_update(db, obj") == 1


# ---------------------------------------------------------------------------
# Deadline reminders (§3.4): once per offset, staged-automation gated
# ---------------------------------------------------------------------------

def test_deadline_reminders_fire_once_per_offset_and_respect_the_flag(monkeypatch):
    captured = _capture_audit(monkeypatch)
    monkeypatch.delenv("PROVIDER_KYC_EXTERNAL_NOTIFICATIONS_ENABLED", raising=False)
    sent: List[Dict[str, Any]] = []

    async def fake_send(**kwargs):
        sent.append(kwargs)
        return {"status": "sent"}

    monkeypatch.setattr("mailer.send", fake_send)
    db = _DB()
    deadline = NOW + timedelta(days=10)
    _seed_vet(db, _account(requirements={"currently_due": ["individual.id_number"],
                                         "current_deadline": int(deadline.timestamp())}))
    db.notifications.rows.clear()
    # An eligible trainer with no deadline is never scanned.
    db.users.rows.append({**TRAINER, "stripe_connect_account_id": "acct_t", "stripe_connect_status": "active",
                          "payout_eligibility": kyc.build_eligibility(_account(id="acct_t"), now=NOW)})

    tick = lambda at: asyncio.run(kyc.run_provider_kyc_reminder_tick(db, now=at))  # noqa: E731
    assert tick(NOW)["stats"] == {"scanned": 1, "reminded": 0}
    six = tick(deadline - timedelta(days=6))
    assert six["stats"] == {"scanned": 1, "reminded": 1} and six["sent"][0]["offset_days"] == 7
    assert six["external_notifications_enabled"] is False
    assert _vet_row(db)["payout_eligibility"]["reminders_sent"] == ["7d"]
    assert tick(deadline - timedelta(days=5))["stats"]["reminded"] == 0  # once per offset
    one = tick(deadline - timedelta(hours=12))
    assert one["stats"]["reminded"] == 1 and one["sent"][0]["offset_days"] == 1
    assert _vet_row(db)["payout_eligibility"]["reminders_sent"] == ["1d", "7d"]
    assert tick(deadline + timedelta(hours=1))["stats"]["reminded"] == 0  # past the deadline: nothing to remind
    reminders = [n for n in db.notifications.rows if n["event_type"] == "provider.kyc.deadline_reminder"]
    assert [n["title"] for n in reminders] == ["Payment verification due in 7 days", "Payment verification due in 1 day"]
    assert sent == []
    assert all(log["status"] == "withheld_staged_automation" for log in db.provider_kyc_notification_log.rows
               if log["event_type"] == "provider.kyc.deadline_reminder")
    assert _actions(captured).count("provider.kyc.deadline_reminder") == 2

    # A new requirement cycle resets the sent markers.
    _apply(db, _account())
    _apply(db, _account(requirements={"currently_due": ["external_account"], "current_deadline": int(deadline.timestamp())}))
    assert _vet_row(db)["payout_eligibility"]["reminders_sent"] == []

    # The manual admin pass runs the same tick.
    monkeypatch.setenv("PROVIDER_KYC_EXTERNAL_NOTIFICATIONS_ENABLED", "true")
    admin = _client(build_admin_router, BILLING_ADMIN, db)
    r = admin.post("/api/admin/billing/kyc/reminders/run")
    assert r.status_code == 200 and r.json()["external_notifications_enabled"] is True
    assert _actions(captured)[-1] == "admin.billing.kyc.reminders.manual_run"


# ---------------------------------------------------------------------------
# Wiring pins
# ---------------------------------------------------------------------------

def test_staged_automation_flag_is_documented_where_operators_look():
    assert (ROOT / "backend" / ".env.example").read_text(encoding="utf-8").count(
        "PROVIDER_KYC_EXTERNAL_NOTIFICATIONS_ENABLED") == 1
    plan = (ROOT / "docs" / "V5_PRODUCTION_CUTOVER_PLAN.md").read_text(encoding="utf-8")
    assert "`PROVIDER_KYC_EXTERNAL_NOTIFICATIONS_ENABLED`" in plan
    for path in ("core/provider_kyc.py", "routes/admin_billing_actions.py", "routes/service_provider_payments.py",
                 "routes/trainer_billing_packages.py"):
        src = (BACKEND / path).read_text(encoding="utf-8")
        assert "reason\"]" not in src or "errors" in src  # Stripe's free-text error reason is never stored
    core_src = (BACKEND / "core" / "provider_kyc.py").read_text(encoding="utf-8")
    assert 'err.get("reason")' not in core_src


def test_connect_status_panel_reads_the_three_status_routes_and_the_eligibility_view():
    """One panel (frontend/src/components/ConnectStatusPanel.jsx) on the
    provider dashboard, the trainer dashboard, and the billing page, driven
    by the status routes and the KYC-1 eligibility view; onboarding links
    are minted by the backend and opened in place."""
    panel = (ROOT / "frontend" / "src" / "components" / "ConnectStatusPanel.jsx").read_text(encoding="utf-8")
    for needle in ('status: "/service-provider/connect/status"',
                   'onboarding: "/service-provider/connect/onboarding-link"',
                   'status: "/trainer/connect/status"', 'onboarding: "/trainer/connect/onboarding-link"',
                   'status: "/billing/connect/status"', 'onboarding: "/billing/connect/onboarding-link"',
                   "data.payout_eligibility", "eligibility?.next_action", "onboarding_link_available",
                   "window.location.assign(url)", 'e?.response?.status === 403'):
        assert needle in panel, needle
    for action in kyc.NEXT_ACTION_BY_STATUS.values():
        assert f"{action}:" in panel, action  # every next action the view can report has a label
    assert "attest_authorized_representative:" in panel
    provider = (ROOT / "frontend" / "src" / "features" / "dashboards" / "ServiceProviderDashboard.jsx").read_text(
        encoding="utf-8")
    trainer = (ROOT / "frontend" / "src" / "features" / "dashboards" / "TrainerDashboard.jsx").read_text(
        encoding="utf-8")
    billing = (ROOT / "frontend" / "src" / "pages" / "Billing.jsx").read_text(encoding="utf-8")
    assert '<ConnectStatusPanel surface="provider"' in provider
    assert '<ConnectStatusPanel surface="trainer"' in trainer
    assert '<ConnectStatusPanel surface="barn"' in billing


def test_resolve_account_target_finds_a_barn_and_its_admins():
    """F-27-2 (Directive 27, 1 Oct 2026): barns are a KYC-1 target; recipients
    are the barn's active admins, owners and managers, not every member."""
    db = _DB()
    db.barns.rows.append({"id": "barn-9", "name": "Pilot Stable", "stripe_connect_account_id": "acct_barn_9",
                          "stripe_connect_status": "pending"})
    db.users.rows.extend([
        {"id": "u-mgr", "barn_id": "barn-9", "role": "barn_manager", "email": "m@example.test", "status": "active"},
        {"id": "u-adm", "barn_id": "barn-9", "role": "admin", "email": "a@example.test", "status": "active"},
        {"id": "u-grm", "barn_id": "barn-9", "role": "groom", "email": "g@example.test", "status": "active"},
        {"id": "u-old", "barn_id": "barn-9", "role": "barn_owner", "email": "o@example.test", "status": "disabled"},
        # Cowork, 1 Oct 2026: an active owner is asserted positively, so an edit
        # to the role tuple that drops barn_owner fails here.
        {"id": "u-own", "barn_id": "barn-9", "role": "barn_owner", "email": "w@example.test", "status": "active"},
        {"id": "u-oth", "barn_id": "barn-2", "role": "admin", "email": "x@example.test", "status": "active"},
    ])

    resolved = asyncio.run(kyc.resolve_account_target(db, {"id": "acct_barn_9"}))

    assert resolved is not None
    target, row, recipients = resolved
    assert target["collection"] == "barns" and target["kind"] == "barn"
    assert row["id"] == "barn-9"
    assert sorted(u["id"] for u in recipients) == ["u-adm", "u-mgr", "u-own"]


def test_apply_account_update_on_a_barn_writes_eligibility_and_legacy_status():
    db = _DB()
    db.barns.rows.append({"id": "barn-9", "name": "Pilot Stable", "stripe_connect_account_id": "acct_barn_9",
                          "stripe_connect_status": "pending"})
    db.users.rows.append({"id": "u-mgr", "barn_id": "barn-9", "role": "barn_manager", "email": "m@example.test"})

    elig = asyncio.run(kyc.apply_account_update(db, _account(id="acct_barn_9")))

    assert elig is not None
    barn = db.barns.rows[0]
    assert barn["stripe_connect_status"] == pp.CONNECT_STATUS_ACTIVE
    assert barn["payout_eligibility"]["stripe_status"] == "eligible"


def test_reminder_tick_reminds_a_barn_s_admins_before_its_deadline():
    """F-27-2 follow-up (Cowork, 1 Oct 2026): when Stripe attaches a deadline to
    a barn's account, the countdown reminders reach the barn's admins."""
    db = _DB()
    deadline = datetime.now(timezone.utc) + timedelta(days=6)
    elig = kyc.build_eligibility(_account(id="acct_barn_9", requirements={
        "currently_due": ["individual.ssn_last_4"], "current_deadline": int(deadline.timestamp())}))
    db.barns.rows.append({"id": "barn-9", "name": "Pilot Stable", "stripe_connect_account_id": "acct_barn_9",
                          "payout_eligibility": elig})
    db.users.rows.extend([
        {"id": "u-mgr", "barn_id": "barn-9", "role": "barn_manager", "email": "m@example.test", "full_name": "M"},
        {"id": "u-grm", "barn_id": "barn-9", "role": "groom", "email": "g@example.test", "full_name": "G"},
    ])

    asyncio.run(kyc.run_provider_kyc_reminder_tick(db, offsets_days=(7,)))

    told = sorted(n["user_id"] for n in db.notifications.rows)
    assert told == ["u-mgr"]
    assert "Pilot Stable" in db.notifications.rows[0]["summary"]



# ---------------------------------------------------------------------------
# FF-33-R004: an operator re-reads a Connected Account from Stripe
# ---------------------------------------------------------------------------

RESYNC = "/api/admin/billing/kyc/accounts/individual/vet-1/resync"


class _RetrieveStripe:
    """A platform client whose accounts.retrieve returns ``account`` (or raises it), from a worker thread."""

    def __init__(self, account, during=None):
        self.account, self.during, self.calls = account, during, []
        self.v1 = self
        self.accounts = type("A", (), {"retrieve": self._retrieve})()

    def _retrieve(self, account_id, *args, **kwargs):
        with pytest.raises(RuntimeError):
            asyncio.get_running_loop()  # never on the event loop: a slow Stripe would stop every request
        self.calls.append(account_id)
        if self.during:
            self.during()
        if isinstance(self.account, Exception):
            raise self.account
        return _FakeStripeObj(self.account)


def _resync_client(monkeypatch, db, fake, user=BILLING_ADMIN, on=True):
    monkeypatch.setenv("FINANCE_FEATURES", "connect_resync" if on else "")
    monkeypatch.setattr("routes.admin_billing_actions.stripe_client", lambda *a, **k: fake)
    return auto_keyed(_client(build_admin_router, user, db))  # decision 3: it runs under the action runner


def _resync_rows(captured):
    """The resync's audit rows: an intent, then its linked outcome (core/admin_action_claims.py)."""
    return [c for c in captured if c["action"] in ("admin.billing.kyc.resync", "admin.billing.kyc.resync.intent")]


def _never_succeeded(captured):
    """A refusal after the intent leaves a linked ``refused`` outcome row and no success."""
    return all(c.get("outcome") in ("intent", "refused") for c in _resync_rows(captured))


def test_a_resync_heals_a_stale_account_from_stripe_and_is_ledgered_and_audited(monkeypatch):
    captured = _capture_audit(monkeypatch)
    db = _DB()
    _seed_vet(db, _account(requirements={"currently_due": ["individual.id_number"], "current_deadline": 1789000000}))
    assert _vet_row(db)["payout_eligibility"]["status"] == kyc.PENDING_VERIFICATION
    fake = _RetrieveStripe(_account())  # the webhook that cleared it was lost
    admin = _resync_client(monkeypatch, db, fake)
    detail = admin.get("/api/admin/billing/kyc/accounts/individual/vet-1")
    assert detail.status_code == 200 and detail.json()["resync_enabled"] is True
    r = admin.post(RESYNC, json={"reason": "Webhook lost during the A2 secret correction"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["previous_status"], body["status"], body["changed"]) == (kyc.PENDING_VERIFICATION, kyc.ELIGIBLE, True)
    assert fake.calls == ["acct_1"]
    row = _vet_row(db)
    assert row["payout_eligibility"]["status"] == kyc.ELIGIBLE and row["stripe_connect_status"] == "active"
    assert row["payout_eligibility"]["history"][-1]["source"] == "stripe.resync"
    [entry] = db.billing_actions.rows
    assert (entry["action"], entry["provider_user_id"], entry["reason"]) == (
        "kyc.resync", "vet-1", "Webhook lost during the A2 secret correction")
    assert (entry["previous_status"], entry["new_status"]) == (kyc.PENDING_VERIFICATION, kyc.ELIGIBLE)
    audited = [c for c in captured if c["action"] == "admin.billing.kyc.resync"]
    assert len(audited) == 1 and audited[0]["outcome"] == "success"
    assert (audited[0]["resource_type"], audited[0]["resource_id"]) == ("individual_payout_account", "vet-1")
    assert audited[0]["metadata"]["stripe_account_id"] == "acct_1"
    assert audited[0]["metadata"]["reason"] == "Webhook lost during the A2 secret correction"
    assert entry["audit_action_id"] == audited[0]["metadata"]["action_id"] == body["audit_action_id"]
    # The detail's action list shows it, and the same Stripe state again changes nothing but is still recorded.
    assert "kyc.resync" in [a["action"] for a in admin.get("/api/admin/billing/kyc/accounts/individual/vet-1").json()["actions"]]
    again = admin.post(RESYNC, json={"reason": "Checking again"})
    assert again.status_code == 200 and again.json()["changed"] is False
    assert len(db.billing_actions.rows) == 2


def test_a_resync_is_switched_off_by_default_and_only_for_platform_billing_authority(monkeypatch):
    _capture_audit(monkeypatch)
    db = _DB()
    _seed_vet(db, _account())
    fake = _RetrieveStripe(_account())
    off = _resync_client(monkeypatch, db, fake, on=False)
    assert off.post(RESYNC, json={"reason": "try it"}).status_code == 404
    assert off.get("/api/admin/billing/kyc/accounts/individual/vet-1").json()["resync_enabled"] is False
    for who in (SUPPORT_ADMIN, VET, {**OWNER, "role": "admin"}):
        c = _resync_client(monkeypatch, db, fake, user=who)
        assert c.post(RESYNC, json={"reason": "try it"}).status_code == 403, who
    on = _resync_client(monkeypatch, db, fake)
    assert on.post(RESYNC, json={"reason": "x"}).status_code == 422  # a reason is required
    assert fake.calls == [] and db.billing_actions.rows == []


@pytest.mark.parametrize("error, status", [
    (stripe.InvalidRequestError("No such account: 'acct_1'", "account"), 409),
    (stripe.APIConnectionError("timed out"), 502),
    (stripe.AuthenticationError("bad key"), 502),
])
def test_a_resync_stripe_refuses_changes_nothing(monkeypatch, error, status):
    captured = _capture_audit(monkeypatch)
    db = _DB()
    _seed_vet(db, _account(requirements={"currently_due": ["individual.id_number"]}))
    before = copy.deepcopy(_vet_row(db))
    admin = _resync_client(monkeypatch, db, _RetrieveStripe(error))
    r = admin.post(RESYNC, json={"reason": "Read it again"})
    assert r.status_code == status and "nothing was changed" in r.json()["detail"]
    assert _vet_row(db) == before and db.billing_actions.rows == []
    assert _resync_rows(captured) and _never_succeeded(captured)


def test_a_resync_refuses_without_onboarding_another_owner_or_another_account(monkeypatch):
    _capture_audit(monkeypatch)
    db = _DB()
    db.users.rows.append({**VET})  # no Connect account yet
    fake = _RetrieveStripe(_account())
    admin = _resync_client(monkeypatch, db, fake)
    assert admin.post(RESYNC, json={"reason": "Read it"}).status_code == 409 and fake.calls == []
    db.users.rows.clear()
    db.users.rows.append({**TRAINER, "stripe_connect_account_id": "acct_1"})  # found first for this account
    _seed_vet(db)
    taken = admin.post(RESYNC, json={"reason": "Read it"})
    assert taken.status_code == 409 and "Another record" in taken.json()["detail"]
    assert "payout_eligibility" not in _vet_row(db) and db.billing_actions.rows == []
    other = _resync_client(monkeypatch, db, _RetrieveStripe(_account(id="acct_other")))
    db.users.rows[:] = [r for r in db.users.rows if r["id"] != "trainer-1"]
    assert other.post(RESYNC, json={"reason": "Read it"}).status_code == 502
    assert "payout_eligibility" not in _vet_row(db) and db.billing_actions.rows == []


def test_a_webhook_during_the_read_wins_and_the_resync_writes_nothing(monkeypatch):
    captured = _capture_audit(monkeypatch)
    db = _DB()
    _seed_vet(db, _account(requirements={"currently_due": ["individual.id_number"]}))

    def webhook_lands():  # a fresher account.updated is handled while Stripe is being read
        asyncio.run(kyc.apply_account_update(db, _account(payouts_enabled=False, requirements={
            "disabled_reason": "requirements.past_due"}), now=NOW + timedelta(minutes=1)))
    admin = _resync_client(monkeypatch, db, _RetrieveStripe(_account(), during=webhook_lands))
    r = admin.post(RESYNC, json={"reason": "Read it"})
    # Its one compare-and-set matched nothing, so the runner says nothing was applied and frees the key.
    assert r.status_code == 409 and r.json()["detail"]["code"] == "admin_action_target_changed"
    assert r.json()["detail"]["message"].endswith("nothing was changed. Open it again to see the latest.")
    row = _vet_row(db)
    assert row["payout_eligibility"]["history"][-1]["source"] == "stripe.account.updated"
    assert row["payout_eligibility"]["stripe_status"] != kyc.ELIGIBLE  # the webhook's state stands
    assert db.billing_actions.rows == [] and _never_succeeded(captured)


def _just_before_the_write(monkeypatch, db, change):
    """Run ``change`` once, right before the resync's conditional write (the update that names the stamp it read)."""
    update = db.users.update_one
    done = []

    async def update_one(query, update_doc, upsert=False):
        if "stripe_connect_updated_at" in (query or {}) and not done:
            done.append(True)
            await change()
        return await update(query, update_doc, upsert=upsert)
    monkeypatch.setattr(db.users, "update_one", update_one)
    return done


def test_a_webhook_that_lands_inside_the_write_still_wins(monkeypatch):
    """#1308 reviews: the freshness check is part of the write itself, not a read before it."""
    captured = _capture_audit(monkeypatch)
    db = _DB()
    _seed_vet(db, _account(requirements={"currently_due": ["individual.id_number"]}))

    async def webhook():  # a fresher account.updated, between apply's own read and its write
        await kyc.apply_account_update(db, _account(payouts_enabled=False, requirements={
            "disabled_reason": "requirements.past_due"}), now=NOW + timedelta(minutes=1))
    done = _just_before_the_write(monkeypatch, db, webhook)
    admin = _resync_client(monkeypatch, db, _RetrieveStripe(_account()))
    r = admin.post(RESYNC, json={"reason": "Read it"})
    assert done and r.status_code == 409 and r.json()["detail"]["code"] == "admin_action_target_changed"
    row = _vet_row(db)
    assert row["payout_eligibility"]["history"][-1]["source"] == "stripe.account.updated"
    assert row["payout_eligibility"]["stripe_status"] != kyc.ELIGIBLE and row["stripe_connect_status"] != "active"
    assert db.billing_actions.rows == [] and _never_succeeded(captured)


def test_a_hold_placed_inside_the_write_is_never_erased(monkeypatch):
    """#1308 review 2: a hold does not move stripe_connect_updated_at, so the write also names the admin action."""
    _capture_audit(monkeypatch)
    db = _DB()
    _seed_vet(db, _account(requirements={"currently_due": ["individual.id_number"]}))

    async def hold():
        row = _vet_row(db)
        row["payout_eligibility"] = kyc.place_hold(row["payout_eligibility"], reason="Second report", actor_id="other",
                                                   action_id="ba_other", expires_at=None, now=NOW)
    done = _just_before_the_write(monkeypatch, db, hold)
    admin = _resync_client(monkeypatch, db, _RetrieveStripe(_account()))
    r = admin.post(RESYNC, json={"reason": "Read it"})
    assert done and r.status_code == 409
    elig = _vet_row(db)["payout_eligibility"]
    assert elig["status"] == kyc.ADMIN_HOLD and elig["admin_hold"]["action_id"] == "ba_other"
    assert db.billing_actions.rows == []


def test_a_resync_keeps_an_admin_hold_and_logs_a_hold_placed_during_the_read(monkeypatch):
    _capture_audit(monkeypatch)
    db = _DB()
    _seed_vet(db, _account(requirements={"currently_due": ["individual.id_number"]}))
    admin = _resync_client(monkeypatch, db, _RetrieveStripe(_account()))
    assert admin.post(HOLD, json={"action": "hold", "reason": "Identity mismatch reported by a barn"}).status_code == 200
    r = admin.post(RESYNC, json={"reason": "Read it"})
    assert r.status_code == 200 and (r.json()["previous_status"], r.json()["status"]) == (kyc.ADMIN_HOLD, kyc.ADMIN_HOLD)
    elig = _vet_row(db)["payout_eligibility"]
    assert elig["status"] == kyc.ADMIN_HOLD and elig["stripe_status"] == kyc.ELIGIBLE  # Stripe's view, the hold kept
    assert admin.post(HOLD, json={"action": "lift", "reason": "Cleared"}).status_code == 200

    def hold_now():  # another operator places a hold while Stripe is being read
        row = _vet_row(db)
        row["payout_eligibility"] = kyc.place_hold(row["payout_eligibility"], reason="Second report", actor_id="other",
                                                   action_id="ba_other", expires_at=None, now=NOW)
    held = _resync_client(monkeypatch, db, _RetrieveStripe(_account(), during=hold_now))
    r = held.post(RESYNC, json={"reason": "Read it again"})
    assert r.status_code == 200 and r.json()["previous_status"] == kyc.ADMIN_HOLD
    assert db.billing_actions.rows[-1]["previous_status"] == kyc.ADMIN_HOLD
