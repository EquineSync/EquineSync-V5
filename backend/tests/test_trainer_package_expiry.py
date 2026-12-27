"""FF-14-R006, Finance's half: expired lesson credits leave the balance once (31 Oct 2026).

Founder, 31 Oct 05:29Z: at expiry the credits are forfeit (default) or refunded,
as account credit or cash; a refund waits for the trainer to confirm it. Real
Mongo, private database per test; no Stripe calls anywhere.
"""
import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import motor.motor_asyncio
import pytest

from core import billing_projection
from core import trainer_billing_packages as tbp
from core import trainer_package_expiry as X

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
EXPIRED = (NOW - timedelta(days=1)).isoformat()
FUTURE = (NOW + timedelta(days=1)).isoformat()


def _purchase(pid="tpp_1", *, remaining=3, at_expiry="forfeit", refund_form=None, expires_at=EXPIRED, **extra):
    row = {"id": pid, "trainer_user_id": "u_trainer", "purchased_by_user_id": "u_owner", "package_name": "Ten lessons",
           "status": "active", "lesson_credits_total": 4, "lesson_credits_remaining": remaining, "refunded_credits": 0,
           "amount_cents": 1200, "platform_service_fee_cents": 200, "trainer_proceeds_cents": 1000,
           "credit_expiry": {"expires": True, "expires_after_days": 30, "at_expiry": at_expiry,
                             "refund_form": refund_form, "terms_version": 1},
           "credit_expires_at": expires_at, "financial_effect": None}
    row.update(extra)
    return row


@pytest.fixture(autouse=True)
def _expiry_on(monkeypatch):
    """Credit expiry acts only while TRAINING_FEATURES names packages and credit_expiry (16 Nov 2026)."""
    monkeypatch.setenv("TRAINING_FEATURES", "packages,credit_expiry")


def _scenario(callback):
    async def run():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = client[f"{os.environ.get('DB_NAME', 'equinesync_test')}_expiry_{uuid.uuid4().hex[:8]}"]
        try:
            await callback(db)
        finally:
            await client.drop_database(db.name)
            client.close()
    asyncio.run(run())


async def _row(db, pid="tpp_1"):
    return await db.trainer_package_purchases.find_one({"id": pid}, {"_id": 0})


def test_forfeit_moves_every_remaining_credit_out_once(_require_mongo):
    async def check(db):
        await db.trainer_package_purchases.insert_one(_purchase())
        first = await X.apply_expiry(db, "tpp_1", now=NOW)
        assert first["outcome"] == X.FORFEITED and first["credits"] == 3 and first["entry_id"]
        row = await _row(db)
        assert (row["lesson_credits_remaining"], row["forfeited_credits"]) == (0, 3)
        assert row["status"] == "depleted" and row["depleted_at"] == NOW.isoformat()
        assert row["expiry_applied_key"] == f"1:{EXPIRED}" and row["expiry_outcome"] == X.FORFEITED
        assert [e["credits"] for e in row["credit_forfeits"]] == [3] and row["credit_forfeits"][0]["actor"] == "expiry"
        again = await X.apply_expiry(db, "tpp_1", now=NOW + timedelta(days=3))
        assert again == {**first, "outcome": X.ALREADY_APPLIED}
        assert (await _row(db))["forfeited_credits"] == 3
        # A forfeited credit can never be refunded, and the package stays readable.
        with pytest.raises(ValueError):
            tbp.refund_plan(row, 1)
        assert billing_projection.project_package_purchase(row)["available_credits"] == 0
    _scenario(check)


def test_concurrent_sweeps_move_the_credits_exactly_once(_require_mongo):
    async def check(db):
        await db.trainer_package_purchases.insert_one(_purchase())
        results = await asyncio.gather(*[X.apply_expiry(db, "tpp_1", now=NOW) for _ in range(5)])
        assert [r["outcome"] for r in results].count(X.FORFEITED) == 1
        assert {r["outcome"] for r in results} <= {X.FORFEITED, X.ALREADY_APPLIED, X.CONFLICT}
        row = await _row(db)
        assert (row["lesson_credits_remaining"], row["forfeited_credits"], len(row["credit_forfeits"])) == (0, 3, 1)
    _scenario(check)


