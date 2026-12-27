"""#1587 PR 1 — public sign-up records the versions the person was shown.

The sign-up page sends the Terms of Service and Privacy Policy versions it
displayed beside the two boxes, and the receipt records the versions shown,
whether or not they are still current. The receipt leaves in no response
except the person's own account export.

Behind ``IDENTITY_FEATURES=account_terms`` (off is today's behaviour, tested
here too): a sign-up whose versions aren't the current ones, or that sends
none, creates nothing and answers 409 ``legal_versions_changed`` naming the
current versions, checked before the other fields; its words fit both a page
that can reload and an installed app that must update. A role-only rider or
parent sign-up must agree to both documents. With the switch off no sign-up
is refused over versions: the web app and the native app (which bundles the
web build, so its versions change only with a store release) keep working
after a version change.

Only versions that were published count as shown: anything else a client
sends is recorded as unconfirmed, never as a version.

Fake DB (the repo's in-process auth harness), no Mongo, no network.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017/test")
os.environ.setdefault("DB_NAME", "equinesync_test")

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
for _p in (BACKEND, BACKEND / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from _signup_fixtures import signup_fields  # noqa: E402
from test_minor_account_policy import _age_birthdate  # noqa: E402
from test_signup_required_fields import BASE, _client  # noqa: E402

from core import signup_requirements as rules  # noqa: E402

CURRENT = {"terms_version": rules.TERMS_VERSION, "privacy_version": rules.PRIVACY_VERSION}


@pytest.fixture(autouse=True)
def _audit(monkeypatch):
    captured = []

    async def record(**kwargs):
        captured.append(kwargs)

    monkeypatch.setattr("core.audit.record", record)
    return captured


@pytest.fixture
def switch(monkeypatch):
    """Turn IDENTITY_FEATURES=account_terms on or off, keeping any other switch named."""
    def _set(on: bool):
        others = "unrelated_switch"  # another name, so the parser reads a list
        monkeypatch.setenv("IDENTITY_FEATURES", f"{others},account_terms" if on else others)
    return _set


def _owner(**over):
    body = {**BASE, "role": "horse_owner", **signup_fields("horse_owner")}
    body.update(over)
    return body


# ---------------------------------------------------------------------------
# The switch
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(("raw", "on"), [
    (None, False), ("", False), ("birthdate_required", False), ("account_terms_x", False),
    ("account_terms", True), (" Account_Terms ", True), ("birthdate_required, account_terms", True),
])
def test_the_switch_is_one_name_in_the_identity_list(raw, on):
    env = {} if raw is None else {"IDENTITY_FEATURES": raw}
    assert rules.account_terms_enabled(env) is on


# ---------------------------------------------------------------------------
# The versions shown are the versions recorded (both switch states)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("on", [False, True])
def test_the_versions_sent_are_checked_and_recorded(switch, on):
    switch(on)
    client, db = _client()
    r = client.post("/api/auth/signup", json=_owner(**CURRENT))
    assert r.status_code == 200, r.text
    receipt = db.users.rows[0]["signup_consent"]
    assert receipt["terms_version"] == rules.TERMS_VERSION
    assert receipt["privacy_version"] == rules.PRIVACY_VERSION
    assert receipt["versions_presented"] is True
    assert receipt["source"] == "marketplace_signup"
    assert receipt["terms_accepted_at"] == receipt["privacy_accepted_at"]


# An earlier published Terms version beside the current Privacy Policy (``earlier_versions`` publishes it).
STALE = {"terms_version": "2026-01-01", "privacy_version": rules.PRIVACY_VERSION}


@pytest.fixture
def earlier_versions(monkeypatch):
    """Terms 2026-01-01 and Privacy 2026-02-02 as versions published before the current ones, so a pair naming them
    is stale, not unconfirmed. Different dates, so each version is checked against its own document's list."""
    monkeypatch.setattr(rules, "PUBLISHED_TERMS_VERSIONS", ("2026-01-01", *rules.PUBLISHED_TERMS_VERSIONS))
    monkeypatch.setattr(rules, "PUBLISHED_PRIVACY_VERSIONS", ("2026-02-02", *rules.PUBLISHED_PRIVACY_VERSIONS))


