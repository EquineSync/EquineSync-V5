"""Lead ruling, 9 Nov 2026 (no switch): "a share never hands its recipient an account id" covers a provider's own horse
reads too (core/provider_access.provider_horse_view, GET /horses and GET /horses/{id}). A provider receives the horse
without the trainer's id, the owners' ids (whatever the owner_identity redaction; owners' names still follow it), any
guardian's, whoever listed it, or any other *_user_id(s) or user_id(s) key at any depth. That holds for a provider on
an FD-27 provider share and for one the barn assigned. Real application, normal JWT, test DB; the screen contract's world."""
import pytest

from test_provider_visits_screen_contract import BARN, OWNER, VET, h, seed

MINOR = "pvs-minor"
STRIPPED = {
    "trainer_id": "pvs-trainer", "owner_id": OWNER, "primary_owner_id": OWNER, "secondary_owner_ids": [MINOR],
    "owner_user_ids": [OWNER, MINOR], "guardian_user_id": "pvs-guardian", "guardian_user_ids": ["pvs-guardian"],
    "pending_owner_id": "pvs-incoming", "rider_id": "pvs-rider",
    # the barn's command records, as recurring_charges board_move and finance_editor_commands.proven_update write them
    "editor_proofs": [{"request_id": "pvs-r1", "actor_id": "pvs-manager", "adapter": "recurring_charges",
                       "action": "board_move", "base_version": None, "source_version": None}],
    "board_move_command": {"id": "pvs-m1", "actor_id": "pvs-manager", "state": "pending",
                           "intent": {"id": "pvs-m1", "owner_id": OWNER, "recorded_by": "pvs-manager"}},
}


def _shared_horse(db, redactions):
    """A horse the vet reaches only through the owner's FD-27 provider share."""
    db.horses.insert_one({"id": "pvs-h4", "barn_id": BARN, "name": "Willow", "owner_name": "Olive Owner", **STRIPPED,
                          "listing": {"state": "for_sale", "set_by_user_id": OWNER, "set_by_role": "owner"},
                          "care_note": {"by": {"user_id": "pvs-staff"}, "text": "Kept"},
                          "history": [{"by_user_id": "pvs-farrier", "what": "Shod"}]})
    db.horse_access_grants.insert_one({
        "id": "pvs-g4", "barn_id": BARN, "horse_id": "pvs-h4", "grant_type": "ledger_view", "category": "provider",
        "grantee_user_id": VET, "granted_by_user_id": OWNER, "granted_by_role": "owner", "status": "active",
        "scope": ["read"], "redactions": redactions, "ends_at": None,
        "starts_at": "2026-01-01T00:00:00+00:00", "created_at": "2026-01-01T00:00:00+00:00"})


def _read(client, horse_id):
    one = client.get(f"/api/horses/{horse_id}", headers=h(VET))
    assert one.status_code == 200, one.text
    [listed] = [r for r in client.get("/api/horses", headers=h(VET)).json() if r["id"] == horse_id]
    return one.json(), listed


@pytest.mark.parametrize("redactions", [[], ["owner_identity"]])
def test_a_provider_share_hands_the_vet_no_account_id_whatever_the_redaction(client, isolated_app_database, redactions):
    db = isolated_app_database
    seed(db)
    _shared_horse(db, redactions)
    for horse in _read(client, "pvs-h4"):
        assert not set(STRIPPED) & set(horse)
        assert horse["listing"] == {"state": "for_sale", "set_by_role": "owner"} and horse["care_note"] == {"by": {}, "text": "Kept"}
        assert horse["history"] == [{"what": "Shod"}]
        for person in (OWNER, MINOR, "pvs-trainer", "pvs-guardian", "pvs-staff", "pvs-farrier", "pvs-incoming", "pvs-rider",
                       "pvs-manager"):
            assert person not in str(horse), person
        assert horse["name"] == "Willow"
        # the owner's name follows the owner_identity redaction exactly as before
        assert ("owner_name" in horse) is (not redactions)


@pytest.mark.parametrize("field", sorted(STRIPPED) + ["listing.set_by_user_id", "nested user_id", "user id in a list"])
def test_each_account_id_field_is_left_out(client, isolated_app_database, field):
    db = isolated_app_database
    seed(db)
    _shared_horse(db, [])
    for horse in _read(client, "pvs-h4"):
        if field == "listing.set_by_user_id":
            assert "set_by_user_id" not in horse["listing"]
        elif field == "nested user_id":
            assert "user_id" not in horse["care_note"]["by"]
        elif field == "user id in a list":
            assert "by_user_id" not in horse["history"][0]
        else:
            assert field not in horse


def test_a_provider_the_barn_assigned_receives_no_account_id_either(client, isolated_app_database):
    db = isolated_app_database
    seed(db)
    db.horses.update_one({"id": "pvs-h1"}, {"$set": {**STRIPPED, "owner_name": "Olive Owner",
                                                     "listing": {"state": "for_sale", "set_by_user_id": OWNER},
                                                     "history": [{"by_user_id": "pvs-farrier", "what": "Shod"}]}})
    for horse in _read(client, "pvs-h1"):
        assert not set(STRIPPED) & set(horse) and horse["name"] == "Bella" and horse["owner_name"] == "Olive Owner"
        assert horse["listing"] == {"state": "for_sale"} and horse["history"] == [{"what": "Shod"}]
        for person in (OWNER, MINOR, "pvs-trainer", "pvs-guardian", "pvs-farrier", "pvs-incoming", "pvs-rider",
                       "pvs-manager"):
            assert person not in str(horse), person
