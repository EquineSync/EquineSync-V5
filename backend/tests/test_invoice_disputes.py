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
        # This synthetic barn has no issuer timezone, so whether it came before the due date can't be judged: None,
        # never a guess (True/False on the issuer's day: test_enrich_says_whether_a_dispute_came_before_the_due_date...).
        assert (after["dispute_opened_at"], after["dispute_before_due"]) == (row["created_at"], None)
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
        # A platform role alone is not enough: an MFA-proven privileged session is (P01-D).
        holder["actor"] = {**actors["facility"], "id": "platform-1", "platform_role": "billing_admin"}
        assert (await c.get("/api/platform/invoice-dispute-reviews")).status_code == 403
        from tests.privileged_session_support import proven_verdict
        holder["actor"] = {**actors["facility"], "id": "platform-1", "platform_role": "billing_admin",
                           "_privileged_session": proven_verdict()}
        assert [r["case_id"] for r in (await c.get("/api/platform/invoice-dispute-reviews")).json()] == [report["id"]]
        # The reviewer reads the claim before deciding; an ordinary dispute is not theirs to read.
        claim = (await c.get(f"/api/platform/invoice-dispute-reviews/{report['id']}")).json()
        assert (claim["reason"], claim["evidence"][0]["reference"]) == ("The farrier visit was cancelled", "text from the farrier, 3 Oct")
        assert (await c.get(f"/api/platform/invoice-dispute-reviews/{dispute['id']}")).status_code == 404
        refused = await c.post(f"/api/platform/invoice-dispute-reviews/{dispute['id']}/close", json={"outcome": "no_change", "note": "n/a"})
        assert refused.status_code == 403
        closed = await c.post(f"/api/platform/invoice-dispute-reviews/{report['id']}/close",
                              json={"outcome": "no_change", "note": "The payment matched the payer's own saved card."})
        assert closed.status_code == 200, closed.text
        assert (closed.json()["closed_by_role"], (await db[D.REVIEWS].find_one({"_id": report["id"]}))["state"]) == ("platform", "closed")
        assert await D.disputed_amounts(db, ["invoice"]) == {"invoice": 1000}  # only the ordinary dispute still holds
    asyncio.run(scenario(run, monkeypatch))


def test_the_issuer_closing_a_report_never_closes_its_platform_review(monkeypatch):
    """Lead, 1 Nov: the review exists so the issuer is not the sole judge; only a platform admin closes it."""
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "invoice_disputes")
        await db.invoices.insert_one(_barn_invoice())
        holder["actor"] = actors["guardian"]
        report = (await c.post(PAYER, json=_open([{"index": 0, "amount_cents": 6000}], kind="unauthorized_payment_report"))).json()
        holder["actor"] = actors["facility"]
        issuer_closed = await c.post(f"{BASE}/disputes/{report['id']}/close", json={"outcome": "no_change", "note": "Card on file"})
        assert issuer_closed.status_code == 200, issuer_closed.text
        assert (issuer_closed.json()["status"], issuer_closed.json()["closed_by_role"]) == ("resolved", "issuer")
        review = await db[D.REVIEWS].find_one({"_id": report["id"]})
        assert (review["state"], review["issuer_outcome"]) == ("needs_review", "no_change")
        # The issuer has no way to close the review itself.
        assert (await c.post(f"/api/platform/invoice-dispute-reviews/{report['id']}/close",
                             json={"outcome": "no_change", "note": "Done"})).status_code == 403
        from tests.privileged_session_support import proven_verdict
        holder["actor"] = {**actors["facility"], "id": "platform-1", "platform_role": "billing_admin",
                           "_privileged_session": proven_verdict()}
        assert [r["case_id"] for r in (await c.get("/api/platform/invoice-dispute-reviews")).json()] == [report["id"]]
        decided = await c.post(f"/api/platform/invoice-dispute-reviews/{report['id']}/close",
                               json={"outcome": "no_change", "note": "The payment matched the payer's own saved card."})
        assert decided.status_code == 200, decided.text
        case = decided.json()
        # The issuer's outcome stays as recorded; the platform's sits beside it.
        assert (case["status"], case["closed_by_role"], case["outcome"]["by"]) == ("resolved", "issuer", "issuer")
        assert (case["platform_review"]["by"], case["platform_review"]["result"]) == ("platform", "no_change")
        row = await db.dispute_cases.find_one({"id": report["id"]})
        assert [e["type"] for e in row["events"]] == ["opened", "closed", "platform_review_closed"]
        assert (await db[D.REVIEWS].find_one({"_id": report["id"]}))["state"] == "closed"
        assert (await c.get("/api/platform/invoice-dispute-reviews")).json() == []
        told = {n["user_id"] async for n in db.notifications.find({"event_type": "billing.invoice_dispute.review_closed"})}
        assert told == {"guardian", "facility"}
        again = await c.post(f"/api/platform/invoice-dispute-reviews/{report['id']}/close",
                             json={"outcome": "no_change", "note": "Again"})
        assert again.status_code == 409
    asyncio.run(scenario(run, monkeypatch))


