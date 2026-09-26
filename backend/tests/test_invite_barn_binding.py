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
