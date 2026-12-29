"""FF-33-R004 PR 2 (item 16 on #1670): the payee sees verified, pending, restricted and payouts-off in words, with
Stripe's next step, in place of the raw state key and Stripe's field names.

Q9 on #1670 (7093829558): "keep today's rule: checkout needs charges **and** payouts enabled. The payee sees
"Restricted" with Stripe's next step." The scope, every string and the planned faults are posted on #1670 (8061221211):
- The status read behind the three Payouts panels (``provider_kyc.eligibility_view``: provider, trainer, barn) gains
  ``words``: a label, one sentence, and where it applies one line about taking payments.
- Stripe's next step comes only from Stripe's facts: how many details it asks for (each counted once) and by when, its
  ``under_review`` reason, otherwise Complete Verification. No Stripe field name or Stripe text is shown.
- A practice's view carries no ``words``: its representative rules override the status, and no screen shows it.
- Checkout is unchanged: it still needs charges and payouts both enabled.
- Behind FINANCE_FEATURES=payee_continuity. Off, the read is as before, with no ``words``.

The KYC-1 harness (test_provider_kyc_eligibility): the fake database and the real routes, no network.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
for path in (BACKEND, BACKEND / "tests"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from test_provider_kyc_eligibility import (  # noqa: E402
    NOW, TRAINER, VET, _DB, _account, _client, build_provider_router, build_trainer_router,
)
from test_barn_invoice_payments import _FakeDB, _admin, _billing_client, _onboarded_barn  # noqa: E402
from core import payee_status_words as words_mod  # noqa: E402
from core import provider_kyc as kyc  # noqa: E402
from core import provider_practices as practices  # noqa: E402
from core.provider_payments import connect_status_from_account  # noqa: E402

SWITCH = "payee_continuity"

# Late on 5 Jan 2027 in UTC: east of UTC it is already the 6th, so the date shows Stripe's deadline in UTC.
DEADLINE = int(datetime(2027, 1, 5, 23, 30, tzinfo=timezone.utc).timestamp())

STILL_TAKING = "You can still take payments meanwhile."
PAYOUTS_OFF = "Payouts are off, so new payments can't be taken until Stripe turns them back on."
PAYMENTS_OFF = ("Stripe has turned off payments to this account, so new payments can't be taken until it turns them "
                "back on.")


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("FINANCE_FEATURES", SWITCH)


def _row(account=None, **over):
    """A payee row as the status routes read it: the account, its legacy status and its stored eligibility."""
    if account is None:
        return {**VET, **over}
    return {**VET, "stripe_connect_account_id": account.get("id"),
            "stripe_connect_status": connect_status_from_account(account),
            "payout_eligibility": kyc.build_eligibility(account, existing=over.pop("existing", None), now=NOW), **over}


def _hold():
    return {"admin_hold": {"active": True, "reason": "Identity mismatch reported by a barn", "expires_at": None}}


# Every state the read can report, with the words the payee sees. Each id names the case the planted faults cite.
CASES = {
    "not_started": (None, {},
                    ("Not Set Up", "Set up payouts with Stripe to take payments.", None)),
    "onboarding": (_account(details_submitted=False, charges_enabled=False, payouts_enabled=False,
                            requirements={"currently_due": ["individual.dob.day"]}), {},
                   ("Setup Unfinished", "Finish setting up with Stripe to take payments.", None)),
    "eligible": (_account(), {},
                 ("Verified", "Stripe has verified this account.", None)),
    "pending_due": (_account(requirements={"currently_due": ["individual.id_number"],
                                           "current_deadline": DEADLINE}), {},
                    ("Pending", "Stripe needs 1 more detail by Jan 5, 2027. Use Complete Verification to send them.",
                     STILL_TAKING)),
    "pending_due_undated": (_account(charges_enabled=False, payouts_enabled=False,
                                     requirements={"currently_due": ["individual.id_number",
                                                                     "individual.dob.day"]}), {},
                            ("Pending", "Stripe needs 2 more details. Use Complete Verification to send them.",
                             PAYOUTS_OFF)),
    "pending_checking": (_account(payouts_enabled=False), {},
                         ("Pending", "Stripe is checking the details you sent. Nothing is needed from you now.",
                          PAYOUTS_OFF)),
    # Stripe lists a past-due detail under currently due as well: it is one detail, counted once.
    "restricted_due": (_account(payouts_enabled=False,
                                requirements={"past_due": ["individual.verification.document"],
                                              "currently_due": ["individual.verification.document",
                                                                "individual.id_number"],
                                              "current_deadline": DEADLINE}), {},
                       ("Restricted", "Stripe has restricted this account and needs 2 more details by Jan 5, 2027. "
                                      "Use Complete Verification to send them.", PAYOUTS_OFF)),
    "restricted_review": (_account(charges_enabled=False, requirements={"disabled_reason": "under_review"}), {},
                          ("Restricted", "Stripe has restricted this account while it reviews it. Nothing is needed "
                                         "from you now.", PAYMENTS_OFF)),
    "restricted_other": (_account(charges_enabled=False, payouts_enabled=False,
                                  requirements={"disabled_reason": "platform_paused"}), {},
                         ("Restricted", "Stripe has restricted this account. Use Complete Verification to see what "
                                        "Stripe needs.", PAYOUTS_OFF)),
    "admin_hold": (_account(), {"existing": _hold()},
                   ("On Hold", "Payments to this account are on hold by EquineSync; contact support.", None)),
    "disabled": (_account(charges_enabled=False, payouts_enabled=False,
                          requirements={"disabled_reason": "rejected.fraud"}), {},
                 ("Closed by Stripe", "Stripe has closed this account to payments. Contact support.", None)),
}
STATUS_OF = {
    "not_started": kyc.NOT_STARTED, "onboarding": kyc.ONBOARDING, "eligible": kyc.ELIGIBLE,
    "pending_due": kyc.PENDING_VERIFICATION, "pending_due_undated": kyc.PENDING_VERIFICATION,
    "pending_checking": kyc.PENDING_VERIFICATION, "restricted_due": kyc.RESTRICTED,
    "restricted_review": kyc.RESTRICTED, "restricted_other": kyc.RESTRICTED, "admin_hold": kyc.ADMIN_HOLD,
    "disabled": kyc.DISABLED,
}


def test_switched_off_the_read_has_no_words(monkeypatch):
    monkeypatch.delenv("FINANCE_FEATURES", raising=False)
    for account, over, _ in CASES.values():
        assert "words" not in kyc.eligibility_view(_row(account, **dict(over)), now=NOW)
    db = _DB()
    db.users.rows.append(_row(CASES["restricted_due"][0]))
    body = _client(build_provider_router, db.users.rows[-1], db).get("/api/service-provider/connect/status").json()
    assert body["payout_eligibility"]["status"] == kyc.RESTRICTED
    assert "words" not in body["payout_eligibility"]


@pytest.mark.parametrize("case", list(CASES))
def test_each_status_reads_in_words(case, on):
    account, over, (label, sentence, payments) = CASES[case]
    view = kyc.eligibility_view(_row(account, **dict(over)), now=NOW)
    assert view["status"] == STATUS_OF[case]
    assert view["words"] == {"label": label, "sentence": sentence, "payments": payments}


def test_the_three_status_routes_carry_the_words(on):
    """Provider, trainer and barn: each Payouts panel's read carries the same words."""
    account = CASES["restricted_due"][0]
    expected = {"label": "Restricted",
                "sentence": "Stripe has restricted this account and needs 2 more details by Jan 5, 2027. "
                            "Use Complete Verification to send them.",
                "payments": PAYOUTS_OFF}
    db = _DB()
    db.users.rows.append(_row(account))
    provider = _client(build_provider_router, db.users.rows[-1], db).get("/api/service-provider/connect/status")
    assert provider.status_code == 200, provider.text
    assert provider.json()["payout_eligibility"]["words"] == expected

    trainer = {**_row(account), **TRAINER}
    db.users.rows.append(trainer)
    answer = _client(build_trainer_router, trainer, db).get("/api/trainer/connect/status")
    assert answer.status_code == 200, answer.text
    assert answer.json()["payout_eligibility"]["words"] == expected

    barn_db = _FakeDB()
    barn_db.barns.rows.append(_onboarded_barn(stripe_connect_status=connect_status_from_account(account),
                                              payout_eligibility=kyc.build_eligibility(account, now=NOW)))
    client, _ = _billing_client(_admin(), barn_db)
    barn = client.get("/api/billing/connect/status")
    assert barn.status_code == 200, barn.text
    assert barn.json()["payout_eligibility"]["words"] == expected

    # A payee with no account yet: the read before onboarding says so in words too.
    fresh = _client(build_provider_router, {**VET, "id": "vet-2"}, _DB()).get("/api/service-provider/connect/status")
    assert fresh.json()["payout_eligibility"]["words"]["label"] == "Not Set Up"