def test_the_platform_may_adjust_after_the_issuer_and_an_unfinished_close_is_finished_on_retry(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "invoice_disputes")
        await db.invoices.insert_one(_barn_invoice())
        holder["actor"] = actors["guardian"]
        first = (await c.post(PAYER, json=_open([{"index": 0, "amount_cents": 6000}], kind="unauthorized_payment_report"))).json()
        second = (await c.post(PAYER, json=_open([{"index": 1, "amount_cents": 4000}], kind="unauthorized_payment_report"))).json()
        holder["actor"] = actors["facility"]
        for case in (first, second):
            assert (await c.post(f"{BASE}/disputes/{case['id']}/close",
                                 json={"outcome": "no_change", "note": "Card on file"})).status_code == 200
        credit = await c.post(f"{BASE}/financial-adjustments",
                              json=body(request_id="credit-platform", kind="credit", amount_cents=6000, reason="Unauthorized charge"))
        assert credit.status_code == 200, credit.text
        from tests.privileged_session_support import proven_verdict
        holder["actor"] = {**actors["facility"], "id": "platform-1", "platform_role": "billing_admin",
                           "_privileged_session": proven_verdict()}
        adjusted = await c.post(f"/api/platform/invoice-dispute-reviews/{first['id']}/close",
                                json={"outcome": "adjusted", "adjustment_entry_id": credit.json()["entry_id"], "note": "Credited"})
        assert adjusted.status_code == 200, adjusted.text
        assert (adjusted.json()["platform_review"]["adjustment"]["kind"], adjusted.json()["outcome"]["result"]) == ("credit", "no_change")
        # A close that recorded its decision on the case but stopped before the review: the retry finishes it.
        recorded = {"result": "no_change", "note": "Matched", "by_user_id": "platform-1", "by": "platform",
                    "at": "2026-11-01T20:00:00+00:00"}
        await db.dispute_cases.update_one({"id": second["id"]}, {"$set": {"platform_review": recorded}, "$inc": {"version": 1}})
        retried = await c.post(f"/api/platform/invoice-dispute-reviews/{second['id']}/close",
                               json={"outcome": "adjusted", "adjustment_entry_id": credit.json()["entry_id"], "note": "Retry"})
        assert retried.status_code == 200, retried.text
        assert retried.json()["platform_review"] == recorded  # the recorded decision stands
        review = await db[D.REVIEWS].find_one({"_id": second["id"]})
        assert (review["state"], review["closed_at"]) == ("closed", recorded["at"])
        assert (await c.get("/api/platform/invoice-dispute-reviews")).json() == []
    asyncio.run(scenario(run, monkeypatch))


