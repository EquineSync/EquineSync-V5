"""FF-35-R006 (founder, C37, 2 Nov 2026 12:30Z): from day 14 past due a barn is read-only (no new records
or edits; reads and exports stay), replacing the day-60 block entirely. Emails and the reinstatement fee
are unchanged. Behind FINANCE_FEATURES=nonpayment_read_only; with it off, dunning is exactly as before.
"""
import asyncio
import logging

import pytest
from pymongo.errors import DuplicateKeyError
from datetime import datetime, timedelta, timezone
from typing import Any, Dict

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from core import dunning
from core.tenancy import make_require_active_facility
from tests.test_dunning_engine import _FakeDB, _sub_row  # noqa: F401

START = datetime(2026, 1, 1, tzinfo=timezone.utc)


class _Missing(Exception):
    code = "resource_missing"


class _StripeAnswered(Exception):
    """An error Stripe answered with, carrying its HTTP status as the SDK's errors do."""
    def __init__(self, http_status):
        super().__init__(f"Stripe answered {http_status}")
        self.http_status = http_status


class _Stripe:
    """Stripe as dunning reads and writes it: a subscription's invoices (listed two to a page, so the
    paging is exercised), invoice items and invoices, and Checkout sessions (retrieve, expire).
    ``unreadable`` makes every read fail; ``fail_delete`` makes an item delete fail."""

    PAGE = 2

    def __init__(self, calls):
        self.calls, self.invoice_facts, self.item_facts, self.unreadable = calls, {}, {}, False
        self.session_facts, self.fail_delete, self.items_made, self.fail_create_item = {}, False, 0, False
        self.lose_delete_response, self.keys = False, {}
        self.lose_create_response, self.unreadable_after_delete = False, False
        self.fail_list, self.poisoned, self.fail_lines, self.blind_after_create = False, set(), False, False
        self.in_flight, self.plan_facts = set(), []
        # How a Checkout create ends: None (it answers), "refused" (Stripe says no: 400, nothing made), "no_answer"
        # (no connection: nothing made), "lost" (made, and the answer is lost), "server_error" (made, then a 500).
        self.session_create = None
        self.v1 = self
        stripe = self

        class Invoices:
            def list(self, params):
                return stripe._page(params["subscription"], None)

            def retrieve(self, invoice_id):
                stripe._read()
                return dict(stripe.invoice_facts[invoice_id])

        class Items:
            def create(self, params, options=None):
                key = (options or {}).get("idempotency_key")
                if key in stripe.poisoned:
                    raise _ReplayedFailure("a saved 500 replayed under this key")
                if key in stripe.in_flight:
                    raise _KeyInUse("another request is using this key")
                if key and key in stripe.keys:
                    return dict(stripe.keys[key])
                stripe.calls.append({"kind": "invoice_item", "params": params})
                if stripe.fail_create_item:
                    raise ConnectionError("Stripe unreachable")
                made = self._make(params)
                if key:
                    stripe.keys[key] = made
                if stripe.lose_create_response:
                    stripe.fail_list = stripe.blind_after_create
                    raise ConnectionError("the item was created; its response was lost")
                return made

            def _make(self, params):
                stripe.items_made += 1
                item_id = f"ii_test_{stripe.items_made}"
                stripe.item_facts[item_id] = {"id": item_id, "invoice": None, "customer": params.get("customer"),
                                              "metadata": params.get("metadata") or {}}
                return {"id": item_id, "amount": params.get("amount")}

            def list(self, params):
                stripe._read()
                if stripe.fail_list:
                    raise ConnectionError("Stripe unreachable")
                return _ItemListing([dict(i) for i in stripe.item_facts.values()
                                     if i.get("customer") == params.get("customer")
                                     and not (params.get("pending") and i.get("invoice"))])

            def delete(self, item_id):
                stripe.calls.append({"kind": "delete_item", "item": item_id})
                if stripe.fail_delete:
                    stripe.unreadable = stripe.unreadable_after_delete
                    raise ConnectionError("Stripe unreachable")
                del stripe.item_facts[item_id]
                stripe.unreadable = stripe.unreadable_after_delete
                if stripe.lose_delete_response:
                    raise ConnectionError("the delete happened; its response was lost")
                return {"id": item_id, "deleted": True}

            def retrieve(self, item_id):
                stripe._read()
                if item_id not in stripe.item_facts:
                    raise _Missing(item_id)
                return dict(stripe.item_facts[item_id])

        class Sessions:
            def create(self, params):
                stripe.calls.append({"kind": "checkout_session", "params": params})
                if stripe.session_create == "refused":
                    raise _StripeAnswered(400)
                if stripe.session_create == "no_answer":
                    raise ConnectionError("no answer from Stripe; nothing was created")
                session_id = f"cs_made_{len(stripe.session_facts)}"
                stripe.session_facts[session_id] = {"id": session_id, "url": f"https://stripe.invalid/{session_id}",
                                                    "status": "open", "payment_status": "unpaid", "lines": [],
                                                    "customer": params.get("customer"), "mode": params.get("mode"),
                                                    "subscription": None, "metadata": params.get("metadata") or {}}
                if stripe.session_create == "lost":
                    raise ConnectionError("the session was created; its answer was lost")
                if stripe.session_create == "server_error":
                    raise _StripeAnswered(500)
                return dict(stripe.session_facts[session_id])

            def retrieve(self, session_id):
                stripe._read()
                return dict(stripe.session_facts[session_id])

            def list(self, params):
                stripe._read()
                return {"data": [dict(s) for s in stripe.session_facts.values()
                                 if s.get("customer") == params.get("customer")]}

            def line_items_list(self, session_id, params=None):
                stripe._read()
                if stripe.fail_lines:
                    raise ConnectionError("Stripe unreachable")
                return {"data": [dict(line) for line in stripe.session_facts[session_id].get("lines", [])]}

            def expire(self, session_id):
                stripe.calls.append({"kind": "expire_session", "session": session_id})
                if stripe.session_facts[session_id]["status"] != "open":
                    raise ValueError("only an open session can be expired")
                stripe.session_facts[session_id]["status"] = "expired"
                return dict(stripe.session_facts[session_id])

        self.invoices, self.invoice_items = Invoices(), Items()
        self.prices = type("Prices", (), {"retrieve": lambda _, price_id: {"id": price_id, "tax_behavior": "exclusive"}})()
        self.subscriptions = type("Subscriptions", (), {"list": lambda _, params: stripe._plans(params),
                                                        "retrieve": lambda _, plan_id: stripe._plan(plan_id)})()
        sessions = Sessions()
        sessions.line_items = type("LineItems", (), {"list": lambda _, sid, params=None: sessions.line_items_list(sid, params)})()
        self.checkout = type("Checkout", (), {"sessions": sessions})()

    def _read(self):
        if self.unreadable:
            raise ConnectionError("Stripe unreachable")

    def _plans(self, params):
        self._read()
        assert params["status"] == "all"  # the default leaves out past_due and unpaid
        self.calls.append({"kind": "list_plans", "customer": params["customer"]})
        return _Listing([dict(p) for p in self.plan_facts])

    def _plan(self, plan_id):
        self._read()
        for plan in self.plan_facts:
            if plan["id"] == plan_id:
                return dict(plan)
        raise _Missing(plan_id)

    def _page(self, subscription_id, after):
        self._read()
        rows = [dict(i) for i in self.invoice_facts.values() if i["subscription"] == subscription_id]
        start = 0 if after is None else [r["id"] for r in rows].index(after) + 1
        return _Page(self, subscription_id, rows[start:start + self.PAGE], start + self.PAGE < len(rows))


class _Listing(dict):
    def __init__(self, data):
        super().__init__(data=data, has_more=False)

    def auto_paging_iter(self):
        yield from self["data"]


class _ItemListing(dict):
    """A customer's invoice items, two to a page: ``data`` is the first page only, as Stripe returns it."""
    def __init__(self, data):
        super().__init__(data=data[:_Stripe.PAGE], has_more=len(data) > _Stripe.PAGE)
        self.every = data

    def auto_paging_iter(self):
        yield from self.every


class _ReplayedFailure(Exception):
    """As Stripe answers a key that saved a failure: the same error, marked as a replay."""
    headers = {"Idempotent-Replayed": "true"}


class _KeyInUse(Exception):
    """As Stripe answers while the first request under this key is still running: not a saved failure."""
    code, headers = "idempotency_key_in_use", {}


class _Page(dict):
    def __init__(self, stripe, subscription_id, data, has_more):
        super().__init__(data=data, has_more=has_more)
        self.stripe, self.subscription_id = stripe, subscription_id

    def auto_paging_iter(self):
        page = self
        while True:
            yield from page["data"]
            if not page["has_more"]:
                return
            page = self.stripe._page(self.subscription_id, page["data"][-1]["id"])


_STATE: Dict[str, Any] = {"calls": []}


def _stripe() -> "_Stripe":
    return _STATE["stripe"]


def _fresh_stripe():
    _STATE["stripe"] = _Stripe(_STATE["calls"])


def _db(**sub):
    _fresh_stripe()
    db = _FakeDB()
    db.subscriptions.rows.append(_sub_row(dunning_stage=dunning.STAGE_WARNING, dunning_started_at=START.isoformat(), **sub))
    db.barns.rows.append({"id": "barn-dunning-1", "status": "active"})
    return db


def _sync(db, days):
    return asyncio.run(dunning.sync_dunning_state(db, subscription_id="sub_dunning_1", status="past_due",
                                                  now=START + timedelta(days=days)))


def _fake_stripe(monkeypatch, calls=None):
    _STATE["calls"] = calls if calls is not None else []
    _fresh_stripe()
    monkeypatch.setattr("core.dunning.stripe_client", lambda api_key=None, timeout=None: _stripe())


def test_read_only_from_day_14_replaces_the_day_60_block(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "nonpayment_read_only")
    _fake_stripe(monkeypatch)
    db = _db()
    _sync(db, 13)
    assert not db.barns.rows[0].get("dunning_read_only")
    emails = list(db.subscriptions.rows[0].get("pending_emails") or [])
    _sync(db, 14)  # still the warning stage: read-only is tracked on its own, and no email goes
    barn, sub = db.barns.rows[0], db.subscriptions.rows[0]
    assert (barn["dunning_read_only"], barn["dunning_stage"], sub["dunning_read_only"]) == (True, dunning.STAGE_WARNING, True)
    assert list(sub.get("pending_emails") or []) == emails
    _sync(db, 46)  # the $50 fee is assessed as before
    assert db.subscriptions.rows[0]["dunning_fee_cents"] == dunning.REINSTATEMENT_FEE_CENTS
    _sync(db, 61)
    barn = db.barns.rows[0]
    # The restricted flag is written as before; with the switch on the gate reads it as read-only.
    assert (barn["dunning_stage"], barn["dunning_restricted"], barn["dunning_read_only"]) == (dunning.STAGE_RESTRICTED, True, True)
    asyncio.run(dunning.sync_dunning_state(db, subscription_id="sub_dunning_1", status="active", now=START + timedelta(days=62)))
    barn = db.barns.rows[0]  # paid: everything lifts
    assert (barn["dunning_read_only"], barn["dunning_restricted"], barn["dunning_stage"]) == (False, False, dunning.STAGE_NONE)


