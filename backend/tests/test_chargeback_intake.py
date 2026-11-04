"""FF-34-R005 slice C1 (lead, 1 Nov 2026): a chargeback on a payment that is not a subscription
is recorded as a case, matched to our own recorded payment, never guessed, never "fraud", and
never a ledger or fund change. Through the real webhook dispatcher; real Mongo, private database.
"""
import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import motor.motor_asyncio
import pytest

from core import chargeback_intake as C
from routes import subscriptions_webhook_handlers as H

NOW = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
DUE = int((NOW + timedelta(days=7)).timestamp())


@pytest.fixture(autouse=True)
def _no_real_stripe(monkeypatch):
    """A dispute that isn't a subscription's reads its payment intent for a reinstatement fee (#960): no network here."""
    monkeypatch.setattr(H, "_retrieve_stripe_payment_intent", lambda pi_id: {"id": pi_id, "metadata": {}})


def _scenario(callback, monkeypatch, *, on=True):
    monkeypatch.setenv("FINANCE_FEATURES", "chargebacks" if on else "")

    async def run():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = client[f"{os.environ.get('DB_NAME', 'equinesync_test')}_chargeback_{uuid.uuid4().hex[:8]}"]
        try:
            await callback(db)
        finally:
            await client.drop_database(db.name)
            client.close()
    asyncio.run(run())


def _event(etype, dispute, created=None):
    return {"id": f"evt_{uuid.uuid4().hex[:12]}", "type": etype, "created": int((created or NOW).timestamp()),
            "data": {"object": dispute}}


def _dispute(dispute_id="du_1", pi="pi_inv", amount=10500, status="needs_response", reason="fraudulent", **over):
    return {"id": dispute_id, "object": "dispute", "payment_intent": pi, "charge": "ch_1", "amount": amount,
            "currency": "usd", "status": status, "reason": reason, "evidence_details": {"due_by": DUE}, **over}


async def _paid_invoice(db, pi="pi_inv", **over):
    ledger = {"version": "invoice-allocation-ledger-v1", "currency": "USD", "issued_cents": 10000, "entries": [
        {"id": "processor:cs_1", "kind": "processor_payment", "currency": "USD", "amount_cents": 10000,
         "charged_cents": 10500, "evidence_reference": pi, "payment_basis": "verified_processor_terminal_event"}]}
    await db.invoices.insert_one({"id": "inv-1", "barn_id": "barn-1", "status": "paid", "total": 100, "currency": "USD",
                                  "created_by_user_id": "trainer-1", "created_by_role": "trainer", "issuer_kind": "trainer_program",
                                  "owner_id": "owner-1", "invoice_number": "INV-7", "financial_ledger": ledger, **over})
    return ledger


def test_a_chargeback_on_an_invoice_payment_opens_a_neutral_case_and_tells_the_issuer(monkeypatch):
    async def check(db):
        ledger = await _paid_invoice(db)
        status, body = await H.process_event(db, _event("charge.dispute.created", _dispute()))
        assert status == 200 and body["handled"] is True
        case = await db.dispute_cases.find_one({"id": "chargeback-du_1"}, {"_id": 0})
        assert (case["kind"], case["status"], case["respondent_user_id"]) == ("chargeback", "received", "trainer-1")
        # Not a provider-invoice row: no bare invoice_id, its own source (agreed with Providers, 1 Nov).
        assert "invoice_id" not in case and case["source"] == "processor" and case["subject"] == {"type": "invoice", "id": "inv-1", "label": "invoice INV-7"}
        assert case["claimed_amount_cents"] == 10500 and case["processor"]["reason"] == "fraudulent"
        assert {(link["type"], link["id"], link["verified"]) for link in case["links"]} == {
            ("stripe_dispute", "du_1", True), ("payment_intent", "pi_inv", True)}
        assert "fraud" not in case["reason_text"].lower() and "did not recognise or authorise" in case["reason_text"]
        assert case["evidence"] == [] and case["responses"] == [] and case["version"] == 1
        # Records only: the invoice, its ledger and its status are untouched.
        invoice = await db.invoices.find_one({"id": "inv-1"}, {"_id": 0})
        assert invoice["financial_ledger"] == ledger and invoice["status"] == "paid"
        [note] = await db.notifications.find({}, {"_id": 0}).to_list(5)
        assert note["user_id"] == "trainer-1" and note["event_type"] == "billing.chargeback"
        assert "$105.00" in note["summary"] and "INV-7" in note["summary"] and "fraud" not in note["summary"].lower()
        assert await db.notifications.count_documents({"user_id": "owner-1"}) == 0  # issuer only (lead, 1 Nov)
    _scenario(check, monkeypatch)


