"""A provider under review can submit the credential the review checks
(FF-27-R002), and nothing else a pending account was refused changes.

The account-review gate (core/auth.pending_account_blocked) refuses a pending
or rejected marketplace account everywhere outside a short allowlist. The
credential claim joins it: a claim verifies nothing until a reviewer decides.
"""
import pytest

from core.auth import PENDING_REFUSAL, create_token, pending_account_blocked
from test_provider_credentials import BARN, CLAIM, enabled, seed  # noqa: F401  (fixture)

PENDING = "pcred-pending-provider"


def _pending(db, status):
    db.users.insert_one({"id": PENDING, "barn_id": BARN, "role": "service_provider", "full_name": "Pending Provider",
                         "email": PENDING + "@example.invalid", "email_verified": True, "account_status": "active",
                         "role_status": status, "signup_source": "marketplace"})
    return {"Authorization": "Bearer " + create_token(PENDING, "service_provider", BARN), "X-Active-Barn": BARN}


@pytest.mark.parametrize("status", ["pending_review", "rejected"])
def test_a_provider_under_review_can_claim_and_read_its_credentials(client, isolated_app_database, enabled, status):
    h = _pending(seed(isolated_app_database), status)
    r = client.post("/api/service-provider/credentials", headers=h, json=CLAIM)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "pending_review" and r.json()["verification"] is None
    listed = client.get("/api/service-provider/credentials", headers=h)
    assert listed.status_code == 200, listed.text
    withdrawn = client.post(f"/api/service-provider/credentials/{r.json()['id']}/withdraw", headers=h, json={})
    assert withdrawn.status_code == 200, withdrawn.text


def test_other_provider_paths_stay_refused_while_under_review(client, isolated_app_database, enabled):
    h = _pending(seed(isolated_app_database), "pending_review")
    for path in ("/api/service-provider/client-requests", "/api/service-provider/messages"):
        r = client.get(path, headers=h)
        assert r.status_code == 403 and PENDING_REFUSAL in r.text, (path, r.status_code, r.text)


def test_the_allowlist_entry_does_not_open_the_reviewer_routes():
    user = {"role": "service_provider", "role_status": "pending_review"}
    assert not pending_account_blocked(user, "/api/service-provider/credentials")
    assert not pending_account_blocked(user, "/api/service-provider/credentials/abc/withdraw")
    assert pending_account_blocked(user, "/api/admin/provider-credentials")
    assert pending_account_blocked(user, "/api/admin/provider-credentials/abc/decision")