def test_switched_off_dunning_is_unchanged_and_switching_off_restores_the_block_at_once(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _db()
    _sync(db, 20)
    _sync(db, 61)
    assert db.barns.rows[0]["dunning_restricted"] is True
    assert "dunning_read_only" not in db.barns.rows[0]  # not even written while dormant
    # Switched on for a barn already restricted: read-only on the next tick, no new email.
    monkeypatch.setenv("FINANCE_FEATURES", "nonpayment_read_only")
    emails = list(db.subscriptions.rows[0].get("pending_emails") or [])
    _sync(db, 62)
    barn = db.barns.rows[0]
    assert (barn["dunning_read_only"], barn["dunning_restricted"]) == (True, True)
    assert list(db.subscriptions.rows[0].get("pending_emails") or []) == emails
    # Switched off again: the gate blocks it at once, with no tick in between.
    monkeypatch.setenv("FINANCE_FEATURES", "")
    blocked = _client(STAFF, {**barn, "id": "barn-1"})
    assert blocked.get("/api/records").status_code == 403


def _client(user: Dict[str, Any], barn: Dict[str, Any]):
    db = _FakeDB()
    db.barns.rows.append(barn)

    async def get_current_user():
        return dict(user)
    gate = make_require_active_facility(db, get_current_user)
    app = FastAPI()

    @app.api_route("/api/records", methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"])
    async def records(_user=Depends(gate)):
        return {"ok": True}

    @app.post("/api/reports/families/{family}/export")
    async def export(family: str, _user=Depends(gate)):
        return {"ok": True}

    @app.post("/api/payroll-rules/summary")
    async def payroll_summary(_user=Depends(gate)):
        return {"ok": True}

    @app.api_route("/api/invoices/{invoice_id}/checkout", methods=["POST", "DELETE"])
    async def checkout(invoice_id: str, _user=Depends(gate)):
        return {"ok": True}

    for path in ("/api/billing/trainer-invoices/{invoice_id}/checkout", "/api/safeguarding/reports",
                 "/api/student-profiles/{student_id}/guardian-links/{link_id}/revoke",
                 "/api/student-profiles/{student_id}/guardian-links/{link_id}/restrict",
                 "/api/student-profiles/{student_id}/guardian-links/{link_id}/restrict/lift",
                 "/api/student-profiles/editor-commands/care_editor_access_guardian/restrict",
                 "/api/student-profiles/editor-commands/care_editor_access_guardian/restrict/withdraw",
                 "/api/student-profiles/editor-commands/care_editor_access_guardian/lift",
                 "/api/student-profiles/editor-commands/care_editor_access_guardian/lift/withdraw",
                 "/api/staff-portal/time-clock/clock-in", "/api/staff-portal/time-clock/{record_id}/clock-out",
                 "/api/emergency-authorization/disclaimer/agree"):
        app.add_api_route(path, _ok, methods=["POST"], dependencies=[Depends(gate)])

    @app.post("/api/horses/{horse_id}/notes")
    async def note(horse_id: str, _user=Depends(gate)):
        return {"ok": True}

    @app.post("/api/export-settings")
    async def export_settings(_user=Depends(gate)):
        return {"ok": True}
    return TestClient(app)


async def _ok():
    return {"ok": True}


STAFF = {"id": "u1", "role": "barn_manager", "barn_id": "barn-1"}


def test_a_read_only_barn_reads_and_exports_but_writes_nothing(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "nonpayment_read_only")
    client = _client(STAFF, {"id": "barn-1", "status": "active", "dunning_read_only": True})
    assert client.get("/api/records").status_code == 200
    assert client.head("/api/records").status_code == 200
    for method in ("post", "put", "patch", "delete"):
        refused = getattr(client, method)("/api/records")
        assert refused.status_code == 403 and "read-only" in refused.json()["detail"], method
    assert client.post("/api/reports/families/billing/export").status_code == 200
    assert client.post("/api/payroll-rules/summary").status_code == 200  # a read that is a POST
    assert client.post("/api/export-settings").status_code == 403  # only listed routes are reads
    assert client.post("/api/horses/export/notes").status_code == 403  # the route, not the URL, decides
    owner = _client({**STAFF, "role": "horse_owner"}, {"id": "barn-1", "status": "active", "dunning_read_only": True})
    assert owner.post("/api/records").status_code == 200  # the founder's data-continuity carve-out stays


def test_a_barn_not_past_due_keeps_writing_with_the_switch_on(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "nonpayment_read_only")
    for barn in ({"id": "barn-1", "status": "active"},
                 {"id": "barn-1", "status": "active", "dunning_read_only": False, "dunning_restricted": False}):
        client = _client(STAFF, barn)
        assert client.post("/api/records").status_code == 200
        assert client.delete("/api/records").status_code == 200


def test_payments_and_safety_actions_stay_open_while_read_only(monkeypatch):
    """Founder C45: customers keep paying. Lead ruling (founder may overrule): safety is never blocked."""
    monkeypatch.setenv("FINANCE_FEATURES", "nonpayment_read_only")
    client = _client({**STAFF, "role": "rider"}, {"id": "barn-1", "status": "active", "dunning_read_only": True})
    for path in ("/api/invoices/i1/checkout", "/api/billing/trainer-invoices/i1/checkout", "/api/safeguarding/reports",
                 "/api/student-profiles/s1/guardian-links/l1/revoke", "/api/student-profiles/s1/guardian-links/l1/restrict",
                 "/api/student-profiles/editor-commands/care_editor_access_guardian/restrict",
                 "/api/student-profiles/editor-commands/care_editor_access_guardian/restrict/withdraw",
                 "/api/staff-portal/time-clock/clock-in", "/api/staff-portal/time-clock/r1/clock-out",
                 # #1588: without this agreement the page hides the owner's emergency vet instructions
                 "/api/emergency-authorization/disclaimer/agree"):
        assert client.post(path).status_code == 200, path
    # Lifting a guardian restriction is not a safety action; another method on an allowed path is not allowed.
    assert client.post("/api/student-profiles/s1/guardian-links/l1/restrict/lift").status_code == 403
    for tail in ("lift", "lift/withdraw"):
        path = "/api/student-profiles/editor-commands/care_editor_access_guardian/" + tail
        assert client.post(path).status_code == 403, path
    assert client.delete("/api/invoices/i1/checkout").status_code == 403


CONTINUITY = ("/api/horse-transfers", "/api/horse-stays", "/api/horse-transfers/editor-commands/care_editor_transfer/create",
              "/api/horse-transfers/{transfer_id}/barn-approve", "/api/horse-transfers/{transfer_id}/accept",
              "/api/horse-transfers/{transfer_id}/cancel", "/api/horse-transfers/editor-commands/care_editor_transfer/cancel",
              "/api/horse-transfers/editor-commands/care_editor_transfer/create/withdraw",
              "/api/horse-transfers/editor-commands/care_editor_transfer/cancel/withdraw",
              "/api/horse-stays/{stay_id}/departure", "/api/horse-stays/{stay_id}/finish")
STILL_READ_ONLY = ("/api/horse-stays/{stay_id}/arrival", "/api/horse-stays/{stay_id}/plan",
                   "/api/horse-stays/{stay_id}/corrections", "/api/horse-stays/{stay_id}/items/{key}",
                   "/api/horse-transfers/{transfer_id}/start-move", "/api/horse-transfers/{transfer_id}/successor-access",
                   "/api/horse-transfers/{transfer_id}/reconcile")


def _horse_routes(user):
    db = _FakeDB()
    db.barns.rows.append({"id": "barn-1", "status": "active", "dunning_read_only": True})

    async def get_current_user():
        return dict(user)
    gate = make_require_active_facility(db, get_current_user)
    app = FastAPI()
    for path in CONTINUITY + STILL_READ_ONLY:
        app.add_api_route(path, _ok, methods=["POST"], dependencies=[Depends(gate)])
    return TestClient(app)


def _url(template):
    return template.replace("{transfer_id}", "t1").replace("{stay_id}", "s1").replace("{key}", "k1")


@pytest.mark.parametrize("role", ["barn_manager", "trainer", "parent", "rider"])
def test_a_horse_is_still_sold_and_its_departure_recorded_while_read_only(monkeypatch, role):
    """FF-07-R007 (lead 7 Nov; confirmed by the founder 8 Nov 22:29Z): only the barn's nonpayment stops refusing."""
    from core.tenancy import HORSE_CONTINUITY_WHILE_READ_ONLY
    monkeypatch.setenv("FINANCE_FEATURES", "nonpayment_read_only")
    assert HORSE_CONTINUITY_WHILE_READ_ONLY == {("POST", path) for path in CONTINUITY} | {
        ("POST", "/api/recovery-drafts/open"), ("PUT", "/api/recovery-drafts/{draft_id}"), ("DELETE", "/api/recovery-drafts/{draft_id}")}
    client = _horse_routes({**STAFF, "role": role})
    for path in CONTINUITY:
        assert client.post(_url(path)).status_code == 200, path
    for path in STILL_READ_ONLY:
        refused = client.post(_url(path))
        assert refused.status_code == 403 and "read-only" in refused.json()["detail"], path


def test_with_read_only_on_a_restricted_barn_still_reads(monkeypatch):
    """A barn restricted before the switch went on is read-only, never fully blocked."""
    monkeypatch.setenv("FINANCE_FEATURES", "nonpayment_read_only")
    client = _client(STAFF, {"id": "barn-1", "status": "active", "dunning_restricted": True})
    assert client.get("/api/records").status_code == 200
    assert client.post("/api/records").status_code == 403


def test_switched_off_the_gate_is_unchanged(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "")
    stale = _client(STAFF, {"id": "barn-1", "status": "active", "dunning_read_only": True})
    assert stale.post("/api/records").status_code == 200  # read-only means nothing while dormant
    blocked = _client(STAFF, {"id": "barn-1", "status": "active", "dunning_restricted": True})
    assert blocked.get("/api/records").status_code == 403  # the day-60 block as before


def test_the_status_names_read_only_only_while_switched_on(monkeypatch):
    db = _FakeDB()
    db.barns.rows.append({"id": "barn-1", "dunning_stage": dunning.STAGE_WARNING, "dunning_read_only": True})
    monkeypatch.setenv("FINANCE_FEATURES", "")
    assert asyncio.run(dunning.dunning_status_for(db, STAFF)) == {"stage": dunning.STAGE_WARNING, "restricted": False}
    monkeypatch.setenv("FINANCE_FEATURES", "nonpayment_read_only")
    assert asyncio.run(dunning.dunning_status_for(db, STAFF))["read_only"] is True
    # Restricted before the switch went on, not yet re-synced: read-only, as the gate treats it.
    db.barns.rows[0] = {"id": "barn-1", "dunning_stage": dunning.STAGE_RESTRICTED, "dunning_restricted": True}
    assert asyncio.run(dunning.dunning_status_for(db, STAFF))["read_only"] is True


def _gated(dependant) -> bool:
    return any(getattr(d.call, "__name__", "") == "_require_active_facility" or _gated(d) for d in dependant.dependencies)


def test_the_allowed_list_matches_the_apps_gated_routes():
    """Every listed (method, template) is a gated route of the real app, and every gated non-GET export
    route is listed, so a new export (or a write that looks like one) gets a decision, not a silent pass."""
    from fastapi.routing import APIRoute
    from core.tenancy import ALLOWED_WHILE_READ_ONLY
    from server import app
    gated_writes = {(m, r.path_format) for r in app.routes if isinstance(r, APIRoute) and _gated(r.dependant)
                    for m in set(r.methods) - {"GET", "HEAD", "OPTIONS"}}
    assert ALLOWED_WHILE_READ_ONLY <= gated_writes, ALLOWED_WHILE_READ_ONLY - gated_writes
    assert {w for w in gated_writes if "export" in w[1]} <= ALLOWED_WHILE_READ_ONLY


def test_read_only_lifts_when_the_debt_is_paid_never_by_cancelling(monkeypatch):
    """#940 must-fix 1, as the lead ruled on #960: cancelling while past due keeps the barn read-only (the
    debt stands); paying it lifts read-only, with or without a new subscription. "unpaid" is still unpaid."""
    monkeypatch.setenv("FINANCE_FEATURES", "nonpayment_read_only")
    _fake_stripe(monkeypatch)
    db = _held()
    _at(db, 0)
    _at(db, 20)
    _at(db, 21, "canceled")
    assert db.barns.rows[0]["dunning_read_only"] is True
    _paid(db, "sub_dunning_1")  # paid off, not re-subscribed
    assert (db.barns.rows[0]["dunning_read_only"], db.subscriptions.rows[0]["dunning_read_only"]) == (False, False)
    db = _held()
    _at(db, 0)
    _at(db, 20)
    _at(db, 21, "unpaid")
    _paid(db, "sub_dunning_1")  # an unpaid subscription recovers through Stripe going active, not here
    assert db.barns.rows[0]["dunning_read_only"] is True


def test_switched_off_an_ended_subscription_keeps_the_day_60_restriction(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _db()
    _sync(db, 61)
    asyncio.run(dunning.sync_dunning_state(db, subscription_id="sub_dunning_1", status="canceled", now=START + timedelta(days=62)))
    assert db.barns.rows[0]["dunning_restricted"] is True and "dunning_read_only" not in db.barns.rows[0]


def test_the_day_60_email_says_read_only_while_switched_on(monkeypatch):
    """Founder C46: the same day-60 email, worded for read-only; timing and fee unchanged."""
    from tests.test_dunning_engine import dispatcher
    sent = []

    async def fake_send(**kwargs):
        sent.append(kwargs)
        return {"status": "dev_logged", "dev": True}

    def run_pass():
        db = _FakeDB()
        db.subscriptions.rows.append(_sub_row(pending_emails=["dunning_restricted"],
                                              dunning_started_at=(START - timedelta(days=61)).isoformat()))
        db.users.rows[0].update({"email": "owner@example.com", "full_name": "Jamie Rider"})
        asyncio.run(dispatcher.run_subscription_email_pass(db, {"send": fake_send}))
    monkeypatch.setenv("FINANCE_FEATURES", "")
    run_pass()
    monkeypatch.setenv("FINANCE_FEATURES", "nonpayment_read_only")
    run_pass()
    assert [(m["template"], m["subject"]) for m in sent] == [
        ("dunning_restricted", "EquineSync — your account access is now restricted"),
        ("dunning_read_only", "EquineSync — your account is read-only until payment")]
    from pathlib import Path
    body = (Path(__file__).resolve().parents[1] / "email_templates" / "dunning_read_only.html").read_text()
    assert "readable and exportable" in body and "{reinstatement_fee}" in body


def test_direct_late_rechecks_still_work_and_still_refuse_a_disabled_barn(monkeypatch):
    """report_selection calls the gate as gate(user=...) and ai_workflows as gate(user): no request, so no
    method to judge (their own request already passed the gate); a disabled barn is still refused."""
    import pytest
    from fastapi import HTTPException
    monkeypatch.setenv("FINANCE_FEATURES", "nonpayment_read_only")
    db = _FakeDB()
    db.barns.rows.append({"id": "barn-1", "status": "active", "dunning_read_only": True})
    gate = make_require_active_facility(db, lambda: None)
    assert asyncio.run(gate(user=dict(STAFF)))["id"] == "u1"
    assert asyncio.run(gate(dict(STAFF)))["id"] == "u1"
    db.barns.rows[0]["status"] = "disabled"
    with pytest.raises(HTTPException) as refused:
        asyncio.run(gate(dict(STAFF)))
    assert refused.value.status_code == 403


def _held(subscription_id="sub_dunning_1"):
    """A barn that points at its subscription, which starts with no dunning: the real stamping path."""
    _fresh_stripe()
    db = _FakeDB()
    db.subscriptions.rows.append(_sub_row(stripe_subscription_id=subscription_id))
    db.barns.rows.append({"id": "barn-dunning-1", "status": "active", "subscription_id": subscription_id})
    return db


def _at(db, days, status="past_due", sub="sub_dunning_1"):
    """As the webhook handlers do: the subscription's status is written, then dunning is synced; a cancel
    then runs the invoice-facts check. A subscription that goes past due has an open invoice."""
    for row in db.subscriptions.rows:
        if row.get("stripe_subscription_id") == sub:
            row["status"] = status
    now = START + timedelta(days=days)
    if status == "past_due" and not any(r.get("subscription_id") == sub for r in db.subscription_invoices.rows):
        _invoice(db, sub, f"in_{sub}_1")
    result = asyncio.run(dunning.sync_dunning_state(db, subscription_id=sub, status=status, now=now))
    if status == "canceled":
        asyncio.run(dunning.record_subscription_ended(db, sub, now=now))
    return result


def _no_fee_is_billed(monkeypatch):
    """For a test about the balance alone: no fee item is billed, so the plan's invoices are all it owes.

    Since #960 finding 5 the fee is owed by state. These tests take a debt from day 0 straight to day 61; under the
    old rule (charged on the move to suspended only) that skipped the fee, and they relied on it. The fee has its
    own tests, among them one for exactly this jump."""
    monkeypatch.setattr("core.dunning._assess_reinstatement_fee", lambda *a, **k: _none())


def _invoice(db, sub, iid, status="open"):
    """An invoice at Stripe and its local row, as the invoice webhooks write it. Stripe's invoice names its customer:
    the subscription's, as Stripe bills it."""
    customer = next((row.get("stripe_customer_id") for row in db.subscriptions.rows
                     if row.get("stripe_subscription_id") == sub), None) or "cus_dunning_1"
    _stripe().invoice_facts[iid] = {"id": iid, "subscription": sub, "status": status, "customer": customer}
    db.subscription_invoices.rows.append({"stripe_invoice_id": iid, "subscription_id": sub, "status": status})


def test_the_past_due_banner_goes_when_the_debt_is_paid(monkeypatch):
    """#955: the barn's stage goes back to none when it is lifted; that is now when the debt is paid."""
    _fake_stripe(monkeypatch)
    for switch in ("nonpayment_read_only", ""):
        monkeypatch.setenv("FINANCE_FEATURES", switch)
        db = _held()
        _at(db, 0)
        _at(db, 20)
        assert db.barns.rows[0]["dunning_stage"] == dunning.STAGE_WARNING, switch  # stamped by the sync itself
        _at(db, 21, "canceled")
        assert db.barns.rows[0]["dunning_stage"] == dunning.STAGE_WARNING, switch  # still owed
        _paid(db, "sub_dunning_1")
        assert db.barns.rows[0]["dunning_stage"] == dunning.STAGE_NONE, switch
        # Re-subscribed and paid off: the banner goes; a new past-due period stamps it again; a late cancel
        # of the old subscription changes nothing.
        db = _held()
        _at(db, 0)
        _at(db, 21, "canceled")
        _resubscribe(db, 22)
        assert db.barns.rows[0]["dunning_stage"] == dunning.STAGE_WARNING, switch
        _paid(db, "sub_dunning_1")
        assert db.barns.rows[0]["dunning_stage"] == dunning.STAGE_NONE, switch
        _at(db, 40, sub="sub_new")
        assert db.barns.rows[0]["dunning_stage"] == dunning.STAGE_WARNING, switch
        _at(db, 41, "canceled")
        assert db.barns.rows[0]["dunning_stage"] == dunning.STAGE_WARNING, switch


def test_a_subscription_that_never_paid_does_not_clear_another_still_past_due(monkeypatch):
    """#955 review: a re-subscribe left incomplete_expired (it held the barn's pointer, never paid, was
    never past due) must not reset the stage of the subscription that still is."""
    _fake_stripe(monkeypatch)
    for switch in ("nonpayment_read_only", ""):
        monkeypatch.setenv("FINANCE_FEATURES", switch)
        db = _held()
        _at(db, 0)
        _at(db, 20)
        db.subscriptions.rows.append(_sub_row(stripe_subscription_id="sub_try", status="incomplete"))
        db.barns.rows[0].update({"subscription_id": None, "last_inactive_subscription_id": "sub_try"})
        _at(db, 21, "incomplete_expired", sub="sub_try")
        assert db.barns.rows[0]["dunning_stage"] == dunning.STAGE_WARNING, switch


def test_a_barn_pointing_at_another_subscription_is_not_lifted(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "nonpayment_read_only")
    _fake_stripe(monkeypatch)
    db = _held()
    _at(db, 0)
    _at(db, 61)
    db.barns.rows[0]["subscription_id"] = "someone-elses-plan"
    _at(db, 62, "canceled")
    barn = db.barns.rows[0]
    assert (barn["dunning_stage"], barn["dunning_restricted"], barn["dunning_read_only"]) == (dunning.STAGE_RESTRICTED, True, True)


def test_cancelling_a_restricted_barn_lifts_nothing_whatever_the_switch(monkeypatch):
    _fake_stripe(monkeypatch)
    _no_fee_is_billed(monkeypatch)
    for switch in ("", "nonpayment_read_only"):
        monkeypatch.setenv("FINANCE_FEATURES", switch)
        db = _held()
        _at(db, 0)
        _at(db, 61)
        _at(db, 62, "canceled")
        barn = db.barns.rows[0]
        assert (barn["dunning_stage"], barn["dunning_restricted"]) == (dunning.STAGE_RESTRICTED, True), switch
        _paid(db, "sub_dunning_1")
        barn = db.barns.rows[0]
        assert (barn["dunning_stage"], barn["dunning_restricted"], barn.get("dunning_read_only", False)) == (
            dunning.STAGE_NONE, False, False), switch


def _restricted_with_fee(db):
    _at(db, 0)
    _at(db, 46)  # the $50 reinstatement fee is billed as a pending invoice item
    _at(db, 61)
    return db.subscriptions.rows[0].get("dunning_fee_invoice_item_id")


def _paid(db, subscription_id, *items, invoice=None):
    """invoice.paid for an invoice of ``subscription_id`` carrying these invoice items (basil line shape),
    after the handler has written it paid. With no invoice named, it pays that subscription's open invoices,
    or a new one of its own (a new subscription's first invoice)."""
    rows = [r for r in db.subscription_invoices.rows if r.get("subscription_id") == subscription_id
            and (r["stripe_invoice_id"] == invoice if invoice else r.get("status") == "open")]
    if not rows:
        _invoice(db, subscription_id, invoice or f"in_{subscription_id}_{len(db.subscription_invoices.rows)}")
        rows = [db.subscription_invoices.rows[-1]]
    lines = [{"parent": {"invoice_item_details": {"invoice_item": item}}} for item in items]
    for row in rows:
        row["status"] = "paid"
        _stripe().invoice_facts[row["stripe_invoice_id"]]["status"] = "paid"
        for item in items:
            _stripe().item_facts.setdefault(item, {"id": item})["invoice"] = row["stripe_invoice_id"]
        asyncio.run(dunning.record_invoice_paid(db, {"id": row["stripe_invoice_id"], "lines": {"data": lines}},
                                                subscription_id=subscription_id))


def _resubscribe(db, days=63):
    db.subscriptions.rows.append(_sub_row(stripe_subscription_id="sub_new", status="active"))
    db.barns.rows[0]["subscription_id"] = "sub_new"
    _at(db, days, "active", sub="sub_new")


def test_a_restricted_barn_that_re_subscribes_is_lifted_once_its_old_debt_is_paid(monkeypatch):
    """Lead (2 Nov, found in #955's review; live in production): a day-60 restricted barn that cancelled
    and re-subscribed stayed blocked for good. Lead ruling: it is lifted when the old balance and the $50
    fee are paid (the fee rides on the new subscription's first invoice), in either order, whatever the
    switch; a new subscription alone never lifts it."""
    _fake_stripe(monkeypatch)
    for switch in ("", "nonpayment_read_only"):
        for order in ("fee first", "balance first"):
            monkeypatch.setenv("FINANCE_FEATURES", switch)
            db = _held()
            fee = _restricted_with_fee(db)
            assert fee, "the fee's invoice item is recorded"
            _at(db, 62, "canceled")
            _resubscribe(db)
            assert db.barns.rows[0]["dunning_restricted"] is True, (switch, order)  # cancelling first is no way out
            steps = [lambda: _paid(db, "sub_new", fee), lambda: _paid(db, "sub_dunning_1")]
            steps[0 if order == "fee first" else 1]()
            assert db.barns.rows[0]["dunning_restricted"] is True, (switch, order)  # half paid: still blocked
            steps[1 if order == "fee first" else 0]()
            barn = db.barns.rows[0]
            assert (barn["dunning_restricted"], barn.get("dunning_read_only", False), barn["dunning_stage"]) == (
                False, False, dunning.STAGE_NONE), (switch, order)
            assert db.subscriptions.rows[0]["dunning_stage"] == dunning.STAGE_NONE
            client = _client(STAFF, {**barn, "id": "barn-1"})
            assert client.get("/api/records").status_code == 200 and client.post("/api/records").status_code == 200


def test_a_new_subscription_arriving_before_the_old_ones_cancel_lifts_only_at_payoff(monkeypatch):
    """Webhook order (lead): the new subscription's active event lands before the old one's cancel."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    fee = _restricted_with_fee(db)
    _resubscribe(db, 62)  # the old one is still past due
    _at(db, 63, "canceled")  # then it ends, still owing
    assert db.barns.rows[0]["dunning_restricted"] is True
    _paid(db, "sub_dunning_1")
    _paid(db, "sub_new", fee)
    assert db.barns.rows[0]["dunning_restricted"] is False  # the barn's current holder re-checked at payoff


def test_a_fee_never_billed_does_not_hold_the_barn(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    monkeypatch.setattr("core.dunning._assess_reinstatement_fee", lambda *a, **k: _none())
    db = _held()
    assert not _restricted_with_fee(db)
    _at(db, 62, "canceled")
    _resubscribe(db)
    _paid(db, "sub_dunning_1")
    assert db.barns.rows[0]["dunning_restricted"] is False


async def _none():
    return None


def test_paying_off_one_old_debt_does_not_lift_a_barn_still_owing_another(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    fee = _restricted_with_fee(db)
    _at(db, 62, "canceled")
    db.subscriptions.rows.append(_sub_row(stripe_subscription_id="sub_older", status="canceled",
                                          dunning_stage=dunning.STAGE_WARNING, dunning_ended_owing=True))
    _invoice(db, "sub_older", "in_older")  # an earlier plan, ended still owing
    _resubscribe(db)
    _paid(db, "sub_new", fee)
    _paid(db, "sub_dunning_1")
    assert db.subscriptions.rows[0]["dunning_stage"] == dunning.STAGE_NONE  # that debt is settled ...
    assert db.barns.rows[0]["dunning_restricted"] is True  # ... the other is not
    _paid(db, "sub_older")
    assert db.barns.rows[0]["dunning_restricted"] is False


def test_a_new_subscription_going_past_due_does_not_clear_an_old_debt(monkeypatch):
    """#960 review must-fix 1 (the reviewer's probe): restricted, cancelled, re-subscribed; the new
    subscription then goes past due and pays. Neither its stamp nor its payment clears the old restriction."""
    _fake_stripe(monkeypatch)
    for switch in ("", "nonpayment_read_only"):
        monkeypatch.setenv("FINANCE_FEATURES", switch)
        db = _held()
        fee = _restricted_with_fee(db)
        _at(db, 62, "canceled")
        _resubscribe(db)
        _at(db, 70, sub="sub_new")
        barn = db.barns.rows[0]
        assert (barn["dunning_stage"], barn["dunning_restricted"]) == (dunning.STAGE_RESTRICTED, True), switch
        if switch:
            assert barn["dunning_read_only"] is True
        _at(db, 71, "active", sub="sub_new")  # the new subscription's own invoice is paid
        barn = db.barns.rows[0]
        assert (barn["dunning_stage"], barn["dunning_restricted"]) == (dunning.STAGE_RESTRICTED, True), switch
        _paid(db, "sub_dunning_1")
        _paid(db, "sub_new", fee)
        barn = db.barns.rows[0]
        assert (barn["dunning_stage"], barn["dunning_restricted"], barn.get("dunning_read_only", False)) == (
            dunning.STAGE_NONE, False, False), switch


def test_an_old_debt_settled_while_the_new_subscription_is_past_due_shows_its_own_stage(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    fee = _restricted_with_fee(db)
    _at(db, 62, "canceled")
    _resubscribe(db)
    _paid(db, "sub_new", fee)
    _at(db, 70, sub="sub_new")
    _paid(db, "sub_dunning_1")
    barn = db.barns.rows[0]
    assert (barn["dunning_stage"], barn["dunning_restricted"]) == (dunning.STAGE_WARNING, False)


def test_paying_one_of_several_open_invoices_settles_nothing(monkeypatch):
    """#960 review must-fix 2: the debt is settled on invoice facts, not on any one invoice.paid. Paying one
    of several open invoices, a replay or resync of a paid one, or a $0 invoice lifts nothing."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    fee = _restricted_with_fee(db)
    _invoice(db, "sub_dunning_1", "in_second")
    _paid(db, "sub_dunning_1", invoice="in_sub_dunning_1_1")  # paid before the cancel
    _at(db, 62, "canceled")
    assert db.subscriptions.rows[0]["dunning_ended_owing"] is True
    _resubscribe(db)
    _paid(db, "sub_new", fee)
    _paid(db, "sub_dunning_1", invoice="in_sub_dunning_1_1")  # a replay or resync of the pre-cancel payment
    _paid(db, "sub_dunning_1", invoice="in_zero")  # a $0 invoice
    assert db.barns.rows[0]["dunning_restricted"] is True
    _paid(db, "sub_dunning_1", invoice="in_second")
    assert db.barns.rows[0]["dunning_restricted"] is False


def test_an_uncollectible_invoice_is_still_owed(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    fee = _restricted_with_fee(db)
    _invoice(db, "sub_dunning_1", "in_written_off", status="uncollectible")
    _at(db, 62, "canceled")
    _resubscribe(db)
    _paid(db, "sub_dunning_1", invoice="in_sub_dunning_1_1")
    _paid(db, "sub_new", fee)
    assert db.barns.rows[0]["dunning_restricted"] is True


def test_a_void_settles_and_the_tick_sees_it(monkeypatch):
    """Lead ruling 3 Nov: a void is support forgiving the invoice, for the balance and the fee alike. No
    invoice.voided webhook is handled, so Stripe is read; the tick re-checks ended-owing subscriptions."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    fee = _restricted_with_fee(db)
    _at(db, 62, "canceled")
    _resubscribe(db)
    _stripe().invoice_facts["in_sub_dunning_1_1"]["status"] = "uncollectible"
    _stripe().invoice_facts["in_fee"] = {"id": "in_fee", "subscription": "sub_new", "status": "open"}
    _stripe().item_facts[fee]["invoice"] = "in_fee"
    asyncio.run(dunning.run_dunning_tick(db))
    assert db.barns.rows[0]["dunning_restricted"] is True  # written off is still owed; the fee is unpaid
    _stripe().invoice_facts["in_sub_dunning_1_1"]["status"] = "void"
    asyncio.run(dunning.run_dunning_tick(db))
    assert db.barns.rows[0]["dunning_restricted"] is True  # the fee still holds
    assert db.subscription_invoices.rows[0]["status"] == "void"  # the local row refreshed from Stripe
    _stripe().invoice_facts["in_fee"]["status"] = "void"
    asyncio.run(dunning.run_dunning_tick(db))
    assert db.barns.rows[0]["dunning_restricted"] is False
    assert db.subscriptions.rows[0]["dunning_ended_owing"] is False


def test_a_deleted_or_missing_fee_item_is_settled(monkeypatch):
    """Lead ruling 3 Nov: deleting the pending item is how support forgives a fee not yet billed."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    for forgiven in ("deleted", "missing"):
        db = _held()
        fee = _restricted_with_fee(db)
        _at(db, 62, "canceled")
        _paid(db, "sub_dunning_1")
        assert db.barns.rows[0]["dunning_restricted"] is True, forgiven  # the fee is still pending
        if forgiven == "deleted":
            _stripe().item_facts[fee] = {"id": fee, "deleted": True}
        else:
            del _stripe().item_facts[fee]
        asyncio.run(dunning.run_dunning_tick(db))
        assert db.barns.rows[0]["dunning_restricted"] is False, forgiven


def test_an_owed_invoice_on_a_later_page_is_seen(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    _no_fee_is_billed(monkeypatch)
    db = _held()
    _at(db, 0)
    _at(db, 61)
    _invoice(db, "sub_dunning_1", "in_b", status="paid")
    _invoice(db, "sub_dunning_1", "in_c")  # the third invoice: the second page
    _paid(db, "sub_dunning_1", invoice="in_sub_dunning_1_1")
    _at(db, 62, "canceled")
    assert db.subscriptions.rows[0]["dunning_ended_owing"] is True
    _paid(db, "sub_dunning_1", invoice="in_c")
    assert db.barns.rows[0]["dunning_restricted"] is False


def test_a_stripe_read_failure_never_lifts(monkeypatch):
    """Lead ruling 3 Nov: fail closed. With Stripe unreadable, a settled debt waits for the next check."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    _no_fee_is_billed(monkeypatch)
    db = _held()
    _at(db, 0)
    _at(db, 61)
    _paid(db, "sub_dunning_1")  # paid, and the cancel then cannot read Stripe
    _stripe().unreadable = True
    _at(db, 62, "canceled")
    assert db.subscriptions.rows[0]["dunning_ended_owing"] is True
    _paid(db, "sub_dunning_1", invoice="in_sub_dunning_1_1")
    asyncio.run(dunning.run_dunning_tick(db))
    assert db.barns.rows[0]["dunning_restricted"] is True
    _stripe().unreadable = False
    asyncio.run(dunning.run_dunning_tick(db))
    assert db.barns.rows[0]["dunning_restricted"] is False


def test_the_tick_checks_a_bounded_number_least_recently_checked_first(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "")
    monkeypatch.setattr(dunning, "SETTLE_CHECKS_PER_TICK", 2)
    _fake_stripe(monkeypatch)
    db = _held()
    for n in range(3):
        db.subscriptions.rows.append(_sub_row(stripe_subscription_id=f"sub_old{n}", status="canceled",
                                              dunning_stage=dunning.STAGE_WARNING, dunning_ended_owing=True))
        _invoice(db, f"sub_old{n}", f"in_old{n}")
    asyncio.run(dunning.run_dunning_tick(db))
    checked = [r.get("dunning_checked_at") for r in db.subscriptions.rows[1:]]
    assert sum(1 for c in checked if c) == 2
    asyncio.run(dunning.run_dunning_tick(db))
    assert all(r.get("dunning_checked_at") for r in db.subscriptions.rows[1:])  # the third reached next


def test_a_re_subscribe_that_ends_too_is_lifted_when_the_old_debt_is_paid(monkeypatch):
    """#960 re-review must-fix 1, the exact sequence: restricted and cancelled (ended owing), re-subscribed,
    the new first invoice with the fee paid, the new subscription cancelled too, then the old invoice paid."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    fee = _restricted_with_fee(db)
    _at(db, 62, "canceled")
    _resubscribe(db)
    _paid(db, "sub_new", fee)
    _at(db, 70, "canceled", sub="sub_new")
    db.barns.rows[0].update(subscription_id=None, last_inactive_subscription_id="sub_new")  # the cancel mirror
    assert db.barns.rows[0]["dunning_restricted"] is True
    _paid(db, "sub_dunning_1")
    barn = db.barns.rows[0]
    assert (barn["dunning_restricted"], barn["dunning_stage"]) == (False, dunning.STAGE_NONE)


def test_with_no_live_holder_one_settled_debt_does_not_lift_a_barn_owing_another(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    _no_fee_is_billed(monkeypatch)
    db = _held()
    _at(db, 0)
    _at(db, 61)
    _at(db, 62, "canceled")
    db.barns.rows[0].update(subscription_id=None, last_inactive_subscription_id="sub_dunning_1")
    db.subscriptions.rows.append(_sub_row(stripe_subscription_id="sub_older", status="canceled",
                                          dunning_stage=dunning.STAGE_WARNING, dunning_ended_owing=True))
    _invoice(db, "sub_older", "in_older")
    _paid(db, "sub_dunning_1")
    assert db.barns.rows[0]["dunning_restricted"] is True
    _paid(db, "sub_older")
    assert db.barns.rows[0]["dunning_restricted"] is False


def _personal_plan(db, **row):
    """A legacy personal plan attached to the facility: bought by a rider who does not manage it, so its
    billing barn is the rider's own workspace (billing_workspace.billing_barn_for)."""
    from tests.test_dunning_engine import _Collection
    db.users.rows.append({"id": "rider-9", "role": "rider", "barn_id": "barn-dunning-1"})
    if not hasattr(db, "account_memberships"):
        db.account_memberships = _Collection([])
    db.subscriptions.rows.append(_sub_row(stripe_subscription_id="personal", owner_user_id="rider-9", **row))


def test_the_billing_barn_is_recorded_when_the_subscription_is_created(monkeypatch):
    """#960 re-review: recorded where checkout's rule already decides (subscription creation), not months
    later at the first dunning evaluation."""
    from routes.subscriptions_webhook_handlers import process_event

    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _event_db()
    obj = {"id": "sub_created", "object": "subscription", "status": "active", "customer": "cus_dunning_1",
           "items": {"data": [{}]}, "metadata": {"barn_id": "barn-dunning-1", "owner_user_id": "owner-1",
                                                 "plan_tier_code": "starter_barn"}}
    _process(db, process_event, ("evt_created", "customer.subscription.created", obj))
    row = next(r for r in db.subscriptions.rows if r["stripe_subscription_id"] == "sub_created")
    assert row["dunning_billing_barn_id"] == "barn-dunning-1" and row["dunning_billing_decided_at"]


def test_a_lost_decision_race_returns_the_recorded_value(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "")
    db = _held()
    row = db.subscriptions.rows[0]

    async def lost(db, subscription_id, billing):
        row.update(dunning_billing_barn_id="acct_owner_elsewhere", dunning_billing_decided_at="2026-11-03T00:00:00+00:00")
        return False

    monkeypatch.setattr(dunning, "record_billing_barn", lost)
    assert asyncio.run(dunning._bills_barn(db, {"stripe_subscription_id": "sub_dunning_1", "barn_id": "barn-dunning-1",
                                                "owner_user_id": "owner-1"})) is False


def test_the_own_plan_decision_is_recorded_and_survives_role_changes(monkeypatch):
    """#960 re-review: decided once, the first time dunning asks; a buyer later promoted (personal plan) or
    demoted (own plan) changes nothing, and a buyer with no user row counts as personal."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    _personal_plan(db, status="active")
    _at(db, 0, sub="personal")
    _at(db, 0)
    assert db.subscriptions.rows[1]["dunning_billing_barn_id"] != "barn-dunning-1"
    assert db.subscriptions.rows[0]["dunning_billing_barn_id"] == "barn-dunning-1"
    next(u for u in db.users.rows if u["id"] == "rider-9")["role"] = "barn_manager"  # promoted
    db.users.rows[0]["role"] = "rider"  # the owner demoted
    _at(db, 61, sub="personal")
    _at(db, 61)
    assert db.barns.rows[0]["dunning_restricted"] is True  # still the owner's plan's restriction
    _at(db, 62, "active")  # the owner's plan paid; the personal plan's debt does not count
    assert db.barns.rows[0]["dunning_restricted"] is False
    ghost = {"stripe_subscription_id": "sub_ghost", "barn_id": "barn-dunning-1", "owner_user_id": "nobody"}
    db.subscriptions.rows.append(dict(ghost))
    assert asyncio.run(dunning._bills_barn(db, ghost)) is False


def test_a_personal_plan_never_restricts_the_facility(monkeypatch):
    """#960 re-review 2: a legacy personal plan attached to the facility, past due, unpaid or cancelled
    owing, never keeps the facility restricted once the facility's own subscription recovers."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    for status in ("past_due", "unpaid", "canceled"):
        db = _held()
        _at(db, 0)
        _at(db, 61)
        _personal_plan(db, status="active")
        _at(db, 62, sub="personal")
        if status != "past_due":
            _at(db, 63, status, sub="personal")
        assert not db.subscriptions.rows[1].get("dunning_ended_owing"), status
        _at(db, 64, "active")  # the facility's own subscription is paid
        barn = db.barns.rows[0]
        assert (barn["dunning_restricted"], barn["dunning_stage"]) == (False, dunning.STAGE_NONE), status


def test_cancelling_does_not_stop_the_clock(monkeypatch):
    """#960 re-review 3: cancelled at day 50 (suspended, fee billed), the debt still reaches the day-60
    restriction on the tick, on the barn it held, re-subscribed or not."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    for resubscribed in (False, True):
        db = _held()
        _at(db, 0)
        _at(db, 50)
        _at(db, 51, "canceled")
        db.barns.rows[0].update(subscription_id=None, last_inactive_subscription_id="sub_dunning_1")
        if resubscribed:
            _resubscribe(db, 52)
        assert db.barns.rows[0]["dunning_restricted"] is False, resubscribed
        asyncio.run(dunning.sync_dunning_state(db, subscription_id="sub_dunning_1", status="canceled",
                                               now=START + timedelta(days=60)))  # as the tick runs it
        barn = db.barns.rows[0]
        assert (barn["dunning_restricted"], barn["dunning_stage"]) == (True, dunning.STAGE_RESTRICTED), resubscribed
        assert "dunning_restricted" in db.subscriptions.rows[0]["pending_emails"]


def test_a_settled_debt_does_not_restart_on_a_late_update(monkeypatch):
    """#960 re-review 8: settling clears the clock, and an update after the end is ignored."""
    from routes.subscriptions_webhook_handlers import process_event

    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _event_db()
    _invoice(db, "sub_dunning_1", "in_old")
    ended = {"id": "sub_dunning_1", "object": "subscription", "status": "canceled", "customer": "cus_dunning_1"}
    late = {**ended, "status": "past_due", "items": {"data": [{}]}}
    _process(db, process_event, ("evt_ended", "customer.subscription.deleted", ended))
    assert db.subscriptions.rows[0]["dunning_ended_owing"] is True
    _stripe().invoice_facts["in_old"]["status"] = "paid"
    assert asyncio.run(dunning.settle_if_paid(db, "sub_dunning_1"))
    assert db.subscriptions.rows[0]["dunning_started_at"] is None
    _process(db, process_event, ("evt_late", "customer.subscription.updated", late))
    assert db.subscriptions.rows[0]["status"] == "canceled"
    # One rule, one answer: the row's own write refuses the event (PR #1566), the same answer an update gets when
    # the plan ends while it is being applied (the next test).
    assert " · plan_already_ended · " in _answer(db, "evt_late")
    asyncio.run(dunning.run_dunning_tick(db))
    assert (db.subscriptions.rows[0]["dunning_stage"], db.barns.rows[0]["dunning_restricted"]) == (dunning.STAGE_NONE, False)


def test_an_update_that_read_the_row_before_it_ended_does_not_bring_the_plan_back(monkeypatch):
    """CodeRabbit, #960: events for one subscription are not serialized. An update that read the row while it was
    live, and writes after the delete was processed, must not replace "canceled": the rule is in the write too."""
    from routes import subscriptions_webhook_handlers as handlers

    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _event_db()
    _invoice(db, "sub_dunning_1", "in_old")
    ended = {"id": "sub_dunning_1", "object": "subscription", "status": "canceled", "customer": "cus_dunning_1"}
    before_the_end = dict(db.subscriptions.rows[0])               # what the overlapping update read
    _process(db, handlers.process_event, ("evt_ended", "customer.subscription.deleted", ended))
    assert db.subscriptions.rows[0]["status"] == "canceled"

    async def stale(_db, _subscription_id):
        return dict(before_the_end)
    monkeypatch.setattr(handlers, "_resolve_subscription_local", stale)
    late = {**ended, "status": "active", "items": {"data": [{}]}}
    _process(db, handlers.process_event, ("evt_overlap", "customer.subscription.updated", late))
    assert db.subscriptions.rows[0]["status"] == "canceled"
    assert db.subscriptions.rows[0]["dunning_ended_owing"] is True
    assert " · plan_already_ended · " in _answer(db, "evt_overlap")


def _ended_owing_through_the_webhook(monkeypatch):
    from routes import subscriptions_webhook_handlers as handlers

    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _event_db()
    _invoice(db, "sub_dunning_1", "in_old")
    ended = {"id": "sub_dunning_1", "object": "subscription", "status": "canceled", "customer": "cus_dunning_1",
             "metadata": {"barn_id": "barn-dunning-1", "owner_user_id": "owner-1", "plan_tier_code": "starter_barn"}}
    _process(db, handlers.process_event, ("evt_ended", "customer.subscription.deleted", ended))
    row = db.subscriptions.rows[0]
    assert row["status"] == "canceled" and row["dunning_ended_owing"] is True
    return handlers, db, row, {**ended, "status": "active", "items": {"data": [{}]}}


def _dunning_of(row):
    return {key: value for key, value in row.items() if key.startswith("dunning_")}


def test_a_created_event_arriving_after_the_plan_ended_leaves_it_ended(monkeypatch):
    """#960 finding 1 (CodeRabbit; lead, 13 Nov 2026). Stripe does not order events. A ``created`` carrying the old
    ``active`` status, handled after the delete, rewrote the ended row as active, pointed the barn at it again and
    cleared the dunning of a debt that had ended owing. The write now carries the rule the update handler's has."""
    handlers, db, row, late = _ended_owing_through_the_webhook(monkeypatch)
    dunning_before, barn_before = _dunning_of(row), dict(db.barns.rows[0])
    _process(db, handlers.process_event, ("evt_late_created", "customer.subscription.created", late))
    assert len(db.subscriptions.rows) == 1 and row["status"] == "canceled"
    assert _dunning_of(row) == dunning_before and db.barns.rows[0] == barn_before
    # An ended snapshot is not refused: the same event with an ended status still lands.
    _process(db, handlers.process_event,
             ("evt_expired", "customer.subscription.created", {**late, "status": "incomplete_expired"}))
    assert row["status"] == "incomplete_expired"


def test_a_created_event_that_found_no_row_does_not_replace_one_stored_and_ended_since(monkeypatch):
    """The handler read no row, and by its write the plan had been stored and had ended. The write is an upsert whose
    filter refuses an ended row, so MongoDB tries to insert, and the unique index on ``stripe_subscription_id``
    (core/lifespan.py) turns that away. The in-memory database has no index, so this test raises as the index does."""
    handlers, db, row, late = _ended_owing_through_the_webhook(monkeypatch)
    dunning_before, barn_before, real = _dunning_of(row), dict(db.barns.rows[0]), db.subscriptions.update_one

    async def read_before_it_was_stored(_db, _subscription_id):
        return None

    async def as_the_unique_index_does(query, update, upsert=False):
        held = [r for r in db.subscriptions.rows if r.get("stripe_subscription_id") == query.get("stripe_subscription_id")]
        refused = (query.get("status") or {}).get("$nin", []) if isinstance(query.get("status"), dict) else []
        if upsert and held and all(r.get("status") in refused for r in held):
            raise DuplicateKeyError("E11000 duplicate key error: stripe_subscription_id")
        return await real(query, update, upsert=upsert)
    monkeypatch.setattr(handlers, "_resolve_subscription_local", read_before_it_was_stored)
    monkeypatch.setattr(db.subscriptions, "update_one", as_the_unique_index_does)
    _process(db, handlers.process_event, ("evt_overlap", "customer.subscription.created", late))
    assert len(db.subscriptions.rows) == 1 and row["status"] == "canceled"
    assert _dunning_of(row) == dunning_before and db.barns.rows[0] == barn_before


def test_a_created_event_that_loses_the_insert_to_another_first_delivery_still_lands(monkeypatch):
    """Independent review, 13 Nov 2026. A plan's "created" and "updated" often arrive together and both find no
    row. The one that loses the insert is turned away by the unique index, and that must not be read as "the plan
    has ended": the row is live, so the event is applied to it as an update."""
    from routes import subscriptions_webhook_handlers as handlers

    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _event_db()
    db.subscriptions.rows.clear()
    db.barns.rows[0].update(subscription_id=None, dunning_stage=dunning.STAGE_NONE, dunning_restricted=False)
    real, raced = db.subscriptions.update_one, []

    async def the_other_delivery_inserts_first(query, update, upsert=False):
        if upsert and not raced:
            raced.append(True)
            db.subscriptions.rows.append(_sub_row(id="sub_new_plan", stripe_subscription_id="sub_new_plan",
                                                  status="incomplete", plan_tier_code="starter_barn", pending_emails=[]))
            raise DuplicateKeyError("E11000 duplicate key error: stripe_subscription_id")
        return await real(query, update, upsert=upsert)
    monkeypatch.setattr(db.subscriptions, "update_one", the_other_delivery_inserts_first)
    created = {"id": "sub_new_plan", "object": "subscription", "status": "active", "customer": "cus_dunning_1",
               "items": {"data": [{}]},
               "metadata": {"barn_id": "barn-dunning-1", "owner_user_id": "owner-1", "plan_tier_code": "starter_barn"}}
    _process(db, handlers.process_event, ("evt_created", "customer.subscription.created", created))
    assert raced and [r["status"] for r in db.subscriptions.rows] == ["active"]
    assert db.barns.rows[0]["subscription_id"] == "sub_new_plan"          # the handler went on: the barn points at it


def _two_plans_due_together(monkeypatch):
    """One barn, two plans of its own. The first is a day from the day-60 restriction; the second has just gone
    past due."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    _at(db, 0)
    _at(db, 59)
    assert db.barns.rows[0]["dunning_stage"] == dunning.STAGE_SUSPENDED and not db.barns.rows[0]["dunning_restricted"]
    db.subscriptions.rows.append(_sub_row(stripe_subscription_id="sub_second", status="past_due"))
    _invoice(db, "sub_second", "in_second_1")
    return db


def _sync_plan(db, subscription_id, day=61):
    return dunning.sync_dunning_state(db, subscription_id=subscription_id, status="past_due",
                                      now=START + timedelta(days=day))


def test_two_plans_of_one_barn_writing_together_never_lower_its_stage(monkeypatch):
    """#960 finding 7 (CodeRabbit; lead, 13 Nov 2026). The second plan's sync read the barn, the first plan's sync
    then restricted it, and the second's write, made from what it had read, put the barn back to suspended and
    unrestricted. Both rows already held their final stages, so no later tick repaired it. The barn's write is now
    a compare-and-set on the mirrors it read, reloaded and merged again when another writer got there first."""
    db = _two_plans_due_together(monkeypatch)
    real, overlapped = db.barns.update_one, []

    async def the_first_plan_lands_in_between(query, update, **kwargs):
        if not overlapped and "dunning_stage" in (update.get("$set") or {}):
            overlapped.append(True)
            await _sync_plan(db, "sub_dunning_1")                    # day 61: restricted
            assert db.barns.rows[0]["dunning_restricted"] is True
        return await real(query, update, **kwargs)
    db.barns.update_one = the_first_plan_lands_in_between
    asyncio.run(_sync_plan(db, "sub_second"))                        # day 61: its first day past due, a warning
    barn = db.barns.rows[0]
    assert overlapped and (barn["dunning_stage"], barn["dunning_restricted"]) == (dunning.STAGE_RESTRICTED, True)
    # In the other order too, and a second pass changes nothing.
    db.barns.update_one = real
    asyncio.run(_sync_plan(db, "sub_second", 62))
    asyncio.run(_sync_plan(db, "sub_dunning_1", 62))
    assert (barn["dunning_stage"], barn["dunning_restricted"]) == (dunning.STAGE_RESTRICTED, True)


def test_a_barn_stage_that_cannot_be_written_is_an_error_not_silence(monkeypatch, caplog):
    """Lead, 13 Nov 2026: bounded attempts, and when they run out it is logged with the barn and both stages.
    Both rows hold their final stages by then, so nothing would ever repair it unseen."""
    import logging

    db = _two_plans_due_together(monkeypatch)
    real, writes = db.barns.update_one, []

    async def someone_else_always_gets_there_first(query, update, **kwargs):
        if "dunning_stage" in (update.get("$set") or {}):
            writes.append(dict(query))
            db.barns.rows[0]["dunning_read_only"] = len(writes)   # the barn is never as it was read
        return await real(query, update, **kwargs)
    db.barns.update_one = someone_else_always_gets_there_first
    with caplog.at_level(logging.ERROR, logger=dunning.logger.name):
        result = asyncio.run(_sync_plan(db, "sub_second"))
    assert len(writes) == dunning.BARN_STAMP_ATTEMPTS == 5
    assert result["new_stage"] == dunning.STAGE_WARNING          # the plan's own stage is recorded regardless
    errors = [record.getMessage() for record in caplog.records if record.levelno == logging.ERROR]
    assert len(errors) == 1 and "barn-dunning-1" in errors[0] and dunning.STAGE_WARNING in errors[0]


def _paid_up_but_the_lift_fails(monkeypatch, times):
    """A barn restricted by an old debt has re-subscribed and paid the fee; the last payment arrives and the barn's
    lift raises ``times`` times before it works."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    fee = _restricted_with_fee(db)
    _at(db, 62, "canceled")
    _resubscribe(db)
    _paid(db, "sub_new", fee)
    assert db.barns.rows[0]["dunning_restricted"] is True
    real, failures = dunning._relift_barn, []

    async def lift(*args, **kwargs):
        if len(failures) < times:
            failures.append(True)
            raise ConnectionError("the store did not answer")
        return await real(*args, **kwargs)
    monkeypatch.setattr(dunning, "_relift_barn", lift)
    return db, failures


@pytest.mark.parametrize("retried_by", ["the webhook's retry", "the tick"])
def test_a_barn_that_has_paid_is_lifted_even_when_the_lift_failed_the_first_time(monkeypatch, retried_by):
    """#960 finding 4 (CodeRabbit; lead, 13 Nov 2026). The settle committed and the lift after it raised. The
    subscription was no longer ended-owing, so the retry found nothing to settle and no tick selected it: a barn
    that had paid stayed restricted for good. The settle now leaves a mark that the lift is owed."""
    db, failures = _paid_up_but_the_lift_fails(monkeypatch, times=1)
    with pytest.raises(ConnectionError):
        _paid(db, "sub_dunning_1")
    old = db.subscriptions.rows[0]
    assert old["dunning_ended_owing"] is False and old["dunning_lift_pending"] is True      # settled, lift owed
    assert db.barns.rows[0]["dunning_restricted"] is True
    if retried_by == "the tick":
        asyncio.run(dunning.run_dunning_tick(db))
    else:
        assert asyncio.run(dunning.settle_if_paid(db, "sub_dunning_1")) is False        # nothing new to settle
    barn = db.barns.rows[0]
    assert (barn["dunning_restricted"], barn["dunning_stage"]) == (False, dunning.STAGE_NONE)
    assert old["dunning_lift_pending"] is False and not old.get("dunning_lift_failed_at")
    # Done once: a later tick lifts nothing again.
    asyncio.run(dunning.run_dunning_tick(db))
    assert len(failures) == 1 and old["dunning_lift_pending"] is False


def test_a_lift_that_works_first_time_leaves_no_mark(monkeypatch):
    db, _ = _paid_up_but_the_lift_fails(monkeypatch, times=0)
    _paid(db, "sub_dunning_1")
    old = db.subscriptions.rows[0]
    assert db.barns.rows[0]["dunning_restricted"] is False and old["dunning_lift_pending"] is False


def test_a_lift_that_keeps_failing_is_an_error_each_time_and_reaches_support_after_the_second(monkeypatch, caplog):
    """Lead, 13 Nov 2026: a barn that has paid and is still restricted is the one case someone must be told about."""
    import logging

    db, failures = _paid_up_but_the_lift_fails(monkeypatch, times=3)
    with caplog.at_level(logging.ERROR, logger=dunning.logger.name):
        with pytest.raises(ConnectionError):
            _paid(db, "sub_dunning_1")                               # the lift inside the settle
        old = db.subscriptions.rows[0]
        assert old["dunning_lift_failures"] == 1 and not old.get("dunning_lift_failed_at")
        asyncio.run(dunning.run_dunning_tick(db))                    # the second failure: support is told
        assert old["dunning_lift_failures"] == 2 and old["dunning_lift_failed_at"]
        first_told = old["dunning_lift_failed_at"]
        asyncio.run(dunning.run_dunning_tick(db))                    # a third: still an error, the stamp is kept
        assert old["dunning_lift_failures"] == 3 and old["dunning_lift_failed_at"] == first_told
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR and "lift" in r.getMessage()]
    assert len(errors) == 3 and all("sub_dunning_1" in e and "barn-dunning-1" in e for e in errors)
    assert db.barns.rows[0]["dunning_restricted"] is True
    asyncio.run(dunning.run_dunning_tick(db))                        # the store answers
    assert db.barns.rows[0]["dunning_restricted"] is False
    assert old["dunning_lift_pending"] is False and old["dunning_lift_failed_at"] is None


def test_the_lift_after_a_settle_that_landed_during_a_sync_is_owed_too(monkeypatch):
    """Lead, 13 Nov 2026. A sync wrote its stage onto the barn after a settle had already lifted it, saw the debt was
    settled, and lifted again. If that second lift raised, the settle's own mark was long cleared. The sync sets
    the mark before it lifts, so this one is re-run like any other."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    fee = _restricted_with_fee(db)
    _at(db, 62, "canceled")
    _resubscribe(db)
    _paid(db, "sub_new", fee)
    real_stamp, real_lift = dunning._stamp_barn, dunning._relift_barn
    state = {"settled": False, "lifts": 0, "failed": False}

    async def settle_lands_before_the_stamp(*args, **kwargs):
        if not state["settled"]:
            state["settled"] = True
            _stripe().invoice_facts[f"in_sub_dunning_1_1"]["status"] = "paid"
            assert await dunning.settle_if_paid(db, "sub_dunning_1") is True       # lifts, and clears its mark
            assert db.barns.rows[0]["dunning_restricted"] is False
            assert state["lifts"] == 1 and db.subscriptions.rows[0]["dunning_lift_pending"] is False
        return await real_stamp(*args, **kwargs)

    async def lift(*args, **kwargs):
        # The settle's own lift (the first) goes through; the lift the sync makes after its stamp (the second) is
        # the one that fails. (Phase C, 22 Nov 2026: this failed the first lift, so the test passed without ever
        # reaching the sync's own mark, and its mutant was caught only by another test.)
        state["lifts"] += 1
        if state["lifts"] == 2:
            state["failed"] = True
            raise ConnectionError("the store did not answer")
        return await real_lift(*args, **kwargs)
    monkeypatch.setattr(dunning, "_stamp_barn", settle_lands_before_the_stamp)
    monkeypatch.setattr(dunning, "_relift_barn", lift)
    db.subscriptions.rows[0]["dunning_read_only"] = True      # so this sync has something to write
    with pytest.raises(ConnectionError):
        asyncio.run(dunning.sync_dunning_state(db, subscription_id="sub_dunning_1", status="canceled",
                                               now=START + timedelta(days=63)))
    assert state["failed"] and db.barns.rows[0]["dunning_restricted"] is True
    assert db.subscriptions.rows[0]["dunning_lift_pending"] is True
    asyncio.run(dunning.run_dunning_tick(db))
    assert db.barns.rows[0]["dunning_restricted"] is False


# ---------------------------------------------------------------------------------------------------------------------
# The reinstatement fee: assessed by state, under a reservation (#960 findings 5 and 6; lead, 13 Nov 2026)
# ---------------------------------------------------------------------------------------------------------------------
FEE = dunning.REINSTATEMENT_FEE_CENTS


def _suspended_day_fee_call(monkeypatch, **fault):
    """A barn's plan reaches the suspended day while Stripe's invoice-item call has ``fault``."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    _at(db, 0)
    for name, value in fault.items():
        setattr(_stripe(), name, value)
    result = _at(db, 46)
    for name in fault:
        setattr(_stripe(), name, False)
    return db, db.subscriptions.rows[0], result


def test_a_fee_whose_stripe_call_failed_is_assessed_by_the_next_sync_and_only_once(monkeypatch, caplog):
    """#960 finding 5. The stage was saved as suspended and the fee call then raised. Every later sync saw the stage
    unchanged and returned before the fee: it was never billed, and the barn's stage and the day-30 email were lost
    with it. The fee is owed by state now, so the next sync assesses it; and the failure does not stop the sync."""
    with caplog.at_level("ERROR", logger="core.dunning"):
        db, row, result = _suspended_day_fee_call(monkeypatch, fail_create_item=True)
    assert result["new_stage"] == dunning.STAGE_SUSPENDED == row["dunning_stage"]
    assert not row.get("dunning_fee_cents") and row["dunning_fee_assessing"]["debt"] == row["dunning_started_at"]
    assert "could not be assessed" in caplog.text and "sub_dunning_1" in caplog.text
    assert db.barns.rows[0]["dunning_stage"] == dunning.STAGE_SUSPENDED     # the barn's stage is not lost with it
    # The email says a fee was added, so it waits for the fee: never told about one that was not charged.
    assert dunning.FEE_EMAIL not in row["pending_emails"]
    transition = row["dunning_last_transition_at"]
    assert _at(db, 47)["changed"] is False              # a day later: nothing about the stage changed
    assert (row["dunning_fee_cents"], row["dunning_fee_invoice_item_id"]) == (FEE, "ii_test_1")
    assert dunning.FEE_EMAIL in row["pending_emails"]               # ... and never charged one they were not told of
    assert row["dunning_fee_assessing"] is None and row["dunning_last_transition_at"] == transition
    _at(db, 48)
    assert _stripe().items_made == 1


@pytest.mark.parametrize("found_by", ["its metadata, after Stripe's idempotency window", "the idempotency key"])
def test_a_fee_item_made_in_stripe_whose_response_was_lost_is_recorded_not_made_twice(monkeypatch, found_by):
    """#960 finding 5, response lost: the item was created in Stripe and the call raised. The next sync records that
    item and makes no second. Both ways it can be found are needed: the key answers a retry inside Stripe's window
    even when the list cannot be trusted, the metadata any later one."""
    db, row, _result = _suspended_day_fee_call(monkeypatch, lose_create_response=True)
    assert _stripe().items_made == 1 and not row.get("dunning_fee_cents") and row["dunning_fee_assessing"]
    made = dict(_stripe().item_facts["ii_test_1"])
    assert made["metadata"] == {dunning.FEE_ITEM_FOR: "sub_dunning_1", dunning.FEE_ITEM_DEBT: row["dunning_started_at"]}
    if found_by == "the idempotency key":
        _stripe().item_facts.clear()                    # the list does not show it; Stripe still answers the key
    else:
        _stripe().keys.clear()
    _at(db, 47)
    assert (row["dunning_fee_cents"], row["dunning_fee_invoice_item_id"]) == (FEE, "ii_test_1")
    assert _stripe().items_made == 1 and row["dunning_fee_assessing"] is None


def test_the_fee_item_is_found_on_a_later_page_and_only_when_it_is_this_debts(monkeypatch):
    """The item is matched on the subscription AND the debt. Another debt's item, or another subscription's, is not
    this one's; and the match is looked for on every page of the customer's items."""
    _fake_stripe(monkeypatch)
    stripe, mine = _stripe(), {dunning.FEE_ITEM_FOR: "sub_a", dunning.FEE_ITEM_DEBT: "2026-01-01T00:00:00+00:00"}
    others = [{dunning.FEE_ITEM_FOR: "sub_a", dunning.FEE_ITEM_DEBT: "2025-06-01T00:00:00+00:00"},
              {dunning.FEE_ITEM_FOR: "sub_b", dunning.FEE_ITEM_DEBT: mine[dunning.FEE_ITEM_DEBT]}, {}]
    for number, metadata in enumerate(others):
        stripe.item_facts[f"ii_other_{number}"] = {"id": f"ii_other_{number}", "invoice": None, "customer": "cus_1",
                                                   "metadata": metadata}
    assert dunning._fee_item_for(stripe, "cus_1", "usd", mine) == "ii_test_1"      # none of those: one is made
    assert stripe.items_made == 1 and len(stripe.item_facts) == 4                   # ... and it sits on page two
    stripe.keys.clear()
    assert dunning._fee_item_for(stripe, "cus_1", "usd", mine) == "ii_test_1"      # found there, not made again
    assert stripe.items_made == 1
    stripe.item_facts["ii_test_1"]["invoice"] = "in_drawn"                          # already drawn onto an invoice
    assert dunning._fee_item_for(stripe, "cus_1", "usd", mine) == "ii_test_1" and stripe.items_made == 1


def test_a_debt_that_passes_the_suspended_day_unseen_is_still_charged_the_fee(monkeypatch):
    """By state, not by the transition: a debt first seen again at day 61 went from final notice straight to
    restricted and was never charged."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    _at(db, 0)
    _at(db, 31)
    assert _at(db, 61)["new_stage"] == dunning.STAGE_RESTRICTED
    row = db.subscriptions.rows[0]
    assert (row["dunning_fee_cents"], row["dunning_fee_invoice_item_id"]) == (FEE, "ii_test_1")
    # One email (lead, 13 Nov 2026): the restricted one, which names the fee and its amount. The fee's own email
    # says "your access isn't fully restricted yet", which would be false the moment it arrived.
    assert row["pending_emails"][-2:] == ["dunning_final_notice", "dunning_restricted"]
    assert dunning.FEE_EMAIL not in row["pending_emails"]
    from pathlib import Path
    templates = Path(dunning.__file__).resolve().parents[1] / "email_templates"
    for told_by in ("dunning_restricted.html", "dunning_read_only.html"):      # read-only replaces it with the switch on
        assert "${reinstatement_fee} reinstatement fee" in (templates / told_by).read_text(), told_by
    assert "restricted yet" in (templates / "dunning_suspended_fee.html").read_text()


@pytest.mark.parametrize("stage", [dunning.STAGE_SUSPENDED, dunning.STAGE_RESTRICTED])
@pytest.mark.parametrize("status", ["past_due", "canceled"])
def test_a_debt_already_past_the_suspended_day_when_this_code_first_runs_is_never_charged(monkeypatch, stage, status):
    """FORWARD-ONLY (lead, 13 Nov 2026). A debt that is at suspended or later with no fee and no reservation got
    there under the old rule. No number of ticks charges it: a deploy must never be the thing that bills someone
    $50 for something that happened before it. Its stage still advances, and that move is not a reason either."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    row = db.subscriptions.rows[0]
    row.update(status=status, dunning_stage=stage, dunning_started_at=START.isoformat(), pending_emails=[],
               **({"dunning_ended_owing": True} if status == "canceled" else {}))
    _invoice(db, "sub_dunning_1", "in_old")
    for day in (46, 47, 61, 62, 90):
        asyncio.run(dunning.sync_dunning_state(db, subscription_id="sub_dunning_1", status=status,
                                               now=START + timedelta(days=day)))
    for _ in range(3):
        asyncio.run(dunning.run_dunning_tick(db))
    assert row["dunning_stage"] == dunning.STAGE_RESTRICTED                  # it advanced, as before
    assert not row.get("dunning_fee_cents") and not row.get("dunning_fee_assessing")
    assert _stripe().items_made == 0 and dunning.FEE_EMAIL not in row["pending_emails"]


def test_a_fee_that_keeps_failing_is_an_error_each_time_and_reaches_support_after_the_second(monkeypatch, caplog):
    """Lead, 13 Nov 2026: a fee that can never be assessed holds its debt unsettled, and a debt held with only an
    hourly log line is a customer nobody is looking after. Support is told from the second failure."""
    import logging

    with caplog.at_level(logging.ERROR, logger=dunning.logger.name):
        db, row, _result = _suspended_day_fee_call(monkeypatch, fail_create_item=True)
        assert row["dunning_fee_assess_failures"] == 1 and not row.get("dunning_fee_assess_failed_at")
        _stripe().fail_create_item = True
        _at(db, 47)                                                 # the second failure: support is told
        assert row["dunning_fee_assess_failures"] == 2 and row["dunning_fee_assess_failed_at"]
        first_told = row["dunning_fee_assess_failed_at"]
        _at(db, 48)                                                 # a third: still an error, the stamp is kept
        assert row["dunning_fee_assess_failures"] == 3 and row["dunning_fee_assess_failed_at"] == first_told
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR and "could not be assessed" in r.getMessage()]
    assert len(errors) == 3 and all("sub_dunning_1" in e and "barn-dunning-1" in e for e in errors)
    assert not row.get("dunning_fee_cents") and dunning.FEE_EMAIL not in row["pending_emails"]
    _stripe().fail_create_item = False
    _at(db, 49)                                                     # Stripe answers
    assert row["dunning_fee_cents"] == FEE and dunning.FEE_EMAIL in row["pending_emails"]
    assert row["dunning_fee_assess_failures"] == 0 and row["dunning_fee_assess_failed_at"] is None


def test_a_plan_that_recovers_while_its_fee_was_failing_leaves_support_nothing_to_chase(monkeypatch):
    """Second independent review, 13 Nov 2026. The fee failed twice and support was told; then the customer paid and
    the plan went active. Recovery cleared the stage and left the failure stamp and the dead reservation on the
    row, and no tick selects a recovered plan: a paid-up plan stayed on support's list as critical for good."""
    db, row, _result = _suspended_day_fee_call(monkeypatch, fail_create_item=True)
    _stripe().fail_create_item = True
    _at(db, 47)
    assert row["dunning_fee_assess_failed_at"] and row["dunning_fee_assessing"]
    _at(db, 48, "active")                                           # paid: a day after the reservation was taken
    assert row["dunning_stage"] == dunning.STAGE_NONE
    assert row["dunning_fee_assess_failed_at"] is None and row["dunning_fee_assess_failures"] == 0
    assert row["dunning_fee_assessing"] is None and not row.get("dunning_fee_cents")


def test_a_plan_that_recovers_while_a_sync_is_inside_its_stripe_call_keeps_that_syncs_reservation(monkeypatch):
    """The other half: a reservation taken a moment ago belongs to a sync that is asking Stripe right now. Recovery
    leaves it, so that sync records the item it is about to hold; cleared, the item would be made and never recorded."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    _at(db, 0)
    row, real = db.subscriptions.rows[0], dunning._assess_reinstatement_fee

    async def the_plan_recovers_meanwhile(*args, **kwargs):
        row["status"] = "active"
        await dunning.sync_dunning_state(db, subscription_id="sub_dunning_1", status="active",
                                         now=START + timedelta(days=46, seconds=5))
        assert row["dunning_stage"] == dunning.STAGE_NONE and row["dunning_fee_assessing"]     # recovered; reservation kept
        return await real(*args, **kwargs)
    monkeypatch.setattr(dunning, "_assess_reinstatement_fee", the_plan_recovers_meanwhile)
    asyncio.run(dunning.sync_dunning_state(db, subscription_id="sub_dunning_1", status="past_due",
                                           now=START + timedelta(days=46)))
    assert (row["dunning_fee_cents"], row["dunning_fee_invoice_item_id"]) == (FEE, "ii_test_1")
    assert row["dunning_fee_assessing"] is None and dunning.FEE_EMAIL in row["pending_emails"]


@pytest.mark.parametrize("days, stage", [(46, "suspended"), (61, "restricted")])
def test_a_plan_that_recovers_while_its_fee_is_being_assessed_does_not_leave_the_barn_restricted(monkeypatch, days, stage):
    """CodeRabbit, 14 Nov 2026. The same order of events, seen from the barn: recovery sets the subscription's stage
    to none and lifts the barn; the sync it overtook then finished its Stripe call and stamped its stale stage on
    the barn. A paid barn under restriction, with a subscription at stage none that no tick selects again."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    _at(db, 0)
    row, barn, real = db.subscriptions.rows[0], db.barns.rows[0], dunning._assess_reinstatement_fee

    async def the_plan_recovers_meanwhile(*args, **kwargs):
        row["status"] = "active"
        await dunning.sync_dunning_state(db, subscription_id="sub_dunning_1", status="active",
                                         now=START + timedelta(days=days, seconds=5))
        assert barn["dunning_stage"] == dunning.STAGE_NONE and not barn.get("dunning_restricted")   # recovery's lift
        return await real(*args, **kwargs)
    monkeypatch.setattr(dunning, "_assess_reinstatement_fee", the_plan_recovers_meanwhile)
    asyncio.run(dunning.sync_dunning_state(db, subscription_id="sub_dunning_1", status="past_due",
                                           now=START + timedelta(days=days)))
    assert row["dunning_stage"] == dunning.STAGE_NONE
    assert (barn["dunning_stage"], bool(barn.get("dunning_restricted")), bool(barn.get("dunning_read_only"))) == (
        dunning.STAGE_NONE, False, False), stage
    # And the overtaken stage's own email is not sent to someone who has paid.
    assert f"dunning_{stage}" not in [key for key in row.get("pending_emails") or [] if key != dunning.FEE_EMAIL]


def test_a_plan_that_recovers_and_falls_behind_again_while_its_fee_is_assessed_keeps_the_new_debts_stage(monkeypatch):
    """Phase C, 22 Nov 2026. The mutant that removes the "this sync was overtaken" check survived: when the plan
    only recovers meanwhile, the check after the stamp lifts the barn again and the end state is the same. This is
    the state that check alone prevents. While the old debt's fee is being assessed (day 46, suspended), the plan
    is paid and then falls behind again: a new debt, at warning, stamped on the barn. The overtaken sync must not
    then put the old debt's stage back on the barn, where no later sync of an unchanged stage would correct it,
    nor queue the old stage's email."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    _at(db, 0)
    row, barn, real = db.subscriptions.rows[0], db.barns.rows[0], dunning._assess_reinstatement_fee

    async def the_plan_recovers_and_owes_again_meanwhile(*args, **kwargs):
        row["status"] = "active"
        await dunning.sync_dunning_state(db, subscription_id="sub_dunning_1", status="active",
                                         now=START + timedelta(days=46, seconds=5))
        row["status"] = "past_due"
        await dunning.sync_dunning_state(db, subscription_id="sub_dunning_1", status="past_due",
                                         now=START + timedelta(days=46, seconds=10))
        assert (row["dunning_stage"], barn["dunning_stage"]) == (dunning.STAGE_WARNING, dunning.STAGE_WARNING)
        return await real(*args, **kwargs)
    monkeypatch.setattr(dunning, "_assess_reinstatement_fee", the_plan_recovers_and_owes_again_meanwhile)
    asyncio.run(dunning.sync_dunning_state(db, subscription_id="sub_dunning_1", status="past_due",
                                           now=START + timedelta(days=46)))
    assert row["dunning_stage"] == dunning.STAGE_WARNING
    assert (barn["dunning_stage"], bool(barn.get("dunning_restricted"))) == (dunning.STAGE_WARNING, False)
    assert "dunning_suspended" not in " ".join(key for key in row.get("pending_emails") or [] if key != dunning.FEE_EMAIL)


def test_a_plan_that_recovers_between_the_check_and_the_barns_stamp_is_lifted_again(monkeypatch):
    """The same case a moment later: recovery lands after the sync has checked the stage and before it stamps the
    barn. The stamp overwrites recovery's lift, so the lift is made again."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    _at(db, 0)
    row, barn, real = db.subscriptions.rows[0], db.barns.rows[0], dunning._stamp_barn

    async def the_plan_recovers_just_before_the_stamp(*args, **kwargs):
        row["status"] = "active"
        await dunning.sync_dunning_state(db, subscription_id="sub_dunning_1", status="active",
                                         now=START + timedelta(days=46, seconds=5))
        return await real(*args, **kwargs)
    monkeypatch.setattr(dunning, "_stamp_barn", the_plan_recovers_just_before_the_stamp)
    asyncio.run(dunning.sync_dunning_state(db, subscription_id="sub_dunning_1", status="past_due",
                                           now=START + timedelta(days=46)))
    assert (row["dunning_stage"], barn["dunning_stage"], bool(barn.get("dunning_restricted"))) == (
        dunning.STAGE_NONE, dunning.STAGE_NONE, False)


def test_an_invoice_that_paid_one_debts_fee_never_marks_a_later_debts_fee_paid(monkeypatch):
    """CodeRabbit, 14 Nov 2026. Each debt has its own fee item. invoice.paid finds the subscription through the
    first debt's item; a sync then reserves the second debt's fee, which resets the fee fields; the handler's write
    then marked that second, unpaid fee as paid, by subscription id alone."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    row = db.subscriptions.rows[0]
    row.update(dunning_fee_cents=FEE, dunning_fee_invoice_item_id="ii_first_debt")
    real_find = db.subscriptions.find

    def a_later_debts_fee_is_recorded_after_the_read(query, *args, **kwargs):
        cursor = real_find(query, *args, **kwargs)
        real_to_list = cursor.to_list

        async def to_list(*a, **k):
            found = await real_to_list(*a, **k)
            if "dunning_fee_invoice_item_id" in query:
                row.update(dunning_fee_invoice_item_id="ii_second_debt", dunning_fee_paid_at=None)
            return found
        cursor.to_list = to_list
        return cursor
    monkeypatch.setattr(db.subscriptions, "find", a_later_debts_fee_is_recorded_after_the_read)
    asyncio.run(dunning.record_invoice_paid(db, {"id": "in_paid", "lines": {"data": [
        {"parent": {"invoice_item_details": {"invoice_item": "ii_first_debt"}}, "invoice_item": "ii_first_debt"}]}},
        subscription_id="sub_new"))
    assert row["dunning_fee_invoice_item_id"] == "ii_second_debt" and not row.get("dunning_fee_paid_at")
    # Unraced, the same invoice does mark the fee whose item it carried.
    monkeypatch.setattr(db.subscriptions, "find", real_find)
    row.update(dunning_fee_invoice_item_id="ii_first_debt")
    asyncio.run(dunning.record_invoice_paid(db, {"id": "in_paid", "lines": {"data": [
        {"parent": {"invoice_item_details": {"invoice_item": "ii_first_debt"}}, "invoice_item": "ii_first_debt"}]}},
        subscription_id="sub_new"))
    assert row.get("dunning_fee_paid_at")


def test_recovery_finds_a_paid_session_on_a_later_page_of_the_customers_sessions(monkeypatch):
    """CodeRabbit, 14 Nov 2026. ``limit`` bounds one page. The claim's session, completed and paid, sat beyond the
    first page of the customer's sessions: read as "no session", its fee was restored and would be billed again."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    claim = _claim(db)
    _session("cs_newer_1")
    _session("cs_newer_2")
    _session("cs_orphan", "complete", "paid", claim=claim["token"])
    sessions = _stripe().v1.checkout.sessions
    newest_first = [dict(_stripe().session_facts[sid]) for sid in ("cs_newer_1", "cs_newer_2", "cs_orphan")]
    monkeypatch.setattr(sessions, "list", lambda params=None, **_: _ItemListing(newest_first))   # two to a page
    _abandon(db)
    made = _stripe().items_made
    assert _claim(db) is None and _marker(db) == "cs_orphan" and _stripe().items_made == made


def test_a_fee_support_marks_paid_while_it_is_being_assessed_is_not_left_on_the_customer(monkeypatch, caplog):
    """Second independent review, 13 Nov 2026. Support waives the fee (marks it paid) in the moment a sync is asking
    Stripe for its item. The record write does not land over the waiver, and the item this sync just obtained is
    deleted: left pending, it would be billed on the customer's next invoice, for a fee support had waived."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    _at(db, 0)
    row, real = db.subscriptions.rows[0], dunning._assess_reinstatement_fee

    async def support_marks_the_fee_paid_meanwhile(*args, **kwargs):
        item = await real(*args, **kwargs)
        row["dunning_fee_paid_at"] = START.isoformat()
        return item
    monkeypatch.setattr(dunning, "_assess_reinstatement_fee", support_marks_the_fee_paid_meanwhile)
    with caplog.at_level("WARNING", logger="core.dunning"):
        _at(db, 46)
    assert not row.get("dunning_fee_cents") and not row.get("dunning_fee_invoice_item_id")
    assert _stripe().items_made == 1 and _stripe().item_facts == {}                 # made, then deleted
    assert dunning.FEE_EMAIL not in row["pending_emails"] and "was deleted in Stripe" in caplog.text


def test_support_is_shown_a_fee_that_cannot_be_assessed_until_it_is_or_is_marked_paid(client, isolated_app_database):
    """The alert, through the admin route: listed while the fee is unassessed after two failures, with its own key
    (not the lift's), and gone as soon as the fee is recorded or support marks it paid, which is the way out."""
    from core.auth import hash_pwd
    from privileged_session_support import establish_privileged_session

    db = isolated_app_database
    admin_id = "plat_fee_alert"
    db.users.insert_one({"id": admin_id, "email": f"{admin_id}@example.com", "full_name": "Platform", "role": "admin",
                         "platform_role": "billing_admin", "barn_id": None, "password_hash": hash_pwd("securepass1"),
                         "email_verified": True})
    token = establish_privileged_session(db, admin_id)

    def listed():
        alerts = client.get("/api/admin/portal/alerts", headers={"Authorization": f"Bearer {token}"}).json()
        items = alerts.get("items", alerts) if isinstance(alerts, dict) else alerts
        return [a for a in items if a["key"] == "reinstatement_fee_not_assessed"]
    stuck = {"id": "sub_fee_stuck", "stripe_subscription_id": "sub_fee_stuck", "barn_id": "barn-fee-stuck",
             "status": "past_due", "dunning_stage": dunning.STAGE_SUSPENDED, "dunning_started_at": START.isoformat(),
             "dunning_fee_assessing": {"token": "t", "at": START.isoformat(), "debt": START.isoformat()}}
    db.subscriptions.insert_one({**stuck, "dunning_fee_assess_failures": 1})
    assert listed() == []                                           # one failure: not yet
    db.subscriptions.update_one({"id": "sub_fee_stuck"}, {"$set": {
        "dunning_fee_assess_failures": 2, "dunning_fee_assess_failed_at": "2026-01-02T00:00:00+00:00"}})
    [alert] = listed()
    assert (alert["severity"], alert["facility_id"], alert["count"]) == ("critical", "barn-fee-stuck", 2)
    db.subscriptions.update_one({"id": "sub_fee_stuck"}, {"$set": {"dunning_fee_paid_at": "2026-01-03T00:00:00+00:00"}})
    assert listed() == []                                           # support marked the fee paid: the way out
    db.subscriptions.update_one({"id": "sub_fee_stuck"}, {"$set": {"dunning_fee_paid_at": None, "dunning_fee_cents": FEE}})
    assert listed() == []                                           # or it was assessed after all
    db.subscriptions.update_one({"id": "sub_fee_stuck"}, {"$set": {"dunning_fee_cents": None}})
    assert len(listed()) == 1
    db.subscriptions.update_one({"id": "sub_fee_stuck"}, {"$set": {"dunning_stage": dunning.STAGE_NONE}})
    assert listed() == []                                           # or the debt is over: nothing is left to chase


@pytest.mark.parametrize("each_debt", [True, False], ids=["each debt owes its own fee", "one fee in a subscription's life"])
def test_a_second_debt_on_the_same_subscription_is_charged_only_while_each_debt_owes_its_own_fee(monkeypatch, each_debt):
    """FOUNDER ITEM 21w (open, 13 Nov 2026). A plan recovers and, later, goes past due again. Before this, nothing
    cleared the fee fields at recovery, so that second debt was never charged: one fee per subscription for life,
    which nobody decided. The fee's fields now carry their debt, and ``FEE_FOR_EACH_DEBT`` is the whole choice."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    monkeypatch.setattr(dunning, "FEE_FOR_EACH_DEBT", each_debt)
    _fake_stripe(monkeypatch)
    db = _held()
    _at(db, 0)
    _at(db, 46)
    row = db.subscriptions.rows[0]
    first = row["dunning_started_at"]
    assert (row["dunning_fee_invoice_item_id"], row[dunning.FEE_DEBT_FIELD]) == ("ii_test_1", first)
    _at(db, 50, "active")                                           # the first debt is over
    assert row["dunning_stage"] == dunning.STAGE_NONE and row["dunning_fee_cents"] == FEE     # its fee stays on the row
    row["pending_emails"] = []
    _at(db, 100)                                                    # past due again: a second debt
    second = row["dunning_started_at"]
    assert second != first
    _at(db, 146)                                                    # its own suspended day
    assert row["dunning_stage"] == dunning.STAGE_SUSPENDED
    if each_debt:
        assert (row["dunning_fee_invoice_item_id"], row[dunning.FEE_DEBT_FIELD]) == ("ii_test_2", second)
        assert _stripe().items_made == 2 and dunning.FEE_EMAIL in row["pending_emails"]
        assert _stripe().item_facts["ii_test_2"]["metadata"][dunning.FEE_ITEM_DEBT] == second     # not the first's item
    else:
        assert (row["dunning_fee_invoice_item_id"], row[dunning.FEE_DEBT_FIELD]) == ("ii_test_1", first)
        assert _stripe().items_made == 1 and dunning.FEE_EMAIL not in row["pending_emails"]
        assert not row.get("dunning_fee_assessing")


def test_each_debt_owes_its_own_fee_until_the_founder_rules_otherwise():
    """FOUNDER ITEM 21w is open. The rule in force is the lead's recommendation, and it is one constant: a change to
    "one fee in a subscription's life" is this line and nothing else (the test above runs both ways)."""
    assert dunning.FEE_FOR_EACH_DEBT is True


@pytest.mark.parametrize("no_item_because", ["the plan has no Stripe customer", "a live key without the dunning flag"])
def test_a_fee_recorded_with_no_stripe_item_sends_no_fee_email(monkeypatch, no_item_because):
    """Lead, 13 Nov 2026. The fee's email says "has been added to your next invoice", and that must be true when it
    is sent. In these two cases the fee is recorded on the row only (so support can see it) and nothing is billed,
    so nothing is said. The final notice before it and the restricted email after it still go."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    row = db.subscriptions.rows[0]
    if no_item_because == "the plan has no Stripe customer":
        row["stripe_customer_id"] = None
    else:
        monkeypatch.setenv("STRIPE_API_KEY", "sk_live_no_dunning_flag")
        monkeypatch.delenv("STRIPE_LIVE_DUNNING_ENABLED", raising=False)
    _at(db, 0)
    _at(db, 31)
    _at(db, 46)
    assert row["dunning_stage"] == dunning.STAGE_SUSPENDED and row["dunning_fee_cents"] == FEE
    assert not row.get("dunning_fee_invoice_item_id") and _stripe().items_made == 0
    assert dunning.FEE_EMAIL not in row["pending_emails"] and row["pending_emails"][-1] == "dunning_final_notice"
    _at(db, 61)
    assert row["pending_emails"][-1] == "dunning_restricted"


def test_only_this_debts_own_fee_item_is_ever_deleted(monkeypatch, caplog):
    """Lead, 13 Nov 2026: deleting an item in Stripe is the one write here that removes something. It deletes only an
    item that carries this debt's own metadata, never another pending item on that customer, whatever id it is
    handed."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    _at(db, 0)
    row, real = db.subscriptions.rows[0], dunning._assess_reinstatement_fee
    debt = row["dunning_started_at"]
    others = {"ii_another_debts": {dunning.FEE_ITEM_FOR: "sub_dunning_1", dunning.FEE_ITEM_DEBT: "2025-05-01T00:00:00+00:00"},
              "ii_another_plans": {dunning.FEE_ITEM_FOR: "sub_other", dunning.FEE_ITEM_DEBT: debt},
              "ii_unrelated": {}}
    for item_id, metadata in others.items():
        _stripe().item_facts[item_id] = {"id": item_id, "invoice": None, "customer": "cus_dunning_1", "metadata": metadata}

    async def support_marks_the_fee_paid_meanwhile(*args, **kwargs):
        item = await real(*args, **kwargs)
        row["dunning_fee_paid_at"] = START.isoformat()
        return item
    monkeypatch.setattr(dunning, "_assess_reinstatement_fee", support_marks_the_fee_paid_meanwhile)
    _at(db, 46)
    assert set(_stripe().item_facts) == set(others)                 # this debt's item went; the other three stayed
    # Handed an id that is not this debt's item, it deletes nothing and says so.
    with caplog.at_level("ERROR", logger="core.dunning"):
        for item_id in others:
            asyncio.run(dunning._drop_unrecorded_fee_item(db, dict(row), item_id, debt))
    assert set(_stripe().item_facts) == set(others)
    assert caplog.text.count("it is NOT deleted") == len(others)


def _ended_owing_before_the_fee(monkeypatch, **sub):
    """A plan that ended still owing before its suspended day, with a re-subscribed barn. ``during`` runs inside
    the fee assessment of the tick that reaches that day: the invoice is paid at that moment."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    db.subscriptions.rows[0].update(sub)
    _at(db, 0)
    _at(db, 40, "canceled")
    old = db.subscriptions.rows[0]
    assert old["dunning_ended_owing"] is True and not old.get("dunning_fee_cents")
    real, seen = dunning._assess_reinstatement_fee, {}

    async def the_invoice_is_paid_meanwhile(*args, **kwargs):
        _stripe().invoice_facts["in_sub_dunning_1_1"]["status"] = "paid"
        db.subscription_invoices.rows[0]["status"] = "paid"
        seen["settled during the assessment"] = await dunning.settle_if_paid(db, "sub_dunning_1")
        return await real(*args, **kwargs)
    monkeypatch.setattr(dunning, "_assess_reinstatement_fee", the_invoice_is_paid_meanwhile)
    asyncio.run(dunning.sync_dunning_state(db, subscription_id="sub_dunning_1", status="canceled",
                                           now=START + timedelta(days=46)))
    monkeypatch.setattr(dunning, "_assess_reinstatement_fee", real)
    return db, old, seen


def test_a_payment_landing_while_the_fee_is_assessed_leaves_the_fee_owed_and_paying_it_lifts_with_no_tick(monkeypatch):
    """#960 finding 6. The settle read the row with no fee on it and committed between the stage write and the fee
    write: a $50 item was then recorded on a settled subscription and rode the customer's next invoice. The policy
    (lead): the stage was reached first, the fee is assessed, and the debt is not settled until the fee is paid."""
    db, old, seen = _ended_owing_before_the_fee(monkeypatch)
    assert seen == {"settled during the assessment": False}
    fee = old["dunning_fee_invoice_item_id"]                 # owing the fee only
    assert fee and old["dunning_fee_cents"] == FEE and old["dunning_fee_assessing"] is None
    assert old["dunning_ended_owing"] is True and old["dunning_stage"] == dunning.STAGE_SUSPENDED
    assert db.barns.rows[0]["dunning_stage"] == dunning.STAGE_SUSPENDED
    _resubscribe(db, 47)
    assert db.barns.rows[0]["dunning_stage"] == dunning.STAGE_SUSPENDED          # a new plan alone settles nothing
    _paid(db, "sub_new", fee)                                 # the fee is paid: no tick runs in this test
    assert old["dunning_ended_owing"] is False and old["dunning_stage"] == dunning.STAGE_NONE
    barn = db.barns.rows[0]
    assert (barn["dunning_stage"], barn["dunning_restricted"]) == (dunning.STAGE_NONE, False)


def test_a_settle_held_back_by_the_assessment_is_finished_by_the_same_sync_when_no_fee_is_billed(monkeypatch):
    """The reservation holds a settle back; the sync that clears it judges the debt again itself. Here no item is
    billed (the plan has no Stripe customer), so nothing is owed once the invoice is paid, and nothing else would
    come back for it before the next tick."""
    db, old, seen = _ended_owing_before_the_fee(monkeypatch, stripe_customer_id=None)
    assert seen == {"settled during the assessment": False}
    assert old["dunning_fee_cents"] == FEE and not old.get("dunning_fee_invoice_item_id")
    assert old["dunning_ended_owing"] is False and old["dunning_stage"] == dunning.STAGE_NONE
    assert db.barns.rows[0]["dunning_stage"] == dunning.STAGE_NONE and _stripe().items_made == 0


def test_a_reservation_is_another_syncs_until_it_is_stale_and_is_then_taken_over(monkeypatch):
    """A sync reserved the fee and died before Stripe answered. Until ``FEE_ASSESSING_STALE`` has passed the
    reservation is its own; after that the next sync takes it over."""
    db, row, _result = _suspended_day_fee_call(monkeypatch, fail_create_item=True)
    left, taken_at = dict(row["dunning_fee_assessing"]), START + timedelta(days=46)

    def sync(at):
        return asyncio.run(dunning.sync_dunning_state(db, subscription_id="sub_dunning_1", status="past_due", now=at))
    sync(taken_at + dunning.FEE_ASSESSING_STALE - timedelta(seconds=1))
    assert row["dunning_fee_assessing"] == left and not row.get("dunning_fee_cents") and _stripe().items_made == 0
    sync(taken_at + dunning.FEE_ASSESSING_STALE)
    assert row["dunning_fee_cents"] == FEE and row["dunning_fee_assessing"] is None and _stripe().items_made == 1


def test_a_stale_reservation_is_never_taken_over_by_two_syncs_at_once(monkeypatch):
    """Two syncs read the same stale reservation. The take-over is a write on the reservation as read: the second
    finds another's there and does nothing."""
    db, row, _result = _suspended_day_fee_call(monkeypatch, fail_create_item=True)
    real, other = dunning._fee_reservation, {"token": "the other sync's", "debt": row["dunning_started_at"]}

    def read_stale_and_then_the_other_sync_takes_it(sub, debt, now):
        mine = real(sub, debt, now)
        row["dunning_fee_assessing"] = {**other, "at": now.isoformat()}
        return mine
    monkeypatch.setattr(dunning, "_fee_reservation", read_stale_and_then_the_other_sync_takes_it)
    result = _at(db, 47)
    assert result["changed"] is False and row["dunning_fee_assessing"]["token"] == "the other sync's"
    assert not row.get("dunning_fee_cents") and _stripe().items_made == 0


def test_a_reservation_taken_over_while_stripe_was_asked_records_nothing_under_the_old_token(monkeypatch):
    """The slow holder comes back after a take-over: its write is on its own token, so it records nothing, and the
    sync that holds the reservation now records the one item."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    _at(db, 0)
    row, real = db.subscriptions.rows[0], dunning._assess_reinstatement_fee

    async def taken_over_meanwhile(*args, **kwargs):
        item = await real(*args, **kwargs)
        row["dunning_fee_assessing"] = {**row["dunning_fee_assessing"], "token": "the sync that took it over"}
        return item
    monkeypatch.setattr(dunning, "_assess_reinstatement_fee", taken_over_meanwhile)
    _at(db, 46)
    assert not row.get("dunning_fee_cents") and not row.get("dunning_fee_invoice_item_id")
    assert row["dunning_fee_assessing"]["token"] == "the sync that took it over" and _stripe().items_made == 1


def test_a_sync_that_read_the_row_before_the_fee_was_recorded_does_not_assess_it_again(monkeypatch):
    """Two syncs read the row with no fee and no reservation. The first reserves, records the fee and clears its
    reservation, so the reservation reads as it did before. The second's write also requires that no fee is
    recorded: it must not reserve again and write over what the first recorded (the item may since have moved onto
    a Checkout)."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    _at(db, 0)
    row, real = db.subscriptions.rows[0], dunning._fee_reservation

    def read_and_then_the_first_sync_finishes(sub, debt, now):
        mine = real(sub, debt, now)
        row.update(dunning_fee_cents=FEE, dunning_fee_invoice_item_id="ii_the_first_syncs", dunning_fee_assessing=None)
        return mine
    monkeypatch.setattr(dunning, "_fee_reservation", read_and_then_the_first_sync_finishes)
    _at(db, 46)
    assert row["dunning_stage"] == dunning.STAGE_SUSPENDED                # the stage is still written
    assert row["dunning_fee_invoice_item_id"] == "ii_the_first_syncs" and row["dunning_fee_assessing"] is None
    assert _stripe().items_made == 0


def test_a_reservation_taken_while_a_settle_was_reading_stripe_stops_that_settle(monkeypatch):
    """The settle read the row before the reservation existed and judged the debt from Stripe; the tick reserved
    the fee meanwhile. The settle's write is on the reservation as it read it, so it does not commit."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    _at(db, 0)
    _at(db, 40, "canceled")
    old, real = db.subscriptions.rows[0], dunning._debt_settled

    async def the_tick_reserves_the_fee_meanwhile(_db, sub):
        settled = await real(_db, sub)
        old["dunning_fee_assessing"] = {"token": "the tick's", "at": START.isoformat(), "debt": old["dunning_started_at"]}
        return settled
    monkeypatch.setattr(dunning, "_debt_settled", the_tick_reserves_the_fee_meanwhile)
    _stripe().invoice_facts["in_sub_dunning_1_1"]["status"] = "paid"
    assert asyncio.run(dunning.settle_if_paid(db, "sub_dunning_1")) is False
    assert old["dunning_ended_owing"] is True and old["dunning_fee_assessing"]["token"] == "the tick's"


@pytest.mark.parametrize("stripe_call", ["fails", "works"])
def test_a_plan_cancelled_while_its_fee_is_being_assessed_is_still_a_debt(monkeypatch, stripe_call):
    """Independent review, 13 Nov 2026. A past-due plan reaches the suspended day and its fee is reserved; the
    cancel arrives before the fee is recorded, with its invoices already paid. The cancel judges the debt settled
    (no fee item yet), and the settle rightly does not commit over the reservation. The row must then be marked
    ended-owing: unmarked it was nobody's, a cancelled row no sync advances and no settle selects, with its fee
    never assessed, its barn's stage never lifted, and a re-subscribe lifting the barn for nothing."""
    from routes import subscriptions_webhook_handlers as handlers

    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _event_db()
    row = db.subscriptions.rows[0]
    row.update(dunning_stage=dunning.STAGE_FINAL_NOTICE)
    _invoice(db, "sub_dunning_1", "in_old")
    real, cancelled = dunning._assess_reinstatement_fee, {"id": "sub_dunning_1", "object": "subscription",
                                                           "status": "canceled", "customer": "cus_dunning_1"}

    async def the_cancel_arrives_meanwhile(*args, **kwargs):
        _stripe().invoice_facts["in_old"]["status"] = "paid"
        db.subscription_invoices.rows[0]["status"] = "paid"
        status, _ = await handlers.process_event(db, {"id": "evt_cancel", "type": "customer.subscription.deleted",
                                                      "created": 1790000100, "data": {"object": cancelled}})
        assert status == 200
        if stripe_call == "fails":
            raise ConnectionError("Stripe unreachable")
        return await real(*args, **kwargs)
    monkeypatch.setattr(dunning, "_assess_reinstatement_fee", the_cancel_arrives_meanwhile)
    asyncio.run(dunning.sync_dunning_state(db, subscription_id="sub_dunning_1", status="past_due",
                                           now=START + timedelta(days=46)))
    monkeypatch.setattr(dunning, "_assess_reinstatement_fee", real)
    assert row["status"] == "canceled" and row["dunning_ended_owing"] is True            # a debt, not a limbo
    assert row["dunning_stage"] == dunning.STAGE_SUSPENDED
    if stripe_call == "fails":
        assert not row.get("dunning_fee_cents") and row["dunning_fee_assessing"]
        # The next tick, past the reservation's life, takes it over: the fee is assessed and still owed.
        asyncio.run(dunning.sync_dunning_state(db, subscription_id="sub_dunning_1", status="canceled",
                                               now=START + timedelta(days=47)))
    assert row["dunning_fee_cents"] == FEE and row["dunning_fee_invoice_item_id"] and row["dunning_fee_assessing"] is None
    assert row["dunning_ended_owing"] is True and _stripe().items_made == 1
    assert asyncio.run(dunning.barn_debt(db, "barn-dunning-1"))["fee_cents"] == FEE     # and the page can show it


def test_a_cancel_that_cannot_judge_the_debt_does_not_reopen_one_settled_meanwhile(monkeypatch):
    """The cancel read the row, could not read Stripe, and so could not say the debt was settled. Another event
    settled it in that moment. The mark is only for a row that still has a stage: a settled debt is not reopened."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    _at(db, 0)
    row = db.subscriptions.rows[0]
    row["status"] = "canceled"

    async def settled_by_another_event_and_stripe_unreadable(_db, _sub):
        row.update(dunning_stage=dunning.STAGE_NONE, dunning_started_at=None, dunning_ended_owing=False)
        return False
    monkeypatch.setattr(dunning, "_debt_settled", settled_by_another_event_and_stripe_unreadable)
    asyncio.run(dunning.record_subscription_ended(db, "sub_dunning_1", now=START + timedelta(days=5)))
    assert row["dunning_ended_owing"] is False and "dunning_ended_owing_at" not in row


@pytest.mark.parametrize("no_longer_to_assess", ["dunning_fee_paid_at", "dunning_fee_cents"])
def test_a_reservation_does_not_hold_a_settle_once_no_fee_is_to_be_assessed(monkeypatch, no_longer_to_assess):
    """Independent review, 13 Nov 2026. Only a sync takes a reservation over, and only while a fee is still to be
    assessed. If the fee stops being owed while one stands (support marks it paid because it cannot be assessed, or
    code from before the reservation records it), no sync comes back for it, and a settle held by it would be held
    for good: a barn that has paid, never lifted."""
    db, row, _result = _suspended_day_fee_call(monkeypatch, fail_create_item=True)
    assert row["dunning_fee_assessing"] and not row.get("dunning_fee_cents")
    _at(db, 47, "canceled")
    assert row["dunning_ended_owing"] is True
    row[no_longer_to_assess] = START.isoformat() if no_longer_to_assess.endswith("_at") else FEE
    _paid(db, "sub_dunning_1")
    assert row["dunning_ended_owing"] is False and row["dunning_fee_assessing"] is None
    assert db.barns.rows[0]["dunning_stage"] == dunning.STAGE_NONE and _stripe().items_made == 0


def test_a_fee_recorded_by_another_writer_is_not_written_over_by_the_reservations_holder(monkeypatch, caplog):
    """Mid-deploy, code from before the reservation can record a fee while this sync holds one. The holder's write
    is also on no fee being recorded: it leaves the other's item on the row and says so as an error."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    _at(db, 0)
    row, real = db.subscriptions.rows[0], dunning._assess_reinstatement_fee

    async def another_writer_records_a_fee_meanwhile(*args, **kwargs):
        item = await real(*args, **kwargs)
        row.update(dunning_fee_cents=FEE, dunning_fee_invoice_item_id="ii_the_older_codes")
        return item
    monkeypatch.setattr(dunning, "_assess_reinstatement_fee", another_writer_records_a_fee_meanwhile)
    with caplog.at_level("WARNING", logger="core.dunning"):
        _at(db, 46)
    assert row["dunning_fee_invoice_item_id"] == "ii_the_older_codes"
    # ... and the item this sync made is not left pending on the customer to be billed with no record.
    assert "ii_test_1" not in _stripe().item_facts and "was deleted in Stripe" in caplog.text


def test_a_reservation_left_by_an_earlier_debt_does_not_hold_this_one(monkeypatch):
    """A reservation names its debt. One left on the row by an earlier debt of the same subscription (the process
    died, and the plan then recovered) is not this debt's: a debt paid before its own suspended day settles, and
    the leftover goes."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    db.subscriptions.rows[0]["dunning_fee_assessing"] = {"token": "left behind", "at": "2025-06-01T00:00:00+00:00",
                                                         "debt": "2025-05-01T00:00:00+00:00"}
    _at(db, 0)
    _at(db, 10, "canceled")
    old = db.subscriptions.rows[0]
    assert old["dunning_ended_owing"] is True
    _paid(db, "sub_dunning_1")
    assert old["dunning_ended_owing"] is False and old["dunning_fee_assessing"] is None
    assert not old.get("dunning_fee_cents") and _stripe().items_made == 0


def test_the_marks_dunning_keeps_for_itself_are_in_no_field_list_shown_to_people():
    """Lead, 13 Nov 2026: ``dunning_lift_pending`` and ``dunning_fee_assessing`` are working state. Every reader that
    returns a subscription to a person picks its fields from a list; none of the lists names them."""
    from core.account_lifecycle import _SUBSCRIPTION_EXPORT_FIELDS
    from routes.admin_billing import _public_sub
    from routes.admin_portal.subscriptions import _SUBSCRIPTION_SAFE_FIELDS
    from core.platform_assist import SUBSCRIPTION_VIEW_FIELDS as ASSIST_FIELDS
    from routes.subscriptions import SUBSCRIPTION_VIEW_FIELDS
    internal = {"dunning_lift_pending", "dunning_lift_failures", "dunning_lift_failed_at", "dunning_fee_assessing",
                "dunning_fee_assess_failures", "dunning_fee_assess_failed_at"}
    row = {**_sub_row(), **{name: "set" for name in internal}}
    for shown in (SUBSCRIPTION_VIEW_FIELDS, ASSIST_FIELDS, _SUBSCRIPTION_EXPORT_FIELDS, _SUBSCRIPTION_SAFE_FIELDS,
                  _public_sub(row)):
        assert not internal & set(shown)


def test_an_operator_resync_of_an_ended_subscription_records_the_end(monkeypatch):
    """#960 re-review 9: the deleted webhook was lost; resyncing the subscription runs the same check."""
    from routes import subscriptions_webhook_handlers as handlers

    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _event_db()
    _invoice(db, "sub_dunning_1", "in_old")
    monkeypatch.setattr(handlers, "_retrieve_stripe_subscription", lambda sid: {
        "id": sid, "object": "subscription", "status": "canceled", "customer": "cus_dunning_1",
        "items": {"data": [{}]}})
    asyncio.run(handlers.resync_subscription_from_stripe(db, "sub_dunning_1"))
    assert db.subscriptions.rows[0]["dunning_ended_owing"] is True
    assert db.barns.rows[0]["dunning_restricted"] is True


def test_the_operator_resync_heals_a_barn_stuck_before_this_change(monkeypatch):
    """Promotion 76's one-off step (lead ruling 3 Nov): a barn restricted while it points at an active
    re-subscription, its old subscription cancelled before #960. Resyncing the active one lifts it."""
    from routes import subscriptions_webhook_handlers as handlers

    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _event_db()
    db.subscriptions.rows[0].update(status="canceled")  # legacy: cancelled at day 60, never marked
    db.subscriptions.rows.append(_sub_row(id="sub_new", stripe_subscription_id="sub_new", status="active",
                                          plan_tier_code="starter_barn", pending_emails=[]))
    db.barns.rows[0]["subscription_id"] = "sub_new"
    monkeypatch.setattr(handlers, "_retrieve_stripe_subscription", lambda sid: {
        "id": sid, "object": "subscription", "status": "active", "customer": "cus_dunning_1",
        "items": {"data": [{}]}})
    asyncio.run(handlers.resync_subscription_from_stripe(db, "sub_new"))
    barn = db.barns.rows[0]
    assert (barn["dunning_restricted"], barn["dunning_stage"]) == (False, dunning.STAGE_NONE)
    assert "dunning_restored" in db.subscriptions.rows[1]["pending_emails"]


def test_a_subscription_cancelled_before_this_change_is_not_a_debt(monkeypatch):
    """Lead ruling 3 Nov, forward-only: before #960 a cancel never reset the stage, so a legacy row
    cancelled at a past-due stage (settled or not) is not a debt, and the tick does not mark it. One
    cancelled at day 60 and never re-subscribed is lifted the moment it re-subscribes."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    db.subscriptions.rows[0].update(status="canceled", dunning_stage=dunning.STAGE_RESTRICTED,
                                    dunning_fee_invoice_item_id="ii_legacy")
    db.barns.rows[0].update(dunning_stage=dunning.STAGE_RESTRICTED, dunning_restricted=True)
    _invoice(db, "sub_dunning_1", "in_legacy")
    asyncio.run(dunning.run_dunning_tick(db))
    assert "dunning_ended_owing" not in db.subscriptions.rows[0]
    _resubscribe(db)
    assert (db.barns.rows[0]["dunning_restricted"], db.barns.rows[0]["dunning_stage"]) == (False, dunning.STAGE_NONE)


def test_the_invoice_paid_webhook_is_the_payoff_path(monkeypatch):
    from routes import subscriptions_webhook_handlers as handlers

    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    fee = _restricted_with_fee(db)
    _at(db, 62, "canceled")
    _resubscribe(db)
    _stripe().invoice_facts["in_sub_dunning_1_1"]["status"] = "paid"
    _stripe().invoice_facts["in_new"] = {"id": "in_new", "subscription": "sub_new", "status": "paid"}
    _stripe().item_facts[fee]["invoice"] = "in_new"
    for iid, sub, lines in (("in_sub_dunning_1_1", "sub_dunning_1", []),
                            ("in_new", "sub_new", [{"parent": {"invoice_item_details": {"invoice_item": fee}}}])):
        event = {"data": {"object": {"id": iid, "status": "paid", "amount_paid": 0, "lines": {"data": lines},
                                     "parent": {"subscription_details": {"subscription": sub}}}}}
        asyncio.run(handlers._h_invoice_paid(db, event))
    assert db.barns.rows[0]["dunning_restricted"] is False


def _event_db():
    """process_event's fake database, holding a restricted barn and its past-due subscription."""
    from tests.test_stripe_test_mode_activation_proof import _FakeDB as _EventDB

    db = _EventDB()
    db.users.rows.append({"id": "owner-1", "role": "barn_owner", "barn_id": "barn-dunning-1"})
    db.barns.rows[:] = [{"id": "barn-dunning-1", "status": "active", "subscription_id": "sub_dunning_1",
                         "dunning_stage": dunning.STAGE_RESTRICTED, "dunning_restricted": True}]
    db.subscriptions.rows.append(_sub_row(id="sub_dunning_1", plan_tier_code="starter_barn", pending_emails=[],
                                          dunning_stage=dunning.STAGE_RESTRICTED,
                                          dunning_started_at=START.isoformat()))
    return db


def _answer(db, event_id):
    """What the webhook recorded as its answer to this event."""
    return next(row for row in db.billing_events.rows if row.get("stripe_event_id") == event_id)["summary"]


def _process(db, process_event, *events, created=1790000100):
    for event_id, event_type, obj in events:
        status, _ = asyncio.run(process_event(db, {"id": event_id, "type": event_type, "created": created,
                                                   "data": {"object": obj}}))
        assert status == 200, event_type


def test_an_invoice_paid_processed_before_the_cancel_still_lifts(monkeypatch):
    """#960 review should-fix 3, through process_event: the old subscription's invoice.paid is processed
    before its cancel (out of order, or a retried event). The cancel finds nothing owed and lifts the barn."""
    from routes.subscriptions_webhook_handlers import process_event

    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _event_db()
    _invoice(db, "sub_dunning_1", "in_old")
    _stripe().invoice_facts["in_old"]["status"] = "paid"
    paid = {"id": "in_old", "object": "invoice", "status": "paid", "amount_paid": 0, "customer": "cus_dunning_1",
            "parent": {"subscription_details": {"subscription": "sub_dunning_1"}}, "lines": {"data": []}}
    ended = {"id": "sub_dunning_1", "object": "subscription", "status": "canceled", "customer": "cus_dunning_1"}
    _process(db, process_event, ("evt_paid", "invoice.paid", paid),
             ("evt_ended", "customer.subscription.deleted", ended))
    assert db.barns.rows[0]["dunning_restricted"] is False
    assert db.subscriptions.rows[0]["dunning_stage"] == dunning.STAGE_NONE
    assert not db.subscriptions.rows[0].get("dunning_ended_owing")


def _sub_event(sub_id, status):
    return {"id": sub_id, "object": "subscription", "status": status, "customer": "cus_dunning_1",
            "items": {"data": [{}]}}


def test_the_barns_own_plan_ending_owing_is_marked_through_the_webhooks(monkeypatch):
    """#960 re-review round 4, through process_event with the real barn mirror and no flags seeded: the
    barn's own plan is marked ended-owing when it is cancelled from past due, and when it was already
    unpaid at deploy (the mirror had cleared the pointer then). A re-subscribe then lifts nothing."""
    from routes.subscriptions_webhook_handlers import process_event

    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    for shape in ("past_due", "unpaid_at_deploy"):
        db = _event_db()
        _invoice(db, "sub_dunning_1", "in_old")
        if shape == "unpaid_at_deploy":
            db.subscriptions.rows[0]["status"] = "unpaid"
            db.barns.rows[0].update(subscription_id=None, last_inactive_subscription_id="sub_dunning_1")
        _process(db, process_event, (f"evt_end_{shape}", "customer.subscription.deleted",
                                     _sub_event("sub_dunning_1", "canceled")))
        assert db.subscriptions.rows[0]["dunning_ended_owing"] is True, shape
        assert "dunning_held_barn" not in db.subscriptions.rows[0], shape
        db.subscriptions.rows.append(_sub_row(id="sub_new", stripe_subscription_id="sub_new", status="active"))
        db.barns.rows[0]["subscription_id"] = "sub_new"
        asyncio.run(dunning.sync_dunning_state(db, subscription_id="sub_new", status="active"))
        assert db.barns.rows[0]["dunning_restricted"] is True, shape


def test_a_personal_plan_never_stamps_or_owes_through_the_webhooks(monkeypatch):
    """#960 re-review round 4, through process_event with the real barn mirror: the facility's own plan
    already ended; a personal plan attached to it goes past due, unpaid (the mirror makes it the barn's
    last-inactive subscription), gets a late past_due update, and is cancelled. The facility is never
    stamped, at day 61 either, and the personal plan is never marked."""
    from routes.subscriptions_webhook_handlers import process_event

    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _event_db()
    db.subscriptions.rows[0].update(status="canceled", dunning_stage=dunning.STAGE_NONE)
    db.barns.rows[0].update(subscription_id=None, last_inactive_subscription_id="sub_dunning_1",
                            dunning_stage=dunning.STAGE_NONE, dunning_restricted=False)
    _personal_plan(db, id="personal", status="active", plan_tier_code="starter_barn", pending_emails=[])
    _invoice(db, "personal", "in_personal")
    _process(db, process_event,
             ("evt_due", "customer.subscription.updated", _sub_event("personal", "past_due")),
             ("evt_unpaid", "customer.subscription.updated", _sub_event("personal", "unpaid")),
             ("evt_late_due", "customer.subscription.updated", _sub_event("personal", "past_due")))
    assert db.barns.rows[0]["last_inactive_subscription_id"] == "personal"  # the mirror ran
    asyncio.run(dunning.sync_dunning_state(db, subscription_id="personal", status="past_due",
                                           now=datetime.now(timezone.utc) + timedelta(days=61)))
    barn = db.barns.rows[0]
    assert (barn["dunning_restricted"], barn["dunning_stage"]) == (False, dunning.STAGE_NONE)
    _process(db, process_event, ("evt_end", "customer.subscription.deleted", _sub_event("personal", "canceled")))
    assert not db.subscriptions.rows[1].get("dunning_ended_owing")
    assert db.barns.rows[0]["dunning_restricted"] is False


def test_a_personal_plan_that_recovers_says_so(monkeypatch):
    """#960 re-review round 4, 3: a personal plan's own recovery still queues "you're all set", and neither
    stamps nor clears the facility, which its own plan has restricted."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    _at(db, 0)
    _at(db, 61)  # the facility's own plan restricts it
    db.subscriptions.rows[0].update(status="canceled")  # and ended before #960: not a debt it counts
    _personal_plan(db, status="active")
    _at(db, 62, sub="personal")
    _at(db, 63, "active", sub="personal")
    assert "dunning_restored" in db.subscriptions.rows[1]["pending_emails"]
    barn = db.barns.rows[0]
    assert (barn["dunning_restricted"], barn["dunning_stage"]) == (True, dunning.STAGE_RESTRICTED)


def test_a_settle_between_the_ticks_write_and_its_stamp_is_not_overwritten(monkeypatch):
    """#960 re-review round 4, 4a: the settle lands after the tick claimed the row and before it stamped
    the barn; the tick re-reads and lifts again.

    The fee is assessed on an earlier tick here. While a fee is being assessed no settle can land in that window
    (#960 finding 6, the reservation); once it is recorded, one still can, and this is that case."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    _at(db, 0)
    _at(db, 31)
    _at(db, 32, "canceled")
    asyncio.run(dunning.sync_dunning_state(db, subscription_id="sub_dunning_1", status="canceled",
                                           now=START + timedelta(days=46)))
    assert db.subscriptions.rows[0]["dunning_fee_cents"] and db.subscriptions.rows[0]["dunning_fee_assessing"] is None
    db.barns.rows[0].update(subscription_id=None, last_inactive_subscription_id="sub_dunning_1")
    real_update = db.subscriptions.update_one

    async def update_one(query, update, upsert=False):
        result = await real_update(query, update, upsert)
        if query.get("dunning_ended_owing") is True and "dunning_stage" in (update.get("$set") or {}):
            row = dict(next(r for r in db.subscriptions.rows if r["stripe_subscription_id"] == "sub_dunning_1"))
            await dunning._settle(db, row, START.isoformat())  # the concurrent settle
        return result

    monkeypatch.setattr(db.subscriptions, "update_one", update_one)
    asyncio.run(dunning.sync_dunning_state(db, subscription_id="sub_dunning_1", status="canceled",
                                           now=START + timedelta(days=61)))
    assert (db.barns.rows[0]["dunning_restricted"], db.barns.rows[0]["dunning_stage"]) == (False, dunning.STAGE_NONE)


def test_a_tick_that_loses_to_a_settle_bills_no_fee(monkeypatch):
    """#960 re-review round 4, 4b: the fee is assessed only after the tick claimed the row."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    calls = []
    _fake_stripe(monkeypatch, calls)
    db = _held()
    _at(db, 0)
    _at(db, 31)
    _at(db, 32, "canceled")
    stale = dict(db.subscriptions.rows[0])
    _paid(db, "sub_dunning_1")
    assert db.subscriptions.rows[0]["dunning_ended_owing"] is False
    real_find_one = db.subscriptions.find_one
    reads = []

    async def find_one(query, projection=None):
        if not reads:
            reads.append(query)
            return dict(stale)
        return await real_find_one(query, projection)

    monkeypatch.setattr(db.subscriptions, "find_one", find_one)
    asyncio.run(dunning.sync_dunning_state(db, subscription_id="sub_dunning_1", status="canceled",
                                           now=START + timedelta(days=46)))
    assert not [c for c in calls if c["kind"] == "invoice_item"]
    assert "dunning_fee_cents" not in db.subscriptions.rows[0]


def test_a_resync_of_a_subscription_cancelled_before_this_change_marks_nothing(monkeypatch):
    """#960 re-review 2: resyncing a row already cancelled locally before #960 keeps it legacy, so the barn
    still lifts on re-subscribe."""
    from routes import subscriptions_webhook_handlers as handlers

    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _event_db()
    db.subscriptions.rows[0].update(status="canceled")  # cancelled at day 60 before #960
    db.barns.rows[0].update(subscription_id=None, last_inactive_subscription_id="sub_dunning_1")
    _invoice(db, "sub_dunning_1", "in_old")
    monkeypatch.setattr(handlers, "_retrieve_stripe_subscription", lambda sid: {
        "id": sid, "object": "subscription", "status": "canceled", "customer": "cus_dunning_1",
        "items": {"data": [{}]}})
    asyncio.run(handlers.resync_subscription_from_stripe(db, "sub_dunning_1"))
    assert not db.subscriptions.rows[0].get("dunning_ended_owing")
    db.subscriptions.rows.append(_sub_row(id="sub_new", stripe_subscription_id="sub_new", status="active"))
    db.barns.rows[0]["subscription_id"] = "sub_new"
    asyncio.run(dunning.sync_dunning_state(db, subscription_id="sub_new", status="active"))
    assert (db.barns.rows[0]["dunning_restricted"], db.barns.rows[0]["dunning_stage"]) == (False, dunning.STAGE_NONE)


def test_a_tick_running_while_the_debt_is_settled_does_not_restamp_the_barn(monkeypatch):
    """#960 re-review 3: the tick read the row before a concurrent settle; its write is filtered on the
    ended-owing marker, so it neither advances the settled row nor restricts the barn again."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    _at(db, 0)
    _at(db, 31)
    _at(db, 32, "canceled")  # final notice, no fee yet
    db.barns.rows[0].update(subscription_id=None, last_inactive_subscription_id="sub_dunning_1")
    stale = dict(db.subscriptions.rows[0])
    _paid(db, "sub_dunning_1")
    assert db.subscriptions.rows[0]["dunning_ended_owing"] is False  # settled now
    real_find_one = db.subscriptions.find_one
    reads = []

    async def find_one(query, projection=None):
        if not reads:
            reads.append(query)
            return dict(stale)  # what the tick read before the settle
        return await real_find_one(query, projection)

    monkeypatch.setattr(db.subscriptions, "find_one", find_one)
    asyncio.run(dunning.sync_dunning_state(db, subscription_id="sub_dunning_1", status="canceled",
                                           now=START + timedelta(days=61)))
    assert db.subscriptions.rows[0]["dunning_stage"] == dunning.STAGE_NONE
    assert (db.barns.rows[0]["dunning_restricted"], db.barns.rows[0]["dunning_stage"]) == (False, dunning.STAGE_NONE)


def test_the_stripe_refresh_never_undoes_a_newer_paid_or_void(monkeypatch):
    """#960 re-review 4: a stale "open" read from Stripe does not overwrite a paid or void a webhook wrote."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    _at(db, 0)
    _at(db, 61)
    _at(db, 62, "canceled")
    _invoice(db, "sub_dunning_1", "in_voided")
    for iid, final in (("in_sub_dunning_1_1", "paid"), ("in_voided", "void")):
        next(r for r in db.subscription_invoices.rows if r["stripe_invoice_id"] == iid)["status"] = final
    asyncio.run(dunning.run_dunning_tick(db))  # Stripe still says open for both
    assert [r["status"] for r in db.subscription_invoices.rows] == ["paid", "void"]
    assert db.barns.rows[0]["dunning_restricted"] is True  # Stripe's own answer decides settlement


def test_no_restored_email_while_an_old_debt_keeps_the_barn_restricted(monkeypatch):
    """#960 re-review 5: the new subscription recovering from its own past due does not say "you're all set"
    while the old debt keeps the barn restricted."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    fee = _restricted_with_fee(db)
    _at(db, 62, "canceled")
    _resubscribe(db)
    _at(db, 70, sub="sub_new")
    _at(db, 71, "active", sub="sub_new")
    assert db.barns.rows[0]["dunning_restricted"] is True
    assert "dunning_restored" not in (db.subscriptions.rows[1].get("pending_emails") or [])
    _paid(db, "sub_dunning_1")
    _paid(db, "sub_new", fee)
    assert "dunning_restored" in db.subscriptions.rows[1]["pending_emails"]


def _owing_with_pending_fee(monkeypatch, calls=None):
    """A barn restricted at day 61, its plan cancelled owing with the $50 fee pending; re-subscribed."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch, calls)
    db = _held()
    fee = _restricted_with_fee(db)
    _at(db, 62, "canceled")
    return db, fee


def _claim(db):
    return asyncio.run(dunning.claim_checkout_fee(db, "barn-dunning-1", client=_stripe()))


def _session(session_id, status="open", payment_status="unpaid", fee_charged=dunning.REINSTATEMENT_FEE_CENTS, tax=0,
             fee_metadata=None, claim=None, fee_subtotal=dunning.REINSTATEMENT_FEE_CENTS, subscription=None):
    """A Checkout session as Stripe returns it, its fee line's product carrying the fee metadata."""
    product = {"id": "prod_fee", "metadata": dict(dunning.FEE_PRODUCT_METADATA if fee_metadata is None else fee_metadata)}
    fee = {"description": dunning.FEE_DESCRIPTION, "amount_subtotal": fee_subtotal,
           "amount_discount": fee_subtotal - fee_charged, "amount_tax": tax,
           "amount_total": fee_charged + tax, "price": {"id": "price_fee", "product": product}}
    _stripe().session_facts[session_id] = {
        "id": session_id, "status": status, "payment_status": payment_status, "customer": "cus_dunning_1",
        "subscription": subscription,
        "metadata": {"dunning_fee_claim": claim} if claim else {},
        "lines": [{"description": "1 x plan", "amount_subtotal": 1000, "amount_discount": 0, "amount_total": 1000,
                   "price": {"id": "price_plan", "product": {"id": "prod_plan", "metadata": {}}}}, fee]}


def _marker(db):
    return db.subscriptions.rows[0].get("dunning_fee_checkout_session_id")


def test_the_fee_moves_onto_the_re_subscribe_checkout(monkeypatch):
    """Founder decision 3 Nov: with an old debt ended owing and its fee pending, the re-subscribe Checkout
    carries a one-time $50 line, the pending item is deleted first, and the old subscription is named in the
    metadata. Until that session is paid the fee is owed: the deleted item never reads as forgiven."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    claim = _claim(db)
    assert claim["line_item"] == {"price_data": {"currency": "usd", "unit_amount": dunning.REINSTATEMENT_FEE_CENTS,
                                                 "product_data": {"name": "EquineSync reinstatement fee",
                                                                  "metadata": {"equinesync_fee": "reinstatement_fee"}}},
                                  "quantity": 1}
    assert claim["metadata"] == {"dunning_fee_for": "sub_dunning_1"}
    assert fee not in _stripe().item_facts  # deleted before the session
    asyncio.run(dunning.attach_checkout_fee(db, claim, "cs_1"))
    _session("cs_1")
    assert _marker(db) == "cs_1"
    _paid(db, "sub_dunning_1")  # the old balance alone
    asyncio.run(dunning.run_dunning_tick(db))
    assert db.barns.rows[0]["dunning_restricted"] is True


def test_no_fee_line_without_a_pending_fee(monkeypatch):
    """A re-subscribe with no ended-owing debt, a fee never billed, a fee already paid, or a fee item already
    on an invoice adds nothing."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    _at(db, 0)
    _at(db, 61)  # past due but not cancelled: no ended-owing debt
    assert _claim(db) is None
    for shape in ("paid", "on_invoice", "never_billed"):
        db, fee = _owing_with_pending_fee(monkeypatch)
        if shape == "paid":
            db.subscriptions.rows[0]["dunning_fee_paid_at"] = START.isoformat()
        elif shape == "on_invoice":
            _stripe().item_facts[fee]["invoice"] = "in_renewal"
        else:
            db.subscriptions.rows[0].pop("dunning_fee_invoice_item_id")
        assert _claim(db) is None, shape
        assert _marker(db) is None, shape
        assert not [c for c in _stripe().calls if c["kind"] == "delete_item"], shape


def test_a_failed_delete_adds_no_line(monkeypatch):
    db, fee = _owing_with_pending_fee(monkeypatch)
    _stripe().fail_delete = True
    with pytest.raises(dunning.CheckoutFeeUnavailable):
        _claim(db)
    assert _marker(db) is None and fee in _stripe().item_facts  # released, the fee still pending


def test_concurrent_checkouts_carry_the_fee_once(monkeypatch):
    """#960 re-review: a checkout racing one that is moving the fee gets no session at all (503), never a
    fee-less one. A later checkout, the first session still open (abandoned), expires it and takes the line."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    first = _claim(db)
    with pytest.raises(dunning.CheckoutFeeUnavailable):
        _claim(db)  # double-click: the claim is held
    asyncio.run(dunning.attach_checkout_fee(db, first, "cs_1"))
    _session("cs_1")
    later = _claim(db)
    assert later["previous"] == "cs_1" and later["deleted_item"] is None
    assert _stripe().session_facts["cs_1"]["status"] == "expired"  # it can no longer be paid
    assert [c["kind"] for c in _stripe().calls].count("delete_item") == 1


def test_a_racing_claim_that_read_the_row_first_is_refused(monkeypatch):
    """Two checkouts read the debt's row before either wrote: the compare-and-set lets only the first move
    the fee; the second is refused (503) and leaves the first's claim in place."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    stale = dict(db.subscriptions.rows[0])
    first = _claim(db)
    with pytest.raises(dunning.CheckoutFeeUnavailable):
        asyncio.run(dunning._claim_fee(db, stale, _stripe()))
    assert first and _marker(db) == first["token"]


def test_an_open_session_that_cannot_be_expired_is_refused(monkeypatch):
    db, fee = _owing_with_pending_fee(monkeypatch)
    asyncio.run(dunning.attach_checkout_fee(db, _claim(db), "cs_1"))
    _session("cs_1")

    def expire(session_id):
        raise ConnectionError("Stripe unreachable")

    monkeypatch.setattr(_stripe().checkout.sessions, "expire", expire)
    with pytest.raises(dunning.CheckoutFeeUnavailable):
        _claim(db)
    assert _marker(db) == "cs_1"


def test_an_abandoned_claim_is_recovered(monkeypatch):
    """#960 re-review: a claim left with no session (a restart between claim and attach, a failed release)
    is recovered after 15 minutes: the pending item it deleted is created again, or the fee goes back to the
    expired session it came from, and a fresh claim runs. A fresh claim in flight is still refused."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    _claim(db)  # deleted the item, then the process died
    with pytest.raises(dunning.CheckoutFeeUnavailable):
        _claim(db)  # not abandoned yet
    old = (datetime.now(timezone.utc) - timedelta(minutes=16)).isoformat()
    db.subscriptions.rows[0]["dunning_fee_claimed_at"] = old
    fresh = _claim(db)
    restored = fresh["deleted_item"]
    assert restored and restored != fee  # created again, then moved by the fresh claim
    asyncio.run(dunning.attach_checkout_fee(db, fresh, "cs_1"))
    _session("cs_1", "expired")
    _claim(db)  # moved from the expired session, then died
    db.subscriptions.rows[0]["dunning_fee_claimed_at"] = old
    made = _stripe().items_made
    again = _claim(db)
    assert again["previous"] == "cs_1" and _stripe().items_made == made  # nothing created this time


def test_a_release_that_cannot_put_the_fee_back_leaves_it_for_recovery(monkeypatch):
    db, fee = _owing_with_pending_fee(monkeypatch)
    claim = _claim(db)
    _stripe().fail_create_item = True
    asyncio.run(dunning.release_checkout_fee(db, claim, client=_stripe()))  # logged, not raised
    assert _marker(db) == claim["token"]
    _stripe().fail_create_item = False
    db.subscriptions.rows[0]["dunning_fee_claimed_at"] = (datetime.now(timezone.utc) - timedelta(minutes=16)).isoformat()
    assert _claim(db)["deleted_item"]


def test_a_checkout_that_completed_keeps_the_fee(monkeypatch):
    db, fee = _owing_with_pending_fee(monkeypatch)
    claim = _claim(db)
    asyncio.run(dunning.attach_checkout_fee(db, claim, "cs_1"))
    _session("cs_1", "complete", "paid")
    assert _claim(db) is None


def test_an_expired_checkout_lets_the_next_one_add_the_fee_again(monkeypatch):
    """Chosen over restoring the pending item: an expired session leaves the fee owed and the next checkout
    adds the line again, once; no pending item is created again, so a late completion can never meet a
    restored fee, and no expiry webhook is needed."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    claim = _claim(db)
    asyncio.run(dunning.attach_checkout_fee(db, claim, "cs_1"))
    _session("cs_1", "expired")
    asyncio.run(dunning.run_dunning_tick(db))
    assert db.barns.rows[0]["dunning_restricted"] is True  # still owed
    items_before = dict(_stripe().item_facts)
    again = _claim(db)
    assert again["previous"] == "cs_1" and again["line_item"]["price_data"]["unit_amount"] == 5000
    assert _stripe().item_facts == items_before  # nothing restored
    assert not [c for c in _stripe().calls if c["kind"] == "expire_session"]  # it was already expired
    with pytest.raises(dunning.CheckoutFeeUnavailable):
        _claim(db)  # and only once while this claim stands


def test_a_failed_session_puts_the_fee_back_once(monkeypatch):
    """Creating the session failed after the claim: a pending item this claim deleted is created again,
    once; a fee moved from an expired session stays with that session."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    claim = _claim(db)
    asyncio.run(dunning.release_checkout_fee(db, claim, client=_stripe()))
    restored = db.subscriptions.rows[0]["dunning_fee_invoice_item_id"]
    assert restored != fee and _stripe().item_facts[restored]["invoice"] is None
    assert _marker(db) is None
    claim = _claim(db)  # the restored item moves on the next try
    asyncio.run(dunning.attach_checkout_fee(db, claim, "cs_1"))
    _session("cs_1", "expired")
    moved = _claim(db)
    made = _stripe().items_made
    asyncio.run(dunning.release_checkout_fee(db, moved, client=_stripe()))
    assert _marker(db) == "cs_1" and _stripe().items_made == made


def test_paying_the_checkout_and_the_old_balance_lifts_the_barn(monkeypatch):
    """The new subscription's first invoice (with the fee line) is paid: its dunning_fee_for metadata pays the
    old fee; with the old balance paid the barn is lifted. Without that webhook the tick sees it on the
    session."""
    for path in ("webhook", "tick"):
        db, fee = _owing_with_pending_fee(monkeypatch)
        claim = _claim(db)
        asyncio.run(dunning.attach_checkout_fee(db, claim, "cs_1"))
        _session("cs_1")
        _resubscribe(db)
        _paid(db, "sub_dunning_1")
        assert db.barns.rows[0]["dunning_restricted"] is True, path
        _stripe().session_facts["cs_1"].update(status="complete", payment_status="paid")
        if path == "webhook":
            first = _first_invoice()
            asyncio.run(dunning.record_invoice_paid(db, first, subscription_id="sub_new"))
            assert db.subscriptions.rows[0]["dunning_fee_paid_at"], path
        else:
            asyncio.run(dunning.run_dunning_tick(db))
        assert db.barns.rows[0]["dunning_restricted"] is False, path


def _first_invoice(fee_amount=dunning.REINSTATEMENT_FEE_CENTS, discount=0, **over):
    return {"id": "in_first", "status": "paid", "billing_reason": "subscription_create",
            "lines": {"data": [{"description": "1 x plan", "amount": 1000},
                               {"description": dunning.FEE_DESCRIPTION, "amount": fee_amount,
                                "discount_amounts": [{"amount": discount}] if discount else []}]},
            "parent": {"subscription_details": {"subscription": "sub_new",
                                                "metadata": {"dunning_fee_for": "sub_dunning_1"}}}, **over}


def test_a_discounted_fee_is_not_settled_on_either_path(monkeypatch):
    """#960 re-review: both settle paths use one rule: paid, with the fee line charged the full $50. A
    discount, or a $0 session (no_payment_required), leaves the fee owed."""
    for shape in ("discount", "zero_session", "unpaid_invoice"):
        db, fee = _owing_with_pending_fee(monkeypatch)
        claim = _claim(db)
        asyncio.run(dunning.attach_checkout_fee(db, claim, "cs_1"))
        _paid(db, "sub_dunning_1")
        if shape == "discount":
            _session("cs_1", "complete", "paid", fee_charged=2500)
            asyncio.run(dunning.record_invoice_paid(db, _first_invoice(discount=2500), subscription_id="sub_new"))
        elif shape == "zero_session":
            _session("cs_1", "complete", "no_payment_required", fee_charged=0)
            asyncio.run(dunning.record_invoice_paid(db, _first_invoice(discount=5000), subscription_id="sub_new"))
        else:
            _session("cs_1", "open")
            asyncio.run(dunning.record_invoice_paid(db, _first_invoice(status="open"), subscription_id="sub_new"))
        asyncio.run(dunning.run_dunning_tick(db))
        assert "dunning_fee_paid_at" not in db.subscriptions.rows[0], shape
        assert db.barns.rows[0]["dunning_restricted"] is True, shape
        again = _claim(db)  # #960 re-review: the fee is still owed, so the next checkout carries it
        assert again and again["previous"] == "cs_1" and again["deleted_item"] is None, shape


def test_the_fee_line_is_found_by_its_product_metadata(monkeypatch):
    """A line that only looks like the fee (same description, no fee metadata) does not pay it."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    asyncio.run(dunning.attach_checkout_fee(db, _claim(db), "cs_1"))
    _paid(db, "sub_dunning_1")
    _session("cs_1", "complete", "paid", fee_metadata={})
    asyncio.run(dunning.run_dunning_tick(db))
    assert db.barns.rows[0]["dunning_restricted"] is True


def test_a_delete_whose_response_was_lost_keeps_the_claim(monkeypatch):
    """The delete happened at Stripe but its response errored: the claim keeps the deleted item, so the fee
    goes on the session instead of the next checkout opening without it."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    _stripe().lose_delete_response = True
    claim = _claim(db)
    assert claim["deleted_item"] == fee and fee not in _stripe().item_facts
    assert _marker(db) == claim["token"]


def test_racing_recoveries_create_one_replacement_item(monkeypatch):
    """Two requests recover the same abandoned claim: the replacement item is keyed by that claim, so Stripe
    returns one item to both; the second loses the compare-and-set and is refused."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    _claim(db)
    db.subscriptions.rows[0]["dunning_fee_claimed_at"] = (datetime.now(timezone.utc) - timedelta(minutes=16)).isoformat()
    stale = dict(db.subscriptions.rows[0])
    made = _stripe().items_made
    asyncio.run(dunning._recover_abandoned_claim(db, dict(stale), _stripe()))
    with pytest.raises(dunning.CheckoutFeeUnavailable):
        asyncio.run(dunning._recover_abandoned_claim(db, dict(stale), _stripe()))
    assert _stripe().items_made == made + 1


def test_a_repeated_release_creates_one_item(monkeypatch):
    db, fee = _owing_with_pending_fee(monkeypatch)
    claim = _claim(db)
    made = _stripe().items_made
    asyncio.run(dunning.release_checkout_fee(db, claim, client=_stripe()))
    asyncio.run(dunning.release_checkout_fee(db, claim, client=_stripe()))  # a retry
    assert _stripe().items_made == made + 1


def test_recovery_finds_the_session_the_abandoned_claim_created(monkeypatch):
    """The route created a session but never attached it (a restart). Recovery finds it by the claim's token
    in its metadata: open, it is expired before the item is restored; completed and paid, the fee stays on
    it and nothing is restored."""
    for outcome in ("open", "paid"):
        db, fee = _owing_with_pending_fee(monkeypatch)
        claim = _claim(db)
        if outcome == "open":
            _session("cs_orphan", claim=claim["token"])
        else:
            _session("cs_orphan", "complete", "paid", claim=claim["token"])
        db.subscriptions.rows[0]["dunning_fee_claimed_at"] = (datetime.now(timezone.utc) - timedelta(minutes=16)).isoformat()
        made = _stripe().items_made
        again = _claim(db)
        if outcome == "open":
            assert _stripe().session_facts["cs_orphan"]["status"] == "expired", outcome
            assert again and _stripe().items_made == made + 1, outcome  # restored, then moved onto this checkout
        else:
            assert again is None and _marker(db) == "cs_orphan" and _stripe().items_made == made, outcome


def _abandon(db):
    db.subscriptions.rows[0]["dunning_fee_claimed_at"] = (datetime.now(timezone.utc) - timedelta(minutes=16)).isoformat()


def test_a_fee_that_cannot_be_read_at_checkout_opens_no_session(monkeypatch):
    """Stripe cannot say whether the fee is still pending: refused, never a session without it."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    _stripe().unreadable = True
    with pytest.raises(dunning.CheckoutFeeUnavailable):
        _claim(db)
    assert _marker(db) is None and fee in _stripe().item_facts


def test_a_lost_release_response_is_read_back_and_creates_one_item(monkeypatch):
    """#960 round 8 and 9: the release created the item but its response was lost: it finds that item by the
    claim's token instead of making a second one."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    claim = _claim(db)
    made = _stripe().items_made
    _stripe().lose_create_response = True
    asyncio.run(dunning.release_checkout_fee(db, claim, client=_stripe()))
    assert _stripe().items_made == made + 1 and _marker(db) is None


def test_a_lost_delete_that_cannot_be_read_back_leaves_the_claim(monkeypatch):
    """#960 round 8: the delete may or may not have happened and Stripe cannot say. Releasing could leave a
    row naming a deleted item, which reads as forgiven; the claim stays, and recovery handles both outcomes."""
    for happened in (True, False):
        db, fee = _owing_with_pending_fee(monkeypatch)
        _stripe().unreadable_after_delete = True
        if happened:
            _stripe().lose_delete_response = True
        else:
            _stripe().fail_delete = True
        with pytest.raises(dunning.CheckoutFeeUnavailable):
            _claim(db)
        assert _marker(db).startswith("claiming:"), happened  # not released
        _stripe().unreadable = _stripe().unreadable_after_delete = False
        _stripe().lose_delete_response = _stripe().fail_delete = False
        _abandon(db)
        again = _claim(db)
        assert again and again["deleted_item"], happened  # the fee still moves onto a session


def test_recovery_never_restores_the_item_while_the_session_is_payable(monkeypatch):
    """#960 round 8: the claim's own session could not be expired and still reads open: the item stays away."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    claim = _claim(db)
    _session("cs_orphan", claim=claim["token"])
    _abandon(db)

    def expire(session_id):
        raise ConnectionError("Stripe unreachable")

    monkeypatch.setattr(_stripe().checkout.sessions, "expire", expire)
    made = _stripe().items_made
    with pytest.raises(dunning.CheckoutFeeUnavailable):
        _claim(db)
    assert _stripe().items_made == made and _marker(db) == claim["token"]


def _undercharged_with_a_live_plan(monkeypatch, charged=2500, payment_status="paid"):
    """The old balance paid; the re-subscribe Checkout completed but charged only part of the fee (a customer
    coupon), leaving the barn with a live subscription and a fee still owed."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    asyncio.run(dunning.attach_checkout_fee(db, _claim(db), "cs_1"))
    _resubscribe(db)
    _paid(db, "sub_dunning_1")
    _session("cs_1", "complete", payment_status, fee_charged=charged)
    return db


def _pay_on_this_checkout(db, name):
    """The barn pays the old balance on its own invoice, then the next checkout claims the fee and pays what
    that session asks."""
    _paid(db, "sub_dunning_1")
    claim = _claim(db)
    assert claim, name
    owed = claim["line_item"]["price_data"]["unit_amount"]
    asyncio.run(dunning.attach_checkout_fee(db, claim, "cs_final"))
    _session("cs_final", "complete", "paid", fee_subtotal=owed, fee_charged=owed)
    return claim


@pytest.mark.parametrize("plan_row, fee_only", [
    ({"status": "canceled"}, False), ({"status": "active"}, True), (None, True),
    ({"status": "incomplete"}, True),      # behind Stripe until its update lands: a Checkout now would sell a second
    # A unit pin, not a state the product reaches: the session's live plan counts by this rule alone, here with a
    # row the barn-wide check (``_barn_has_live_plan``, same customer only) would pass over.
    ({"status": "active", "stripe_customer_id": "cus_another"}, True)])
def test_a_fee_left_by_a_checkout_goes_alone_only_while_that_checkouts_plan_stands(monkeypatch, plan_row, fee_only):
    """#960 finding 3 (CodeRabbit; lead, 13 Nov 2026). A completed Checkout charged part of the fee and created a
    plan. The claim took "that session has a subscription id" to mean the barn has a plan, and a session keeps that
    id after the plan ends: someone who pressed a plan button was sold only the fee, while the page said the fee
    comes with the plan. The plan counts while its row is live, or while it has no row yet (its webhook is late)."""
    db, _fee = _owing_with_pending_fee(monkeypatch)
    asyncio.run(dunning.attach_checkout_fee(db, _claim(db), "cs_1"))
    _session("cs_1", "complete", "paid", fee_charged=2500, subscription="sub_new")
    if plan_row:
        db.subscriptions.rows.append(_sub_row(stripe_subscription_id="sub_new", **plan_row))
    claim = _claim(db)
    assert claim["fee_only"] is fee_only and claim["line_item"]["price_data"]["unit_amount"] == 2500


def test_a_live_plan_pays_what_is_left_on_a_fee_only_checkout(monkeypatch):
    """#960 round 9: a barn with a live plan and a leftover fee pays it on a Checkout of its own, today, not on
    a renewal up to a year away, and no pending item is left behind."""
    db = _undercharged_with_a_live_plan(monkeypatch)
    made = _stripe().items_made
    claim = _claim(db)
    assert claim["fee_only"] is True and claim["line_item"]["price_data"]["unit_amount"] == 2500
    assert _stripe().items_made == made  # nothing pending on the customer
    asyncio.run(dunning.attach_checkout_fee(db, claim, "cs_2"))
    _session("cs_2", "complete", "paid", fee_subtotal=2500, fee_charged=2500)
    asyncio.run(dunning.record_fee_checkout_completed(db, "sub_dunning_1"))
    assert db.subscriptions.rows[0]["dunning_fee_paid_at"]
    assert db.barns.rows[0]["dunning_restricted"] is False


def test_a_pending_fee_with_a_live_plan_also_goes_fee_only(monkeypatch):
    db, fee = _owing_with_pending_fee(monkeypatch)
    _resubscribe(db)
    claim = _claim(db)
    assert claim["fee_only"] is True and fee not in _stripe().item_facts


def test_a_fee_only_checkout_settles_through_the_webhook_and_the_tick(monkeypatch):
    """Through process_event, checkout.session.completed with mode=payment; and with that webhook lost, the
    tick alone. Each uses the paid-in-full check with its amount: a short fee-only session settles nothing."""
    from routes.subscriptions_webhook_handlers import process_event

    for path, charged, settled in (("webhook", 2500, True), ("tick", 2500, True), ("webhook", 1000, False)):
        monkeypatch.setenv("FINANCE_FEATURES", "")
        _fake_stripe(monkeypatch)
        db = _event_db()
        db.subscriptions.rows[0].update(status="canceled", dunning_ended_owing=True, dunning_fee_invoice_item_id="ii_x",
                                        dunning_fee_checkout_session_id="cs_fee", dunning_fee_owed_cents=2500)
        _session("cs_fee", "complete", "paid", fee_subtotal=2500, fee_charged=charged)
        if path == "webhook":
            session = {"id": "cs_fee", "object": "checkout.session", "mode": "payment", "status": "complete",
                       "metadata": {"barn_id": "barn-dunning-1", "dunning_fee_for": "sub_dunning_1"}}
            _process(db, process_event, ("evt_fee_session", "checkout.session.completed", session))
        else:
            asyncio.run(dunning.run_dunning_tick(db))
        row = db.subscriptions.rows[0]
        assert (row["dunning_stage"] == dunning.STAGE_NONE) is settled, (path, charged)
        assert db.barns.rows[0]["dunning_restricted"] is not settled, (path, charged)


def test_only_a_live_stripe_plan_on_the_same_customer_counts(monkeypatch):
    """#960 round 9: free and comp rows, a row on another customer and a personal plan are no live plan; the
    barn gets the normal subscription checkout carrying the fee. A $ne on the id used to match null. A store
    plan is one (round 10): it can't sit beside a Stripe plan, whichever customer it was bought on."""
    rows = {"free": {"stripe_subscription_id": None, "status": "active"},
            "comp": {"stripe_subscription_id": None, "status": "active", "billing_provider": "comp"},
            "empty_id": {"stripe_subscription_id": "", "status": "active"},
            "other_customer": {"stripe_subscription_id": "sub_other", "status": "active", "stripe_customer_id": "cus_other"},
            "ended": {"stripe_subscription_id": "sub_gone", "status": "canceled"}}
    for name, row in rows.items():
        db, fee = _owing_with_pending_fee(monkeypatch)
        db.subscriptions.rows.append(_sub_row(**row))
        assert _claim(db)["fee_only"] is False, name
    db, fee = _owing_with_pending_fee(monkeypatch)
    _personal_plan(db, status="active")
    assert _claim(db)["fee_only"] is False
    for row in ({"stripe_subscription_id": "sub_live", "status": "past_due"},
                {"stripe_subscription_id": None, "stripe_customer_id": None, "status": "active", "billing_provider": "apple"},
                {"stripe_subscription_id": "sub_store", "stripe_customer_id": "cus_other", "status": "active",
                 "billing_provider": "google"}):
        db, fee = _owing_with_pending_fee(monkeypatch)
        db.subscriptions.rows.append(_sub_row(**row))
        assert _claim(db)["fee_only"] is True, row


def test_a_restored_item_is_found_by_its_token_after_the_key_has_expired(monkeypatch):
    """#960 round 9: Stripe replays a key for 24 hours and recovery waits for a later checkout. The release
    created the item, its response was lost and Stripe could not be asked; a day later recovery finds that
    item by the token in its metadata."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    claim = _claim(db)
    made = _stripe().items_made
    _stripe().lose_create_response = _stripe().blind_after_create = True
    asyncio.run(dunning.release_checkout_fee(db, claim, client=_stripe()))
    assert _marker(db) == claim["token"] and _stripe().items_made == made + 1
    _stripe().lose_create_response = _stripe().blind_after_create = _stripe().fail_list = False
    _stripe().keys.clear()  # more than 24 hours later
    _abandon(db)
    again = _claim(db)
    assert again and _stripe().items_made == made + 1


def test_an_item_a_renewal_billed_is_kept_and_never_made_again(monkeypatch):
    """#960 round 10 (a double charge): the release's item landed unknown to the row, and the live plan's renewal
    collected it. Recovery must find it though it is no longer pending, keep it and create nothing: the fee was
    paid on that invoice, and the barn must not be charged again."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    _resubscribe(db)
    claim = _claim(db)
    made = _stripe().items_made
    _stripe().lose_create_response = _stripe().blind_after_create = True
    asyncio.run(dunning.release_checkout_fee(db, claim, client=_stripe()))
    _stripe().lose_create_response = _stripe().blind_after_create = _stripe().fail_list = False
    item = next(i for i, facts in _stripe().item_facts.items()
                if facts["metadata"].get("dunning_fee_claim") == claim["token"])
    _invoice(db, "sub_new", "in_renewal")
    _stripe().invoice_facts["in_renewal"]["status"] = "paid"
    _stripe().item_facts[item]["invoice"] = "in_renewal"
    _stripe().keys.clear()  # more than 24 hours later
    _abandon(db)
    assert _claim(db) is None
    assert _stripe().items_made == made + 1 and item in _stripe().item_facts
    assert db.subscriptions.rows[0]["dunning_fee_invoice_item_id"] == item
    _paid(db, "sub_dunning_1")
    asyncio.run(dunning.run_dunning_tick(db))
    assert db.subscriptions.rows[0]["dunning_ended_owing"] is False


def test_a_key_still_in_use_is_left_for_later_never_replaced(monkeypatch):
    """#960 round 10: two restores on one key. The loser's 409 means the winner is still landing, so a fresh key
    would make a second item. It fails instead; once the winner lands the token finds its item."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    key = "claiming:same:restore"
    made = _stripe().items_made
    _stripe().in_flight.add(key)
    with pytest.raises(_KeyInUse):
        dunning._restore_fee_item(_stripe(), "cus_dunning_1", 5000, "usd", "claiming:same")
    assert _stripe().items_made == made
    _stripe().in_flight.clear()
    winner = _stripe().invoice_items.create(
        {"customer": "cus_dunning_1", "amount": 5000, "metadata": {"dunning_fee_claim": "claiming:same"}},
        options={"idempotency_key": key})
    assert dunning._restore_fee_item(_stripe(), "cus_dunning_1", 5000, "usd", "claiming:same")["id"] == winner["id"]
    assert _stripe().items_made == made + 1


def test_a_lost_connection_is_never_answered_with_a_fresh_key(monkeypatch):
    """#960 round 10: a create that may yet land. Only a replayed saved failure earns a new key."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    _stripe().fail_create_item = True
    keys = []
    create = _stripe().invoice_items.create

    def recording(params, options=None):
        keys.append(options["idempotency_key"])
        return create(params, options=options)

    _stripe().invoice_items.create = recording
    with pytest.raises(ConnectionError):
        dunning._restore_fee_item(_stripe(), "cus_dunning_1", 5000, "usd", "claiming:same")
    assert keys == ["claiming:same:restore"]


def _racing_recovery(monkeypatch, db, *, winner_item):
    """A second recovery lands while this one restores: it moves the row on, naming ``winner_item``."""
    restore = dunning._restore_fee_item

    def racing(*args):
        made = restore(*args)
        db.subscriptions.rows[0].update(dunning_fee_checkout_session_id=None,
                                        dunning_fee_invoice_item_id=winner_item or made["id"])
        return made

    monkeypatch.setattr(dunning, "_restore_fee_item", racing)


def test_a_lost_race_deletes_its_own_item_only(monkeypatch):
    """#960 round 10: this recovery made an item the row doesn't name: it must go, or a renewal bills it too."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    _claim(db)
    _abandon(db)
    made = _stripe().items_made
    _racing_recovery(monkeypatch, db, winner_item="ii_the_winners")
    with pytest.raises(dunning.CheckoutFeeUnavailable):
        _claim(db)
    assert f"ii_test_{made + 1}" not in _stripe().item_facts
    assert db.subscriptions.rows[0]["dunning_fee_invoice_item_id"] == "ii_the_winners"


def test_a_lost_race_keeps_the_item_the_winner_recorded(monkeypatch):
    """Racing on one key, both hold one item. Deleting it would leave the winner's row naming a deleted item,
    which reads as forgiven."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    _claim(db)
    _abandon(db)
    made = _stripe().items_made
    _racing_recovery(monkeypatch, db, winner_item=None)
    with pytest.raises(dunning.CheckoutFeeUnavailable):
        _claim(db)
    assert f"ii_test_{made + 1}" in _stripe().item_facts
    assert not any(c.get("kind") == "delete_item" and c["item"] == f"ii_test_{made + 1}" for c in _STATE["calls"])


def test_a_release_that_lost_its_claim_writes_nothing_and_removes_its_item(monkeypatch):
    """#960 round 10: the release shares recovery's one write, so it can't name an item on a row it lost."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    claim = _claim(db)
    made = _stripe().items_made
    _racing_recovery(monkeypatch, db, winner_item="ii_the_winners")
    asyncio.run(dunning.release_checkout_fee(db, claim, client=_stripe()))
    assert db.subscriptions.rows[0]["dunning_fee_invoice_item_id"] == "ii_the_winners"
    assert f"ii_test_{made + 1}" not in _stripe().item_facts


def test_a_poisoned_key_cannot_block_the_barn(monkeypatch):
    """#960 round 9: a key that replays a saved failure: the fee is checked by token, then a fresh key."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    claim = _claim(db)
    _stripe().poisoned.add(f"{claim['token']}:restore")
    made = _stripe().items_made
    asyncio.run(dunning.release_checkout_fee(db, claim, client=_stripe()))
    assert _stripe().items_made == made + 1 and _marker(db) is None


def test_a_stripe_error_anywhere_in_the_claim_is_try_again(monkeypatch):
    """#960 round 9: never a bare 500: the session read, its line items, and a recovery that cannot restore."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    asyncio.run(dunning.attach_checkout_fee(db, _claim(db), "cs_1"))
    _session("cs_1", "complete", "paid")
    _stripe().fail_lines = True
    with pytest.raises(dunning.CheckoutFeeUnavailable):
        _claim(db)
    _stripe().fail_lines = False
    _stripe().unreadable = True
    with pytest.raises(dunning.CheckoutFeeUnavailable):
        _claim(db)
    db, fee = _owing_with_pending_fee(monkeypatch)
    _claim(db)
    _abandon(db)
    _stripe().fail_create_item = True
    with pytest.raises(dunning.CheckoutFeeUnavailable):
        _claim(db)


def test_a_completed_session_awaiting_its_webhook_refuses_a_second_plan(monkeypatch):
    """#960 round 9: our rows do not show the plan yet, but the session does. Paid in full: a checkout now
    would sell a second plan, so it is refused until the webhook lands. Undercharged: fee-only."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    asyncio.run(dunning.attach_checkout_fee(db, _claim(db), "cs_1"))
    _session("cs_1", "complete", "paid", subscription="sub_unseen")
    with pytest.raises(dunning.CheckoutFeeUnavailable):
        _claim(db)
    db.subscriptions.rows.append(_sub_row(stripe_subscription_id="sub_unseen", status="active"))
    assert _claim(db) is None  # the webhook landed
    db, fee = _owing_with_pending_fee(monkeypatch)
    asyncio.run(dunning.attach_checkout_fee(db, _claim(db), "cs_1"))
    _session("cs_1", "complete", "paid", fee_charged=2000, subscription="sub_unseen")
    assert _claim(db)["fee_only"] is True


ORIGIN = "https://app.equine-sync.test/dashboard"
FEE_ROUTE = "/api/subscriptions/reinstatement-fee/checkout"


def _on_the_routes(monkeypatch, db, user=None):
    """The real subscription routes over this test's database and fake Stripe."""
    from tests.test_stripe_test_mode_activation_proof import _FakeDB as _EventDB, _client

    for name, collection in vars(_EventDB()).items():
        if not hasattr(db, name):
            setattr(db, name, collection)
    db.barns.rows[0].setdefault("stripe_customer_id", "cus_dunning_1")
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_activation_guard")
    monkeypatch.setenv("APP_BASE_URL", "https://app.equine-sync.test")
    monkeypatch.setenv("ALLOWED_BILLING_ORIGINS", "https://app.equine-sync.test")
    monkeypatch.setattr("routes.subscriptions.stripe_client", lambda api_key=None: _stripe())
    client, _ = _client(user or {"id": "owner-1", "barn_id": "barn-dunning-1", "role": "barn_owner"}, db)
    return client


def _plan_checkout(client):
    return client.post("/api/subscriptions/checkout", json={"plan_tier_code": "starter_barn", "billing_cycle": "monthly",
                                                            "origin_url": ORIGIN})


def _sessions_made():
    return [c["params"] for c in _STATE["calls"] if c["kind"] == "checkout_session"]


def _point_at_a_store_plan(db):
    db.subscriptions.rows.append(_sub_row(id="store_1", stripe_subscription_id=None, stripe_customer_id=None,
                                          status="active", billing_provider="apple", plan_tier_code="starter_barn"))
    db.barns.rows[0]["subscription_id"] = "store_1"


def _billed_on_invoice(db, fee, subscription_id, invoice_id, amount=6000):
    """A renewal or a later invoice pulled the pending fee item in, and the invoice stands open."""
    _invoice(db, subscription_id, invoice_id)
    url = f"https://invoice.invalid/{invoice_id}"
    _stripe().invoice_facts[invoice_id].update(amount_remaining=amount, hosted_invoice_url=url)
    db.subscription_invoices.rows[-1].update(amount_cents=amount, hosted_invoice_url=url)
    _stripe().item_facts[fee]["invoice"] = invoice_id


def _pay_as_the_page_does(client, db, name):
    """What a barn does on the page until nothing is left. Open invoices are paid on their links, and each needs
    one; then the control shown for the fee, whose session is paid in full. What the page shows has to be what
    each session charges. A plan bought along the way goes live before the next payment."""
    debt = client.get("/api/subscriptions/me").json()["debt"]
    assert debt["invoice_urls"] or not debt["balance_cents"], name
    for row in [row for row in db.subscription_invoices.rows if row.get("status") == "open"]:
        _paid(db, row["subscription_id"], invoice=row["stripe_invoice_id"])
    sessions = []
    while True:
        debt = client.get("/api/subscriptions/me").json().get("debt")
        if not debt or not debt["fee_cents"]:
            return sessions
        made = len(_sessions_made())
        if debt["fee_only"]:
            response = client.post(FEE_ROUTE, json={"origin_url": ORIGIN})
        else:
            response = _plan_checkout(client)
        assert response.status_code == 200, (name, response.text)
        params = _sessions_made()[made]
        charged = params["line_items"][-1]["price_data"]["unit_amount"]
        assert charged == debt["fee_next_cents"], name
        _session(response.json()["session_id"], "complete", "paid", fee_subtotal=charged, fee_charged=charged)
        sessions.append(params)
        if params["mode"] == "payment":
            asyncio.run(dunning.record_fee_checkout_completed(db, params["metadata"]["dunning_fee_for"]))
        else:
            asyncio.run(dunning.run_dunning_tick(db))
            if not any(row.get("stripe_subscription_id") == "sub_new" for row in db.subscriptions.rows):
                _resubscribe(db)


def test_every_state_a_barn_can_reach_ends_with_the_debt_settled(monkeypatch):
    """#960 rounds 9 and 10: from each state the fee can be in, the page's own control, through the real routes,
    leads to a paid fee for the amount it showed, and the old balance and that fee lift the barn."""
    def pending(db, fee):
        pass

    def live_plan(db, fee):
        _resubscribe(db)

    def expired(db, fee):
        asyncio.run(dunning.attach_checkout_fee(db, _claim(db), "cs_1"))
        _session("cs_1", "expired")

    def abandoned_open_session(db, fee):
        asyncio.run(dunning.attach_checkout_fee(db, _claim(db), "cs_1"))
        _session("cs_1")

    def undercharged_with_plan(db, fee):
        asyncio.run(dunning.attach_checkout_fee(db, _claim(db), "cs_1"))
        _session("cs_1", "complete", "paid", fee_charged=2500, subscription="sub_new")
        _resubscribe(db)

    def undercharged_plan_ended(db, fee):
        asyncio.run(dunning.attach_checkout_fee(db, _claim(db), "cs_1"))
        _session("cs_1", "complete", "paid", fee_charged=2500, subscription="sub_new")
        db.subscriptions.rows.append(_sub_row(stripe_subscription_id="sub_new", status="canceled"))

    def free_session_with_plan(db, fee):
        asyncio.run(dunning.attach_checkout_fee(db, _claim(db), "cs_1"))
        _session("cs_1", "complete", "no_payment_required", fee_charged=0, subscription="sub_new")
        _resubscribe(db)

    def abandoned_claim(db, fee):
        _claim(db)
        _abandon(db)

    def free_row(db, fee):
        db.subscriptions.rows.append(_sub_row(stripe_subscription_id=None, status="active"))

    def store_row(db, fee):
        _point_at_a_store_plan(db)

    def abandoned_undercharged_claim(db, fee):
        asyncio.run(dunning.attach_checkout_fee(db, _claim(db), "cs_1"))
        _session("cs_1", "complete", "paid", fee_charged=2500, subscription="sub_new")
        _resubscribe(db)
        _claim(db)
        _abandon(db)

    def billed_with_no_plan(db, fee):
        _billed_on_invoice(db, fee, "sub_dunning_1", "in_with_fee")

    def billed_on_the_live_plans_invoice(db, fee):
        _resubscribe(db)
        _billed_on_invoice(db, fee, "sub_new", "in_renewal")

    def _second_debt(db):
        item = _stripe().invoice_items.create({"customer": "cus_dunning_1", "amount": 5000})["id"]
        db.subscriptions.rows.append(_sub_row(stripe_subscription_id="sub_second", status="canceled", dunning_ended_owing=True,
                                              dunning_stage=dunning.STAGE_RESTRICTED, dunning_fee_invoice_item_id=item))

    def two_debts(db, fee):
        _second_debt(db)

    def two_debts_with_a_plan(db, fee):
        _resubscribe(db)
        _second_debt(db)

    states = (pending, live_plan, expired, abandoned_open_session, undercharged_with_plan, undercharged_plan_ended,
              free_session_with_plan, abandoned_claim, abandoned_undercharged_claim, free_row, store_row,
              billed_with_no_plan, billed_on_the_live_plans_invoice, two_debts, two_debts_with_a_plan)
    for state in states:
        db, fee = _owing_with_pending_fee(monkeypatch)
        state(db, fee)
        client = _on_the_routes(monkeypatch, db)
        sessions = _pay_as_the_page_does(client, db, state.__name__)
        assert len(sessions) == (2 if state in (two_debts, two_debts_with_a_plan) else
                                 0 if state in (billed_with_no_plan, billed_on_the_live_plans_invoice) else 1), state.__name__
        asyncio.run(dunning.run_dunning_tick(db))
        assert db.subscriptions.rows[0]["dunning_stage"] == dunning.STAGE_NONE, state.__name__
        assert not any(row.get("dunning_ended_owing") for row in db.subscriptions.rows), state.__name__
        assert db.barns.rows[0]["dunning_restricted"] is False, state.__name__
        assert "debt" not in client.get("/api/subscriptions/me").json(), state.__name__


def test_a_recovered_session_is_judged_on_what_it_was_to_charge(monkeypatch):
    """A claim for what was left created a session, then the process died; it completed paid in full for that
    amount. Recovery attaches it with that amount, so it reads as paid, not as undercharged."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    asyncio.run(dunning.attach_checkout_fee(db, _claim(db), "cs_1"))
    _session("cs_1", "complete", "paid", fee_charged=2000)
    claim = _claim(db)
    _session("cs_orphan", "complete", "paid", fee_subtotal=3000, fee_charged=3000, claim=claim["token"])
    _abandon(db)
    assert _claim(db) is None and _marker(db) == "cs_orphan"


def test_with_no_live_plan_the_next_checkout_carries_only_what_is_left(monkeypatch):
    db, fee = _owing_with_pending_fee(monkeypatch)
    asyncio.run(dunning.attach_checkout_fee(db, _claim(db), "cs_1"))
    _paid(db, "sub_dunning_1")
    _session("cs_1", "complete", "paid", fee_charged=2000)
    again = _claim(db)
    assert again["line_item"]["price_data"]["unit_amount"] == 3000
    asyncio.run(dunning.attach_checkout_fee(db, again, "cs_2"))
    _session("cs_2", "complete", "paid", fee_subtotal=3000, fee_charged=3000)
    asyncio.run(dunning.run_dunning_tick(db))
    assert db.barns.rows[0]["dunning_restricted"] is False


def test_a_renewal_carrying_the_metadata_does_not_pay_the_fee(monkeypatch):
    """Only the first invoice pays the fee: a paid renewal with a full fee line and the metadata does not."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    asyncio.run(dunning.record_invoice_paid(db, _first_invoice(billing_reason="subscription_cycle"),
                                            subscription_id="sub_new"))
    assert "dunning_fee_paid_at" not in db.subscriptions.rows[0]


def test_a_taxed_fee_paid_in_full_is_settled(monkeypatch):
    """With automatic tax the fee line's total includes tax; the fee is settled on its pre-tax amount."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    claim = _claim(db)
    asyncio.run(dunning.attach_checkout_fee(db, claim, "cs_1"))
    _paid(db, "sub_dunning_1")
    _session("cs_1", "complete", "paid", tax=413)
    asyncio.run(dunning.run_dunning_tick(db))
    assert db.barns.rows[0]["dunning_restricted"] is False


def _route_fake(calls, *, fail_delete=False, fail_create=False, crash_create=False, unlisted=False):
    """The activation-proof Checkout fake, plus the reads and writes the fee claim makes."""
    from tests.test_stripe_test_mode_activation_proof import _FakeStripeClient as _CheckoutFake

    class Fake(_CheckoutFake):
        def __init__(self, calls):
            super().__init__(calls)
            outer = self
            self.invoice_items = type("Items", (), {
                "retrieve": lambda _, item_id: {"id": item_id, "invoice": None},
                "delete": lambda _, item_id: outer._delete(item_id),
                "create": lambda _, params, options=None: outer._restore(params),
                "list": lambda _, params: _Listing([])})()
            self.prices = type("Prices", (), {"retrieve": lambda _, price_id: {"id": price_id, "tax_behavior": "exclusive"}})()
            self.subscriptions = type("Subscriptions", (), {"list": lambda _, params: _Listing([])})()

        def expire(self, session_id):
            self.calls.append({"kind": "expire_session", "session": session_id})
            return {"id": session_id, "status": "expired"}

        def list(self, params):
            # The customer's Checkout sessions (``checkout.sessions`` is this object), as a failed create's settle
            # step reads them. A create that fails here fails before anything is made, so there is none to find.
            self.calls.append({"kind": "list_sessions", "customer": params.get("customer")})
            if unlisted:
                raise ConnectionError("Stripe unreachable")
            return _Listing([])

        def create(self, params):
            if fail_create and "line_items" in params:
                import stripe
                raise stripe.error.APIConnectionError("Stripe unreachable")
            if crash_create and "line_items" in params:
                raise RuntimeError("unexpected")
            return super().create(params)

        def _restore(self, params):
            self.calls.append({"kind": "restore_item", "params": params})
            return {"id": "ii_restored"}

        def _delete(self, item_id):
            self.calls.append({"kind": "delete_item", "item": item_id})
            if fail_delete:
                raise ConnectionError("Stripe unreachable")
            return {"id": item_id, "deleted": True}

    return Fake(calls)


def _route_db():
    from tests.test_stripe_test_mode_activation_proof import _FakeDB as _EventDB

    db = _EventDB()
    db.users.rows.append({"id": "manager-1", "role": "barn_manager", "barn_id": "barn-stripe-proof"})
    db.subscriptions.rows.append(_sub_row(id="sub_old", stripe_subscription_id="sub_old", barn_id="barn-stripe-proof",
                                          owner_user_id="manager-1", status="canceled",
                                          dunning_stage=dunning.STAGE_RESTRICTED, dunning_ended_owing=True,
                                          dunning_fee_invoice_item_id="ii_old_fee"))
    return db


def _route_checkout(monkeypatch, calls, db, **fake):
    from tests.test_stripe_test_mode_activation_proof import _client

    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_activation_guard")
    monkeypatch.setenv("APP_BASE_URL", "https://app.equine-sync.test")
    monkeypatch.setenv("ALLOWED_BILLING_ORIGINS", "https://app.equine-sync.test")
    fake_stripe = _route_fake(calls, **fake)
    monkeypatch.setattr("routes.subscriptions.stripe_client", lambda api_key=None: fake_stripe)
    monkeypatch.setattr("core.dunning.stripe_client", lambda api_key=None, timeout=None: fake_stripe)
    client, _ = _client({"id": "manager-1", "barn_id": "barn-stripe-proof", "role": "barn_manager"}, db)
    return client.post("/api/subscriptions/checkout", json={
        "plan_tier_code": "starter_barn", "billing_cycle": "monthly",
        "origin_url": "https://app.equine-sync.test/dashboard"})


def test_the_checkout_route_adds_the_fee_line_and_names_the_old_subscription(monkeypatch):
    calls = []
    db = _route_db()
    response = _route_checkout(monkeypatch, calls, db)
    assert response.status_code == 200, response.text
    params = next(c for c in calls if c["kind"] == "checkout_session")["params"]
    assert params["line_items"][0] == {"price": "price_test_starter_monthly", "quantity": 1}
    assert params["line_items"][1]["price_data"]["unit_amount"] == dunning.REINSTATEMENT_FEE_CENTS
    assert params["metadata"]["dunning_fee_for"] == "sub_old"
    assert params["subscription_data"]["metadata"]["dunning_fee_for"] == "sub_old"
    assert "trial_period_days" not in params["subscription_data"]  # a re-subscribe has no trial
    assert params["allow_promotion_codes"] is False  # no promotion code can discount the fee
    assert params["metadata"]["dunning_fee_claim"].startswith("claiming:")  # recovery can find the session
    assert "dunning_fee_claim" not in params["subscription_data"]["metadata"]
    assert params["expires_at"] > datetime.now(timezone.utc).timestamp() + 30 * 60
    assert params["line_items"][1]["price_data"]["tax_behavior"] == "exclusive"  # taxed like the plan price
    assert db.subscriptions.rows[0]["dunning_fee_checkout_session_id"] == "cs_test_activation_proof"


def test_a_checkout_with_no_fee_keeps_promotion_codes(monkeypatch):
    calls = []
    db = _route_db()
    db.subscriptions.rows[0]["dunning_ended_owing"] = False
    response = _route_checkout(monkeypatch, calls, db)
    assert response.status_code == 200, response.text
    params = next(c for c in calls if c["kind"] == "checkout_session")["params"]
    assert params["allow_promotion_codes"] is True and len(params["line_items"]) == 1


def test_a_double_checkout_gets_one_fee_session_and_one_503(monkeypatch):
    """#960 re-review: the second tab arrives while the first is moving the fee: 503, no session."""
    calls = []
    db = _route_db()
    db.subscriptions.rows[0].update(dunning_fee_checkout_session_id="claiming:first-tab",
                                    dunning_fee_claimed_at=datetime.now(timezone.utc).isoformat())
    response = _route_checkout(monkeypatch, calls, db)
    assert response.status_code == 503, response.text
    assert not [c for c in calls if c["kind"] == "checkout_session"]


def test_the_checkout_route_puts_the_fee_back_when_the_session_fails(monkeypatch):
    calls = []
    db = _route_db()
    response = _route_checkout(monkeypatch, calls, db, fail_create=True)
    assert response.status_code == 502, response.text
    assert [c["kind"] for c in calls].count("restore_item") == 1
    row = db.subscriptions.rows[0]
    assert (row["dunning_fee_invoice_item_id"], row.get("dunning_fee_checkout_session_id")) == ("ii_restored", None)


def test_a_lost_attach_expires_the_session_and_hands_out_nothing(monkeypatch):
    calls = []
    db = _route_db()

    async def lost(db, claim, session_id):
        return False

    monkeypatch.setattr("core.dunning.attach_checkout_fee", lost)
    response = _route_checkout(monkeypatch, calls, db)
    assert response.status_code == 503, response.text
    assert [c for c in calls if c["kind"] == "expire_session"]


def test_the_checkout_route_opens_a_fee_only_session_for_a_barn_with_a_live_plan(monkeypatch):
    """#960 round 9: the existing button works and no second plan is sold: mode=payment, the fee line alone,
    the claim in its metadata, and back to the billing page."""
    calls = []
    db = _route_db()
    db.subscriptions.rows.append(_sub_row(id="sub_live", stripe_subscription_id="sub_live", barn_id="barn-stripe-proof",
                                          owner_user_id="manager-1", status="active"))
    response = _route_checkout(monkeypatch, calls, db)
    assert response.status_code == 200, response.text
    assert response.json()["fee_only"] is True and response.json()["url"]
    params = next(c for c in calls if c["kind"] == "checkout_session")["params"]
    assert params["mode"] == "payment" and "subscription_data" not in params
    assert len(params["line_items"]) == 1
    assert params["line_items"][0]["price_data"]["unit_amount"] == dunning.REINSTATEMENT_FEE_CENTS
    assert params["metadata"]["dunning_fee_for"] == "sub_old"
    assert params["metadata"]["dunning_fee_claim"].startswith("claiming:")
    assert params["success_url"].endswith("/billing/subscription?reinstatement=paid")
    assert params["allow_promotion_codes"] is False and params["expires_at"]
    # A refund or chargeback sees only the payment intent.
    assert params["payment_intent_data"]["metadata"] == {"barn_id": "barn-stripe-proof", "dunning_fee_for": "sub_old"}


def test_the_checkout_route_puts_the_fee_back_on_any_failure(monkeypatch):
    calls = []
    db = _route_db()
    response = _route_checkout(monkeypatch, calls, db, crash_create=True)
    assert response.status_code == 502, response.text
    assert db.subscriptions.rows[0]["dunning_fee_invoice_item_id"] == "ii_restored"


def test_the_checkout_route_opens_no_session_when_the_fee_cannot_move(monkeypatch):
    calls = []
    db = _route_db()
    response = _route_checkout(monkeypatch, calls, db, fail_delete=True)
    assert response.status_code == 503, response.text
    assert not [c for c in calls if c["kind"] == "checkout_session"]
    assert db.subscriptions.rows[0].get("dunning_fee_checkout_session_id") is None


def test_switched_off_a_new_subscription_that_does_not_hold_the_barn_lifts_nothing(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    _at(db, 0)
    _at(db, 61)
    _personal_plan(db, status="active")
    _at(db, 62, "active", sub="personal")  # a personal plan: the barn still points at its own subscription
    assert (db.barns.rows[0]["dunning_restricted"], db.barns.rows[0]["dunning_stage"]) == (True, dunning.STAGE_RESTRICTED)


def test_a_new_subscription_does_not_buy_the_barn_out_of_an_old_debt(monkeypatch):
    """#960 review: while the old subscription is still past due or unpaid, a new one lifts nothing; when
    the old one is paid in full, the barn is lifted although it now points at the new one."""
    _fake_stripe(monkeypatch)
    for switch in ("", "nonpayment_read_only"):
        for still in ("past_due", "unpaid"):
            monkeypatch.setenv("FINANCE_FEATURES", switch)
            db = _held()
            _at(db, 0)
            _at(db, 61)
            _at(db, 62, still)  # "unpaid": Stripe's retries ran out, still owed
            db.subscriptions.rows.append(_sub_row(stripe_subscription_id="sub_new", status="active"))
            db.barns.rows[0]["subscription_id"] = "sub_new"
            _at(db, 63, "active", sub="sub_new")
            assert db.barns.rows[0]["dunning_restricted"] is True, (switch, still)
            assert "dunning_restored" not in (db.subscriptions.rows[1].get("pending_emails") or [])
            _at(db, 64, "active")  # the old balance and fee are paid
            barn = db.barns.rows[0]
            assert (barn["dunning_restricted"], barn["dunning_stage"]) == (False, dunning.STAGE_NONE), (switch, still)


def test_a_re_subscribe_that_lifts_the_block_says_so(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    fee = _restricted_with_fee(db)
    _at(db, 62, "canceled")
    _resubscribe(db)
    _paid(db, "sub_new", fee)
    _paid(db, "sub_dunning_1")
    assert "dunning_restored" in db.subscriptions.rows[1]["pending_emails"]
    db.subscriptions.rows[1]["pending_emails"] = []  # the email went out
    _at(db, 64, "active", sub="sub_new")  # nothing left to lift: no second email
    _paid(db, "sub_dunning_1")
    assert "dunning_restored" not in db.subscriptions.rows[1]["pending_emails"]


# ---------------------------------------------------------------------------
# Round 10: races and the barn that keeps its plan
# ---------------------------------------------------------------------------

def test_a_claim_landing_while_stripe_is_read_lifts_nothing(monkeypatch):
    """#960 round 10: the balance is paid and the settle is reading Stripe when a checkout claims the fee and
    deletes its item, which then reads as forgiven. The settle sees the row has moved: no debt ended, no lift."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    _paid(db, "sub_dunning_1")
    read = dunning._list_invoices

    def racing(client, subscription_id):
        invoices = read(client, subscription_id)
        assert _claim(db)
        return invoices

    monkeypatch.setattr(dunning, "_list_invoices", racing)
    assert asyncio.run(dunning.settle_if_paid(db, "sub_dunning_1")) is False
    assert db.subscriptions.rows[0]["dunning_ended_owing"] is True
    assert db.subscriptions.rows[0]["dunning_stage"] != dunning.STAGE_NONE
    assert db.barns.rows[0]["dunning_restricted"] is True


def test_a_release_that_swapped_the_item_while_stripe_was_read_lifts_nothing(monkeypatch):
    """The claim came and went while the settle read Stripe: the marker is back as it was, but the row names a new
    item. The settle's read of the old one is stale."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    _paid(db, "sub_dunning_1")
    read = dunning._list_invoices

    def racing(client, subscription_id):
        invoices = read(client, subscription_id)
        asyncio.run(dunning.release_checkout_fee(db, _claim(db), client=_stripe()))
        return invoices

    monkeypatch.setattr(dunning, "_list_invoices", racing)
    assert asyncio.run(dunning.settle_if_paid(db, "sub_dunning_1")) is False
    assert db.subscriptions.rows[0]["dunning_ended_owing"] is True and db.barns.rows[0]["dunning_restricted"] is True


def test_a_second_debt_is_claimed_when_the_first_has_nothing_to_claim(monkeypatch):
    """#960 round 10: the first row's fee was paid on its session; the claim carries on to the next row, instead
    of the route opening a session with no fee."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    asyncio.run(dunning.attach_checkout_fee(db, _claim(db), "cs_1"))
    _session("cs_1", "complete", "paid")
    second = _stripe().invoice_items.create({"customer": "cus_dunning_1", "amount": 5000})["id"]
    db.subscriptions.rows.append(_sub_row(stripe_subscription_id="sub_second", status="canceled", dunning_ended_owing=True,
                                          dunning_fee_invoice_item_id=second))
    claim = _claim(db)
    assert claim and claim["subscription_id"] == "sub_second"


def test_a_session_paid_in_full_is_recorded_whichever_webhook_is_late(monkeypatch):
    """#960 round 10 (2B): a paid fee-only session has no subscription to look for. The next checkout records
    the fee from the session, and with the webhook lost a barn with a balance left is told so, not asked to retry."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    _resubscribe(db)
    asyncio.run(dunning.attach_checkout_fee(db, _claim(db), "cs_fee_only"))
    _session("cs_fee_only", "complete", "paid")
    assert _claim(db) is None
    assert db.subscriptions.rows[0]["dunning_fee_paid_at"]
    db.subscription_invoices.rows[0]["amount_cents"] = 12000
    client = _on_the_routes(monkeypatch, db)
    response = _plan_checkout(client)
    assert response.status_code == 409 and "$120.00" in response.json()["detail"]
    assert _sessions_made() == []


def test_a_short_session_is_not_recorded_as_paid(monkeypatch):
    db, fee = _owing_with_pending_fee(monkeypatch)
    asyncio.run(dunning.attach_checkout_fee(db, _claim(db), "cs_1"))
    _session("cs_1", "complete", "paid", fee_charged=2500)
    assert _claim(db)
    assert not db.subscriptions.rows[0].get("dunning_fee_paid_at")


def test_a_debt_and_a_live_plan_refuse_a_second_plan_and_say_what_is_owed(monkeypatch):
    """#960 round 10 (2A): the fee is paid, an old invoice is open, a plan is live. Nothing to claim is no licence
    to sell a plan: the refusal names the amount and no session opens."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    _resubscribe(db)
    db.subscriptions.rows[0]["dunning_fee_paid_at"] = "2026-11-03T00:00:00+00:00"
    db.subscription_invoices.rows[0].update(amount_cents=12000, hosted_invoice_url="https://invoice.invalid/1")
    client = _on_the_routes(monkeypatch, db)
    response = _plan_checkout(client)
    assert response.status_code == 409
    assert response.json()["detail"] == ("Your previous subscription still owes $120.00. "
                                         "Pay it on this page before changing your plan.")
    assert _sessions_made() == []
    debt = client.get("/api/subscriptions/me").json()["debt"]
    assert debt == {"fee_cents": 0, "fee_next_cents": 0, "fee_confirmed": True, "balance_cents": 12000,
                    "invoice_urls": ["https://invoice.invalid/1"], "fee_only": True, "tax_at_checkout": False,
                    "fee_billed_elsewhere": False}


def test_with_no_live_plan_a_paid_fee_and_an_open_invoice_may_still_buy_a_plan(monkeypatch):
    """The refusal is for a second plan. A barn with none re-subscribes as before; that still lifts nothing."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    db.subscriptions.rows[0]["dunning_fee_paid_at"] = "2026-11-03T00:00:00+00:00"
    response = _plan_checkout(_on_the_routes(monkeypatch, db))
    assert response.status_code == 200, response.text
    assert _sessions_made()[0]["mode"] == "subscription"


def test_the_refusal_says_so_when_everything_is_paid_and_only_the_settle_is_left(monkeypatch):
    assert "previous subscription" in dunning.debt_refusal({"fee_cents": 0, "balance_cents": 0})
    assert "$" not in dunning.debt_refusal({"fee_cents": 0, "balance_cents": 0})


def test_the_page_shows_what_a_session_left_of_the_fee_not_the_whole_fee(monkeypatch):
    """A Checkout charged $25 of it: the page says $25, and it's what the next Checkout charges."""
    db = _undercharged_with_a_live_plan(monkeypatch)
    client = _on_the_routes(monkeypatch, db)
    assert client.get("/api/subscriptions/me").json()["debt"]["fee_cents"] == 2500


def test_a_paid_session_shows_no_fee_before_its_webhook(monkeypatch):
    db, fee = _owing_with_pending_fee(monkeypatch)
    _resubscribe(db)
    asyncio.run(dunning.attach_checkout_fee(db, _claim(db), "cs_fee_only"))
    _session("cs_fee_only", "complete", "paid")
    client = _on_the_routes(monkeypatch, db)
    assert client.get("/api/subscriptions/me").json()["debt"]["fee_cents"] == 0


def test_a_fee_stripe_cannot_read_shows_the_amount_on_record(monkeypatch):
    db, fee = _owing_with_pending_fee(monkeypatch)
    asyncio.run(dunning.attach_checkout_fee(db, _claim(db), "cs_1"))
    _session("cs_1", "complete", "paid", fee_charged=2500)
    client = _on_the_routes(monkeypatch, db)
    _stripe().unreadable = True
    assert client.get("/api/subscriptions/me").json()["debt"]["fee_cents"] == dunning.REINSTATEMENT_FEE_CENTS


def test_only_who_may_bill_the_barn_sees_its_debt(monkeypatch):
    """A manager on someone else's personal workspace may read its plan, and may not bill it."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    db.barns.rows[0].update(account_type="individual_owner", owner_user_id="someone-else")
    manager = {"id": "manager-2", "barn_id": "barn-dunning-1", "role": "barn_manager"}
    response = _on_the_routes(monkeypatch, db, manager).get("/api/subscriptions/me")
    assert response.status_code == 200 and "debt" not in response.json()


def test_a_barn_that_owes_nothing_gets_no_debt_key(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    assert "debt" not in _on_the_routes(monkeypatch, db).get("/api/subscriptions/me").json()


def test_the_fee_route_sells_the_fee_and_nothing_else(monkeypatch):
    """#960 round 10: the button's own route. The fee alone, on the debt's customer, tied back for a refund, and
    back to the billing page saying it was paid."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    _resubscribe(db)
    response = _on_the_routes(monkeypatch, db).post(FEE_ROUTE, json={"origin_url": ORIGIN})
    assert response.status_code == 200, response.text
    params = _sessions_made()[0]
    assert params["mode"] == "payment" and "subscription_data" not in params and len(params["line_items"]) == 1
    assert params["line_items"][0]["price_data"]["unit_amount"] == dunning.REINSTATEMENT_FEE_CENTS
    assert params["line_items"][0]["price_data"]["tax_behavior"] == "exclusive"
    assert params["customer"] == "cus_dunning_1"
    assert params["payment_intent_data"]["metadata"] == {"barn_id": "barn-dunning-1", "dunning_fee_for": "sub_dunning_1"}
    assert params["metadata"]["dunning_fee_claim"].startswith("claiming:")
    assert params["success_url"] == "https://app.equine-sync.test/billing/subscription?reinstatement=paid"
    assert params["allow_promotion_codes"] is False
    assert _marker(db) == response.json()["session_id"]


def test_the_fee_only_session_is_taxed_like_a_plan_session(monkeypatch):
    """With live automatic tax on, a fee-only session asks for it the way a plan session does; on either route."""
    monkeypatch.setenv("STRIPE_LIVE_AUTOMATIC_TAX_ENABLED", "true")
    monkeypatch.setattr("routes.subscriptions._require_stripe_session_guard", lambda kind: True)
    for route in ("fee", "plan"):
        db, fee = _owing_with_pending_fee(monkeypatch)
        _resubscribe(db)
        client = _on_the_routes(monkeypatch, db)
        response = client.post(FEE_ROUTE, json={"origin_url": ORIGIN}) if route == "fee" else _plan_checkout(client)
        assert response.status_code == 200, (route, response.text)
        params = _sessions_made()[-1]
        assert params["mode"] == "payment", route
        assert params["automatic_tax"] == {"enabled": True} and params["billing_address_collection"] == "required", route


def test_the_fee_route_puts_the_fee_back_if_the_tax_read_fails(monkeypatch):
    db, fee = _owing_with_pending_fee(monkeypatch)
    _resubscribe(db)
    client = _on_the_routes(monkeypatch, db)

    def unreadable(price_id):
        raise ConnectionError("Stripe unreachable")

    _stripe().prices.retrieve = unreadable
    response = client.post(FEE_ROUTE, json={"origin_url": ORIGIN})
    assert response.status_code == 503 and _sessions_made() == [] and _marker(db) is None


def test_the_fee_route_puts_the_fee_back_if_the_session_fails(monkeypatch):
    db, fee = _owing_with_pending_fee(monkeypatch)
    _resubscribe(db)
    client = _on_the_routes(monkeypatch, db)

    def down(params):
        raise ConnectionError("Stripe unreachable")

    _stripe().checkout.sessions.create = down
    response = client.post(FEE_ROUTE, json={"origin_url": ORIGIN})
    assert response.status_code == 502 and _marker(db) is None


def test_the_fee_route_never_opens_a_plan_for_a_barn_with_none(monkeypatch):
    """Its fee goes on the plan they choose; this route puts it back and sells nothing."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    response = _on_the_routes(monkeypatch, db).post(FEE_ROUTE, json={"origin_url": ORIGIN})
    assert response.status_code == 409 and "choose a plan" in response.json()["detail"]
    assert _sessions_made() == [] and _marker(db) is None
    assert db.subscriptions.rows[0]["dunning_fee_invoice_item_id"] in _stripe().item_facts


def test_the_fee_route_with_nothing_left_to_pay_refuses(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    response = _on_the_routes(monkeypatch, db).post(FEE_ROUTE, json={"origin_url": ORIGIN})
    assert response.status_code == 409 and _sessions_made() == []


def test_the_fee_route_is_try_again_while_another_checkout_holds_the_fee(monkeypatch):
    db, fee = _owing_with_pending_fee(monkeypatch)
    _resubscribe(db)
    _claim(db)
    response = _on_the_routes(monkeypatch, db).post(FEE_ROUTE, json={"origin_url": ORIGIN})
    assert response.status_code == 503 and "Nothing was charged" in response.json()["detail"]


@pytest.mark.parametrize("user, status", [
    ({"id": "rider-1", "barn_id": "barn-dunning-1", "role": "rider"}, 403),                           # no age on record
    ({"id": "trainer-9", "barn_id": "barn-dunning-1", "role": "trainer", "minor_status": "adult"}, 409),
    ({"id": "groom-9", "barn_id": "barn-dunning-1", "role": "groom", "minor_status": "adult"}, 409),
], ids=["rider with no age", "trainer", "groom"])
def test_the_fee_route_never_sells_the_barns_fee_to_someone_who_does_not_manage_it(monkeypatch, user, status):
    """They are answered for their own account, which owes nothing: the barn's fee is not offered, claimed or sold."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    _resubscribe(db)
    response = _on_the_routes(monkeypatch, db, user).post(FEE_ROUTE, json={"origin_url": ORIGIN})
    assert response.status_code == status and _sessions_made() == [] and _marker(db) is None
    assert db.subscriptions.rows[0]["dunning_fee_invoice_item_id"] == fee


def _their_own_plan_owes(monkeypatch, role, standing_in="barn-facility"):
    """The same debt on a person's OWN account: a plan of theirs was restricted and cancelled owing its fee, and they
    hold a live plan again. They stand in a facility, which has a Stripe customer of its own."""
    from core.billing_workspace import personal_workspace_id

    db, fee = _owing_with_pending_fee(monkeypatch)
    _resubscribe(db)
    person = {"id": "owner-1", "role": role, "barn_id": standing_in, "minor_status": "adult"}
    own = personal_workspace_id(person)
    for collection in vars(db).values():
        for row in getattr(collection, "rows", []):
            for key, value in list(row.items()):
                if value == "barn-dunning-1":
                    row[key] = own
    db.barns.rows[0].update(owner_user_id="owner-1", billing_scope="standalone_individual_owner",
                            account_type="individual_owner")
    db.users.rows[0].update(role=role, barn_id=standing_in)
    # With an _id, as a stored row has: the shared-customer rule projects only that, and a row without one would
    # read as "no such row" in this stand-in.
    db.barns.rows.append({"_id": "row-facility", "id": standing_in, "status": "active", "stripe_customer_id": "cus_facility"})
    db.barn = type(db.barns)([])   # the older barn-profile collection, which the own-account view also reads
    return db, person, own, fee


@pytest.mark.parametrize("role", ["trainer", "service_provider", "rider", "horse_owner", "groom"])
def test_a_person_sees_and_pays_the_fee_on_their_own_plan_from_inside_a_facility(monkeypatch, role):
    """Lead, 13 Nov 2026: a personal plan can end owing a fee like any other (dunning has no exemption for one on
    its buyer's own account), so whoever owes must be able to see it and pay it. Before this the fee route resolved
    the facility they stand in and answered 403, while GET /subscriptions/me showed them the debt."""
    db, person, own, fee = _their_own_plan_owes(monkeypatch, role)
    client = _on_the_routes(monkeypatch, db, person)
    seen = client.get("/api/subscriptions/me").json()
    assert seen["barn_id"] == own and seen["debt"]["fee_only"] is True
    assert seen["debt"]["fee_next_cents"] == dunning.REINSTATEMENT_FEE_CENTS
    response = client.post(FEE_ROUTE, json={"origin_url": ORIGIN})
    assert response.status_code == 200, response.text
    params = _sessions_made()[0]
    assert params["mode"] == "payment" and len(params["line_items"]) == 1
    # Their own account's customer and debt, never the facility's.
    assert params["customer"] == "cus_dunning_1"
    assert params["payment_intent_data"]["metadata"] == {"barn_id": own, "dunning_fee_for": "sub_dunning_1"}
    assert params["metadata"]["barn_id"] == own and params["metadata"]["owner_user_id"] == "owner-1"
    assert params["success_url"].endswith("/billing/subscription?reinstatement=paid")   # their only balance card


def test_the_fee_on_a_persons_own_plan_is_not_sold_on_a_customer_another_account_holds(monkeypatch):
    """CodeRabbit, #960: the Checkout opens on the customer the ended plan's row carries, and an old personal plan
    row can carry a barn's. As at the portal, that is refused; nothing is sold and the fee goes back."""
    db, person, own, fee = _their_own_plan_owes(monkeypatch, "trainer")
    db.barns.rows[-1]["stripe_customer_id"] = "cus_dunning_1"      # the facility's row holds the same customer
    response = _on_the_routes(monkeypatch, db, person).post(FEE_ROUTE, json={"origin_url": ORIGIN})
    assert response.status_code == 409 and response.json()["detail"]["code"] == "billing_customer_shared"
    assert _sessions_made() == [] and _marker(db) is None
    assert db.subscriptions.rows[0]["dunning_fee_invoice_item_id"] in _stripe().item_facts   # still owed, still payable


def test_the_plan_checkouts_fee_only_branch_is_not_opened_on_a_customer_another_account_holds(monkeypatch):
    """CodeRabbit, #960: the plan checkout goes fee-only when the account already has a live plan, and that Checkout
    opens on the ended plan's customer too. The same refusal as the fee route, before any session."""
    db, person, own, fee = _their_own_plan_owes(monkeypatch, "trainer")
    db.barns.rows[-1]["stripe_customer_id"] = "cus_dunning_1"
    client = _on_the_routes(monkeypatch, db, person)
    db.plans.rows.append({"tier_code": "trainer_no_lesson", "active": True, "monthly_price_cents": 5999,
                          "stripe_price_id_monthly": "price_test_trainer_monthly"})
    response = client.post("/api/subscriptions/checkout", json={"plan_tier_code": "trainer_no_lesson",
                                                                "billing_cycle": "monthly", "origin_url": ORIGIN})
    assert response.status_code == 409 and response.json()["detail"]["code"] == "billing_customer_shared", response.text
    assert _sessions_made() == [] and _marker(db) is None
    # With the customer theirs alone, the same request opens the fee-only Checkout.
    db.barns.rows[-1]["stripe_customer_id"] = "cus_facility"
    allowed = client.post("/api/subscriptions/checkout", json={"plan_tier_code": "trainer_no_lesson",
                                                               "billing_cycle": "monthly", "origin_url": ORIGIN})
    assert allowed.status_code == 200 and allowed.json()["fee_only"] is True, allowed.text


def test_an_active_status_that_arrives_for_an_ended_debt_does_not_clear_its_clock(monkeypatch):
    """CodeRabbit, #960. The update handler's guarded write refuses a non-ended update on an ended row, but a delete
    can land between that write and the dunning sync, which was then called with the event's "active". Recovery is
    judged with the stored status: an ended row keeps its stage and the clock the cancellation left running."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    _restricted_with_fee(db)
    _at(db, 62, "canceled")
    debt = db.subscriptions.rows[0]
    clock = debt["dunning_started_at"]
    assert debt["dunning_ended_owing"] is True and clock
    result = asyncio.run(dunning.sync_dunning_state(db, subscription_id="sub_dunning_1", status="active",
                                                    now=START + timedelta(days=63)))
    assert result["changed"] is False
    assert (debt["dunning_stage"], debt["dunning_started_at"], debt["dunning_ended_owing"]) == (
        dunning.STAGE_RESTRICTED, clock, True)
    assert db.barns.rows[0]["dunning_restricted"] is True
    assert "dunning_restored" not in (debt.get("pending_emails") or [])


def test_a_barns_own_debt_is_found_behind_any_number_of_personal_plans_attached_to_it(monkeypatch):
    """CodeRabbit, #960: the search stopped at 20 rows. Personal plans attached to a facility never count as its
    debt, so 20 of them ahead of the barn's own owing plan hid it, and a newer plan would have lifted the barn."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    for index in range(25):   # their buyers have no user row: personal, by _bills_barn
        db.subscriptions.rows.insert(0, _sub_row(stripe_subscription_id=f"sub_personal_{index}", status="canceled",
                                                 owner_user_id=f"gone-{index}", dunning_ended_owing=True))
    db.subscriptions.rows[-1].update(dunning_ended_owing=True, status="canceled")
    assert asyncio.run(dunning._still_owed_elsewhere(db, "barn-dunning-1", "sub_new")) is True
    db.subscriptions.rows[-1]["dunning_ended_owing"] = False
    assert asyncio.run(dunning._still_owed_elsewhere(db, "barn-dunning-1", "sub_new")) is False


def test_a_manager_pays_the_fee_on_their_own_plan_only_by_asking_for_it(monkeypatch):
    """Like the portal: with no scope a manager's request is the barn's, which here owes nothing; "own" is theirs."""
    db, person, own, fee = _their_own_plan_owes(monkeypatch, "barn_manager")
    client = _on_the_routes(monkeypatch, db, person)
    assert "debt" not in client.get("/api/subscriptions/me").json()
    assert client.get("/api/subscriptions/me", params={"scope": "own"}).json()["debt"]["fee_only"] is True
    barns = client.post(FEE_ROUTE, json={"origin_url": ORIGIN})
    assert barns.status_code == 409 and _sessions_made() == [] and _marker(db) is None
    mistyped = client.post(FEE_ROUTE, json={"origin_url": ORIGIN, "scope": "barn"})
    assert mistyped.status_code == 422 and _sessions_made() == [] and _marker(db) is None
    theirs = client.post(FEE_ROUTE, json={"origin_url": ORIGIN, "scope": "own"})
    assert theirs.status_code == 200, theirs.text
    assert _sessions_made()[0]["payment_intent_data"]["metadata"]["barn_id"] == own
    # The page they return to shows the barn's balance too: the return says which one was paid.
    assert _sessions_made()[0]["success_url"].endswith("/billing/subscription?reinstatement=paid&scope=own")


def test_the_fee_route_refuses_a_minor_and_a_bad_origin(monkeypatch):
    db, fee = _owing_with_pending_fee(monkeypatch)
    _resubscribe(db)
    client = _on_the_routes(monkeypatch, db)
    assert client.post(FEE_ROUTE, json={"origin_url": "https://elsewhere.invalid"}).status_code == 400
    minor = {"id": "owner-1", "barn_id": "barn-dunning-1", "role": "barn_owner", "minor_status": "minor_13_to_17"}
    assert _on_the_routes(monkeypatch, db, minor).post(FEE_ROUTE, json={"origin_url": ORIGIN}).status_code == 403
    assert _sessions_made() == []


def test_a_store_plan_is_no_conflict_for_the_fee_on_either_route(monkeypatch):
    """#960 round 10 (R3): a fee-only Checkout sells no plan, so a barn on a store plan can pay its debt."""
    for route in ("fee", "plan"):
        db, fee = _owing_with_pending_fee(monkeypatch)
        _point_at_a_store_plan(db)
        client = _on_the_routes(monkeypatch, db)
        assert client.get("/api/subscriptions/me").json()["debt"]["fee_only"] is True
        response = client.post(FEE_ROUTE, json={"origin_url": ORIGIN}) if route == "fee" else _plan_checkout(client)
        assert response.status_code == 200, (route, response.text)
        params = [p for p in _sessions_made()][-1]
        assert params["mode"] == "payment" and len(params["line_items"]) == 1, route


def test_a_store_plan_with_no_fee_keeps_the_conflict_and_makes_no_customer(monkeypatch):
    """The one-source rule stands for everything else, and refuses before any Stripe call."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    db.subscriptions.rows[0].update(status="canceled")
    _point_at_a_store_plan(db)
    response = _plan_checkout(_on_the_routes(monkeypatch, db))
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "subscription_source_conflict" and _sessions_made() == []


def test_a_store_conflict_with_a_paid_fee_is_still_a_conflict(monkeypatch):
    db, fee = _owing_with_pending_fee(monkeypatch)
    _point_at_a_store_plan(db)
    db.subscriptions.rows[0]["dunning_fee_paid_at"] = "2026-11-03T00:00:00+00:00"
    response = _plan_checkout(_on_the_routes(monkeypatch, db))
    assert response.status_code == 409 and response.json()["detail"]["code"] == "subscription_source_conflict"


def test_a_conflict_that_turns_out_not_to_be_fee_only_sells_no_plan(monkeypatch):
    """A personal store plan on the facility isn't the barn's own, so the fee would ride a plan: the conflict
    stands, and the fee goes back."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    _point_at_a_store_plan(db)
    db.subscriptions.rows[-1].update(dunning_billing_decided_at="2026-11-03T00:00:00+00:00", dunning_billing_barn_id=None)
    response = _plan_checkout(_on_the_routes(monkeypatch, db))
    assert response.status_code == 409 and response.json()["detail"]["code"] == "subscription_source_conflict"
    assert _sessions_made() == [] and _marker(db) is None


def test_a_subscription_session_carrying_the_fee_is_not_a_fee_only_session(monkeypatch):
    """The handler's guard is both halves: a subscription-mode session with this metadata and a real subscription
    provisions its plan, and its fee is decided on the first invoice."""
    from routes import subscriptions_webhook_handlers as handlers

    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    called = []

    async def recording(db, subscription_id, **kwargs):
        called.append(subscription_id)

    monkeypatch.setattr(dunning, "record_fee_checkout_completed", recording)
    db = _event_db()
    metadata = {"barn_id": "barn-dunning-1", "dunning_fee_for": "sub_dunning_1", "owner_user_id": "owner-1",
                "plan_tier_code": "starter_barn", "billing_cycle": "monthly"}
    monkeypatch.setattr(handlers, "_retrieve_stripe_subscription", lambda subscription_id: {
        "id": subscription_id, "status": "active", "customer": "cus_dunning_1", "metadata": metadata,
        "items": {"data": [{"price": {"id": "price_test_starter_monthly"}}]}})
    session = {"id": "cs_plan", "object": "checkout.session", "mode": "subscription", "status": "complete",
               "subscription": "sub_new", "customer": "cus_dunning_1", "metadata": metadata}
    _process(db, handlers.process_event, ("evt_plan_session", "checkout.session.completed", session))
    assert called == []
    assert any(row.get("stripe_subscription_id") == "sub_new" for row in db.subscriptions.rows)
    session = {"id": "cs_fee", "object": "checkout.session", "mode": "payment", "status": "complete", "metadata": metadata}
    _process(db, handlers.process_event, ("evt_fee_session", "checkout.session.completed", session))
    assert called == ["sub_dunning_1"]


def _fee_event_db(monkeypatch):
    from routes.subscriptions_webhook_handlers import process_event

    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _event_db()
    db.subscriptions.rows[0].update(status="canceled", dunning_ended_owing=True, dunning_fee_checkout_session_id="cs_fee")
    _session("cs_fee", "complete", "paid")
    ledger, insert = db.subscription_payment_ledger, db.subscription_payment_ledger.insert_one

    async def unique_id(doc):  # the ledger's replay safety is Mongo's unique _id, which the fake doesn't have
        if any(row["_id"] == doc["_id"] for row in ledger.rows):
            raise DuplicateKeyError("duplicate key")
        await insert(doc)

    ledger.insert_one = unique_id
    return db, process_event


FEE_SESSION = {"id": "cs_fee", "object": "checkout.session", "mode": "payment", "status": "complete", "payment_intent": "pi_fee",
               "payment_status": "paid", "amount_total": 5000, "currency": "usd", "metadata": {"barn_id": "barn-dunning-1", "dunning_fee_for": "sub_dunning_1"}}
FEE_METADATA = {"barn_id": "barn-dunning-1", "dunning_fee_for": "sub_dunning_1"}


def _ledger(db):
    return {row["kind"]: row for row in db.subscription_payment_ledger.rows}


def test_a_fee_only_refund_reaches_the_ledger_and_restricts_nothing(monkeypatch):
    """#960 round 10: tied back by the payment row. Recording it never re-restricts: that's the founder's call."""
    db, process_event = _fee_event_db(monkeypatch)
    _process(db, process_event, ("evt_fee", "checkout.session.completed", FEE_SESSION))
    payment = db.payments.rows[0]
    assert (payment["dunning_fee_for"], payment["barn_id"], payment["amount_cents"]) == ("sub_dunning_1", "barn-dunning-1", 5000)
    restricted = db.barns.rows[0]["dunning_restricted"]
    charge = {"id": "ch_fee", "object": "charge", "payment_intent": "pi_fee", "amount_refunded": 5000, "metadata": {}}
    _process(db, process_event, ("evt_refund", "charge.refunded", charge))
    row = _ledger(db)["refunded"]
    assert (row["account_id"], row["amount_cents"], row["refs"]["dunning_fee_for"]) == ("barn-dunning-1", 5000, "sub_dunning_1")
    assert db.payments.rows[0]["stripe_amount_refunded_cents"] == 5000
    assert db.barns.rows[0]["dunning_restricted"] is restricted


def test_a_fee_only_refund_is_tied_back_by_the_charge_with_no_payment_row(monkeypatch):
    """The completed webhook was lost (the tick settled it): the charge's metadata, copied from the payment
    intent, ties it back."""
    db, process_event = _fee_event_db(monkeypatch)
    charge = {"id": "ch_fee", "object": "charge", "payment_intent": "pi_fee", "amount_refunded": 5000, "metadata": FEE_METADATA}
    _process(db, process_event, ("evt_refund", "charge.refunded", charge))
    assert _ledger(db)["refunded"]["account_id"] == "barn-dunning-1"


def test_a_fee_only_chargeback_reaches_the_ledger_opening_and_closing(monkeypatch):
    db, process_event = _fee_event_db(monkeypatch)
    _process(db, process_event, ("evt_fee", "checkout.session.completed", FEE_SESSION))
    dispute = {"id": "dp_fee", "object": "dispute", "payment_intent": "pi_fee", "amount": 5000, "status": "needs_response",
               "reason": "fraudulent"}
    _process(db, process_event, ("evt_dispute", "charge.dispute.created", dispute),
             ("evt_closed", "charge.dispute.closed", {**dispute, "status": "lost"}))
    ledger = _ledger(db)
    assert ledger["disputed"]["refs"]["dunning_fee_for"] == "sub_dunning_1"
    assert ledger["dispute_closed"]["refs"]["status"] == "lost"
    assert db.payments.rows[0]["stripe_dispute_status"] == "lost"


def test_a_fee_only_chargeback_with_no_payment_row_is_read_from_the_payment_intent(monkeypatch):
    """A dispute carries no metadata of its own."""
    from routes import subscriptions_webhook_handlers as handlers

    db, process_event = _fee_event_db(monkeypatch)
    monkeypatch.setattr(handlers, "_read_fee_payment_intent", lambda pi_id: {"id": pi_id, "metadata": FEE_METADATA})
    dispute = {"id": "dp_fee", "object": "dispute", "payment_intent": "pi_fee", "amount": 5000, "status": "needs_response"}
    _process(db, process_event, ("evt_dispute", "charge.dispute.created", dispute))
    assert _ledger(db)["disputed"]["account_id"] == "barn-dunning-1"


def test_a_real_stripe_payment_intent_is_read_as_stripe_returns_it(monkeypatch):
    """StripeObject has no .get in this SDK: a dict-shaped fake alone would hide that."""
    import stripe
    from routes import subscriptions_webhook_handlers as handlers

    db, process_event = _fee_event_db(monkeypatch)
    intent = stripe.StripeObject.construct_from({"id": "pi_fee", "metadata": FEE_METADATA}, "sk_test_x")
    monkeypatch.setattr(handlers, "_read_fee_payment_intent", lambda pi_id: intent)
    assert asyncio.run(handlers._reinstatement_fee_payment(db, "pi_fee", None)) == ("barn-dunning-1", "sub_dunning_1")


def test_a_charge_that_is_not_a_fee_stays_out_of_the_ledger(monkeypatch):
    from routes import subscriptions_webhook_handlers as handlers

    db, process_event = _fee_event_db(monkeypatch)
    monkeypatch.setattr(handlers, "_read_fee_payment_intent", lambda pi_id: {"id": pi_id, "metadata": {}})
    dispute = {"id": "dp_other", "object": "dispute", "payment_intent": "pi_other", "amount": 900, "status": "needs_response"}
    # A package or barn-invoice charge can carry a barn id too: that alone doesn't make it a fee.
    charge = {"id": "ch_other", "object": "charge", "payment_intent": "pi_other", "amount_refunded": 900,
              "metadata": {"barn_id": "barn-dunning-1"}}
    _process(db, process_event, ("evt_dispute", "charge.dispute.created", dispute), ("evt_refund", "charge.refunded", charge))
    assert db.subscription_payment_ledger.rows == []


def test_a_payment_intent_stripe_doesnt_have_is_not_ours(monkeypatch):
    """A charge on another account: it carries on to the existing path, with nothing to retry."""
    from routes import subscriptions_webhook_handlers as handlers

    db, process_event = _fee_event_db(monkeypatch)

    def missing(pi_id):
        raise _Missing(pi_id)

    monkeypatch.setattr(handlers, "_read_fee_payment_intent", missing)
    assert asyncio.run(handlers._reinstatement_fee_payment(db, "pi_other", None)) == (None, None)


def test_a_failed_read_of_a_disputed_payment_asks_stripe_to_send_it_again(monkeypatch):
    """#960 round 12: a blip must not drop a chargeback. The event fails, so Stripe retries, and the retry records it."""
    import stripe
    from fastapi import HTTPException
    from routes import subscriptions_webhook_handlers as handlers

    for blip_error in (stripe.error.APIConnectionError("down"), stripe.error.RateLimitError("slow down"),
                       stripe.error.APIError("a 500")):
        db, process_event = _fee_event_db(monkeypatch)

        def blip(pi_id):
            raise blip_error

        monkeypatch.setattr(handlers, "_read_fee_payment_intent", blip)
        dispute = {"id": "dp_fee", "object": "dispute", "payment_intent": "pi_fee", "amount": 5000, "status": "needs_response"}
        event = {"id": "evt_dispute", "type": "charge.dispute.created", "created": 1790000100, "data": {"object": dispute}}
        with pytest.raises(HTTPException) as failed:
            asyncio.run(process_event(db, event))
        assert failed.value.status_code == 502 and db.subscription_payment_ledger.rows == []
        monkeypatch.setattr(handlers, "_read_fee_payment_intent", lambda pi_id: {"id": pi_id, "metadata": FEE_METADATA})
        status, _ = asyncio.run(process_event(db, event))
        assert status == 200 and _ledger(db)["disputed"]["account_id"] == "barn-dunning-1"


def test_a_failure_a_retry_cant_cure_is_not_retried(monkeypatch):
    """A refused key, or none: every dispute that isn't a fee would otherwise retry for three days. It goes on as a
    charge that isn't a fee, as a missing payment intent does."""
    import stripe
    from routes import subscriptions_webhook_handlers as handlers

    for refusal in (stripe.error.AuthenticationError("bad key"), ValueError("STRIPE_API_KEY is required")):
        db, process_event = _fee_event_db(monkeypatch)

        def refused(pi_id):
            raise refusal

        monkeypatch.setattr(handlers, "_read_fee_payment_intent", refused)
        assert asyncio.run(handlers._reinstatement_fee_payment(db, "pi_other", None)) == (None, None)


def test_a_settle_that_lost_to_another_settle_lifts_nothing(monkeypatch):
    """The row was settled while this settle read Stripe: it isn't settled twice."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    _paid(db, "sub_dunning_1")
    del _stripe().item_facts[fee]  # forgiven
    read = dunning._list_invoices

    def racing(client, subscription_id):
        invoices = read(client, subscription_id)
        db.subscriptions.rows[0]["dunning_ended_owing"] = False
        return invoices

    monkeypatch.setattr(dunning, "_list_invoices", racing)
    assert asyncio.run(dunning.settle_if_paid(db, "sub_dunning_1")) is False
    assert "dunning_settled_at" not in db.subscriptions.rows[0]


def test_the_refusal_adds_the_fee_to_the_balance():
    refusal = dunning.debt_refusal({"fee_cents": 5000, "balance_cents": 12000})
    assert "$170.00" in refusal


def test_a_personal_plan_marked_owing_is_no_debt_of_the_barn(monkeypatch):
    db, fee = _owing_with_pending_fee(monkeypatch)
    db.subscriptions.rows[0].update(dunning_billing_decided_at="2026-11-03T00:00:00+00:00", dunning_billing_barn_id=None)
    assert asyncio.run(dunning.barn_debt(db, "barn-dunning-1")) is None


def test_a_fee_never_billed_is_not_shown(monkeypatch):
    db, fee = _owing_with_pending_fee(monkeypatch)
    db.subscriptions.rows[0]["dunning_fee_invoice_item_id"] = None
    _stripe().unreadable = True  # asking would fall back to the amount on record: a fee that was never billed
    assert asyncio.run(dunning.barn_debt(db, "barn-dunning-1"))["fee_cents"] == 0


def test_a_claim_in_progress_is_never_asked_of_stripe(monkeypatch):
    """The marker is a token, not a session: the amount on record stands, with nothing read."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    _claim(db)
    asked = []
    monkeypatch.setattr(dunning, "_checkout_fee_charged", lambda client, session_id: asked.append(session_id) or 0)
    assert asyncio.run(dunning.barn_debt(db, "barn-dunning-1"))["fee_cents"] == dunning.REINSTATEMENT_FEE_CENTS
    assert asked == []


def test_only_an_unpaid_invoice_counts_as_owed(monkeypatch):
    db, fee = _owing_with_pending_fee(monkeypatch)
    db.subscription_invoices.rows[0].update(amount_cents=12000, hosted_invoice_url="https://invoice.invalid/open")
    db.subscription_invoices.rows.append({"stripe_invoice_id": "in_paid", "subscription_id": "sub_dunning_1", "status": "paid",
                                          "amount_cents": 9000, "hosted_invoice_url": "https://invoice.invalid/paid"})
    debt = asyncio.run(dunning.barn_debt(db, "barn-dunning-1"))
    assert debt["balance_cents"] == 12000 and debt["invoice_urls"] == ["https://invoice.invalid/open"]


def test_a_barn_holding_no_plan_still_sees_its_debt(monkeypatch):
    db, fee = _owing_with_pending_fee(monkeypatch)
    db.barns.rows[0]["subscription_id"] = None
    body = _on_the_routes(monkeypatch, db).get("/api/subscriptions/me").json()
    assert body["subscription"] is None and body["debt"]["fee_cents"] == dunning.REINSTATEMENT_FEE_CENTS


def test_a_store_conflict_with_no_fee_makes_no_stripe_customer(monkeypatch):
    """A debt with its fee paid isn't a reason to go on to Stripe: the conflict answers first."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    _point_at_a_store_plan(db)
    db.subscriptions.rows[0]["dunning_fee_paid_at"] = "2026-11-03T00:00:00+00:00"
    client = _on_the_routes(monkeypatch, db)
    del db.barns.rows[0]["stripe_customer_id"]
    response = _plan_checkout(client)
    assert response.status_code == 409 and response.json()["detail"]["code"] == "subscription_source_conflict"


def test_a_lost_race_never_deletes_an_item_already_billed(monkeypatch):
    """Billed is paid, or about to be: the item stays, whoever won."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    _claim(db)
    _abandon(db)
    item = _stripe().invoice_items.create({"customer": "cus_dunning_1", "metadata": {"dunning_fee_claim": _marker(db)}})["id"]
    _stripe().item_facts[item]["invoice"] = "in_renewal"
    _racing_recovery(monkeypatch, db, winner_item="ii_the_winners")
    with pytest.raises(dunning.CheckoutFeeUnavailable):
        _claim(db)
    assert item in _stripe().item_facts


# ---------------------------------------------------------------------------
# Round 11
# ---------------------------------------------------------------------------

def _paid_session_with_an_unseen_plan(monkeypatch):
    db, fee = _owing_with_pending_fee(monkeypatch)
    asyncio.run(dunning.attach_checkout_fee(db, _claim(db), "cs_1"))
    _session("cs_1", "complete", "paid", subscription="sub_unseen")
    return db


def test_a_second_click_still_waits_for_the_plans_webhook(monkeypatch):
    """#960 round 11 (High, a regression): the fee was stamped before the check, so the row left the claim's
    filter: the first click was refused and the second sold another plan."""
    db = _paid_session_with_an_unseen_plan(monkeypatch)
    for _ in range(2):
        with pytest.raises(dunning.CheckoutFeeUnavailable):
            _claim(db)
    assert not db.subscriptions.rows[0].get("dunning_fee_paid_at")


def test_a_second_click_through_the_route_sells_no_plan(monkeypatch):
    db = _paid_session_with_an_unseen_plan(monkeypatch)
    client = _on_the_routes(monkeypatch, db)
    assert [_plan_checkout(client).status_code for _ in range(2)] == [503, 503]
    assert _sessions_made() == []


def _settled_with_a_plan_our_rows_cant_show(monkeypatch):
    """The plan's webhook was lost and the tick has settled the debt, so no row says anything is wrong."""
    db = _paid_session_with_an_unseen_plan(monkeypatch)
    _paid(db, "sub_dunning_1")
    asyncio.run(dunning.run_dunning_tick(db))
    assert db.subscriptions.rows[0]["dunning_ended_owing"] is False
    _stripe().plan_facts.append({"id": "sub_unseen", "status": "active"})
    return db


def test_a_plan_only_stripe_can_see_refuses_another(monkeypatch):
    """#960 round 11: the same harm once the debt is settled. Stripe is asked before selling a plan."""
    client = _on_the_routes(monkeypatch, _settled_with_a_plan_our_rows_cant_show(monkeypatch))
    response = _plan_checkout(client)
    assert response.status_code == 503 and "still being set up" in response.json()["detail"]
    assert _sessions_made() == []


def test_past_due_and_unpaid_plans_count_as_live_at_stripe(monkeypatch):
    for status in ("past_due", "unpaid", "trialing"):
        db = _settled_with_a_plan_our_rows_cant_show(monkeypatch)
        _stripe().plan_facts[0]["status"] = status
        assert _plan_checkout(_on_the_routes(monkeypatch, db)).status_code == 503, status


def test_an_ended_plan_at_stripe_is_no_obstacle(monkeypatch):
    db = _settled_with_a_plan_our_rows_cant_show(monkeypatch)
    _stripe().plan_facts[0]["status"] = "canceled"
    assert _plan_checkout(_on_the_routes(monkeypatch, db)).status_code == 200


def test_a_plan_our_rows_show_live_is_no_obstacle(monkeypatch):
    """A barn that once had a debt, with its plan on our rows, is answered as any barn is: the read of Stripe for a
    plan our rows can't show is no obstacle (never the 503 above). What any barn is answered changed on 14 Nov 2026
    (lead's ruling, #1477): a plan in force refuses a second Checkout, with its own words. Before that this test
    expected a second Checkout to open. An unpaid plan is not in force, and a plan can be bought."""
    for status, expected in (("active", 409), ("trialing", 409), ("past_due", 409), ("unpaid", 200)):
        db = _settled_with_a_plan_our_rows_cant_show(monkeypatch)
        db.subscriptions.rows.append(_sub_row(stripe_subscription_id="sub_unseen", status=status))
        response = _plan_checkout(_on_the_routes(monkeypatch, db))
        assert response.status_code == expected, status
        if expected == 409:
            assert response.json()["detail"]["code"] == "plan_already_in_force", status
            assert _sessions_made() == [], status


def test_a_row_behind_stripe_is_no_row_at_all(monkeypatch):
    """#960 round 12: a row exists, still incomplete or ended, and Stripe says the plan is live: asking whether a row
    exists would sell a second plan."""
    for status in ("incomplete", "canceled"):
        db = _settled_with_a_plan_our_rows_cant_show(monkeypatch)
        db.subscriptions.rows.append(_sub_row(stripe_subscription_id="sub_unseen", status=status))
        response = _plan_checkout(_on_the_routes(monkeypatch, db))
        assert response.status_code == 503 and _sessions_made() == [], status


def _paid_session_with_a_stale_row(monkeypatch, row_status, stripe_status):
    db, fee = _owing_with_pending_fee(monkeypatch)
    asyncio.run(dunning.attach_checkout_fee(db, _claim(db), "cs_1"))
    _session("cs_1", "complete", "paid", subscription="sub_new")
    db.subscriptions.rows.append(_sub_row(stripe_subscription_id="sub_new", status=row_status))
    _stripe().plan_facts.append({"id": "sub_new", "status": stripe_status})
    return db


def test_a_paid_session_whose_row_is_behind_stripe_waits(monkeypatch):
    """#960 round 12: customer.subscription.created wrote the row incomplete, and the update hasn't landed."""
    db = _paid_session_with_a_stale_row(monkeypatch, "incomplete", "active")
    client = _on_the_routes(monkeypatch, db)
    assert [_plan_checkout(client).status_code for _ in range(2)] == [503, 503]
    assert _sessions_made() == [] and not db.subscriptions.rows[0].get("dunning_fee_paid_at")


def test_a_paid_session_whose_plan_has_truly_ended_records_the_fee(monkeypatch):
    """A row that isn't live isn't always behind: Stripe says this one ended, so the fee is paid and nothing waits."""
    db = _paid_session_with_a_stale_row(monkeypatch, "canceled", "canceled")
    assert _claim(db) is None
    assert db.subscriptions.rows[0]["dunning_fee_paid_at"]


def test_a_paid_session_with_no_row_waits_whatever_stripe_says(monkeypatch):
    """No row means the webhook is still on its way, even for a plan already ended at Stripe: only a row that exists
    can be behind, so that row decides, not this read."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    asyncio.run(dunning.attach_checkout_fee(db, _claim(db), "cs_1"))
    _session("cs_1", "complete", "paid", subscription="sub_new")
    _stripe().plan_facts.append({"id": "sub_new", "status": "canceled"})
    with pytest.raises(dunning.CheckoutFeeUnavailable):
        _claim(db)
    assert not db.subscriptions.rows[0].get("dunning_fee_paid_at")


def test_a_paid_session_whose_row_is_live_asks_stripe_nothing(monkeypatch):
    db = _paid_session_with_a_stale_row(monkeypatch, "active", "active")
    _stripe().plan_facts[:] = []  # asking would raise
    assert _claim(db) is None


def test_stripe_unreadable_refuses_rather_than_guess(monkeypatch):
    db = _settled_with_a_plan_our_rows_cant_show(monkeypatch)
    client = _on_the_routes(monkeypatch, db)
    _stripe().unreadable = True
    assert _plan_checkout(client).status_code == 503 and _sessions_made() == []


def test_a_barn_that_never_had_a_debt_pays_no_stripe_read(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    db.subscriptions.rows[0]["status"] = "canceled"
    assert _plan_checkout(_on_the_routes(monkeypatch, db)).status_code == 200
    assert not any(c["kind"] == "list_plans" for c in _STATE["calls"])


def test_a_refused_plan_puts_the_fee_back(monkeypatch):
    """The claim took the fee off the customer before Stripe said a plan is there."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    _stripe().plan_facts.append({"id": "sub_unseen", "status": "active"})
    response = _plan_checkout(_on_the_routes(monkeypatch, db))
    assert response.status_code == 503 and _marker(db) is None
    assert db.subscriptions.rows[0]["dunning_fee_invoice_item_id"] in _stripe().item_facts


def test_a_fee_only_session_is_not_held_up_by_a_plan_stripe_alone_can_see(monkeypatch):
    """It sells no plan, and paying a debt shouldn't wait on a lost webhook."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    _resubscribe(db)
    _stripe().plan_facts.append({"id": "sub_unseen", "status": "active"})
    assert _plan_checkout(_on_the_routes(monkeypatch, db)).status_code == 200
    assert _sessions_made()[0]["mode"] == "payment"


def test_a_fee_on_an_ended_plans_invoice_counts_once(monkeypatch):
    """#960 round 11: it's on the invoice, and the invoice is already in the balance: $170, not $220."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    db.subscription_invoices.rows[:] = []
    _billed_on_invoice(db, fee, "sub_dunning_1", "in_with_fee", amount=17000)
    debt = _on_the_routes(monkeypatch, db).get("/api/subscriptions/me").json()["debt"]
    assert (debt["fee_cents"], debt["balance_cents"]) == (0, 17000)
    assert debt["invoice_urls"] == ["https://invoice.invalid/in_with_fee"]


def test_a_fee_on_the_live_plans_invoice_has_a_way_to_be_paid(monkeypatch):
    """#960 round 11: our debt query looks at ended plans. This invoice is the renewal's, so without Stripe's
    answer the barn is told nothing and has no link."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    _resubscribe(db)
    db.subscription_invoices.rows[:] = []
    _billed_on_invoice(db, fee, "sub_new", "in_renewal", amount=6000)
    client = _on_the_routes(monkeypatch, db)
    debt = client.get("/api/subscriptions/me").json()["debt"]
    assert (debt["fee_cents"], debt["balance_cents"]) == (0, 6000)
    assert debt["invoice_urls"] == ["https://invoice.invalid/in_renewal"]
    assert "$60.00" in _plan_checkout(client).json()["detail"]


def test_a_paid_invoice_carrying_the_fee_is_nothing_more_to_pay(monkeypatch):
    db, fee = _owing_with_pending_fee(monkeypatch)
    _resubscribe(db)
    _billed_on_invoice(db, fee, "sub_new", "in_renewal")
    _stripe().invoice_facts["in_renewal"]["status"] = "paid"
    debt = asyncio.run(dunning.barn_debt(db, "barn-dunning-1"))
    assert (debt["fee_cents"], debt["invoice_urls"]) == (0, [])


def test_two_fees_on_one_invoice_count_that_invoice_once(monkeypatch):
    db, fee = _owing_with_pending_fee(monkeypatch)
    _resubscribe(db)
    db.subscription_invoices.rows[:] = []
    _billed_on_invoice(db, fee, "sub_new", "in_renewal", amount=11000)
    second = _stripe().invoice_items.create({"customer": "cus_dunning_1", "amount": 5000})["id"]
    _stripe().item_facts[second]["invoice"] = "in_renewal"
    db.subscriptions.rows.append(_sub_row(stripe_subscription_id="sub_second", status="canceled", dunning_ended_owing=True,
                                          dunning_fee_invoice_item_id=second))
    debt = asyncio.run(dunning.barn_debt(db, "barn-dunning-1"))
    assert debt["balance_cents"] == 11000 and len(debt["invoice_urls"]) == 1


_FACILITY_INVOICE_URL = "https://invoice.invalid/in_facility"


def _fee_on_the_facilitys_renewal(monkeypatch):
    """CodeRabbit on #960 (15 Nov 2026, privacy): a person's own ended plan carries the facility's Stripe customer
    (before 27 Oct a non-manager's checkout could stamp it). The fee item is made on the row's customer, so Stripe
    draws it onto that customer's next invoice: here the facility's own renewal, which is not the person's."""
    db, person, own, fee = _their_own_plan_owes(monkeypatch, "horse_owner")
    db.barns.rows[-1]["stripe_customer_id"] = "cus_dunning_1"      # the facility's row holds the same customer
    db.subscriptions.rows.append(_sub_row(_id="row-sub-facility", stripe_subscription_id="sub_facility",
                                          status="active", barn_id="barn-facility", owner_user_id="manager-9"))
    db.subscription_invoices.rows[:] = []
    _billed_on_invoice(db, fee, "sub_facility", "in_facility", amount=24900)
    return db, person, own


def test_a_fee_on_another_accounts_invoice_shows_neither_its_link_nor_its_balance(monkeypatch):
    """The fee's invoice is shared by customer only: its link and what it still owes are the facility's."""
    db, _, own = _fee_on_the_facilitys_renewal(monkeypatch)
    debt = asyncio.run(dunning.barn_debt(db, own))
    assert (debt["balance_cents"], debt["invoice_urls"]) == (0, [])


def test_the_person_reading_their_own_billing_is_not_given_the_facilitys_invoice(monkeypatch):
    """The same, as the billing page reads it: nothing of the facility's invoice reaches the person's answer."""
    db, person, _ = _fee_on_the_facilitys_renewal(monkeypatch)
    response = _on_the_routes(monkeypatch, db, person).get("/api/subscriptions/me")
    assert response.status_code == 200, response.text
    debt = response.json()["debt"]
    assert (debt["balance_cents"], debt["invoice_urls"]) == (0, [])
    assert _FACILITY_INVOICE_URL not in response.text
    # The third state (lead's ruling, 18 Nov 2026): the fee is billed on an invoice not shown here, said in the
    # words support's other refusals use.
    assert debt["fee_billed_elsewhere"] is True and debt["fee_billed_elsewhere_words"] == REVIEW_WORDS


REVIEW_WORDS = "This billing account needs a review before it can be managed online. Contact EquineSync support."


def test_a_withheld_fee_invoice_is_a_state_of_its_own_and_the_checkout_refusal_says_so(monkeypatch):
    """Not "we're finishing the billing", which would never come true: the debt says the fee is billed elsewhere,
    and the checkout's refusal gives the same words as the portal's and the fee Checkout's (CUSTOMER_SHARED)."""
    from routes import subscriptions as S
    db, _, own = _fee_on_the_facilitys_renewal(monkeypatch)
    debt = asyncio.run(dunning.barn_debt(db, own))
    assert debt["fee_billed_elsewhere"] is True and debt["fee_cents"] == 0
    assert dunning.debt_refusal(debt) == REVIEW_WORDS == S.CUSTOMER_SHARED["message"]
    # Beside a balance of its own the refusal still sends the person to support: what the fee is cannot be said here.
    assert dunning.debt_refusal({**debt, "balance_cents": 12000}) == REVIEW_WORDS


def test_a_debt_with_its_fee_invoice_shown_is_not_billed_elsewhere(monkeypatch):
    db, fee = _owing_with_pending_fee(monkeypatch)
    _resubscribe(db)
    db.subscription_invoices.rows[:] = []
    _billed_on_invoice(db, fee, "sub_new", "in_renewal", amount=6000)
    debt = asyncio.run(dunning.barn_debt(db, "barn-dunning-1"))
    assert debt["fee_billed_elsewhere"] is False and "fee_billed_elsewhere_words" not in debt


def test_a_withheld_invoice_is_not_a_warning_on_every_read(monkeypatch, caplog):
    """It is the state of the account, read on every page load: worth a line, not a warning each time."""
    db, _, own = _fee_on_the_facilitys_renewal(monkeypatch)
    with caplog.at_level(logging.INFO, logger="core.dunning"):
        asyncio.run(dunning.barn_debt(db, own))
    said = [record for record in caplog.records if "not shown to account" in record.getMessage()]
    assert said and all(record.levelno < logging.WARNING for record in said)


def test_a_barns_debt_shows_its_fee_invoice_though_another_account_holds_its_customer(monkeypatch):
    """Lead's ruling, 18 Nov 2026: the shared-customer question is asked on a person's OWN account only, as the portal
    and the fee Checkout ask it. A barn's management sees its barn's fee invoice, as its portal shows that customer's
    invoices by design. Here a person's own plan row carries the barn's customer, and the fee sits on the barn's
    renewal: the barn still sees it, link and balance."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    _resubscribe(db)
    db.subscription_invoices.rows[:] = []
    _billed_on_invoice(db, fee, "sub_new", "in_renewal", amount=6000)
    # With an _id, as a stored row has (see ``_their_own_plan_owes``).
    db.subscriptions.rows.append(_sub_row(_id="row-persons-own", stripe_subscription_id="sub_persons_own",
                                          status="active", barn_id="acct_owner_someone"))
    debt = asyncio.run(dunning.barn_debt(db, "barn-dunning-1"))
    assert (debt["balance_cents"], debt["invoice_urls"]) == (6000, ["https://invoice.invalid/in_renewal"])
    assert debt["fee_billed_elsewhere"] is False


def test_a_fee_invoice_adds_its_link_and_balance_only_for_the_rows_own_customer(monkeypatch):
    """An invoice for another customer, or one whose customer can't be read, adds nothing; the row's own, as an id
    or expanded, adds both."""
    for customer, shown in (("cus_someone_else", False), (None, False), ({"id": "cus_someone_else"}, False),
                            ("cus_dunning_1", True), ({"id": "cus_dunning_1"}, True)):
        db, fee = _owing_with_pending_fee(monkeypatch)
        _resubscribe(db)
        db.subscription_invoices.rows[:] = []
        _billed_on_invoice(db, fee, "sub_new", "in_renewal", amount=6000)
        _stripe().invoice_facts["in_renewal"]["customer"] = customer
        debt = asyncio.run(dunning.barn_debt(db, "barn-dunning-1"))
        expected = (6000, ["https://invoice.invalid/in_renewal"]) if shown else (0, [])
        assert (debt["balance_cents"], debt["invoice_urls"]) == expected, customer


def test_a_forgiven_item_shows_no_fee(monkeypatch):
    for gone in ("missing", "deleted"):
        db, fee = _owing_with_pending_fee(monkeypatch)
        if gone == "missing":
            del _stripe().item_facts[fee]
        else:
            _stripe().item_facts[fee]["deleted"] = True
        assert asyncio.run(dunning.barn_debt(db, "barn-dunning-1"))["fee_cents"] == 0, gone


def test_an_item_stripe_cannot_read_shows_the_amount_on_record(monkeypatch):
    db, fee = _owing_with_pending_fee(monkeypatch)
    _stripe().unreadable = True
    assert asyncio.run(dunning.barn_debt(db, "barn-dunning-1"))["fee_cents"] == dunning.REINSTATEMENT_FEE_CENTS


def test_two_debts_show_what_this_payment_covers_and_what_remains(monkeypatch):
    """#960 round 11: a claim covers one row. The button's amount is that row's, and the rest is said."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    _resubscribe(db)
    second = _stripe().invoice_items.create({"customer": "cus_dunning_1", "amount": 5000})["id"]
    db.subscriptions.rows.append(_sub_row(stripe_subscription_id="sub_second", status="canceled", dunning_ended_owing=True,
                                          dunning_fee_invoice_item_id=second))
    client = _on_the_routes(monkeypatch, db)
    debt = client.get("/api/subscriptions/me").json()["debt"]
    assert (debt["fee_cents"], debt["fee_next_cents"]) == (10000, 5000)
    client.post(FEE_ROUTE, json={"origin_url": ORIGIN})
    assert _sessions_made()[0]["line_items"][0]["price_data"]["unit_amount"] == 5000


def test_the_next_fee_skips_a_row_with_nothing_left(monkeypatch):
    db, fee = _owing_with_pending_fee(monkeypatch)
    asyncio.run(dunning.attach_checkout_fee(db, _claim(db), "cs_1"))
    _session("cs_1", "complete", "paid")
    second = _stripe().invoice_items.create({"customer": "cus_dunning_1", "amount": 5000})["id"]
    db.subscriptions.rows.append(_sub_row(stripe_subscription_id="sub_second", status="canceled", dunning_ended_owing=True,
                                          dunning_fee_invoice_item_id=second))
    debt = asyncio.run(dunning.barn_debt(db, "barn-dunning-1"))
    assert (debt["fee_cents"], debt["fee_next_cents"]) == (5000, 5000)


def test_an_abandoned_undercharged_claim_shows_what_it_would_charge(monkeypatch):
    """#960 round 11: the claim recorded $25, and that's what its recovery charges; the row still says $50."""
    db = _undercharged_with_a_live_plan(monkeypatch)
    _claim(db)
    _abandon(db)
    client = _on_the_routes(monkeypatch, db)
    debt = client.get("/api/subscriptions/me").json()["debt"]
    assert debt["fee_next_cents"] == 2500
    response = client.post(FEE_ROUTE, json={"origin_url": ORIGIN})
    assert response.status_code == 200, response.text
    assert _sessions_made()[0]["line_items"][0]["price_data"]["unit_amount"] == 2500


def test_a_restricted_barn_reaches_the_fee_route_through_the_real_gate(monkeypatch):
    """#960 round 11: pinned, not assumed. server.py mounts these routes behind this gate and no stricter one, and
    through it a restricted barn can see what it owes and pay it; a disabled one is still refused."""
    import jwt
    import server
    from fastapi import Depends, FastAPI
    from fastapi.security import HTTPBearer
    from fastapi.testclient import TestClient

    from core.config import JWT_ALG, JWT_SECRET
    from core.tenancy import make_require_active_facility_optional_auth
    from routes.subscriptions import build_router

    db, fee = _owing_with_pending_fee(monkeypatch)
    _resubscribe(db)
    db.barns.rows[0].update(dunning_restricted=True, dunning_read_only=True)
    _on_the_routes(monkeypatch, db)

    async def current_user():
        return {"id": "owner-1", "barn_id": "barn-dunning-1", "role": "barn_owner"}

    for path in ("/api/subscriptions/me", FEE_ROUTE):
        route = next(r for r in server.app.routes if getattr(r, "path", None) == path)
        gates = [dependency.call for dependency in route.dependant.dependencies]
        assert server.require_active_facility_optional_auth in gates, path
        assert make_require_active_facility_optional_auth.__name__ in server.require_active_facility_optional_auth.__qualname__
        assert server.require_active_facility not in gates, path  # the gate that blocks a restricted barn
    gate = make_require_active_facility_optional_auth(db, HTTPBearer(auto_error=False))
    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=current_user), prefix="/api", dependencies=[Depends(gate)])
    client = TestClient(app)
    headers = {"Authorization": f"Bearer {jwt.encode({'sub': 'owner-1'}, JWT_SECRET, algorithm=JWT_ALG)}"}
    assert client.get("/api/subscriptions/me", headers=headers).json()["debt"]["fee_only"] is True
    assert client.post(FEE_ROUTE, json={"origin_url": ORIGIN}, headers=headers).status_code == 200
    db.barns.rows[0]["status"] = "disabled"
    assert client.post(FEE_ROUTE, json={"origin_url": ORIGIN}, headers=headers).status_code == 403


def test_a_fee_only_payment_is_a_ledger_fact_of_its_own(monkeypatch):
    """#960 round 11: a refund needs a payment to reverse. fee_paid, once, however often the webhook comes."""
    db, process_event = _fee_event_db(monkeypatch)
    _process(db, process_event, ("evt_fee", "checkout.session.completed", FEE_SESSION),
             ("evt_fee_again", "checkout.session.completed", FEE_SESSION))
    rows = [row for row in db.subscription_payment_ledger.rows if row["kind"] == "fee_paid"]
    assert len(rows) == 1
    row = rows[0]
    assert row["_id"] == "stripe:fee_paid:pi_fee" and row["account_id"] == "barn-dunning-1"
    assert (row["source"], row["amount_cents"]) == ("stripe", 5000)
    assert row["refs"] == {"stripe_payment_intent_id": "pi_fee", "dunning_fee_for": "sub_dunning_1",
                           "stripe_checkout_session_id": "cs_fee"}


def test_a_reversal_with_its_payment_webhook_lost_still_has_a_payment(monkeypatch):
    """The session's webhook never came. The reversal records the payment too, under the same key."""
    db, process_event = _fee_event_db(monkeypatch)
    charge = {"id": "ch_fee", "object": "charge", "payment_intent": "pi_fee", "amount": 5000, "amount_refunded": 2000,
              "created": 1790000000, "metadata": FEE_METADATA}
    _process(db, process_event, ("evt_refund", "charge.refunded", charge),
             ("evt_refund_2", "charge.refunded", {**charge, "amount_refunded": 5000}))
    kinds = sorted(row["kind"] for row in db.subscription_payment_ledger.rows)
    assert kinds == ["fee_paid", "refunded", "refunded"]
    assert _ledger(db)["fee_paid"]["amount_cents"] == 5000


def test_a_dispute_with_its_payment_webhook_lost_still_has_a_payment(monkeypatch):
    from routes import subscriptions_webhook_handlers as handlers

    db, process_event = _fee_event_db(monkeypatch)
    # A payment intent carries what it received and when, as Stripe's does.
    monkeypatch.setattr(handlers, "_read_fee_payment_intent", lambda pi_id: {
        "id": pi_id, "metadata": FEE_METADATA, "amount_received": 5000, "created": PAID_AT})
    dispute = {"id": "dp_fee", "object": "dispute", "payment_intent": "pi_fee", "amount": 5000, "status": "needs_response"}
    _process(db, process_event, ("evt_dispute", "charge.dispute.created", dispute))
    assert _ledger(db)["fee_paid"]["amount_cents"] == 5000


def test_fee_paid_never_feeds_the_referral_trigger(monkeypatch):
    """It neither starts a run nor restarts one."""
    from core import subscription_payment_ledger as ledger

    db, process_event = _fee_event_db(monkeypatch)
    db.subscription_payment_ledger.rows.append(
        {"_id": "stripe:paid:in_1", "account_id": "barn-dunning-1", "kind": "paid", "source": "stripe",
         "at": "2026-01-01T00:00:00+00:00", "refs": {}})
    before = asyncio.run(ledger.retained_payment(db, account_id="barn-dunning-1"))
    _process(db, process_event, ("evt_fee", "checkout.session.completed", FEE_SESSION))
    assert asyncio.run(ledger.retained_payment(db, account_id="barn-dunning-1")) == before
    db.subscription_payment_ledger.rows[:] = [r for r in db.subscription_payment_ledger.rows if r["kind"] == "fee_paid"]
    assert asyncio.run(ledger.retained_payment(db, account_id="barn-dunning-1"))["settled_since"] is None


def _old_invoices(db, count=1):
    """Open invoices whose stored links are as old as the webhook that wrote them."""
    db.subscription_invoices.rows[:] = []
    for n in range(count):
        _invoice(db, "sub_dunning_1", f"in_old_{n}")
        db.subscription_invoices.rows[-1].update(amount_cents=1000, hosted_invoice_url=f"https://invoice.invalid/stored_{n}")
        _stripe().invoice_facts[f"in_old_{n}"]["hosted_invoice_url"] = f"https://invoice.invalid/fresh_{n}"


def _me_debt(monkeypatch, db):
    return _on_the_routes(monkeypatch, db).get("/api/subscriptions/me").json()["debt"]


def test_the_page_links_an_old_invoice_as_stripe_gives_it_today(monkeypatch):
    """#960 round 11: a stored link dies 30 days past the due date, and the page is read at day 60. What Stripe
    returns now is good for at least 10 days. The webhook's value stays as it came."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    _old_invoices(db)
    assert _me_debt(monkeypatch, db)["invoice_urls"] == ["https://invoice.invalid/fresh_0"]
    assert db.subscription_invoices.rows[0]["hosted_invoice_url"] == "https://invoice.invalid/stored_0"


def test_a_failed_link_read_keeps_the_stored_link_and_logs_no_link(monkeypatch, caplog):
    db, fee = _owing_with_pending_fee(monkeypatch)
    _old_invoices(db)
    client = _on_the_routes(monkeypatch, db)
    _stripe().unreadable = True
    with caplog.at_level("WARNING"):
        response = client.get("/api/subscriptions/me")
    assert response.status_code == 200
    assert response.json()["debt"]["invoice_urls"] == ["https://invoice.invalid/stored_0"]
    assert "could not be refreshed" in caplog.text and "invoice.invalid" not in caplog.text


def test_one_failed_link_read_keeps_the_others_fresh(monkeypatch):
    db, fee = _owing_with_pending_fee(monkeypatch)
    _old_invoices(db, 2)
    del _stripe().invoice_facts["in_old_1"]
    assert _me_debt(monkeypatch, db)["invoice_urls"] == ["https://invoice.invalid/fresh_0", "https://invoice.invalid/stored_1"]


def test_an_invoice_with_no_link_at_stripe_keeps_the_stored_one(monkeypatch):
    db, fee = _owing_with_pending_fee(monkeypatch)
    _old_invoices(db)
    del _stripe().invoice_facts["in_old_0"]["hosted_invoice_url"]
    assert _me_debt(monkeypatch, db)["invoice_urls"] == ["https://invoice.invalid/stored_0"]


def test_link_reads_are_capped_and_the_rest_keep_their_stored_links(monkeypatch):
    db, fee = _owing_with_pending_fee(monkeypatch)
    _old_invoices(db, dunning.DEBT_STRIPE_READS + 2)
    read = []
    retrieve = _stripe().invoices.retrieve
    _stripe().invoices.retrieve = lambda invoice_id: read.append(invoice_id) or retrieve(invoice_id)
    urls = _me_debt(monkeypatch, db)["invoice_urls"]
    assert len(read) == dunning.DEBT_STRIPE_READS and len(urls) == dunning.DEBT_STRIPE_READS + 2
    assert urls[-1] == f"https://invoice.invalid/stored_{dunning.DEBT_STRIPE_READS + 1}"
    assert urls[0] == "https://invoice.invalid/fresh_0"


def test_a_slow_stripe_cant_hang_the_page(monkeypatch):
    """The barn that most needs this page gets it, with what's on record, while Stripe is slow on every read."""
    import time

    db, fee = _owing_with_pending_fee(monkeypatch)
    _old_invoices(db)
    monkeypatch.setattr(dunning, "DEBT_STRIPE_TIMEOUT_SECONDS", 0.05)
    retrieve, item = _stripe().invoices.retrieve, _stripe().invoice_items.retrieve

    def slow(reader):
        def read(object_id):
            time.sleep(0.6)
            return reader(object_id)
        return read

    _stripe().invoices.retrieve, _stripe().invoice_items.retrieve = slow(retrieve), slow(item)

    async def timed():  # inside the loop: closing it after a request waits for the sleeping threads
        started = time.monotonic()
        answer = await dunning.barn_debt(db, "barn-dunning-1", fresh_links=True)
        return answer, time.monotonic() - started

    debt, took = asyncio.run(timed())
    assert took < 0.5
    assert debt["invoice_urls"] == ["https://invoice.invalid/stored_0"]
    assert debt["fee_cents"] == dunning.REINSTATEMENT_FEE_CENTS


def test_fee_reads_are_capped_and_the_rest_show_the_amount_on_record(monkeypatch):
    db, fee = _owing_with_pending_fee(monkeypatch)
    for n in range(dunning.DEBT_STRIPE_READS + 1):
        item = _stripe().invoice_items.create({"customer": "cus_dunning_1", "amount": 5000})["id"]
        db.subscriptions.rows.append(_sub_row(stripe_subscription_id=f"sub_more_{n}", status="canceled", dunning_ended_owing=True,
                                              dunning_fee_invoice_item_id=item))
    read = []
    retrieve = _stripe().invoice_items.retrieve
    _stripe().invoice_items.retrieve = lambda item_id: read.append(item_id) or retrieve(item_id)
    debt = asyncio.run(dunning.barn_debt(db, "barn-dunning-1"))
    assert len(read) == dunning.DEBT_STRIPE_READS
    assert debt["fee_cents"] == dunning.REINSTATEMENT_FEE_CENTS * (dunning.DEBT_STRIPE_READS + 2)


def test_the_refusal_asks_stripe_for_no_links(monkeypatch):
    """Only the page shows them; a refusal needs the amount."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    _old_invoices(db)
    read = []
    retrieve = _stripe().invoices.retrieve
    _stripe().invoices.retrieve = lambda invoice_id: read.append(invoice_id) or retrieve(invoice_id)
    assert asyncio.run(dunning.barn_debt(db, "barn-dunning-1"))["invoice_urls"] == ["https://invoice.invalid/stored_0"]
    assert read == []


def test_no_failure_of_the_link_reads_logs_a_link(monkeypatch, caplog):
    """The outer failure too: the reads never started, or ran out of time, with every stored link in hand."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    _old_invoices(db)

    def no_client(api_key=None, timeout=None):
        raise ConnectionError("Stripe unreachable")

    monkeypatch.setattr(dunning, "stripe_client", no_client)
    with caplog.at_level("WARNING"):
        debt = asyncio.run(dunning.barn_debt(db, "barn-dunning-1", fresh_links=True))
    assert debt["invoice_urls"] == ["https://invoice.invalid/stored_0"]
    assert "could not be refreshed" in caplog.text and "invoice.invalid" not in caplog.text


def test_a_free_session_is_no_payment(monkeypatch):
    """A $0 session moved no money, so there is nothing for the ledger to hold, or a reversal to reverse."""
    db, process_event = _fee_event_db(monkeypatch)
    _process(db, process_event, ("evt_free", "checkout.session.completed", {**FEE_SESSION, "amount_total": 0}))
    assert db.subscription_payment_ledger.rows == []


# ---------------------------------------------------------------------------
# Round 12
# ---------------------------------------------------------------------------

def _settled_by_a_fee_payment(monkeypatch):
    db, process_event = _fee_event_db(monkeypatch)
    _process(db, process_event, ("evt_fee", "checkout.session.completed", FEE_SESSION))
    assert db.subscriptions.rows[0]["dunning_ended_owing"] is False and db.barns.rows[0]["dunning_restricted"] is False
    return db, process_event


def _left_settled(db):
    assert db.subscriptions.rows[0]["dunning_ended_owing"] is False
    assert db.subscriptions.rows[0]["dunning_fee_paid_at"]
    assert db.barns.rows[0]["dunning_restricted"] is False


def test_a_fee_refunded_or_charged_back_does_not_reopen_the_debt(monkeypatch):
    """Decision (lead, in core/dunning.py's header; the founder may ask): the barn paid, was lifted, and got the money
    back. It stays lifted, webhook and tick alike."""
    db, process_event = _settled_by_a_fee_payment(monkeypatch)
    charge = {"id": "ch_fee", "object": "charge", "payment_intent": "pi_fee", "amount": 5000, "amount_refunded": 5000,
              "created": 1790000000, "metadata": {}}
    _process(db, process_event, ("evt_refund", "charge.refunded", charge))
    _left_settled(db)
    dispute = {"id": "dp_fee", "object": "dispute", "payment_intent": "pi_fee", "amount": 5000, "status": "lost"}
    _process(db, process_event, ("evt_dispute", "charge.dispute.created", dispute),
             ("evt_closed", "charge.dispute.closed", dispute))
    asyncio.run(dunning.run_dunning_tick(db))
    _left_settled(db)


def _a_member_of_100_days(monkeypatch, start=None):
    db, process_event = (start or _fee_event_db)(monkeypatch)
    db.subscriptions.rows.append(_sub_row(stripe_subscription_id="sub_new", status="active"))
    now = datetime.now(timezone.utc)
    db.subscription_payment_ledger.rows.append(
        {"_id": "stripe:paid:in_1", "account_id": "barn-dunning-1", "kind": "paid", "source": "stripe",
         "at": (now - timedelta(days=100)).isoformat(), "refs": {}})
    return db, process_event, now


def _retained(db, now):
    from core import subscription_payment_ledger as ledger

    return asyncio.run(ledger.retained_payment(db, account_id="barn-dunning-1", now=now))


def test_a_fee_refund_is_no_membership_disruption(monkeypatch):
    """#960 round 12 (lead ruling; the founder may change it): a fee isn't membership."""
    db, process_event, now = _a_member_of_100_days(monkeypatch)
    charge = {"id": "ch_fee", "object": "charge", "payment_intent": "pi_fee", "amount": 5000, "amount_refunded": 5000,
              "created": int(now.timestamp()), "metadata": FEE_METADATA}
    _process(db, process_event, ("evt_fee", "checkout.session.completed", FEE_SESSION), ("evt_refund", "charge.refunded", charge),
             created=int(now.timestamp()))
    assert _retained(db, now)["eligible"] is True and _retained(db, now)["reversed"] is False


def test_a_fee_chargeback_is_no_membership_disruption(monkeypatch):
    db, process_event, now = _a_member_of_100_days(monkeypatch)
    dispute = {"id": "dp_fee", "object": "dispute", "payment_intent": "pi_fee", "amount": 5000, "status": "needs_response"}
    _process(db, process_event, ("evt_fee", "checkout.session.completed", FEE_SESSION), ("evt_dispute", "charge.dispute.created", dispute),
             created=int(now.timestamp()))
    assert _ledger(db)["disputed"]
    assert _retained(db, now)["eligible"] is True and _retained(db, now)["reversed"] is False


def test_a_membership_refund_still_disrupts(monkeypatch):
    """The exclusion is for the fee. A refund of a plan's own invoice still restarts the run."""
    db, process_event, now = _a_member_of_100_days(monkeypatch)
    db.subscription_payment_ledger.rows.append(
        {"_id": "stripe:refund:ch_plan:900", "account_id": "barn-dunning-1", "kind": "refunded", "source": "stripe",
         "at": now.isoformat(), "refs": {"stripe_charge_id": "ch_plan"}})
    assert _retained(db, now)["eligible"] is False and _retained(db, now)["reversed"] is True


def test_a_refund_on_a_plan_checkout_counts_even_for_the_fee_alone(monkeypatch):
    """Round 13, lead ruling: not built for. The fee shares the plan's charge, so its $50 can't be told from the plan's
    own, and the claim in core/dunning.py's header stops at fee-only Checkouts. The debt stays closed either way."""
    db, process_event, now = _a_member_of_100_days(monkeypatch, _settled_by_a_fee_payment)
    db.subscription_invoices.rows.append({"stripe_invoice_id": "in_first", "barn_id": "barn-dunning-1"})
    db.payments.rows.append({"stripe_payment_intent_id": "pi_plan", "stripe_invoice_id": "in_first"})
    charge = {"id": "ch_plan", "object": "charge", "payment_intent": "pi_plan", "amount": 6000, "amount_refunded": 5000,
              "created": int(now.timestamp()), "metadata": FEE_METADATA}
    _process(db, process_event, ("evt_refund", "charge.refunded", charge), created=int(now.timestamp()))
    assert "dunning_fee_for" not in _ledger(db)["refunded"]["refs"]
    assert _retained(db, now)["eligible"] is False and _retained(db, now)["reversed"] is True
    _left_settled(db)


def _hung_stripe(monkeypatch):
    """A local server that takes every call and never answers, behind the real SDK."""
    import threading
    import time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    import stripe

    class Hang(BaseHTTPRequestHandler):
        def do_GET(self):
            time.sleep(8)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Hang)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    real = stripe.StripeClient
    address = f"http://127.0.0.1:{server.server_address[1]}"
    monkeypatch.setattr(stripe, "StripeClient", lambda key, **kwargs: real(key, base_addresses={"api": address}, **kwargs))
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_hung")
    monkeypatch.setattr(dunning, "DEBT_STRIPE_TIMEOUT_SECONDS", 0.2)
    return server


def test_a_hung_stripe_hands_its_threads_back(monkeypatch):
    """#960 round 12: wait_for only abandons the wait. Closing a loop waits for its executor's threads, so how long
    asyncio.run takes is how long they were held: a quick response alone would prove nothing. These threads are
    shared with every other background read in the process."""
    import time

    server = _hung_stripe(monkeypatch)
    row = {"stripe_subscription_id": "sub_x", "dunning_fee_invoice_item_id": "ii_x"}

    async def reads():
        return (await dunning._fee_standing(row), await dunning._fresh_invoice_links([{"stripe_invoice_id": "in_1"}]))

    started = time.monotonic()
    try:
        standing, links = asyncio.run(reads())
    finally:
        server.shutdown()
    assert time.monotonic() - started < 3
    assert standing["confirmed"] is False and links == {}


def test_a_hung_stripe_on_a_dispute_leaves_the_process_running(monkeypatch):
    """#960 round 13: most disputes reach this read, and the app is one process. Other work carries on while it hangs,
    the short client ends it, and Stripe is told to send the event again."""
    import time

    from fastapi import HTTPException

    from core.stripe_client import stripe_client

    db, process_event = _fee_event_db(monkeypatch)
    server = _hung_stripe(monkeypatch)
    monkeypatch.setattr("core.dunning.stripe_client", stripe_client)  # the real SDK, not this file's fake
    dispute = {"id": "dp_other", "object": "dispute", "payment_intent": "pi_other", "amount": 900, "status": "needs_response"}
    event = {"id": "evt_dispute", "type": "charge.dispute.created", "created": 1790000100, "data": {"object": dispute}}
    ticks = []

    async def heartbeat():
        while True:
            ticks.append(1)
            await asyncio.sleep(0.01)

    async def run():
        beat = asyncio.create_task(heartbeat())
        try:
            with pytest.raises(HTTPException) as failed:
                await process_event(db, event)
        finally:
            beat.cancel()
        return failed.value.status_code

    started = time.monotonic()
    try:
        status = asyncio.run(run())
    finally:
        server.shutdown()
    assert time.monotonic() - started < 3
    assert status == 502 and len(ticks) > 3 and db.subscription_payment_ledger.rows == []


def test_a_key_stripe_refuses_is_logged_as_an_error(monkeypatch, caplog):
    """Round 13: it stays acknowledged, as retrying only helps once the key is fixed, but until then every dispute goes
    unmatched. Someone should hear. Anything else stays a warning."""
    import logging

    import stripe
    from routes import subscriptions_webhook_handlers as handlers

    db, _ = _fee_event_db(monkeypatch)
    for refusal, level in ((stripe.error.AuthenticationError("revoked"), "ERROR"),
                           (stripe.error.PermissionError("restricted"), "ERROR"), (ValueError("no key"), "WARNING")):
        def refused(pi_id):
            raise refusal

        monkeypatch.setattr(handlers, "_read_fee_payment_intent", refused)
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger=handlers.logger.name):
            assert asyncio.run(handlers._reinstatement_fee_payment(db, "pi_other", None)) == (None, None)
        assert [record.levelname for record in caplog.records] == [level]


def test_a_refused_key_on_a_disputed_payment_is_logged_under_one_code_with_the_dispute_and_the_intent(monkeypatch, caplog):
    """Lead, 22 Nov 2026. CodeRabbit asked for a refused key to be retried; it stays acknowledged (Stripe would resend
    every such event for days, which can disable the endpoint). A dispute on a fee whose Checkout webhook was lost is
    then acknowledged without its fee record, so the log line is the way back: one fixed code to search for, with the
    dispute and the payment intent, so the record can be entered by hand once the key works. A failure that is not a
    refused key stays a warning and does not carry the code."""
    import logging

    import stripe
    from routes import subscriptions_webhook_handlers as handlers

    assert handlers.DISPUTE_FEE_LOOKUP_AUTH_REFUSED == "dispute_fee_lookup_auth_refused"
    dispute = {"id": "dp_fee", "object": "dispute", "payment_intent": "pi_fee", "amount": 5000, "status": "needs_response"}
    event = {"id": "evt_dispute", "type": "charge.dispute.created", "created": 1790000100, "data": {"object": dispute}}
    for refusal, coded in ((stripe.error.AuthenticationError("revoked"), True),
                           (stripe.error.PermissionError("restricted"), True), (ValueError("no key"), False)):
        db, process_event = _fee_event_db(monkeypatch)

        def refused(pi_id):
            raise refusal

        monkeypatch.setattr(handlers, "_read_fee_payment_intent", refused)
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger=handlers.logger.name):
            status, _ = asyncio.run(process_event(db, event))
        # Acknowledged, and nothing of the fee is recorded: that is the gap the line is there to close by hand.
        assert status == 200 and db.subscription_payment_ledger.rows == []
        lines = [record.getMessage() for record in caplog.records if record.name == handlers.logger.name]
        said = [line for line in lines if "dispute_fee_lookup_auth_refused" in line]
        if not coded:
            assert said == []
            continue
        assert len(said) == 1
        assert said[0].startswith("dispute_fee_lookup_auth_refused: ")
        assert "dispute=dp_fee" in said[0] and "payment_intent=pi_fee" in said[0]
        assert [record.levelname for record in caplog.records if "dispute_fee_lookup_auth_refused" in record.getMessage()] == ["ERROR"]


def _two_customers(fail_delete=False):
    """Stripe as two tabs meet it: each create waits for the other, so both are in flight before either stamps."""
    import threading
    from types import SimpleNamespace

    both, made, deleted, lock = threading.Barrier(2, timeout=5), [], [], threading.Lock()

    def create(params):
        both.wait()
        with lock:   # each call gets its own id: an unlocked append-then-read could hand both the same one
            customer_id = f"cus_{len(made) + 1}"
            made.append(customer_id)
        return {"id": customer_id}

    def delete(customer_id):
        with pytest.raises(RuntimeError):  # no running loop: this call stays off it, as the create does
            asyncio.get_running_loop()
        deleted.append(customer_id)
        if fail_delete:
            raise RuntimeError("Stripe is down")

    return SimpleNamespace(v1=SimpleNamespace(customers=SimpleNamespace(create=create, delete=delete))), made, deleted


def _two_tabs(db, client, barn):
    from routes.subscriptions import _ensure_stripe_customer

    async def run():
        return await asyncio.gather(*[_ensure_stripe_customer(db, {"id": "owner-1"}, dict(barn), client=client)
                                      for _ in range(2)])

    return asyncio.run(run())


def test_two_tabs_share_one_stripe_customer():
    """#960 round 14: moving the create off the loop widened this. The barn both tabs read was stale, so both make a
    customer. One takes the stamp and the other's is deleted, or the owner could pay on a customer the portal never
    opens."""
    for field in ({}, {"stripe_customer_id": None}, {"stripe_customer_id": ""}):
        db = _event_db()
        db.barns.rows[0].pop("stripe_customer_id", None)
        db.barns.rows[0].update(field)
        client, made, deleted = _two_customers()
        ids = _two_tabs(db, client, db.barns.rows[0])
        stored = db.barns.rows[0]["stripe_customer_id"]
        assert ids == [stored, stored] and stored in made and len(made) == 2
        assert deleted == [next(customer for customer in made if customer != stored)]


def test_a_duplicate_customer_that_wont_delete_doesnt_stop_the_checkout(caplog):
    import logging

    db = _event_db()
    db.barns.rows[0].pop("stripe_customer_id", None)
    client, made, deleted = _two_customers(fail_delete=True)
    with caplog.at_level(logging.WARNING, logger="routes.subscriptions"):
        ids = _two_tabs(db, client, db.barns.rows[0])
    stored = db.barns.rows[0]["stripe_customer_id"]
    assert ids == [stored, stored] and len(deleted) == 1
    assert [record.levelname for record in caplog.records] == ["WARNING"] and deleted[0] in caplog.text


def test_a_barn_with_no_row_keeps_the_customer_it_was_given():
    """Nothing is stored to defer to, so this isn't a lost race: deleting it would leave the barn with no customer."""
    from types import SimpleNamespace

    from routes.subscriptions import _ensure_stripe_customer

    db, deleted = _event_db(), []
    client = SimpleNamespace(v1=SimpleNamespace(customers=SimpleNamespace(
        create=lambda params: {"id": "cus_only"}, delete=deleted.append)))
    made = asyncio.run(_ensure_stripe_customer(db, {"id": "owner-1"}, {"id": "no-such-barn"}, client=client))
    assert made == "cus_only" and deleted == []


def test_only_debt_reads_get_the_short_client():
    from core.stripe_client import stripe_client

    short = stripe_client("sk_test_x", timeout=4)
    assert short._requestor._client._timeout == 4 and short._requestor._options.max_network_retries == 0
    assert stripe_client("sk_test_x")._requestor._client._timeout == 80


def test_the_routes_stripe_calls_stay_off_the_event_loop(monkeypatch):
    """#960 round 12: the app is one uvicorn process, so a Stripe call on the loop stops every request."""
    from types import SimpleNamespace

    from fastapi import HTTPException

    from routes.subscriptions import _create_checkout_session, _ensure_stripe_customer, _tax_fee_line_like

    db, fee = _owing_with_pending_fee(monkeypatch)
    _resubscribe(db)
    fake, ran_on = _stripe(), {}

    def noted(name, call):
        def run(*args, **kwargs):
            try:
                asyncio.get_running_loop()
                ran_on[name] = "on the loop"
            except RuntimeError:
                ran_on[name] = "off the loop"
            return call(*args, **kwargs)
        return run

    fake.prices.retrieve = noted("price", fake.prices.retrieve)
    sessions = fake.checkout.sessions
    sessions.create, sessions.expire = noted("create", sessions.create), noted("expire", sessions.expire)
    fake.customers = SimpleNamespace(create=noted("customer", lambda params: {"id": "cus_new"}))
    fake.billing_portal = SimpleNamespace(sessions=SimpleNamespace(
        create=noted("portal", lambda params: {"url": "https://billing.stripe.test/session"})))

    async def run():
        claim = await dunning.claim_checkout_fee(db, "barn-dunning-1", client=fake)
        await _tax_fee_line_like(db, fake, claim, "price_x")
        db.subscriptions.rows[0]["dunning_fee_checkout_session_id"] = "a later claim"  # so the attach is lost
        with pytest.raises(HTTPException):
            await _create_checkout_session(db, fake, {"mode": "payment", "customer": "cus_dunning_1"}, claim)
        await _ensure_stripe_customer(db, {"id": "owner-1"}, {"id": "barn-dunning-1"}, client=fake)

    asyncio.run(run())
    response = _on_the_routes(monkeypatch, db).post("/api/subscriptions/customer-portal",
                                                    json={"origin_url": "https://app.equine-sync.test"})
    assert response.status_code == 200, response.text
    assert sorted(ran_on) == ["create", "customer", "expire", "portal", "price"]
    assert set(ran_on.values()) == {"off the loop"}


def test_an_amount_stripe_couldnt_confirm_is_flagged(monkeypatch):
    """#960 round 12: the amount on record stands, and the page is told not to state it."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    client = _on_the_routes(monkeypatch, db)
    assert client.get("/api/subscriptions/me").json()["debt"]["fee_confirmed"] is True
    _stripe().unreadable = True
    assert client.get("/api/subscriptions/me").json()["debt"]["fee_confirmed"] is False


def test_a_fee_past_the_read_cap_is_unconfirmed(monkeypatch):
    db, fee = _owing_with_pending_fee(monkeypatch)
    for n in range(dunning.DEBT_STRIPE_READS):
        item = _stripe().invoice_items.create({"customer": "cus_dunning_1", "amount": 5000})["id"]
        db.subscriptions.rows.append(_sub_row(stripe_subscription_id=f"sub_more_{n}", status="canceled", dunning_ended_owing=True,
                                              dunning_fee_invoice_item_id=item))
    assert asyncio.run(dunning.barn_debt(db, "barn-dunning-1"))["fee_confirmed"] is False


def test_a_claim_in_hand_needs_no_confirming(monkeypatch):
    db, fee = _owing_with_pending_fee(monkeypatch)
    _claim(db)
    assert asyncio.run(dunning.barn_debt(db, "barn-dunning-1"))["fee_confirmed"] is True


def test_the_refusal_states_no_figure_it_couldnt_confirm():
    refusal = dunning.debt_refusal({"fee_cents": 5000, "balance_cents": 12000, "fee_confirmed": False})
    assert "$" not in refusal and "still has a balance" in refusal


def test_the_page_is_told_when_tax_is_added_at_checkout(monkeypatch):
    """With live automatic tax on, the amount on the button is before tax."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    client = _on_the_routes(monkeypatch, db)
    assert client.get("/api/subscriptions/me").json()["debt"]["tax_at_checkout"] is False
    monkeypatch.setenv("STRIPE_LIVE_AUTOMATIC_TAX_ENABLED", "true")
    assert client.get("/api/subscriptions/me").json()["debt"]["tax_at_checkout"] is False  # a test key has none
    monkeypatch.setattr("routes.subscriptions._live_key_in_use", lambda: True)
    assert client.get("/api/subscriptions/me").json()["debt"]["tax_at_checkout"] is True


# ---------------------------------------------------------------------------------------------------------------------
# A Checkout create that gets no definite answer (CodeRabbit, and the lead's ruling, 14 Nov 2026)
# ---------------------------------------------------------------------------------------------------------------------
def _fee_session_params(claim):
    return {"customer": "cus_dunning_1", "mode": "subscription", "metadata": {"dunning_fee_claim": claim["token"]}}


def _create_through_the_route(db, claim):
    from routes import subscriptions as S
    return asyncio.run(S._create_checkout_session(db, _stripe(), _fee_session_params(claim), claim))


def _fee_is_back_as_a_pending_item(db):
    row = db.subscriptions.rows[0]
    return (not str(row.get("dunning_fee_checkout_session_id") or "").startswith("claiming:")
            and row.get("dunning_fee_invoice_item_id") in _stripe().item_facts)


@pytest.mark.parametrize("status, definite", [(400, True), (402, True), (404, True), (409, False), (429, True), (499, True),
                                              (500, False), (502, False), (503, False), (None, False)])
def test_only_an_answer_from_stripe_that_refuses_is_a_definite_no(status, definite):
    """The one definition. A 4xx is Stripe saying no: nothing was created. A 5xx, a timeout and a dropped connection
    are not that: the session may exist."""
    error = _StripeAnswered(status) if status is not None else ConnectionError("no answer")
    assert dunning.create_known_not_to_have_happened(error) is definite
    assert dunning.create_known_not_to_have_happened(TimeoutError("timed out")) is False


@pytest.mark.parametrize("answer", ["lost", "server_error"])
def test_a_fee_checkout_whose_create_got_no_definite_answer_is_expired_before_the_fee_goes_back(monkeypatch, answer):
    """The session was created and its answer never arrived (or came back a 500). It carries the fee line and is
    payable for an hour. Before, the fee was put back at once: a pending item beside a payable session, two ways to
    be charged one fee. Now the session is found by the claim's token and expired first."""
    from fastapi import HTTPException
    db, fee = _owing_with_pending_fee(monkeypatch)
    claim = _claim(db)
    _stripe().session_create = answer
    with pytest.raises(HTTPException) as refused:
        _create_through_the_route(db, claim)
    assert refused.value.status_code == 502
    assert [session["status"] for session in _stripe().session_facts.values()] == ["expired"]
    assert _fee_is_back_as_a_pending_item(db) and not db.subscriptions.rows[0].get(dunning.FEE_CLAIM_HELD)


@pytest.mark.parametrize("answer", ["no_answer", "refused"])
def test_a_fee_checkout_that_was_never_created_gives_the_fee_back_at_once(monkeypatch, answer):
    """Nothing was created: after looking (no answer), or without needing to (Stripe refused)."""
    from fastapi import HTTPException
    db, fee = _owing_with_pending_fee(monkeypatch)
    claim = _claim(db)
    _stripe().session_create = answer
    looked = []
    real = dunning._claim_sessions
    monkeypatch.setattr(dunning, "_claim_sessions", lambda *args: looked.append(1) or real(*args))
    with pytest.raises(HTTPException) as refused:
        _create_through_the_route(db, claim)
    assert refused.value.status_code == 502 and _stripe().session_facts == {}
    assert _fee_is_back_as_a_pending_item(db)
    assert looked == ([] if answer == "refused" else [1])      # a definite refusal releases without a lookup


def test_a_fee_checkout_that_cannot_be_checked_is_held_for_recovery_and_the_person_is_told_when(monkeypatch):
    """No answer, and the lookup fails too: nothing is known, so the fee is not given back blind. The person is not
    left at a dead end: they are told nothing was charged and when to try again, at once and on every press until
    the existing recovery of an abandoned claim does the same work."""
    from fastapi import HTTPException
    from routes import subscriptions as S
    db, fee = _owing_with_pending_fee(monkeypatch)
    claim = _claim(db)
    _stripe().session_create = "lost"
    _stripe().unreadable = True
    with pytest.raises(HTTPException) as held:
        _create_through_the_route(db, claim)
    wait = int(dunning.FEE_CLAIM_ABANDONED_AFTER.total_seconds())
    assert held.value.status_code == 503 and held.value.headers == {"Retry-After": str(wait)}
    assert held.value.detail == ("We couldn't confirm your checkout with our payment processor, so another can't be "
                                 f"started yet. Nothing was charged. Please try again in about {wait // 60} minutes.")
    row = db.subscriptions.rows[0]
    assert _marker(db) == claim["token"] and row[dunning.FEE_CLAIM_HELD]
    assert [session["status"] for session in _stripe().session_facts.values()] == ["open"]
    # The next press, with Stripe readable again: still held, and told how long is left.
    _stripe().unreadable = False
    _stripe().session_create = None
    with pytest.raises(dunning.CheckoutFeeUnavailable) as again:
        _claim(db)
    assert 60 <= again.value.held_for_seconds <= wait
    said = S._fee_unavailable(again.value.held_for_seconds)
    assert said.status_code == 503 and "Nothing was charged" in said.detail and "minute" in said.detail
    # Once the claim counts as abandoned, recovery expires the session and a new claim is taken.
    _abandon(db)
    fresh = _claim(db)
    assert fresh and fresh["token"] != claim["token"]
    assert [session["status"] for session in _stripe().session_facts.values()] == ["expired"]
    assert not db.subscriptions.rows[0].get(dunning.FEE_CLAIM_HELD)


def test_another_checkout_moving_the_fee_right_now_is_still_try_again_in_a_moment(monkeypatch):
    """A claim that is not held as unconfirmed (a double press) says nothing about minutes."""
    from routes import subscriptions as S
    db, fee = _owing_with_pending_fee(monkeypatch)
    _claim(db)
    with pytest.raises(dunning.CheckoutFeeUnavailable) as busy:
        _claim(db)
    assert busy.value.held_for_seconds is None
    assert S._fee_unavailable(None).detail == S.CHECKOUT_RETRY and S._fee_unavailable(None).headers is None


def test_a_lost_fee_checkout_found_completed_is_attached_to_the_debt_not_expired_or_given_back(monkeypatch):
    """It should not be reachable (its URL was in the answer that never arrived), and it is checked all the same: a
    session found complete is not expired, and the fee is not put back as unpaid. The debt's row is pointed at it,
    as if the create had answered, and the paid-in-full check every completed fee session gets judges it."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    claim = _claim(db)
    made = _stripe().items_made
    _session("cs_paid_unseen", "complete", "paid", claim=claim["token"])
    outcome = asyncio.run(dunning.settle_uncertain_fee_checkout(db, claim, client=_stripe()))
    row = db.subscriptions.rows[0]
    assert outcome == "attached" and _marker(db) == "cs_paid_unseen" and row["dunning_fee_owed_cents"] == claim["owed"]
    assert _stripe().session_facts["cs_paid_unseen"]["status"] == "complete" and _stripe().items_made == made
    assert not row.get(dunning.FEE_CLAIM_HELD)


# "Nothing was charged" is said only where it is true (the lead's question, 15 Nov 2026). The held sentence
# (FEE_CHECKOUT_HELD) is shown only for a claim marked held, and a claim is marked held only when the customer's
# sessions could not be listed or one could not be expired: no session was found paid, and none was handed out (the
# create that made it raised, so its URL reached no one). A session found COMPLETE never reaches that sentence.
FEE_UNCONFIRMED_WORDS = ("We couldn't confirm your checkout with our payment processor. Refresh this page in a few "
                         "minutes to see whether your payment went through before you try again.")


def _lost_with_a_paid_session(db, claim, *, claim_changed=False):
    """The create's answer was lost, and the customer's sessions show one carrying this claim that was paid."""
    _session("cs_paid_unseen", "complete", "paid", claim=claim["token"])
    if claim_changed:
        db.subscriptions.rows[0]["dunning_fee_checkout_session_id"] = "claiming:another-request"
    _stripe().session_create = "lost"


@pytest.mark.parametrize("claim_changed", [False, True])
def test_a_paid_session_found_after_a_lost_create_is_never_told_nothing_was_charged(monkeypatch, claim_changed):
    """Found complete, attached to the debt or (its claim changed meanwhile) left as it is: either way the person is
    told to look again, not that nothing was charged, and the fee is not put back as unpaid. Before, a changed claim
    raised inside the settle step and came out as "held", with the held sentence."""
    from fastapi import HTTPException
    from routes import subscriptions as S
    db, fee = _owing_with_pending_fee(monkeypatch)
    claim = _claim(db)
    made = _stripe().items_made
    _lost_with_a_paid_session(db, claim, claim_changed=claim_changed)
    with pytest.raises(HTTPException) as told:
        _create_through_the_route(db, claim)
    assert told.value.status_code == 503 and told.value.detail == S.FEE_CHECKOUT_UNCONFIRMED == FEE_UNCONFIRMED_WORDS
    assert "Nothing was charged" not in told.value.detail
    row = db.subscriptions.rows[0]
    assert not row.get(dunning.FEE_CLAIM_HELD) and _stripe().items_made == made        # not held, nothing put back
    assert _marker(db) == ("claiming:another-request" if claim_changed else "cs_paid_unseen")
    assert _stripe().session_facts["cs_paid_unseen"]["status"] == "complete"
    # The session the lost create made is not left payable beside the paid one.
    assert [s["status"] for s in _stripe().session_facts.values() if s["id"] != "cs_paid_unseen"] == ["expired"]


def test_the_settle_step_names_a_paid_session_whose_claim_changed(monkeypatch):
    db, fee = _owing_with_pending_fee(monkeypatch)
    claim = _claim(db)
    _lost_with_a_paid_session(db, claim, claim_changed=True)
    outcome = asyncio.run(dunning.settle_uncertain_fee_checkout(db, claim, client=_stripe()))
    assert outcome == "paid_not_attached" and not db.subscriptions.rows[0].get(dunning.FEE_CLAIM_HELD)


def test_a_paid_session_whose_attach_write_fails_is_not_marked_held(monkeypatch):
    """The write that points the debt at a paid session fails (the database, not Stripe). That is not "nothing is
    known about Stripe": the claim is not marked held, so the held sentence is never shown for it. The error goes up."""
    db, fee = _owing_with_pending_fee(monkeypatch)
    claim = _claim(db)
    _lost_with_a_paid_session(db, claim)
    real = db.subscriptions.update_one

    async def attach_fails(query, update, upsert=False):
        if "dunning_fee_owed_cents" in (update or {}).get("$set", {}):
            raise RuntimeError("the database did not answer")
        return await real(query, update, upsert=upsert)

    monkeypatch.setattr(db.subscriptions, "update_one", attach_fails)
    with pytest.raises(RuntimeError):
        asyncio.run(dunning.settle_uncertain_fee_checkout(db, claim, client=_stripe()))
    assert not db.subscriptions.rows[0].get(dunning.FEE_CLAIM_HELD)


def test_a_claim_is_marked_held_only_when_stripe_could_not_be_read_or_a_session_expired(monkeypatch):
    """The two ways to "held", each with no session found paid: the listing fails, or an open session's expiry
    does. Both leave the claim in place for the recovery of an abandoned claim."""
    for failing in ("listing", "expiry"):
        db, fee = _owing_with_pending_fee(monkeypatch)
        claim = _claim(db)
        _stripe().session_create = "lost"
        with pytest.raises(Exception):
            asyncio.run(_stripe_create(claim))
        if failing == "listing":
            _stripe().unreadable = True
        else:
            monkeypatch.setattr(type(_stripe().v1.checkout.sessions), "expire",
                                lambda self, session_id: (_ for _ in ()).throw(ConnectionError("no answer")))
        outcome = asyncio.run(dunning.settle_uncertain_fee_checkout(db, claim, client=_stripe()))
        assert outcome == "held" and db.subscriptions.rows[0][dunning.FEE_CLAIM_HELD], failing
        assert _marker(db) == claim["token"], failing
        assert [s["status"] for s in _stripe().session_facts.values()] == ["open"], failing


async def _stripe_create(claim):
    return _stripe().v1.checkout.sessions.create(params=_fee_session_params(claim))


# ---------------------------------------------------------------------------------------------------------------------
# Round two (lead's rulings 3, 4 and 8, 18 Nov 2026; review S3, S4, N1)
# ---------------------------------------------------------------------------------------------------------------------
HELD_WORDS = ("We couldn't confirm your checkout with our payment processor, so another can't be started yet. "
              "Nothing was charged. Please try again in about 15 minutes.")


def _release_fails(monkeypatch):
    async def fails(*_a, **_k):
        raise ConnectionError("Stripe unreachable")
    monkeypatch.setattr(dunning, "_restore_and_record", fails)


@pytest.mark.parametrize("answer", ["refused", "no_answer"])
def test_a_fee_that_cannot_be_put_back_is_held_and_the_person_is_told_when(monkeypatch, answer):
    """S3: the create failed and nothing was made (Stripe refused it, or looked for and not found), but putting the
    fee back failed. The claim is marked held, so this press and every press after it until the recovery are told
    nothing was charged and when to try again, never "try again in a moment"."""
    from fastapi import HTTPException
    db, fee = _owing_with_pending_fee(monkeypatch)
    claim = _claim(db)
    _stripe().session_create = answer
    _release_fails(monkeypatch)
    with pytest.raises(HTTPException) as held:
        _create_through_the_route(db, claim)
    wait = int(dunning.FEE_CLAIM_ABANDONED_AFTER.total_seconds())
    assert (held.value.status_code, held.value.detail, held.value.headers) == (503, HELD_WORDS, {"Retry-After": str(wait)})
    assert _marker(db) == claim["token"] and db.subscriptions.rows[0][dunning.FEE_CLAIM_HELD]
    with pytest.raises(dunning.CheckoutFeeUnavailable) as again:
        _claim(db)
    assert again.value.held_for_seconds and again.value.held_for_seconds <= wait


def test_release_checkout_fee_says_whether_the_fee_went_back(monkeypatch):
    db, fee = _owing_with_pending_fee(monkeypatch)
    claim = _claim(db)
    assert asyncio.run(dunning.release_checkout_fee(db, dict(claim), client=_stripe())) is True
    db, fee = _owing_with_pending_fee(monkeypatch)
    claim = _claim(db)
    _release_fails(monkeypatch)
    assert asyncio.run(dunning.release_checkout_fee(db, claim, client=_stripe())) is False
    assert db.subscriptions.rows[0][dunning.FEE_CLAIM_HELD]


def test_the_held_answer_through_the_real_checkout_route_carries_retry_after(monkeypatch):
    """The review's untested case: through the endpoint, no definite answer and the sessions cannot be listed."""
    calls = []
    db = _route_db()
    response = _route_checkout(monkeypatch, calls, db, fail_create=True, unlisted=True)
    wait = int(dunning.FEE_CLAIM_ABANDONED_AFTER.total_seconds())
    assert response.status_code == 503, response.text
    assert response.json()["detail"] == HELD_WORDS and response.headers["Retry-After"] == str(wait)


def _plan_session_params(claim, customer):
    """A plan Checkout carrying the fee opens on the ACCOUNT's customer (``_ensure_stripe_customer``), which need not
    be the one the ended plan's row carries."""
    return {"customer": customer, "mode": "subscription", "metadata": {"dunning_fee_claim": claim["token"]}}


def test_a_lost_plan_checkout_on_the_accounts_customer_is_found_and_expired(monkeypatch):
    """S4: the settle step lists the session's own customer, put on the claim before the create. Listing the row's
    customer, it found nothing and put the fee back beside a session that was still open."""
    from fastapi import HTTPException
    from routes import subscriptions as S
    db, fee = _owing_with_pending_fee(monkeypatch)
    claim = _claim(db)
    _stripe().session_create = "lost"
    with pytest.raises(HTTPException) as refused:
        asyncio.run(S._create_checkout_session(db, _stripe(), _plan_session_params(claim, "cus_account"), claim))
    assert refused.value.status_code == 502
    assert [(s["customer"], s["status"]) for s in _stripe().session_facts.values()] == [("cus_account", "expired")]
    assert _fee_is_back_as_a_pending_item(db)


def test_the_recovery_of_an_abandoned_claim_lists_the_sessions_customer_too(monkeypatch):
    """S4, after a restart: the claim's session customer is on the row, so the recovery finds the open session on the
    account's customer and expires it before the fee comes back."""
    from fastapi import HTTPException
    from routes import subscriptions as S
    db, fee = _owing_with_pending_fee(monkeypatch)
    claim = _claim(db)
    _stripe().session_create = "lost"
    _stripe().unreadable = True
    with pytest.raises(HTTPException):
        asyncio.run(S._create_checkout_session(db, _stripe(), _plan_session_params(claim, "cus_account"), claim))
    assert db.subscriptions.rows[0]["dunning_fee_claim_customer"] == "cus_account"
    _stripe().unreadable = False
    _stripe().session_create = None
    _abandon(db)
    fresh = _claim(db)
    assert fresh and fresh["token"] != claim["token"]
    assert [(s["customer"], s["status"]) for s in _stripe().session_facts.values()] == [("cus_account", "expired")]
    assert not db.subscriptions.rows[0].get("dunning_fee_claim_customer")   # the new claim's own, none yet


def test_a_session_on_the_rows_own_customer_records_no_second_customer(monkeypatch):
    from routes import subscriptions as S
    db, fee = _owing_with_pending_fee(monkeypatch)
    claim = _claim(db)
    asyncio.run(S._create_checkout_session(db, _stripe(), _fee_session_params(claim), claim))
    assert "dunning_fee_claim_customer" not in db.subscriptions.rows[0]


# ---------------------------------------------------------------------------------------------------------------------
# Round two, 5a: the delinquent holder's stage is put back on the barn by compare-and-set (CodeRabbit, 15 Nov 2026)
# ---------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("mirrors_change", [True, False])
def test_a_holder_restricted_while_its_stage_is_put_back_is_not_lowered(monkeypatch, mirrors_change):
    """An old debt is settled while the barn's new plan is past due at warning, so the barn is given the holder's
    own stage back (``_put_back_holders_stage``). Between that loop's read of the holder and its write to the barn,
    the holder's own sync moves it to restricted and stamps the barn. Two shapes, one for each guard:
    - the stamp changes the barn's mirrors (the old debt ended at suspended, so the barn showed suspended): the
      compare-and-set sees it, and no lower stage ever lands on the barn after the stamp;
    - the stamp writes the values the barn already shows (the old debt ended restricted), which no compare on the
      mirrors can see: the holder read again after the write shows it moved, and the barn ends restricted."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _held()
    _at(db, 0)
    _at(db, 46)   # the $50 reinstatement fee is billed as a pending invoice item
    fee = db.subscriptions.rows[0].get("dunning_fee_invoice_item_id")
    if mirrors_change:
        _at(db, 50, "canceled")   # ended owing at suspended
    else:
        _at(db, 61)
        _at(db, 62, "canceled")   # ended owing restricted
    _resubscribe(db)
    _paid(db, "sub_new", fee)
    _at(db, 70, sub="sub_new")
    holder = next(row for row in db.subscriptions.rows if row["stripe_subscription_id"] == "sub_new")
    assert holder["dunning_stage"] == dunning.STAGE_WARNING
    barn_row = db.barns.rows[0]
    before = (dunning.STAGE_SUSPENDED, False) if mirrors_change else (dunning.STAGE_RESTRICTED, True)
    assert (barn_row["dunning_stage"], barn_row["dunning_restricted"]) == before
    entered, advanced, landed = [], [], []
    real_put_back, real_write = dunning._put_back_holders_stage, db.barns.update_one

    async def put_back(*args, **kwargs):
        entered.append(1)
        return await real_put_back(*args, **kwargs)

    async def barn_write(query, update, upsert=False):
        if entered and not advanced:
            # The loop has read the holder and is about to write: the holder's own sync lands now, its row first,
            # then its stamp on the barn.
            advanced.append(1)
            holder.update(dunning_stage=dunning.STAGE_RESTRICTED)
            barn_row.update(dunning_stage=dunning.STAGE_RESTRICTED, dunning_restricted=True)
        written = await real_write(query, update, upsert=upsert)
        if advanced and written.matched_count and "dunning_stage" in (update or {}).get("$set", {}):
            landed.append(update["$set"]["dunning_stage"])
        return written

    monkeypatch.setattr(dunning, "_put_back_holders_stage", put_back)
    monkeypatch.setattr(db.barns, "update_one", barn_write)
    _paid(db, "sub_dunning_1")
    assert entered and advanced, "the holder's stage was put back, and the sync landed inside that write"
    assert (barn_row["dunning_stage"], barn_row["dunning_restricted"]) == (dunning.STAGE_RESTRICTED, True)
    if mirrors_change:
        assert dunning.STAGE_WARNING not in landed, landed   # the stale stage never landed over the stamp


# ---------------------------------------------------------------------------------------------------------------------
# Round two, 5b: a fee payment recovered from a dispute is recorded with the payment's own figures (CodeRabbit, 15 Nov)
# ---------------------------------------------------------------------------------------------------------------------
PAID_AT, DISPUTED_AT = 1763000000, 1763500000


def test_a_partial_dispute_of_a_fee_whose_session_webhook_was_lost_records_the_payment_as_it_was(monkeypatch):
    """A Dispute's amount is what is disputed (it can be part of the payment) and its created is when the dispute was
    opened. The fee_paid fact recovered from it takes the payment intent's amount received and its time; the dispute
    fact keeps the dispute's own."""
    from routes import subscriptions_webhook_handlers as handlers

    db, process_event = _fee_event_db(monkeypatch)
    monkeypatch.setattr(handlers, "_read_fee_payment_intent", lambda pi_id: {
        "id": pi_id, "metadata": FEE_METADATA, "amount_received": 5000, "created": PAID_AT})
    dispute = {"id": "dp_fee", "object": "dispute", "payment_intent": "pi_fee", "amount": 1000, "created": DISPUTED_AT,
               "status": "needs_response", "reason": "product_unacceptable"}
    _process(db, process_event, ("evt_dispute", "charge.dispute.created", dispute))
    ledger = _ledger(db)
    assert (ledger["fee_paid"]["amount_cents"], ledger["fee_paid"]["at"]) == (5000, handlers._ts_to_iso(PAID_AT))
    assert ledger["disputed"]["amount_cents"] == 1000


def test_a_dispute_after_the_fee_was_recorded_reads_no_payment_intent(monkeypatch):
    """The session's webhook recorded the payment: the dispute has nothing to recover and asks Stripe nothing more."""
    from routes import subscriptions_webhook_handlers as handlers

    db, process_event = _fee_event_db(monkeypatch)
    _process(db, process_event, ("evt_fee", "checkout.session.completed", FEE_SESSION))
    reads = []
    monkeypatch.setattr(handlers, "_read_fee_payment_intent", lambda pi_id: reads.append(pi_id) or {"id": pi_id})
    dispute = {"id": "dp_fee", "object": "dispute", "payment_intent": "pi_fee", "amount": 1000, "created": DISPUTED_AT,
               "status": "needs_response"}
    _process(db, process_event, ("evt_dispute", "charge.dispute.created", dispute))
    assert reads == [] and _ledger(db)["fee_paid"]["amount_cents"] == 5000


def test_a_dispute_whose_payment_figures_cannot_be_read_records_no_payment(monkeypatch):
    """Never the dispute's figures as the payment's: without the intent's amount received, no fee_paid is recovered
    here (a later refund, or the tick's settle, still sees the payment at Stripe). The dispute itself is recorded."""
    from routes import subscriptions_webhook_handlers as handlers

    db, process_event = _fee_event_db(monkeypatch)
    monkeypatch.setattr(handlers, "_read_fee_payment_intent", lambda pi_id: {"id": pi_id, "metadata": FEE_METADATA})
    dispute = {"id": "dp_fee", "object": "dispute", "payment_intent": "pi_fee", "amount": 1000, "created": DISPUTED_AT,
               "status": "needs_response"}
    _process(db, process_event, ("evt_dispute", "charge.dispute.created", dispute))
    ledger = _ledger(db)
    assert "fee_paid" not in ledger and ledger["disputed"]["amount_cents"] == 1000


def test_a_dispute_whose_payment_read_fails_records_no_payment(monkeypatch):
    """Phase C, 22 Nov 2026 (the mutant that recorded a payment when this read failed survived: no test reached the
    branch). The dispute is tied back to its barn by one read of the payment intent; the read of the payment's
    figures then fails for a reason that is not a blip (Stripe refuses the key, say). Nothing is recovered: no
    fee_paid fact is made up. The dispute itself is recorded."""
    from routes import subscriptions_webhook_handlers as handlers

    db, process_event = _fee_event_db(monkeypatch)
    reads = []

    def read(pi_id):
        reads.append(pi_id)
        if len(reads) > 1:
            raise ValueError("the figures could not be read")
        return {"id": pi_id, "metadata": FEE_METADATA, "amount_received": 5000, "created": PAID_AT}
    monkeypatch.setattr(handlers, "_read_fee_payment_intent", read)
    dispute = {"id": "dp_fee", "object": "dispute", "payment_intent": "pi_fee", "amount": 1000, "created": DISPUTED_AT,
               "status": "needs_response"}
    _process(db, process_event, ("evt_dispute", "charge.dispute.created", dispute))
    ledger = _ledger(db)
    assert len(reads) == 2, reads
    assert "fee_paid" not in ledger and ledger["disputed"]["amount_cents"] == 1000


# ---------------------------------------------------------------------------------------------------------------------
# Round two, 5c: an unfinished end check stays retryable (CodeRabbit, 15 Nov 2026; the lead's ruling, 18 Nov)
# ---------------------------------------------------------------------------------------------------------------------
PENDING = "dunning_end_check_pending"


def _stripe_says(monkeypatch, status):
    from routes import subscriptions_webhook_handlers as handlers
    monkeypatch.setattr(handlers, "_retrieve_stripe_subscription", lambda sid: {
        "id": sid, "object": "subscription", "status": status, "customer": "cus_dunning_1", "items": {"data": [{}]}})


def _end_checks(monkeypatch, fail_first=False):
    """Counts the end checks the operator resync runs; ``fail_first`` makes the first one raise, as a Stripe read
    inside it can."""
    real, ran = dunning.record_subscription_ended, []

    async def counted(db, subscription_id, **kw):
        ran.append(subscription_id)
        if fail_first and len(ran) == 1:
            raise ConnectionError("Stripe unreachable")
        return await real(db, subscription_id, **kw)

    monkeypatch.setattr(dunning, "record_subscription_ended", counted)
    return ran


def test_a_failure_between_the_ended_write_and_the_end_check_heals_at_the_next_resync(monkeypatch):
    """The first resync stores the end (Stripe says canceled) and its end check then fails: the operator sees the
    error. Before, their retry read the row as already cancelled and unmarked, skipped the check, and answered
    success, and the debt was never marked. The pending check is recorded before the ended write, so the retry
    runs it, and it clears once it has run."""
    from routes import subscriptions_webhook_handlers as handlers

    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _event_db()
    _invoice(db, "sub_dunning_1", "in_old")
    _stripe_says(monkeypatch, "canceled")
    ran = _end_checks(monkeypatch, fail_first=True)
    with pytest.raises(ConnectionError):
        asyncio.run(handlers.resync_subscription_from_stripe(db, "sub_dunning_1"))
    row = db.subscriptions.rows[0]
    assert (row["status"], row.get("dunning_ended_owing")) == ("canceled", None)
    asyncio.run(handlers.resync_subscription_from_stripe(db, "sub_dunning_1"))
    assert ran == ["sub_dunning_1", "sub_dunning_1"]          # the retry ran the check
    row = db.subscriptions.rows[0]
    assert row["dunning_ended_owing"] is True and db.barns.rows[0]["dunning_restricted"] is True
    assert row[PENDING] is False                              # and it cleared once it had run


def test_a_row_cancelled_before_this_change_is_resynced_exactly_as_before(monkeypatch):
    """The 3 Nov forward-only rule: a legacy row (cancelled locally, never marked) gets no pending check, and the
    resync runs no end check for it, as today."""
    from routes import subscriptions_webhook_handlers as handlers

    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _event_db()
    db.subscriptions.rows[0].update(status="canceled")
    _invoice(db, "sub_dunning_1", "in_old")
    _stripe_says(monkeypatch, "canceled")
    ran = _end_checks(monkeypatch)
    asyncio.run(handlers.resync_subscription_from_stripe(db, "sub_dunning_1"))
    row = db.subscriptions.rows[0]
    assert ran == [] and PENDING not in row and not row.get("dunning_ended_owing")


def test_the_cancel_webhook_clears_the_pending_check_once_it_has_run(monkeypatch):
    """The deleted webhook records the pending check before its ended write and clears it when the check has run;
    an update that reports the end leaves it pending, for the deleted webhook or a resync to run."""
    monkeypatch.setenv("FINANCE_FEATURES", "")
    _fake_stripe(monkeypatch)
    db = _event_db()
    _invoice(db, "sub_dunning_1", "in_old")
    from routes.subscriptions_webhook_handlers import process_event
    ended = {"id": "sub_dunning_1", "object": "subscription", "status": "canceled", "customer": "cus_dunning_1",
             "items": {"data": [{}]}}
    _process(db, process_event, ("evt_updated_end", "customer.subscription.updated", ended))
    assert db.subscriptions.rows[0][PENDING] is True
    _process(db, process_event, ("evt_deleted", "customer.subscription.deleted", ended))
    row = db.subscriptions.rows[0]
    assert (row[PENDING], row["dunning_ended_owing"]) == (False, True)