def test_the_case_follows_the_latest_stage_and_out_of_order_events_never_take_it_back(monkeypatch):
    async def check(db):
        await _paid_invoice(db)
        closed = _event("charge.dispute.closed", _dispute(status="won"), created=NOW + timedelta(days=9))
        created = _event("charge.dispute.created", _dispute(status="needs_response"), created=NOW)
        assert (await H.process_event(db, closed))[0] == 200          # the close arrives first
        assert (await H.process_event(db, created))[0] == 200         # then the late creation
        case = await db.dispute_cases.find_one({"id": "chargeback-du_1"}, {"_id": 0})
        assert (case["status"], case["processor"]["status"]) == ("externally_confirmed", "won")
        assert [e["processor_status"] for e in case["events"]] == ["won", "needs_response"]  # both kept, once each
        await C.handle(db, created)                                    # the same event again, past the webhook log
        case = await db.dispute_cases.find_one({"id": "chargeback-du_1"}, {"_id": 0})
        assert len(case["events"]) == 2 and case["version"] == 2       # applied once (processor_event_ids)
        notes = sorted(n["id"] for n in await db.notifications.find({}).to_list(5))
        assert notes == ["chargeback-du_1-externally_confirmed-trainer-1"]  # no notice for a stage already passed
    _scenario(check, monkeypatch)


def test_a_dispute_matching_no_payment_or_more_than_one_is_kept_for_review_never_linked(monkeypatch):
    async def check(db):
        await _paid_invoice(db)
        await db.trainer_package_purchases.insert_one({"id": "tpp-x", "stripe_payment_intent_id": "pi_inv", "trainer_user_id": "t2",
                                                       "amount_cents": 5000})
        for dispute, reason in ((_dispute("du_none", pi="pi_unknown"), "no_recorded_payment"),
                                (_dispute("du_two"), "more_than_one_recorded_payment")):
            status, body = await H.process_event(db, _event("charge.dispute.created", dispute))
            assert status == 200
            review = await db[C.REVIEWS].find_one({"_id": dispute["id"]})
            assert review["reason"] == reason and review["state"] == "needs_review"
        assert await db.dispute_cases.count_documents({}) == 0 and await db.notifications.count_documents({}) == 0
    _scenario(check, monkeypatch)


def test_an_amount_over_the_charge_or_another_currency_is_kept_for_review(monkeypatch):
    async def check(db):
        await db.trainer_package_purchases.insert_one({"id": "tpp-1", "barn_id": "barn-1", "stripe_payment_intent_id": "pi_pkg",
                                                       "trainer_user_id": "trainer-1", "purchased_by_user_id": "owner-1",
                                                       "amount_cents": 16050, "package_name": "Ten lessons"})
        await H.process_event(db, _event("charge.dispute.created", _dispute("du_over", pi="pi_pkg", amount=16051)))
        await H.process_event(db, _event("charge.dispute.created", _dispute("du_eur", pi="pi_pkg", currency="eur")))
        reasons = {r["_id"]: r["reason"] for r in await db[C.REVIEWS].find({}).to_list(5)}
        assert reasons == {"du_over": "amount_differs_from_payment", "du_eur": "currency_differs"}
        ok = await H.process_event(db, _event("charge.dispute.created", _dispute("du_pkg", pi="pi_pkg", amount=16050,
                                                                                 reason="product_not_received")))
        assert ok[1]["handled"] is True
        case = await db.dispute_cases.find_one({"id": "chargeback-du_pkg"}, {"_id": 0})
        assert (case["subject"]["type"], case["respondent_user_id"]) == ("trainer_package_purchase", "trainer-1") and "invoice_id" not in case
        assert case["reason_text"] == "The cardholder says the service was not received."
    _scenario(check, monkeypatch)


