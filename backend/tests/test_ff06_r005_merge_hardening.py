"""FF-06-R005: a duplicate reconcile is all or nothing, and a merged profile is never edited afterwards.

- The merge row, the source marked merged and the lifecycle event commit together in one transaction; a failure
  between them leaves the source a live profile and no merge recorded.
- One applied merge per source (a unique index), so a second merge of the same source is refused.
- A merged profile refuses a PATCH, a correction and a passport write (409 horse_merged).
In-process, on the real app and its database (a replica set: the merge is a transaction)."""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "barn_r005"


def _headers(user_id: str, role: str):
    return {"Authorization": f"Bearer {create_token(user_id, role, BARN)}"}


def _seed(db):
    db.barns.insert_one({"id": BARN, "name": "R005 Barn", "status": "active"})
    db.users.insert_one({"id": "r005_admin", "email": "r005_admin@example.test", "full_name": "Ada Admin",
                         "role": "admin", "barn_id": BARN, "email_verified": True, "account_status": "active",
                         "role_status": "active"})
    db.horses.insert_many([
        {"id": "h_main", "barn_id": BARN, "name": "Comet", "status": "active"},
        {"id": "h_dup", "barn_id": BARN, "name": "comet", "status": "active"},
        {"id": "h_third", "barn_id": BARN, "name": "Comet II", "status": "active"},
    ])