def test_a_reports_hold_outlasts_the_issuers_close_until_the_platform_review_closes(monkeypatch):
    """Lead, 1 Nov: the issuer cannot put back to overdue an amount whose charge is still under platform
    review. An ordinary dispute, which has no review, lifts its hold on the issuer's close."""
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "invoice_disputes")
        await db.invoices.insert_one(_barn_invoice())
        holder["actor"] = actors["guardian"]
        report = (await c.post(PAYER, json=_open([{"index": 0, "amount_cents": 6000}], kind="unauthorized_payment_report"))).json()
        dispute = (await c.post(PAYER, json=_open([{"index": 1, "amount_cents": 4000}]))).json()
        assert await D.disputed_amounts(db, ["invoice"]) == {"invoice": 10000}
        holder["actor"] = actors["facility"]
        for case in (report, dispute):
            assert (await c.post(f"{BASE}/disputes/{case['id']}/close",
                                 json={"outcome": "no_change", "note": "Card on file"})).status_code == 200
        assert await D.disputed_amounts(db, ["invoice"]) == {"invoice": 6000}  # the report's hold stays; the dispute's lifts
        from core.billing_projection import enrich_invoices
        held = (await enrich_invoices(db, [await db.invoices.find_one({"id": "invoice"}, {"_id": 0})]))[0]["financial_projection"]
        assert (held["in_dispute"], held["disputed_amount_cents"]) == (True, 6000)
        from tests.privileged_session_support import proven_verdict
        holder["actor"] = {**actors["facility"], "id": "platform-1", "platform_role": "billing_admin",
                           "_privileged_session": proven_verdict()}
        assert (await c.post(f"/api/platform/invoice-dispute-reviews/{report['id']}/close",
                             json={"outcome": "no_change", "note": "Matched the saved card"})).status_code == 200
        assert await D.disputed_amounts(db, ["invoice"]) == {}
    asyncio.run(scenario(run, monkeypatch))


def test_a_payer_may_withdraw_a_report_the_issuer_resolved_while_its_review_is_open(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "invoice_disputes")
        await db.invoices.insert_one(_barn_invoice())
        holder["actor"] = actors["guardian"]
        report = (await c.post(PAYER, json=_open([{"index": 0, "amount_cents": 6000}], kind="unauthorized_payment_report"))).json()
        holder["actor"] = actors["facility"]
        assert (await c.post(f"{BASE}/disputes/{report['id']}/close",
                             json={"outcome": "no_change", "note": "Card on file"})).status_code == 200
        holder["actor"] = actors["payer"]  # only the payer who opened it
        assert (await c.post(f"/api/billing/invoice-disputes/{report['id']}/withdraw")).status_code == 404
        holder["actor"] = actors["guardian"]
        withdrawn = await c.post(f"/api/billing/invoice-disputes/{report['id']}/withdraw")
        assert withdrawn.status_code == 200, withdrawn.text
        case = withdrawn.json()
        assert (case["status"], case["outcome"]["by"], bool(case["withdrawn_at"])) == ("resolved", "issuer", True)
        assert await D.disputed_amounts(db, ["invoice"]) == {}
        review = await db[D.REVIEWS].find_one({"_id": report["id"]})
        assert (review["state"], review["closed_by"]) == ("closed", "payer_withdrew")
        assert (await c.post(f"/api/billing/invoice-disputes/{report['id']}/withdraw")).status_code == 409
        from tests.privileged_session_support import proven_verdict
        holder["actor"] = {**actors["facility"], "id": "platform-1", "platform_role": "billing_admin",
                           "_privileged_session": proven_verdict()}
        assert (await c.post(f"/api/platform/invoice-dispute-reviews/{report['id']}/close",
                             json={"outcome": "no_change", "note": "Too late"})).status_code == 409
    asyncio.run(scenario(run, monkeypatch))


