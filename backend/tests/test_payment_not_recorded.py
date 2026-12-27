"""A payment whose record can't be saved says it didn't start (the lead on #1670, 7799748398, 17 Dec 2026).

Each checkout holds its bill before it asks Stripe for a session: barn and trainer invoices through
``core/invoice_financial_commands.claim`` (the hold on ``invoices.financial_command``, then the receipt), provider
invoices through ``core/financial_effect_claims.claim`` (the hold on ``provider_invoices.financial_effect``). When one
of those writes fails, Stripe has not been called and nothing was charged:
- this attempt's own hold, matched by its id, is released, and the payer is told "Your payment didn't start", with 503
  and that sentence as plain text. A receipt that landed is marked ``not_started`` before the hold is released;
- when the release can't be confirmed the hold stays, and the payer is told the bill is on hold while its record is
  checked;
- once Stripe has been called nothing changes: the outcome is unknown, the hold stays, and no words say "not charged".
Only a checkout's claim behaves so. Refunds, voids, credits and adjustments keep today's held-on-failure behaviour.
No switch.

Barn and provider invoices run on real loopback Mongo (PAYER_TEST_MONGO_URL), with a write made to fail by patching
the collection class, as test_invoice_financial_commands.py does. Trainer invoices run the mounted trainer route on a
small in-memory store, as test_trainer_checkout_observation.py does. Stripe is always a fake.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI
from pymongo.errors import AutoReconnect

from core import payment_not_recorded as pnr

NOT_STARTED = ("Your payment didn't start, because we couldn't save a record of it. You haven't been charged. "
               "Wait a minute, refresh your bills and try again. If it happens again, contact whoever sent the bill.")
HELD = "You haven't been charged. This bill is on hold while its record is checked. Contact whoever sent the bill."


def refused(response, *, held):
    assert response.status_code == 503, response.text
    assert response.json()["detail"] == (HELD if held else NOT_STARTED)


# --- write faults ---------------------------------------------------------------------------------------------------

class Faults:
    """Which of a checkout's writes fail, and how: "before" raises without writing, "lost" writes and then raises (the
    write landed, its answer was lost), "late" raises without writing and keeps the write in ``late`` for the test to
    apply afterwards (it reached the server and lands after the release), and "taken" lets another attempt hold the
    bill first."""

    def __init__(self, **faults):
        self.faults, self.seen, self.late = dict(faults), [], []

    def take(self, name):
        how = self.faults.pop(name, None)
        if how:
            self.seen.append(name)
        return how


def _is_hold(update, field, state, kind="checkout"):
    value = (update.get("$set") or {}).get(field)
    return isinstance(value, dict) and value.get("kind") == kind and value.get("state") == state


def _is_release(query, update, field):
    named = f"{field}.id" in query or any(f"{field}.id" in branch for branch in query.get("$or") or [])
    return named and (update.get("$set") or {}).get(field, "unset") is None


def patch_motor(monkeypatch, db, faults, *, hold_collection, hold_field, hold_state, hold_kind="checkout"):
    """Make the named writes fail on the Motor collection class (restored by monkeypatch)."""
    kind = type(db.invoices)
    update_one, insert_one = kind.update_one, kind.insert_one

    async def failing_update(collection, query, update, *args, **kwargs):
        name = collection.name
        if name == hold_collection and _is_hold(update, hold_field, hold_state, hold_kind):
            how = faults.take("hold")
        elif name == hold_collection and _is_release(query, update, hold_field):
            how = faults.take("release")
        elif name == "invoice_financial_commands" and (update.get("$set") or {}).get("state") == "not_started":
            how = faults.take("receipt_mark")
        else:
            how = None
        if how == "taken":
            # Another attempt holds the bill by the time this one's write fails: its hold, not ours, is on the bill.
            other = {**(update.get("$set") or {})[hold_field], "id": "another-attempt"}
            await update_one(collection, {"id": query["id"]}, {"$set": {hold_field: other}})
            raise AutoReconnect("connection closed")
        if how == "late":
            faults.late.append(lambda: update_one(collection, query, update))
            raise AutoReconnect("connection closed")
        if how == "before":
            raise AutoReconnect("connection closed")
        result = await update_one(collection, query, update, *args, **kwargs)
        if how == "lost":
            raise AutoReconnect("connection closed after the write")
        return result

    async def failing_insert(collection, document, *args, **kwargs):
        how = faults.take("receipt") if collection.name == "invoice_financial_commands" else None
        if how == "late":
            faults.late.append(lambda: insert_one(collection, dict(document)))
            raise AutoReconnect("connection closed")
        if how == "before":
            raise AutoReconnect("connection closed")
        result = await insert_one(collection, document, *args, **kwargs)
        if how == "lost":
            raise AutoReconnect("connection closed after the write")
        return result

    monkeypatch.setattr(kind, "update_one", failing_update)
    monkeypatch.setattr(kind, "insert_one", failing_insert)


# --- barn invoices --------------------------------------------------------------------------------------------------

def barn(check, monkeypatch):
    from test_designated_adult_payers import scenario
    from test_invoice_checkout_lookup import _Stripe, _setup

    async def wrapped(c, db, actors, actor):
        fake = _Stripe(lose_reply=False)
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, features="", db=db)
        fake.actors, fake.actor = actors, actor      # for a test that acts as the issuer
        await check(c, db, row, fake)
    asyncio.run(scenario(wrapped, monkeypatch))


async def barn_checkout(c, row):
    body = {"payer_assignment_version": 1, "payment_rail": "card"}
    return await c.post(f"/api/invoices/{row['id']}/checkout", json=body)


NOT_STARTED_CASES = {
    "the hold's write fails": {"hold": "before"},
    "the hold lands but its answer is lost": {"hold": "lost"},
    "the receipt's write fails": {"receipt": "before"},
    "the receipt lands but its answer is lost": {"receipt": "lost"},
}
HELD_CASES = {
    "the release fails": {"receipt": "before", "release": "before"},
    "the release lands but its answer is lost": {"receipt": "before", "release": "lost"},
    "the landed receipt can't be marked": {"receipt": "lost", "receipt_mark": "before"},
    "the landed receipt is marked and then the release fails": {"receipt": "lost", "release": "before"},
}
# A bill left on hold keeps a receipt the checkout lookup and the release step accept: still "processing" beside its
# hold. The mark and the release are one transaction, so a mark never stands without its release.
HELD_RECEIPT = {
    "the release fails": [],
    "the release lands but its answer is lost": [],      # inside the transaction a lost answer aborts it
    "the landed receipt can't be marked": ["processing"],
    "the landed receipt is marked and then the release fails": ["processing"],
}


@pytest.mark.parametrize("case", list(NOT_STARTED_CASES))
def test_a_barn_payment_whose_record_cant_be_saved_didnt_start_and_the_next_attempt_works(monkeypatch, case):
    async def check(c, db, row, fake):
        faults = Faults(**NOT_STARTED_CASES[case])
        patch_motor(monkeypatch, db, faults, hold_collection="invoices", hold_field="financial_command",
                    hold_state="processing")
        refused(await barn_checkout(c, row), held=False)
        assert faults.faults == {}, f"not every fault was reached: {faults.faults}"
        assert fake.created == [], "Stripe was called"
        stored = await db.invoices.find_one({"id": row["id"]}, {"_id": 0})
        assert stored.get("financial_command") is None
        receipts = await db.invoice_financial_commands.find({"invoice_id": row["id"]}).to_list(5)
        # After a receipt's failed write its id holds a not_started marker, so a late copy of it can never land.
        assert [r["state"] for r in receipts] == (["not_started"] if "receipt" in case else [])
        again = await barn_checkout(c, row)
        assert again.status_code == 200, again.text
        assert len(fake.created) == 1 and again.json()["url"]
    barn(check, monkeypatch)


@pytest.mark.parametrize("case", list(HELD_CASES))
def test_a_barn_payment_whose_hold_cant_be_released_stays_held_and_says_so(monkeypatch, case):
    async def check(c, db, row, fake):
        faults = Faults(**HELD_CASES[case])
        patch_motor(monkeypatch, db, faults, hold_collection="invoices", hold_field="financial_command",
                    hold_state="processing")
        refused(await barn_checkout(c, row), held=True)
        assert faults.faults == {}, f"not every fault was reached: {faults.faults}"
        assert fake.created == [], "Stripe was called"
        stored = await db.invoices.find_one({"id": row["id"]}, {"_id": 0})
        assert stored["financial_command"]["kind"] == "checkout"
        receipts = await db.invoice_financial_commands.find({"invoice_id": row["id"]}).to_list(5)
        assert [r["state"] for r in receipts] == HELD_RECEIPT[case]
        again = await barn_checkout(c, row)
        assert again.status_code == 409, again.text   # still on hold, as the words say
        assert fake.created == []
    barn(check, monkeypatch)


@pytest.mark.parametrize("late", ["hold", "receipt"])
def test_a_barn_write_that_lands_after_its_release_matches_nothing(monkeypatch, late):
    """The payer was told the payment didn't start, so this attempt's hold or receipt must never land afterwards: the
    release fences the invoice (its revision moves on) and the receipt's id (a not_started marker takes it)."""
    async def check(c, db, row, fake):
        from pymongo.errors import DuplicateKeyError
        faults = Faults(**{late: "late"})
        patch_motor(monkeypatch, db, faults, hold_collection="invoices", hold_field="financial_command",
                    hold_state="processing")
        refused(await barn_checkout(c, row), held=False)
        [land] = faults.late
        if late == "hold":
            assert (await land()).matched_count == 0
        else:
            with pytest.raises(DuplicateKeyError):
                await land()
            [marker] = await db.invoice_financial_commands.find({"invoice_id": row["id"]}).to_list(5)
            assert marker["state"] == "not_started"
        stored = await db.invoices.find_one({"id": row["id"]}, {"_id": 0})
        assert stored.get("financial_command") is None
        again = await barn_checkout(c, row)
        assert again.status_code == 200, again.text
    barn(check, monkeypatch)