def test_a_merge_records_all_three_together_and_the_merged_profile_is_then_read_only(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    admin = _headers("r005_admin", "admin")
    done = client.post("/api/horses/h_main/merge", headers=admin, json={"source_horse_id": "h_dup", "reason": "Entered twice"})
    assert done.status_code == 200, done.text
    assert db.horses.find_one({"id": "h_dup"})["lifecycle_state"] == "merged"
    assert db.horse_merges.count_documents({"source_horse_id": "h_dup", "status": "applied"}) == 1
    assert db.horse_lifecycle_events.count_documents({"event_type": "horse.merge_applied", "horse_id": "h_main"}) == 1
    # The same source into another horse: refused, nothing more recorded.
    again = client.post("/api/horses/h_third/merge", headers=admin, json={"source_horse_id": "h_dup", "reason": "Again"})
    assert again.status_code == 409
    assert db.horse_merges.count_documents({"source_horse_id": "h_dup"}) == 1
    # The merged profile keeps its record as it was.
    for method, path, body in (
            ("PATCH", "/api/horses/h_dup", {"color": "Bay"}),
            ("POST", "/api/horses/h_dup/corrections", {"reason": "Checked", "updates": {"breed": "Arabian"}}),
            ("POST", "/api/horses/h_dup/passport", {"passport_number": "P-1"})):
        refused = client.request(method, path, headers=admin, json=body)
        assert refused.status_code == 409, (path, refused.text)
        assert refused.json()["detail"]["code"] == "horse_merged"
    dup = db.horses.find_one({"id": "h_dup"})
    assert "color" not in dup and "breed" not in dup
    assert db.horse_passports.count_documents({"horse_id": "h_dup"}) == 0
    assert db.horse_corrections.count_documents({"horse_id": "h_dup"}) == 0


def test_a_merge_that_fails_part_way_records_nothing_and_leaves_the_source_live(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    admin = _headers("r005_admin", "admin")
    # A leftover "applied" merge row for the source (as the old two-step write could leave) makes the insert fail
    # inside the transaction: the source must not be marked merged, and no event is written.
    db.horse_merges.create_index([("source_horse_id", 1)], unique=True, name="horse_merges_source_once",
                                 partialFilterExpression={"status": "applied"})
    db.horse_merges.insert_one({"id": "m_orphan", "barn_id": BARN, "source_horse_id": "h_dup",
                                "target_horse_id": "h_third", "status": "applied"})
    refused = client.post("/api/horses/h_main/merge", headers=admin, json={"source_horse_id": "h_dup", "reason": "Twice"})
    assert refused.status_code == 409, refused.text
    assert db.horses.find_one({"id": "h_dup"}).get("lifecycle_state") != "merged"
    assert db.horse_lifecycle_events.count_documents({"event_type": "horse.merge_applied"}) == 0
    assert db.horse_merges.count_documents({"source_horse_id": "h_dup"}) == 1   # only the leftover
    # A live profile still takes an edit.
    assert client.patch("/api/horses/h_dup", headers=admin, json={"color": "Grey"}).status_code == 200



def test_crossed_merges_cannot_both_land(client, isolated_app_database):
    """S into T and T into S: the transaction writes both horses, so the second finds its target merged."""
    db = isolated_app_database
    _seed(db)
    admin = _headers("r005_admin", "admin")
    first = client.post("/api/horses/h_main/merge", headers=admin, json={"source_horse_id": "h_dup", "reason": "One way"})
    assert first.status_code == 200, first.text
    second = client.post("/api/horses/h_dup/merge", headers=admin, json={"source_horse_id": "h_main", "reason": "Other way"})
    assert second.status_code == 409
    assert db.horses.find_one({"id": "h_main"}).get("lifecycle_state") != "merged"
    # A chain onto a merged profile is refused too.
    chained = client.post("/api/horses/h_dup/merge", headers=admin, json={"source_horse_id": "h_third", "reason": "Chain"})
    assert chained.status_code == 409 and db.horses.find_one({"id": "h_third"}).get("lifecycle_state") != "merged"


def _merge(client, reason="Entered twice"):
    return client.post("/api/horses/h_main/merge", json={"source_horse_id": "h_dup", "reason": reason}, headers=_headers("r005_admin", "admin"))


def _owners(db, keep, dup):
    if keep:
        db.horses.update_one({"id": "h_main"}, {"$set": keep})
    if dup:
        db.horses.update_one({"id": "h_dup"}, {"$set": dup})


@pytest.mark.parametrize("features", ["locations", ""])
def test_c91_two_profiles_naming_different_owners_are_not_merged(client, isolated_app_database, monkeypatch, features):
    monkeypatch.setenv("FACILITY_FEATURES", features)
    db = isolated_app_database
    _seed(db)
    _owners(db, {"owner_id": "person_a"}, {"owner_id": "person_b"})
    refused = _merge(client)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "horse_merge_owners_differ"
    assert db.horses.find_one({"id": "h_dup"}).get("lifecycle_state") != "merged"
    assert db.horse_merges.count_documents({}) == 0


@pytest.mark.parametrize("keep,dup", [
    ({"owner_id": "person_a"}, {"owner_id": "person_a"}),                               # the same owner
    ({"owner_id": "person_a"}, {"primary_owner_id": "person_a"}),                       # by another field
    ({"owner_id": "person_a", "secondary_owner_ids": ["person_b"]},
     {"owner_user_ids": ["person_b"], "primary_owner_id": "person_a"}),                 # the same co-owners
    ({"owner_id": "person_a"}, {}),                                                     # nobody on one side is no dispute
    ({}, {"owner_id": "person_b"}),
])
def test_c91_the_same_owners_or_none_on_one_side_merge(client, isolated_app_database, keep, dup):
    db = isolated_app_database
    _seed(db)
    _owners(db, keep, dup)
    assert _merge(client).status_code == 200


def test_c91_an_owner_only_on_one_side_of_a_co_ownership_is_a_difference(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _owners(db, {"owner_id": "person_a", "secondary_owner_ids": ["person_b"]}, {"owner_id": "person_a"})
    assert _merge(client).status_code == 409


def test_c91_the_panel_is_refused_before_a_receipt_so_its_form_stays_free(client, isolated_app_database):
    from core.editor_commands import COLLECTION as COMMAND_RECEIPTS
    from core.recovery_care_editors import SOURCE_VERSION
    db = isolated_app_database
    _seed(db)
    _owners(db, {"owner_id": "person_a"}, {"owner_id": "person_b"})
    admin = _headers("r005_admin", "admin")
    source = client.get("/api/editor-sources/care_editor_reconcile", headers=admin, params={"subject_id": "h_main"})
    assert source.status_code == 200, source.text
    body = {"request_id": "r005-owners-differ", "context": {"subject_id": "h_main", "record_id": None, "source_version": SOURCE_VERSION},
            "base_version": source.json()["source_version"], "data": {"source_horse_id": "h_dup", "reason": "Entered twice"}}
    refused = client.post("/api/editor-commands/care_editor_reconcile/merge", headers=admin, json=body)
    assert refused.status_code == 409, refused.text
    assert "different owners" in str(refused.json()["detail"])   # the person is told why
    assert db[COMMAND_RECEIPTS].count_documents({}) == 0


def test_c91_one_person_entered_as_a_record_and_by_account_is_one_owner(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.owners.insert_one({"id": "rec-jane", "barn_id": BARN, "name": "Jane", "user_id": "person_jane"})
    _owners(db, {"primary_owner_id": "rec-jane"}, {"owner_id": "person_jane"})
    assert _merge(client).status_code == 200


def test_c91_a_record_with_nobody_linked_stands_for_itself(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.owners.insert_one({"id": "rec-new", "barn_id": BARN, "name": "New"})
    _owners(db, {"primary_owner_id": "rec-new"}, {"owner_id": "person_jane"})
    assert _merge(client).status_code == 409