def test_a_report_never_stays_held_for_want_of_its_review_or_after_a_withdrawal_stopped_part_way(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "invoice_disputes")
        await db.invoices.insert_one(_barn_invoice())
        holder["actor"] = actors["guardian"]
        lost = (await c.post(PAYER, json=_open([{"index": 0, "amount_cents": 6000}], kind="unauthorized_payment_report"))).json()
        stopped = (await c.post(PAYER, json=_open([{"index": 1, "amount_cents": 4000}], kind="unauthorized_payment_report"))).json()
        await db[D.REVIEWS].delete_one({"_id": lost["id"]})  # recorded without its review
        holder["actor"] = actors["facility"]
        for case in (lost, stopped):
            assert (await c.post(f"{BASE}/disputes/{case['id']}/close",
                                 json={"outcome": "no_change", "note": "Checked"})).status_code == 200
        assert await D.disputed_amounts(db, ["invoice"]) == {"invoice": 10000}
        # The missing review is written when the payer withdraws, and the hold lifts.
        holder["actor"] = actors["guardian"]
        assert (await c.post(f"/api/billing/invoice-disputes/{lost['id']}/withdraw")).status_code == 200
        assert (await db[D.REVIEWS].find_one({"_id": lost["id"]}))["state"] == "closed"
        # A withdrawal that recorded itself on the case but stopped before the review: the platform's close
        # finishes it and records no decision; the payer's retry would have finished it too.
        await db.dispute_cases.update_one({"id": stopped["id"]}, {"$set": {"barn_invoice_hold": False,
                                                                           "withdrawn_at": "2026-11-01T21:00:00+00:00"},
                                                                  "$inc": {"version": 1}})
        from tests.privileged_session_support import proven_verdict
        holder["actor"] = {**actors["facility"], "id": "platform-1", "platform_role": "billing_admin",
                           "_privileged_session": proven_verdict()}
        assert (await c.post(f"/api/platform/invoice-dispute-reviews/{stopped['id']}/close",
                             json={"outcome": "no_change", "note": "Matched"})).status_code == 409
        row = await db.dispute_cases.find_one({"id": stopped["id"]})
        review = await db[D.REVIEWS].find_one({"_id": stopped["id"]})
        assert (row.get("platform_review"), review["state"], review["closed_by"]) == (None, "closed", "payer_withdrew")
        assert await D.disputed_amounts(db, ["invoice"]) == {}
        assert (await c.get("/api/platform/invoice-dispute-reviews")).json() == []
    asyncio.run(scenario(run, monkeypatch))


