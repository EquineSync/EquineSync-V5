"""FF-34-R004 slice A (founder, 2 Nov 2026): an overpayment stays the payer's credit with that barn, even if
the horse is sold or moved; it pays down that payer's other invoices there. Real loopback routes and Mongo.
"""
import asyncio

import pytest
from fastapi import HTTPException

from core import barn_credit_ledger as credit
from core import financial_journal as journal
from tests.test_financial_allocation_and_disclosure import body, invoice
from tests.test_trainer_billing_authority import scenario


def _overpay(**changes):
    return {"request_id": "overpay-0001", "amount_received_cents": 15000, "payment_method": "check",
            "received_date": "2026-11-01", "reason": "Check for more than the invoice", "evidence_reference": "check-881",
            "confirmed": True, **changes}


def _apply(**changes):
    return {"request_id": "apply-00001", "amount_cents": 3000, "reason": "Paid from the payer's barn credit",
            "confirmed": True, **changes}


def test_switched_off_nothing_is_offered(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "")
        await db.invoices.insert_one(invoice(total=100))
        holder["actor"] = actors["facility"]
        assert (await c.post("/api/invoices/invoice/overpayment", json=_overpay())).status_code == 404
        assert (await c.get("/api/invoices/invoice/barn-credit")).status_code == 404
        assert (await c.post("/api/invoices/invoice/apply-barn-credit", json=_apply())).status_code == 404
        holder["actor"] = actors["payer"]
        assert (await c.get("/api/billing/my-barn-credit")).status_code == 404
    asyncio.run(scenario(run, monkeypatch))


