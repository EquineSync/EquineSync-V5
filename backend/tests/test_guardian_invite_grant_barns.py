"""Pending access stays with the issuing barn across moves and legacy primary records."""
import pytest

from core import horse_ledger_grants, leasee_grants
from test_guardian_account_agreements import approved_rider_invitation
from test_guardian_invite_pending_grants import pending_email_grant
from test_invite_barn_binding import _accept


@pytest.mark.parametrize("ledger", [False, True], ids=["lease", "ledger"])
@pytest.mark.parametrize("placement", ["moved", "legacy-primary"])
def test_guarded_invite_scopes_horse_access_to_the_grants_barn(client, isolated_app_database, monkeypatch, ledger, placement):
    db = isolated_app_database
    invite, child_id, _, _ = approved_rider_invitation(client, db, monkeypatch)
    horse, row = pending_email_grant(db, child_id, ledger=ledger)
    grant = {"id": row["id"]}
    if placement == "moved":
        # Facility moves retain the horse id in the destination barn.
        horse.update(barn_id="destination", moved_from_barn_id="primary")
    else:
        # Unstamped original records belong to the primary barn.
        del horse["barn_id"]
        db.horse_access_grants.update_one(grant, {"$unset": {"barn_id": ""}})
    db.horses.insert_one(horse)
    accepted = _accept(client, invite)
    assert accepted.status_code == 200, accepted.text
    saved = db.horse_access_grants.find_one(grant)
    field = horse_ledger_grants.HORSE_FIELD if ledger else leasee_grants.HORSE_FIELD
    association = db.horses.find_one({"id": horse["id"]}).get(field, [])
    if placement == "moved":
        assert saved["status"] == "pending" and saved["grantee_user_id"] is None
        assert child_id not in association
    else:
        assert saved["status"] == "active" and saved["grantee_user_id"] == child_id
        assert association == [child_id]
