"""A protected report and account admission serialize without changing public student or billing state."""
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


FENCES = "student_guardian_admission_fences"


def revision(db, barn_id=BARN, student_id="stu_teen"):
    key = {"barn_id": barn_id, "student_profile_id": student_id}
    return (db[FENCES].find_one({"_id": key}) or {}).get("revision", 0)


def file_report(client, subject):
    return client.post("/api/safeguarding/reports", headers=_headers("e5_groom", "groom"), json={
        "about_user_id": subject, "student_profile_id": "stu_teen", "details": "Synthetic safeguarding concern."})


@pytest.mark.parametrize("with_leads", [False, True])
def test_filing_a_guardian_report_advances_its_private_fence_once(client, isolated_app_database, with_leads):
    db = isolated_app_database
    setup_rider(db)
    if not with_leads:
        db.users.delete_many({"role": {"$in": ["admin", "barn_manager"]}})
    response = file_report(client, "e5_parent")
    assert response.status_code == 201, response.text
    row = db.safeguarding_reports.find_one({"id": response.json()["id"]})
    assert row["guardian_notice_exception"] is True
    assert revision(db) == 1
    assert db.student_profiles.find_one({"id": "stu_teen"})["guardian_safeguarding_version"] == 7
    recipients = set(db.notifications.distinct("user_id", {"event_type": "safeguarding.report_opened"}))
    assert recipients == ({"e5_admin", "e5_mgr"} if with_leads else set())


def test_report_about_someone_else_leaves_the_rider_authority_unchanged(client, isolated_app_database):
    db = isolated_app_database
    setup_rider(db)
    response = file_report(client, "e5_trainer")
    assert response.status_code == 201 and response.json()["guardian_notice_exception"] is False
    assert revision(db) == 0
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
    assert revision(db) == 0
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
    assert revision(db) == 1
    assert db.student_profiles.find_one({"id": "stu_teen"})["guardian_safeguarding_version"] == 7
    final_effect = db.notifications if with_leads else db.safeguarding_reports
    assert final_effect.count_documents({PROOF_FIELD: {"$exists": True}}) == 1


@pytest.mark.parametrize("route", ["/api/student-profiles", "/api/student-profiles/stu_teen"], ids=["list", "detail"])
def test_staff_student_profile_does_not_change_after_filing(client, isolated_app_database, route):
    db = isolated_app_database
    setup_rider(db)
    db.users.update_one({"id": "e5_parent"}, {"$set": {"role": "trainer"}})
    viewers = [_headers("e5_trainer", "trainer"), _headers("e5_parent", "trainer"), _headers("e5_mgr", "barn_manager")]

    def read_profiles():
        snapshots = []
        for headers in viewers:
            response = client.get(route, headers=headers)
            assert response.status_code == 200
            snapshots.append(response.json())
        return snapshots

    before = read_profiles()
    assert file_report(client, "e5_parent").status_code == 201
    assert read_profiles() == before


def test_existing_child_invoice_can_be_paid_after_filing(client, isolated_app_database, monkeypatch):
    import json
    from test_barn_invoice_payments import _patch_stripe, _stripe_signature
    from test_billing_explicit_adult_subject import invoice

    db = isolated_app_database
    setup_rider(db)
    db.users.update_one({"id": "e5_parent"}, {"$set": {"minor_status": "adult"}})
    db.barns.update_one({"id": BARN}, {"$set": {"timezone": "America/Chicago",
        "stripe_connect_account_id": "acct_synthetic", "stripe_connect_status": "active"}})
    db.guardian_links.update_one({"id": "parent-link"}, {"$set": {"authority_scopes": ["BILLING_PAYMENT"]}})
    db.guardian_workflow_consents.insert_one({"id": "payment", "barn_id": BARN, "student_profile_id": "stu_teen",
        "guardian_user_id": "e5_parent", "workflow": "payment", "status": "granted", "version": 1,
        "scope_reference": "billing_agreement:rider-lesson", "policy_version": "billing-payment-v1"})
    admin = _headers("e5_admin", "admin")
    basis = client.get("/api/billing/aging-basis", headers=admin)
    assert basis.status_code == 200, basis.text
    payload = invoice(owner_id="e5_parent", student_profile_id="stu_teen", billing_agreement_id="rider-lesson",
                      status="open", aging_basis_version=basis.json()["basis_version"])
    created = client.post("/api/invoices", headers=admin, json=payload)
    assert created.status_code == 200, created.text
    invoice_id = created.json()["id"]
    assert db.invoices.find_one({"id": invoice_id})["guardian_guard_state_token"]

    calls = _patch_stripe(monkeypatch)
    assert file_report(client, "e5_parent").status_code == 201
    checkout = client.post(f"/api/invoices/{invoice_id}/checkout", headers=_headers("e5_parent", "parent"))
    assert checkout.status_code == 200, checkout.text
    assert [call["kind"] for call in calls] == ["checkout_session"]
    # Settlement uses the ordinary signature verifier with a synthetic event and a test-only signing key.
    signing_key = "synthetic-invoice-test"
    monkeypatch.setenv("STRIPE_BARN_INVOICE_WEBHOOK_SECRET", signing_key)
    event = {"id": "evt_synthetic_invoice", "object": "event", "type": "checkout.session.completed", "data": {"object": {
        "id": checkout.json()["stripe_checkout_session_id"], "metadata": {"equinesync_invoice_id": invoice_id},
        "payment_intent": "pi_synthetic_invoice", "payment_status": "paid", "currency": "usd",
        "amount_total": checkout.json()["amount_cents"]}}}
    encoded = json.dumps(event).encode()
    settled = client.post("/api/webhook/stripe-barn-invoices", content=encoded,
        headers={"Content-Type": "application/json", "Stripe-Signature": _stripe_signature(encoded, signing_key)})
    assert settled.status_code == 200, settled.text
    assert db.invoices.find_one({"id": invoice_id})["status"] == "paid"



