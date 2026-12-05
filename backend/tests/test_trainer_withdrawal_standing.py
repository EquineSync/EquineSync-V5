"""Standing billing restrictions on the withdrawal-specific action and reads."""
import pytest

from core import trainer_billing_authority as tba
from .test_lesson_booking_requests import db, h, ok
from .test_trainer_proposal_withdrawal import TRAINER, withdraw, workspace
from .test_trainer_withdrawal_reconciliation import KEY, receipt
from .test_trainer_withdrawal_visibility import GUARDIAN, discover, first, replacement


def restrict(client, field, value):
    result = ok(client.post("/api/student-profiles/s_m/guardian-links/gl/restrict", headers=h("manager_br"),
                            json={field: [value], "reason": "Synthetic standing authority review"}))
    assert result["link"][field] == [value]
    assert result["link"]["status"] == "active" and not result["link"]["disputed"]


@pytest.mark.parametrize("field,value", [("restricted_scopes", "BILLING_PAYMENT"),
                                         ("restricted_workflows", "payment")], ids=["scope", "workflow"])
def test_billing_restriction_refuses_a_new_decision(client, db, replacement, field, value):
    before = db[tba.AGREEMENTS].find_one({"id": replacement["id"]})
    restrict(client, field, value)
    pending, = workspace(client, GUARDIAN)
    assert pending["versions"] == [replacement["versions"][1]]
    result = withdraw(client, replacement)
    assert result.status_code in (403, 404, 409), result.text
    assert db[tba.AGREEMENTS].find_one({"id": replacement["id"]}) == before
    assert not db[tba.RECEIPTS].find_one({"agreement_id": replacement["id"], "request_id": KEY})


@pytest.mark.parametrize("surface", ["receipt", "discover", "payer"])
def test_saved_decision_is_private_after_billing_restriction(client, db, replacement, surface):
    ok(withdraw(client, replacement))
    assert discover(client, GUARDIAN) and ok(receipt(client))["state"] == "complete"
    visible, = workspace(client, GUARDIAN)
    assert [v["version"] for v in visible["versions"]] == [2]
    before = db[tba.AGREEMENTS].find_one({"id": replacement["id"]})
    restrict(client, "restricted_workflows", "payment")
    if surface == "receipt":
        result = receipt(client)
        assert result.status_code in (403, 404, 409)
        assert "state" not in result.json() and visible["versions"][0]["reviewed_terms"] not in result.text
    elif surface == "discover":
        assert not discover(client, GUARDIAN)
    else:
        assert workspace(client, GUARDIAN) == []
    assert db[tba.AGREEMENTS].find_one({"id": replacement["id"]}) == before


@pytest.mark.parametrize("field,value", [("restricted_scopes", "COMMUNICATION"),
                                         ("restricted_workflows", "messaging")], ids=["scope", "workflow"])
def test_unrelated_restriction_allows_withdrawal_and_only_named_payer_terms(client, replacement, field, value):
    restrict(client, field, value)
    assert workspace(client, TRAINER)[0].get("can_withdraw_proposal")
    decision = withdraw(client, replacement)
    assert decision.status_code == 200, decision.text
    assert ok(receipt(client)) == decision.json() and discover(client, GUARDIAN)
    row, = workspace(client, GUARDIAN)
    assert [(v["version"], v["status"]) for v in row["versions"]] == [(2, "withdrawn")]


def test_expired_pending_guardian_preserves_issuer_history_without_withdrawal_offer(client, db, replacement):
    changed = db.guardian_links.update_one({"id": "gl", "status": "active"},
                                           {"$set": {"expires_at": "2000-01-01T00:00:00Z"}})
    assert changed.modified_count == 1
    row, = workspace(client, TRAINER)
    assert row["versions"] == replacement["versions"] and row["revision"] == replacement["revision"]
    assert not row.get("can_withdraw_proposal")
    assert withdraw(client, replacement).status_code in (403, 404, 409)