NOT_A_PAIR = [
    {"terms_version": rules.TERMS_VERSION},
    {"privacy_version": rules.PRIVACY_VERSION},
    {"terms_version": rules.TERMS_VERSION + " ", "privacy_version": rules.PRIVACY_VERSION},
    {"terms_version": "", "privacy_version": ""},
    {"terms_version": "<b>9999-99-99</b>", "privacy_version": rules.PRIVACY_VERSION},
    {"terms_version": "2026-9-14", "privacy_version": rules.PRIVACY_VERSION},
    # Shaped like a version, but never published.
    {"terms_version": "2099-01-01", "privacy_version": rules.PRIVACY_VERSION},
    {"terms_version": rules.TERMS_VERSION, "privacy_version": "9999-99-99"},
    {"terms_version": "\u0662\u0660\u0662\u0666-\u0660\u0669-\u0661\u0664", "privacy_version": rules.PRIVACY_VERSION},
    # Not strings at all.
    {"terms_version": 20260914, "privacy_version": rules.PRIVACY_VERSION},
    {"terms_version": [rules.TERMS_VERSION], "privacy_version": {"v": rules.PRIVACY_VERSION}},
]


# Every version each document has been published at, oldest first, as of this test. A later version change appends to
# the lists in core/signup_requirements.py; these stay a prefix of them.
TERMS_HISTORY = ("2026-09-14", "2026-12-27")
PRIVACY_HISTORY = ("2026-09-14", "2026-12-15", "2026-12-17", "2026-12-26", "2026-12-27", "2026-12-28")  # #2018 published 2026-12-15


@pytest.mark.parametrize(("published", "history", "current"), [
    ("PUBLISHED_TERMS_VERSIONS", TERMS_HISTORY, "TERMS_VERSION"),
    ("PUBLISHED_PRIVACY_VERSIONS", PRIVACY_HISTORY, "PRIVACY_VERSION"),
])
def test_the_current_versions_are_published_and_no_version_is_dropped(published, history, current):
    """A version change adds the new date and keeps the earlier ones, so an older page's pair is still recorded."""
    listed = getattr(rules, published)
    assert isinstance(listed, tuple) and all(isinstance(v, str) for v in listed)
    assert listed[:len(history)] == history  # no earlier version dropped, replaced or reordered
    assert listed[-1] == getattr(rules, current)  # the newest is the current one
    assert len(set(listed)) == len(listed)


@pytest.mark.parametrize("shown", [
    STALE,
    {"terms_version": rules.TERMS_VERSION, "privacy_version": "2026-02-02"},
    *NOT_A_PAIR,
])
def test_switch_on_a_version_that_is_not_current_creates_nothing_and_names_the_current_ones(switch, _audit, shown,
                                                                                           earlier_versions):
    switch(True)
    client, db = _client()
    r = client.post("/api/auth/signup", json=_owner(**shown))
    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert detail["code"] == "legal_versions_changed"
    assert detail["terms_version"] == rules.TERMS_VERSION and detail["privacy_version"] == rules.PRIVACY_VERSION
    # An installed app that predates this answer shows these words as they are, and a reload can't help it.
    assert "Reload the page" in detail["message"] and "update the app" in detail["message"]
    assert db.users.rows == []
    refused = [c for c in _audit if c["action"] == "auth.signup_rejected"]
    assert len(refused) == 1 and refused[0]["status_code"] == 409 and refused[0]["outcome"] == "denied"
    # The trail keeps the role, the profile type and the code: none of the versions sent.
    assert refused[0]["metadata"] == {"role": "horse_owner", "profile_type": None, "code": "legal_versions_changed"}


def test_switch_on_the_version_check_runs_before_the_field_check(switch):
    """A stale form is told to reload first: fixing the other fields would be lost on the reload."""
    switch(True)
    client, db = _client()
    r = client.post("/api/auth/signup", json={**BASE, "role": "trainer", **STALE})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "legal_versions_changed"
    assert db.users.rows == []


def test_switch_off_a_stale_pair_is_recorded_as_shown_never_refused(switch, _audit, earlier_versions):
    """The native app bundles the web build: after a version change it sends the old pair until its update is
    installed. With the switch off it still signs people up, and the receipt says which versions they saw."""
    switch(False)
    client, db = _client()
    r = client.post("/api/auth/signup", json=_owner(**STALE))
    assert r.status_code == 200, r.text
    receipt = db.users.rows[0]["signup_consent"]
    assert receipt["terms_version"] == "2026-01-01" and receipt["privacy_version"] == rules.PRIVACY_VERSION
    assert receipt["versions_presented"] is True
    assert not [c for c in _audit if c["action"] == "auth.signup_rejected"]


