"""FF-14-R006, Training's trigger: the at-expiry sweep hands expired purchases to apply_expiry.

Real Mongo, a private database per test (Finance's harness); nothing pays anyone.
"""
from __future__ import annotations

from datetime import timedelta, timezone

import pytest

from core import package_expiry_sweep as S
from core import trainer_package_expiry as X
from test_trainer_package_expiry import FUTURE, NOW, _purchase, _row, _scenario


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "packages,credit_expiry")  # expiry has its own switch (16 Nov 2026)


def test_without_the_switch_nothing_is_touched(_require_mongo, monkeypatch):
    monkeypatch.delenv("TRAINING_FEATURES", raising=False)
    async def run(db):
        await db.trainer_package_purchases.insert_one(_purchase())
        assert await S.sweep(db, now=NOW) == {}
        assert (await _row(db))["lesson_credits_remaining"] == 3
    _scenario(run)


def test_expired_purchases_are_applied_once_and_nothing_else_is_selected(_require_mongo, on):
    async def run(db):
        await db.trainer_package_purchases.insert_many([
            _purchase("tpp_forfeit"),
            _purchase("tpp_cash", at_expiry="refund", refund_form="cash"),
            _purchase("tpp_future", expires_at=FUTURE),                             # not expired yet
            {**_purchase("tpp_never"), "credit_expiry": None, "credit_expires_at": None},  # never expires
            _purchase("tpp_pending", status="pending"),                            # credits not issued
            _purchase("tpp_refunded", status="refunded"),
        ])
        assert await S.sweep(db, now=NOW) == {X.FORFEITED: 1, X.REFUND_DUE: 1}
        assert (await _row(db, "tpp_forfeit"))["forfeited_credits"] == 3
        assert (await _row(db, "tpp_cash"))["refund_due_credits"] == 3
        for untouched in ("tpp_future", "tpp_never", "tpp_pending", "tpp_refunded"):
            row = await _row(db, untouched)
            assert row["lesson_credits_remaining"] == 3 and "expiry_applied_key" not in row, untouched
        assert await S.sweep(db, now=NOW + timedelta(hours=1)) == {}  # finished purchases are not selected again
        assert await S.sweep(db, now=NOW + timedelta(days=2)) == {X.FORFEITED: 1}  # tpp_future, once it has expired
    _scenario(run)


def test_unreadable_terms_are_recorded_for_review_once(_require_mongo, on):
    async def run(db):
        await db.trainer_package_purchases.insert_one(
            {**_purchase("tpp_broken"), "credit_expires_at": None, "credit_expiry_unreadable": True})
        assert await S.sweep(db, now=NOW) == {X.UNREADABLE: 1}
        assert (await _row(db, "tpp_broken"))["lesson_credits_remaining"] == 3  # nothing moved
        assert await S.sweep(db, now=NOW) == {}
    _scenario(run)


def test_a_conflict_is_retried_and_one_failure_does_not_stop_the_others(_require_mongo, on, monkeypatch):
    real = X.apply_expiry
    seen = []
    async def flaky(db, purchase_id, *, now=None):
        seen.append(purchase_id)
        if purchase_id == "tpp_a" and seen.count("tpp_a") == 1:
            return {"outcome": X.CONFLICT, "purchase_id": purchase_id, "credits": 0, "entry_id": None}
        if purchase_id == "tpp_b":
            raise RuntimeError("synthetic failure")
        return await real(db, purchase_id, now=now)
    monkeypatch.setattr(X, "apply_expiry", flaky)
    async def run(db):
        await db.trainer_package_purchases.insert_many([
            _purchase("tpp_a", credit_expires_at=(NOW - timedelta(days=3)).isoformat()),
            _purchase("tpp_b", credit_expires_at=(NOW - timedelta(days=2)).isoformat()),
            _purchase("tpp_c")])
        assert await S.sweep(db, now=NOW) == {X.CONFLICT: 1, "error": 1, X.FORFEITED: 1}
        assert await S.sweep(db, now=NOW) == {X.FORFEITED: 1, "error": 1}  # tpp_a retried; tpp_b still failing
    _scenario(run)


def test_a_pass_takes_the_longest_expired_first_and_stops_at_its_limit(_require_mongo, on):
    async def run(db):
        await db.trainer_package_purchases.insert_many([  # ids sort the other way from expiry
            _purchase("tpp_a_late", credit_expires_at=(NOW - timedelta(hours=1)).isoformat()),
            _purchase("tpp_z_early", credit_expires_at=(NOW - timedelta(days=5)).isoformat())])
        assert await S.sweep(db, now=NOW, limit=1) == {X.FORFEITED: 1}
        assert "expiry_applied_key" in await _row(db, "tpp_z_early")
        assert "expiry_applied_key" not in await _row(db, "tpp_a_late")
    _scenario(run)


