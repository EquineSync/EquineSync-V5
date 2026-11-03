"""Internal minor linkage stays stored for guards, never public; real JWT/Mongo.

Uses the assembled application and its normal current-user authentication.
No dependency override, external delivery, provider or production record.
"""
from copy import deepcopy

import pytest

from core.auth import create_token
from core.minor_communication import message_response_projection

BARN = "message_privacy_fixture"
STUDENT = "INTERNAL_STUDENT_PROFILE"
PRIVATE_FIELDS = {"student_profile_id", "student_profile_ids", "participant_user_ids", "guardian_user_ids",
                  "minor_recipient_policy", "delivery_recipient_policy", "send_command_key", "_id"}


def headers(uid="manager", role="barn_manager", barn=BARN):
    return {"Authorization": "Bearer " + create_token(uid, role, barn), "X-Active-Barn": barn}


def seed(db, status="minor_13_to_17"):
    db.barns.insert_many([{"id": BARN, "status": "active"}, {"id": "foreign-barn", "status": "active"}])
    for uid, role, barn in [("manager", "barn_manager", BARN), ("minor", "rider", BARN),
                            ("guardian", "parent", BARN), ("unrelated", "horse_owner", BARN),
                            ("foreign", "horse_owner", "foreign-barn")]:
        doc = {"id": uid, "barn_id": barn, "role": role, "full_name": "Synthetic " + uid,
               "email": uid + "@example.invalid", "email_verified": True,
               "account_status": "active", "role_status": "active", "minor_status": status if uid == "minor" else "adult"}
        if uid == "minor":
            doc["student_profile_id"] = STUDENT
        db.users.insert_one(doc)
        db.account_memberships.insert_one({"id": "member-" + uid, "user_id": uid, "account_type": "facility",
                                          "account_id": barn, "barn_id": barn, "role": role,
                                          "membership_status": "active", "role_status": "active"})
    # Founder C47: the manager who messages the minor here runs a training program in this barn.
    db.training_program_runners.insert_one({"_id": f"tpr:{BARN}:manager", "barn_id": BARN, "user_id": "manager", "on": True, "version": 1})
    db.horses.insert_one({"id": "horse", "name": "Synthetic protected horse", "barn_id": BARN,
                         "owner_id": "minor", "status": "active"})
    db.student_profiles.insert_one({"id": STUDENT, "barn_id": BARN, "user_id": "minor", "minor_status": status})
    db.guardian_links.insert_one({"id": "current-guardian", "barn_id": BARN, "student_profile_id": STUDENT,
                                 "guardian_user_id": "guardian", "status": "active",
                                 "authority_scopes": ["COMMUNICATION"], "version": 1})


def assert_public(response, message_id):
    assert response.status_code == 200, response.text
    doc = response.json()
    assert doc["id"] == message_id and doc["body"] == "Synthetic retained body"
    assert not PRIVATE_FIELDS.intersection(doc)
    assert STUDENT not in response.text


def test_shared_projection_preserves_public_message_shape_and_does_not_mutate_internal_protocol():
    public = {"id": "message", "from_user_id": "manager", "to_user_id": "minor", "subject": "Reviewed subject",
              "body": "Synthetic retained body", "horse_id": "horse", "horse_name": "Synthetic protected horse",
              "recipient_rule": "guardian_copy", "attachments": [], "read_by": [], "read": False}
    source = {**deepcopy(public), **{field: [STUDENT] for field in PRIVATE_FIELDS}}
    before = deepcopy(source)
    assert message_response_projection(source) == public
    assert source == before  # Guardian and receipt enforcement still need these stored fields.