def test_a_barn_release_never_touches_another_attempts_hold(monkeypatch):
    """The release matches this attempt's id alone: a hold another attempt took meanwhile stays, and the next attempt
    is refused by it as any second payment is."""
    async def check(c, db, row, fake):
        faults = Faults(hold="taken")
        patch_motor(monkeypatch, db, faults, hold_collection="invoices", hold_field="financial_command",
                    hold_state="processing")
        refused(await barn_checkout(c, row), held=False)
        stored = await db.invoices.find_one({"id": row["id"]}, {"_id": 0})
        assert stored["financial_command"]["id"] == "another-attempt"
        assert (await barn_checkout(c, row)).status_code == 409
        assert fake.created == []
    barn(check, monkeypatch)


def test_a_barn_payment_whose_stripe_reply_is_lost_keeps_its_hold_and_says_nothing_about_a_charge(monkeypatch):
    async def check(c, db, row, fake):
        import stripe
        fake.lose_reply = True
        with pytest.raises(stripe.APIConnectionError):
            await barn_checkout(c, row)
        assert len(fake.created) == 1
        stored = await db.invoices.find_one({"id": row["id"]}, {"_id": 0})
        assert stored["financial_command"]["state"] == "processing"
        [receipt] = await db.invoice_financial_commands.find({"invoice_id": row["id"]}).to_list(5)
        assert receipt["state"] == "processing"
        assert (await barn_checkout(c, row)).status_code == 409
    barn(check, monkeypatch)


