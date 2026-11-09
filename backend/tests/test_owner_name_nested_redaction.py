"""FD-27 owner_identity covers the owner's name wherever the horse carries it (found by Providers on #1325, 9 Nov 2026).

The owner sets the emergency veterinary authorization (PUT /horses/{id}/emergency-authorization, owner-only), and the
authorization stores who set it: their name. A provider on a share whose owner withheld owner identity must not read
that name, on the horse (GET /horses/{id}, core/provider_access.provider_horse_view) or on the authorization itself
(GET /horses/{id}/emergency-authorization, whose horse require_provider_horse_access has already redacted). Both read
core/horse_ledger_grants.redact_horse, which now drops it. The authorization's terms stay: the vet needs them. No
switch: this closes a gap. Real application, normal JWT, test DB; the provider screen contract's world.
"""
import pytest

from core import horse_ledger_grants as hlg
from test_provider_visits_screen_contract import BARN, OWNER, VET, h, seed

NAME = "Olive Owner"


def _shared_horse(db, redactions):
    db.horses.insert_one({"id": "pvs-h9", "barn_id": BARN, "name": "Willow", "owner_id": OWNER,
                          "emergency_vet_authorization": {"authorized": True, "max_amount": 1500, "call_owner_first": True,
                                                          "updated_at": "2026-11-01T10:00:00+00:00",
                                                          "updated_by_user_id": OWNER, "updated_by_name": NAME}})
    db.horse_access_grants.insert_one({
        "id": "pvs-g9", "barn_id": BARN, "horse_id": "pvs-h9", "grant_type": "ledger_view", "category": "provider",
        "grantee_user_id": VET, "granted_by_user_id": OWNER, "granted_by_role": "owner", "status": "active",
        "scope": ["read"], "redactions": redactions, "ends_at": None,
        "starts_at": "2026-01-01T00:00:00+00:00", "created_at": "2026-01-01T00:00:00+00:00"})


@pytest.mark.parametrize("redactions,shown", [(["owner_identity"], False), ([], True)])
def test_a_provider_reads_the_owners_name_on_the_authorization_only_if_owner_identity_is_shared(
        client, isolated_app_database, redactions, shown):
    db = isolated_app_database
    seed(db)
    _shared_horse(db, redactions)
    horse = client.get("/api/horses/pvs-h9", headers=h(VET))
    assert horse.status_code == 200, horse.text
    auth_on_horse = horse.json()["emergency_vet_authorization"]
    assert auth_on_horse["authorized"] is True and auth_on_horse["max_amount"] == 1500   # the terms stay
    assert (auth_on_horse.get("updated_by_name") == NAME) is shown
    view = client.get("/api/horses/pvs-h9/emergency-authorization", headers=h(VET))
    assert view.status_code == 200, view.text
    assert view.json()["authorized"] is True and view.json()["viewer"] == "provider"
    assert (view.json()["updated_by_name"] == NAME) is shown
    assert (NAME in view.text) is shown and (NAME in horse.text) is shown
    listed = client.get("/api/horses", headers=h(VET))   # the provider's horse list reads the same way
    assert listed.status_code == 200, listed.text
    [row] = [r for r in listed.json() if r["id"] == "pvs-h9"]
    assert (NAME in str(row)) is shown


def test_the_owner_still_reads_their_own_name(client, isolated_app_database):
    db = isolated_app_database
    seed(db)
    _shared_horse(db, ["owner_identity"])
    view = client.get("/api/horses/pvs-h9/emergency-authorization", headers=h(OWNER))
    assert view.status_code == 200, view.text
    assert view.json()["updated_by_name"] == NAME


def test_the_listed_redacted_fields_are_unchanged():
    """The nested name rides on owner_identity without a new listed field: the access panel's "Hidden from them" list
    and every reviewed share's projection read as before."""
    assert "emergency_vet_authorization" not in hlg.redacted_fields(["owner_identity"])
    assert hlg.redact_horse({"emergency_vet_authorization": {"authorized": False, "updated_by_name": NAME}}, ["owner_identity"]) \
        == {"emergency_vet_authorization": {"authorized": False}}
    assert hlg.redact_horse({"emergency_vet_authorization": "not a dict"}, ["owner_identity"]) == \
        {"emergency_vet_authorization": "not a dict"}


def test_nested_redactions_name_real_redactions_and_never_change_the_row_they_read():
    assert set(hlg.NESTED_REDACTIONS) <= set(hlg.REDACTIONS)
    stored = {"emergency_vet_authorization": {"authorized": True, "updated_by_name": NAME}, "owner_name": NAME}
    once = hlg.redact_horse(stored, ["owner_identity", "billing_identity"])
    assert once == {"emergency_vet_authorization": {"authorized": True}}
    assert stored == {"emergency_vet_authorization": {"authorized": True, "updated_by_name": NAME}, "owner_name": NAME}
    assert hlg.redact_horse(once, ["owner_identity"]) == once
