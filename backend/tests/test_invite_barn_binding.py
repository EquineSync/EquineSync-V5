"""F-25-2 (26 Sep 2026): an invitee must land in the barn that invited them,
whichever of the two barn collections holds that barn, and an invite whose
barn exists in neither is refused rather than silently rebound to `primary`."""
from __future__ import annotations

from _signup_fixtures import presented_versions

import sys
import uuid
from pathlib import Path
import pytest
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.auth import create_token, hash_pwd  # noqa: E402


def _seed_admin(db, barn_id: str):
    uid = f"u_{uuid.uuid4().hex[:10]}"
    db.users.insert_one({"id": uid, "email": f"{uid}@example.com", "full_name": "Facility Admin", "role": "admin",
                         "barn_id": barn_id, "password_hash": hash_pwd("securepass1"), "email_verified": True})
    return uid, {"Authorization": f"Bearer {create_token(uid, 'admin', barn_id)}"}


def _invite_and_accept(client, headers, email, monkeypatch):
    # No mail key: the mailer logs instead of sending and the router returns the accept link.
    monkeypatch.setenv("RESEND_API_KEY", "")
    r = client.post("/api/invites", headers=headers, json={"email": email, "role": "trainer", "full_name": "Trainer A"})
    assert r.status_code == 200, r.text
    accept_url = r.json().get("dev_accept_url")
    assert accept_url, "tests run without a mail key, so the accept link is returned"
    token = parse_qs(urlparse(accept_url).query)["token"][0]
    return r.json(), client.post("/api/invites/accept", json={**presented_versions(), "accept_terms": True, "accept_privacy": True, "token": token, "password": "securepass1", "full_name": "Trainer A"})