def test_a_barn_credit_whose_receipt_cant_be_saved_stays_held_as_today(monkeypatch):
    """Only a checkout's claim releases itself. Every other money writer keeps today's behaviour: held on failure."""
    async def check(c, db, row, fake):
        faults = Faults(receipt="before")
        patch_motor(monkeypatch, db, faults, hold_collection="invoices", hold_field="financial_command",
                    hold_state="processing", hold_kind="credit")
        with pytest.raises(AutoReconnect):
            await c.post(f"/api/invoices/{row['id']}/credit", json={"amount": 10, "reason": "Approved adjustment"})
        assert faults.seen == ["receipt"]
        stored = await db.invoices.find_one({"id": row["id"]}, {"_id": 0})
        assert stored["financial_command"]["kind"] == "credit"
    barn(check, monkeypatch)


def test_a_barn_refund_whose_receipt_cant_be_saved_stays_held_as_today(monkeypatch):
    """The lead's addition on #1670 (7889889123): a refund's claim, on the same failure, still holds."""
    async def check(c, db, row, fake):
        await db.invoices.update_one({"id": row["id"]}, {"$set": {"status": "paid", "amount_paid": row["total"],
                                                                  "paid_amount": row["total"]}})
        faults = Faults(receipt="before")
        patch_motor(monkeypatch, db, faults, hold_collection="invoices", hold_field="financial_command",
                    hold_state="processing", hold_kind="record_refund")
        fake.actor["value"] = fake.actors["issuer"]
        with pytest.raises(AutoReconnect):
            await c.post(f"/api/invoices/{row['id']}/refund", json={"reason": "Refund for a missed lesson"})
        assert faults.seen == ["receipt"]
        stored = await db.invoices.find_one({"id": row["id"]}, {"_id": 0})
        assert stored["financial_command"]["kind"] == "record_refund"
        assert stored["status"] == "paid" and not stored.get("refunded_amount")
    barn(check, monkeypatch)