def test_switched_off_a_non_subscription_dispute_is_acknowledged_as_before(monkeypatch):
    async def check(db):
        await _paid_invoice(db)
        status, body = await H.process_event(db, _event("charge.dispute.created", _dispute()))
        assert status == 200 and body["status"] == H.STATUS_NOT_SUBSCRIPTION
        assert await db.dispute_cases.count_documents({}) == 0 and await db[C.REVIEWS].count_documents({}) == 0
    _scenario(check, monkeypatch, on=False)


def test_the_founder_script_counts_dropped_dispute_events_read_only(monkeypatch):
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location(
        "dropped_dispute_events", Path(__file__).resolve().parents[1] / "scripts" / "dropped_dispute_events.py")
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)

    async def check(db):
        await db.billing_events.insert_many([
            {"stripe_event_id": "evt_a", "event_type": "charge.dispute.created", "processing_status": "not_subscription_event",
             "object_id": "du_a", "event_created_at": "2026-10-01T00:00:00+00:00"},
            {"stripe_event_id": "evt_b", "event_type": "charge.dispute.closed", "processing_status": "not_subscription_event",
             "object_id": "du_a", "event_created_at": "2026-10-20T00:00:00+00:00"},
            {"stripe_event_id": "evt_c", "event_type": "charge.dispute.created", "processing_status": "ok",
             "object_id": "du_sub", "event_created_at": "2026-10-02T00:00:00+00:00"},
            {"stripe_event_id": "evt_d", "event_type": "charge.refunded", "processing_status": "not_subscription_event",
             "object_id": "ch_1", "event_created_at": "2026-10-03T00:00:00+00:00"},
            {"stripe_event_id": "evt_e", "event_type": "charge.dispute.created", "processing_status": "not_subscription_event",
             "object_id": "du_old", "event_created_at": "2026-09-01T00:00:00+00:00"},
            {"stripe_event_id": "evt_f", "event_type": "charge.dispute.created", "processing_status": "unknown_event",
             "object_id": "du_unknown", "event_created_at": "2026-08-20T00:00:00+00:00"}])
        before = await db.billing_events.count_documents({})
        result = await script.inventory(db, "2026-09-18")
        assert (result["dropped_event_count"], result["dispute_count"]) == (2, 1)
        assert result["disputes"][0]["dispute_id"] == "du_a" and len(result["disputes"][0]["events"]) == 2
        everything = await script.inventory(db, None)
        assert everything["dispute_count"] == 3                     # an unknown_event (before handling) is counted too
        assert everything["log_coverage_starts"] == "2026-08-20T00:00:00+00:00"
        assert await db.billing_events.count_documents({}) == before
    _scenario(check, monkeypatch)


def test_every_finance_written_case_meets_the_store_row_contract():
    import pytest
    from core.dispute_case_contract import validate_row
    good = {"id": "chargeback-du_1", "kind": "chargeback", "status": "received", "source": "processor", "version": 1,
            "opened_by": "processor",
            "respondent_user_id": "trainer-1", "links": [{"type": "stripe_dispute", "id": "du_1", "verified": True, "asserted_by": "processor"}],
            "evidence": [], "responses": [], "information_requests": [], "events": []}
    assert validate_row(good) is good
    for broken in ({**good, "kind": "fraud"}, {**good, "version": 0}, {**good, "respondent_user_id": ""},
                   {**good, "links": [{"type": "guess", "id": "x", "verified": True, "asserted_by": "processor"}]},
                   {**good, "links": [{"type": "stripe_dispute", "id": "du_1", "verified": "yes", "asserted_by": "processor"}]},
                   {k: v for k, v in good.items() if k != "events"}, {k: v for k, v in good.items() if k != "source"}):
        with pytest.raises(ValueError):
            validate_row(broken)


# ---- Review of #883 ----