@pytest.mark.parametrize("status", ["minor_13_to_17", "under_13"])
def test_current_horse_mode_applies_guardians_and_hides_protocol_on_all_public_reads(client, isolated_app_database, status):
    db = isolated_app_database
    seed(db, status)
    manager = headers()
    assert client.get("/api/messages").status_code == 401
    blocked = client.post("/api/messages", headers=manager, json={"request_id": "private-blocked-legacy",
        "to_user_id": "minor", "student_profile_id": STUDENT, "subject": "Synthetic denied", "body": "No guardian"})
    assert blocked.status_code == 403 and db.messages.count_documents({}) == 0
    for uid, role in [("minor", "rider"), ("guardian", "parent"), ("unrelated", "horse_owner")]:
        assert client.get("/api/messages/recipients", headers=headers(uid, role), params={"horse_id": "horse"}).status_code == 403
    preview = client.get("/api/messages/recipients", headers=manager, params={"horse_id": "horse"})
    assert preview.status_code == 200, preview.text
    target = next(item for item in preview.json()["contacts"] if item["user_id"] == "minor")
    assert target["required_guardians"][0]["user_id"] == "guardian"
    assert target["routing_rule"] == ("guardian_copy" if status == "minor_13_to_17" else "guardian_only")
    assert STUDENT not in preview.text and "student_profile_ids" not in target
    command = {"request_id": "private-scoped-send", "horse_id": "horse", "selected_recipient_ids": ["minor"],
               "recipient_context_version": preview.json()["context_version"],
               "subject": "Reviewed subject", "body": "Synthetic retained body", "visibility": "parent_visible"}
    sent = client.post("/api/messages", headers=manager, json=command)
    assert sent.status_code == 200, sent.text
    message_id = sent.json()["id"]
    stored = db.messages.find_one({"id": message_id}, {"_id": 0})
    expected_participants = {"manager", "guardian", "minor"} if status == "minor_13_to_17" else {"manager", "guardian"}
    assert set(stored["participant_user_ids"]) == expected_participants
    assert stored["guardian_user_ids"] == ["guardian"] and stored["student_profile_ids"] == [STUDENT]
    if status == "minor_13_to_17":
        assert stored["recipient_rule"] == "guardian_copy"
    # Horse-care preparation has already replaced an under-13 addressee
    # with the adult guardian before the shared composer. Assert the actual
    # recipients above; do not invent a downstream rule field for that row.
    public_responses, public_inbox_rows = [sent], []
    for uid, role in [("manager", "barn_manager"), ("guardian", "parent"), ("minor", "rider")]:
        inbox = client.get("/api/messages", headers=headers(uid, role))
        assert inbox.status_code == 200, inbox.text
        rows = [item for item in inbox.json() if item["id"] == message_id]
        assert bool(rows) is (uid != "minor" or status == "minor_13_to_17")
        public_inbox_rows.extend(rows)
    for uid, role, barn in [("unrelated", "horse_owner", BARN), ("foreign", "horse_owner", "foreign-barn")]:
        inbox = client.get("/api/messages", headers=headers(uid, role, barn))
        assert inbox.status_code == 200 and all(item["id"] != message_id for item in inbox.json())
    public_responses.append(client.post("/api/messages", headers=manager, json=command))
    assert db.messages.count_documents({}) == 1
    receipt = client.get("/api/messages/send-receipts/" + command["request_id"], headers=manager)
    assert receipt.status_code == 200 and receipt.json()["result"] == {"id": message_id} and STUDENT not in receipt.text
    public_responses.append(client.post("/api/messages/" + message_id + "/read", headers=headers("guardian", "parent")))
    db.guardian_links.update_one({"id": "current-guardian"}, {"$set": {"status": "revoked"}})
    revoked = client.post("/api/messages", headers=manager, json={**command, "request_id": "private-after-revocation"})
    assert revoked.status_code == 409 and db.messages.count_documents({}) == 1
    db.users.update_one({"id": "manager"}, {"$set": {"account_status": "suspended"}})
    assert client.post("/api/messages", headers=manager, json={**command, "request_id": "private-suspended-actor"}).status_code == 401
    for response in public_responses:
        assert_public(response, message_id)
    for item in public_inbox_rows:
        assert not PRIVATE_FIELDS.intersection(item)
        assert STUDENT not in str(item)


def test_legacy_guarded_mode_uses_same_private_projection_and_stable_replay(client, isolated_app_database):
    db = isolated_app_database
    seed(db)
    command = {"request_id": "private-legacy-present", "to_user_id": "minor", "student_profile_id": STUDENT,
               "student_profile_ids": [STUDENT], "participant_user_ids": ["manager", "minor", "guardian"],
               "guardian_user_ids": ["guardian"], "subject": "Reviewed subject", "body": "Synthetic retained body"}
    sent = client.post("/api/messages", headers=headers(), json=command)
    assert sent.status_code == 200, sent.text
    message_id = sent.json()["id"]
    row = db.messages.find_one({"id": message_id})
    assert row["student_profile_id"] == STUDENT and row["student_profile_ids"] == [STUDENT]
    assert set(row["participant_user_ids"]) == {"manager", "minor", "guardian"}
    replay = client.post("/api/messages", headers=headers(), json=command)
    assert db.messages.count_documents({}) == 1
    assert_public(sent, message_id)
    assert_public(replay, message_id)


@pytest.fixture(autouse=True)
def _c47_in_effect(monkeypatch):
    """Founder C47 is behind COMMS_FEATURES, off by default; these tests describe it in effect."""
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
