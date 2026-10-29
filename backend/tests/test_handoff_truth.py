"""FF-22-R004/R005: a handoff links only to real work in its barn, and the
person handing off does not review their own handoff. Real app and MongoDB."""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "barn_ho"
USERS = {"mgr1_ho": "barn_manager", "mgr2_ho": "barn_manager", "groom_ho": "groom"}


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}", "Content-Type": "application/json"}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Handoff Barn", "status": "active"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active"})
    db.tasks.insert_many([{"id": "task_a", "barn_id": BARN, "tenant_id": "default", "title": "Night check"},
                          {"id": "task_foreign", "barn_id": "barn_other", "tenant_id": "default", "title": "Elsewhere"}])
    db.task_completions.insert_one({"id": "comp_a", "task_id": "task_a"})
    return db


def handoff(**extra):
    return {"data": {"shift_date": "2026-10-25", "outgoing_staff_user_id": "mgr1_ho", "incoming_staff_user_id": "groom_ho",
                     "summary": "Night shift handoff", "status": "submitted", **extra}}


ROOT = "/api/feature-modules/handoff-reports/records"


def test_links_must_be_real_work_in_this_barn(client, db):
    assert client.post(ROOT, headers=h("mgr2_ho"), json=handoff(linked_task_ids="task_missing")).status_code == 422
    assert client.post(ROOT, headers=h("mgr2_ho"), json=handoff(linked_task_ids="task_foreign")).status_code == 422
    assert client.post(ROOT, headers=h("mgr2_ho"), json=handoff(evidence_completion_ids="comp_missing")).status_code == 422
    db.users.update_one({"id": "groom_ho"}, {"$set": {"account_status": "suspended"}})
    assert client.post(ROOT, headers=h("mgr2_ho"), json=handoff(incoming_staff_user_id="mgr2_ho", signoff_user_ids="groom_ho")).status_code == 422
    db.users.update_one({"id": "groom_ho"}, {"$set": {"account_status": "active"}})
    created = client.post(ROOT, headers=h("mgr2_ho"), json=handoff(linked_task_ids="task_a", evidence_completion_ids="comp_a"))
    assert created.status_code == 200, created.text
    links = list(db.shift_handoff_links.find({"handoff_report_id": created.json()["id"]}, {"_id": 0}))
    assert sorted(l["link_type"] for l in links) == ["completion", "task"]


def test_an_author_cannot_review_their_own_handoff_and_the_reviewer_is_recorded(client, db):
    rid = client.post(ROOT, headers=h("mgr1_ho"), json=handoff()).json()["id"]
    assert client.patch(f"{ROOT}/{rid}", headers=h("mgr1_ho"), json={"data": {"status": "reviewed"}}).status_code == 403
    reviewed = client.patch(f"{ROOT}/{rid}", headers=h("mgr2_ho"), json={"data": {"status": "reviewed"}})
    assert reviewed.status_code == 200, reviewed.text
    data = db.shift_handoff_reports.find_one({"id": rid})["data"]
    assert data["reviewed_by_user_id"] == "mgr2_ho" and data["reviewed_at"]
    # An edit that changes nothing reviewed keeps the review.
    assert client.patch(f"{ROOT}/{rid}", headers=h("mgr1_ho"), json={"data": {"status": "reviewed"}}).status_code == 200
    assert db.shift_handoff_reports.find_one({"id": rid})["data"]["reviewed_by_user_id"] == "mgr2_ho"
    # Changing what it says after review sends it back for review.
    assert client.patch(f"{ROOT}/{rid}", headers=h("mgr1_ho"), json={"data": {"summary": "Different summary"}}).status_code == 200
    data = db.shift_handoff_reports.find_one({"id": rid})["data"]
    assert data["status"] == "submitted" and "reviewed_by_user_id" not in data and data["review_reset_by_user_id"] == "mgr1_ho"


def test_the_author_cannot_review_by_renaming_the_outgoing_staff(client, db):
    rid = client.post(ROOT, headers=h("mgr1_ho"), json=handoff()).json()["id"]
    sneaky = client.patch(f"{ROOT}/{rid}", headers=h("mgr1_ho"),
                          json={"data": {"status": "reviewed", "outgoing_staff_user_id": "groom_ho"}})
    assert sneaky.status_code == 403
    forged = client.patch(f"{ROOT}/{rid}", headers=h("mgr2_ho"),
                          json={"data": {"status": "reviewed", "reviewed_by_name": "Someone Else", "reviewed_by_user_id": "x"}})
    assert forged.status_code == 200
    data = db.shift_handoff_reports.find_one({"id": rid})["data"]
    assert data["reviewed_by_user_id"] == "mgr2_ho" and data["reviewed_by_name"] == "Mgr2_Ho"


def test_replacing_links_leaves_exactly_the_new_set(client, db):
    db.tasks.insert_one({"id": "task_b", "barn_id": BARN, "tenant_id": "default", "title": "Feed"})
    rid = client.post(ROOT, headers=h("mgr2_ho"), json=handoff(linked_task_ids="task_a")).json()["id"]
    assert client.patch(f"{ROOT}/{rid}", headers=h("mgr2_ho"), json={"data": {"linked_task_ids": "task_b"}}).status_code == 200
    links = list(db.shift_handoff_links.find({"handoff_report_id": rid}, {"_id": 0}))
    assert [l["task_id"] for l in links] == ["task_b"]
    # An existing link to work that was later removed does not block other edits.
    db.tasks.delete_one({"id": "task_b"})
    assert client.patch(f"{ROOT}/{rid}", headers=h("mgr2_ho"), json={"data": {"area": "Main barn"}}).status_code == 200



def test_a_renamed_staff_member_does_not_reset_a_review(client, db):
    rid = client.post(ROOT, headers=h("mgr1_ho"), json=handoff()).json()["id"]
    assert client.patch(f"{ROOT}/{rid}", headers=h("mgr2_ho"), json={"data": {"status": "reviewed"}}).status_code == 200
    db.users.update_one({"id": "groom_ho"}, {"$set": {"full_name": "Groom Renamed"}})
    assert client.patch(f"{ROOT}/{rid}", headers=h("mgr2_ho"), json={"data": {"status": "reviewed"}}).status_code == 200
    assert db.shift_handoff_reports.find_one({"id": rid})["data"]["status"] == "reviewed"
