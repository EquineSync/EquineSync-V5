"""C81: the preview says what a merge would move, leave and refuse, and writes nothing."""
from __future__ import annotations

import pytest

from core import hlc_features
from core.auth import create_token

BARN = "barn_c81"
URL = "/api/horses/h_main/merge-preview?source_horse_id=h_dup"


def _headers(uid="c81_admin", role="admin", barn=BARN):
    return {"Authorization": f"Bearer {create_token(uid, role, barn)}"}


@pytest.fixture(autouse=True)
def switched_on(monkeypatch):
    monkeypatch.setenv(hlc_features.ENV_VAR, "merge_moves_records")


def _seed(db):
    db.barns.insert_one({"id": BARN, "name": "C81 Barn", "status": "active"})
    db.users.insert_many([{"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN, "email_verified": True,
                           "account_status": "active", "role_status": "active"} for uid, role in (("c81_admin", "admin"), ("c81_trainer", "trainer"))])
    db.horses.insert_many([{"id": "h_main", "barn_id": BARN, "name": "Comet", "breed": "Morgan", "status": "active"},
                           {"id": "h_dup", "barn_id": BARN, "name": "comet", "breed": "Arabian", "status": "active"}])


def _preview(client):
    response = client.get(URL, headers=_headers())
    assert response.status_code == 200, response.text
    return response.json()


