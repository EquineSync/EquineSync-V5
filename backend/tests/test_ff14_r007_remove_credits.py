"""FF-14-R007 (b), part 2: a trainer removes lesson credits from a purchase, with a reason the buyer reads.

Removed credits are gone for good: only the purchase's own trainer may remove them, from an active purchase that is
not held, never below zero and never below the credits the rider's booked lessons will use
(core/package_credit_removal). Behind TRAINING_FEATURES ``packages``.
"""
from __future__ import annotations

from uuid import uuid4

import pytest

from test_ff14_r002_allowance_counting import ON as COUNTING_ON, ctx, ok, refused  # noqa: F401

ON = COUNTING_ON + ",packages"
REASON = "Lesson missed on 2 December; removed as agreed."


@pytest.fixture
def on(ctx, monkeypatch):  # noqa: F811
    monkeypatch.setenv("TRAINING_FEATURES", ON)
    return ctx


def remove(c, purchase, credits=1, reason=REASON, seen=None, request_id=None, role="trainer"):
    seen = c.db.trainer_package_purchases.find_one({"id": purchase})["lesson_credits_remaining"] if seen is None else seen
    return c.call("POST", f"/trainer/package-purchases/{purchase}/remove-credits",
                  {"request_id": request_id or "rm-" + uuid4().hex, "credits": credits, "reason": reason,
                   "remaining_seen": seen}, role=role)


def stored(c, purchase):
    return c.db.trainer_package_purchases.find_one({"id": purchase}, {"_id": 0})


def family_row(c, purchase):
    return next(row for row in ok(c.call("GET", "/trainer-package-purchases", role="rider")) if row["id"] == purchase)


def test_the_trainer_removes_credits_and_the_buyer_reads_the_reason(on):
    purchase = on.package(credits=4)
    answer = ok(remove(on, purchase, credits=2, reason="  " + REASON + " "))
    assert (answer["lesson_credits_remaining"], answer["remaining_before"], answer["remaining_after"]) == (2, 4, 2)
    row = stored(on, purchase)
    assert (row["lesson_credits_remaining"], row["removed_credits"], row["status"]) == (2, 2, "active")
    [entry] = row["credit_corrections"]
    assert {k: entry[k] for k in ("kind", "credits", "reason", "by_user_id", "remaining_before", "remaining_after")} == {
        "kind": "removed", "credits": 2, "reason": REASON, "by_user_id": on.trainer, "remaining_before": 4,
        "remaining_after": 2}
    shown = [{"credits": 2, "reason": REASON, "at": entry["at"], "remaining_before": 4, "remaining_after": 2}]
    assert family_row(on, purchase)["credit_removals"] == shown
    trainer_row = next(r for r in ok(on.call("GET", "/trainer/package-purchases")) if r["id"] == purchase)
    assert trainer_row["credit_removals"] == shown
    [audit] = list(on.db.audit_log.find({"action": "trainer_package.credits_removed", "resource_id": purchase}))
    assert audit["metadata"]["remaining_after"] == 2


def test_the_same_request_twice_removes_once_and_another_change_under_it_is_refused(on):
    purchase = on.package(credits=4)
    first = ok(remove(on, purchase, credits=1, request_id="rm-same-request"))
    # The answer was lost; the screen asks again with what it sent the first time.
    again = ok(remove(on, purchase, credits=1, seen=4, request_id="rm-same-request"))
    assert again["correction_id"] == first["correction_id"]
    assert stored(on, purchase)["lesson_credits_remaining"] == 3
    refused(remove(on, purchase, credits=2, seen=3, request_id="rm-same-request"), "request_id_reused")
    refused(remove(on, purchase, credits=1, reason="Another reason", seen=3, request_id="rm-same-request"), "request_id_reused")
    assert len(stored(on, purchase)["credit_corrections"]) == 1
    assert on.db.audit_log.count_documents({"action": "trainer_package.credits_removed", "resource_id": purchase}) == 1


def test_removing_every_credit_left_depletes_the_purchase(on):
    purchase = on.package(credits=2)
    ok(remove(on, purchase, credits=2))
    row = stored(on, purchase)
    assert (row["lesson_credits_remaining"], row["status"]) == (0, "depleted") and row["depleted_at"]
    refused(remove(on, purchase, credits=1, seen=0), "package_not_active")


@pytest.mark.parametrize("case", ["more_than_left", "stale_balance", "pending_payment", "refund_claimed",
                                  "settlement_processing", "another_trainers_purchase", "the_family", "switch_off",
                                  "blank_reason"])