def test_a_refund_at_expiry_holds_the_credits_and_tells_the_trainer_without_paying(_require_mongo):
    async def check(db):
        await db.trainer_package_purchases.insert_many([
            _purchase("tpp_cash", remaining=2, at_expiry="refund", refund_form="cash"),
            _purchase("tpp_credit", remaining=1, at_expiry="refund", refund_form="account_credit")])
        cash = await X.apply_expiry(db, "tpp_cash", now=NOW)
        credit = await X.apply_expiry(db, "tpp_credit", now=NOW)
        assert (cash["outcome"], cash["credits"], credit["outcome"], credit["credits"]) == (X.REFUND_DUE, 2, X.REFUND_DUE, 1)
        row = await _row(db, "tpp_cash")
        assert (row["lesson_credits_remaining"], row["refund_due_credits"], row["status"]) == (0, 2, "depleted")
        assert row["refund_due"][0]["state"] == "due" and row["refund_due"][0]["refund_form"] == "cash"
        assert (await _row(db, "tpp_credit"))["refund_due"][0]["refund_form"] == "account_credit"
        notes = await db.notifications.find({"event_type": "trainer_package.expiry_refund_due"}, {"_id": 0}).to_list(10)
        assert sorted((n["user_id"], n["event_id"]) for n in notes) == sorted(
            [("u_trainer", cash["entry_id"]), ("u_trainer", credit["entry_id"])])
        assert "refunded_amount_cents" not in row and not row.get("refunds")  # nothing paid
        with pytest.raises(ValueError):
            tbp.refund_plan(row, 1)  # held credits are not in the ordinary refund balance
    _scenario(check)


def test_not_due_writes_nothing(_require_mongo):
    async def check(db):
        await db.trainer_package_purchases.insert_many([
            _purchase("tpp_future", expires_at=FUTURE),
            _purchase("tpp_never", credit_expiry=None, credit_expires_at=None),
            _purchase("tpp_refunded", status="refunded")])
        for pid in ("tpp_future", "tpp_never", "tpp_refunded", "tpp_missing"):
            assert (await X.apply_expiry(db, pid, now=NOW))["outcome"] == X.NOT_DUE
        for pid in ("tpp_future", "tpp_never", "tpp_refunded"):
            row = await _row(db, pid)
            assert "expiry_applied_key" not in row and row["lesson_credits_remaining"] == 3
    _scenario(check)


def test_nothing_left_and_unreadable_are_recorded_once_so_the_sweep_stops(_require_mongo):
    async def check(db):
        await db.trainer_package_purchases.insert_many([
            _purchase("tpp_empty", remaining=0, status="depleted"),
            # Expiring terms that activation could not read.
            _purchase("tpp_bad", credit_expiry_unreadable=True, credit_expires_at=None),
            _purchase("tpp_bad_form", at_expiry="refund", refund_form="gift_card")])
        assert (await X.apply_expiry(db, "tpp_empty", now=NOW))["outcome"] == X.NOTHING_LEFT
        assert (await _row(db, "tpp_empty"))["expiry_outcome"] == X.NOTHING_LEFT
        for pid, reason in (("tpp_bad", "terms_unreadable_at_activation"), ("tpp_bad_form", "refund_form_unknown")):
            assert (await X.apply_expiry(db, pid, now=NOW))["outcome"] == X.UNREADABLE
            row = await _row(db, pid)
            assert row["expiry_outcome"] == X.UNREADABLE and row["expiry_unreadable_reason"] == reason
            assert row["lesson_credits_remaining"] == 3  # nothing moved
            assert (await X.apply_expiry(db, pid, now=NOW))["outcome"] == X.ALREADY_APPLIED
        reviews = await db[X.REVIEWS].find({}, {"_id": 0}).to_list(10)
        assert sorted(r["purchase_id"] for r in reviews) == ["tpp_bad", "tpp_bad_form"]
    _scenario(check)