# --- provider invoices ----------------------------------------------------------------------------------------------

def provider(check, monkeypatch):
    from test_provider_checkout_lookup import _issue, run

    async def wrapped(c, world):
        world.fake.lose_reply = False
        row = await _issue(c, world)
        await check(c, world, row)
    run(wrapped, monkeypatch, features="")


async def provider_checkout(c, row):
    return await c.post(f"/api/provider-invoices/{row['id']}/checkout", json={"payment_rail": "card"})


PROVIDER_NOT_STARTED = {
    "the hold's write fails": {"hold": "before"},
    "the hold lands but its answer is lost": {"hold": "lost"},
}
PROVIDER_HELD = {
    "the release fails": {"hold": "lost", "release": "before"},
}


@pytest.mark.parametrize("case", list(PROVIDER_NOT_STARTED))
def test_a_provider_payment_whose_record_cant_be_saved_didnt_start_and_the_next_attempt_works(monkeypatch, case):
    async def check(c, world, row):
        faults = Faults(**PROVIDER_NOT_STARTED[case])
        patch_motor(monkeypatch, world.db, faults, hold_collection="provider_invoices", hold_field="financial_effect",
                    hold_state="pending")
        refused(await provider_checkout(c, row), held=False)
        assert faults.faults == {}, f"not every fault was reached: {faults.faults}"
        assert world.fake.created == [], "Stripe was called"
        stored = await world.db.provider_invoices.find_one({"id": row["id"]}, {"_id": 0})
        assert stored.get("financial_effect") is None
        again = await provider_checkout(c, row)
        assert again.status_code == 200, again.text
        assert len(world.fake.created) == 1
    provider(check, monkeypatch)


