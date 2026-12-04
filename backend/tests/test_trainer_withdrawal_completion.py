"""Exercise each operational coverage reader after a real, recorded withdrawal."""
from datetime import date

import pytest

from core import trainer_billing_authority as tba
from .test_ff14_r002_allowance_counting import ctx, ok
from .test_trainer_billing_authority import frozen, terms
from .test_trainer_proposal_withdrawal import reviewed_comparison


@pytest.mark.parametrize("history", ["recorded", "unreadable-legacy"])
@pytest.mark.parametrize("coverage", ["accepted-allowance", "purchased-credit"])
def test_completion_uses_only_remaining_accepted_coverage_after_withdrawal(ctx, monkeypatch, coverage, history):
    c = ctx
    counting = coverage == "accepted-allowance"
    monkeypatch.setattr(tba, "date", frozen(date(2026, 6, 15)))
    monkeypatch.setenv("TRAINING_FEATURES", "lessons,agreement_changes" + (",allowance_counting" if counting else ""))
    # Both fixture paths include the same four-credit settled-status package.
    purchase = c.package(credits=4)
    agreement = c.agreement(count=4, period="contract_term", start="2026-01-01",
                            through="2026-06-30" if counting else "2026-05-31")
    root = "/billing/trainer-bindings"
    first, = ok(c.call("GET", root))["agreements"]
    revised = terms(request_id="coverage-change-002", agreement_id=agreement, program_id=first["program_id"],
                    payer_user_id=c.payer, beneficiary={"kind": "rider", "id": c.rider}, source_version="2",
                    price_cents=46000, allowance_count=8, allowance_period="contract_term",
                    effective_from="2026-06-15", effective_through="2026-08-31")
    ok(c.call("POST", root, revised))
    proposed, = ok(c.call("GET", root))["agreements"]
    lesson = c.lesson("2026-06-16T10:00:00-05:00")
    original_package = c.db.trainer_package_purchases.find_one({"id": purchase})
    ok(c.call("POST", f"{root}/agreements/{agreement}/withdraw", {
        "version": 2, "revision": proposed["revision"], "request_id": "coverage-withdraw-002", "confirmed": True,
        **reviewed_comparison(proposed)}))
    final, = ok(c.call("GET", root))["agreements"]
    accepted, withdrawn = final["versions"]
    assert accepted == first["versions"][0] and withdrawn["status"] == "withdrawn"
    for field in ("source_hash", "pricing_disclosure", "price_cents", "allowance_count", "effective_from"):
        assert withdrawn[field] == proposed["versions"][1][field]
    assert not c.uses() and c.db.trainer_package_purchases.find_one({"id": purchase}) == original_package
    assert not c.stored(lesson).get("completed")
    # A switched-off writer must still respect an authentic decision in historical coverage.
    monkeypatch.setenv("TRAINING_FEATURES", "lessons,allowance_counting" if counting else "lessons")
    if history == "unreadable-legacy":
        # Explicit historical-integrity control, never claimed as the output of an ordinary writer.
        changed = c.db[tba.AGREEMENTS].update_one({"id": agreement}, {"$unset": {"versions.1.withdrawal_request_key": ""}})
        assert changed.modified_count == 1
        refused = c.complete(lesson)
        assert refused.status_code == 409 and refused.json()["detail"]["code"] == "lesson_coverage_review_required"
        assert not c.uses() and not c.stored(lesson).get("completed")
        assert c.db.trainer_package_purchases.find_one({"id": purchase}) == original_package
        return
    completed = c.complete(lesson)
    assert completed.status_code == 200, completed.text
    assert c.stored(lesson)["completed"] is True
    package = c.db.trainer_package_purchases.find_one({"id": purchase})
    if counting:
        use, = c.uses(lesson_id=lesson, state="used")
        assert (use["agreement_id"], use["version"], use["count_version"], use["count"]) == (agreement, 1, 1, 4)
        assert package == original_package
    else:
        assert not c.uses()
        assert package["lesson_credits_remaining"] == 3
        event, = package["lesson_credit_events"]
        assert event["lesson_id"] == lesson
    assert ok(c.call("GET", root))["agreements"] == [final]
