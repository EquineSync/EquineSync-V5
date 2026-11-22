"""A newly filed guardian hold and its rider's authority change are one committed event."""
import pytest
from motor.motor_asyncio import AsyncIOMotorCollection
from pymongo.errors import OperationFailure

from test_safeguarding_e5a import BARN, _headers, _seed, _student


def setup_rider(db):
    _seed(db)
    _student(db)
    db.student_profiles.update_one({"id": "stu_teen"}, {"$set": {"guardian_safeguarding_version": 7}})
    db.guardian_links.insert_one({"id": "parent-link", "barn_id": BARN, "student_profile_id": "stu_teen",
                                  "guardian_user_id": "e5_parent", "status": "active"})


def file_report(client, subject):
    return client.post("/api/safeguarding/reports", headers=_headers("e5_groom", "groom"), json={
        "about_user_id": subject, "student_profile_id": "stu_teen", "details": "Synthetic safeguarding concern."})


@pytest.mark.parametrize("with_leads", [False, True])
def test_filing_a_guardian_report_advances_the_rider_authority_once(client, isolated_app_database, with_leads):
    db = isolated_app_database
    setup_rider(db)
    if not with_leads:
        db.users.delete_many({"role": {"$in": ["admin", "barn_manager"]}})
    response = file_report(client, "e5_parent")
    assert response.status_code == 201, response.text
    row = db.safeguarding_reports.find_one({"id": response.json()["id"]})
    assert row["guardian_notice_exception"] is True
    assert db.student_profiles.find_one({"id": "stu_teen"})["guardian_safeguarding_version"] == 8
    recipients = set(db.notifications.distinct("user_id", {"event_type": "safeguarding.report_opened"}))
    assert recipients == ({"e5_admin", "e5_mgr"} if with_leads else set())


def test_report_about_someone_else_leaves_the_rider_authority_unchanged(client, isolated_app_database):
    db = isolated_app_database
    setup_rider(db)
    response = file_report(client, "e5_trainer")
    assert response.status_code == 201 and response.json()["guardian_notice_exception"] is False
    assert db.student_profiles.find_one({"id": "stu_teen"})["guardian_safeguarding_version"] == 7


def test_interrupted_guardian_report_commits_neither_report_nor_rider_change(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    setup_rider(db)
    original = AsyncIOMotorCollection.insert_one

    async def interrupt_after_insert(collection, document, **kwargs):
        result = await original(collection, document, **kwargs)
        if collection.name == "safeguarding_reports":
            raise OperationFailure("synthetic test interruption", code=2)
        return result

    monkeypatch.setattr(AsyncIOMotorCollection, "insert_one", interrupt_after_insert)
    response = file_report(client, "e5_parent")
    assert response.status_code == 503, response.text
    assert db.safeguarding_reports.count_documents({}) == 0
    assert db.student_profiles.find_one({"id": "stu_teen"})["guardian_safeguarding_version"] == 7
    assert db.notifications.count_documents({"event_type": "safeguarding.report_opened"}) == 0


@pytest.mark.parametrize("with_leads", [False, True])
def test_guardian_report_command_keeps_its_private_receipt_and_does_not_repeat(client, isolated_app_database, with_leads):
    from core.access_editor_commands import PROOF_FIELD
    from core.recovery_care_editors import SOURCE_VERSION

    db = isolated_app_database
    setup_rider(db)
    if not with_leads:
        db.users.delete_many({"role": {"$in": ["admin", "barn_manager"]}})
    headers = _headers("e5_groom", "groom")
    source = client.get("/api/editor-sources/care_editor_access_report", headers=headers, params={"subject_id": BARN})
    assert source.status_code == 200, source.text
    path = "/api/editor-commands/care_editor_access_report/create"
    data = {"about_user_id": "e5_parent", "student_profile_id": "stu_teen", "details": "Synthetic report for leads only."}
    body = {"request_id": "protected-fence-test", "context": {"subject_id": BARN, "source_version": SOURCE_VERSION},
            "base_version": source.json()["source_version"], "data": data}
    receipt = client.post(path, headers=headers, json=body)
    assert receipt.status_code == 200 and receipt.json()["state"] == "completed", receipt.text
    assert data["details"] not in receipt.text and data["about_user_id"] not in receipt.text
    assert client.post(path, headers=headers, json=body).json() == receipt.json()
    assert client.get(f"{path}/protected-fence-test", headers=headers).json() == receipt.json()
    assert db.safeguarding_reports.count_documents({}) == 1
    assert db.student_profiles.find_one({"id": "stu_teen"})["guardian_safeguarding_version"] == 8
    final_effect = db.notifications if with_leads else db.safeguarding_reports
    assert final_effect.count_documents({PROOF_FIELD: {"$exists": True}}) == 1