def test_while_providers_routes_are_unguarded_a_chargeback_is_kept_for_review(monkeypatch):
    """Providers' /disputes routes act on any row they can read until Providers' guard lands, so
    while Providers' disputes are on a matched chargeback is kept for review, never a case a party
    could move. With Providers' guard marker set, the case is recorded."""
    from core import dispute_cases

    async def check(db):
        await _paid_invoice(db)
        monkeypatch.setenv("PROVIDER_FEATURES", "disputes")
        # Explicit both ways: main now carries Providers' guard (#884), so the unguarded state is set here.
        monkeypatch.setattr(dispute_cases, C.PROVIDER_GUARD_MARKER, False, raising=False)
        await H.process_event(db, _event("charge.dispute.created", _dispute()))
        assert (await db[C.REVIEWS].find_one({"_id": "du_1"}))["reason"] == "case_routes_not_yet_guarded"
        assert await db.dispute_cases.count_documents({}) == 0
        monkeypatch.setattr(dispute_cases, C.PROVIDER_GUARD_MARKER, True, raising=False)
        await H.process_event(db, _event("charge.dispute.created", _dispute("du_2")))
        assert await db.dispute_cases.count_documents({"id": "chargeback-du_2"}) == 1
    _scenario(check, monkeypatch)


def test_with_providers_guard_on_main_a_matched_chargeback_records_a_case_while_their_disputes_are_on(monkeypatch):
    """#884 is on main: Providers' routes serve only their own rows, so with PROVIDER_FEATURES=disputes
    on a matched chargeback is a case (the marker as shipped, not patched)."""
    from core import dispute_cases

    async def check(db):
        assert getattr(dispute_cases, C.PROVIDER_GUARD_MARKER, False) is True
        await _paid_invoice(db)
        monkeypatch.setenv("PROVIDER_FEATURES", "disputes")
        status, body = await H.process_event(db, _event("charge.dispute.created", _dispute()))
        assert status == 200 and body["handled"] is True
        assert await db.dispute_cases.count_documents({"id": "chargeback-du_1"}) == 1
        assert await db[C.REVIEWS].count_documents({}) == 0
    _scenario(check, monkeypatch)


def test_a_notice_lost_before_is_written_when_the_event_is_redelivered(monkeypatch):
    import pytest

    async def check(db):
        await _paid_invoice(db)
        real, calls = C._notify, {"n": 0}

        async def lost_once(db_, case, payment):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("notification store unavailable")
            return await real(db_, case, payment)
        monkeypatch.setattr(C, "_notify", lost_once)
        event = _event("charge.dispute.created", _dispute())
        with pytest.raises(RuntimeError):
            await C.handle(db, event)                 # the webhook answers 502 and the processor redelivers
        assert await db.dispute_cases.count_documents({}) == 1 and await db.notifications.count_documents({}) == 0
        await C.handle(db, event)
        assert await db.notifications.count_documents({"_id": "chargeback-du_1-received-trainer-1"}) == 1
        await C.handle(db, event)
        assert await db.notifications.count_documents({}) == 1
    _scenario(check, monkeypatch)


def test_an_unknown_charged_amount_is_kept_for_review_and_a_provider_invoice_is_matched(monkeypatch):
    async def check(db):
        await db.trainer_package_purchases.insert_one({"id": "tpp-legacy", "stripe_payment_intent_id": "pi_legacy",
                                                       "trainer_user_id": "trainer-1"})  # no charged amount recorded
        await H.process_event(db, _event("charge.dispute.created", _dispute("du_legacy", pi="pi_legacy", amount=100)))
        assert (await db[C.REVIEWS].find_one({"_id": "du_legacy"}))["reason"] == "charge_amount_unknown"
        await db.provider_invoices.insert_one({"id": "pinv-1", "stripe_payment_intent_id": "pi_prov", "provider_user_id": "farrier-1",
                                               "owner_id": "owner-1", "currency": "USD", "amount_charged_cents": 8560,
                                               "invoice_number": "P-12"})
        await H.process_event(db, _event("charge.dispute.created", _dispute("du_prov", pi="pi_prov", amount=8560)))
        case = await db.dispute_cases.find_one({"id": "chargeback-du_prov"}, {"_id": 0})
        assert (case["subject"]["type"], case["respondent_user_id"], case["source"]) == ("provider_invoice", "farrier-1", "processor")
        assert "invoice_id" not in case
    _scenario(check, monkeypatch)


