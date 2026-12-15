"""Compare on the proposal's effective timeline, and bind the review to its command."""
from datetime import date

import pytest

from core import trainer_billing_authority as tba
from .test_lesson_booking_requests import db, h, ok
from .test_trainer_billing_authority import frozen
from .test_trainer_proposal_withdrawal import PAYER, ROOT, TRAINER, withdraw, workspace
from .test_trainer_withdrawal_reconciliation import KEY, receipt
from .test_trainer_withdrawal_visibility import GUARDIAN, MINOR, accept, first, offer, revoke_link


@pytest.fixture
def after_renewal(client, first):
    renewal = offer(client, 2, "2031-05-01", binding=first, payer=GUARDIAN, beneficiary=MINOR)
    accept(client, renewal, GUARDIAN)
    offer(client, 3, "2031-06-01", binding=first)
    return first


def test_future_accepted_renewal_is_the_comparison_before_and_after_rollover(client, after_renewal, monkeypatch):
    monkeypatch.setattr(tba, "date", frozen(date(2031, 4, 30)))
    before, = workspace(client, TRAINER)
    assert [(v["version"], v["status"]) for v in before["versions"]] == [(1, "accepted"), (2, "accepted"), (3, "pending")]
    renewal = before["versions"][1]
    assert renewal["price_cents"] == 24000 and renewal["allowance_count"] == 4
    assert before.get("current_version") == 2
    monkeypatch.setattr(tba, "date", frozen(date(2031, 5, 1)))
    after, = workspace(client, TRAINER)
    assert after["revision"] == before["revision"] and after["current_version"] == before["current_version"]
    assert withdraw(client, before, version=3).status_code == 200


@pytest.mark.parametrize("surface", ["offer", "decision"])
def test_withheld_future_comparison_retains_visible_history_and_refuses_withdrawal(client, db, after_renewal, surface):
    reviewed, = workspace(client, TRAINER)
    revoke_link(client)
    row, = workspace(client, TRAINER)
    assert row["versions"] == [reviewed["versions"][0], reviewed["versions"][2]]
    assert row["revision"] == reviewed["revision"]
    if surface == "offer":
        assert not row.get("can_withdraw_proposal")
        assert "current_version" not in row
    else:
        before = db[tba.AGREEMENTS].find_one({"id": row["id"]})
        denied = withdraw(client, reviewed, version=3)
        assert denied.status_code in (403, 404, 409)
        assert db[tba.AGREEMENTS].find_one({"id": row["id"]}) == before
        assert receipt(client).status_code == 404


@pytest.mark.parametrize("comparison", [{}, {"comparison_version": None}, {"comparison_version": 1}],
                         ids=["missing", "null", "older"])
def test_only_the_reviewed_predecessor_can_settle_the_pending_proposal(client, db, after_renewal, comparison):
    row, = workspace(client, TRAINER)
    before = db[tba.AGREEMENTS].find_one({"id": row["id"]})
    path = f"{ROOT}/agreements/{row['id']}/withdraw"
    command = {"request_id": KEY, "version": 3, "revision": row["revision"], "confirmed": True}
    refused = client.post(path, headers=h(TRAINER), json={**command, **comparison})
    if comparison:
        assert refused.status_code == 409, refused.text
    else:
        assert refused.status_code in (409, 422), refused.text
    assert db[tba.AGREEMENTS].find_one({"id": row["id"]}) == before
    assert receipt(client).status_code == 404
    confirmed = client.post(path, headers=h(TRAINER), json={**command, "comparison_version": 2})
    assert confirmed.status_code == 200, confirmed.text


def test_exact_receipt_preserves_original_comparison_after_later_acceptance(client, db, after_renewal, monkeypatch):
    reviewed, = workspace(client, TRAINER)
    original = ok(withdraw(client, reviewed, version=3))
    later = offer(client, 4, "2031-07-01", binding=after_renewal)
    accept(client, later, PAYER)
    monkeypatch.setattr(tba, "date", frozen(date(2031, 7, 2)))
    before = db[tba.AGREEMENTS].find_one({"id": reviewed["id"]})
    assert [v["status"] for v in before["versions"]] == ["accepted", "accepted", "withdrawn", "accepted"]
    assert ok(withdraw(client, reviewed, version=3)) == original == ok(receipt(client))
    reused = withdraw(client, reviewed, version=3, comparison_version=4)
    assert reused.status_code == 409
    assert db[tba.AGREEMENTS].find_one({"id": reviewed["id"]}) == before
    assert db[tba.RECEIPTS].count_documents({"request_id": KEY, "agreement_id": reviewed["id"]}) == 1


def test_expired_renewal_guardian_preserves_issuer_history_without_authorizing_comparison(client, db, after_renewal):
    before, = workspace(client, TRAINER)
    assert before.get("can_withdraw_proposal")
    changed = db.guardian_links.update_one({"id": "gl", "status": "active"},
                                           {"$set": {"expires_at": "2000-01-01T00:00:00Z"}})
    assert changed.modified_count == 1
    after, = workspace(client, TRAINER)
    assert after["revision"] == before["revision"] and after["versions"] == before["versions"]
    assert not after.get("can_withdraw_proposal")
    assert "current_version" not in after