@pytest.mark.parametrize("shown", NOT_A_PAIR)
def test_switch_off_a_partial_or_malformed_pair_is_recorded_as_unconfirmed(switch, shown):
    switch(False)
    client, db = _client()
    r = client.post("/api/auth/signup", json=_owner(**shown))
    assert r.status_code == 200, r.text
    receipt = db.users.rows[0]["signup_consent"]
    assert receipt["terms_version"] == rules.TERMS_VERSION and receipt["privacy_version"] == rules.PRIVACY_VERSION
    assert receipt["versions_presented"] is False
    assert "<b>" not in str(db.users.rows[0])
    for sent in shown.values():
        if isinstance(sent, str) and sent.strip() and sent not in (rules.TERMS_VERSION, rules.PRIVACY_VERSION):
            assert repr(sent) not in str(receipt), sent


def test_switch_off_a_request_without_versions_is_recorded_as_today(switch):
    switch(False)
    client, db = _client()
    r = client.post("/api/auth/signup", json=_owner())
    assert r.status_code == 200, r.text
    receipt = db.users.rows[0]["signup_consent"]
    assert receipt["terms_version"] == rules.TERMS_VERSION and receipt["privacy_version"] == rules.PRIVACY_VERSION
    # The record says the form did not confirm what it showed.
    assert receipt["versions_presented"] is False


def test_switch_on_a_request_without_versions_creates_nothing(switch):
    switch(True)
    client, db = _client()
    r = client.post("/api/auth/signup", json=_owner())
    assert r.status_code == 409, r.text
    assert r.json()["detail"]["code"] == "legal_versions_changed"
    assert db.users.rows == []


# ---------------------------------------------------------------------------
# Each document needs its own yes
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(("choices", "missing"), [
    ({**CURRENT, "accept_terms": False, "accept_privacy": True}, ["accept_terms"]),
    ({**CURRENT, "accept_terms": True, "accept_privacy": None}, ["accept_privacy"]),
    ({**CURRENT, "accept_privacy": True}, ["accept_terms"]),
    ({**CURRENT, "accept_terms": "yes", "accept_privacy": 1}, ["accept_terms", "accept_privacy"]),
    ({**CURRENT, "accept_terms": True, "accept_privacy": True}, []),
])
def test_documents_need_independent_affirmative_choices(choices, missing):
    assert rules.missing_agreements(choices) == missing
    record = rules.consent_record(choices, now_iso="2026-12-15T12:00:00Z", ip=None)
    assert (record is None) == bool(missing)


def test_the_receipt_names_where_it_was_given():
    choices = {**CURRENT, "accept_terms": True, "accept_privacy": True}
    assert rules.consent_record(choices, now_iso="t", ip=None)["source"] == "marketplace_signup"
    assert rules.consent_record(choices, now_iso="t", ip=None, source="registration")["source"] == "registration"


def test_the_receipt_records_the_pair_shown_or_says_it_was_not_confirmed(earlier_versions):
    yes = {"accept_terms": True, "accept_privacy": True}
    shown = rules.consent_record({**yes, **STALE}, now_iso="t", ip=None)
    assert (shown["terms_version"], shown["privacy_version"], shown["versions_presented"]) == (
        "2026-01-01", rules.PRIVACY_VERSION, True)
    for case in NOT_A_PAIR + [{}]:
        unconfirmed = rules.consent_record({**yes, **case}, now_iso="t", ip=None)
        assert (unconfirmed["terms_version"], unconfirmed["privacy_version"], unconfirmed["versions_presented"]) == (
            rules.TERMS_VERSION, rules.PRIVACY_VERSION, False), case


def test_with_the_switch_off_nothing_is_refused_over_versions():
    for case in [STALE, *NOT_A_PAIR, {}]:
        assert rules.versions_refusal(case, required=False) is None, case
    assert rules.versions_refusal(CURRENT, required=True) is None


# ---------------------------------------------------------------------------
# A role-only rider or parent
# ---------------------------------------------------------------------------

def _role_only(role, **over):
    body = {**BASE, "role": role}
    if role == "rider":
        body["birthdate"] = _age_birthdate(30)
    body.update(over)
    return body


