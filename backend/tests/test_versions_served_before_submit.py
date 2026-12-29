"""FF-02-R009 (field edits and interrupted enrollment): the current Terms and Privacy versions are served before submit.

With ``IDENTITY_FEATURES=account_terms`` on, sign-up and invitation acceptance refuse a pair of versions that isn't
the current one (``core/signup_requirements.versions_refusal``), but a page learnt that only when it submitted. The
two public reads those pages already make now also name the current pair, while the switch is on:

- ``GET /api/auth/signup/profile-types`` (the sign-up page);
- ``GET /api/invites/verify`` (the invitation page).

So a page that shows an older version can say so before anything is typed or sent. With the switch off neither read
changes, and nothing is refused over versions, as before.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from core import signup_requirements as rules
from routes.invites import hash_token

BARN = "barn-versions"
PAIR = {"terms_version", "privacy_version"}


def _switch(monkeypatch, on):
    monkeypatch.setenv("IDENTITY_FEATURES", "account_terms" if on else "")


def _invite(db):
    token = uuid4().hex
    db.barns.insert_one({"id": BARN, "name": "Synthetic Barn", "status": "active"})
    db.invites.insert_one({"id": f"inv_{uuid4().hex[:8]}", "token_hash": hash_token(token),
                           "email": "invited@example.invalid", "full_name": "Invited", "role": "horse_owner",
                           "barn_id": BARN, "status": "pending", "invited_by_id": "someone", "invited_by": "Admin",
                           "expires_at": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()})
    return token


def test_with_the_switch_on_the_sign_up_catalog_names_the_current_pair(client, monkeypatch):
    _switch(monkeypatch, True)
    got = client.get("/api/auth/signup/profile-types")
    assert got.status_code == 200, got.text
    body = got.json()
    assert (body.get("terms_version"), body.get("privacy_version")) == (rules.TERMS_VERSION, rules.PRIVACY_VERSION)


def test_with_the_switch_off_the_sign_up_catalog_is_as_before(client, monkeypatch):
    _switch(monkeypatch, False)
    body = client.get("/api/auth/signup/profile-types").json()
    assert not PAIR & set(body)
    assert {"decision", "profile_types", "birthdate_required", "facility_contact_fields"} == set(body)


def test_with_the_switch_on_the_invitation_names_the_current_pair(client, isolated_app_database, monkeypatch):
    _switch(monkeypatch, True)
    token = _invite(isolated_app_database)
    got = client.get(f"/api/invites/verify?token={token}")
    assert got.status_code == 200, got.text
    body = got.json()
    assert (body.get("terms_required"), body.get("terms_version"), body.get("privacy_version")) == (
        True, rules.TERMS_VERSION, rules.PRIVACY_VERSION)


def test_with_the_switch_off_the_invitation_names_no_pair(client, isolated_app_database, monkeypatch):
    _switch(monkeypatch, False)
    token = _invite(isolated_app_database)
    body = client.get(f"/api/invites/verify?token={token}").json()
    assert (body.get("terms_required"), PAIR & set(body)) == (False, set())


@pytest.mark.parametrize("path", ["/api/auth/signup/profile-types", "/api/invites/verify?token=no-such-token"])
def test_the_pair_is_read_without_signing_in(client, isolated_app_database, monkeypatch, path):
    """Both reads are public, as before: the pages that ask for the agreement are signed out."""
    _switch(monkeypatch, True)
    got = client.get(path)
    assert got.status_code in (200, 404), got.text   # an unknown invitation is still not found
    if got.status_code == 200:
        assert PAIR <= set(got.json())
