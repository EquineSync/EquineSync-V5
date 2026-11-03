"""Who may be listed as a guardian signer on a document request (lead, 3 Nov 2026).

Before: a barn admin or manager listed any ids as guardian signers, and the
guard only needed one qualifying guardian among them, so a minor or an
unrelated adult could ride along as a required signer (the request in their
portal, and a party to agreement explanations). The subject's age could come
from the client. Now every listed guardian is checked alone, as
docusign_sending checks before sending; the age is the server's reading; and a
guardian-required request about a minor names the student profile.
In-process, real app.
"""
from __future__ import annotations

import pytest

from core.auth import create_token
from core.document_workflows import build_template_contract

BARN = "barn_dsg"
PEOPLE = (("dsg_admin", "admin"), ("dsg_mom", "parent"), ("dsg_stranger", "horse_owner"), ("dsg_teen", "rider"),
          ("dsg_sib", "rider"), ("dsg_adult", "horse_owner"))
TEMPLATE = "tmpl_dsg"
SCOPE = f"document_template:{TEMPLATE}:v1"
POLICY = "minor_participant_liability_waiver-v1"


def _h(uid):
    return {"Authorization": f"Bearer {create_token(uid, dict(PEOPLE)[uid], BARN)}"}


def _seed(db):
    db.barns.insert_one({"id": BARN, "name": "DSG Barn", "status": "active", "owner_user_id": "dsg_admin"})
    for uid, role in PEOPLE:
        age = ({"birthdate": "2011-05-01", "minor_status": "minor_13_to_17"} if uid in ("dsg_teen", "dsg_sib")
               else {"birthdate": "1985-01-01", "minor_status": "adult"})
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active", **age})
    db.document_templates.insert_one({**build_template_contract("minor_participant_liability_waiver", template_id=TEMPLATE,
                                                                barn_id=BARN, provider_template_id="p-1", status="active"),
                                      "created_at": "2026-09-01T00:00:00Z", "updated_at": "2026-09-01T00:00:00Z"})
    for sid, uid in (("stu_teen", "dsg_teen"), ("stu_sib", "dsg_sib")):
        db.student_profiles.insert_one({"id": sid, "barn_id": BARN, "user_id": uid, "display_name": uid,
                                        "birthdate": "2011-05-01", "minor_status": "minor_13_to_17", "status": "lesson_ready"})
        db.guardian_links.insert_one({"id": f"gl-{sid}", "barn_id": BARN, "student_profile_id": sid, "guardian_user_id": "dsg_mom",
                                      "status": "active", "version": 1, "authority_scopes": ["WAIVER"]})
        db.guardian_workflow_consents.insert_one({"id": f"c-{sid}", "barn_id": BARN, "student_profile_id": sid,
                                                  "guardian_user_id": "dsg_mom", "workflow": "waiver", "scope_reference": SCOPE,
                                                  "policy_version": POLICY, "status": "granted", "version": 1})


def _request(client, **body):
    return client.post("/api/document-signatures/requests", headers=_h("dsg_admin"),
                       json={"template_id": TEMPLATE, "subject_user_id": "dsg_teen", "subject_student_profile_id": "stu_teen", **body})