def test_purchases_that_keep_conflicting_never_starve_newer_expiries(_require_mongo, on):
    async def run(db):
        held = {"financial_effect": {"id": "refund-held"}}  # a refund held for receipt review: conflicts for as long as it lasts
        await db.trainer_package_purchases.insert_many([
            _purchase("tpp_held_1", credit_expires_at=(NOW - timedelta(days=9)).isoformat(), **held),
            _purchase("tpp_held_2", credit_expires_at=(NOW - timedelta(days=8)).isoformat(), **held),
            _purchase("tpp_new", credit_expires_at=(NOW - timedelta(minutes=5)).isoformat())])
        assert await S.sweep(db, now=NOW, page=2) == {X.CONFLICT: 2, X.FORFEITED: 1}
        assert (await _row(db, "tpp_new"))["forfeited_credits"] == 3
        assert await S.sweep(db, now=NOW, page=2) == {X.CONFLICT: 2}  # still held, still retried
    _scenario(run)


def test_depleted_at_the_boundary_and_malformed_dates_are_all_reached(_require_mongo, on):
    async def run(db):
        await db.trainer_package_purchases.insert_many([
            _purchase("tpp_used", status="depleted", lesson_credits_remaining=0),  # nothing left, recorded once
            _purchase("tpp_now", credit_expires_at=NOW.isoformat()),                # expires exactly now
            _purchase("tpp_nodate", credit_expires_at=None)])                       # expiring terms, no date
        assert await S.sweep(db, now=NOW) == {X.NOTHING_LEFT: 1, X.FORFEITED: 1, X.UNREADABLE: 1}
        assert await S.sweep(db, now=NOW) == {}
    _scenario(run)


def test_a_now_given_in_another_zone_is_the_same_instant(_require_mongo, on):
    from datetime import timezone as tz
    async def run(db):
        await db.trainer_package_purchases.insert_one(
            _purchase("tpp_hour", credit_expires_at=(NOW - timedelta(hours=1)).isoformat()))  # 11:00 UTC
        local = NOW.astimezone(tz(timedelta(hours=-6)))  # 06:00-06:00 reads earlier as text, but is later
        assert await S.sweep(db, now=local) == {X.FORFEITED: 1}
    _scenario(run)


def test_an_applied_purchase_whose_notice_is_pending_is_handed_back_and_moves_nothing(_require_mongo, on):
    async def run(db):
        await db.trainer_package_purchases.insert_one(_purchase("tpp_due", at_expiry="refund", refund_form="cash"))
        assert await S.sweep(db, now=NOW) == {X.REFUND_DUE: 1}
        row = await _row(db, "tpp_due")
        await db.trainer_package_purchases.update_one({"id": "tpp_due"}, {"$set": {"expiry_notice_pending": True}})
        assert await S.sweep(db, now=NOW) == {X.ALREADY_APPLIED: 1}  # Finance resends the notice from here
        after = await _row(db, "tpp_due")
        assert (after["lesson_credits_remaining"], after["refund_due_credits"]) == (row["lesson_credits_remaining"], row["refund_due_credits"])
        await db.trainer_package_purchases.update_one({"id": "tpp_due"}, {"$set": {"expiry_notice_pending": False}})
        assert await S.sweep(db, now=NOW) == {}
    _scenario(run)



def _handed(monkeypatch, *, owed=()):
    """Stand in for apply_expiry: record what the sweep hands over; ids in `owed` report their
    notice still pending. Keeps these tests about the sweep, not Finance's resend."""
    seen = []
    async def fake(db, purchase_id, *, now=None):
        seen.append(purchase_id)
        return {"outcome": X.ALREADY_APPLIED, "purchase_id": purchase_id, "credits": 0, "entry_id": None,
                "notice_pending": purchase_id in owed}
    monkeypatch.setattr(X, "apply_expiry", fake)
    return seen


def test_a_pending_notice_is_handed_back_whatever_the_status(_require_mongo, on, monkeypatch):
    seen = _handed(monkeypatch)
    async def run(db):
        applied = {"expiry_applied_key": "1:x", "expiry_outcome": X.REFUND_DUE}
        await db.trainer_package_purchases.insert_many([
            _purchase("tpp_refunded_owed", status="refunded", expiry_notice_pending=True, **applied),  # refund confirmed first
            _purchase("tpp_depleted_owed", status="depleted", expiry_notice_pending=True, **applied),
            _purchase("tpp_refunded_done", status="refunded", expiry_notice_pending=False, **applied),
            _purchase("tpp_refunded_unapplied", status="refunded")])  # never applied: refunds are not swept
        assert await S.sweep(db, now=NOW) == {X.ALREADY_APPLIED: 2}
        assert sorted(seen) == ["tpp_depleted_owed", "tpp_refunded_owed"]
    _scenario(run)


