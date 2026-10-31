"""F-25-2 (26 Sep 2026): an invitee must land in the barn that invited them,
whichever of the two barn collections holds that barn, and an invite whose
barn exists in neither is refused rather than silently rebound to `primary`."""
from __future__ import annotations

import sys
import uuid
from pathlib import Path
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
    return r.json(), client.post("/api/invites/accept", json={"token": token, "password": "securepass1", "full_name": "Trainer A"})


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
    return client.post("/api/invites/accept", json={"token": token, "password": password, "full_name": "Invited", **extra})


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
    accepted = _accept(client, _invite(client, admin, email, "horse_owner", monkeypatch))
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


def test_an_existing_rider_the_barn_records_keeps_the_barn_record_not_a_claimed_age(client, isolated_app_database, monkeypatch):
    from core import barn_joining
    db = isolated_app_database
    uid = f"u_{uuid.uuid4().hex[:10]}"
    email = f"{uid}@example.com"
    db.users.insert_one({"id": uid, "email": email, "full_name": "Solo", "role": "rider",
                         "password_hash": hash_pwd("securepass1"), "email_verified": True,
                         **barn_joining.signup_workspace_fields({"id": uid})})
    db.student_profiles.insert_one({"id": f"sp-{uid}", "barn_id": "elsewhere", "linked_user_id": uid, "minor_status": "unknown"})
    sent, _ = _rider_invite(client, db, monkeypatch, email=email)
    assert _accept(client, sent, birthdate="1980-01-01").status_code == 200
    user = db.users.find_one({"id": uid})
    assert "birthdate" not in user and "minor_status" not in user
