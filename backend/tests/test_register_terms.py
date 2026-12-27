"""#1587 PR 2: direct registration (POST /auth/register) records the Terms of Service and Privacy Policy versions shown.

The scope note: "the same check [as public sign-up], recorded as `registration`". A registration that sends the two
yeses and the two versions it showed keeps a receipt like sign-up's (`signup_consent`), whose source is
`registration`. The receipt is recorded whatever the switch, as sign-up's is, and leaves in no response but the
person's own export.

Behind IDENTITY_FEATURES=account_terms (off is today's behaviour, tested here too): a registration that didn't show the
current versions, or doesn't say, creates nothing and answers 409 with sign-up's own detail; one without both yeses
creates nothing and answers 422 `agreements_required`, as the agreement at sign-in does. Both are checked before the
age gate, so a stale page is told to reload before anything else.

No screen calls /auth/register today (frontend/src/lib/api.js only lists it among the sign-in endpoints). Fake DB (the
repo's in-process auth harness), no Mongo, no network.
"""
from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path

import pytest

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017/test")
os.environ.setdefault("DB_NAME", "equinesync_test")

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
for _p in (BACKEND, BACKEND / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from test_minor_account_policy import _age_birthdate  # noqa: E402
from test_signup_required_fields import _client  # noqa: E402

from core import signup_requirements as rules  # noqa: E402
from core.helpers import USER_SECRET_FIELDS  # noqa: E402

CURRENT = {"terms_version": rules.TERMS_VERSION, "privacy_version": rules.PRIVACY_VERSION}
YES = {"accept_terms": True, "accept_privacy": True}


@pytest.fixture(autouse=True)
def _audit(monkeypatch):
    captured = []

    async def record(**kwargs):
        captured.append(kwargs)

    monkeypatch.setattr("core.audit.record", record)
    return captured


@pytest.fixture
def switch(monkeypatch):
    """IDENTITY_FEATURES=account_terms on or off, beside another name so the parser reads a list."""
    def _set(on: bool, *more: str):
        names = ["unrelated_switch", *more, *(["account_terms"] if on else [])]
        monkeypatch.setenv("IDENTITY_FEATURES", ",".join(names))
    return _set


@pytest.fixture
def earlier_versions(monkeypatch):
    """Terms 2026-01-01 and Privacy 2026-02-02 published before the current ones, so a pair naming them is stale."""
    monkeypatch.setattr(rules, "PUBLISHED_TERMS_VERSIONS", ("2026-01-01", *rules.PUBLISHED_TERMS_VERSIONS))
    monkeypatch.setattr(rules, "PUBLISHED_PRIVACY_VERSIONS", ("2026-02-02", *rules.PUBLISHED_PRIVACY_VERSIONS))


STALE = {"terms_version": "2026-01-01", "privacy_version": "2026-02-02"}


def _register(client, **over):
    body = {"email": f"reg_{uuid.uuid4().hex[:10]}@example.com", "password": "securepass1", "full_name": "Reg Person",
            **over}
    # A browser string unlike the test client's address ("testclient"), so the receipt's address can't be the browser.
    return client.post("/api/auth/register", json=body, headers={"User-Agent": "fixture-browser/1.0"})


# ------------------------------------------------------------------ switch off: today's behaviour

def test_switch_off_a_registration_without_the_agreement_is_created_as_today(switch):
    switch(False)
    client, db = _client()
    r = _register(client)
    assert r.status_code == 200, r.text
    assert "signup_consent" not in db.users.rows[0]                  # nothing is recorded that wasn't given


def test_switch_off_a_stale_pair_is_recorded_as_shown_never_refused(switch, earlier_versions):
    switch(False)
    client, db = _client()
    r = _register(client, **YES, **STALE)
    assert r.status_code == 200, r.text
    receipt = db.users.rows[0]["signup_consent"]
    assert (receipt["terms_version"], receipt["privacy_version"]) == ("2026-01-01", "2026-02-02")
    assert receipt["versions_presented"] is True and receipt["source"] == "registration"


def test_switch_off_both_yeses_without_versions_record_the_current_pair_as_unconfirmed(switch):
    switch(False)
    client, db = _client()
    r = _register(client, **YES)
    assert r.status_code == 200, r.text
    receipt = db.users.rows[0]["signup_consent"]
    assert {k: receipt[k] for k in ("terms_version", "privacy_version", "versions_presented", "source")} == {
        **CURRENT, "versions_presented": False, "source": "registration"}


@pytest.mark.parametrize("one", [{"accept_terms": True}, {"accept_privacy": True}])
def test_switch_off_one_yes_records_nothing_and_refuses_nothing(switch, _audit, one):
    switch(False)
    client, db = _client()
    r = _register(client, **one, **CURRENT)
    assert r.status_code == 200, r.text
    assert "signup_consent" not in db.users.rows[0]
    assert [a for a in _audit if a.get("action") == "auth.signup_rejected"] == []


# ------------------------------------------------------------------ the receipt (both switch states)

@pytest.mark.parametrize("on", [False, True])
def test_the_versions_shown_are_recorded_as_registration(switch, on):
    switch(on)
    client, db = _client()
    r = _register(client, **YES, **CURRENT)
    assert r.status_code == 200, r.text
    receipt = db.users.rows[0]["signup_consent"]
    assert {k: receipt[k] for k in ("terms_version", "privacy_version", "versions_presented", "source")} == {
        **CURRENT, "versions_presented": True, "source": "registration"}
    assert receipt["terms_accepted_at"] and receipt["terms_accepted_at"] == receipt["privacy_accepted_at"]
    assert receipt["ip"] == "testclient"                              # the request's address, as sign-up records it
    assert "signup_consent" not in r.json()["user"]                  # in no response but the export
    assert "signup_consent" in USER_SECRET_FIELDS


# ------------------------------------------------------------------ switch on: refused before anything is written

@pytest.mark.parametrize("shown", [{}, STALE, {"terms_version": rules.TERMS_VERSION},
                                   {"terms_version": "2099-01-01", "privacy_version": rules.PRIVACY_VERSION}])
def test_switch_on_versions_that_are_not_the_current_ones_create_nothing(switch, _audit, earlier_versions, shown):
    switch(True)
    client, db = _client()
    r = _register(client, **YES, **shown)
    assert r.status_code == 409, r.text
    assert r.json()["detail"] == rules.versions_refusal({}, required=True)   # sign-up's own detail
    assert db.users.rows == []
    refused = [a for a in _audit if a.get("action") == "auth.signup_rejected"]
    assert refused and refused[-1]["metadata"] == {"path": "register", "code": "legal_versions_changed"}


@pytest.mark.parametrize(("choices", "missing"), [
    ({}, ["accept_terms", "accept_privacy"]),
    ({"accept_terms": True}, ["accept_privacy"]),
    ({"accept_privacy": True}, ["accept_terms"]),
    ({"accept_terms": False, "accept_privacy": True}, ["accept_terms"]),
])
def test_switch_on_each_document_needs_its_own_yes(switch, _audit, choices, missing):
    switch(True)
    client, db = _client()
    r = _register(client, **choices, **CURRENT)
    assert r.status_code == 422, r.text
    assert r.json()["detail"] == {"code": "agreements_required", "missing": missing,
                                  "message": "Please agree to the Terms of Service and the Privacy Policy to continue."}
    assert db.users.rows == []
    refused = [a for a in _audit if a.get("action") == "auth.signup_rejected"]
    assert refused and refused[-1]["metadata"] == {"path": "register", "missing": missing}


def test_switch_on_a_yes_must_be_exactly_true(switch):
    switch(True)
    client, db = _client()
    r = client.post("/api/auth/register", json={"email": "reg_text@example.com", "password": "securepass1",
                                                 "full_name": "Reg", "accept_terms": "true", "accept_privacy": 1,
                                                 **CURRENT})
    assert r.status_code == 422, r.text
    assert r.json()["detail"]["missing"] == ["accept_terms", "accept_privacy"]
    assert db.users.rows == []


def test_switch_on_the_versions_are_checked_before_the_age_gate(switch):
    """A stale page reloads first; the age gate answers only a page that showed the current documents."""
    switch(True, "birthdate_required")
    client, db = _client()
    child = _age_birthdate(10)
    r = _register(client, **YES, birthdate=child)
    assert r.status_code == 409, r.text
    r = _register(client, **YES, **CURRENT, birthdate=child)
    assert r.status_code == 403, r.text
    assert db.users.rows == []


def test_switch_on_the_yeses_are_checked_before_the_age_gate(switch):
    switch(True, "birthdate_required")
    client, db = _client()
    r = _register(client, accept_terms=True, **CURRENT, birthdate=_age_birthdate(10))
    assert r.status_code == 422, r.text
    assert r.json()["detail"]["missing"] == ["accept_privacy"]
    assert db.users.rows == []


def test_an_existing_email_is_answered_as_today_whatever_was_shown(switch):
    switch(True)
    client, db = _client()
    first = _register(client, **YES, **CURRENT, email="reg_twice@example.com")
    assert first.status_code == 200, first.text
    again = _register(client, email="reg_twice@example.com")
    assert (again.status_code, again.json()["detail"]) == (400, "Email already registered")
