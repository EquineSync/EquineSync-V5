"""Acceptance belongs to a current, authorized guardian for this rider and this purpose."""
import pytest

from _signup_fixtures import accepted_documents
from test_invite_barn_binding import _seed, _seed_admin, _invite, _accept
from test_minor_account_policy import _age_birthdate

NEUTRAL = {"code": "guardian_invitation_agreement_required",
           "message": "This invitation needs an authorized guardian’s agreement. Contact the barn."}


def setup_student(db, *, with_account, guardian_status="active", scopes=("ACCOUNT_CREATION",)):
    guardian_id, guardian = _seed(db, "parent", "primary", account_status=guardian_status)
    profile = {"id": "student", "barn_id": "primary", "display_name": "Test Rider", "status": "lesson_ready",
               "minor_status": "minor_13_to_17", "birthdate": _age_birthdate(15)}
    if with_account:
        child, _ = _seed(db, "rider", "primary", student_profile_id="student", birthdate=_age_birthdate(15))
        profile["linked_user_id"] = child
    db.student_profiles.insert_one(profile)
    db.guardian_links.insert_one({"id": "link", "student_profile_id": "student", "barn_id": "primary",
                                "guardian_user_id": guardian_id, "status": "active", "authority_scopes": list(scopes)})
    db.guardian_workflow_consents.insert_one({"id": "consent", "student_profile_id": "student", "barn_id": "primary",
        "guardian_user_id": guardian_id, "workflow": "account_creation", "scope_reference": "login", "policy_version": "v1", "status": "granted"})
    return guardian_id, guardian, profile


def withhold(db, guardian_id):
    db.safeguarding_reports.insert_one({"student_profile_id": "student", "about_user_id": guardian_id,
        "status": "open", "guardian_notice_exception": True})


def test_withheld_guardian_has_no_account_request_or_approval_and_signed_receipt_stops(client, isolated_app_database):
    db = isolated_app_database
    gid, guardian, _ = setup_student(db, with_account=False)
    _, admin = _seed_admin(db, "primary")
    target = "/api/student-profiles/student/account-agreements/consent"
    choices = accepted_documents()
    assert client.get("/api/student-profiles/me/account-agreements", headers=guardian).json()["requests"]
    withhold(db, gid)
    assert client.get("/api/student-profiles/me/account-agreements", headers=guardian).json()["requests"] == []
    assert client.post(target, headers=guardian, json=choices).status_code == 403
    db.safeguarding_reports.delete_many({})
    assert client.post(target, headers=guardian, json=choices).status_code == 200
    withhold(db, gid)
    issue = client.post("/api/student-profiles/student/issue-login", headers=admin,
                        json={"scope_reference": "login", "email": "new-child@example.com", "password": "securepass1"})
    assert issue.status_code == 403
    assert db.users.find_one({"email": "new-child@example.com"}) is None


@pytest.mark.parametrize("restriction", ["report", "scope", "suspended", "ended"])
def test_invitation_agreement_eligibility_is_current_and_the_childs_refusal_is_neutral(
        client, isolated_app_database, monkeypatch, restriction):
    db = isolated_app_database
    gid, guardian, profile = setup_student(db, with_account=True)
    _, admin = _seed_admin(db, "primary")
    child = db.users.find_one({"id": profile["linked_user_id"]})
    invite = _invite(client, admin, child["email"], "rider", monkeypatch)
    assert invite.status_code == 200, invite.text
    initial = _accept(client, invite)
    assert initial.status_code == 403 and initial.json()["detail"] == NEUTRAL
    rows = client.get("/api/student-profiles/me/account-agreements", headers=guardian).json()["requests"]
    assert len(rows) == 1 and rows[0]["role"] == "rider"
    target = "/api/student-profiles/student/invitation-agreements/" + invite.json()["id"]
    if restriction == "report":
        withhold(db, gid)
    elif restriction == "scope":
        db.guardian_links.update_one({"id": "link"}, {"$set": {"authority_scopes": ["MESSAGING"]}})
    else:
        db.users.update_one({"id": gid}, {"$set": {"account_status": "deleted" if restriction == "ended" else restriction}})
    listed = client.get("/api/student-profiles/me/account-agreements", headers=guardian)
    assert listed.status_code in (401,403) or listed.json()["requests"] == []
    assert client.post(target, headers=guardian, json=accepted_documents()).status_code in (401,403)
    assert _accept(client, invite).json()["detail"] == NEUTRAL
    row = db.invites.find_one({"id": invite.json()["id"]})
    assert row["status"] == "pending" and not row["guardian_legal_request"].get("receipt")