def approved_admission(client, db, monkeypatch, path):
    from _signup_fixtures import accepted_documents
    from test_guardian_account_agreements import approved_rider_invitation, setup_student
    from test_invite_barn_binding import _accept, _seed_admin

    if path == "invitation":
        invite, child_id, signer, _ = approved_rider_invitation(client, db, monkeypatch)
        return signer, lambda: _accept(client, invite), {"user_id": child_id, "source": "invite"}

    from unittest.mock import AsyncMock
    monkeypatch.setattr("routes.auth._send_verification_email", AsyncMock())
    signer, guardian, _ = setup_student(db, with_account=False)
    _, admin = _seed_admin(db, "primary")
    accepted = client.post("/api/student-profiles/student/account-agreements/consent",
                           headers=guardian, json=accepted_documents())
    assert accepted.status_code == 200, accepted.text
    body = {"scope_reference": "login", "email": "issued@example.com", "password": "securepass1"}
    return signer, lambda: client.post("/api/student-profiles/student/issue-login", headers=admin, json=body), None


@pytest.mark.parametrize("path", ["invitation", "issue-login"])
def test_report_committed_during_admission_requires_a_new_guardian_decision(client, isolated_app_database, monkeypatch, path):
    from core import safeguarding

    db = isolated_app_database
    signer, admit, membership = approved_admission(client, db, monkeypatch, path)
    from routes import student_guardians

    original = student_guardians._available_agreement_guardians
    inserted = []

    async def file_after_qualifying_read(store, student_id, candidates):
        eligible = await original(store, student_id, candidates)
        if getattr(type(store), "_student_contact_transaction", False) and eligible and not inserted:
            # Admission has its snapshot. The competing report commits before admission claims the fence.
            inserted.append(True)
            assert store.session.in_transaction
            report = await safeguarding.create_report(store.db, {"id": "synthetic-reporter", "barn_id": "primary"},
                details="Synthetic test report for authorized leads.", about_user_id=signer,
                about_description=None, student_profile_id=student_id, anonymous=True, evidence_urls=[])
            assert report["guardian_notice_exception"]
        return eligible

    monkeypatch.setattr(student_guardians, "_available_agreement_guardians", file_after_qualifying_read)
    response = admit()
    assert inserted == [True]
    assert response.status_code == 403
    assert revision(db, "primary", "student") == 1
    if membership:
        assert db.account_memberships.count_documents(membership) == 0
        assert db.invites.count_documents({"status": "pending"}) == 1
    else:
        assert db.users.count_documents({"email": "issued@example.com"}) == 0
        assert not db.student_profiles.find_one({"id": "student"}).get("linked_user_id")


@pytest.mark.parametrize("path", ["invitation", "issue-login"])
def test_filing_after_admission_keeps_the_committed_account_or_membership(client, isolated_app_database, monkeypatch, path):
    from test_invite_barn_binding import _seed

    db = isolated_app_database
    signer, admit, membership = approved_admission(client, db, monkeypatch, path)
    _, reporter = _seed(db, "groom", "primary")
    allowed = admit()
    assert allowed.status_code == 200
    assert revision(db, "primary", "student") == 1
    report = client.post("/api/safeguarding/reports", headers=reporter, json={"about_user_id": signer,
        "student_profile_id": "student", "details": "Synthetic safeguarding concern."})
    assert report.status_code == 201
    assert revision(db, "primary", "student") == 2
    if membership:
        assert db.account_memberships.count_documents(membership) == 1
    else:
        assert db.student_profiles.find_one({"id": "student"})["linked_user_id"] == allowed.json()["user_id"]
        assert db.users.count_documents({"id": allowed.json()["user_id"]}) == 1


def test_interrupted_issue_login_rolls_back_claim_and_private_fence(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _, issue, _ = approved_admission(client, db, monkeypatch, "issue-login")
    original = AsyncIOMotorCollection.insert_one
    transaction_seen = []

    async def interrupt_after_account(collection, document, **kwargs):
        result = await original(collection, document, **kwargs)
        if collection.name == "users" and document.get("email") == "issued@example.com":
            transaction_seen.append(bool(kwargs.get("session") and kwargs["session"].in_transaction))
            raise OperationFailure("Synthetic interrupted account issue", code=2)
        return result

    with monkeypatch.context() as failure:
        failure.setattr(AsyncIOMotorCollection, "insert_one", interrupt_after_account)
        res = issue()
    assert res.status_code == 503
    assert db.users.count_documents({"email": "issued@example.com"}) == 0
    assert revision(db, "primary", "student") == 0
    assert transaction_seen == [True]
    assert not db.student_profiles.find_one({"id": "student"}).get("linked_user_id")
    retried = issue()
    assert retried.status_code == 200
    assert revision(db, "primary", "student") == 1