def test_the_payer_adds_evidence_to_a_report_under_platform_review_until_the_review_closes(monkeypatch):
    """Lead, 1 Nov: the platform sees it, nothing reopens, it is audited, and none is taken once the review closes."""
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "invoice_disputes")
        await db.invoices.insert_one(_barn_invoice())
        holder["actor"] = actors["guardian"]
        report = (await c.post(PAYER, json=_open([{"index": 0, "amount_cents": 6000}], kind="unauthorized_payment_report"))).json()
        dispute = (await c.post(PAYER, json=_open([{"index": 1, "amount_cents": 4000}]))).json()
        holder["actor"] = actors["facility"]
        for case in (report, dispute):
            assert (await c.post(f"{BASE}/disputes/{case['id']}/close",
                                 json={"outcome": "no_change", "note": "Card on file"})).status_code == 200
        holder["actor"] = actors["guardian"]
        added = await c.post(f"/api/billing/invoice-disputes/{report['id']}/evidence", json={"reference": "bank statement, 4 Oct"})
        assert added.status_code == 200, added.text
        assert (added.json()["status"], added.json()["closed_by_role"]) == ("resolved", "issuer")  # nothing reopens
        assert added.json()["evidence"][-1]["reference"] == "bank statement, 4 Oct"
        from core import audit  # the scenario replaces audit.record with a mock; the route's call is what counts
        audited = [c.kwargs for c in audit.record.await_args_list if c.kwargs.get("action") == "invoice.dispute_evidence"]
        assert [a["metadata"]["case_id"] for a in audited] == [report["id"]]
        # An ordinary dispute has no review: once resolved it takes no more evidence.
        assert (await c.post(f"/api/billing/invoice-disputes/{dispute['id']}/evidence",
                             json={"reference": "late"})).status_code == 409
        from tests.privileged_session_support import proven_verdict
        holder["actor"] = {**actors["facility"], "id": "platform-1", "platform_role": "billing_admin",
                           "_privileged_session": proven_verdict()}
        claim = (await c.get(f"/api/platform/invoice-dispute-reviews/{report['id']}")).json()
        assert claim["evidence"][-1]["reference"] == "bank statement, 4 Oct"
        assert (await c.post(f"/api/platform/invoice-dispute-reviews/{report['id']}/close",
                             json={"outcome": "no_change", "note": "Matched the saved card"})).status_code == 200
        # A report the platform decided while it was still open, and one the payer withdrew under review,
        # take no more evidence either.
        decided = await _report_for(c, holder, actors, 0)
        holder["actor"] = {**actors["facility"], "id": "platform-1", "platform_role": "billing_admin",
                           "_privileged_session": proven_verdict()}
        assert (await c.post(f"/api/platform/invoice-dispute-reviews/{decided['id']}/close",
                             json={"outcome": "no_change", "note": "Matched"})).status_code == 200
        withdrawn = await _report_for(c, holder, actors, 1)
        holder["actor"] = actors["facility"]
        assert (await c.post(f"{BASE}/disputes/{withdrawn['id']}/close",
                             json={"outcome": "no_change", "note": "Card on file"})).status_code == 200
        holder["actor"] = actors["guardian"]
        assert (await c.post(f"/api/billing/invoice-disputes/{withdrawn['id']}/withdraw")).status_code == 200
        for case in (report, decided, withdrawn):
            assert (await c.post(f"/api/billing/invoice-disputes/{case['id']}/evidence",
                                 json={"reference": "too late"})).status_code == 409, case["id"]
    asyncio.run(scenario(run, monkeypatch))


async def _report_for(c, holder, actors, line):
    holder["actor"] = actors["guardian"]
    opened = await c.post(PAYER, json=_open([{"index": line, "amount_cents": 1000}], kind="unauthorized_payment_report"))
    assert opened.status_code == 200, opened.text
    return opened.json()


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


def test_the_payers_own_summary_leaves_the_disputed_share_out_of_overdue():
    from core.billing_projection import project_invoice
    from routes.billing_summary import summarize_invoices
    row = _barn_invoice()
    projection = project_invoice(row)
    assert projection["state"] == "payable"
    past_due = {"version": "facility-invoice-aging-v1", "state": "past_due", "due_date": "2026-10-01",
                "issuer_timezone": "America/New_York", "basis": "issuance_snapshot"}
    full = summarize_invoices([{**row, "financial_projection": projection, "aging_projection": past_due}], barn_id="barn")
    held = summarize_invoices([{**row, "financial_projection": {**projection, "disputed_amount_cents": 4000},
                                "aging_projection": past_due}], barn_id="barn")
    price = projection["quote"]["buyer_price_cents"]
    [g_full], [g_held] = full["groups"], held["groups"]
    assert g_full["overdue_cents"] == price and g_held["overdue_cents"] == price * 6000 // 10000
    assert g_held["amount_due_cents"] == price  # still owed in full: paying is never blocked


