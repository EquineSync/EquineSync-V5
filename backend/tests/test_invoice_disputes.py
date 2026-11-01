"""FF-34-R005 slice C2 (lead, 1 Nov 2026): a payer disputes named lines of a barn or trainer invoice,
or reports a payment as unauthorized. The disputed amount is set aside from overdue while the case
is open; paying is never blocked; nothing is automatic. Real loopback routes and Mongo.
"""
import asyncio
from copy import deepcopy

from core import invoice_disputes as D
from routes.backlog import _financial_report_summary
from tests.test_financial_allocation_and_disclosure import body, invoice
from tests.test_trainer_billing_authority import scenario

BASE = "/api/invoices/invoice"
PAYER = "/api/billing/my-invoices/invoice/disputes"


def _barn_invoice(**extra):
    return invoice(owner_id="guardian", items=[{"description": "Board, October", "amount": 60},
                                               {"description": "Farrier call", "amount": 40}], **extra)


def _open(lines=None, kind="invoice_dispute"):
    return {"kind": kind, "lines": lines or [{"index": 1, "amount_cents": 4000}],
            "reason": "The farrier visit was cancelled", "evidence_references": ["text from the farrier, 3 Oct"]}


def test_switched_off_nothing_is_offered(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "")
        await db.invoices.insert_one(_barn_invoice())
        holder["actor"] = actors["guardian"]
        assert (await c.post(PAYER, json=_open())).status_code == 404
        holder["actor"] = actors["facility"]
        assert (await c.get(f"{BASE}/disputes")).status_code == 404
    asyncio.run(scenario(run, monkeypatch))


def test_a_payer_disputes_a_line_the_amount_is_set_aside_and_paying_is_not_blocked(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "invoice_disputes")
        await db.invoices.insert_one(_barn_invoice())
        from core.billing_projection import enrich_invoices
        before = (await enrich_invoices(db, [await db.invoices.find_one({"id": "invoice"}, {"_id": 0})]))[0]["financial_projection"]
        holder["actor"] = actors["guardian"]
        opened = await c.post(PAYER, json=_open())
        assert opened.status_code == 200, opened.text
        case = opened.json()
        assert (case["kind"], case["status"], case["claimed_amount_cents"]) == ("invoice_dispute", "submitted", 4000)
        assert case["disputed_lines"] == [{"index": 1, "amount_cents": 4000, "line_cents": 4000, "label": "Farrier call"}]
        # Never a provider-invoice row (agreed with Providers): own source, own fields.
        row = await db.dispute_cases.find_one({"id": case["id"]}, {"_id": 0})
        assert row["source"] == "barn_invoice" and row["barn_invoice_hold"] is True and row["respondent_user_id"] == "barn:barn"
        assert not {"invoice_id", "lines", "protective_hold"} & set(row)
        # The barn's billing authority is told, in neutral words.
        [note] = await db.notifications.find({"event_type": "billing.invoice_dispute.opened"}, {"_id": 0}).to_list(5)
        assert note["user_id"] == "facility" and "set aside from overdue" in note["summary"]
        # One open case per line.
        assert (await c.post(PAYER, json=_open())).status_code == 409
        # The hold: both sides see it; the invoice stays as payable as before.
        after = (await enrich_invoices(db, [await db.invoices.find_one({"id": "invoice"}, {"_id": 0})]))[0]["financial_projection"]
        assert (after["in_dispute"], after["disputed_amount_cents"]) == (True, 4000)
        assert (after["state"], after.get("collectable")) == (before["state"], before.get("collectable"))
        assert [d["id"] for d in (await c.get(PAYER)).json()] == [case["id"]]
        holder["actor"] = actors["facility"]
        assert [d["id"] for d in (await c.get(f"{BASE}/disputes")).json()] == [case["id"]]
        # Another person cannot read or open on this invoice.
        holder["actor"] = actors["payer"]
        assert (await c.get(PAYER)).status_code == 404
    asyncio.run(scenario(run, monkeypatch))


def test_overdue_totals_leave_out_an_open_disputed_amount_but_keep_the_rest():
    def row(disputed):
        return {"status": "open", "currency": "USD", "collection_hold": None, "issued_service_amount_cents": 10000,
                "remaining_service_amount_cents": 10000, "recorded_payment_cents": 0, "recorded_credit_cents": 0,
                "recorded_discount_cents": 0, "recorded_refund_cents": 0, "recorded_return_cents": 0,
                "returned_payment_fee_due_cents": 0, "disputed_amount_cents": disputed,
                "aging_projection": {"version": "facility-invoice-aging-v1", "state": "past_due", "due_date": "2026-10-01",
                                     "issuer_timezone": "America/New_York", "basis": "issuance_snapshot"}}
    assert _financial_report_summary([row(None)], [])["groups"][0]["overdue_service_amount_cents"] == 10000
    group = _financial_report_summary([row(4000)], [])["groups"][0]
    assert (group["overdue_service_amount_cents"], group["remaining_service_amount_cents"]) == (6000, 10000)  # still owed
    assert _financial_report_summary([row(12000)], [])["groups"][0]["overdue_service_amount_cents"] == 0


