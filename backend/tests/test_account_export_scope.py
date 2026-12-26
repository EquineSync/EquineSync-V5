"""What GET /api/account/export holds for each kind of person (lead, 12 Nov 2026; FF-43-R001: "export permission is not
blanket data ownership"). The file is the person's own records in their home barn: the bills they pay, their own rider
profile and records, their guardian links without what staff wrote, the incidents they reported without others'
notes, and their own activity log (their home barn's rows and those the platform files for them, never another barn's). Never a record they created about someone else, and
no messages. Every check names the field; nothing searches the whole response for a short string.
The real app over a real MongoDB; synthetic people only.
"""
from __future__ import annotations

import uuid

import pytest

from core import account_lifecycle, corrections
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
    db.riders.insert_many([
        # The rider's own record, through their own profile.
        {"id": "rider_row", "barn_id": barn_id, "full_name": "Rae Rider", "student_profile_id": "sp_rider",
         "goals": "Canter", "created_by": t, "editor_proofs": [{"actor_id": t}],
         "future_unreviewed_field": "not exported until reviewed"},
        # Another adult whose bills the owner pays: account_user_id is the paying account, not this rider's login.
        {"id": "rider_paid_for", "barn_id": barn_id, "full_name": "Pat Payee", "birthdate": "1990-01-01",
         "emergency_contact": "Someone 555-0199", "account_user_id": o},
    ])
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
    # Fields the writers set that the payer view leaves out (routes/billing.py, core/trainer_invoice_operations.py,
    # core/trainer_legacy_binding.py, core/financial_journal.py, core/finance_editor_commands.py).
    staff_fields = {"created_by_role": "trainer", "issued_by_user_id": b, "issuer_payee_user_id": t,
                    "creation_evidence": {"actor_id": t}, "aging_basis": {"actor_id": t},
                    "last_delivery": {"recipient_user_ids": [o, "someone_else"], "held": {"x": "reason"}},
                    "payer_assignment_id": "pa_1", "payer_assignment_version": 2,
                    "refund_operations": {"op": {"amount_cents": 1}}, "issuer_connect_account_id": "acct_trainer",
                    "stripe_destination_account_id": "acct_trainer",
                    "legacy_program_binding": {"reason": "Trainer note", "original": {"created_by_user_id": t}},
                    "financial_ledger": {"entries": [{"evidence": {"actor_id": t}}]},
                    "payment_evidence": {"actor_id": t}, "voided_by": b, "void_reason": "Staff reason",
                    "editor_proofs": [{"actor_id": t}], "notes": "Note to the payer"}
    db.invoices.insert_many([
        # A trainer-program bill (program-bound, read through its owner view) carrying every staff field.
        {"id": "inv_owner", "barn_id": barn_id, "owner_id": o, "items": [{"description": "Board", "amount": 500}],
         "total": 500, "subtotal": 500, "currency": "usd", "status": "sent", "issue_date": "2026-03-01",
         "due_date": "2026-03-15", "issuer_kind": "trainer_program", "issuer_id": t, "issuer_name": "Tess Training",
         "trainer_program_id": "prog_1", "created_by_user_id": t, **staff_fields},
        # A facility bill the owner pays: its sums, payment and refund, and what it was for, as the payer sees it.
        {"id": "inv_facility", "barn_id": barn_id, "owner_id": o, "invoice_number": "INV-7", "issue_date": "2026-04-01",
         "items": [{"description": "Farrier", "amount": 100}], "subtotal": 100, "discount": 10, "tax_rate": 0.05,
         "tax_amount": 4.5, "total": 94.5, "status": "paid", "paid_at": "2026-04-05T00:00:00Z",
         "settlement_status": "settled", "refunded_amount_cents": 500, "last_refunded_at": "2026-04-06T00:00:00Z",
         "horse_id": "h1", "notes": "Thank you", "created_by_user_id": b, "last_delivery": {"held": {}},
         "amount_charged_cents": 9450, "platform_service_fee_cents": 250, "returned_payment_fee_due_cents": 0,
         "voided_at": None},
        # The barn's unsent draft for the owner: the payer never sees it.
        {"id": "inv_draft", "barn_id": barn_id, "owner_id": o, "status": "draft", "total": 999},
        # A trainer-program draft: program bills skip the facility payer check, so the draft rule alone keeps it out.
        {"id": "inv_program_draft", "barn_id": barn_id, "owner_id": o, "status": "draft", "issuer_kind": "trainer_program",
         "trainer_program_id": "prog_1", "total": 77},
        # A sent bill whose payer assignment no longer resolves to the owner: the app no longer shows it to them.
        {"id": "inv_reassigned", "barn_id": barn_id, "owner_id": o, "status": "sent", "total": 55,
         "payer_assignment_id": "pa_gone", "payer_assignment_version": 1},
        {"id": "inv_client", "barn_id": barn_id, "owner_id": "client_x", "items": [{"description": "Lesson"}],
         "total": 80, "created_by_user_id": b},
        {"id": "inv_guardian", "barn_id": barn_id, "owner_id": g, "total": 60, "created_by_user_id": t},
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
    db.owners.insert_many([
        {"id": "own_1", "barn_id": barn_id, "linked_user_id": o, "full_name": "Synthetic owner",
         "emergency_contact": "Partner 555-0101", "editor_proofs": [{"actor_id": b}],
         "future_unreviewed_field": "not exported until reviewed"},
        # A record with the same email that management never linked (or unlinked): an email alone never links.
        {"id": "own_email_only", "barn_id": barn_id, "email": f"{o}@example.com", "full_name": "Unlinked record"},
    ])
    db.messages.insert_one({"id": "msg_1", "barn_id": barn_id, "from_user_id": o, "to_user_id": t,
                            "user_id": o, "body": "A message"})
    # Safeguarding: the trainer reported a case; its audit row is not served to the trainer, their other rows are.
    db.safeguarding_reports.insert_one({"id": "sg_1", "barn_id": barn_id, "reported_by_user_id": t,
                                        "about_user_id": g, "student_profile_id": "sp_other"})
    db.audit_log.insert_many([
        {"id": "a_sg", "barn_id": barn_id, "actor_user_id": t, "action": "safeguarding.report_filed",
         "resource_id": "sg_1", "ts": "2026-03-02T00:00:00Z"},
        {"id": "a_t", "barn_id": barn_id, "actor_user_id": t, "action": "lesson.created", "ts": "2026-03-02T00:00:00Z"},
        {"id": "a_o", "barn_id": barn_id, "actor_user_id": o, "action": "horse.updated", "ts": "2026-03-02T00:00:00Z",
         "resource_type": "horse", "resource_id": "h1", "outcome": "success", "actor_email": f"{o}@example.com",
         "metadata": {"old_birthdate": "2011-05-05", "evidence_note": "About another person"}},
        {"id": "a_o_far", "barn_id": other_barn, "actor_user_id": o, "action": "horse.updated", "ts": "2026-03-02T00:00:00Z"},
        # Filed under the platform's audit barn to keep it away from the barn (FF-48-R005): still the person's own.
        {"id": "a_o_platform", "barn_id": "platform", "actor_user_id": o, "action": "rider_health.consent.grant",
         "ts": "2026-03-02T00:00:00Z"},
    ])
    people["barn_id"] = barn_id
    # A copy of each of the person's own rows in another barn: the export is the home barn only.
    elsewhere = {"barn_id": other_barn}
    db.owners.insert_one({"id": "own_far", "linked_user_id": o, **elsewhere})
    db.riders.insert_one({"id": "rider_far", "student_profile_id": "sp_rider", **elsewhere})
    db.student_profiles.insert_one({"id": "sp_far", "linked_user_id": r, **elsewhere})
    db.guardian_links.insert_one({"id": "gl_far", "guardian_user_id": g, **elsewhere})
    db.guardian_workflow_consents.insert_one({"id": "gc_far", "guardian_user_id": g, **elsewhere})
    db.incidents.insert_one({"id": "inc_far", "reported_by_user_id": o, **elsewhere})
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
    # Their own activity, their own safeguarding report included (C48 lead review: the case's later rows are staff or
    # system rows, never theirs, so nothing about the case beyond what they wrote reaches them).
    assert _audit_ids(body) == ["a_sg", "a_t"]


def test_a_barn_owner_gets_none_of_the_bills_they_raised(client, barn):
    body = _export(client, barn["barn_owner"])
    assert body["invoices"] == [] and body["student_profiles"] == []
    assert _audit_ids(body) == []


def test_an_owner_gets_the_bills_they_pay_without_who_raised_or_delivered_them(client, barn):
    body = _export(client, barn["owner"])
    # Exactly the payer's view of each bill: none of the staff, delivery, Connect, ledger or earlier-copy fields, and
    # no draft.
    bills = {bill["id"]: bill for bill in body["invoices"]}
    # The bills a person pays are theirs wherever they were issued (lead, 12 Nov 2026), the other barn's included.
    assert sorted(bills) == ["inv_elsewhere", "inv_facility", "inv_owner"]
    assert bills["inv_elsewhere"] == {"id": "inv_elsewhere", "owner_id": barn["owner"]["id"], "total": 1}
    assert bills["inv_owner"] == {
        "id": "inv_owner", "owner_id": barn["owner"]["id"], "currency": "usd", "total": 500, "subtotal": 500,
        "items": [{"description": "Board", "amount": 500}], "status": "sent", "issue_date": "2026-03-01",
        "due_date": "2026-03-15", "issuer_kind": "trainer_program", "issuer_id": barn["trainer"]["id"],
        "issuer_name": "Tess Training", "trainer_program_id": "prog_1", "notes": "Note to the payer"}
    assert bills["inv_facility"] == {
        "id": "inv_facility", "owner_id": barn["owner"]["id"], "invoice_number": "INV-7", "issue_date": "2026-04-01",
        "items": [{"description": "Farrier", "amount": 100}], "subtotal": 100, "discount": 10, "tax_rate": 0.05,
        "tax_amount": 4.5, "total": 94.5, "status": "paid", "paid_at": "2026-04-05T00:00:00Z",
        "settlement_status": "settled", "refunded_amount_cents": 500, "last_refunded_at": "2026-04-06T00:00:00Z",
        "horse_id": "h1", "notes": "Thank you", "amount_charged_cents": 9450, "platform_service_fee_cents": 250,
        "returned_payment_fee_due_cents": 0, "voided_at": None}
    # The linked record only, without proofs: not the same-email record nobody linked, nor the other barn's.
    assert body["owners"] == [{"id": "own_1", "barn_id": barn["barn_id"], "linked_user_id": barn["owner"]["id"],
                               "full_name": "Synthetic owner", "emergency_contact": "Partner 555-0101"}]
    assert body["riders"] == []                             # the rider they pay for is another person
    [activity] = [row for row in body["audit_log_about_me"] if row["id"] == "a_o"]
    assert activity == {"id": "a_o", "ts": "2026-03-02T00:00:00Z", "action": "horse.updated", "resource_type": "horse",
                        "resource_id": "h1", "outcome": "success"}
    assert _audit_ids(body) == ["a_o", "a_o_platform"]      # home barn and platform-filed, never another barn's
    assert _ids(body["incidents"]) == ["inc_1"]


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


def test_correction_records_are_not_part_of_the_export(client, barn, isolated_app_database, monkeypatch):
    """FF-43-R004 PR 2 (the lead, #1672): the common correction record (core/corrections.py) follows each kind's own
    history, and the export holds none of those today: a dose's, an expense's and a care task's corrections stay with
    the horse's and the barn's records, a message's versions with the message, and a date of birth's or a barn age's in
    the audit rows' metadata. The person's activity log is as it was. With the switch on too."""
    monkeypatch.setenv("IDENTITY_FEATURES", "audit_context")
    o = barn["owner"]["id"]
    as_owner = {"user_id": o, "role": "horse_owner", "platform_role": None}
    common = {"reason": {"text": "Synthetic reason"}, "at": "2026-12-19T00:00:00Z", "correlation_id": None,
              "retry_key": None, "audit_action_id": None}
    isolated_app_database[corrections.COLLECTION].insert_many([
        {"id": "cr_dose", "kind": "dose", "target": {"resource_type": "medication_administration_log", "id": "dose_1",
                                                     "barn_id": barn["barn_id"]},
         "fields": ["dose_amount"], "before": {"dose_amount": "5 ml"}, "after": {"dose_amount": "2.5 ml"},
         "operator": as_owner, "authority": {"kind": "barn_role", "ref": "horse_owner"}, **common},
        {"id": "cr_message", "kind": "message", "target": {"resource_type": "message", "id": "msg_1",
                                                           "barn_id": barn["barn_id"]},
         "fields": ["body"], "before": {"version": 1}, "after": {"version": 2}, "operator": as_owner,
         "authority": {"kind": "self", "ref": o}, **common, "reason": None},
        {"id": "cr_birthdate", "kind": "birthdate", "target": {"resource_type": "user", "id": o, "barn_id": None},
         "fields": ["birthdate"], "before": None, "after": None,
         "operator": {"user_id": "support_1", "role": "admin", "platform_role": "support"},
         "authority": {"kind": "platform_role", "ref": "support"}, **common},
    ])
    body = _export(client, barn["owner"])
    assert set(body) == {"generated_at", "account", "cut_off", "owners", "riders", "invoices", "student_profiles",
                         "guardian_links", "guardian_workflow_consents", "incidents", "horses_owned_reference",
                         "audit_log_about_me", "subscription_history", "note"}
    assert corrections.COLLECTION not in body["cut_off"]
    assert _audit_ids(body) == ["a_o", "a_o_platform"]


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
    assert body["riders"] == [{"id": "rider_row", "barn_id": barn["barn_id"], "full_name": "Rae Rider",
                               "student_profile_id": "sp_rider", "goals": "Canter"}]


def test_every_section_says_whether_it_reached_the_limit(client, barn, isolated_app_database, monkeypatch):
    body = _export(client, barn["owner"])
    assert body["cut_off"] == dict.fromkeys(["owners", "riders", "invoices", "student_profiles", "guardian_links",
                                             "guardian_workflow_consents", "incidents", "horses_owned_reference",
                                             "audit_log_about_me", "subscription_history", "owner_tack",
                                             "recurring_orders", "report_settings", "provider_credentials",
                                             "emergency_care_clause_approvals",
                                             "emergency_care_clause_approvals_about_me",
                                             "assistant_daily_counts", "assistant_answer_reports"], False)
    monkeypatch.setattr(account_lifecycle, "EXPORT_CAP", 1)
    isolated_app_database.incidents.insert_one({**isolated_app_database.incidents.find_one({"id": "inc_1"}, {"_id": 0}),
                                                "id": "inc_2"})
    body = _export(client, barn["owner"])
    assert body["cut_off"]["incidents"] is True and len(body["incidents"]) == 1
    assert body["cut_off"]["invoices"] is True and len(body["invoices"]) <= 1   # three bills, one read
    assert body["cut_off"]["owners"] is False                                   # one linked record
