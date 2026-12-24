"""FF-34-R004 PR 2 (item 6 on #1670): the issuer's barn credit read says whether the payment guard lets this invoice
take an overpayment or a transfer.

The lead's answer (7903775290, option a): POST /invoices/{id}/overpayment and POST /invoices/{id}/barn-credit-transfers
each add the payment guard to the invoice authority the read already checks. The guard looks at the invoice's
students, not at who asks, so GET /invoices/{id}/barn-credit runs each route's own guard with record_denial=False and
answers can_record_overpayment and can_propose_transfer. The panel shows those controls only where they are true.
- The guard is given a copy: on an allowed answer it writes guardian_guard_scope_reference and
  guardian_guard_state_token onto the document it gets, and the read neither returns nor saves them.
- Only a 403 from the guard means false. Any other failure is not an answer: the field is left out.
- Only the issuer's read carries them; the payer's view doesn't.
- The routes keep their own guard, so a refusal after the panel opened still says why.

Real loopback routes and Mongo, the harness of test_barn_credit.py.
"""
import asyncio

from fastapi import HTTPException

from tests.test_barn_credit import _overpay, _seed_credit
from tests.test_financial_allocation_and_disclosure import invoice
from tests.test_trainer_billing_authority import scenario

READ = "/api/invoices/invoice/barn-credit"
FLAGS = {"can_record_overpayment", "can_propose_transfer", "can_refund"}
BEFORE = {"payer_user_id", "balance_cents", "entries"}   # the read's keys before this change
GUARD_KEYS = {"guardian_guard_scope_reference", "guardian_guard_state_token"}


async def _student_invoice(db, student, minor_status, birthdate, **extra):
    await db.student_profiles.insert_one({"id": student, "barn_id": "barn", "minor_status": minor_status,
                                          "birthdate": birthdate})
    await db.invoices.insert_one(invoice(total=100, student_profile_id=student, **extra))
    await _seed_credit(db)


def _denials(audit):
    return [call for call in audit.await_args_list if call.kwargs.get("action") == "invoice.guardian_minor_payment_blocked"]