def test_the_issuer_responds_and_closes_with_an_adjustment_recorded_after_the_dispute(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "invoice_disputes")
        await db.invoices.insert_one(_barn_invoice())
        holder["actor"] = actors["facility"]
        early = await c.post(f"{BASE}/financial-adjustments", json=body(request_id="credit-before", kind="credit", amount_cents=500))
        assert early.status_code == 200, early.text
        holder["actor"] = actors["guardian"]
        case = (await c.post(PAYER, json=_open())).json()
        holder["actor"] = actors["guardian"]
        assert (await c.post(f"{BASE}/disputes/{case['id']}/respond", json={"message": "Not mine to answer"})).status_code == 403
        holder["actor"] = actors["facility"]
        answered = await c.post(f"{BASE}/disputes/{case['id']}/respond", json={"message": "We are checking with the farrier."})
        assert answered.status_code == 200 and answered.json()["status"] == "under_review"
        assert await db.notifications.count_documents({"user_id": "guardian", "event_type": "billing.invoice_dispute.responded"}) == 1
        stale = await c.post(f"{BASE}/disputes/{case['id']}/close",
                             json={"outcome": "adjusted", "adjustment_entry_id": early.json()["entry_id"], "note": "Credited"})
        assert stale.status_code == 409  # an adjustment from before the dispute is not its outcome
        credit = await c.post(f"{BASE}/financial-adjustments", json=body(request_id="credit-after", kind="credit", amount_cents=4000,
                                                                          reason="Farrier visit cancelled"))
        assert credit.status_code == 200, credit.text
        closed = await c.post(f"{BASE}/disputes/{case['id']}/close",
                              json={"outcome": "adjusted", "adjustment_entry_id": credit.json()["entry_id"], "note": "Credited in full"})
        assert closed.status_code == 200, closed.text
        assert (closed.json()["status"], closed.json()["outcome"]["adjustment"]["kind"]) == ("resolved", "credit")
        assert (await db.dispute_cases.find_one({"id": case["id"]}))["barn_invoice_hold"] is False
        assert await D.disputed_amounts(db, ["invoice"]) == {}
        assert (await c.post(f"{BASE}/disputes/{case['id']}/close", json={"outcome": "no_change", "note": "again"})).status_code == 409
    asyncio.run(scenario(run, monkeypatch))


def test_an_unauthorized_payment_report_is_reviewed_by_the_platform_too(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "invoice_disputes")
        await db.invoices.insert_one(_barn_invoice())
        holder["actor"] = actors["guardian"]
        report = (await c.post(PAYER, json=_open([{"index": 0, "amount_cents": 6000}], kind="unauthorized_payment_report"))).json()
        dispute = (await c.post(PAYER, json=_open([{"index": 1, "amount_cents": 1000}]))).json()
        assert (await db[D.REVIEWS].find_one({"_id": report["id"]}))["state"] == "needs_review"
        assert await db[D.REVIEWS].count_documents({"_id": dispute["id"]}) == 0  # ordinary disputes stay with the issuer
        holder["actor"] = actors["facility"]
        assert (await c.get("/api/platform/invoice-dispute-reviews")).status_code == 403
        holder["actor"] = {**actors["facility"], "id": "platform-1", "platform_role": "billing_admin"}
        assert [r["case_id"] for r in (await c.get("/api/platform/invoice-dispute-reviews")).json()] == [report["id"]]
        refused = await c.post(f"/api/platform/invoice-dispute-reviews/{dispute['id']}/close", json={"outcome": "no_change", "note": "n/a"})
        assert refused.status_code == 403
        closed = await c.post(f"/api/platform/invoice-dispute-reviews/{report['id']}/close",
                              json={"outcome": "no_change", "note": "The payment matched the payer's own saved card."})
        assert closed.status_code == 200, closed.text
        assert (closed.json()["closed_by_role"], (await db[D.REVIEWS].find_one({"_id": report["id"]}))["state"]) == ("platform", "closed")
    asyncio.run(scenario(run, monkeypatch))


def test_the_payer_may_withdraw_and_lines_are_checked(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "invoice_disputes")
        await db.invoices.insert_one(_barn_invoice())
        holder["actor"] = actors["guardian"]
        for lines in ([{"index": 5, "amount_cents": 100}], [{"index": 0, "amount_cents": 6001}],
                      [{"index": 0, "amount_cents": 100}, {"index": 0, "amount_cents": 100}]):
            assert (await c.post(PAYER, json=_open(lines))).status_code == 422
        case = (await c.post(PAYER, json=_open())).json()
        assert (await c.post(f"/api/billing/invoice-disputes/{case['id']}/evidence", json={"reference": "photo 2"})).status_code == 200
        withdrawn = await c.post(f"/api/billing/invoice-disputes/{case['id']}/withdraw")
        assert withdrawn.status_code == 200 and withdrawn.json()["status"] == "withdrawn"
        assert await D.disputed_amounts(db, ["invoice"]) == {}
        assert (await c.post(PAYER, json=_open())).status_code == 200  # the line is free again
        holder["actor"] = actors["payer"]
        assert (await c.post(f"/api/billing/invoice-disputes/{case['id']}/withdraw")).status_code == 404
    asyncio.run(scenario(run, monkeypatch))