def test_invitee_lands_in_a_barn_that_lives_only_in_the_plural_collection(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    barn_id = f"barn_{uuid.uuid4().hex[:8]}"
    db.barns.insert_one({"id": barn_id, "name": "Plural Barn", "created_at": "2026-09-26T00:00:00Z"})
    _, headers = _seed_admin(db, barn_id)
    email = f"t_{uuid.uuid4().hex[:8]}@example.com"
    invite, accepted = _invite_and_accept(client, headers, email, monkeypatch)
    assert accepted.status_code == 200, accepted.text
    assert invite["barn_id"] == barn_id
    user = db.users.find_one({"email": email})
    assert user["barn_id"] == barn_id and user["role"] == "trainer"
    membership = db.account_memberships.find_one({"user_id": user["id"]})
    assert membership["barn_id"] == barn_id
    assert db.onboarding_progress.find_one({"user_id": user["id"]})["barn_id"] == barn_id


def test_invitee_lands_in_a_barn_that_lives_only_in_the_singular_collection(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    barn_id = f"barn_{uuid.uuid4().hex[:8]}"
    db.barn.insert_one({"id": barn_id, "name": "Singular Barn", "created_at": "2026-09-26T00:00:00Z"})
    _, headers = _seed_admin(db, barn_id)
    email = f"t_{uuid.uuid4().hex[:8]}@example.com"
    invite, accepted = _invite_and_accept(client, headers, email, monkeypatch)
    assert accepted.status_code == 200, accepted.text
    assert db.users.find_one({"email": email})["barn_id"] == barn_id


def test_an_invite_whose_barn_exists_nowhere_is_refused_not_rebound(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    barn_id = f"barn_{uuid.uuid4().hex[:8]}"  # deliberately in neither collection
    _, headers = _seed_admin(db, barn_id)
    email = f"t_{uuid.uuid4().hex[:8]}@example.com"
    _, accepted = _invite_and_accept(client, headers, email, monkeypatch)
    assert accepted.status_code == 409, accepted.text
    assert "no longer exists" in accepted.json()["detail"]
    assert db.users.find_one({"email": email}) is None



# ---- FD-2026-10-05-47: an account a barn adds belongs to that barn ----------

def _seed(db, role, barn_id, **extra):
    uid = f"u_{uuid.uuid4().hex[:10]}"
    db.users.insert_one({"id": uid, "email": f"{uid}@example.com", "full_name": role, "role": role, "barn_id": barn_id,
                         "password_hash": hash_pwd("securepass1"), "email_verified": True, **extra})
    return uid, {"Authorization": f"Bearer {create_token(uid, role, barn_id)}"}


def _invite(client, headers, email, role, monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "")
    return client.post("/api/invites", headers=headers, json={"email": email, "role": role, "full_name": "Invited"})


def _accept(client, invite_response, password="securepass1", **extra):
    token = parse_qs(urlparse(invite_response.json()["dev_accept_url"]).query)["token"][0]
    return client.post("/api/invites/accept", json={**presented_versions(), "accept_terms": True, "accept_privacy": True, "token": token, "password": password, "full_name": "Invited", **extra})


def test_a_new_account_added_by_a_barn_is_in_that_barn_and_is_never_offered_create_or_join(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    barn_id = f"barn_{uuid.uuid4().hex[:8]}"
    db.barns.insert_one({"id": barn_id, "name": "Inviting Barn"})
    _, admin = _seed(db, "admin", barn_id)
    email = f"o_{uuid.uuid4().hex[:8]}@example.com"
    accepted = _accept(client, _invite(client, admin, email, "horse_owner", monkeypatch))
    assert accepted.status_code == 200, accepted.text
    user = db.users.find_one({"email": email})
    assert user["barn_id"] == barn_id and user.get("workspace") != "private"
    mine = client.get("/api/barn-access", headers={"Authorization": f"Bearer {accepted.json()['token']}"}).json()
    assert mine["workspace"] == "barn" and mine["can_create_barn"] is False and mine["can_request_to_join"] is False


def test_an_account_that_signed_up_on_its_own_is_attached_to_the_barn_that_invites_it(client, isolated_app_database, monkeypatch):
    from core import barn_joining
    db = isolated_app_database
    barn_id = f"barn_{uuid.uuid4().hex[:8]}"
    db.barns.insert_one({"id": barn_id, "name": "Inviting Barn"})
    _, admin = _seed(db, "admin", barn_id)
    uid = f"u_{uuid.uuid4().hex[:10]}"
    email = f"{uid}@example.com"
    private = barn_joining.signup_workspace_fields({"id": uid})
    db.users.insert_one({"id": uid, "email": email, "full_name": "Solo", "role": "rider", "password_hash": hash_pwd("securepass1"),
                         "email_verified": True, **private})
    invite = _invite(client, admin, email, "horse_owner", monkeypatch)
    missing_date = _accept(client, invite)
    assert missing_date.status_code == 422
    assert missing_date.json()["detail"]["code"] == "invite_birthdate_required"
    assert db.invites.find_one({"email": email})["status"] == "pending"
    accepted = _accept(client, invite, birthdate="1988-07-09")
    assert accepted.status_code == 200, accepted.text
    user = db.users.find_one({"id": uid})
    assert (user["barn_id"], user["role"], user["workspace"]) == (barn_id, "horse_owner", "barn")
    assert user["previous_workspace_id"] == private["barn_id"]
    membership = db.account_memberships.find_one({"user_id": uid, "source": "invite"})
    assert membership["barn_id"] == barn_id and membership["is_primary"] is True


def test_an_account_already_in_another_barn_is_not_moved_by_an_invitation(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    barn_a, barn_b = f"barn_{uuid.uuid4().hex[:8]}", f"barn_{uuid.uuid4().hex[:8]}"
    db.barns.insert_many([{"id": barn_a, "name": "A"}, {"id": barn_b, "name": "B"}])
    _, admin_b = _seed(db, "admin", barn_b)
    uid, _ = _seed(db, "trainer", barn_a)
    email = db.users.find_one({"id": uid})["email"]
    accepted = _accept(client, _invite(client, admin_b, email, "horse_owner", monkeypatch))
    assert accepted.status_code == 200, accepted.text
    user = db.users.find_one({"id": uid})
    assert user["barn_id"] == barn_a and user["role"] == "trainer"


def test_a_trainer_invites_clients_into_their_barn_and_not_staff(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    barn_id = f"barn_{uuid.uuid4().hex[:8]}"
    db.barns.insert_one({"id": barn_id, "name": "Trainer's Barn"})
    trainer_id, trainer = _seed(db, "trainer", barn_id)
    _, other_trainer = _seed(db, "trainer", barn_id)
    _, groom = _seed(db, "groom", barn_id)
    for role in ("groom", "barn_manager", "admin", "trainer"):
        assert _invite(client, trainer, f"x_{uuid.uuid4().hex[:6]}@example.com", role, monkeypatch).status_code == 403, role
    assert _invite(client, groom, f"x_{uuid.uuid4().hex[:6]}@example.com", "rider", monkeypatch).status_code == 403
    email = f"r_{uuid.uuid4().hex[:8]}@example.com"
    sent = _invite(client, trainer, email, "rider", monkeypatch)
    assert sent.status_code == 200 and sent.json()["barn_id"] == barn_id
    assert [i["email"] for i in client.get("/api/invites", headers=trainer).json()] == [email]
    assert client.get("/api/invites", headers=other_trainer).json() == []
    assert client.post(f"/api/invites/{sent.json()['id']}/revoke", headers=other_trainer).status_code == 404
    accepted = _accept(client, sent, birthdate="1990-03-04")  # FF-04-R008: a rider invite records a birthdate
    assert accepted.status_code == 200
    user = db.users.find_one({"email": email})
    assert user["barn_id"] == barn_id and user["role"] == "rider" and user.get("workspace") != "private"
    assert db.invites.find_one({"email": email})["invited_by_id"] == trainer_id



# ---------------------------------------------------------------------------
# FF-04-R008: a rider invitation is accepted only with an adult date of birth
# ---------------------------------------------------------------------------

def _rider_invite(client, db, monkeypatch, email=None):
    barn_id = f"barn_{uuid.uuid4().hex[:8]}"
    db.barns.insert_one({"id": barn_id, "name": "Rider Barn"})
    _, trainer = _seed(db, "trainer", barn_id)
    email = email or f"r_{uuid.uuid4().hex[:8]}@example.com"
    sent = _invite(client, trainer, email, "rider", monkeypatch)
    assert sent.status_code == 200, sent.text
    return sent, email


def test_a_rider_invitation_needs_a_date_of_birth(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    sent, email = _rider_invite(client, db, monkeypatch)
    refused = _accept(client, sent)
    assert refused.status_code == 422 and "date of birth" in refused.json()["detail"]
    assert db.users.find_one({"email": email}) is None
    assert db.invites.find_one({"email": email})["status"] == "pending"


def test_an_adult_rider_accepts_and_the_account_records_the_age(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    sent, email = _rider_invite(client, db, monkeypatch)
    assert _accept(client, sent, birthdate="1988-07-09").status_code == 200
    user = db.users.find_one({"email": email})
    assert (user["birthdate"], user["minor_status"]) == ("1988-07-09", "adult")


def test_a_minor_cannot_accept_a_rider_invitation_and_is_sent_to_the_guardian_flow(client, isolated_app_database, monkeypatch):
    from datetime import date
    db = isolated_app_database
    teen = date.today().replace(year=date.today().year - 15, day=1).isoformat()
    child = date.today().replace(year=date.today().year - 10, day=1).isoformat()
    for birthdate in (teen, child, "not-a-date"):
        sent, email = _rider_invite(client, db, monkeypatch)
        refused = _accept(client, sent, birthdate=birthdate)
        assert refused.status_code == 403, (birthdate, refused.text)
        assert db.users.find_one({"email": email}) is None
        assert db.invites.find_one({"email": email})["status"] == "pending"


def test_an_existing_account_with_a_recorded_age_is_not_asked_again(client, isolated_app_database, monkeypatch):
    from core import barn_joining
    db = isolated_app_database
    uid = f"u_{uuid.uuid4().hex[:10]}"
    email = f"{uid}@example.com"
    db.users.insert_one({"id": uid, "email": email, "full_name": "Solo", "role": "rider", "minor_status": "adult",
                         "password_hash": hash_pwd("securepass1"), "email_verified": True,
                         **barn_joining.signup_workspace_fields({"id": uid})})
    sent, _ = _rider_invite(client, db, monkeypatch, email=email)
    assert _accept(client, sent).status_code == 200
    assert db.users.find_one({"id": uid})["minor_status"] == "adult"


def test_a_wrong_password_is_refused_before_any_age_is_written(client, isolated_app_database, monkeypatch):
    from core import barn_joining
    db = isolated_app_database
    uid = f"u_{uuid.uuid4().hex[:10]}"
    email = f"{uid}@example.com"
    db.users.insert_one({"id": uid, "email": email, "full_name": "Solo", "role": "rider",
                         "password_hash": hash_pwd("securepass1"), "email_verified": True,
                         **barn_joining.signup_workspace_fields({"id": uid})})
    sent, _ = _rider_invite(client, db, monkeypatch, email=email)
    assert _accept(client, sent, password="wrongpass99", birthdate="1980-01-01").status_code == 401
    assert "birthdate" not in db.users.find_one({"id": uid})


def test_a_non_rider_invitation_ignores_a_date_of_birth(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    barn_id = f"barn_{uuid.uuid4().hex[:8]}"
    db.barns.insert_one({"id": barn_id, "name": "Groom Barn"})
    _, admin = _seed(db, "admin", barn_id)
    email = f"g_{uuid.uuid4().hex[:8]}@example.com"
    assert _accept(client, _invite(client, admin, email, "groom", monkeypatch), birthdate="2015-01-01").status_code == 200
    user = db.users.find_one({"email": email})
    assert user["role"] == "groom" and "birthdate" not in user and "minor_status" not in user


def test_an_existing_rider_with_no_age_is_asked_only_after_the_password_checks(client, isolated_app_database, monkeypatch):
    from core import barn_joining
    db = isolated_app_database
    uid = f"u_{uuid.uuid4().hex[:10]}"
    email = f"{uid}@example.com"
    db.users.insert_one({"id": uid, "email": email, "full_name": "Solo", "role": "rider",
                         "password_hash": hash_pwd("securepass1"), "email_verified": True,
                         **barn_joining.signup_workspace_fields({"id": uid})})
    sent, _ = _rider_invite(client, db, monkeypatch, email=email)
    assert _accept(client, sent, password="wrongpass99").status_code == 401  # not 422: the token learns nothing
    assert _accept(client, sent).status_code == 422
    assert _accept(client, sent, birthdate="1984-02-03").status_code == 200
    assert db.users.find_one({"id": uid})["minor_status"] == "adult"


@pytest.mark.parametrize("profile_points_to_account", [True, False])
def test_an_existing_rider_the_barn_records_keeps_the_barn_record_not_a_claimed_age(client, isolated_app_database, monkeypatch, profile_points_to_account):
    from core import barn_joining
    db = isolated_app_database
    uid = f"u_{uuid.uuid4().hex[:10]}"
    email = f"{uid}@example.com"
    db.users.insert_one({"id": uid, "email": email, "full_name": "Solo", "role": "rider",
                         "password_hash": hash_pwd("securepass1"), "email_verified": True,
                         **barn_joining.signup_workspace_fields({"id": uid})})
    student_id = f"sp-{uid}"
    guardian_id, guardian = _seed(db, "parent", "elsewhere")
    if not profile_points_to_account:
        db.users.update_one({"id": uid}, {"$set": {"student_profile_id": student_id}})
    db.student_profiles.insert_one({"id": student_id, "barn_id": "elsewhere", **({"linked_user_id": uid} if profile_points_to_account else {}),
                                    "display_name": "Solo", "minor_status": "unknown"})
    db.guardian_links.insert_one({"id": "guardian-link", "student_profile_id": student_id, "barn_id": "elsewhere",
                                 "guardian_user_id": guardian_id, "status": "active", "authority_scopes": ["ACCOUNT_CREATION"]})
    sent, _ = _rider_invite(client, db, monkeypatch, email=email)
    assert _accept(client, sent, birthdate="1980-01-01").status_code == 403
    approved = client.post(f"/api/student-profiles/{student_id}/invitation-agreements/{sent.json()['id']}",
                           headers=guardian, json={**presented_versions(), "accept_terms": True, "accept_privacy": True})
    assert approved.status_code == 200, approved.text
    accepted = _accept(client, sent, birthdate="1980-01-01")
    assert accepted.status_code == 200, accepted.text
    user = db.users.find_one({"id": uid})
    assert "birthdate" not in user and "minor_status" not in user
    assert db.student_profiles.find_one({"id": student_id})["minor_status"] == "unknown"
    assert user["signup_consent"]["accepted_by_user_id"] == guardian_id


def test_invitation_needs_both_agreements_before_membership(client, isolated_app_database, monkeypatch):
    from core import signup_requirements as rules
    db = isolated_app_database
    _, manager = _seed_admin(db, "primary")
    for existing in (False, True):
        if existing:
            uid, _ = _seed(db, "trainer", "primary")
            email = db.users.find_one({"id": uid})["email"]
        else:
            email = "new-terms-invite@example.com"
        invite = _invite(client, manager, email, "trainer", monkeypatch)
        assert invite.status_code == 200, invite.text
        token = parse_qs(urlparse(invite.json()["dev_accept_url"]).query)["token"][0]
        body = {"token": token, "password": "securepass1", "full_name": "Invited"}
        for choices in ({}, {"accept_terms": True}, {"accept_privacy": True}):
            response = client.post("/api/invites/accept", json={**body, **choices})
            assert response.status_code == 422
            assert db.invites.find_one({"id": invite.json()["id"]})["status"] == "pending"
            if not existing:
                assert db.users.find_one({"email": email}) is None
        response = client.post("/api/invites/accept", json={**presented_versions(), **body, "accept_terms": True, "accept_privacy": True})
        assert response.status_code == 200, response.text
        receipt = db.invites.find_one({"id": invite.json()["id"]})["signup_consent"]
        assert receipt["terms_version"] == rules.TERMS_VERSION
        assert receipt["privacy_version"] == rules.PRIVACY_VERSION
        assert receipt["source"] == "invitation"
        assert db.users.find_one({"email": email})["signup_consent"] == receipt


def test_provisioned_barn_admin_personally_accepts_before_first_session(client, isolated_app_database):
    from core import signup_requirements as rules
    db = isolated_app_database
    _, founder = _seed_admin(db, "primary")
    creds = {"email": "new-admin-agreement@example.com", "password": "securepass1"}
    provisioned = client.post("/api/barns", headers=founder, json={
        **presented_versions(),
        "name": "New barn", "admin_email": creds["email"], "admin_password": creds["password"],
        "admin_full_name": "New Admin", "accept_terms": True, "accept_privacy": True,
    })
    assert provisioned.status_code == 200, provisioned.text
    assert not db.users.find_one({"email": creds["email"]}).get("signup_consent")
    first = client.post("/api/auth/login", json=creds)
    assert first.status_code == 403
    assert first.json()["detail"]["code"] == "legal_acceptance_required"
    assert not db.users.find_one({"email": creds["email"]}).get("signup_consent")
    accepted = client.post("/api/auth/login", json={**presented_versions(), **creds, "accept_terms": True, "accept_privacy": True})
    assert accepted.status_code == 200 and accepted.json().get("token"), accepted.text
    record = db.users.find_one({"email": creds["email"]})["signup_consent"]
    assert record["terms_version"] == rules.TERMS_VERSION
    assert record["privacy_version"] == rules.PRIVACY_VERSION
    assert record["source"] == "provisioned_login"
    assert client.post("/api/auth/login", json=creds).status_code == 200


def test_only_the_qualifying_guardian_can_accept_for_the_rider(client, isolated_app_database, monkeypatch):
    from core import signup_requirements as rules
    from core.minor_safety import GUARDIAN_WORKFLOW_CONSENT_COLLECTION
    from test_minor_account_policy import _age_birthdate
    db = isolated_app_database
    guardian, parent = _seed(db, "parent", "private-home")
    outsider, other = _seed(db, "parent", "private-home")
    _, manager = _seed(db, "admin", "primary")
    student_id, consent_id = "agreement-student", "agreement-consent"
    db.student_profiles.insert_one({"id": student_id, "barn_id": "primary", "minor_status": "minor_13_to_17",
                                    "birthdate": _age_birthdate(15), "display_name": "Rider", "status": "lesson_ready"})
    db.guardian_links.insert_one({"id": "agreement-link", "student_profile_id": student_id, "barn_id": "primary",
                                  "guardian_user_id": guardian, "status": "active", "authority_scopes": ["ACCOUNT_CREATION"]})
    db[GUARDIAN_WORKFLOW_CONSENT_COLLECTION].insert_one({"id": consent_id, "student_profile_id": student_id,
        "barn_id": "primary", "guardian_user_id": guardian, "status": "granted", "workflow": "account_creation",
        "scope_reference": "rider-login", "policy_version": "v1"})
    url = f"/api/student-profiles/{student_id}/account-agreements/{consent_id}"
    choices = {**presented_versions(), "accept_terms": True, "accept_privacy": True}
    assert client.get("/api/student-profiles/me/account-agreements", headers=other).json()["requests"] == []
    assert client.post(url, headers=other, json=choices).status_code == 404
    assert client.post(url, headers=manager, json=choices).status_code == 404
    assert client.post(url, headers=parent, json={**choices, "accept_terms": False}).status_code == 422
    pending = client.get("/api/student-profiles/me/account-agreements", headers=parent)
    assert pending.json()["requests"] == [{"consent_id": consent_id, "student_id": student_id, "name": "Rider"}]
    stale = client.post(url, headers=parent, json={**choices, "terms_version": "previous"})
    assert stale.status_code == 409
    assert not db[GUARDIAN_WORKFLOW_CONSENT_COLLECTION].find_one({"id": consent_id}).get("signup_consent")
    result = client.post(url, headers=parent, json=choices)
    assert result.status_code == 200, result.text
    assert client.get("/api/student-profiles/me/account-agreements", headers=parent).json()["requests"] == []
    source = db[GUARDIAN_WORKFLOW_CONSENT_COLLECTION].find_one({"id": consent_id})["signup_consent"]
    assert source["accepted_by_user_id"] == guardian
    assert source["terms_version"] == rules.TERMS_VERSION and source["privacy_version"] == rules.PRIVACY_VERSION
    response = client.post(f"/api/student-profiles/{student_id}/issue-login", headers=manager,
        json={"email": "approved-child@example.com", "scope_reference": "rider-login", "password": "securepass1"})
    assert response.status_code == 200, response.text
    assert db.users.find_one({"id": response.json()["user_id"]})["signup_consent"] == source
    monkeypatch.setattr(rules, "TERMS_VERSION", "new-edition")
    # An already-issued login has no remaining account-creation request.
    assert client.get("/api/student-profiles/me/account-agreements", headers=parent).json()["requests"] == []
    assert client.post(url, headers=parent, json={**presented_versions(), "accept_terms": True, "accept_privacy": True}).status_code == 403


def test_provisioned_account_records_agreement_only_after_its_second_factor(client, isolated_app_database):
    from core import mfa
    db = isolated_app_database
    uid, _ = _seed(db, "admin", "primary", signup_consent_pending=True, mfa_enabled=True,
                   mfa_secret=mfa.generate_secret())
    user = db.users.find_one({"id": uid})
    credentials = {"email": user["email"], "password": "securepass1"}
    assert client.post("/api/auth/login", json=credentials).status_code == 403
    challenge = client.post("/api/auth/login", json={**presented_versions(), **credentials, "accept_terms": True, "accept_privacy": True})
    assert challenge.status_code == 200 and challenge.json()["mfa_required"], challenge.text
    assert db.users.find_one({"id": uid}).get("signup_consent") is None
    request = {"challenge": challenge.json()["challenge"], "code": "invalid"}
    assert client.post("/api/auth/mfa/verify", json=request).status_code == 401
    assert db.users.find_one({"id": uid}).get("signup_consent") is None
    session = client.post("/api/auth/mfa/verify", json={**request, "code": mfa.totp_now(user["mfa_secret"])})
    assert session.status_code == 200 and session.json().get("token"), session.text
    assert db.users.find_one({"id": uid})["signup_consent"]["source"] == "provisioned_login"


def test_guardian_acceptance_is_specific_to_this_invitation(client, isolated_app_database, monkeypatch):
    from test_minor_account_policy import _age_birthdate
    db = isolated_app_database
    parent_id, parent = _seed(db, "parent", "other-home")
    child_id, _ = _seed(db, "rider", "primary", student_profile_id="specific", birthdate=_age_birthdate(15))
    child = db.users.find_one({"id": child_id})
    for barn in ("barn-alpha", "barn-beta"):
        db.barns.insert_one({"id": barn, "name": barn})
    db.student_profiles.insert_one({"id": "specific", "linked_user_id": child_id, "barn_id": "primary",
        "display_name": "Teen", "birthdate": _age_birthdate(15), "minor_status": "minor_13_to_17"})
    db.guardian_links.insert_one({"id": "specific-link", "student_profile_id": "specific", "barn_id": "primary",
        "guardian_user_id": parent_id, "status": "active", "authority_scopes": ["ACCOUNT_CREATION"]})
    sent = []
    for barn in ("barn-alpha", "barn-beta"):
        _, manager = _seed_admin(db, barn)
        invitation = _invite(client, manager, child["email"], "rider", monkeypatch)
        assert invitation.status_code == 200, invitation.text
        sent.append(invitation)
        response = _accept(client, invitation)
        assert response.status_code == 403
    requests = client.get("/api/student-profiles/me/account-agreements", headers=parent)
    assert {r["invite_id"] for r in requests.json()["requests"]} == {i.json()["id"] for i in sent}
    assert all("token" not in r and "token_hash" not in r for r in requests.json()["requests"])
    first, second = sent
    assert {r["barn_name"] for r in requests.json()["requests"]} == {"barn-alpha", "barn-beta"}
    target = "/api/student-profiles/specific/invitation-agreements/" + first.json()["id"]
    stale = client.post(target, headers=parent, json={**presented_versions(), "privacy_version": "previous",
                                                    "accept_terms": True, "accept_privacy": True})
    assert stale.status_code == 409
    assert not db.invites.find_one({"id": first.json()["id"]})["guardian_legal_request"].get("receipt")
    granted = client.post(target, headers=parent, json={**presented_versions(), "accept_terms": True, "accept_privacy": True})
    assert granted.status_code == 200, granted.text
    assert _accept(client, second).status_code == 403
    joined = _accept(client, first)
    assert joined.status_code == 200, joined.text
    receipt = db.invites.find_one({"id": first.json()["id"]})["signup_consent"]
    assert receipt["invite_id"] == first.json()["id"]
    assert receipt["accepted_by_user_id"] == parent_id
    assert db.invites.find_one({"id": second.json()["id"]})["status"] == "pending"


@pytest.mark.parametrize("version_field", ["terms_version", "privacy_version"])
def test_invitation_refuses_an_agreement_after_publication(client, isolated_app_database, monkeypatch, version_field):
    from core import signup_requirements as rules
    db = isolated_app_database
    _, admin = _seed_admin(db, "primary")
    email = "publication@example.com"
    invite = _invite(client, admin, email, "trainer", monkeypatch)
    displayed = {"terms_version": rules.TERMS_VERSION, "privacy_version": rules.PRIVACY_VERSION}
    monkeypatch.setattr(rules, version_field.upper(), "new-edition")
    stale = _accept(client, invite, **displayed)
    assert stale.status_code == 409
    assert stale.json()["detail"]["code"] == "legal_versions_changed"
    assert db.users.find_one({"email": email}) is None
    assert db.invites.find_one({"email": email})["status"] == "pending"
    accepted = _accept(client, invite, **{**displayed, version_field: "new-edition"})
    assert accepted.status_code == 200, accepted.text
    assert db.users.find_one({"email": email})["signup_consent"][version_field] == "new-edition"


def test_publication_during_an_mfa_challenge_requires_review_before_a_session(client, isolated_app_database, monkeypatch):
    from core import mfa, signup_requirements as rules
    db = isolated_app_database
    secret = mfa.generate_secret()
    uid, _ = _seed(db, "admin", "primary", signup_consent_pending=True, mfa_enabled=True, mfa_secret=secret)
    email = db.users.find_one({"id": uid})["email"]
    creds = {"email": email, "password": "securepass1"}
    reviewed = {**presented_versions(), "accept_terms": True, "accept_privacy": True}
    challenge = client.post("/api/auth/login", json={**creds, **reviewed}).json()["challenge"]
    monkeypatch.setattr(rules, "PRIVACY_VERSION", "revised")
    stale = client.post("/api/auth/mfa/verify", json={"challenge": challenge, "code": mfa.totp_now(secret)})
    assert stale.status_code == 403
    assert stale.json()["detail"]["code"] == "legal_acceptance_required"
    assert db.users.find_one({"id": uid}).get("signup_consent") is None
    assert client.post("/api/auth/login", json={**creds, **reviewed}).status_code == 409
    retry = client.post("/api/auth/login", json={**creds, **reviewed, "privacy_version": "revised"})
    assert retry.status_code == 200 and retry.json()["mfa_required"]
    assert db.users.find_one({"id": uid}).get("signup_consent") is None
    finished = client.post("/api/auth/mfa/verify", json={"challenge": retry.json()["challenge"], "code": mfa.totp_now(secret)})
    assert finished.status_code == 200 and finished.json().get("token"), finished.text
    assert db.users.find_one({"id": uid})["signup_consent"]["privacy_version"] == "revised"