def test_a_close_with_a_status_not_yet_known_is_still_a_close_and_an_older_event_in_a_stage_changes_nothing(monkeypatch):
    async def check(db):
        await _paid_invoice(db)
        await H.process_event(db, _event("charge.dispute.created", _dispute(status="under_review"), created=NOW + timedelta(days=2)))
        await H.process_event(db, _event("charge.dispute.created", _dispute(status="warning_under_review", amount=9000), created=NOW))
        case = await db.dispute_cases.find_one({"id": "chargeback-du_1"}, {"_id": 0})
        assert (case["processor"]["status"], case["claimed_amount_cents"]) == ("under_review", 10500)  # the older one did not win
        await H.process_event(db, _event("charge.dispute.closed", _dispute(status="a_status_stripe_adds_later"),
                                         created=NOW + timedelta(days=5)))
        assert (await db.dispute_cases.find_one({"id": "chargeback-du_1"}))["status"] == "externally_confirmed"
    _scenario(check, monkeypatch)


def test_switched_on_a_subscription_charge_dispute_keeps_its_own_path(monkeypatch):
    from core import subscription_payment_ledger as ledger

    async def check(db):
        await db.subscriptions.insert_one({"id": "sub_a", "barn_id": "barn_a", "stripe_subscription_id": "sub_a",
                                           "stripe_customer_id": "cus_a", "status": "active"})
        await db.subscription_invoices.insert_one({"stripe_invoice_id": "in_1", "barn_id": "barn_a"})
        await db.payments.insert_one({"stripe_payment_intent_id": "pi_sub", "stripe_invoice_id": "in_1", "barn_id": "barn_a"})
        status, body = await H.process_event(db, _event("charge.dispute.created", _dispute("du_sub", pi="pi_sub", amount=4999)))
        assert status == 200 and body["handled"] is True
        assert await db[ledger.COLLECTION].count_documents({"kind": ledger.KIND_DISPUTED}) == 1
        assert await db.dispute_cases.count_documents({}) == 0 and await db[C.REVIEWS].count_documents({}) == 0
    _scenario(check, monkeypatch)


# ---- Lead, 1 Nov: a barn's invoice tells the barn's current billing authority ----

async def _barn_people(db):
    """barn-1, resolved as a request would be (core.active_barn): the owner; a manager whose home is
    another barn, here by facility membership; a groom the barn named for invoices; a groom it did
    not; a manager whose account ended; the staff member who issued the invoice, since demoted to
    rider; Bob, a manager here who also accepted a horse_owner invite to his own barn; Alice, a
    horse_owner here holding a barn_manager invite row for her own barn (which the app ignores);
    and a minor working student the barn named."""
    await db.barns.insert_one({"id": "barn-1", "owner_user_id": "owner-u"})
    users = [("owner-u", "barn_owner", "barn-1", {}), ("manager-u", "rider", "elsewhere", {}),
             ("groom-named", "groom", "barn-1", {}), ("groom-plain", "groom", "barn-1", {}),
             ("manager-gone", "barn_manager", "barn-1", {"account_status": "disabled"}),
             ("issuer-left", "rider", "barn-1", {}), ("bob", "barn_manager", "barn-1", {}),
             ("alice", "horse_owner", "barn-1", {}), ("minor-ws", "working_student", "barn-1", {"minor_status": "minor"})]
    await db.users.insert_many([{"id": uid, "role": role, "barn_id": home, "account_status": "active", **extra}
                                for uid, role, home, extra in users])
    facility = {"membership_status": "active", "account_type": "facility"}
    await db.account_memberships.insert_many([
        {"user_id": "manager-u", "barn_id": "barn-1", "role": "barn_manager", **facility},
        {"user_id": "bob", "barn_id": "barn-1", "role": "horse_owner", "source": "invite", **facility},
        {"user_id": "alice", "barn_id": "barn-1", "role": "barn_manager", "source": "invite", **facility}])
    await db.barn_privilege_grants.insert_many([
        {"barn_id": "barn-1", "kind": "invoice_authority", "grantee_user_id": "groom-named", "status": "active", "id": "g1"},
        {"barn_id": "barn-1", "kind": "invoice_authority", "grantee_user_id": "minor-ws", "status": "active", "id": "g3"}])


