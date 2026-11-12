"""What GET /api/account/export holds for each kind of person (lead, 12 Nov 2026; FF-43-R001: "export permission is not
blanket data ownership"). The file is the person's own records in their home barn: the bills they pay, their own rider
profile and records, their guardian links without what staff wrote, the incidents they reported without others'
notes, and their own activity log with no safeguarding case row. Never a record they created about someone else, and
no messages. Every check names the field; nothing searches the whole response for a short string.
The real app over a real MongoDB; synthetic people only.
"""
from __future__ import annotations

import uuid

import pytest

from core import account_lifecycle
from core.auth import create_token, hash_pwd


def _id(prefix):
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


@pytest.fixture
def barn(isolated_app_database):
    db = isolated_app_database
    barn_id, other_barn = _id("barn"), _id("barn")
    people = {}
    for key, role in (("owner", "horse_owner"), ("trainer", "trainer"), ("barn_owner", "barn_owner"),
                      ("guardian", "parent"), ("rider", "rider")):
        uid = _id(key)
        db.users.insert_one({"id": uid, "email": f"{uid}@example.com", "full_name": f"Synthetic {key}", "role": role,
                             "barn_id": barn_id, "password_hash": hash_pwd("securepass1"), "email_verified": True})
        people[key] = {"id": uid, "headers": {"Authorization": f"Bearer {create_token(uid, role, barn_id)}"}}
    o, t, b, g, r = (people[k]["id"] for k in ("owner", "trainer", "barn_owner", "guardian", "rider"))

    # The rider's own profile, created by the trainer with a staff note; another student the trainer created.
    db.student_profiles.insert_many([
        {"id": "sp_rider", "barn_id": barn_id, "display_name": "Rae Rider", "birthdate": "2000-01-01",
         "minor_status": "adult", "status": "active", "linked_user_id": r, "notes": "Staff note about Rae",
         "created_by_user_id": t, "created_at": "2026-01-01T00:00:00Z"},
        {"id": "sp_other", "barn_id": barn_id, "display_name": "Other Student", "birthdate": "2011-05-05",
         "minor_status": "minor_13_to_17", "status": "active", "notes": "Staff note about another child",
         "created_by_user_id": t, "created_at": "2026-01-01T00:00:00Z"},
    ])
    db.riders.insert_one({"id": "rider_row", "barn_id": barn_id, "full_name": "Rae Rider", "account_user_id": r,
                          "goals": "Canter", "created_by": t})
    db.guardian_links.insert_one({
        "id": "gl_1", "barn_id": barn_id, "student_profile_id": "sp_other", "guardian_user_id": g,
        "relationship": "parent", "is_primary": True, "status": "active", "consent_status": "granted",
        "authority_scopes": ["CONTACT"], "restricted_scopes": ["CONTACT"], "restricted_workflows": [], "disputed": True,
        "restriction": {"reason": "Staff-written restriction reason", "set_by_user_id": t, "set_by_name": "Tess Staff"},
        "restriction_history": [{"reason": "Staff-written restriction reason", "set_by_name": "Tess Staff"}],
        "revoked_by_user_id": None, "invite_id": "inv_1", "created_at": "2026-02-01T00:00:00Z"})
    db.guardian_workflow_consents.insert_one({
        "id": "gc_1", "barn_id": barn_id, "student_profile_id": "sp_other", "guardian_user_id": g,
        "workflow": "lesson_ready", "scope_reference": "Staff scope text", "policy_version": "v1", "status": "granted",
        "evidence_reference": "Staff evidence text", "granted_by_user_id": t, "grantor_authority_scope": "CONTACT",
        "effective_at": "2026-02-01T00:00:00Z", "created_at": "2026-02-01T00:00:00Z"})
    staff_fields = {"created_by_role": "trainer", "issued_by_user_id": b, "issuer_payee_user_id": t,
                    "creation_evidence": {"actor_id": t}, "aging_basis": {"actor_id": t},
                    "last_delivery": {"recipient_user_ids": [o, "someone_else"], "held": {"x": "reason"}},
                    "payer_assignment_id": "pa_1", "payer_assignment_version": 2,
                    "refund_operations": {"op": {"amount_cents": 1}}}
    db.invoices.insert_many([
        {"id": "inv_owner", "barn_id": barn_id, "owner_id": o, "items": [{"description": "Board", "amount": 500}],
         "total": 500, "status": "sent", "notes": "For your horse", "created_by_user_id": t, **staff_fields},
        {"id": "inv_client", "barn_id": barn_id, "owner_id": "client_x", "items": [{"description": "Lesson"}],
         "total": 80, "created_by_user_id": b},
        {"id": "inv_guardian", "barn_id": barn_id, "owner_id": "client_y", "bill_to_user_id": g, "total": 60,
         "created_by_user_id": t},
        {"id": "inv_elsewhere", "barn_id": other_barn, "owner_id": o, "total": 1},
    ])
    db.incidents.insert_one({
        "id": "inc_1", "barn_id": barn_id, "type": "fall", "title": "Fell at the gate",
        "description": "Rider slipped", "severity": "moderate", "occurred_at": "2026-03-01T10:00:00Z",
        "follow_up": "Check footing", "horse_id": "h1", "horse_name": "Bramble", "status": "resolved",
        "reported_by": "Synthetic owner", "reported_by_user_id": o,
        "escalations": [{"by_name": "Tess Staff", "note": "Staff escalation note"}],
        "resolution": "Staff resolution text", "resolved_by_name": "Tess Staff", "preserved_by_name": "Tess Staff",
        "created_at": "2026-03-01T10:00:00Z"})
    db.owners.insert_one({"id": "own_1", "barn_id": barn_id, "linked_user_id": o, "full_name": "Synthetic owner",
                          "emergency_contact": "Partner 555-0101"})
    db.messages.insert_one({"id": "msg_1", "barn_id": barn_id, "from_user_id": o, "to_user_id": t,
                            "user_id": o, "body": "A message"})
    # Safeguarding: the trainer reported a case; its audit row is not served to the trainer, their other rows are.
    db.safeguarding_reports.insert_one({"id": "sg_1", "barn_id": barn_id, "reported_by_user_id": t,
                                        "about_user_id": g, "student_profile_id": "sp_other"})
    db.audit_log.insert_many([
        {"id": "a_sg", "barn_id": barn_id, "actor_user_id": t, "action": "safeguarding.report_filed",
         "resource_id": "sg_1", "ts": "2026-03-02T00:00:00Z"},
        {"id": "a_t", "barn_id": barn_id, "actor_user_id": t, "action": "lesson.created", "ts": "2026-03-02T00:00:00Z"},
        {"id": "a_o", "barn_id": barn_id, "actor_user_id": o, "action": "horse.updated", "ts": "2026-03-02T00:00:00Z"},
        {"id": "a_o_far", "barn_id": other_barn, "actor_user_id": o, "action": "horse.updated", "ts": "2026-03-02T00:00:00Z"},
    ])
    return people