def test_an_invoice_the_guard_allows_reads_true_and_the_guards_keys_go_nowhere(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        await _student_invoice(db, "adult", "adult", "1998-06-01")
        stored = await db.invoices.find_one({"id": "invoice"}, {"_id": 0})
        holder["actor"] = actors["facility"]
        read = await c.get(READ)
        assert read.status_code == 200, read.text
        body = read.json()
        assert set(body) == BEFORE | FLAGS
        assert (body["can_record_overpayment"], body["can_propose_transfer"], body["can_refund"]) == (True, True, True)
        assert not GUARD_KEYS & set(body)
        # The guard wrote its keys onto the copy it was given, never onto the stored invoice.
        assert await db.invoices.find_one({"id": "invoice"}, {"_id": 0}) == stored
    asyncio.run(scenario(run, monkeypatch))


def test_the_guard_is_given_a_copy_of_the_invoice_each_time(monkeypatch):
    """The lead's condition: on an allowed answer the guard writes its scope reference and state token onto the
    document it is given, so the read hands it a fresh copy for each control, never the invoice it read."""
    async def run(c, db, actors, holder):
        import routes.financial_reconciliation as reconciliation
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        await _student_invoice(db, "adult", "adult", "1998-06-01")
        copied = []
        real = reconciliation.deepcopy

        def spy(value, *args):
            out = real(value, *args)
            if isinstance(value, dict) and value.get("id") == "invoice":
                copied.append(out)
            return out
        monkeypatch.setattr(reconciliation, "deepcopy", spy)
        holder["actor"] = actors["facility"]
        read = await c.get(READ)
        assert read.status_code == 200, read.text
        assert len(copied) == 3 and len({id(c) for c in copied}) == 3   # one fresh copy per guarded control
        assert GUARD_KEYS <= set(copied[0])   # the guard wrote onto the copy it was given
    asyncio.run(scenario(run, monkeypatch))


def test_a_minors_invoice_without_consent_reads_false_and_no_denial_is_audited(monkeypatch):
    async def run(c, db, actors, holder):
        from routes import billing as billing_routes
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        await _student_invoice(db, "child", "minor_13_to_17", "2012-06-01")
        stored = await db.invoices.find_one({"id": "invoice"}, {"_id": 0})
        holder["actor"] = actors["facility"]
        read = await c.get(READ)
        assert read.status_code == 200, read.text
        body = read.json()
        assert (body["can_record_overpayment"], body["can_propose_transfer"], body["can_refund"]) == (False, False, False)
        assert not _denials(billing_routes.audit.record)   # a read refuses nothing, so records no denial
        assert await db.invoices.find_one({"id": "invoice"}, {"_id": 0}) == stored
        # The route keeps its own guard: recording the overpayment anyway is refused in the guard's words, and audited.
        refused = await c.post("/api/invoices/invoice/overpayment", json=_overpay())
        assert refused.status_code == 403, refused.text
        assert refused.json()["detail"]["message"] == "Guardian or consent setup is required before this action can be completed."
        assert _denials(billing_routes.audit.record)
    asyncio.run(scenario(run, monkeypatch))


def test_only_a_403_from_the_guard_means_false_any_other_failure_leaves_the_field_out(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        await _student_invoice(db, "adult", "adult", "1998-06-01")
        holder["actor"] = actors["facility"]
        for failure in (HTTPException(409, "Busy"), RuntimeError("the consent store did not answer")):
            def broken(**_kwargs):
                raise failure
            monkeypatch.setattr("routes.billing.guardian_minor_workflow_gate", broken)
            read = await c.get(READ)
            assert read.status_code == 200, (failure, read.text)
            assert set(read.json()) == BEFORE, failure   # not an answer: neither field, so the screen shows neither
    asyncio.run(scenario(run, monkeypatch))


def test_the_payers_own_view_carries_neither_field(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        await _student_invoice(db, "adult", "adult", "1998-06-01")
        holder["actor"] = actors["payer"]
        mine = await c.get("/api/billing/my-barn-credit")
        assert mine.status_code == 200, mine.text
        assert not FLAGS & set(mine.json())
    asyncio.run(scenario(run, monkeypatch))


def test_an_invoice_with_no_payer_carries_neither_field(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        await db.invoices.insert_one(invoice(total=100, owner_id=None))
        holder["actor"] = actors["facility"]
        read = await c.get(READ)
        assert read.status_code == 200, read.text
        assert read.json() == {"payer_user_id": None, "balance_cents": 0, "entries": []}
    asyncio.run(scenario(run, monkeypatch))


def test_switched_off_the_read_is_absent(monkeypatch):
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "")
        await _student_invoice(db, "adult", "adult", "1998-06-01")
        holder["actor"] = actors["facility"]
        assert (await c.get(READ)).status_code == 404
    asyncio.run(scenario(run, monkeypatch))


def test_refunds_returns_and_releases_have_their_own_guard_answer(monkeypatch):
    """FF-34-R004 PR 3: refunding credit, deciding a refund approval, recording that a surplus payment came back and
    releasing its hold each add payment_guard(action='invoice.refund') (_credit_refund_authority). The read answers it
    as can_refund, from that action, so a guard that refuses only refunds reads false for refunds alone."""
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        await _student_invoice(db, "adult", "adult", "1998-06-01")
        import routes.billing as billing_routes
        real = billing_routes.guardian_minor_workflow_gate
        seen = []

        def only_refunds_refused(**kwargs):
            seen.append(kwargs.get("action"))
            if kwargs.get("action") == "invoice.refund":
                raise HTTPException(403, {"code": "guardian_minor_workflow_blocked", "message": "refused"})
            return real(**kwargs)
        monkeypatch.setattr(billing_routes, "guardian_minor_workflow_gate", only_refunds_refused)
        holder["actor"] = actors["facility"]
        body = (await c.get(READ)).json()
        assert (body["can_record_overpayment"], body["can_propose_transfer"], body["can_refund"]) == (True, True, False)
        assert sorted(seen) == ["barn_credit.transfer", "invoice.external_payment", "invoice.refund"]
    asyncio.run(scenario(run, monkeypatch))


def test_each_entry_names_the_payment_whose_excess_made_it(monkeypatch):
    """FF-34-R004 PR 3 (the plan's one backend key, 7899255280): a surplus entry carries the journal entry id of the
    payment that created it, so the panel offers "the payment came back" only on payments the server accepts."""
    async def run(c, db, actors, holder):
        monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
        await db.invoices.insert_one(invoice(total=100))
        holder["actor"] = actors["facility"]
        done = await c.post("/api/invoices/invoice/overpayment", json=_overpay())
        assert done.status_code == 200, done.text
        entries = (await c.get(READ)).json()["entries"]
        surplus = next(e for e in entries if e["kind"] == "surplus")
        assert surplus["payment_entry_id"] == done.json()["entry_id"]
        assert done.json()["credit"]["payment_entry_id"] == done.json()["entry_id"]
    asyncio.run(scenario(run, monkeypatch))