@pytest.mark.parametrize("case", list(PROVIDER_HELD))
def test_a_provider_payment_whose_hold_cant_be_released_stays_held_and_says_so(monkeypatch, case):
    async def check(c, world, row):
        faults = Faults(**PROVIDER_HELD[case])
        patch_motor(monkeypatch, world.db, faults, hold_collection="provider_invoices", hold_field="financial_effect",
                    hold_state="pending")
        refused(await provider_checkout(c, row), held=True)
        assert faults.faults == {} and world.fake.created == []
        stored = await world.db.provider_invoices.find_one({"id": row["id"]}, {"_id": 0})
        assert stored["financial_effect"]["kind"] == "checkout"
        assert (await provider_checkout(c, row)).status_code == 409
        assert world.fake.created == []
    provider(check, monkeypatch)


def test_a_provider_release_never_touches_another_attempts_hold(monkeypatch):
    async def check(c, world, row):
        faults = Faults(hold="taken")
        patch_motor(monkeypatch, world.db, faults, hold_collection="provider_invoices", hold_field="financial_effect",
                    hold_state="pending")
        refused(await provider_checkout(c, row), held=False)
        stored = await world.db.provider_invoices.find_one({"id": row["id"]}, {"_id": 0})
        assert stored["financial_effect"]["id"] == "another-attempt"
        assert (await provider_checkout(c, row)).status_code == 409
        assert world.fake.created == []
    provider(check, monkeypatch)


def test_a_provider_payment_whose_stripe_reply_is_lost_keeps_its_hold_and_says_nothing_about_a_charge(monkeypatch):
    async def check(c, world, row):
        import stripe
        world.fake.lose_reply = True
        with pytest.raises(stripe.APIConnectionError):
            await provider_checkout(c, row)
        stored = await world.db.provider_invoices.find_one({"id": row["id"]}, {"_id": 0})
        assert stored["financial_effect"]["state"] == "pending"
        assert (await provider_checkout(c, row)).status_code == 409
    provider(check, monkeypatch)


def test_a_provider_void_whose_hold_answer_is_lost_stays_held_as_today(monkeypatch):
    """Only a checkout's claim releases itself: a void's claim, the same write, keeps today's behaviour."""
    async def check(c, world, row):
        faults = Faults(hold="lost")
        patch_motor(monkeypatch, world.db, faults, hold_collection="provider_invoices", hold_field="financial_effect",
                    hold_state="pending", hold_kind="void")
        world.actor["value"] = world.actors["vet"]
        with pytest.raises(AutoReconnect):
            await c.post(f"/api/service-provider/invoices/{row['id']}/void", json={"reason": "Sent in error"})
        assert faults.seen == ["hold"]
        stored = await world.db.provider_invoices.find_one({"id": row["id"]}, {"_id": 0})
        assert stored["financial_effect"]["kind"] == "void"
    provider(check, monkeypatch)


# --- trainer invoices -----------------------------------------------------------------------------------------------

def _get(row, path):
    value = row
    for part in path.split("."):
        if not isinstance(value, dict) or part not in value:
            return False, None
        value = value[part]
    return True, value


def _matches(row, query):
    for key, want in query.items():
        if key == "$or":
            if not any(_matches(row, sub) for sub in want):
                return False
            continue
        present, value = _get(row, key)
        if isinstance(want, dict) and "$exists" in want:
            if present != want["$exists"]:
                return False
        elif isinstance(want, dict) and "$in" in want:
            if value not in want["$in"]:
                return False
        elif not present and want is None:
            continue
        elif value != want:
            return False
    return True


class _Cursor:
    def __init__(self, rows):
        self.rows = deepcopy(rows)

    async def to_list(self, length=None):
        return self.rows


