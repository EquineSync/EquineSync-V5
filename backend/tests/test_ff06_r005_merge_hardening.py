"""FF-06-R005: a duplicate reconcile is all or nothing, and a merged profile is never edited afterwards.

- The merge row, the source marked merged and the lifecycle event commit together in one transaction; a failure
  between them leaves the source a live profile and no merge recorded.
- One applied merge per source (a unique index), so a second merge of the same source is refused.
- A merged profile refuses a PATCH, a correction and a passport write (409 horse_merged).
In-process, on the real app and its database (a replica set: the merge is a transaction)."""
from __future__ import annotations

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