def test_it_counts_what_moves_by_every_kind_of_field_and_only_in_this_barn(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.medications.insert_one({"id": "m1", "barn_id": BARN, "horse_id": "h_dup", "name": "Bute"})
    db.medications.insert_one({"id": "m2", "barn_id": "barn_before", "horse_id": "h_dup", "name": "Bute"})
    db.tasks.insert_one({"id": "t1", "barn_id": BARN, "linked_horse_ids": ["h_dup", "other"]})
    db.care_group_visits.insert_one({"id": "v1", "barn_id": BARN, "roster": [{"horse_id": "h_dup"}]})
    db.training_plans.insert_one({"id": "p1", "barn_id": BARN, "data": {"horse_id": "h_dup"}})
    db.horse_documents.insert_one({"id": "d1", "barn_id": BARN, "horse_id": "h_dup"})
    db.horse_equipment.insert_one({"id": "e1", "barn_id": BARN, "horse_id": "h_dup"})
    picture = _preview(client)
    assert picture["moves"] == {"care": 2, "work": 2, "documents": 1, "equipment": 1}   # m2 is at another barn
    assert picture["refused"] == []
    assert picture["differences"] == ["name", "breed"]
    assert db.medications.find_one({"id": "m1"})["horse_id"] == "h_dup"   # read only


@pytest.mark.parametrize("collection,row,code", [
    ("horse_access_grants", {"barn_id": BARN, "horse_id": "h_dup", "grant_type": "lessee", "status": "active"}, "open_horse_access_grants"),
    ("horse_access_grants", {"barn_id": BARN, "horse_id": "h_dup", "grant_type": "lessee", "status": "pending"}, "open_horse_access_grants"),
    ("horse_access_grants", {"barn_id": BARN, "horse_id": "h_dup", "status": "held_for_new_owner_review"}, "open_horse_access_grants"),
    ("horse_transfer_requests", {"source_barn_id": BARN, "horse_id": "h_dup", "status": "pending_acceptance"}, "open_horse_transfer_requests"),
    ("horse_transfer_requests", {"source_barn_id": BARN, "horse_id": "h_dup", "status": "accepted", "continuity": {"state": "held"}}, "open_horse_transfer_requests"),
    ("horse_move_requests", {"source_barn_id": BARN, "horse_id": "h_dup", "status": "awaiting_destination"}, "open_horse_move_requests"),
    ("horse_stays", {"barn_id": BARN, "horse_id": "h_dup", "status": "open"}, "open_horse_stays"),
    ("trainer_horse_grants", {"barn_id": BARN, "horse_id": "h_dup", "active": True}, "open_trainer_horse_grants"),
    ("horse_provider_assignments", {"barn_id": BARN, "horse_id": "h_dup", "status": "active"}, "open_horse_provider_assignments"),
    ("custodian_removal_requests", {"barn_id": BARN, "horse_id": "h_dup", "status": "pending_owner_approval"}, "open_custodian_removal_requests"),
    ("safety_stops", {"barn_id": BARN, "subject_id": "h_dup", "status": "hard_stop"}, "open_safety_stops"),
    # FF-06-R007: a change request waiting for the owner could never be decided or withdrawn once merged away.
    ("horse_identity_requests", {"barn_id": BARN, "horse_id": "h_dup", "status": "pending"}, "open_horse_identity_requests"),
])
def test_authority_and_open_processes_on_the_duplicate_refuse_and_the_merge_is_stopped(client, isolated_app_database, collection, row, code):
    db = isolated_app_database
    _seed(db)
    db[collection].insert_one({"id": "x", **row})
    assert code in [r["code"] for r in _preview(client)["refused"]]
    merge = client.post("/api/horses/h_main/merge", json={"source_horse_id": "h_dup", "reason": "Twice"}, headers=_headers())
    assert merge.status_code == 409 and merge.json()["detail"]["code"] == "horse_merge_refused"
    assert db.horses.find_one({"id": "h_dup"}).get("lifecycle_state") != "merged"


def test_a_finished_process_doesnt_refuse(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.horse_stays.insert_one({"id": "x", "barn_id": BARN, "horse_id": "h_dup", "status": "closed"})
    db.horse_access_grants.insert_one({"id": "y", "barn_id": BARN, "horse_id": "h_dup", "grant_type": "lessee", "status": "revoked"})
    db.horse_transfer_requests.insert_one({"id": "z", "source_barn_id": BARN, "horse_id": "h_dup", "status": "accepted", "continuity": {"state": "completed"}})
    db.horse_transfer_requests.insert_one({"id": "w", "source_barn_id": BARN, "horse_id": "h_dup", "status": "canceled"})
    assert _preview(client)["refused"] == []


def test_finished_work_is_evidence_and_doesnt_count_as_moving(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.tasks.insert_many([{"id": "open", "barn_id": BARN, "linked_horse_ids": ["h_dup"], "status": "pending"},
                          {"id": "done", "barn_id": BARN, "linked_horse_ids": ["h_dup"], "status": "completed"}])
    db.lessons.insert_many([{"id": "past", "barn_id": BARN, "horse_id": "h_dup", "completed": True}, {"id": "off", "barn_id": BARN, "horse_id": "h_dup", "cancelled": True}])
    db.feed_tasks.insert_one({"id": "fed", "barn_id": BARN, "horse_id": "h_dup", "completed": True})
    assert _preview(client)["moves"] == {"work": 1}


def test_rows_with_no_barn_and_list_fields_are_counted(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.recurring_orders.insert_one({"id": "o", "horse_id": "h_dup"})
    db.private_document_share_links.insert_one({"id": "l", "horse_id": "h_dup"})
    db.community_help_reports.insert_one({"id": "c", "barn_id": BARN, "linked_horse_ids": ["h_dup"]})
    db.provider_visits.insert_one({"id": "v", "barn_id": BARN, "horse_ids": ["h_dup"]})
    picture = _preview(client)
    assert picture["moves"] == {"equipment": 1, "documents": 1, "work": 1} and picture["stays"] == {"provider_visits": 1}


def test_different_owners_and_clinical_clashes_are_named(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.horses.update_one({"id": "h_main"}, {"$set": {"owner_id": "a"}})
    db.horses.update_one({"id": "h_dup"}, {"$set": {"owner_id": "b"}})
    for horse in ("h_main", "h_dup"):
        db.stall_rest_orders.insert_one({"id": f"s-{horse}", "barn_id": BARN, "horse_id": horse, "ended_at": None})
        db.medications.insert_one({"id": f"m-{horse}", "barn_id": BARN, "horse_id": horse, "name": "Bute ", "status": "active"})
        db.horse_care_profiles.insert_one({"id": f"c-{horse}", "barn_id": BARN, "horse_id": horse})
    picture = _preview(client)
    assert {"owners_differ", "both_stall_rest_orders"} <= {r["code"] for r in picture["refused"]}
    assert picture["kept_as_they_are"] == ["horse_care_profiles"] and picture["same_medications"] == ["bute"]


def test_running_money_and_evidence_are_said_to_stay(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.recurring_charges.insert_one({"id": "r", "barn_id": BARN, "horse_id": "h_dup"})
    db.provider_service_plans.insert_one({"id": "p", "barn_id": BARN, "subject_id": "h_dup"})
    db.invoices.insert_one({"id": "i", "barn_id": BARN, "horse_id": "h_dup"})
    picture = _preview(client)
    assert picture["running_money"] == {"recurring_charges": 1, "provider_service_plans": 1} and picture["stays"] == {"invoices": 1}


def test_a_visit_naming_several_horses_counts_and_an_older_transfer_reads_from_the_horse(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.vet_records.insert_one({"id": "v", "barn_id": BARN, "horse_id": "h_other", "horse_ids": ["h_other", "h_dup"]})
    assert _preview(client)["moves"] == {"care": 1}
    db.horses.update_one({"id": "h_dup"}, {"$set": {"transfer_state": "pending"}})
    assert "open_transfer_state" in [r["code"] for r in _preview(client)["refused"]]
    db.horses.update_one({"id": "h_dup"}, {"$set": {"transfer_state": "completed"}})
    assert _preview(client)["refused"] == []


def test_the_version_changes_with_the_picture(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    first = _preview(client)["version"]
    assert _preview(client)["version"] == first
    db.medications.insert_one({"id": "m", "barn_id": BARN, "horse_id": "h_dup"})
    assert _preview(client)["version"] != first


def test_who_can_read_it(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    assert client.get(URL, headers=_headers("c81_trainer", "trainer")).status_code == 403
    db.horses.update_one({"id": "h_dup"}, {"$set": {"lifecycle_state": "merged"}})
    assert client.get(URL, headers=_headers()).status_code == 409
    monkeypatch.delenv(hlc_features.ENV_VAR, raising=False)
    assert client.get(URL, headers=_headers()).status_code == 404