def test_a_held_refund_or_a_racing_lesson_is_a_conflict_that_moves_nothing(_require_mongo):
    async def check(db):
        await db.trainer_package_purchases.insert_many([
            _purchase("tpp_held", financial_effect={"id": "fx1", "kind": "refund", "state": "pending"}),
            _purchase("tpp_race")])
        assert (await X.apply_expiry(db, "tpp_held", now=NOW))["outcome"] == X.CONFLICT
        held = await _row(db, "tpp_held")
        assert held["lesson_credits_remaining"] == 3 and "expiry_applied_key" not in held
        # A lesson allocation lands between the sweep's read and its write.
        stale = await _row(db, "tpp_race")
        await db.trainer_package_purchases.update_one({"id": "tpp_race"}, {"$set": {"lesson_credits_remaining": 2}})
        assert (await X.forfeit(db, stale, key=X.expiry_key(stale), now=NOW))["outcome"] == X.CONFLICT
        assert (await _row(db, "tpp_race"))["lesson_credits_remaining"] == 2
        # The next sweep reads the new balance and forfeits exactly that.
        assert (await X.apply_expiry(db, "tpp_race", now=NOW))["credits"] == 2
    _scenario(check)


def test_expired_credits_never_count_as_consumed_or_balance_errors():
    unused = _purchase(remaining=4)
    assert tbp.refund_plan(unused, 4)["full_unused_package"] is True  # unchanged without expiry
    after = _purchase(remaining=0, forfeited_credits=2, refunded_credits=0)  # two used, two forfeited
    assert billing_projection.project_package_purchase(after)["hold"] is None
    broken = _purchase(remaining=1, forfeited_credits=2, refund_due_credits=2)  # 1 + 2 + 2 > 4
    assert billing_projection.project_package_purchase(broken)["hold"] == "Lesson credit balances need reconciliation."


def _applied(**kw):
    row = _purchase(**kw)
    row["expiry_applied_key"] = X.expiry_key(row)
    return row


def test_a_credit_returned_after_expiry_follows_the_terms():
    """Undoing a lesson after expiry was applied (routes/operations.py reopen)."""
    at = NOW.isoformat()
    assert X.returned_credit(_purchase(), lesson_id="l1", at=at) is None  # expiry not applied: back to the balance
    forfeited = X.returned_credit(_applied(expiry_outcome=X.FORFEITED), lesson_id="l1", at=at)
    assert forfeited["$inc"] == {"forfeited_credits": 1} and forfeited["$push"]["credit_forfeits"]["lesson_id"] == "l1"
    due = X.returned_credit(_applied(at_expiry="refund", refund_form="cash", expiry_outcome=X.REFUND_DUE), lesson_id="l2", at=at)
    assert due["$inc"] == {"refund_due_credits": 1}
    assert (due["$push"]["refund_due"]["state"], due["$push"]["refund_due"]["refund_form"]) == ("due", "cash")
    # Every credit was used before expiry: a lesson undone afterwards still returns an expired credit.
    late = X.returned_credit(_applied(remaining=0, expiry_outcome=X.NOTHING_LEFT), lesson_id="l3", at=at)
    assert late["$inc"] == {"forfeited_credits": 1}
    # Each entry says why the credit came back: a lesson reopened, unless the caller says otherwise.
    assert (forfeited["$push"]["credit_forfeits"]["actor"], due["$push"]["refund_due"]["reason"]) == ("lesson_reopened",) * 2
    returned = {"at_expiry": "refund", "refund_form": "cash", "expiry_outcome": X.REFUND_DUE}
    assert X.returned_credit(_applied(**returned), lesson_id="l2", at=at, reason="late_cancel_returned")[
        "$push"]["refund_due"]["reason"] == "late_cancel_returned"
    assert X.returned_credit(_applied(expiry_outcome=X.FORFEITED), lesson_id="l1", at=at, reason="late_cancel_returned")[
        "$push"]["credit_forfeits"]["actor"] == "late_cancel_returned"
    assert X.returned_credit(_applied(expiry_outcome=X.UNREADABLE), lesson_id="l4", at=at) is None
    # Tied to this expiry: an outcome recorded under another key is not this expiry.
    stale = _purchase(expiry_outcome=X.FORFEITED, expiry_applied_key="1:2026-01-01T00:00:00+00:00")
    assert X.returned_credit(stale, lesson_id="l5", at=at) is None