EXPECTED = ["bob", "groom-named", "manager-u", "owner-u"]


def test_a_barn_invoice_chargeback_tells_whoever_holds_the_barns_billing_authority_now(monkeypatch):
    async def check(db):
        await _paid_invoice(db, created_by_user_id="issuer-left", created_by_role="barn_manager", issuer_kind=None)
        await _barn_people(db)
        # Bob keeps his home role (manager) despite his own-barn invite row; Alice keeps hers (owner of a
        # horse) despite hers; the demoted issuer, the disabled manager, the unnamed groom and the minor are out.
        assert await C.barn_billing_authority(db, "barn-1") == EXPECTED
        status, body = await H.process_event(db, _event("charge.dispute.created", _dispute()))
        assert status == 200 and body["handled"] is True
        case = await db.dispute_cases.find_one({"id": "chargeback-du_1"}, {"_id": 0})
        assert (case["respondent_user_id"], case["respondent_barn_id"]) == ("barn:barn-1", "barn-1")
        told = sorted(n["user_id"] for n in await db.notifications.find({}).to_list(10))
        assert told == EXPECTED  # not the issuer who left, nor staff without authority
        # Resolved at notice time: someone named later is told at the next stage.
        await db.barn_privilege_grants.insert_one({"barn_id": "barn-1", "kind": "invoice_authority",
                                                   "grantee_user_id": "groom-plain", "status": "active", "id": "g2"})
        await H.process_event(db, _event("charge.dispute.closed", _dispute(status="won"), created=NOW + timedelta(days=9)))
        closed = sorted(n["user_id"] for n in await db.notifications.find({"id": {"$regex": "externally_confirmed"}}).to_list(10))
        assert closed == sorted(EXPECTED + ["groom-plain"])
    _scenario(check, monkeypatch)


def test_the_issuer_is_told_while_still_in_the_barns_billing_authority(monkeypatch):
    async def check(db):
        await _paid_invoice(db, created_by_user_id="manager-u", created_by_role="barn_manager", issuer_kind=None)
        await _barn_people(db)
        await H.process_event(db, _event("charge.dispute.created", _dispute()))
        assert await db.notifications.count_documents({"user_id": "manager-u"}) == 1
    _scenario(check, monkeypatch)


def test_a_barn_with_nobody_holding_billing_authority_keeps_the_chargeback_for_review(monkeypatch):
    async def check(db):
        await _paid_invoice(db, created_by_user_id="issuer-left", created_by_role="barn_manager", issuer_kind=None)
        await db.barns.insert_one({"id": "barn-1"})
        await H.process_event(db, _event("charge.dispute.created", _dispute()))
        assert (await db[C.REVIEWS].find_one({"_id": "du_1"}))["reason"] == "no_issuer_to_notify"
        assert await db.dispute_cases.count_documents({}) == 0
    _scenario(check, monkeypatch)


def test_a_later_event_for_a_recorded_case_is_applied_after_the_last_authority_has_gone(monkeypatch):
    """Review of #885: the empty-set check is for a new case only. A dispute can close after the
    barn's last manager has left; the case still follows it (nobody is told; logged)."""
    async def check(db):
        await _paid_invoice(db, created_by_user_id="mgr", created_by_role="barn_manager", issuer_kind=None)
        await db.barns.insert_one({"id": "barn-1"})
        await db.users.insert_one({"id": "mgr", "role": "barn_manager", "barn_id": "barn-1", "account_status": "active"})
        await H.process_event(db, _event("charge.dispute.created", _dispute()))
        assert (await db.dispute_cases.find_one({"id": "chargeback-du_1"}))["status"] == "received"
        await db.users.update_one({"id": "mgr"}, {"$set": {"account_status": "disabled"}})
        await H.process_event(db, _event("charge.dispute.closed", _dispute(status="lost"), created=NOW + timedelta(days=60)))
        case = await db.dispute_cases.find_one({"id": "chargeback-du_1"})
        assert (case["status"], case["processor"]["status"]) == ("externally_confirmed", "lost")
        assert await db[C.REVIEWS].count_documents({}) == 0
    _scenario(check, monkeypatch)