@pytest.mark.parametrize("status", ["suspended", "deleted"])
def test_issued_login_needs_a_current_guardian_even_after_approval(client, isolated_app_database, status):
    db = isolated_app_database
    gid, guardian, _ = setup_student(db, with_account=False)
    _, admin = _seed_admin(db, "primary")
    target = "/api/student-profiles/student/account-agreements/consent"
    assert client.post(target, headers=guardian, json=accepted_documents()).status_code == 200
    db.users.update_one({"id": gid}, {"$set": {"account_status": status}})
    issue = client.post("/api/student-profiles/student/issue-login", headers=admin,
        json={"scope_reference": "login", "email": "new-child@example.com", "password": "securepass1"})
    assert issue.status_code == 403 and db.users.find_one({"email": "new-child@example.com"}) is None


def test_read_only_invite_preview_selects_the_signer_without_exposing_guardian_state(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    gid, guardian, profile = setup_student(db, with_account=True)
    _, admin = _seed_admin(db, "primary")
    pending = _invite(client, admin, db.users.find_one({"id": profile["linked_user_id"]})["email"], "rider", monkeypatch)
    assert _accept(client, pending, password="incorrect-pass", agreement_preview=True).status_code == 401
    assert _accept(client, pending, agreement_preview=True).json() == {"agreement_actor": "guardian"}
    withhold(db, gid)
    assert _accept(client, pending, agreement_preview=True).json() == {"agreement_actor": "guardian"}
    row = db.invites.find_one({"id": pending.json()["id"]})
    assert row["status"] == "pending" and "guardian_legal_request" not in row
    new = _invite(client, admin, "new-adult@example.com", "trainer", monkeypatch)
    assert _accept(client, new, agreement_preview=True).json() == {"agreement_actor": "self"}
    assert db.users.find_one({"email": "new-adult@example.com"}) is None


@pytest.mark.parametrize("restriction", ["report", "suspended", "deleted", "scope"])
def test_child_cannot_use_a_signed_invitation_when_the_guardian_no_longer_qualifies(client, isolated_app_database, monkeypatch, restriction):
    db = isolated_app_database
    gid, guardian, profile = setup_student(db, with_account=True)
    _, admin = _seed_admin(db, "primary")
    pending = _invite(client, admin, db.users.find_one({"id": profile["linked_user_id"]})["email"], "rider", monkeypatch)
    assert _accept(client, pending).status_code == 403
    target = "/api/student-profiles/student/invitation-agreements/" + pending.json()["id"]
    assert client.post(target, headers=guardian, json=accepted_documents()).status_code == 200
    if restriction == "report":
        withhold(db, gid)
    elif restriction == "scope":
        db.guardian_links.update_one({"id": "link"}, {"$set": {"authority_scopes": ["MESSAGING"]}})
    else:
        db.users.update_one({"id": gid}, {"$set": {"account_status": restriction}})
    answer = _accept(client, pending)
    assert answer.status_code == 403 and answer.json()["detail"] == NEUTRAL
    assert db.invites.find_one({"id": pending.json()["id"]})["status"] == "pending"


def test_report_read_failure_never_confers_guardian_authority(monkeypatch):
    import asyncio
    from pymongo.errors import OperationFailure
    from core import safeguarding
    from routes.student_guardians import _available_agreement_guardians
    async def unavailable(*args):
        raise OperationFailure("fixture read failure")
    monkeypatch.setattr(safeguarding, "guardian_notice_exceptions", unavailable)
    assert asyncio.run(_available_agreement_guardians(None, "student", ["guardian"])) == set()

def test_staff_issued_adult_must_accept_their_own_documents(client, isolated_app_database):
    db = isolated_app_database
    _, admin = _seed_admin(db, "primary")
    db.student_profiles.insert_one({"id": "adult", "barn_id": "primary", "display_name": "Adult Rider",
                                    "minor_status": "adult", "birthdate": _age_birthdate(24)})
    issued = client.post("/api/student-profiles/adult/issue-login", headers=admin,
                         json={"scope_reference": "adult-login", "email": "adult-rider@example.com", "password": "securepass1"})
    assert issued.status_code == 200, issued.text
    account = db.users.find_one({"email": "adult-rider@example.com"})
    assert account.get("signup_consent_pending") is True and "signup_consent" not in account


def test_user_safe_and_me_hide_the_private_receipt_and_pending_marker(client, isolated_app_database):
    from routes.auth import user_safe
    db = isolated_app_database
    receipt = {"accepted_by_user_id": "synthetic-guardian-receipt", "ip": "192.0.2.17"}
    uid, headers = _seed(db, "rider", "primary", signup_consent=receipt, signup_consent_pending=False)
    me = client.get("/api/auth/me", headers=headers)
    assert me.status_code == 200, me.text
    for visible in (user_safe(db.users.find_one({"id": uid})), me.json()):
        assert "signup_consent" not in visible and "signup_consent_pending" not in visible
        assert receipt["accepted_by_user_id"] not in str(visible) and receipt["ip"] not in str(visible)


def race_first_receipt(monkeypatch, db, uid, update):
    """Run the other committed account change immediately before the receipt compare-and-set."""
    from motor.motor_asyncio import AsyncIOMotorCollection
    previous = AsyncIOMotorCollection.update_one
    observed = []

    async def competing_change(collection, query, mutation, *args, **kwargs):
        if (not observed and collection.name == "users" and query.get("id") == uid
                and "signup_consent" in mutation.get("$set", {})):
            db.users.update_one({"id": uid}, update)
            observed.append(True)
        return await previous(collection, query, mutation, *args, **kwargs)

    monkeypatch.setattr(AsyncIOMotorCollection, "update_one", competing_change)
    return observed


def test_password_change_before_the_mfa_receipt_commit_requires_a_fresh_sign_in(client, isolated_app_database, monkeypatch):
    from core import mfa
    db = isolated_app_database
    secret = mfa.generate_secret()
    uid, _ = _seed(db, "admin", "primary", signup_consent_pending=True, mfa_enabled=True, mfa_secret=secret)
    user = db.users.find_one({"id": uid})
    challenge = client.post("/api/auth/login", json={**accepted_documents(), "email": user["email"], "password": "securepass1"})
    assert challenge.status_code == 200 and challenge.json()["mfa_required"]
    raced = race_first_receipt(monkeypatch, db, uid, {"$set": {"session_version": 1, "password_reset_session_version": 1}})
    verified = client.post("/api/auth/mfa/verify", json={"challenge": challenge.json()["challenge"], "code": mfa.totp_now(secret)})
    assert raced and verified.status_code == 409 and "token" not in verified.json()
    assert "signup_consent" not in db.users.find_one({"id": uid})


@pytest.mark.parametrize("concurrent", [False, True])
def test_existing_account_keeps_first_receipt_when_accepting_a_later_invitation(client, isolated_app_database, monkeypatch, concurrent):
    db = isolated_app_database
    first = {"source": "self_signup", "terms_version": "old-synthetic", "privacy_version": "old-synthetic"}
    uid, _ = _seed(db, "trainer", "primary", **({} if concurrent else {"signup_consent": first}))
    _, admin = _seed_admin(db, "primary")
    invite = _invite(client, admin, db.users.find_one({"id": uid})["email"], "trainer", monkeypatch)
    assert invite.status_code == 200
    raced = race_first_receipt(monkeypatch, db, uid, {"$set": {"signup_consent": first}}) if concurrent else []
    accepted = _accept(client, invite)
    assert accepted.status_code == 200, accepted.text
    assert bool(raced) == concurrent
    assert db.users.find_one({"id": uid})["signup_consent"] == first
    assert db.invites.find_one({"id": invite.json()["id"]})["signup_consent"]["source"] == "invitation"

@pytest.mark.parametrize("workflow,invite_review,needs_consent", [
    ("account_creation", False, False), ("account_creation", True, True), ("messaging", True, False),
])
def test_unknown_age_remains_blocked_outside_existing_account_invitation_review(workflow, invite_review, needs_consent):
    from core.minor_safety import guardian_minor_workflow_gate
    decision = guardian_minor_workflow_gate(
        workflow=workflow, barn_id="primary", students=[{"id": "rider", "barn_id": "primary", "minor_status": "unknown"}],
        guardian_links=[{"id": "linked", "student_profile_id": "rider", "barn_id": "primary", "guardian_user_id": "guardian",
                         "status": "active", "authority_scopes": ["ACCOUNT_CREATION", "MESSAGING"]}],
        existing_account_invitation=invite_review, consent_required=needs_consent)
    assert decision["decision"] == "block" and decision["qualifying_guardian_user_ids"] == []

def test_closed_withholding_report_remains_in_force_until_the_guardian_is_restored(client, isolated_app_database):
    db = isolated_app_database
    gid, guardian, _ = setup_student(db, with_account=False)
    withhold(db, gid)
    report = {"student_profile_id": "student", "about_user_id": gid}
    db.safeguarding_reports.update_one(report, {"$set": {"status": "closed", "outcome": "substantiated"}})
    path = "/api/student-profiles/me/account-agreements"
    assert client.get(path, headers=guardian).json()["requests"] == []
    db.safeguarding_reports.update_one(report, {"$set": {"guardian_restored_at": "2026-11-21T17:00:00Z"}})
    assert len(client.get(path, headers=guardian).json()["requests"]) == 1


def approved_rider_invitation(client, db, monkeypatch):
    gid, guardian, profile = setup_student(db, with_account=True)
    db.barns.insert_one({"id": "primary", "name": "Test Barn", "status": "active"})
    _, admin = _seed_admin(db, "primary")
    child_id = profile["linked_user_id"]
    invite = _invite(client, admin, db.users.find_one({"id": child_id})["email"], "rider", monkeypatch)
    assert _accept(client, invite).status_code == 403
    target = "/api/student-profiles/student/invitation-agreements/" + invite.json()["id"]
    assert client.post(target, headers=guardian, json=accepted_documents()).status_code == 200
    return invite, child_id, gid, admin


@pytest.mark.parametrize("first_command", ["revoke", "accept"])
def test_guarded_membership_and_authorized_revocation_follow_commit_order(client, isolated_app_database, monkeypatch, first_command):
    db = isolated_app_database
    invite, child_id, signer_id, admin = approved_rider_invitation(client, db, monkeypatch)
    # A teen remains eligible when the separate under-13 login lock is enabled.
    monkeypatch.setenv("IDENTITY_FEATURES", "under_13_guardian_profiles")
    serial = "student_contact_authority_revision"
    signer_before = db.users.find_one({"id": signer_id}).get(serial, 0)
    link_before = db.guardian_links.find_one({"id": "link"}).get(serial, 0)

    def revoke():
        response = client.post("/api/student-profiles/student/guardian-links/link/revoke", headers=admin, json={})
        assert response.status_code == 200, response.text

    if first_command == "revoke":
        revoke()
        refused = _accept(client, invite)
        assert refused.status_code == 403 and refused.json()["detail"] == NEUTRAL
        assert db.invites.find_one({"id": invite.json()["id"]})["status"] == "pending"
        assert db.account_memberships.count_documents({"user_id": child_id, "source": "invite"}) == 0
    else:
        accepted = _accept(client, invite)
        assert accepted.status_code == 200, accepted.text
        # The commit claimed both the actual approving person and their exact relationship.
        assert db.users.find_one({"id": signer_id}).get(serial, 0) > signer_before
        assert db.guardian_links.find_one({"id": "link"}).get(serial, 0) > link_before
        revoke()
        assert db.invites.find_one({"id": invite.json()["id"]})["status"] == "accepted"
        assert _accept(client, invite).status_code == 410
        assert db.account_memberships.count_documents({"user_id": child_id, "source": "invite"}) == 1


def test_guarded_membership_failure_rolls_back_account_and_membership_then_retries(client, isolated_app_database, monkeypatch):
    from fastapi import HTTPException
    from routes import invites
    db = isolated_app_database
    invite, child_id, _, _ = approved_rider_invitation(client, db, monkeypatch)
    original = invites.upsert_invite_membership
    entered = []

    async def interrupt_after_write(store, *args, **kwargs):
        await original(store, *args, **kwargs)
        entered.append(getattr(type(store), "_student_contact_transaction", False))
        raise HTTPException(503, "Synthetic interrupted membership write")

    with monkeypatch.context() as failure:
        failure.setattr(invites, "upsert_invite_membership", interrupt_after_write)
        rejected = _accept(client, invite)
    assert rejected.status_code == 503
    assert db.account_memberships.count_documents({"user_id": child_id, "source": "invite"}) == 0
    assert "signup_consent" not in db.users.find_one({"id": child_id})
    assert db.invites.find_one({"id": invite.json()["id"]})["status"] == "pending"
    assert db.onboarding_progress.count_documents({"user_id": child_id}) == 0
    assert entered == [True]
    assert _accept(client, invite).status_code == 200
    assert db.account_memberships.count_documents({"user_id": child_id, "source": "invite"}) == 1


def test_guarded_membership_requires_the_qualifying_signer_inside_the_transaction(client, isolated_app_database, monkeypatch):
    from routes import student_guardians
    db = isolated_app_database
    invite, child_id, _, _ = approved_rider_invitation(client, db, monkeypatch)
    actual = student_guardians._invite_guardians
    sources = []

    async def current_guardians(store, *args):
        transactional = getattr(type(store), "_student_contact_transaction", False)
        sources.append(transactional)
        # A preflight answer cannot authorize a different current answer.
        return set() if transactional else await actual(store, *args)

    monkeypatch.setattr(student_guardians, "_invite_guardians", current_guardians)
    refused = _accept(client, invite)
    assert sources == [False, True]
    assert refused.status_code == 403 and refused.json()["detail"] == NEUTRAL
    assert db.invites.find_one({"id": invite.json()["id"]})["status"] == "pending"
    assert db.account_memberships.count_documents({"user_id": child_id, "source": "invite"}) == 0