def test_a_refused_removal_changes_nothing(on, monkeypatch, case):
    purchase = on.package(credits=3)
    status, code = 409, None
    if case == "more_than_left":
        response, code = remove(on, purchase, credits=4), "package_credits_short"
    elif case == "stale_balance":
        response, code = remove(on, purchase, seen=2), "package_balance_changed"
    elif case == "blank_reason":
        response, status, code = remove(on, purchase, reason="   "), 422, "reason_required"
    elif case == "the_family":
        response, status = remove(on, purchase, role="rider"), 403
    elif case == "switch_off":
        monkeypatch.setenv("TRAINING_FEATURES", COUNTING_ON)
        response, status = remove(on, purchase), 404
    else:
        change = {"pending_payment": {"status": "pending"},
                  "refund_claimed": {"financial_effect": {"kind": "refund", "id": "effect-1"}},
                  "settlement_processing": {"settlement_status": "processing"},
                  "another_trainers_purchase": {"trainer_user_id": on.trainer + "-other"}}[case]
        on.db.trainer_package_purchases.update_one({"id": purchase}, {"$set": change})
        response = remove(on, purchase, seen=3)
        status, code = {"pending_payment": (409, "package_not_active"), "another_trainers_purchase": (404, None)}.get(
            case, (409, "lesson_package_review_required"))
    if code:
        refused(response, code, status)
    else:
        assert response.status_code == status, response.text
    row = stored(on, purchase)
    assert row["lesson_credits_remaining"] == 3 and "credit_corrections" not in row and "removed_credits" not in row


def test_booked_lessons_keep_the_credits_they_will_use(on):
    purchase = on.package(credits=3)
    on.lesson("2027-03-01T10:00:00-06:00")
    on.lesson("2027-03-08T10:00:00-06:00")
    detail = refused(remove(on, purchase, credits=2), "package_credits_booked")
    assert detail["message"] == "Booked lessons will use 2 credits from this purchase. You can remove up to 1."
    ok(remove(on, purchase, credits=1))
    refused(remove(on, purchase, credits=1), "package_credits_booked")
    assert stored(on, purchase)["lesson_credits_remaining"] == 2


def test_a_booked_group_lesson_keeps_its_credit_too(on):
    # With allowance counting off, completing a group lesson takes a package credit like any other.
    purchase = on.package(credits=1)
    lesson = on.lesson("2027-03-01T10:00:00-06:00")
    on.db.lessons.update_one({"id": lesson}, {"$set": {"group_opening_id": "grp-1", "group_date": "2027-03-01"}})
    detail = refused(remove(on, purchase), "package_credits_booked")
    assert detail["message"] == "Booked lessons will use 1 credit from this purchase. None can be removed now."


def test_a_cancelled_lesson_keeps_no_credit(on):
    purchase = on.package(credits=1)
    lesson = on.lesson("2027-03-01T10:00:00-06:00")
    refused(remove(on, purchase), "package_credits_booked")
    on.db.lessons.update_one({"id": lesson}, {"$set": {"cancelled": True, "status": "cancelled"}})
    ok(remove(on, purchase))


def test_each_booked_lesson_keeps_a_credit_on_the_purchase_it_would_use(on):
    older, newer = on.package(credits=1), on.package(credits=2)
    on.db.trainer_package_purchases.update_one({"id": newer}, {"$set": {"activated_at": "2026-02-01T00:00:00+00:00"}})
    on.lesson("2027-03-01T10:00:00-06:00")
    # The one booked lesson would use the older purchase's credit, so the newer one's are free to remove.
    refused(remove(on, older), "package_credits_booked")
    on.lesson("2027-03-08T10:00:00-06:00")
    refused(remove(on, newer, credits=2), "package_credits_booked")
    ok(remove(on, newer, credits=1))


def test_a_balance_that_changes_during_the_removal_is_not_written_over(on, monkeypatch):
    from core import package_credit_removal as removal
    purchase = on.package(credits=3)
    counted = removal.booked_floor

    async def meanwhile(db, row, **kwargs):
        floor = await counted(db, row, **kwargs)
        # A lesson completed elsewhere between the read and the write uses a credit.
        on.db.trainer_package_purchases.update_one({"id": purchase}, {"$inc": {"lesson_credits_remaining": -1}})
        return floor

    monkeypatch.setattr(removal, "booked_floor", meanwhile)
    refused(remove(on, purchase, credits=1, seen=3), "package_balance_changed")
    row = stored(on, purchase)
    assert row["lesson_credits_remaining"] == 2 and "credit_corrections" not in row
