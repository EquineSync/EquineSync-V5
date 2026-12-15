"""Current effective guardian authority on the withdrawal-specific surfaces."""
import pytest

from core import trainer_billing_authority as tba
from .test_lesson_booking_requests import db, h, ok
from .test_trainer_proposal_withdrawal import ROOT, TRAINER, withdraw, workspace
from .test_trainer_withdrawal_visibility import GUARDIAN, KEY, discover, first, replacement


def set_link_fields(db, fields):
    changed = db.guardian_links.update_one(
        {"id": "gl", "guardian_user_id": GUARDIAN, "student_profile_id": "s_m", "status": "active"},
        {"$set": fields},
    )
    assert changed.modified_count == 1


@pytest.mark.parametrize("fields,allowed", [
    ({"expires_at": "2000-01-01T00:00:00Z"}, False),
    ({"suspended": True}, False),
    ({"expires_at": "2099-01-01T00:00:00Z"}, True),
], ids=["expired", "suspended", "current"])
def test_effective_guardian_authority_at_withdrawal(client, db, replacement, fields, allowed):
    scope = {"id": replacement["id"]}
    before = db[tba.AGREEMENTS].find_one(scope)
    set_link_fields(db, fields)
    response = withdraw(client, replacement)
    if allowed:
        assert response.status_code == 200
        assert workspace(client, GUARDIAN)[0]["versions"][0]["status"] == "withdrawn"
    else:
        assert response.status_code in (403, 404, 409)
        assert db[tba.AGREEMENTS].find_one(scope) == before
        assert db[tba.RECEIPTS].count_documents({"agreement_id": replacement["id"], "request_id": KEY}) == 0


@pytest.mark.parametrize("surface", ["discovery", "workspace", "receipt"])
def test_expiry_after_a_saved_withdrawal_limits_its_readback(client, db, replacement, surface):
    ok(withdraw(client, replacement))
    assert discover(client, GUARDIAN)
    assert workspace(client, GUARDIAN)[0]["versions"][0]["status"] == "withdrawn"
    path = f"{ROOT}/receipts/{KEY}"
    lookup = {"headers": h(TRAINER), "params": {"operation": "withdraw_proposal"}}
    assert ok(client.get(path, **lookup))["state"] == "complete"
    set_link_fields(db, {"expires_at": "2000-01-01T00:00:00Z"})
    if surface == "discovery":
        assert not discover(client, GUARDIAN)
    elif surface == "workspace":
        assert workspace(client, GUARDIAN) == []
    else:
        response = client.get(path, **lookup)
        assert response.status_code in (403, 404, 409)
        assert "state" not in response.json()