def test_a_practice_view_carries_no_words_as_no_screen_shows_it(on):
    account = _account(id="acct_p", payouts_enabled=False)
    for rep in (None, {"user_id": VET["id"]}):
        practice = {"id": "prac-1", "name": "Hill Equine", "stripe_connect_account_id": "acct_p",
                    "payout_eligibility": kyc.build_eligibility(account, now=NOW),
                    **({"authorized_representative": rep} if rep else {})}
        assert "words" in kyc.eligibility_view(practice, now=NOW)       # the switch is on for this row
        view = practices.eligibility_view(practice, now=NOW)
        assert "words" not in view
        # Without a representative the overlay says restricted where Stripe's words would say pending.
        assert view["status"] == (kyc.PENDING_VERIFICATION if rep else kyc.RESTRICTED)


def test_the_words_never_name_stripes_fields_or_free_text(on):
    fields = ["individual.verification.document", "individual.id_number", "external_account",
              "business_profile.url", "tos_acceptance.date"]
    reasons = ["requirements.past_due", "under_review", "platform_paused", "listed", "other", "rejected.fraud",
               "requirements.pending_verification", "action_required.requested_capabilities"]
    error = {"requirement": "individual.verification.document", "code": "verification_document_expired",
             "reason": "The document has expired. Upload a new one."}
    seen = 0
    for reason in reasons + [None]:
        for charges in (True, False):
            account = _account(charges_enabled=charges, payouts_enabled=not charges,
                               requirements={"currently_due": fields, "past_due": fields[:2], "eventually_due": fields,
                                             "pending_verification": fields[2:], "errors": [error],
                                             "disabled_reason": reason, "current_deadline": DEADLINE})
            text = json.dumps(kyc.eligibility_view(_row(account), now=NOW)["words"])
            for stripe_text in fields + reasons + [error["code"], error["reason"], "acct_1"]:
                assert stripe_text not in text, (reason, stripe_text)
            assert "_" not in text, text
            seen += 1
    assert seen == 18


@pytest.mark.parametrize("case", list(CASES))
def test_the_payments_line_agrees_with_checkout(case, on):
    """The rule is unchanged (Q9): a payment is taken only while Stripe has both charges and payouts enabled. The words
    say "can't be taken" exactly where checkout refuses, and "still" only where it takes a payment."""
    account, over, _ = CASES[case]
    row = _row(account, **dict(over))
    payments = kyc.eligibility_view(row, now=NOW)["words"]["payments"]
    refused = kyc.checkout_block_reason(row, now=NOW) is not None
    if payments in (PAYOUTS_OFF, PAYMENTS_OFF):
        assert refused
    if payments == STILL_TAKING:
        assert not refused


def test_the_deadline_reads_in_utc_and_is_left_out_when_stripe_gives_none():
    assert words_mod.deadline_text("2027-01-05T23:30:00+00:00") == "Jan 5, 2027"
    assert words_mod.deadline_text("2027-01-06T00:30:00+01:00") == "Jan 5, 2027"
    assert words_mod.deadline_text(None) is None
    assert words_mod.deadline_text("not a date") is None