def test_a_trainer_program_invoice_goes_through_its_own_payer_and_issuer_checks(monkeypatch):
    """The program branches: the payer through trainer_invoice_payments.require_payer, the issuer
    through the program's approve_adjustment action."""
    from core import trainer_billing_authority as tba
    from core import trainer_invoice_payments

    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "invoice_disputes")
        await db.invoices.insert_one(_barn_invoice(issuer_kind="trainer_program", trainer_program_id="prog-1",
                                                   created_by_role="trainer", created_by_user_id="trainer"))
        calls = []

        async def payer_ok(db_, user, row, *, pay=False):
            calls.append(("payer", user["id"], row["id"]))
        monkeypatch.setattr(trainer_invoice_payments, "require_payer", payer_ok)
        holder["actor"] = actors["guardian"]
        case = await c.post(PAYER, json=_open())
        assert case.status_code == 200, case.text
        assert calls == [("payer", "guardian", "invoice")]
        row = await db.dispute_cases.find_one({"id": case.json()["id"]})
        assert row["respondent_user_id"] == "trainer" and "respondent_barn_id" not in row

        async def refuse(db_, user, program_id, action):
            from fastapi import HTTPException
            if action == "approve_adjustment":
                raise HTTPException(403, "Program authority required")
        monkeypatch.setattr(tba, "require_action", refuse)
        monkeypatch.setattr(tba, "program_bound", lambda r: bool(r.get("trainer_program_id")))
        holder["actor"] = actors["trainer"]
        refused = await c.post(f"{BASE}/disputes/{case.json()['id']}/respond", json={"message": "Checking"})
        assert refused.status_code == 403
    asyncio.run(scenario(run, monkeypatch))


def test_a_dispute_is_before_the_due_date_on_the_issuers_own_day():
    """Founder, 9 Nov: a dispute raised on or before the due date never reads overdue. The day is the issuer's,
    as overdue aging judges it, so 11pm in Chicago on the due date is still before it."""
    assert D.opened_before_due("2026-10-17T04:30:00+00:00", "2026-10-16", "America/Chicago") is True    # 23:30 on the 16th there
    assert D.opened_before_due("2026-10-17T06:00:00+00:00", "2026-10-16", "America/Chicago") is False   # 01:00 on the 17th
    assert D.opened_before_due("2026-10-10T12:00:00Z", "2026-10-16", "America/Chicago") is True
    assert D.opened_before_due("2026-10-16T12:00:00", "2026-10-16", "UTC") is True                       # a naive time is UTC
    for opened, due, zone in [(None, "2026-10-16", "UTC"), ("2026-10-10T12:00:00Z", None, "UTC"),
                              ("2026-10-10T12:00:00Z", "2026-10-16", None), ("2026-10-10T12:00:00Z", "2026-10-16", "Not/AZone"),
                              ("not a time", "2026-10-16", "UTC"), ("2026-10-10T12:00:00Z", "16 Oct", "UTC")]:
        assert D.opened_before_due(opened, due, zone) is None