def _export(client, person):
    r = client.get("/api/account/export", headers=person["headers"])
    assert r.status_code == 200, r.text
    return r.json()


def _ids(rows):
    return sorted(row["id"] for row in rows)


def _audit_ids(body):
    return sorted(row["id"] for row in body["audit_log_about_me"] if row.get("action") != "account.export_requested")


def test_a_trainer_gets_none_of_the_students_or_bills_they_created(client, barn):
    body = _export(client, barn["trainer"])
    assert body["student_profiles"] == []
    assert body["invoices"] == []
    assert body["guardian_links"] == [] and body["guardian_workflow_consents"] == []
    assert body["riders"] == [] and body["incidents"] == []
    assert _audit_ids(body) == ["a_t"]                      # the safeguarding case row is left out


def test_a_barn_owner_gets_none_of_the_bills_they_raised(client, barn):
    body = _export(client, barn["barn_owner"])
    assert body["invoices"] == [] and body["student_profiles"] == []
    assert _audit_ids(body) == []


def test_an_owner_gets_the_bills_they_pay_without_who_raised_or_delivered_them(client, barn):
    body = _export(client, barn["owner"])
    [bill] = body["invoices"]
    assert bill["id"] == "inv_owner" and bill["total"] == 500 and bill["items"] == [{"description": "Board", "amount": 500}]
    assert bill["notes"] == "For your horse"
    for field in ("created_by_user_id", "created_by_role", "issued_by_user_id", "issuer_payee_user_id",
                  "creation_evidence", "aging_basis", "last_delivery", "payer_assignment_id",
                  "payer_assignment_version", "refund_operations"):
        assert field not in bill, field
    assert _ids(body["owners"]) == ["own_1"] and body["owners"][0]["emergency_contact"] == "Partner 555-0101"
    assert _audit_ids(body) == ["a_o"]                      # the home barn only