class _Collection:
    def __init__(self, store, name):
        self.store, self.name = store, name

    @property
    def rows(self):
        return self.store.rows.setdefault(self.name, [])

    async def find_one(self, query, projection=None, **kwargs):
        return deepcopy(next((r for r in self.rows if _matches(r, query)), None))

    def find(self, query, projection=None, **kwargs):
        return _Cursor([r for r in self.rows if _matches(r, query)])

    def _fault(self, name):
        how = self.store.faults.take(name)
        if how == "before":
            raise AutoReconnect("connection closed")
        return how

    async def update_one(self, query, update, **kwargs):
        sets = update.get("$set") or {}
        if self.name == "invoices" and _is_hold(update, "financial_command", "processing"):
            how = self._fault("hold")
        elif self.name == "invoices" and _is_release(query, update, "financial_command"):
            how = self._fault("release")
        elif self.name == "invoice_financial_commands" and sets.get("state") == "not_started":
            how = self._fault("receipt_mark")
        else:
            how = None
        row = next((r for r in self.rows if _matches(r, query)), None)
        matched = row is not None
        if row is None and kwargs.get("upsert"):
            row = {k: v for k, v in query.items() if not k.startswith("$") and not isinstance(v, dict)}
            row.update(deepcopy(update.get("$setOnInsert") or {}))
            self.rows.append(row)
        if row is not None:
            row.update(deepcopy(sets))
            for key, step in (update.get("$inc") or {}).items():
                row[key] = (row.get(key) or 0) + step
        self.store.writes.append((self.name, deepcopy(query), deepcopy(update)))
        if how == "lost":
            raise AutoReconnect("connection closed after the write")
        return SimpleNamespace(matched_count=1 if matched else 0, acknowledged=True)

    async def insert_one(self, document, **kwargs):
        how = self._fault("receipt") if self.name == "invoice_financial_commands" else None
        if any(r.get("_id") == document.get("_id") for r in self.rows if "_id" in document):
            from pymongo.errors import DuplicateKeyError
            raise DuplicateKeyError("duplicate _id")
        self.rows.append(deepcopy(document))
        if how == "lost":
            raise AutoReconnect("connection closed after the write")
        return SimpleNamespace(inserted_id=document.get("_id"), acknowledged=True)


class _Session:
    """A transaction on the store: the rows as they were are put back when the callback raises."""

    def __init__(self, store):
        self.store = store

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def with_transaction(self, apply, **kwargs):
        before = deepcopy(self.store.rows)
        try:
            return await apply(self)
        except BaseException:
            self.store.rows.clear()
            self.store.rows.update(before)
            raise


class _Client:
    def __init__(self, store):
        self.store = store

    async def start_session(self):
        return _Session(self.store)


class _Store:
    def __init__(self, rows, faults):
        self.rows, self.faults, self.writes = rows, faults, []
        self.client = _Client(self)

    def __getitem__(self, name):
        return _Collection(self, name)

    def __getattr__(self, name):
        if name.startswith("__") or name == "client":
            raise AttributeError(name)
        return self[name]


def trainer(faults, monkeypatch, *, stripe_create=None):
    """The mounted trainer route on an in-memory store: its real claim, program lock and projection."""
    from core import trainer_invoice_payments as payments
    from routes.trainer_invoice_operations import build_router
    from test_trainer_checkout_observation import URL, fixture
    from core import trainer_billing_authority as tba
    store, actor = fixture()
    store.rows["invoices"][0]["financial_command"] = None
    store.rows[tba.PROGRAMS][0]["version"] = 1          # the program lock compares it
    db = _Store(store.rows, faults)
    create = stripe_create or Mock(return_value={"id": "cs_trainer", "url": "https://checkout.example.invalid"})
    client = Mock(return_value=SimpleNamespace(v1=SimpleNamespace(checkout=SimpleNamespace(
        sessions=SimpleNamespace(create=create)))))
    monkeypatch.setattr(payments, "stripe_live_session_enabled", lambda _: True)
    monkeypatch.setattr(payments, "stripe_client", client)

    async def go():
        async def current():
            return deepcopy(actor)
        app = FastAPI()
        app.include_router(build_router(db=db, get_current_user=current, payment_guard=AsyncMock()), prefix="/api")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
            try:
                first = await http.post(URL + "/checkout", json={"payment_rail": "card"})
            except Exception as error:      # an exception the route lets out, as the test client raises it
                return error, None
            again = await http.post(URL + "/checkout", json={"payment_rail": "card"})
        return first, again
    first, again = asyncio.run(go())
    return SimpleNamespace(first=first, again=again, db=db, create=create)