def test_an_overpayment_settles_the_invoice_and_the_rest_is_the_payers_credit(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        await db.invoices.insert_one(invoice(total=100))
        holder["actor"] = actors["facility"]
        url = "/api/invoices/invoice/overpayment"
        assert (await c.post(url, json=_overpay(request_id="overpay-short", amount_received_cents=10000))).status_code == 422
        done = await c.post(url, json=_overpay())
        assert done.status_code == 200, done.text
        assert (done.json()["credit"]["kind"], done.json()["credit"]["amount_cents"]) == ("surplus", 5000)
        saved = await db.invoices.find_one({"id": "invoice"}, {"_id": 0})
        assert saved["status"] == "paid" and journal.position(saved)["paid_cents"] == 10000  # only what was owed
        again = await c.post(url, json=_overpay())  # the same request: nothing moves again
        assert again.status_code == 200 and again.json()["credit"]["id"] == done.json()["credit"]["id"]
        # A retry that names another amount received is refused: the recorded amount stands.
        assert (await c.post(url, json=_overpay(amount_received_cents=20000))).status_code == 409
        payment = next(e for e in saved["financial_ledger"]["entries"] if e["id"] == done.json()["entry_id"])
        assert (payment["barn_credit"], payment["amount_received_cents"]) == ("surplus_payment", 15000)
        # The payment that created credit is not reversed or returned while that credit stands.
        adjust = "/api/invoices/invoice/financial-adjustments"
        reversal = await c.post(adjust, json=body(request_id="undo-reversal", kind="reversal", amount_cents=10000,
                                                  related_entry_id=payment["id"], reason="Check bounced"))
        assert (reversal.status_code, reversal.json()["detail"]) == (
            409, "A reversal must undo one earlier recorded entry, for its exact amount, once.")
        # The return guard on its own: nothing else refuses a return of the whole payment.
        returned = await c.post(adjust, json=body(request_id="undo-returned", kind="payment_returned", amount_cents=10000,
                                                  related_entry_id=payment["id"], reason="Check bounced"))
        assert (returned.status_code, returned.json()["detail"]) == (409, journal.BARN_CREDIT_PINNED)
        shown = (await c.get("/api/invoices/invoice/barn-credit")).json()
        assert (shown["payer_user_id"], shown["balance_cents"]) == ("payer", 5000)
        entry = await db[credit.ENTRIES].find_one({"kind": "surplus"})
        assert (entry["payment_method"], entry["payment_entry_id"]) == ("check", done.json()["entry_id"])
    asyncio.run(scenario(run, monkeypatch))


def test_a_replay_keeps_the_recorded_payments_method_and_evidence(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        await db.invoices.insert_one(invoice(total=100))
        holder["actor"] = actors["facility"]
        url = "/api/invoices/invoice/overpayment"
        assert (await c.post(url, json=_overpay())).status_code == 200
        await db[credit.ENTRIES].delete_many({"kind": "surplus"})  # a stop after the journal, before the credit
        await db[credit.WALLETS].delete_many({})
        retried = await c.post(url, json=_overpay(payment_method="cash", evidence_reference="other-ref", reason="Another"))
        assert retried.status_code == 200, retried.text
        entry = await db[credit.ENTRIES].find_one({"kind": "surplus"})
        assert (entry["payment_method"], entry["evidence_reference"], entry["reason"]) == (
            "check", "check-881", "Check for more than the invoice")
    asyncio.run(scenario(run, monkeypatch))


def test_credit_pays_down_the_payers_other_invoice_and_survives_a_horse_sale(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        await db.invoices.insert_many([invoice(total=100, horse_id="horse-1"),
                                       invoice(id="second", total=30, horse_id="horse-1"),
                                       invoice(id="theirs", total=30, owner_id="guardian")])
        holder["actor"] = actors["facility"]
        assert (await c.post("/api/invoices/invoice/overpayment", json=_overpay())).status_code == 200
        # The horse is sold: the credit stays with the person who paid, not the horse's new owner.
        await db.horses.insert_one({"id": "horse-1", "barn_id": "barn", "owner_id": "guardian"})
        applied = await c.post("/api/invoices/second/apply-barn-credit", json=_apply())
        assert applied.status_code == 200, applied.text
        assert (await db.invoices.find_one({"id": "second"}))["status"] == "paid"
        assert (await c.post("/api/invoices/second/apply-barn-credit", json=_apply())).status_code == 200  # replay
        assert (await c.get("/api/invoices/invoice/barn-credit")).json()["balance_cents"] == 2000
        # A credit paid from barn credit is not reversed here either: the wallet would not get it back.
        applied_entry = (await db.invoices.find_one({"id": "second"}))["financial_ledger"]["entries"][-1]
        assert applied_entry["barn_credit"] == "applied"
        undo = await c.post("/api/invoices/second/financial-adjustments",
                            json=body(request_id="undo-credit", kind="reversal", amount_cents=3000,
                                      related_entry_id=applied_entry["id"], reason="Applied in error"))
        assert (undo.status_code, undo.json()["detail"]) == (
            409, "A reversal must undo one earlier recorded entry, for its exact amount, once.")
        # Another payer's invoice draws on that payer's own credit, which is none.
        assert (await c.post("/api/invoices/theirs/apply-barn-credit", json=_apply(request_id="apply-theirs"))).status_code == 409
        holder["actor"] = actors["payer"]
        mine = (await c.get("/api/billing/my-barn-credit")).json()
        assert mine["balance_cents"] == 2000 and [e["kind"] for e in mine["entries"]] == ["applied", "surplus"]
        assert mine["other_barns"] == []
        # Credit left with a barn the payer no longer works in is still theirs to see.
        await credit._write(db, barn_id="old-barn", payer_user_id="payer", kind="surplus", delta=700, source_ref="old",
                            at="2026-10-01T00:00:00+00:00", actor_id="facility")
        mine = (await c.get("/api/billing/my-barn-credit")).json()
        assert mine["balance_cents"] == 2000
        assert [(b["barn_id"], b["balance_cents"]) for b in mine["other_barns"]] == [("old-barn", 700)]
        holder["actor"] = actors["guardian"]
        assert (await c.get("/api/billing/my-barn-credit")).json()["balance_cents"] == 0
    asyncio.run(scenario(run, monkeypatch))


def test_a_refused_application_gives_the_credit_back_once(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        row = invoice(id="second", total=30)
        await db.invoices.insert_one(dict(row))
        user = actors["facility"]
        await credit._write(db, barn_id="barn", payer_user_id="payer", kind="surplus", delta=5000, source_ref="seed",
                            at="2026-11-01T00:00:00+00:00", actor_id="facility")

        async def refuse(entry, guard):
            raise HTTPException(409, "The invoice changed")

        async def busy(entry, guard):
            from core.invoice_financial_commands import BUSY
            raise HTTPException(409, BUSY)

        async def current():
            return await db.invoices.find_one({"id": "second"}, {"_id": 0})
        # A busy invoice (a duplicate of this request may be writing it now) never gets the credit back.
        with pytest.raises(HTTPException) as caught:
            await credit.apply_credit(db, user, row, _apply(request_id="apply-busy"), remaining_cents=lambda r: 3000,
                                      record=busy, current=current)
        assert "repeat the same request" in caught.value.detail
        assert (await credit.wallets(db, barn_id="barn", payer_user_id="payer"))[0]["balance_cents"] == 2000
        await db.invoices.update_one({"id": "second"}, {"$set": {"financial_command": {"id": "someone-else"}}})
        with pytest.raises(HTTPException):  # nor one whose command another request holds
            await credit.apply_credit(db, user, row, _apply(request_id="apply-held", amount_cents=2000), remaining_cents=lambda r: 2000,
                                      record=refuse, current=current)
        assert (await credit.wallets(db, barn_id="barn", payer_user_id="payer"))[0]["balance_cents"] == 0
        await db.invoices.update_one({"id": "second"}, {"$unset": {"financial_command": ""}})
        await credit._write(db, barn_id="barn", payer_user_id="payer", kind="surplus", delta=5000, source_ref="reseed",
                            at="2026-11-01T00:00:00+00:00", actor_id="facility")
        with pytest.raises(HTTPException):
            await credit.apply_credit(db, user, row, _apply(), remaining_cents=lambda r: 3000, record=refuse, current=current)
        assert (await credit.wallets(db, barn_id="barn", payer_user_id="payer"))[0]["balance_cents"] == 5000
        with pytest.raises(HTTPException) as caught:  # the same request is not applied again after the give-back
            await credit.apply_credit(db, user, row, _apply(), remaining_cents=lambda r: 3000, record=refuse, current=current)
        assert "given back" in caught.value.detail
        with pytest.raises(HTTPException) as caught:  # never below zero
            await credit.apply_credit(db, user, row, _apply(request_id="apply-big", amount_cents=6000),
                                      remaining_cents=lambda r: 9000, record=refuse, current=current)
        assert caught.value.status_code == 409 and "less than" in caught.value.detail
    asyncio.run(scenario(run, monkeypatch))


def test_a_trainers_invoice_is_not_covered(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        row = invoice(total=100, trainer_program_id="prog")
        with pytest.raises(HTTPException) as caught:
            await credit.record_overpayment(db, actors["facility"], row, _overpay(), remaining_cents=lambda r: 10000,
                                            record=None, current=None)
        assert "trainer" in caught.value.detail
    asyncio.run(scenario(run, monkeypatch))


def test_the_give_back_holds_the_invoice_and_a_late_duplicate_never_writes(monkeypatch):
    """#924 review: the credit goes back under the invoice's command, and the journal (which claims the
    same command to write) refuses an application whose credit was already given back."""
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        row = invoice(id="second", total=30)
        await db.invoices.insert_one(dict(row))
        user = actors["facility"]
        await credit._write(db, barn_id="barn", payer_user_id="payer", kind="surplus", delta=5000, source_ref="seed",
                            at="2026-11-01T00:00:00+00:00", actor_id="facility")

        async def current():
            return await db.invoices.find_one({"id": "second"}, {"_id": 0})
        held_during_give_back = []
        write = credit._write

        async def watched(db_, **kw):
            if kw["kind"] == "returned":
                held_during_give_back.append((await current()).get("financial_command"))
            return await write(db_, **kw)
        monkeypatch.setattr(credit, "_write", watched)

        async def refuse(entry, guard):
            raise HTTPException(409, "The invoice changed")
        with pytest.raises(HTTPException):
            await credit.apply_credit(db, user, row, _apply(), remaining_cents=lambda r: 3000, record=refuse, current=current)
        assert held_during_give_back and held_during_give_back[0]["kind"] == "barn_credit_give_back"
        assert (await current()).get("financial_command") is None  # released afterwards

        # A duplicate that passed the start check before that give-back reaches the journal afterwards: the
        # guard the journal runs after its own claim refuses it, and nothing is given back a second time.
        monkeypatch.setattr(credit, "_write", write)
        late = _apply(request_id="apply-late")

        async def late_duplicate(entry, guard):
            ref = f"apply:barn:second:{user['id']}:{late['request_id']}"
            await credit._write(db, barn_id="barn", payer_user_id="payer", kind="returned", delta=late["amount_cents"],
                                source_ref=f"{ref}:returned", at="2026-11-02T00:00:00+00:00", actor_id=user["id"])
            await guard(await current())  # what journal._record does once it holds the invoice's command
            raise AssertionError("the journal entry must not be written")
        with pytest.raises(HTTPException) as caught:
            await credit.apply_credit(db, user, row, late, remaining_cents=lambda r: 3000, record=late_duplicate,
                                      current=current)
        assert caught.value.detail == credit.GIVEN_BACK
        assert await db[credit.ENTRIES].count_documents({"kind": "returned"}) == 2  # one each, never twice
        assert (await credit.wallets(db, barn_id="barn", payer_user_id="payer"))[0]["balance_cents"] == 5000
    asyncio.run(scenario(run, monkeypatch))


def test_the_route_runs_the_guard_as_part_of_the_journals_authority(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        await db.invoices.insert_one(invoice(id="second", total=30))
        holder["actor"] = actors["facility"]
        seen = []

        async def through_the_route(db_, user, row, body_, *, remaining_cents, record, current):
            async def guard(current_row):
                seen.append(current_row["id"])
                raise HTTPException(409, "guarded")
            return await record({"request_id": body_["request_id"], "kind": "credit", "amount_cents": 3000,
                                 "reason": "Paid from the payer's barn credit", "evidence_reference": "barn-credit:x",
                                 "confirmed": True, "barn_credit": "applied"}, guard)
        monkeypatch.setattr(credit, "apply_credit", through_the_route)
        refused = await c.post("/api/invoices/second/apply-barn-credit", json=_apply())
        assert (refused.status_code, refused.json()["detail"]) == (409, "guarded") and seen == ["second"]
        assert not ((await db.invoices.find_one({"id": "second"})).get("financial_ledger") or {}).get("entries")
    asyncio.run(scenario(run, monkeypatch))


# ---------------- slice B: transfer to another person with the payer's consent ----------------

def _transfer(**changes):
    return {"request_id": "transfer-0001", "recipient_user_id": "guardian", "amount_cents": 2000,
            "reason": "The payer asked to pass credit to their partner", "confirmed": True, **changes}


async def _seed_credit(db, cents=5000, ref="seed"):
    await credit._write(db, barn_id="barn", payer_user_id="payer", kind="surplus", delta=cents, source_ref=ref,
                        at="2026-11-01T00:00:00+00:00", actor_id="facility")


async def _balance(db, person):
    rows = await credit.wallets(db, barn_id="barn", payer_user_id=person)
    return rows[0]["balance_cents"] if rows else 0


def test_credit_moves_to_another_person_only_when_the_payer_accepts(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        await db.invoices.insert_one(invoice(total=100))
        await _seed_credit(db)
        holder["actor"] = actors["facility"]
        url = "/api/invoices/invoice/barn-credit-transfers"
        proposed = await c.post(url, json=_transfer())
        assert proposed.status_code == 200, proposed.text
        tid = proposed.json()["id"]
        assert (await c.post(url, json=_transfer())).json()["id"] == tid  # the same request again
        assert (await c.post(url, json=_transfer(amount_cents=2500))).status_code == 409
        assert (await _balance(db, "payer"), await _balance(db, "guardian")) == (5000, 0)  # nothing moves yet
        assert await db.notifications.count_documents({"user_id": "payer", "event_id": tid}) == 1
        # Only the payer answers: not the barn, not the person who would receive it.
        for who in ("facility", "guardian"):
            holder["actor"] = actors[who]
            assert (await c.post(f"/api/billing/barn-credit-transfers/{tid}/accept", json={"confirmed": True})).status_code == 404
        holder["actor"] = actors["payer"]
        assert [t["id"] for t in (await c.get("/api/billing/barn-credit-transfers")).json()["transfers"]] == [tid]
        accepted = await c.post(f"/api/billing/barn-credit-transfers/{tid}/accept", json={"confirmed": True})
        assert accepted.status_code == 200 and accepted.json()["status"] == "accepted", accepted.text
        assert (await _balance(db, "payer"), await _balance(db, "guardian")) == (3000, 2000)
        again = await c.post(f"/api/billing/barn-credit-transfers/{tid}/accept", json={"confirmed": True})
        assert again.status_code == 200 and (await _balance(db, "guardian")) == 2000  # never twice
        declined = await c.post(f"/api/billing/barn-credit-transfers/{tid}/decline", json={"confirmed": True})
        assert (declined.status_code, declined.json()["detail"]) == (409, credit.NOT_WAITING)
        kinds = sorted(e["kind"] for e in await db[credit.ENTRIES].find({"transfer_id": accepted.json()["id"]}).to_list(5))
        assert kinds == ["transferred_in", "transferred_out"]
    asyncio.run(scenario(run, monkeypatch))


def test_a_transfer_goes_only_to_another_adult_at_the_barn(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        await db.invoices.insert_one(invoice(total=100))
        await _seed_credit(db)
        await db.users.insert_many([{"id": "elsewhere", "role": "rider", "barn_id": "other-barn", "minor_status": "adult"},
                                    {"id": "child", "role": "rider", "barn_id": "barn", "minor_status": "minor"},
                                    {"id": "closed", "role": "rider", "barn_id": "barn", "minor_status": "adult",
                                     "disabled": True}])
        holder["actor"] = actors["facility"]
        url = "/api/invoices/invoice/barn-credit-transfers"
        for n, person in enumerate(("payer", "elsewhere", "child", "closed", "nobody")):
            refused = await c.post(url, json=_transfer(request_id=f"transfer-bad{n}", recipient_user_id=person))
            assert (refused.status_code, refused.json()["detail"]) == (422, credit.NOT_ELIGIBLE), person
        too_much = await c.post(url, json=_transfer(request_id="transfer-big1", amount_cents=6000))
        assert too_much.status_code == 409
    asyncio.run(scenario(run, monkeypatch))


def test_a_declined_lapsed_or_no_longer_covered_transfer_moves_nothing(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        await db.invoices.insert_one(invoice(total=100))
        await _seed_credit(db)
        holder["actor"] = actors["facility"]
        url = "/api/invoices/invoice/barn-credit-transfers"
        ids = [(await c.post(url, json=_transfer(request_id=f"transfer-{n}000"))).json()["id"] for n in range(3)]
        holder["actor"] = actors["payer"]
        assert (await c.post(f"/api/billing/barn-credit-transfers/{ids[0]}/decline", json={"confirmed": True})).json()["status"] == "declined"
        await db[credit.TRANSFERS].update_one({"id": ids[1]}, {"$set": {"expires_at": "2026-01-01T00:00:00+00:00"}})
        lapsed = await c.post(f"/api/billing/barn-credit-transfers/{ids[1]}/accept", json={"confirmed": True})
        assert (lapsed.status_code, lapsed.json()["detail"]) == (409, credit.NOT_WAITING)
        assert (await db[credit.TRANSFERS].find_one({"id": ids[1]}))["status"] == "expired"
        # The payer's credit was spent since the proposal: acceptance moves nothing and the proposal waits.
        await credit._write(db, barn_id="barn", payer_user_id="payer", kind="applied", delta=-4000, source_ref="spent",
                            at="2026-11-02T00:00:00+00:00", actor_id="facility")
        short = await c.post(f"/api/billing/barn-credit-transfers/{ids[2]}/accept", json={"confirmed": True})
        assert short.status_code == 409
        assert (await _balance(db, "payer"), await _balance(db, "guardian")) == (1000, 0)
        assert (await db[credit.TRANSFERS].find_one({"id": ids[2]}))["status"] == "proposed"
    asyncio.run(scenario(run, monkeypatch))


def test_switched_off_transfers_are_absent(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "")
        await db.invoices.insert_one(invoice(total=100))
        holder["actor"] = actors["facility"]
        assert (await c.post("/api/invoices/invoice/barn-credit-transfers", json=_transfer())).status_code == 404
        holder["actor"] = actors["payer"]
        assert (await c.get("/api/billing/barn-credit-transfers")).status_code == 404
        assert (await c.post("/api/billing/barn-credit-transfers/x/accept", json={"confirmed": True})).status_code == 404
    asyncio.run(scenario(run, monkeypatch))


# ---------------- slice B: refund by the original payment method ----------------

def _refund(surplus_id, **changes):
    return {"request_id": "refund-c-0001", "surplus_entry_id": surplus_id, "amount_cents": 2000, "refund_date": "2026-11-02",
            "reason": "Payer asked for their credit back", "evidence_reference": "check-1201", "confirmed": True, **changes}


async def _overpaid(c, received):
    done = await c.post("/api/invoices/invoice/overpayment", json=_overpay(amount_received_cents=received))
    assert done.status_code == 200, done.text
    return done.json()["credit"]["id"]


def test_credit_is_refunded_by_the_payments_own_method_never_beyond_its_surplus(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit,refund_approval")
        await db.invoices.insert_one(invoice(total=100))
        holder["actor"] = actors["facility"]
        surplus = await _overpaid(c, 15000)  # 5000 of credit, paid by check
        url = "/api/invoices/invoice/barn-credit-refunds"
        done = await c.post(url, json=_refund(surplus))
        assert done.status_code == 200 and done.json()["state"] == "completed", done.text
        assert (done.json()["credit"]["kind"], done.json()["credit"]["payment_method"]) == ("refunded", "check")
        assert (await c.post(url, json=_refund(surplus))).json()["credit"]["id"] == done.json()["credit"]["id"]  # replay
        assert await _balance(db, "payer") == 3000
        beyond = await c.post(url, json=_refund(surplus, request_id="refund-c-0002", amount_cents=3500))
        assert (beyond.status_code, beyond.json()["detail"]) == (409, credit.NOT_REFUNDABLE)
        assert (await c.post(url, json=_refund("not-a-surplus", request_id="refund-c-0003"))).status_code == 404
        assert await _balance(db, "payer") == 3000
    asyncio.run(scenario(run, monkeypatch))


def test_a_credit_refund_over_500_needs_a_second_billing_person(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit,refund_approval")
        await db.invoices.insert_one(invoice(total=100))
        await db.users.insert_one({"id": "manager-2", "role": "barn_manager", "barn_id": "barn", "minor_status": "adult",
                                   "full_name": "Second manager"})
        holder["actor"] = actors["facility"]
        surplus = await _overpaid(c, 80000)  # 70000 of credit
        kept = await c.post("/api/invoices/invoice/barn-credit-refunds", json=_refund(surplus, amount_cents=60000))
        assert kept.status_code == 200 and kept.json()["state"] == "awaiting_second_approval", kept.text
        approval = kept.json()["approval"]["id"]
        assert await _balance(db, "payer") == 70000  # nothing recorded yet
        assert await db.notifications.count_documents({"user_id": "manager-2",
                                                       "event_type": "billing.barn_credit_refund_approval_requested"}) == 1
        base = f"/api/invoices/invoice/barn-credit-refund-approvals/{approval}"
        assert (await c.post(f"{base}/approve")).status_code == 403  # not the person who asked
        holder["actor"] = {"id": "manager-2", "role": "barn_manager", "barn_id": "barn", "minor_status": "adult"}
        approved = await c.post(f"{base}/approve")
        assert approved.status_code == 200, approved.text
        entry = await db[credit.ENTRIES].find_one({"kind": "refunded"})
        assert (entry["requested_by"], entry["approved_by"], entry["payment_method"]) == ("facility", "manager-2", "check")
        assert await _balance(db, "payer") == 10000
        assert (await c.post(f"{base}/approve")).status_code == 409  # once
        # At or below $500 nothing waits; with refund_approval off nothing waits either.
        holder["actor"] = actors["facility"]
        small = await c.post("/api/invoices/invoice/barn-credit-refunds",
                             json=_refund(surplus, request_id="refund-c-0005", amount_cents=5000))
        assert small.json()["state"] == "completed"
        assert await _balance(db, "payer") == 5000
    asyncio.run(scenario(run, monkeypatch))


def test_a_kept_credit_refund_can_be_withdrawn_declined_or_lapse(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit,refund_approval")
        await db.invoices.insert_one(invoice(total=100))
        manager = {"id": "manager-2", "role": "barn_manager", "barn_id": "barn", "minor_status": "adult"}
        await db.users.insert_one(dict(manager))
        holder["actor"] = actors["facility"]
        surplus = await _overpaid(c, 200000)
        url = "/api/invoices/invoice/barn-credit-refunds"
        ids = [(await c.post(url, json=_refund(surplus, request_id=f"refund-k-000{n}", amount_cents=60000))).json()["approval"]["id"]
               for n in range(3)]
        base = "/api/invoices/invoice/barn-credit-refund-approvals"
        assert (await c.post(f"{base}/{ids[0]}/close")).json()["state"] == "withdrawn"  # the requester
        holder["actor"] = manager
        assert (await c.post(f"{base}/{ids[1]}/close")).json()["state"] == "declined"  # another person
        await db[credit.REFUND_APPROVALS].update_one({"id": ids[2]}, {"$set": {"created_at": "2026-09-01T00:00:00+00:00"}})
        lapsed = await c.post(f"{base}/{ids[2]}/approve")
        assert lapsed.status_code == 409 and "expired" in lapsed.json()["detail"]
        assert await _balance(db, "payer") == 190000  # nothing refunded
        states = sorted(r["state"] for r in (await c.get(base)).json())
        assert states == ["declined", "expired", "withdrawn"]
    asyncio.run(scenario(run, monkeypatch))


def test_without_refund_approval_a_large_credit_refund_records_at_once(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        await db.invoices.insert_one(invoice(total=100))
        holder["actor"] = actors["facility"]
        surplus = await _overpaid(c, 80000)
        done = await c.post("/api/invoices/invoice/barn-credit-refunds", json=_refund(surplus, amount_cents=60000))
        assert done.json()["state"] == "completed" and await _balance(db, "payer") == 10000
        monkeypatch.setenv("FINANCE_FEATURES", "")
        assert (await c.post("/api/invoices/invoice/barn-credit-refunds",
                             json=_refund(surplus, request_id="refund-c-0009"))).status_code == 404
    asyncio.run(scenario(run, monkeypatch))


def test_a_refund_request_id_is_one_refund_and_a_closed_one_is_not_reopened(monkeypatch):
    """#947 review: a reused request id must carry the same content; a closed request replays as closed;
    a request nobody could approve is refused before it waits."""
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit,refund_approval")
        await db.invoices.insert_one(invoice(total=100))
        holder["actor"] = actors["facility"]
        surplus = await _overpaid(c, 80000)  # 70000 of credit
        url = "/api/invoices/invoice/barn-credit-refunds"
        assert (await c.post(url, json=_refund(surplus))).json()["state"] == "completed"
        for change in ({"evidence_reference": "check-9999"}, {"refund_date": "2026-11-03"}, {"reason": "Another reason"}):
            changed = await c.post(url, json=_refund(surplus, **change))
            assert (changed.status_code, changed.json()["detail"]) == (409, "This refund request contains different content")
        assert await _balance(db, "payer") == 68000  # recorded once
        kept = (await c.post(url, json=_refund(surplus, request_id="refund-w-0001", amount_cents=60000))).json()
        approval = kept["approval"]["id"]
        assert (await c.post(f"/api/invoices/invoice/barn-credit-refund-approvals/{approval}/close")).status_code == 200
        replay = await c.post(url, json=_refund(surplus, request_id="refund-w-0001", amount_cents=60000))
        assert replay.status_code == 409 and "withdrawn" in replay.json()["detail"]
        over = await c.post(url, json=_refund(surplus, request_id="refund-w-0002", amount_cents=69000))
        assert (over.status_code, over.json()["detail"]) == (409, credit.NOT_REFUNDABLE)
        assert await db[credit.REFUND_APPROVALS].count_documents({}) == 1
    asyncio.run(scenario(run, monkeypatch))


def test_two_refunds_racing_for_one_surplus_record_only_what_it_holds(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        row = invoice(total=100)
        await db.invoices.insert_one(dict(row))
        holder["actor"] = actors["facility"]
        surplus = await _overpaid(c, 15000)  # 5000 of credit
        bodies = [_refund(surplus, request_id=f"refund-r-000{n}", amount_cents=3000) for n in range(2)]
        outcomes = await asyncio.gather(*(credit.refund_credit(db, actors["facility"], row, b) for b in bodies),
                                        return_exceptions=True)
        assert sum(isinstance(o, dict) for o in outcomes) == 1
        assert [o.detail for o in outcomes if isinstance(o, HTTPException)] == [credit.NOT_REFUNDABLE]
        assert await _balance(db, "payer") == 2000
    asyncio.run(scenario(run, monkeypatch))


def test_an_approval_the_wallet_no_longer_covers_waits_and_a_minor_cannot_consent(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit,refund_approval")
        await db.invoices.insert_one(invoice(total=100))
        manager = {"id": "manager-2", "role": "barn_manager", "barn_id": "barn", "minor_status": "adult"}
        await db.users.insert_one(dict(manager))
        holder["actor"] = actors["facility"]
        surplus = await _overpaid(c, 80000)
        approval = (await c.post("/api/invoices/invoice/barn-credit-refunds",
                                 json=_refund(surplus, amount_cents=60000))).json()["approval"]["id"]
        await credit._write(db, barn_id="barn", payer_user_id="payer", kind="applied", delta=-20000, source_ref="spent",
                            at="2026-11-02T00:00:00+00:00", actor_id="facility")
        holder["actor"] = manager
        short = await c.post(f"/api/invoices/invoice/barn-credit-refund-approvals/{approval}/approve")
        assert short.status_code == 409
        assert (await db[credit.REFUND_APPROVALS].find_one({"id": approval}))["state"] == "pending"
        assert await _balance(db, "payer") == 50000
        # A transfer needs an adult payer's consent: a payer shown as a minor cannot accept.
        holder["actor"] = actors["facility"]
        tid = (await c.post("/api/invoices/invoice/barn-credit-transfers", json=_transfer())).json()["id"]
        holder["actor"] = {**actors["payer"], "minor_status": "minor"}
        assert (await c.post(f"/api/billing/barn-credit-transfers/{tid}/accept", json={"confirmed": True})).status_code == 403
        assert (await db[credit.TRANSFERS].find_one({"id": tid}))["status"] == "proposed"
    asyncio.run(scenario(run, monkeypatch))


# ---------------- slice B2: lots, clawback, lead's #947 items ----------------

async def _lot(db, cents, method, ref, at, invoice_id="invoice", holder="payer"):
    return await credit._write(db, barn_id="barn", payer_user_id=holder, kind="surplus", delta=cents, source_ref=ref,
                               at=at, actor_id="facility", payment_method=method, invoice_id=invoice_id)


async def _invariant(db, holder="payer"):
    """The wallet always equals what is left in its lots."""
    lots = await db[credit.ENTRIES].find({"payer_user_id": holder, "kind": {"$in": list(credit.LOT_KINDS)}}).to_list(100)
    assert await _balance(db, holder) == sum(int(lot["remaining_cents"]) for lot in lots)


def test_spends_take_the_oldest_credit_first_and_a_refund_only_what_is_left_of_its_payment(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        row = invoice(total=100)
        await db.invoices.insert_one(dict(row))
        check = await _lot(db, 3000, "check", "lot-check", "2026-10-01T00:00:00+00:00")
        cash = await _lot(db, 2000, "cash", "lot-cash", "2026-10-02T00:00:00+00:00")
        spent = await credit._write(db, barn_id="barn", payer_user_id="payer", kind="applied", delta=-4000,
                                    source_ref="spend", at="2026-10-03T00:00:00+00:00", actor_id="facility")
        assert spent["lots"] == [{**spent["lots"][0], "lot_id": check["id"], "cents": 3000},
                                 {**spent["lots"][1], "lot_id": cash["id"], "cents": 1000}]
        await _invariant(db)
        holder["actor"] = actors["facility"]
        url = "/api/invoices/invoice/barn-credit-refunds"
        by_check = await c.post(url, json=_refund(check["id"]))  # the check's credit was all spent
        assert (by_check.status_code, by_check.json()["detail"]) == (409, credit.NOT_REFUNDABLE)
        assert (await c.post(url, json=_refund(cash["id"], request_id="refund-b2-0002", amount_cents=1500))).status_code == 409
        by_cash = await c.post(url, json=_refund(cash["id"], request_id="refund-b2-0003", amount_cents=1000))
        assert by_cash.status_code == 200 and by_cash.json()["credit"]["payment_method"] == "cash"
        await _invariant(db)
    asyncio.run(scenario(run, monkeypatch))


def test_credit_that_came_by_transfer_is_refunded_by_the_original_payers_method(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        await db.invoices.insert_one(invoice(total=100))
        await _lot(db, 5000, "check", "lot-check", "2026-10-01T00:00:00+00:00")
        holder["actor"] = actors["facility"]
        tid = (await c.post("/api/invoices/invoice/barn-credit-transfers", json=_transfer())).json()["id"]
        holder["actor"] = actors["payer"]
        assert (await c.post(f"/api/billing/barn-credit-transfers/{tid}/accept", json={"confirmed": True})).status_code == 200
        lot = await db[credit.ENTRIES].find_one({"kind": "transferred_in"})
        assert (lot["payer_user_id"], lot["payment_method"], lot["invoice_id"], lot["origin_payer_user_id"]) == (
            "guardian", "check", "invoice", "payer")
        holder["actor"] = actors["facility"]
        done = await c.post("/api/invoices/invoice/barn-credit-refunds", json=_refund(lot["id"], amount_cents=2000))
        assert done.status_code == 200 and done.json()["credit"]["payment_method"] == "check", done.text
        assert (await _balance(db, "guardian"), await _balance(db, "payer")) == (0, 3000)
        await _invariant(db, "guardian")
        await _invariant(db, "payer")
    asyncio.run(scenario(run, monkeypatch))


def _surplus_returned(payment_entry_id, **changes):
    return {"request_id": "surplus-ret-01", "payment_entry_id": payment_entry_id, "reason": "The check bounced",
            "evidence_reference": "bank-return-77", "confirmed": True, **changes}


def test_a_returned_surplus_payment_takes_its_credit_back_unwinding_what_it_paid(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        await db.invoices.insert_many([invoice(total=100), invoice(id="second", total=30)])
        holder["actor"] = actors["facility"]
        paid = (await c.post("/api/invoices/invoice/overpayment", json=_overpay())).json()  # 5000 of credit
        assert (await c.post("/api/invoices/second/apply-barn-credit", json=_apply())).status_code == 200
        assert (await db.invoices.find_one({"id": "second"}))["status"] == "paid"
        url = "/api/invoices/invoice/barn-credit-surplus-returned"
        done = await c.post(url, json=_surplus_returned(paid["entry_id"]))
        assert done.status_code == 200, done.text
        second = await db.invoices.find_one({"id": "second"}, {"_id": 0})
        assert second["status"] == "open" and journal.position(second)["remaining_service_cents"] == 3000  # reopened
        first = await db.invoices.find_one({"id": "invoice"}, {"_id": 0})
        assert first["status"] == "open" and journal.position(first)["returned_cents"] == 10000
        assert await _balance(db, "payer") == 0
        await _invariant(db)
        kinds = [e["kind"] for e in await db[credit.ENTRIES].find({}).sort("at", 1).to_list(20)]
        assert kinds == ["surplus", "applied", "unapplied", "clawed_back"]
        again = await c.post(url, json=_surplus_returned(paid["entry_id"]))  # repeated: nothing moves twice
        assert again.status_code == 200 and await db[credit.ENTRIES].count_documents({}) == 4
        assert journal.position(await db.invoices.find_one({"id": "invoice"}, {"_id": 0}))["returned_cents"] == 10000
        # The ordinary routes still refuse to return a surplus payment or reverse an application.
        undo = await c.post("/api/invoices/invoice/financial-adjustments",
                            json=body(request_id="undo-again", kind="payment_returned", amount_cents=10000,
                                      related_entry_id=paid["entry_id"], reason="Check bounced"))
        assert undo.status_code == 409
    asyncio.run(scenario(run, monkeypatch))


def test_credit_that_already_left_the_wallet_is_not_clawed_back(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        await db.invoices.insert_one(invoice(total=100))
        holder["actor"] = actors["facility"]
        paid = (await c.post("/api/invoices/invoice/overpayment", json=_overpay())).json()
        surplus = paid["credit"]["id"]
        assert (await c.post("/api/invoices/invoice/barn-credit-refunds", json=_refund(surplus, amount_cents=1000))).status_code == 200
        refused = await c.post("/api/invoices/invoice/barn-credit-surplus-returned", json=_surplus_returned(paid["entry_id"]))
        assert refused.status_code == 409 and "refunded" in refused.json()["detail"]
        assert await _balance(db, "payer") == 4000  # nothing changed
        assert journal.position(await db.invoices.find_one({"id": "invoice"}, {"_id": 0}))["returned_cents"] == 0
        # The refused clawback released its hold: the rest of the credit is the payer's to use as before.
        again = await c.post("/api/invoices/invoice/barn-credit-refunds",
                             json=_refund(surplus, request_id="refund-after-01", amount_cents=1000))
        assert again.status_code == 200, again.text
    asyncio.run(scenario(run, monkeypatch))


def test_a_return_the_journal_would_refuse_is_refused_before_any_credit_moves(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        await db.invoices.insert_many([invoice(total=100), invoice(id="second", total=30)])
        holder["actor"] = actors["facility"]
        paid = (await c.post("/api/invoices/invoice/overpayment", json=_overpay())).json()
        assert (await c.post("/api/invoices/second/apply-barn-credit", json=_apply())).status_code == 200
        await db.invoices.update_one({"id": "invoice"}, {"$set": {"status": "void"}})
        refused = await c.post("/api/invoices/invoice/barn-credit-surplus-returned", json=_surplus_returned(paid["entry_id"]))
        assert refused.status_code == 409
        assert await _balance(db, "payer") == 2000 and (await db.invoices.find_one({"id": "second"}))["status"] == "paid"
        assert not await db[credit.ENTRIES].find_one({"claw_back": {"$exists": True}})
    asyncio.run(scenario(run, monkeypatch))


def test_nobody_moves_credit_to_themselves(monkeypatch):
    """Lead, #947 review: a payer who also holds the barn's billing authority neither records nor approves
    a refund of their own credit, and a billing person cannot propose a transfer to themselves."""
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit,refund_approval")
        await db.invoices.insert_one(invoice(total=100, owner_id="manager-2"))
        manager = {"id": "manager-2", "role": "barn_manager", "barn_id": "barn", "minor_status": "adult"}
        await db.users.insert_one(dict(manager))
        lot = await _lot(db, 80000, "check", "lot-mgr", "2026-10-01T00:00:00+00:00", holder="manager-2")
        holder["actor"] = manager
        mine = await c.post("/api/invoices/invoice/barn-credit-refunds", json=_refund(lot["id"]))
        assert (mine.status_code, mine.json()["detail"]) == (403, credit.PAYS_THEMSELVES)
        holder["actor"] = actors["facility"]
        kept = (await c.post("/api/invoices/invoice/barn-credit-refunds", json=_refund(lot["id"], amount_cents=60000))).json()
        holder["actor"] = manager
        approve = await c.post(f"/api/invoices/invoice/barn-credit-refund-approvals/{kept['approval']['id']}/approve")
        assert (approve.status_code, approve.json()["detail"]) == (403, credit.PAYS_THEMSELVES)
        holder["actor"] = actors["facility"]
        to_self = await c.post("/api/invoices/invoice/barn-credit-transfers", json=_transfer(recipient_user_id="facility"))
        assert (to_self.status_code, to_self.json()["detail"]) == (403, credit.PAYS_THEMSELVES)
    asyncio.run(scenario(run, monkeypatch))


def test_a_repeated_answer_is_audited_once_and_concurrent_accepts_move_once(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        await db.invoices.insert_one(invoice(total=100))
        await _lot(db, 5000, "check", "lot-check", "2026-10-01T00:00:00+00:00")
        holder["actor"] = actors["facility"]
        tid = (await c.post("/api/invoices/invoice/barn-credit-transfers", json=_transfer())).json()["id"]
        payer = actors["payer"]
        outcomes = await asyncio.gather(*(credit.decide_transfer(db, payer, tid, accept=True) for _ in range(2)),
                                        return_exceptions=True)
        changed = [o[1] for o in outcomes if isinstance(o, tuple)]
        assert changed.count(True) == 1 and all(isinstance(o, (tuple, HTTPException)) for o in outcomes)
        assert (await _balance(db, "payer"), await _balance(db, "guardian")) == (3000, 2000)
        from core import audit
        audit.record.reset_mock()
        holder["actor"] = payer
        assert (await c.post(f"/api/billing/barn-credit-transfers/{tid}/accept", json={"confirmed": True})).status_code == 200
        assert not [a for a in audit.record.await_args_list if a.kwargs.get("action", "").startswith("barn_credit.transfer")]
    asyncio.run(scenario(run, monkeypatch))


def test_a_refund_racing_a_transfer_never_spends_the_same_credit_twice(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        row = invoice(total=100)
        await db.invoices.insert_one(dict(row))
        lot = await _lot(db, 3000, "check", "lot-check", "2026-10-01T00:00:00+00:00")
        holder["actor"] = actors["facility"]
        tid = (await c.post("/api/invoices/invoice/barn-credit-transfers", json=_transfer(amount_cents=2500))).json()["id"]
        outcomes = await asyncio.gather(
            credit.decide_transfer(db, actors["payer"], tid, accept=True),
            credit.refund_credit(db, actors["facility"], row, _refund(lot["id"], amount_cents=2500)),
            return_exceptions=True)
        assert sum(not isinstance(o, Exception) for o in outcomes) == 1
        assert await _balance(db, "payer") + await _balance(db, "guardian") == 500 + (2500 if isinstance(outcomes[0], tuple) else 0)
        await _invariant(db)
    asyncio.run(scenario(run, monkeypatch))


def test_a_give_back_claim_never_reads_as_a_pending_adjustment(monkeypatch):
    async def run(c, db, actors, holder):
        row = invoice(total=100)
        await db.invoices.insert_one(dict(row))
        from core import invoice_financial_commands as commands
        await db[commands.COLLECTION].insert_one({"_id": "gb-1", "invoice_id": "invoice", "barn_id": row["barn_id"],
                                                  "actor_id": "facility", "kind": "barn_credit_give_back",
                                                  "state": "complete", "details": {"request_id": "apply-00001"}})
        with pytest.raises(HTTPException) as caught:
            await journal.receipt(db, actors["facility"], row, "apply-00001")
        assert caught.value.status_code == 404
    asyncio.run(scenario(run, monkeypatch))


def test_a_stopped_clawback_holds_the_credit_until_another_billing_person_finishes_it(monkeypatch):
    """#957 review: credit an unwound application gives back stays held for the clawback alone."""
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        await db.invoices.insert_many([invoice(total=100), invoice(id="second", total=30), invoice(id="third", total=20)])
        manager = {"id": "manager-2", "role": "barn_manager", "barn_id": "barn", "minor_status": "adult"}
        await db.users.insert_one(dict(manager))
        holder["actor"] = actors["facility"]
        paid = (await c.post("/api/invoices/invoice/overpayment", json=_overpay())).json()  # 5000 by check
        assert (await c.post("/api/invoices/second/apply-barn-credit", json=_apply())).status_code == 200  # 3000
        assert (await c.post("/api/invoices/third/apply-barn-credit", json=_apply(request_id="apply-third", amount_cents=2000))).status_code == 200
        await db.invoices.update_one({"id": "second"}, {"$set": {"financial_command": {"id": "someone-else"}}})
        stopped = await c.post("/api/invoices/invoice/barn-credit-surplus-returned", json=_surplus_returned(paid["entry_id"]))
        assert stopped.status_code == 409  # third was unwound (newest first), then second was busy
        assert await _balance(db, "payer") == 2000
        # Nothing but the clawback may spend that credit now.
        refund = await c.post("/api/invoices/invoice/barn-credit-refunds", json=_refund(paid["credit"]["id"], amount_cents=2000))
        assert (refund.status_code, refund.json()["detail"]) == (409, credit.NOT_REFUNDABLE)
        tid = (await c.post("/api/invoices/invoice/barn-credit-transfers", json=_transfer())).json()["id"]
        holder["actor"] = actors["payer"]
        assert (await c.post(f"/api/billing/barn-credit-transfers/{tid}/accept", json={"confirmed": True})).status_code == 409
        await db.invoices.update_one({"id": "second"}, {"$unset": {"financial_command": ""}})
        holder["actor"] = manager  # another billing person finishes it
        done = await c.post("/api/invoices/invoice/barn-credit-surplus-returned", json=_surplus_returned(paid["entry_id"]))
        assert done.status_code == 200, done.text
        assert await _balance(db, "payer") == 0 and await _balance(db, "guardian") == 0
        for other, owed in (("second", 3000), ("third", 2000)):
            assert journal.position(await db.invoices.find_one({"id": other}, {"_id": 0}))["remaining_service_cents"] == owed
        assert journal.position(await db.invoices.find_one({"id": "invoice"}, {"_id": 0}))["returned_cents"] == 10000
        await _invariant(db)
    asyncio.run(scenario(run, monkeypatch))


def test_the_original_payer_never_refunds_credit_they_passed_on(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit,refund_approval")
        await db.invoices.insert_one(invoice(total=100, owner_id="manager-2"))
        manager = {"id": "manager-2", "role": "barn_manager", "barn_id": "barn", "minor_status": "adult"}
        await db.users.insert_one(dict(manager))
        await _lot(db, 90000, "check", "lot-mgr", "2026-10-01T00:00:00+00:00", holder="manager-2")
        holder["actor"] = actors["facility"]
        tid = (await c.post("/api/invoices/invoice/barn-credit-transfers", json=_transfer(amount_cents=70000))).json()["id"]
        holder["actor"] = manager
        assert (await c.post(f"/api/billing/barn-credit-transfers/{tid}/accept", json={"confirmed": True})).status_code == 200
        lot = await db[credit.ENTRIES].find_one({"kind": "transferred_in"})
        own = await c.post("/api/invoices/invoice/barn-credit-refunds", json=_refund(lot["id"]))
        assert (own.status_code, own.json()["detail"]) == (403, credit.PAYS_THEMSELVES)
        holder["actor"] = actors["facility"]
        kept = (await c.post("/api/invoices/invoice/barn-credit-refunds", json=_refund(lot["id"], amount_cents=60000))).json()
        holder["actor"] = manager
        approve = await c.post(f"/api/invoices/invoice/barn-credit-refund-approvals/{kept['approval']['id']}/approve")
        assert (approve.status_code, approve.json()["detail"]) == (403, credit.PAYS_THEMSELVES)
        assert await _balance(db, "guardian") == 70000
    asyncio.run(scenario(run, monkeypatch))


def test_an_application_from_two_payments_is_restored_once_when_both_come_back(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        await db.invoices.insert_many([invoice(total=100), invoice(id="other", total=100), invoice(id="second", total=60)])
        holder["actor"] = actors["facility"]
        first = (await c.post("/api/invoices/invoice/overpayment", json=_overpay())).json()  # 5000
        second_paid = (await c.post("/api/invoices/other/overpayment", json=_overpay(request_id="overpay-0002",
                                                                                    evidence_reference="check-882"))).json()
        assert (await c.post("/api/invoices/second/apply-barn-credit", json=_apply(amount_cents=6000))).status_code == 200
        applied = await db[credit.ENTRIES].find_one({"kind": "applied"})
        assert [p["cents"] for p in applied["lots"]] == [5000, 1000]  # oldest first, across both payments
        assert (await c.post("/api/invoices/invoice/barn-credit-surplus-returned", json=_surplus_returned(first["entry_id"]))).status_code == 200
        assert await _balance(db, "payer") == 5000  # the second payment's credit, whole again
        assert (await c.post("/api/invoices/other/barn-credit-surplus-returned",
                             json=_surplus_returned(second_paid["entry_id"], request_id="surplus-ret-02"))).status_code == 200
        assert await _balance(db, "payer") == 0
        assert await db[credit.ENTRIES].count_documents({"kind": "unapplied"}) == 1
        await _invariant(db)
    asyncio.run(scenario(run, monkeypatch))


def test_a_raced_duplicate_refund_is_recorded_and_reported_once(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        row = invoice(total=100)
        await db.invoices.insert_one(dict(row))
        lot = await _lot(db, 5000, "check", "lot-check", "2026-10-01T00:00:00+00:00")
        outcomes = await asyncio.gather(*(credit.refund_credit(db, actors["facility"], row, _refund(lot["id"])) for _ in range(2)),
                                        return_exceptions=True)
        made = [o for o in outcomes if isinstance(o, dict)]
        assert [o["created"] for o in made].count(True) == 1 and await _balance(db, "payer") == 3000
    asyncio.run(scenario(run, monkeypatch))


MANAGER = {"id": "manager-2", "role": "barn_manager", "barn_id": "barn", "minor_status": "adult"}
RELEASE = "/api/invoices/invoice/barn-credit-surplus-returned/release"


def _release(payment_entry_id, **changes):
    return _surplus_returned(payment_entry_id, **{"request_id": "release-hold-01", "reason": "The bank reversed the return",
                                                  "evidence_reference": "bank-letter-12", **changes})


async def _stopped_clawback(c, db, actors, holder):
    """A clawback that unwound the newest application, then stopped on a busy invoice: 2000 held."""
    await db.invoices.insert_many([invoice(total=100), invoice(id="second", total=30), invoice(id="third", total=20)])
    await db.users.insert_one(dict(MANAGER))
    holder["actor"] = actors["facility"]
    paid = (await c.post("/api/invoices/invoice/overpayment", json=_overpay())).json()  # 5000 by check
    assert (await c.post("/api/invoices/second/apply-barn-credit", json=_apply())).status_code == 200
    assert (await c.post("/api/invoices/third/apply-barn-credit", json=_apply(request_id="apply-third", amount_cents=2000))).status_code == 200
    await db.invoices.update_one({"id": "second"}, {"$set": {"financial_command": {"id": "someone-else"}}})
    assert (await c.post("/api/invoices/invoice/barn-credit-surplus-returned", json=_surplus_returned(paid["entry_id"]))).status_code == 409
    await db.invoices.update_one({"id": "second"}, {"$unset": {"financial_command": ""}})
    return paid


async def _age_the_hold(db, minutes=credit.CLAWBACK_LEASE_MINUTES + 1):
    from datetime import datetime, timedelta, timezone
    then = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()
    changed = await db[credit.ENTRIES].update_one({"claw_back": {"$exists": True}},
                                                  {"$set": {"claw_back.at": then, "claw_back.attempt_at": then}})
    assert changed.matched_count == 1


def test_a_frozen_hold_is_released_by_another_billing_person_once_no_attempt_is_running(monkeypatch):
    """Switch-on item for barn_credit (lead, 2 Nov): an audited release path for a frozen clawback hold."""
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        paid = await _stopped_clawback(c, db, actors, holder)
        early = await c.post(RELEASE, json=_release(paid["entry_id"]))
        assert early.status_code == 409 and "may still be running" in early.json()["detail"]
        assert await db[credit.ENTRIES].find_one({"claw_back": {"$exists": True}})  # still held
        await _age_the_hold(db)
        from core import audit
        audit.record.reset_mock()
        holder["actor"] = MANAGER
        done = await c.post(RELEASE, json=_release(paid["entry_id"]))
        assert done.status_code == 200, done.text
        assert (done.json()["state"], done.json()["reopened_invoice_ids"]) == ("released", ["third"])
        released = [a.kwargs for a in audit.record.await_args_list if a.kwargs.get("action") == "barn_credit.hold_released"]
        assert len(released) == 1 and released[0]["metadata"]["reopened_invoice_ids"] == ["third"]
        lot = await db[credit.ENTRIES].find_one({"kind": "surplus"})
        assert "claw_back" not in lot and [r["actor_id"] for r in lot["hold_releases"]] == ["manager-2"]
        assert lot["hold_releases"][0]["reason"] == "The bank reversed the return"
        # What the stopped clawback unwound stays unwound; the credit is the payer's to use again.
        assert journal.position(await db.invoices.find_one({"id": "third"}, {"_id": 0}))["remaining_service_cents"] == 2000
        assert (await db.invoices.find_one({"id": "second"}))["status"] == "paid"
        assert await _balance(db, "payer") == 2000
        holder["actor"] = actors["facility"]
        assert (await c.post("/api/invoices/third/apply-barn-credit",
                             json=_apply(request_id="apply-third-2", amount_cents=2000))).status_code == 200
        await _invariant(db)
        # The same release again changes nothing and is not audited twice.
        holder["actor"] = MANAGER
        audit.record.reset_mock()
        again = await c.post(RELEASE, json=_release(paid["entry_id"]))
        assert again.status_code == 200 and len((await db[credit.ENTRIES].find_one({"kind": "surplus"}))["hold_releases"]) == 1
        assert not [a for a in audit.record.await_args_list if a.kwargs.get("action") == "barn_credit.hold_released"]
    asyncio.run(scenario(run, monkeypatch))


def test_repeating_the_return_after_a_release_holds_the_credit_again_and_finishes(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        paid = await _stopped_clawback(c, db, actors, holder)
        await _age_the_hold(db)
        assert (await c.post(RELEASE, json=_release(paid["entry_id"]))).status_code == 200
        done = await c.post("/api/invoices/invoice/barn-credit-surplus-returned", json=_surplus_returned(paid["entry_id"]))
        assert done.status_code == 200, done.text
        assert await _balance(db, "payer") == 0
        assert journal.position(await db.invoices.find_one({"id": "invoice"}, {"_id": 0}))["returned_cents"] == 10000
        taken = await c.post(RELEASE, json=_release(paid["entry_id"], request_id="release-hold-02"))
        assert (taken.status_code, taken.json()["detail"]) == (409, credit.ALREADY_TAKEN)
        replay = await c.post(RELEASE, json=_release(paid["entry_id"]))  # the first release, asked again
        assert replay.status_code == 200 and replay.json()["state"] == "taken"
        await _invariant(db)
    asyncio.run(scenario(run, monkeypatch))


def test_a_new_attempt_restarts_the_wait_and_a_raced_attempt_stops_the_release(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        paid = await _stopped_clawback(c, db, actors, holder)
        await _age_the_hold(db)
        await db.invoices.update_one({"id": "second"}, {"$set": {"financial_command": {"id": "someone-else"}}})
        assert (await c.post("/api/invoices/invoice/barn-credit-surplus-returned",
                             json=_surplus_returned(paid["entry_id"]))).status_code == 409  # tried again, stopped again
        waiting = await c.post(RELEASE, json=_release(paid["entry_id"]))
        assert waiting.status_code == 409 and "may still be running" in waiting.json()["detail"]
        await _age_the_hold(db)
        seen = credit._reopened_by

        async def raced(db_, lot_id):  # an attempt starts after the release has read the hold
            await db_[credit.ENTRIES].update_one({"id": lot_id}, {"$set": {"claw_back.attempt_at": credit._now()}})
            return await seen(db_, lot_id)
        monkeypatch.setattr(credit, "_reopened_by", raced)
        lost = await c.post(RELEASE, json=_release(paid["entry_id"]))
        assert lost.status_code == 409 and "tried again meanwhile" in lost.json()["detail"]
        assert await db[credit.ENTRIES].find_one({"claw_back": {"$exists": True}})
    asyncio.run(scenario(run, monkeypatch))


def test_a_hold_from_before_attempts_were_stamped_is_released_after_the_wait(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        paid = await _stopped_clawback(c, db, actors, holder)
        await _age_the_hold(db)
        await db[credit.ENTRIES].update_one({"claw_back": {"$exists": True}}, {"$unset": {"claw_back.attempt_at": ""}})
        done = await c.post(RELEASE, json=_release(paid["entry_id"]))
        assert done.status_code == 200, done.text
        assert not await db[credit.ENTRIES].find_one({"claw_back": {"$exists": True}})
    asyncio.run(scenario(run, monkeypatch))


def test_a_hold_is_never_released_by_its_payer_nor_when_there_is_none(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        await db.invoices.insert_one(invoice(total=100, owner_id="manager-2"))
        await db.users.insert_one(dict(MANAGER))
        holder["actor"] = actors["facility"]
        paid = (await c.post("/api/invoices/invoice/overpayment", json=_overpay())).json()
        unheld = await c.post(RELEASE, json=_release(paid["entry_id"]))
        assert (unheld.status_code, unheld.json()["detail"]) == (409, credit.NOT_HELD)
        await db[credit.ENTRIES].update_one({"kind": "surplus"}, {"$set": {"claw_back": {"payment_entry_id": paid["entry_id"]}}})
        await _age_the_hold(db)
        holder["actor"] = MANAGER  # the payer, who also holds the barn's billing authority
        own = await c.post(RELEASE, json=_release(paid["entry_id"]))
        assert (own.status_code, own.json()["detail"]) == (403, credit.PAYS_THEMSELVES)
        assert await db[credit.ENTRIES].find_one({"claw_back": {"$exists": True}})
        holder["actor"] = actors["facility"]
        assert (await c.post(RELEASE, json=_release(paid["entry_id"], confirmed=False))).status_code == 422
        monkeypatch.setenv("FINANCE_FEATURES", "")
        assert (await c.post(RELEASE, json=_release(paid["entry_id"]))).status_code == 404
        assert await db[credit.ENTRIES].find_one({"claw_back": {"$exists": True}})
    asyncio.run(scenario(run, monkeypatch))


def test_each_attempt_restamps_the_hold_and_keeps_when_it_was_first_held(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        paid = await _stopped_clawback(c, db, actors, holder)
        first = (await db[credit.ENTRIES].find_one({"kind": "surplus"}))["claw_back"]
        assert first["attempt_at"] == first["at"]
        await _age_the_hold(db)
        aged = (await db[credit.ENTRIES].find_one({"kind": "surplus"}))["claw_back"]
        await db.invoices.update_one({"id": "second"}, {"$set": {"financial_command": {"id": "someone-else"}}})
        assert (await c.post("/api/invoices/invoice/barn-credit-surplus-returned",
                             json=_surplus_returned(paid["entry_id"]))).status_code == 409
        again = (await db[credit.ENTRIES].find_one({"kind": "surplus"}))["claw_back"]
        assert again["at"] == aged["at"] and again["attempt_at"] > aged["attempt_at"]
    asyncio.run(scenario(run, monkeypatch))


def test_a_release_during_an_attempt_stops_it_before_the_next_unwind_and_takes_nothing(monkeypatch):
    """#hold-release review: a running clawback goes on only while the hold carries its own stamp."""
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        await db.invoices.insert_many([invoice(total=100), invoice(id="second", total=30), invoice(id="third", total=20)])
        holder["actor"] = actors["facility"]
        paid = (await c.post("/api/invoices/invoice/overpayment", json=_overpay())).json()
        assert (await c.post("/api/invoices/second/apply-barn-credit", json=_apply())).status_code == 200
        assert (await c.post("/api/invoices/third/apply-barn-credit", json=_apply(request_id="apply-third", amount_cents=2000))).status_code == 200
        unwind = credit._unapply

        async def released_after_first(db_, *args, **kwargs):  # a release lands once the first unwind is done
            await unwind(db_, *args, **kwargs)
            await db_[credit.ENTRIES].update_one({"kind": "surplus"}, {"$unset": {"claw_back": ""}})
        monkeypatch.setattr(credit, "_unapply", released_after_first)
        stopped = await c.post("/api/invoices/invoice/barn-credit-surplus-returned", json=_surplus_returned(paid["entry_id"]))
        assert (stopped.status_code, stopped.json()["detail"]) == (409, credit.RELEASED_MEANWHILE)
        assert (await db.invoices.find_one({"id": "second"}))["status"] == "paid"  # not unwound
        assert not await db[credit.ENTRIES].find_one({"kind": "clawed_back"})
        assert await _balance(db, "payer") == 2000
        await _invariant(db)
    asyncio.run(scenario(run, monkeypatch))


def test_credit_a_stopped_attempt_already_took_is_never_released(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        await db.invoices.insert_one(invoice(total=100))
        holder["actor"] = actors["facility"]
        paid = (await c.post("/api/invoices/invoice/overpayment", json=_overpay())).json()

        async def stop_before_the_return(*args, **kwargs):  # the credit is taken, then the return is never recorded
            raise HTTPException(503, "stopped")
        from core import financial_journal
        record = financial_journal.record
        monkeypatch.setattr(financial_journal, "record", stop_before_the_return)
        assert (await c.post("/api/invoices/invoice/barn-credit-surplus-returned",
                             json=_surplus_returned(paid["entry_id"]))).status_code == 503
        monkeypatch.setattr(financial_journal, "record", record)
        lot = await db[credit.ENTRIES].find_one({"kind": "surplus"})
        assert lot["remaining_cents"] == 0 and lot["claw_back"]["taken_at"]
        await _age_the_hold(db)
        taken = await c.post(RELEASE, json=_release(paid["entry_id"]))
        assert (taken.status_code, taken.json()["detail"]) == (409, credit.ALREADY_TAKEN)
        # A clawback that takes the credit while a release is between its checks and its write still wins.
        await db[credit.ENTRIES].delete_one({"kind": "clawed_back"})
        lost = await c.post(RELEASE, json=_release(paid["entry_id"], request_id="release-hold-03"))
        assert lost.status_code == 409 and "tried again meanwhile" in lost.json()["detail"]
        assert (await db[credit.ENTRIES].find_one({"kind": "surplus"}))["claw_back"]
    asyncio.run(scenario(run, monkeypatch))


def test_a_replayed_release_says_when_the_credit_is_held_again(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        paid = await _stopped_clawback(c, db, actors, holder)
        await _age_the_hold(db)
        assert (await c.post(RELEASE, json=_release(paid["entry_id"]))).json()["state"] == "released"
        await db.invoices.update_one({"id": "second"}, {"$set": {"financial_command": {"id": "someone-else"}}})
        assert (await c.post("/api/invoices/invoice/barn-credit-surplus-returned",
                             json=_surplus_returned(paid["entry_id"]))).status_code == 409
        replay = await c.post(RELEASE, json=_release(paid["entry_id"]))
        assert replay.status_code == 200 and replay.json()["state"] == "held_again"
        assert replay.json()["reopened_invoice_ids"] == ["third"]
    asyncio.run(scenario(run, monkeypatch))


def test_credit_refunded_after_a_release_is_not_clawed_back_and_earlier_unwinds_stand(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        paid = await _stopped_clawback(c, db, actors, holder)
        await _age_the_hold(db)
        assert (await c.post(RELEASE, json=_release(paid["entry_id"]))).status_code == 200
        assert (await c.post("/api/invoices/invoice/barn-credit-refunds",
                             json=_refund(paid["credit"]["id"], amount_cents=2000))).status_code == 200
        refused = await c.post("/api/invoices/invoice/barn-credit-surplus-returned", json=_surplus_returned(paid["entry_id"]))
        assert refused.status_code == 409 and "refunded" in refused.json()["detail"]
        lot = await db[credit.ENTRIES].find_one({"kind": "surplus"})
        assert "claw_back" not in lot and len(lot["hold_releases"]) == 1
        assert journal.position(await db.invoices.find_one({"id": "third"}, {"_id": 0}))["remaining_service_cents"] == 2000
        await _invariant(db)
    asyncio.run(scenario(run, monkeypatch))


def test_a_release_between_the_hold_and_the_take_leaves_the_credit_untaken(monkeypatch):
    """#hold-release review 2: with nothing to unwind, the take itself checks the hold is still this attempt's."""
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        await db.invoices.insert_one(invoice(total=100))
        holder["actor"] = actors["facility"]
        paid = (await c.post("/api/invoices/invoice/overpayment", json=_overpay())).json()
        indexes = credit.ensure_indexes

        async def released_now(db_):  # runs inside the take, after the hold was stamped
            await db_[credit.ENTRIES].update_one({"kind": "surplus"}, {"$unset": {"claw_back": ""}})
            await indexes(db_)
        monkeypatch.setattr(credit, "ensure_indexes", released_now)
        stopped = await c.post("/api/invoices/invoice/barn-credit-surplus-returned", json=_surplus_returned(paid["entry_id"]))
        assert (stopped.status_code, stopped.json()["detail"]) == (409, credit.RELEASED_MEANWHILE)
        assert not await db[credit.ENTRIES].find_one({"kind": "clawed_back"})
        assert await _balance(db, "payer") == 5000
        assert journal.position(await db.invoices.find_one({"id": "invoice"}, {"_id": 0}))["returned_cents"] == 0
        await _invariant(db)
    asyncio.run(scenario(run, monkeypatch))


# ---------------- FU-FIN-05: an operator gives back an application its maker can't finish ----------------
OPERATOR = {"id": "billing-op", "platform_role": "billing_admin", "role": "admin", "barn_id": "primary"}


def _admin_client(db, who):
    import httpx
    from fastapi import FastAPI
    from privileged_session_support import proven_verdict
    from routes.admin_billing_actions import build_router as admin_router

    async def current():
        return {**who, "_privileged_session": proven_verdict()}
    app = FastAPI()
    app.include_router(admin_router(db=db, get_current_user=current), prefix="/api")
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def _give_back_url(entry_id):
    return f"/api/admin/billing/barn-credit/applications/{entry_id}/give-back"


GIVE_BACK = {"reason": "The manager who applied it has left; the payer asked", "evidence_reference": "ticket-4411"}


async def _abandoned(c, db, actors, holder):
    """An overpayment of 5000, then a manager's application of 3000 to another invoice that took the credit and
    stopped before its journal entry (nothing written there, nothing given back)."""
    await db.invoices.insert_many([invoice(total=100), invoice(id="second", total=30)])
    await db.users.insert_one(dict(MANAGER))
    holder["actor"] = actors["facility"]
    paid = (await c.post("/api/invoices/invoice/overpayment", json=_overpay())).json()
    applied = await credit._write(db, barn_id="barn", payer_user_id="payer", kind="applied", delta=-3000,
                                  source_ref="apply:barn:second:manager-2:apply-00009", at=credit._now(),
                                  actor_id="manager-2", invoice_id="second")
    assert await _balance(db, "payer") == 2000
    return paid, applied


def test_an_abandoned_application_is_given_back_only_once_its_maker_cannot_finish_it(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        paid, applied = await _abandoned(c, db, actors, holder)
        from core import audit
        async with _admin_client(db, OPERATOR) as admin:
            still = await admin.post(_give_back_url(applied["id"]), json=GIVE_BACK)
            assert still.status_code == 409 and "manager-2" in still.json()["detail"]  # the maker can finish it
            assert await _balance(db, "payer") == 2000
            await db.users.update_one({"id": "manager-2"}, {"$set": {"account_status": "suspended"}})
            audit.record.reset_mock()
            done = await admin.post(_give_back_url(applied["id"]), json=GIVE_BACK)
            assert done.status_code == 200, done.text
            assert (done.json()["state"], done.json()["credit"]["amount_cents"]) == ("given_back", 3000)
            assert await _balance(db, "payer") == 5000
            await _invariant(db)
            back = await db[credit.ENTRIES].find_one({"source_ref": "apply:barn:second:manager-2:apply-00009:returned"})
            assert (back["actor_id"], back["reason"], back["evidence_reference"], back["given_back_for"]) == (
                "billing-op", GIVE_BACK["reason"], "ticket-4411", "manager-2")
            second = await db.invoices.find_one({"id": "second"}, {"_id": 0})
            assert second["status"] == "open" and not second.get("financial_command")  # untouched, command released
            assert not (second.get("financial_ledger") or {}).get("entries")  # nothing was ever recorded there
            given = [a.kwargs for a in audit.record.await_args_list
                     if a.kwargs.get("action") == "admin.billing.barn_credit.application_given_back"]
            assert len(given) == 1 and given[0]["metadata"]["evidence_reference"] == "ticket-4411"
            audit.record.reset_mock()
            from core import invoice_financial_commands as commands
            revision = (await db.invoices.find_one({"id": "second"}))["financial_revision"]
            claims = await db[commands.COLLECTION].count_documents({})
            again = await admin.post(_give_back_url(applied["id"]), json=GIVE_BACK)
            assert again.status_code == 200 and again.json()["state"] == "given_back"
            # A replay touches nothing: no new claim on the invoice, no revision bump.
            assert (await db.invoices.find_one({"id": "second"}))["financial_revision"] == revision
            assert await db[commands.COLLECTION].count_documents({}) == claims
            assert await _balance(db, "payer") == 5000 and not [
                a for a in audit.record.await_args_list if a.kwargs.get("action") == "admin.billing.barn_credit.application_given_back"]
        # The return it blocked now goes through.
        holder["actor"] = actors["facility"]
        returned = await c.post("/api/invoices/invoice/barn-credit-surplus-returned", json=_surplus_returned(paid["entry_id"]))
        assert returned.status_code == 200, returned.text
        assert await _balance(db, "payer") == 0
        await _invariant(db)
    asyncio.run(scenario(run, monkeypatch))


@pytest.mark.parametrize("gone", ["left", "deleted", "disabled_flag", "no_account"])
def test_a_maker_who_left_or_lost_their_account_cannot_finish_it(monkeypatch, gone):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        _, applied = await _abandoned(c, db, actors, holder)
        change = {"left": {"$set": {"barn_id": "elsewhere"}}, "deleted": {"$set": {"account_status": "deleted"}},
                  "disabled_flag": {"$set": {"disabled": True}}}.get(gone)
        if change:
            await db.users.update_one({"id": "manager-2"}, change)
        else:
            await db.users.delete_one({"id": "manager-2"})
        async with _admin_client(db, OPERATOR) as admin:
            done = await admin.post(_give_back_url(applied["id"]), json=GIVE_BACK)
        assert done.status_code == 200, done.text
        assert await _balance(db, "payer") == 5000
    asyncio.run(scenario(run, monkeypatch))


def test_a_give_back_is_refused_for_a_recorded_application_the_payer_a_busy_invoice_or_the_switch_off(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        _, applied = await _abandoned(c, db, actors, holder)
        await db.users.update_one({"id": "manager-2"}, {"$set": {"account_status": "suspended"}})
        async with _admin_client(db, {**OPERATOR, "id": "payer"}) as payer_admin:
            own = await payer_admin.post(_give_back_url(applied["id"]), json=GIVE_BACK)
            assert (own.status_code, own.json()["detail"]) == (403, credit.PAYS_THEMSELVES)
        async with _admin_client(db, OPERATOR) as admin:
            assert (await admin.post(_give_back_url("nope"), json=GIVE_BACK)).status_code == 404
            assert (await admin.post(_give_back_url(applied["id"]), json={"reason": "x", "evidence_reference": "ticket"})).status_code == 422
            await db.invoices.update_one({"id": "second"}, {"$set": {"financial_command": {"id": "someone-else"}}})
            busy = await admin.post(_give_back_url(applied["id"]), json=GIVE_BACK)
            assert busy.status_code == 409 and await _balance(db, "payer") == 2000
            await db.invoices.update_one({"id": "second"}, {"$unset": {"financial_command": ""}})
            monkeypatch.setenv("FINANCE_FEATURES", "")
            assert (await admin.post(_give_back_url(applied["id"]), json=GIVE_BACK)).status_code == 404
            monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
            # A real application, recorded on its invoice, is never given back this way.
            holder["actor"] = actors["facility"]
            await db.invoices.insert_one(invoice(id="third", total=20))
            assert (await c.post("/api/invoices/third/apply-barn-credit",
                                 json=_apply(request_id="apply-third", amount_cents=2000))).status_code == 200
            recorded = await db[credit.ENTRIES].find_one({"kind": "applied", "invoice_id": "third"})
            refused = await admin.post(_give_back_url(recorded["id"]), json=GIVE_BACK)
            assert (refused.status_code, refused.json()["detail"]) == (409, credit.NOT_ABANDONED)
            assert await _balance(db, "payer") == 0
        await _invariant(db)
    asyncio.run(scenario(run, monkeypatch))


def test_an_application_a_return_already_undid_is_not_given_back(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        await db.invoices.insert_many([invoice(total=100), invoice(id="second", total=30)])
        await db.users.insert_one({**MANAGER, "account_status": "deleted"})
        holder["actor"] = actors["facility"]
        paid = (await c.post("/api/invoices/invoice/overpayment", json=_overpay())).json()
        assert (await c.post("/api/invoices/second/apply-barn-credit", json=_apply())).status_code == 200
        assert (await c.post("/api/invoices/invoice/barn-credit-surplus-returned",
                             json=_surplus_returned(paid["entry_id"]))).status_code == 200
        applied = await db[credit.ENTRIES].find_one({"kind": "applied"})
        async with _admin_client(db, OPERATOR) as admin:
            undone = await admin.post(_give_back_url(applied["id"]), json=GIVE_BACK)
        assert undone.status_code == 409 and "already undid" in undone.json()["detail"]
        assert await _balance(db, "payer") == 0
        await _invariant(db)
    asyncio.run(scenario(run, monkeypatch))


async def _cannot_repeat(applied, invoice):
    return None


def test_a_return_names_the_stuck_application_and_the_maker_cannot_reuse_a_given_back_request(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        paid, applied = await _abandoned(c, db, actors, holder)
        stuck = await c.post("/api/invoices/invoice/barn-credit-surplus-returned", json=_surplus_returned(paid["entry_id"]))
        assert stuck.status_code == 409 and f"entry {applied['id']}, invoice second" in stuck.json()["detail"]
        done = await credit.give_back_abandoned(db, OPERATOR, applied["id"], GIVE_BACK, maker_can_repeat=_cannot_repeat)
        assert done["changed"] is True
        holder["actor"] = MANAGER  # the maker comes back and repeats their old request
        again = await c.post("/api/invoices/second/apply-barn-credit", json=_apply(request_id="apply-00009"))
        assert (again.status_code, again.json()["detail"]) == (409, credit.GIVEN_BACK)
        second = await db.invoices.find_one({"id": "second"}, {"_id": 0})
        assert not (second.get("financial_ledger") or {}).get("entries")
        await _invariant(db)
    asyncio.run(scenario(run, monkeypatch))


def test_an_invoice_that_moved_after_it_was_read_refuses_the_give_back(monkeypatch):
    """#1319 review: the command claim compares the invoice as read, so a write since then refuses it."""
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        _, applied = await _abandoned(c, db, actors, holder)

        async def moved_meanwhile(applied_, invoice):
            await db.invoices.update_one({"id": "second"}, {"$inc": {"financial_revision": 1}})
            return None
        with pytest.raises(HTTPException) as refused:
            await credit.give_back_abandoned(db, OPERATOR, applied["id"], GIVE_BACK, maker_can_repeat=moved_meanwhile)
        assert refused.value.status_code == 409
        assert await _balance(db, "payer") == 2000
        assert not await db[credit.ENTRIES].find_one({"kind": "returned"})
    asyncio.run(scenario(run, monkeypatch))


def test_two_operators_giving_back_at_once_give_it_back_once(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        _, applied = await _abandoned(c, db, actors, holder)
        outcomes = await asyncio.gather(*(credit.give_back_abandoned(db, {**OPERATOR, "id": who}, applied["id"], GIVE_BACK,
                                                                    maker_can_repeat=_cannot_repeat)
                                          for who in ("op-a", "op-b")), return_exceptions=True)
        made = [o for o in outcomes if isinstance(o, dict) and o["changed"]]
        assert len(made) == 1 and all(isinstance(o, (dict, HTTPException)) for o in outcomes)
        assert await _balance(db, "payer") == 5000
        assert await db[credit.ENTRIES].count_documents({"kind": "returned"}) == 1
        assert not (await db.invoices.find_one({"id": "second"})).get("financial_command")
        await _invariant(db)
    asyncio.run(scenario(run, monkeypatch))


def test_a_maker_who_bills_this_barn_through_a_membership_can_still_finish_it(monkeypatch):
    """#1319 review: the check runs as the maker's request would, with the role their membership here gives."""
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        _, applied = await _abandoned(c, db, actors, holder)
        await db.barns.insert_one({"id": "home", "name": "Home barn"})
        await db.users.update_one({"id": "manager-2"}, {"$set": {"barn_id": "home", "role": "rider"}})
        await db.account_memberships.insert_one({"id": "m-mgr", "user_id": "manager-2", "barn_id": "barn", "account_id": "barn",
                                                 "account_type": "facility", "membership_status": "active",
                                                 "role": "barn_manager", "role_status": "active"})
        async with _admin_client(db, OPERATOR) as admin:
            still = await admin.post(_give_back_url(applied["id"]), json=GIVE_BACK)
            assert still.status_code == 409 and "manager-2" in still.json()["detail"], still.text
            await db.account_memberships.update_one({"id": "m-mgr"}, {"$set": {"membership_status": "ended"}})
            assert (await admin.post(_give_back_url(applied["id"]), json=GIVE_BACK)).status_code == 200
        assert await _balance(db, "payer") == 5000
    asyncio.run(scenario(run, monkeypatch))


def test_an_operator_who_reads_the_invoice_after_another_gave_it_back_records_nothing(monkeypatch):
    """#1319 review 2: B passes the first check before A writes, then reads the invoice after A finished, so B's
    claim succeeds; the re-check after the claim returns A's give-back unchanged (one entry, one audit)."""
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        _, applied = await _abandoned(c, db, actors, holder)
        b_waiting, a_done = asyncio.Event(), asyncio.Event()

        class _Invoices:
            def __init__(self, real):
                self._real = real

            async def find_one(self, *args, **kwargs):
                b_waiting.set()
                await a_done.wait()  # B reads the invoice only after A has finished
                return await self._real.find_one(*args, **kwargs)

            def __getattr__(self, name):
                return getattr(self._real, name)

        class _Db:
            def __init__(self, real):
                self._real, self.invoices = real, _Invoices(real.invoices)

            def __getitem__(self, name):
                return self._real[name]

            def __getattr__(self, name):
                return getattr(self._real, name)

        b = asyncio.create_task(credit.give_back_abandoned(_Db(db), {**OPERATOR, "id": "op-b"}, applied["id"], GIVE_BACK,
                                                           maker_can_repeat=_cannot_repeat))
        await b_waiting.wait()
        a = await credit.give_back_abandoned(db, {**OPERATOR, "id": "op-a"}, applied["id"], GIVE_BACK,
                                             maker_can_repeat=_cannot_repeat)
        a_done.set()
        late = await b
        assert a["changed"] is True and late["changed"] is False and late["credit"]["id"] == a["credit"]["id"]
        assert await db[credit.ENTRIES].count_documents({"kind": "returned"}) == 1
        assert await _balance(db, "payer") == 5000
        assert not (await db.invoices.find_one({"id": "second"})).get("financial_command")
        await _invariant(db)
    asyncio.run(scenario(run, monkeypatch))