def test_a_returned_refund_due_credit_owes_a_notice_and_reopens_a_settled_purchase():
    """FU-FIN-02 (Training, 1 Nov): the notice is keyed on the new entry unless one is still owed
    (its single slot is never overwritten); a settled purchase goes back to "depleted"."""
    at = NOW.isoformat()
    applied = _applied(at_expiry="refund", refund_form="cash", expiry_outcome=X.REFUND_DUE, remaining=0)
    due = X.returned_credit({**applied, "status": "depleted"}, lesson_id="l1", at=at)
    entry_id = due["$push"]["refund_due"]["id"]
    assert due["$set"] == {"expiry_notice_pending": True, "expiry_notice_entry_id": entry_id}
    settled = X.returned_credit({**applied, "status": "refunded"}, lesson_id="l2", at=at)
    assert settled["$set"]["status"] == "depleted" and settled["$set"]["refund_due_reopened_at"] == at
    held = {**applied, "status": "depleted", "expiry_notice_pending": True, "expiry_notice_entry_id": "earlier",
            "refund_due": [{"id": "earlier", "credits": 2, "state": "due", "refund_form": "cash"}]}
    owed = X.returned_credit(held, lesson_id="l3", at=at)
    assert "$set" not in owed  # the owed notice for a held entry keeps its slot
    missing = X.returned_credit({**held, "refund_due": []}, lesson_id="l3", at=at)
    assert "$set" not in missing  # an owed notice whose entry is missing needs a person
    moot = X.returned_credit({**held, "status": "refunded", "refund_due": [{**held["refund_due"][0], "state": "refunded"}]},
                             lesson_id="l3", at=at)
    new_id = moot["$push"]["refund_due"]["id"]
    assert moot["$set"]["expiry_notice_entry_id"] == new_id and moot["$set"]["status"] == "depleted"
    # A forfeit package records a forfeit, owes no notice and never reopens.
    forfeit = X.returned_credit({**_applied(expiry_outcome=X.FORFEITED), "status": "refunded"}, lesson_id="l4", at=at)
    assert set(forfeit) == {"$inc", "$push"} and forfeit["$inc"] == {"forfeited_credits": 1}


def test_credits_beside_expired_ones_never_refund_the_fee():
    """Review finding: with expired credits out of `consumed`, remaining credits next
    to forfeited ones must not read as a full unused package (Option C keeps the fee)."""
    plan = tbp.refund_plan(_purchase(remaining=2, forfeited_credits=2), 2)
    assert plan["full_unused_package"] is False
    assert (plan["refund_cents"], plan["fee_refunded_cents"], plan["fee_retained_cents"]) == (500, 0, 200)
    plan = tbp.refund_plan(_purchase(remaining=2, refund_due_credits=2), 2)
    assert plan["full_unused_package"] is False and plan["fee_refunded_cents"] == 0


class _NoticeWriteFails:
    """The real database, except the first notice write, which is lost (Training review)."""
    def __init__(self, db):
        self._db, self.failed = db, False

    def __getattr__(self, name):
        coll = getattr(self._db, name)
        if name != "notifications":
            return coll
        outer = self

        class _Coll:
            def __getattr__(self, attr): return getattr(coll, attr)

            async def update_one(self, *a, **k):
                if not outer.failed:
                    outer.failed = True
                    raise ConnectionError("lost write")
                return await coll.update_one(*a, **k)
        return _Coll()

    def __getitem__(self, name): return getattr(self, name)