def test_an_owner_gets_the_incident_they_reported_without_others_notes(client, barn):
    [incident] = _export(client, barn["owner"])["incidents"]
    assert incident == {"id": "inc_1", "type": "fall", "title": "Fell at the gate", "description": "Rider slipped",
                        "severity": "moderate", "occurred_at": "2026-03-01T10:00:00Z", "follow_up": "Check footing",
                        "horse_id": "h1", "horse_name": "Bramble", "status": "resolved",
                        "created_at": "2026-03-01T10:00:00Z"}


def test_messages_are_not_part_of_the_export(client, barn):
    body = _export(client, barn["owner"])
    assert "messages" not in body
    assert "neither are messages" in body["note"]


def test_a_guardian_gets_the_link_and_its_state_without_staff_names_or_reasons(client, barn):
    body = _export(client, barn["guardian"])
    assert body["guardian_links"] == [{
        "id": "gl_1", "student_profile_id": "sp_other", "relationship": "parent", "is_primary": True,
        "status": "active", "consent_status": "granted", "authority_scopes": ["CONTACT"],
        "restricted_scopes": ["CONTACT"], "restricted_workflows": [], "disputed": True,
        "created_at": "2026-02-01T00:00:00Z"}]
    assert body["guardian_workflow_consents"] == [{
        "id": "gc_1", "student_profile_id": "sp_other", "workflow": "lesson_ready", "policy_version": "v1",
        "status": "granted", "effective_at": "2026-02-01T00:00:00Z", "created_at": "2026-02-01T00:00:00Z"}]
    assert _ids(body["invoices"]) == ["inv_guardian"]      # a bill addressed to them
    assert body["student_profiles"] == []                   # the child's profile is the child's


def test_a_rider_gets_their_own_profile_without_the_staff_note(client, barn):
    body = _export(client, barn["rider"])
    assert body["student_profiles"] == [{"id": "sp_rider", "display_name": "Rae Rider", "birthdate": "2000-01-01",
                                         "minor_status": "adult", "status": "active",
                                         "linked_user_id": barn["rider"]["id"], "created_at": "2026-01-01T00:00:00Z"}]
    [rider] = body["riders"]
    assert rider["id"] == "rider_row" and rider["goals"] == "Canter" and "created_by" not in rider


def test_every_section_says_whether_it_reached_the_limit(client, barn, isolated_app_database, monkeypatch):
    body = _export(client, barn["owner"])
    assert body["cut_off"] == dict.fromkeys(["owners", "riders", "invoices", "student_profiles", "guardian_links",
                                             "guardian_workflow_consents", "incidents", "audit_log_about_me"], False)
    monkeypatch.setattr(account_lifecycle, "EXPORT_CAP", 1)
    isolated_app_database.incidents.insert_one({**isolated_app_database.incidents.find_one({"id": "inc_1"}, {"_id": 0}),
                                                "id": "inc_2"})
    body = _export(client, barn["owner"])
    assert body["cut_off"]["incidents"] is True and len(body["incidents"]) == 1
    assert body["cut_off"]["invoices"] is False