def test_a_verified_guardian_is_a_signer(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    made = _request(client, guardian_user_ids=["dsg_mom"])
    assert made.status_code == 200, made.text
    row = db.document_requests.find_one({"id": made.json()["id"]})
    assert row["required_signer_user_ids"] == ["dsg_teen", "dsg_mom"] and row["minor_status"] == "minor_13_to_17"


@pytest.mark.parametrize("extra", ["dsg_stranger", "dsg_sib", "dsg_teen"])
def test_an_unrelated_adult_another_minor_or_the_student_beside_a_real_guardian_is_refused(client, isolated_app_database, extra):
    db = isolated_app_database
    _seed(db)
    refused = _request(client, guardian_user_ids=["dsg_mom", extra])
    assert refused.status_code == 403, refused.text
    assert refused.json()["detail"]["message"] == "Guardian or consent setup is required before this action can be completed."
    assert db.document_requests.count_documents({}) == 0
    audit = db.audit_log.find_one({"action": "document_request.guardian_minor_blocked"}, {"_id": 0})
    assert audit and audit["metadata"]["listed_signer_not_verified"] is True and extra not in str(audit["metadata"])


def test_the_age_is_never_the_clients_and_a_minor_needs_the_profile(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    lie = client.post("/api/document-signatures/requests", headers=_h("dsg_admin"),
                      json={"template_id": TEMPLATE, "subject_user_id": "dsg_teen", "minor_status": "adult"})
    assert lie.status_code == 422 and lie.json()["detail"]["code"] == "student_profile_required", lie.text
    adult = client.post("/api/document-signatures/requests", headers=_h("dsg_admin"),
                        json={"template_id": TEMPLATE, "subject_user_id": "dsg_adult", "minor_status": "under_13",
                              "guardian_user_ids": ["dsg_stranger"]})
    assert adult.status_code == 200, adult.text
    row = db.document_requests.find_one({"id": adult.json()["id"]})
    assert row["minor_status"] == "adult" and row["required_signer_user_ids"] == ["dsg_adult"]   # no guardian signers


def test_the_subject_must_be_the_students_own_account(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    other = _request(client, subject_user_id="dsg_adult", guardian_user_ids=["dsg_mom"])
    assert other.status_code == 422 and "own account" in other.text
    assert db.document_requests.count_documents({}) == 0


def test_a_rider_with_no_age_on_file_is_told_to_record_it(client, isolated_app_database):
    """Review: an invited rider with no age is a possible minor (FF-04-R008); the fix is recording the age."""
    db = isolated_app_database
    _seed(db)
    db.users.insert_one({"id": "dsg_noage", "email": "noage@example.test", "full_name": "No age", "role": "rider", "barn_id": BARN,
                         "email_verified": True, "account_status": "active", "role_status": "active"})
    r = client.post("/api/document-signatures/requests", headers=_h("dsg_admin"),
                    json={"template_id": TEMPLATE, "subject_user_id": "dsg_noage", "minor_status": "adult"})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "subject_age_unknown", r.text


def test_the_facility_countersigner_is_one_of_this_barns_managers(client, isolated_app_database):
    """Review: the countersigner is a required signer too, checked as sending checks it."""
    db = isolated_app_database
    _seed(db)
    db.document_templates.insert_one({**build_template_contract("boarding_facility_services_agreement", template_id="tmpl_board",
                                                                barn_id=BARN, provider_template_id="p-2", status="active"),
                                      "created_at": "2026-09-01T00:00:00Z", "updated_at": "2026-09-01T00:00:00Z"})

    def board(counter):
        return client.post("/api/document-signatures/requests", headers=_h("dsg_admin"), json={
            "template_id": "tmpl_board", "subject_user_id": "dsg_adult", "facility_countersigner_user_id": counter})
    for not_management in ("dsg_teen", "dsg_stranger", "nobody"):
        refused = board(not_management)
        assert refused.status_code == 422 and refused.json()["detail"]["code"] == "countersigner_not_barn_management", refused.text
    assert db.document_requests.count_documents({}) == 0
    ok = board("dsg_admin")
    assert ok.status_code == 200, ok.text
    assert db.document_requests.find_one({})["required_signer_user_ids"] == ["dsg_adult", "dsg_admin"]


def test_a_profile_never_loosens_the_students_own_account_age(client, isolated_app_database):
    """Review: a profile marked adult with no birthdate, whose account holds a minor's birthdate, is a minor."""
    db = isolated_app_database
    _seed(db)
    db.student_profiles.update_one({"id": "stu_teen"}, {"$set": {"minor_status": "adult"}, "$unset": {"birthdate": ""}})
    r = _request(client)
    assert r.status_code == 422 and "guardian_user_ids is required" in r.text, r.text


def test_every_account_the_profile_names_is_read_not_only_the_first(client, isolated_app_database):
    """Review: a profile naming two accounts takes the stricter of both, whichever sorts first."""
    db = isolated_app_database
    _seed(db)
    db.student_profiles.update_one({"id": "stu_teen"}, {"$set": {"minor_status": "adult", "user_id": "dsg_adult",
                                                                 "linked_user_id": "dsg_teen"}, "$unset": {"birthdate": ""}})
    r = _request(client)
    assert r.status_code == 422 and "guardian_user_ids is required" in r.text, r.text