def test_a_lost_refund_due_notice_is_resent_once_by_the_next_call(_require_mongo):
    async def check(db):
        await db.trainer_package_purchases.insert_many([
            _purchase("tpp_cash", remaining=2, at_expiry="refund", refund_form="cash"),
            _purchase("tpp_nobody", remaining=1, at_expiry="refund", refund_form="cash", trainer_user_id=None)])
        flaky = _NoticeWriteFails(db)
        first = await X.apply_expiry(flaky, "tpp_cash", now=NOW)
        assert first["outcome"] == X.REFUND_DUE  # the refund due is recorded even though the notice was lost
        assert first["notice_pending"] is True  # the sweep counts this as a failure
        row = await _row(db, "tpp_cash")
        assert row["expiry_notice_pending"] is True and row["refund_due_credits"] == 2
        assert await db.notifications.count_documents({}) == 0
        # The next call (Training's sweep selects expiry_notice_pending) resends it, once.
        for _ in range(3):
            again = await X.apply_expiry(flaky, "tpp_cash", now=NOW)
            assert again["outcome"] == X.ALREADY_APPLIED and again["entry_id"] == first["entry_id"]
            assert again["notice_pending"] is False
        notes = await db.notifications.find({}, {"_id": 0}).to_list(10)
        assert [(n["user_id"], n["event_id"]) for n in notes] == [("u_trainer", first["entry_id"])]
        row = await _row(db, "tpp_cash")
        assert row["expiry_notice_pending"] is False and row["expiry_notice_sent_at"]
        assert row["refund_due_credits"] == 2 and len(row["refund_due"]) == 1  # nothing moved twice
        # No trainer to tell: never left pending.
        assert (await X.apply_expiry(db, "tpp_nobody", now=NOW))["outcome"] == X.REFUND_DUE
        assert (await _row(db, "tpp_nobody"))["expiry_notice_pending"] is False
    _scenario(check)


def test_racing_resends_and_a_moved_on_purchase_still_give_exactly_one_notice(_require_mongo):
    """Review: the notice is keyed on _id, so concurrent resends insert one; and a
    pending notice is resent even after the purchase's status has moved on."""
    async def check(db):
        await db.trainer_package_purchases.insert_one(
            _purchase("tpp_race", remaining=2, at_expiry="refund", refund_form="cash"))
        flaky = _NoticeWriteFails(db)
        assert (await X.apply_expiry(flaky, "tpp_race", now=NOW))["outcome"] == X.REFUND_DUE
        await db.trainer_package_purchases.update_one({"id": "tpp_race"}, {"$set": {"status": "refunded"}})
        results = await asyncio.gather(*[X.apply_expiry(db, "tpp_race", now=NOW) for _ in range(6)])
        assert {r["outcome"] for r in results} == {X.ALREADY_APPLIED}
        assert await db.notifications.count_documents({"event_type": "trainer_package.expiry_refund_due"}) == 1
        assert (await _row(db, "tpp_race"))["expiry_notice_pending"] is False
    _scenario(check)


class _NoticeWritesAlwaysFail(_NoticeWriteFails):
    def __getattr__(self, name):
        self.failed = False  # every notice write is lost
        return super().__getattr__(name)


def test_notice_pending_reports_what_is_still_owed(_require_mongo):
    async def check(db):
        await db.trainer_package_purchases.insert_many([
            _purchase("tpp_due", remaining=1, at_expiry="refund", refund_form="cash"),
            _purchase("tpp_forfeit"),
            _purchase("tpp_nobody", remaining=1, at_expiry="refund", refund_form="cash", trainer_user_id=None)])
        broken = _NoticeWritesAlwaysFail(db)
        assert (await X.apply_expiry(broken, "tpp_due", now=NOW))["notice_pending"] is True
        assert (await X.apply_expiry(broken, "tpp_due", now=NOW))["notice_pending"] is True  # still owed
        assert (await X.apply_expiry(db, "tpp_due", now=NOW))["notice_pending"] is False    # written at last
        for pid in ("tpp_forfeit", "tpp_nobody"):
            first = await X.apply_expiry(db, pid, now=NOW)
            assert first["notice_pending"] is False
            assert (await X.apply_expiry(db, pid, now=NOW))["notice_pending"] is False
    _scenario(check)