@pytest.mark.parametrize("role", ["rider", "parent"])
def test_switch_on_a_role_only_rider_or_parent_agrees_to_both(switch, role):
    switch(True)
    client, db = _client()
    for choices in ({}, {"accept_terms": True}, {"accept_privacy": True}):
        r = client.post("/api/auth/signup", json=_role_only(role, **CURRENT, **choices))
        assert r.status_code == 422, r.text
        detail = r.json()["detail"]
        assert detail["code"] == "signup_fields_required"
        assert detail["missing"] == [f for f in ("accept_terms", "accept_privacy") if choices.get(f) is not True]
        assert db.users.rows == []
    r = client.post("/api/auth/signup", json=_role_only(role, **CURRENT, accept_terms=True, accept_privacy=True))
    assert r.status_code == 200, r.text
    receipt = db.users.rows[-1]["signup_consent"]
    assert receipt["terms_version"] == rules.TERMS_VERSION and receipt["versions_presented"] is True


@pytest.mark.parametrize("role", ["rider", "parent"])
def test_switch_off_a_role_only_rider_or_parent_is_unchanged(switch, role):
    switch(False)
    client, db = _client()
    r = client.post("/api/auth/signup", json=_role_only(role))
    assert r.status_code == 200, r.text
    assert db.users.rows[-1]["signup_consent"] is None
    assert rules.validate_marketplace_signup(role, _role_only(role), None) == ([], {})


# ---------------------------------------------------------------------------
# The receipt stays private, and the first one stays
# ---------------------------------------------------------------------------

def test_the_receipt_leaves_in_no_response_but_the_account_export(switch):
    from core.account_lifecycle import _account_export_row
    from core.helpers import USER_SECRET_FIELDS, _user_safe

    switch(False)
    client, db = _client()
    r = client.post("/api/auth/signup", json=_owner(**CURRENT))
    assert r.status_code == 200, r.text
    assert "signup_consent" not in r.json()["user"]
    assert "testclient" not in r.text  # the client IP the receipt holds
    row = db.users.rows[0]
    assert row["signup_consent"]["ip"] == "testclient"
    assert "signup_consent" in USER_SECRET_FIELDS and "signup_consent" not in _user_safe(row)
    exported = _account_export_row(row)["signup_consent"]
    assert exported["terms_version"] == rules.TERMS_VERSION and exported["ip"] == "testclient"
    assert exported["versions_presented"] is True


def test_assist_scrubs_the_receipt_and_its_evidence_script_forbids_it(monkeypatch):
    from core import platform_assist
    row = {"id": "u1", "email": "who@example.com", "signup_consent": {"ip": "203.0.113.9"}}
    assert platform_assist.scrub(row) == {"id": "u1", "email": "who@example.com"}
    assert platform_assist.scrub([{"user": row}]) == [{"user": {"id": "u1", "email": "who@example.com"}}]
    monkeypatch.syspath_prepend(str(BACKEND / "scripts"))
    import apg_p01a_staging_specimens as specimens
    assert "signup_consent" in specimens.FORBIDDEN_RESPONSE_KEYS


def test_a_second_signup_with_the_same_email_keeps_the_first_receipt(switch):
    switch(False)
    client, db = _client()
    assert client.post("/api/auth/signup", json=_owner(**CURRENT)).status_code == 200
    first = dict(db.users.rows[0]["signup_consent"])
    again = client.post("/api/auth/signup", json=_owner(**CURRENT, full_name="Someone Else"))
    assert again.status_code == 400
    assert len(db.users.rows) == 1 and db.users.rows[0]["signup_consent"] == first


# ---------------------------------------------------------------------------
# The page sends what it shows
# ---------------------------------------------------------------------------

def test_the_page_sends_the_same_constants_it_prints_beside_the_boxes():
    """The request and the two labels read one pair of constants (the jest test checks the values and the reset)."""
    src = (ROOT / "frontend" / "src" / "pages" / "Signup.jsx").read_text(encoding="utf-8")
    assert 'import { PRIVACY_VERSION, TERMS_VERSION } from "../lib/legalVersions";' in src
    assert "terms_version: TERMS_VERSION" in src and "privacy_version: PRIVACY_VERSION" in src
    assert "(version {TERMS_VERSION})" in src and "(version {PRIVACY_VERSION})" in src
    # The reload offered after a version change is a plain link, so the browser fetches the page and its versions
    # again; a router link would stay inside the loaded page.
    assert '<a href={next.path}' in src