def test_the_disputed_part_raised_in_time_has_its_own_count_in_the_report_and_the_payers_summary():
    """Founder, 11 Nov: the disputed part of a dispute raised on or before the due date is counted on its own, never
    grouped with overdue; the undisputed rest still ages ("Disputed part only")."""
    from core.billing_projection import project_invoice
    from routes.billing_summary import summarize_invoices
    past_due = {"version": "facility-invoice-aging-v1", "state": "past_due", "due_date": "2026-10-01",
                "issuer_timezone": "America/New_York", "basis": "issuance_snapshot"}
    def report_row(before_due):
        return {"status": "open", "currency": "USD", "collection_hold": None, "issued_service_amount_cents": 10000,
                "remaining_service_amount_cents": 10000, "recorded_payment_cents": 0, "recorded_credit_cents": 0,
                "recorded_discount_cents": 0, "recorded_refund_cents": 0, "recorded_return_cents": 0,
                "returned_payment_fee_due_cents": 0, "disputed_amount_cents": 4000, "in_dispute": True,
                "dispute_before_due": before_due, "aging_projection": past_due}
    [group] = _financial_report_summary([report_row(True), report_row(False)], [])["groups"]
    assert (group["disputed_in_time_invoice_count"], group["disputed_in_time_service_amount_cents"]) == (1, 4000)
    assert group["overdue_service_amount_cents"] == 6000 + 6000  # both undisputed shares still age
    # The report still adds up: remaining = overdue + disputed in time + the late dispute's disputed share.
    assert group["remaining_service_amount_cents"] == group["overdue_service_amount_cents"] + group["disputed_in_time_service_amount_cents"] + 4000
    assert group["invoice_count"] == 2 and group["disputed_in_time_invoice_count"] == 1
    row = _barn_invoice()
    projection = project_invoice(row)
    price = projection["quote"]["buyer_price_cents"]
    def payer_row(before_due):
        return {**row, "financial_projection": {**projection, "in_dispute": True, "disputed_amount_cents": 4000,
                                                "dispute_before_due": before_due}, "aging_projection": past_due}
    [g_in_time] = summarize_invoices([payer_row(True)], barn_id="barn")["groups"]
    undisputed_price = price * 6000 // 10000
    assert (g_in_time["disputed_in_time_invoice_count"], g_in_time["disputed_in_time_cents"], g_in_time["overdue_cents"]) == (
        1, price - undisputed_price, undisputed_price)
    [g_late] = summarize_invoices([payer_row(False)], barn_id="barn")["groups"]
    assert (g_late["disputed_in_time_invoice_count"], g_late["overdue_cents"]) == (0, undisputed_price)
    # Both ways the amount due is unchanged: the separate count moves nothing out of what is owed.
    [both] = summarize_invoices([payer_row(True), {**payer_row(False), "id": "invoice-2"}], barn_id="barn")["groups"]
    assert both["amount_due_cents"] == 2 * price and both["invoice_count"] == 2
    assert (both["disputed_in_time_cents"], both["overdue_cents"]) == (price - undisputed_price, 2 * undisputed_price)
    # Wholly disputed in time: nothing of it is overdue.
    whole = {**row, "financial_projection": {**projection, "in_dispute": True, "disputed_amount_cents": 10000,
                                             "dispute_before_due": True}, "aging_projection": past_due}
    [g_whole] = summarize_invoices([whole], barn_id="barn")["groups"]
    assert (g_whole["disputed_in_time_cents"], g_whole["overdue_cents"]) == (price, 0)


class _NoCredits:
    """Just enough database for enrich_invoices: no linked credit notes."""
    class invoices:
        @staticmethod
        def find(*_):
            class Cursor:
                async def to_list(self, length=None): return []
            return Cursor()


def test_enrich_says_whether_a_dispute_came_before_the_due_date_on_the_issuers_day(monkeypatch):
    """The projection a screen reads carries the answer, judged on the issuer's own day (founder, 9 Nov)."""
    import core.invoice_disputes as disputes
    from core.billing_projection import enrich_invoices
    zone = {"version": "facility-invoice-aging-v1", "state": "past_due", "due_date": "2026-10-16",
            "issuer_timezone": "America/Chicago", "basis": "issuance_snapshot"}
    async def aging(db, rows, now=None, report_day=None):
        return [{**r, "aging_projection": dict(zone)} for r in rows]
    import core.invoice_aging as invoice_aging
    monkeypatch.setattr(invoice_aging, "enrich", aging)
    for opened, expected in [("2026-10-17T04:30:00+00:00", True), ("2026-10-17T06:00:00+00:00", False)]:
        async def holds(db, ids, opened=opened):
            return {"invoice": {"cents": 4000, "opened_at": opened}}
        monkeypatch.setattr(disputes, "dispute_holds", holds)
        [row] = asyncio.run(enrich_invoices(_NoCredits(), [_barn_invoice(due_date="2026-10-16")]))
        assert (row["financial_projection"]["dispute_before_due"], row["financial_projection"]["dispute_opened_at"]) == (expected, opened)
