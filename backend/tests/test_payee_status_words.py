"""FF-33-R004 PR 2 (item 16 on #1670): the payee sees their account's status in words.

Q9 on #1670 (7093829558): "keep today's rule: checkout needs charges **and** payouts enabled. The payee sees 'Restricted'
with Stripe's next step." The row: the payee sees verified, pending, restricted and payouts-off in words. The reading
this is built on is posted on #1670 (8060957673):
- The words are on the status read every payout panel uses (core/provider_kyc.eligibility_view: the provider's, the
  trainer's and the barn's), as ``payout_eligibility.words``: a label, one sentence, and where it applies one about
  taking payments.
- Stripe's next step comes only from what Stripe says: how many details it asks for and by when, whether it is still
  checking or reviewing, and otherwise the Complete Verification page, which lists each detail.
- Checkout still needs charges and payouts both enabled (unchanged): where either is off, the words say new payments
  can't be taken.
- Behind FINANCE_FEATURES=payee_continuity. Off, the read is unchanged (no ``words``).
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
for path in (BACKEND, BACKEND / "tests"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from core import provider_kyc as kyc  # noqa: E402
from test_provider_kyc_eligibility import (  # noqa: E402
    NOW, TRAINER, VET, _DB, _account, _capture_audit, _client, _seed_vet, _vet_row, build_provider_router,
    build_trainer_router,
)

SWITCH = "payee_continuity"
DEADLINE = "2027-01-05T00:00:00+00:00"
STILL_PAID = "You can still take payments meanwhile."
PAYOUTS_OFF = "Payouts are off, so new payments can't be taken until Stripe turns them back on."
CHARGES_OFF = ("Stripe has turned off payments to this account, so new payments can't be taken until it turns them "
               "back on.")


def elig(**over):
    base = {"charges_enabled": True, "payouts_enabled": True, "currently_due": [], "past_due": [],
            "pending_verification": [], "disabled_reason": None, "current_deadline": None}
    return {**base, **over}


@pytest.mark.parametrize("status, facts, label, summary, payments", [
    (kyc.NOT_STARTED, {}, "Not Set Up", "Set up payouts with Stripe to take payments.", None),
    (kyc.ONBOARDING, {}, "Setup Unfinished", "Finish setting up with Stripe to take payments.", None),
    (kyc.ELIGIBLE, {}, "Verified", "Stripe has verified this account.", None),
    (kyc.PENDING_VERIFICATION, {"currently_due": ["individual.id_number"], "current_deadline": DEADLINE},
     "Pending", "Stripe needs 1 more detail by Jan 5, 2027. Use Complete Verification to send them.", STILL_PAID),
    (kyc.PENDING_VERIFICATION, {"pending_verification": ["individual.verification.document"],
                                "payouts_enabled": False},
     "Pending", "Stripe is checking the details you sent. Nothing is needed from you now.", PAYOUTS_OFF),
    (kyc.RESTRICTED, {"past_due": ["individual.dob.day", "individual.dob.month"],
                      "currently_due": ["individual.dob.day", "external_account"],
                      "disabled_reason": "requirements.past_due", "payouts_enabled": False},
     "Restricted", "Stripe has restricted this account and needs 3 more details. Use Complete Verification to send "
                   "them.", PAYOUTS_OFF),
    (kyc.RESTRICTED, {"disabled_reason": "under_review", "charges_enabled": False},
     "Restricted", "Stripe has restricted this account while it reviews it. Nothing is needed from you now.",
     CHARGES_OFF),
    (kyc.RESTRICTED, {"disabled_reason": "other"},
     "Restricted", "Stripe has restricted this account. Use Complete Verification to see what Stripe needs.",
     STILL_PAID),
    (kyc.ADMIN_HOLD, {}, "On Hold", "Payments to this account are on hold by EquineSync; contact support.", None),
    (kyc.DISABLED, {"disabled_reason": "rejected.other", "charges_enabled": False, "payouts_enabled": False},
     "Closed by Stripe", "Stripe has closed this account to payments. Contact support.", None),
], ids=["not_started", "onboarding", "eligible", "pending_due", "pending_checking", "restricted_due",
        "restricted_review", "restricted_other", "admin_hold", "disabled"])
def test_each_status_reads_in_words_with_stripes_next_step(status, facts, label, summary, payments):
    assert kyc.status_words(status, elig(**facts)) == {"label": label, "summary": summary, "payments": payments}


def test_payouts_and_payments_both_off_say_payouts_are_off():
    words = kyc.status_words(kyc.PENDING_VERIFICATION, elig(charges_enabled=False, payouts_enabled=False))
    assert words["payments"] == PAYOUTS_OFF


def test_the_words_never_name_stripes_fields_or_free_text():
    words = kyc.status_words(kyc.RESTRICTED, elig(past_due=["individual.ssn_last_4"],
                                                  disabled_reason="requirements.past_due"))
    assert not any("individual" in text or "requirements" in text or "_" in text
                   for text in words.values() if text)


def test_the_provider_and_trainer_reads_carry_the_words_with_the_switch_on(monkeypatch):
    _capture_audit(monkeypatch)
    monkeypatch.setenv("FINANCE_FEATURES", SWITCH)
    db = _DB()
    _seed_vet(db, _account(requirements={"currently_due": ["individual.id_number"], "current_deadline": 1789000000}))
    body = _client(build_provider_router, _vet_row(db), db).get("/api/service-provider/connect/status").json()
    assert body["payout_eligibility"]["words"] == {
        "label": "Pending", "summary": "Stripe needs 1 more detail by Sep 10, 2026. Use Complete Verification to send "
                                       "them.", "payments": STILL_PAID}

    trainer = {**TRAINER, "stripe_connect_account_id": "acct_t", "stripe_connect_status": "pending",
               "payout_eligibility": kyc.initial_eligibility(NOW)}
    t = _client(build_trainer_router, trainer, db).get("/api/trainer/connect/status").json()
    assert t["payout_eligibility"]["words"]["label"] == "Setup Unfinished"

    fresh = _client(build_provider_router, {**VET, "id": "vet-new"}, db).get("/api/service-provider/connect/status").json()
    assert fresh["payout_eligibility"]["words"]["label"] == "Not Set Up"


def test_switched_off_the_read_has_no_words(monkeypatch):
    _capture_audit(monkeypatch)
    monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
    db = _DB()
    _seed_vet(db, _account())
    body = _client(build_provider_router, _vet_row(db), db).get("/api/service-provider/connect/status").json()
    assert "words" not in body["payout_eligibility"]


def test_a_practice_view_carries_no_words_as_no_screen_shows_it(monkeypatch):
    """A practice's status and next step are overlaid by the representative rules, which the words don't cover."""
    from core import provider_practices as practices
    monkeypatch.setenv("FINANCE_FEATURES", SWITCH)
    practice = {"id": "practice-1", "stripe_connect_account_id": "acct_p",
                "payout_eligibility": {**kyc.initial_eligibility(NOW), "stripe_status": kyc.ELIGIBLE,
                                       "charges_enabled": True, "payouts_enabled": True, "details_submitted": True}}
    view = practices.eligibility_view(practice, now=NOW)
    assert "words" not in view and view["status"] == kyc.RESTRICTED   # no representative on file