@pytest.mark.parametrize("case", list(NOT_STARTED_CASES))
def test_a_trainer_payment_whose_record_cant_be_saved_didnt_start_and_the_next_attempt_works(monkeypatch, case):
    faults = Faults(**NOT_STARTED_CASES[case])
    run = trainer(faults, monkeypatch)
    refused(run.first, held=False)
    assert faults.faults == {}, f"not every fault was reached: {faults.faults}"
    assert run.again.status_code == 200, run.again.text
    assert run.create.call_count == 1      # only the next attempt asked Stripe for a session
    states = [r["state"] for r in run.db.rows.get("invoice_financial_commands", [])]
    assert states == (["not_started", "provider_pending"] if "receipt" in case else ["provider_pending"])
    # The program lock was released after the refusal (the next attempt took it), and after the next attempt too.
    from core import trainer_billing_authority as tba
    [program] = run.db.rows[tba.PROGRAMS]
    assert not program.get("authority_command")
    takes = [w for w in run.db.writes if w[0] == tba.PROGRAMS and (w[2].get("$set") or {}).get("authority_command")]
    assert len(takes) == 2


@pytest.mark.parametrize("case", list(HELD_CASES))
def test_a_trainer_payment_whose_hold_cant_be_released_stays_held_and_says_so(monkeypatch, case):
    from core import trainer_billing_authority as tba
    faults = Faults(**HELD_CASES[case])
    run = trainer(faults, monkeypatch)
    refused(run.first, held=True)
    assert faults.faults == {}, f"not every fault was reached: {faults.faults}"
    # Stripe was never called, so the refusal releases the program lock as any domain refusal does
    # (core/trainer_program_commands.authority_lock); the invoice's own hold is what stays.
    [program] = run.db.rows[tba.PROGRAMS]
    assert not program.get("authority_command")
    assert run.again.status_code == 409, run.again.text
    assert run.create.call_count == 0
    receipts = [r["state"] for r in run.db.rows.get("invoice_financial_commands", [])]
    assert receipts == HELD_RECEIPT[case]


def test_a_trainer_payment_whose_stripe_reply_is_lost_keeps_its_hold_and_says_nothing_about_a_charge(monkeypatch):
    from core import trainer_billing_authority as tba
    lost = Mock(side_effect=RuntimeError("Lost provider response"))
    run = trainer(Faults(), monkeypatch, stripe_create=lost)
    assert isinstance(run.first, RuntimeError) and "Lost provider" in str(run.first)
    assert lost.call_count == 1
    [invoice] = run.db.rows["invoices"]
    assert invoice["financial_command"]["state"] == "processing"
    assert [r["state"] for r in run.db.rows["invoice_financial_commands"]] == ["processing"]
    [program] = run.db.rows[tba.PROGRAMS]
    assert program["authority_command"]        # an unknown outcome keeps the program lock, as before


# --- the words ------------------------------------------------------------------------------------------------------

def test_the_words_are_the_leads_and_the_detail_is_the_sentence_itself():
    """A bill card that prints the detail as it comes can't draw an object: its page goes blank."""
    assert pnr.NOT_STARTED == NOT_STARTED and pnr.HELD == HELD
    for held, words in ((False, NOT_STARTED), (True, HELD)):
        refusal = pnr.refusal(held=held)
        assert type(refusal.detail) is str and refusal.detail == words
        assert refusal.held is held
    assert pnr.refusal(held=False).status_code == pnr.refusal(held=True).status_code == 503
    assert "charged" not in pnr.HELD.replace("You haven't been charged", "")