def test_a_notice_still_owed_is_counted_and_fails_the_pass(_require_mongo, on, monkeypatch):
    seen = _handed(monkeypatch, owed={"tpp_owed"})
    async def run(db):
        await db.trainer_package_purchases.insert_many([
            _purchase("tpp_owed", expiry_applied_key="1:x", expiry_notice_pending=True),
            _purchase("tpp_sent", expiry_applied_key="1:x", expiry_notice_pending=True)])
        counts = await S.sweep(db, now=NOW)
        assert counts == {X.ALREADY_APPLIED: 2, S.NOTICE_PENDING: 1}
        assert S.failed(counts) and sorted(seen) == ["tpp_owed", "tpp_sent"]
    _scenario(run)
    assert S.failed({"error": 1}) and not S.failed({X.FORFEITED: 3, X.CONFLICT: 1}) and not S.failed({})


def _owed(counts):
    """(purchases handed over, notices still owed): the sweep's own contract, whatever outcome
    names apply_expiry gives (a later Finance change reports an owed notice as a conflict)."""
    return sum(n for k, n in counts.items() if k != S.NOTICE_PENDING), counts.get(S.NOTICE_PENDING, 0)


def test_a_lost_notice_is_resent_once_after_the_refund_moved_the_purchase_on(_require_mongo, on):
    """End to end with Finance's apply_expiry (#806): no stand-in."""
    async def run(db):
        await db.trainer_package_purchases.insert_one(_purchase("tpp_due", at_expiry="refund", refund_form="cash"))
        assert await S.sweep(db, now=NOW) == {X.REFUND_DUE: 1}
        await db.notifications.delete_many({})  # the notice was lost, and the refund was confirmed before anyone noticed
        await db.trainer_package_purchases.update_one(
            {"id": "tpp_due"}, {"$set": {"expiry_notice_pending": True, "status": "refunded"}})
        assert await S.sweep(db, now=NOW) == {X.ALREADY_APPLIED: 1}
        notes = await db.notifications.find({"event_type": "trainer_package.expiry_refund_due"}).to_list(5)
        assert len(notes) == 1 and (await _row(db, "tpp_due"))["expiry_notice_pending"] is False
        assert await S.sweep(db, now=NOW) == {}
        # A notice whose refund-due entry cannot be found stays owed: counted, and the pass fails.
        # (Which outcome apply_expiry reports alongside is Finance's to choose, so it is not pinned.)
        await db.trainer_package_purchases.update_one(
            {"id": "tpp_due"}, {"$set": {"expiry_notice_pending": True, "expiry_applied_entry_id": "gone",
                                         "expiry_notice_entry_id": "gone"}})
        counts = await S.sweep(db, now=NOW)
        assert _owed(counts) == (1, 1) and S.failed(counts)
    _scenario(run)


def test_a_lost_notice_resent_on_a_reset_expiry_is_not_counted_as_owed(_require_mongo, on):
    """A terms change after the notice was lost unsets the key and moves the expiry on, leaving
    the notice pending. apply_expiry (#811) writes it first, then finds the purchase not due:
    nothing is owed any more, so the pass does not fail."""
    async def run(db):
        await db.trainer_package_purchases.insert_one(_purchase("tpp_due", at_expiry="refund", refund_form="cash"))
        assert await S.sweep(db, now=NOW) == {X.REFUND_DUE: 1}
        await db.notifications.delete_many({})
        await db.trainer_package_purchases.update_one(
            {"id": "tpp_due"}, {"$set": {"expiry_notice_pending": True, "credit_expires_at": FUTURE},
                                "$unset": {"expiry_applied_key": ""}})
        counts = await S.sweep(db, now=NOW)
        assert counts == {X.NOT_DUE: 1} and not S.failed(counts)
        notes = await db.notifications.find({"event_type": "trainer_package.expiry_refund_due"}).to_list(5)
        assert len(notes) == 1 and (await _row(db, "tpp_due"))["expiry_notice_pending"] is False
        assert await S.sweep(db, now=NOW) == {}
    _scenario(run)


def test_a_notice_owed_on_a_purchase_whose_expiry_was_reset_shows_as_a_failure(_require_mongo, on):
    """Review finding: a writer that changes the terms unsets expiry_applied_key; a pending notice
    with no refund-due entry to write it from stays owed, and must not pass silently every hour."""
    async def run(db):
        await db.trainer_package_purchases.insert_many([
            _purchase("tpp_reset", status="refunded", expiry_notice_pending=True),        # key unset by a terms change
            _purchase("tpp_moved", expires_at=FUTURE, expiry_notice_pending=True),       # expiry moved into the future
            # No notice owed: selected (its offset text sorts before now) but not due, so not counted.
            _purchase("tpp_offset", expires_at=(NOW + timedelta(hours=1)).astimezone(timezone(timedelta(hours=-5))).isoformat())])
        counts = await S.sweep(db, now=NOW)
        assert _owed(counts) == (3, 2) and "error" not in counts and S.failed(counts)
        offset = await _row(db, "tpp_offset")  # not due: handed over, nothing moved, nothing recorded
        assert offset["lesson_credits_remaining"] == 3 and "expiry_applied_key" not in offset
    _scenario(run)