def test_a_notice_owed_survives_a_terms_reset_or_a_moved_expiry(_require_mongo):
    """Training's #809 review: a terms change unsets expiry_applied_key; a notice lost before
    it must still be resent, whatever the purchase's key, status or expiry says now."""
    async def check(db):
        await db.trainer_package_purchases.insert_many([
            _purchase("tpp_reset", remaining=2, at_expiry="refund", refund_form="cash"),
            _purchase("tpp_moved", remaining=1, at_expiry="refund", refund_form="account_credit")])
        flaky = _NoticeWriteFails(db)
        assert (await X.apply_expiry(flaky, "tpp_reset", now=NOW))["notice_pending"] is True
        flaky.failed = False
        assert (await X.apply_expiry(flaky, "tpp_moved", now=NOW))["notice_pending"] is True
        # Repair writers unset the key (never the pending flag); the purchases have moved on.
        await db.trainer_package_purchases.update_one(
            {"id": "tpp_reset"}, {"$unset": {"expiry_applied_key": ""}, "$set": {"status": "refunded"}})
        await db.trainer_package_purchases.update_one(
            {"id": "tpp_moved"}, {"$unset": {"expiry_applied_key": ""}, "$set": {"credit_expires_at": FUTURE}})
        for pid in ("tpp_reset", "tpp_moved"):
            result = await X.apply_expiry(db, pid, now=NOW)
            assert (result["outcome"], result["notice_pending"]) == (X.NOT_DUE, False)
            row = await _row(db, pid)
            assert row["expiry_notice_pending"] is False and row["expiry_notice_entry_id"]
        notes = await db.notifications.find({}, {"_id": 0, "event_id": 1}).to_list(10)
        assert len(notes) == 2  # one each, never duplicated
        assert (await _row(db, "tpp_reset"))["refund_due_credits"] == 2  # nothing moved again
    _scenario(check)


class _NoticeWritesFailN(_NoticeWriteFails):
    """Every notice write fails while `failing` is true."""
    def __init__(self, db):
        super().__init__(db)
        self.failing = True

    def __getattr__(self, name):
        self.failed = not self.failing
        return super().__getattr__(name)


def test_an_owed_notice_is_never_overwritten_by_a_later_expiry(_require_mongo):
    """Review: one pending slot. While notice A is still owed, a re-expiry (terms reset) must
    not record a new outcome over it; and Training's case — re-expiry under forfeit terms —
    resends A first, then forfeits once."""
    async def check(db):
        await db.trainer_package_purchases.insert_one(
            _purchase("tpp_a", remaining=2, at_expiry="refund", refund_form="cash"))
        broken = _NoticeWritesFailN(db)
        first = await X.apply_expiry(broken, "tpp_a", now=NOW)
        assert first["outcome"] == X.REFUND_DUE and first["notice_pending"] is True
        # Terms reset to forfeit with a fresh expiry; a credit is back (an undo before the reset).
        await db.trainer_package_purchases.update_one({"id": "tpp_a"}, {
            "$unset": {"expiry_applied_key": ""},
            "$set": {"lesson_credits_remaining": 1, "status": "active", "credit_expires_at": EXPIRED,
                     "credit_expiry": {"expires": True, "expires_after_days": 60, "at_expiry": "forfeit",
                                       "refund_form": None, "terms_version": 2}}})
        blocked = await X.apply_expiry(broken, "tpp_a", now=NOW)  # A still can't be written
        assert (blocked["outcome"], blocked["notice_pending"]) == (X.CONFLICT, True)
        row = await _row(db, "tpp_a")
        assert row["lesson_credits_remaining"] == 1 and row["expiry_notice_entry_id"] == first["entry_id"]
        broken.failing = False
        done = await X.apply_expiry(broken, "tpp_a", now=NOW)
        assert (done["outcome"], done["credits"], done["notice_pending"]) == (X.FORFEITED, 1, False)
        row = await _row(db, "tpp_a")
        assert (row["forfeited_credits"], row["refund_due_credits"], row["expiry_notice_pending"]) == (1, 2, False)
        notes = await db.notifications.find({}, {"_id": 0, "event_id": 1}).to_list(10)
        assert [n["event_id"] for n in notes] == [first["entry_id"]]  # A, once
    _scenario(check)


def test_a_pending_flag_clears_when_there_is_no_trainer_to_tell(_require_mongo):
    async def check(db):
        await db.trainer_package_purchases.insert_one(
            _purchase("tpp_gone", remaining=1, at_expiry="refund", refund_form="cash"))
        assert (await X.apply_expiry(_NoticeWriteFails(db), "tpp_gone", now=NOW))["notice_pending"] is True
        await db.trainer_package_purchases.update_one({"id": "tpp_gone"}, {"$set": {"trainer_user_id": None}})
        result = await X.apply_expiry(db, "tpp_gone", now=NOW)
        assert result["notice_pending"] is False and (await _row(db, "tpp_gone"))["expiry_notice_pending"] is False
    _scenario(check)
