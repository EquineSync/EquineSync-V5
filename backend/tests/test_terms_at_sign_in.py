"""#1587 PR 5a: the Terms of Service and Privacy Policy at sign-in, without holding anyone.

The lead's decision (#1587, 15 Dec): a person with no Terms agreement on record must agree before they continue; a
person who agreed to an earlier version gets a reminder that does not block. PR 5a builds what the hold will need and
holds nobody: behind IDENTITY_FEATURES=terms_prompt, /auth/me says where the person stands (`terms_status`), and
POST /auth/terms/accept records an agreement, checked as sign-up checks it (both boxes, the current versions). The hold
itself is PR 5b, behind its own switch.

A child's own login is not asked, and the lead (#1587, 15 Dec) answered that the hold never applies to a child's
account: a verified guardian agrees for each child (PR 4). Who is a child is decided from the age the account records,
with the existing helpers. Adults and accounts of unknown age are asked.
In-process, real app; each switch-off case shows main's behaviour."""
from __future__ import annotations

import pytest

from core import signup_requirements as rules
from core import terms_prompt
from core.auth import create_token

BARN = "terms_barn"
CURRENT = {"terms_version": rules.TERMS_VERSION, "privacy_version": rules.PRIVACY_VERSION}
# A pair from before the current one: the first published Privacy Policy (PUBLISHED_* keeps every earlier date).
OLDER = {"terms_version": rules.PUBLISHED_TERMS_VERSIONS[0], "privacy_version": rules.PUBLISHED_PRIVACY_VERSIONS[0]}
ACCEPT = {"accept_terms": True, "accept_privacy": True, **CURRENT}


@pytest.fixture(autouse=True)
def _switch_off(monkeypatch):
    monkeypatch.delenv("IDENTITY_FEATURES", raising=False)
    from datetime import date
    from core import minor_safety
    monkeypatch.setattr(minor_safety, "_today_utc", lambda: date(2026, 12, 15))   # ages never drift


def _on(monkeypatch):
    monkeypatch.setenv("IDENTITY_FEATURES", "barn_staff_end, terms_prompt")


@pytest.fixture
def audit(monkeypatch):
    captured = []

    async def record(**kwargs):
        captured.append(kwargs)

    monkeypatch.setattr("core.audit.record", record)
    return captured


def _barn(db):
    if not db.barns.find_one({"id": BARN}):
        db.barns.insert_one({"id": BARN, "name": "Terms Barn", "status": "active", "owner_user_id": "terms_owner"})


def _person(db, uid, *, role="barn_manager", age=None, **extra):
    """A signed-in member of the barn. `age` is the user row's own age fields (an adult unless given)."""
    _barn(db)
    db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role,
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                         **(age if age is not None else {"birthdate": "1985-01-01", "minor_status": "adult"}),
                         **extra})
    return {"Authorization": f"Bearer {create_token(uid, role, BARN)}"}


def _receipt(versions, at="2026-10-01T00:00:00+00:00", **extra):
    """An agreement on record, as sign-up writes it."""
    return {**versions, "versions_presented": True, "terms_accepted_at": at, "privacy_accepted_at": at,
            "source": "marketplace_signup", "ip": "203.0.113.9", **extra}


def _status(client, headers):
    me = client.get("/api/auth/me", headers=headers)
    assert me.status_code == 200, me.text
    return me.json()


def test_the_older_pair_really_is_older():
    assert OLDER != CURRENT
    assert OLDER["privacy_version"] < CURRENT["privacy_version"] or OLDER["terms_version"] < CURRENT["terms_version"]


@pytest.mark.parametrize(("raw", "on"), [
    ("terms_prompt", True), (" Terms_Prompt ", True), ("account_terms,terms_prompt", True),
    ("terms_prompt_x", False), ("account_terms", False), ("", False),
])
def test_the_switch_is_one_name_in_the_identity_list(raw, on):
    assert terms_prompt.enabled({"IDENTITY_FEATURES": raw}) is on


# ------------------------------------------------------------------ switch off: main's behaviour

def test_switch_off_nobody_is_asked_and_there_is_no_way_to_agree(client, isolated_app_database):
    db = isolated_app_database
    headers = _person(db, "terms_none")
    assert "terms_status" not in _status(client, headers)
    r = client.post("/api/auth/terms/accept", headers=headers, json=ACCEPT)
    assert r.status_code == 404, r.text
    assert "terms_acceptance" not in db.users.find_one({"id": "terms_none"})


# ------------------------------------------------------------------ switch on: where a person stands

def test_switch_on_an_account_with_no_agreement_on_record_is_asked(client, isolated_app_database, monkeypatch):
    _on(monkeypatch)
    db = isolated_app_database
    me = _status(client, _person(db, "terms_none"))
    assert me["terms_status"] == {"state": "none", **CURRENT}


def test_switch_on_a_receipt_without_both_yeses_is_no_agreement(client, isolated_app_database, monkeypatch):
    """Sign-up writes no receipt when a box is unticked; a receipt missing an accepted time isn't one either."""
    _on(monkeypatch)
    db = isolated_app_database
    assert _status(client, _person(db, "terms_null", signup_consent=None))["terms_status"]["state"] == "none"
    half = _receipt(CURRENT, privacy_accepted_at=None)
    assert _status(client, _person(db, "terms_half", signup_consent=half))["terms_status"]["state"] == "none"


def test_switch_on_an_agreement_to_an_earlier_version_is_a_reminder(client, isolated_app_database, monkeypatch):
    _on(monkeypatch)
    db = isolated_app_database
    me = _status(client, _person(db, "terms_older", signup_consent=_receipt(OLDER)))
    assert me["terms_status"] == {"state": "older", **CURRENT, "agreed_terms_version": OLDER["terms_version"],
                                  "agreed_privacy_version": OLDER["privacy_version"]}


def test_switch_on_an_agreement_to_the_current_versions_is_not_asked_again(client, isolated_app_database, monkeypatch):
    _on(monkeypatch)
    db = isolated_app_database
    me = _status(client, _person(db, "terms_current", signup_consent=_receipt(CURRENT)))
    assert me["terms_status"] == {"state": "current", **CURRENT, "agreed_terms_version": CURRENT["terms_version"],
                                  "agreed_privacy_version": CURRENT["privacy_version"]}


def test_switch_on_the_newer_of_the_two_records_names_what_was_agreed(client, isolated_app_database, monkeypatch):
    """Sign-up's receipt and a later agreement at sign-in are kept apart; the newer one says what was agreed."""
    _on(monkeypatch)
    db = isolated_app_database
    later = _receipt(CURRENT, at="2026-12-20T00:00:00+00:00", source="sign_in_prompt", prior_state="older")
    me = _status(client, _person(db, "terms_both", signup_consent=_receipt(OLDER), terms_acceptance=later))
    assert me["terms_status"]["state"] == "current"
    assert me["terms_status"]["agreed_privacy_version"] == CURRENT["privacy_version"]


@pytest.mark.parametrize("minor_status", ["minor_13_to_17", "under_13"])
def test_switch_on_a_child_s_own_login_is_not_asked(client, isolated_app_database, monkeypatch, minor_status):
    _on(monkeypatch)
    db = isolated_app_database
    # The date of birth decides first, so each child's date matches its band: 14 and 8 on the pinned day.
    birthdate = {"minor_13_to_17": "2012-01-01", "under_13": "2018-05-01"}[minor_status]
    headers = _person(db, f"terms_child_{minor_status}", role="rider",
                      age={"birthdate": birthdate, "minor_status": minor_status})
    assert _status(client, headers)["terms_status"] == {"state": "not_asked", **CURRENT}
    r = client.post("/api/auth/terms/accept", headers=headers, json=ACCEPT)
    assert r.status_code == 403, r.text
    assert r.json()["detail"]["code"] == "terms_not_asked"
    assert "terms_acceptance" not in db.users.find_one({"id": f"terms_child_{minor_status}"})


@pytest.mark.parametrize(("uid", "age", "state"), [
    ("terms_age_date_child", {"birthdate": "2012-01-01"}, "not_asked"),                         # 14, no band
    ("terms_age_date_wins", {"birthdate": "2018-05-01", "minor_status": "adult"}, "not_asked"),  # 8, whatever the band
    ("terms_age_turned_18", {"birthdate": "1985-01-01", "minor_status": "minor_13_to_17"}, "none"),  # a band from before
    ("terms_age_band", {"birthdate": "not a date", "minor_status": "minor_13_to_17"}, "not_asked"),  # no date: the band
    ("terms_age_none", {}, "none"),                                                             # no age: an adult
])
def test_switch_on_a_child_is_decided_from_the_recorded_date_of_birth_then_the_band(
        client, isolated_app_database, monkeypatch, uid, age, state):
    """The lead (#1587, 15 Dec): decide who is a child from the age the account already records, with the existing
    helpers; an account whose age isn't known is asked as an adult. A recorded date of birth stays current as a person
    turns 18, so it decides before the band."""
    _on(monkeypatch)
    db = isolated_app_database
    assert _status(client, _person(db, uid, role="rider", age=age))["terms_status"]["state"] == state


def test_switch_on_an_account_of_unknown_age_is_asked(client, isolated_app_database, monkeypatch):
    _on(monkeypatch)
    db = isolated_app_database
    headers = _person(db, "terms_unknown", age={"minor_status": "unknown"})
    assert _status(client, headers)["terms_status"]["state"] == "none"


# ------------------------------------------------------------------ switch on: agreeing

@pytest.mark.parametrize(("uid", "before", "prior"), [
    ("terms_agree_none", {}, "none"),
    ("terms_agree_older", {"signup_consent": _receipt(OLDER)}, "older"),
])
def test_switch_on_agreeing_records_the_versions_shown_and_what_came_before(
        client, isolated_app_database, monkeypatch, audit, uid, before, prior):
    _on(monkeypatch)
    db = isolated_app_database
    headers = _person(db, uid, **before)
    r = client.post("/api/auth/terms/accept", headers=headers, json=ACCEPT)
    assert r.status_code == 200, r.text
    assert r.json()["terms_status"]["state"] == "current"
    row = db.users.find_one({"id": uid})
    record = row["terms_acceptance"]
    assert {k: record[k] for k in ("terms_version", "privacy_version")} == CURRENT
    assert record["versions_presented"] is True
    assert record["source"] == "sign_in_prompt" and record["prior_state"] == prior
    assert isinstance(record["terms_accepted_at"], str) and record["terms_accepted_at"]
    assert record["privacy_accepted_at"] == record["terms_accepted_at"]
    assert record["ip"] == "testclient"
    assert row.get("signup_consent") == before.get("signup_consent")      # sign-up's receipt is kept apart, unchanged
    assert _status(client, headers)["terms_status"]["state"] == "current"
    agreed = [c for c in audit if c.get("action") == "auth.terms_accepted"]
    assert len(agreed) == 1
    # The details don't repeat the IP: core/audit.py records the request's IP in a field of its own.
    assert agreed[0]["metadata"] == {**CURRENT, "prior_state": prior}


@pytest.mark.parametrize("choices", [
    {"accept_terms": True, "accept_privacy": False},
    {"accept_terms": False, "accept_privacy": True},
    {"accept_terms": "true", "accept_privacy": True},
    {},
])
def test_switch_on_each_document_needs_its_own_yes(client, isolated_app_database, monkeypatch, choices):
    _on(monkeypatch)
    db = isolated_app_database
    headers = _person(db, "terms_choices")
    r = client.post("/api/auth/terms/accept", headers=headers, json={**CURRENT, **choices})
    assert r.status_code == 422, r.text
    detail = r.json()["detail"]
    assert detail["code"] == "agreements_required"
    assert detail["missing"] == [f for f in ("accept_terms", "accept_privacy") if choices.get(f) is not True]
    assert "terms_acceptance" not in db.users.find_one({"id": "terms_choices"})


@pytest.mark.parametrize("shown", [OLDER, {"terms_version": rules.TERMS_VERSION}, {}, {"terms_version": "2099-01-01",
                                                                                       "privacy_version": "2099-01-01"}])
def test_switch_on_versions_that_are_not_the_current_ones_are_refused_as_at_sign_up(
        client, isolated_app_database, monkeypatch, shown):
    _on(monkeypatch)
    db = isolated_app_database
    headers = _person(db, "terms_stale")
    r = client.post("/api/auth/terms/accept", headers=headers,
                    json={"accept_terms": True, "accept_privacy": True, **shown})
    assert r.status_code == 409, r.text
    assert r.json()["detail"] == rules.versions_refusal(shown, required=True)
    assert "terms_acceptance" not in db.users.find_one({"id": "terms_stale"})


# ------------------------------------------------------------------ the record stays private

def test_the_agreement_leaves_in_no_response_but_the_account_export(client, isolated_app_database, monkeypatch):
    from core.account_lifecycle import _account_export_row
    from core.helpers import USER_SECRET_FIELDS, _user_safe

    _on(monkeypatch)
    db = isolated_app_database
    headers = _person(db, "terms_private")
    accepted = client.post("/api/auth/terms/accept", headers=headers, json=ACCEPT)
    assert accepted.status_code == 200 and "testclient" not in accepted.text
    me = client.get("/api/auth/me", headers=headers)
    assert "terms_acceptance" not in me.json() and "testclient" not in me.text
    row = db.users.find_one({"id": "terms_private"}, {"_id": 0})
    assert "terms_acceptance" in USER_SECRET_FIELDS and "terms_acceptance" not in _user_safe(row)
    exported = _account_export_row(row)["terms_acceptance"]
    assert exported["privacy_version"] == rules.PRIVACY_VERSION and exported["ip"] == "testclient"
    assert exported["prior_state"] == "none" and exported["source"] == "sign_in_prompt"


def test_assist_scrubs_the_agreement_and_its_evidence_script_forbids_it(monkeypatch):
    import pathlib
    from core import platform_assist
    row = {"id": "u1", "email": "who@example.com", "terms_acceptance": {"ip": "203.0.113.9"}}
    assert platform_assist.scrub(row) == {"id": "u1", "email": "who@example.com"}
    monkeypatch.syspath_prepend(str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))
    import apg_p01a_staging_specimens as specimens
    assert "terms_acceptance" in specimens.FORBIDDEN_RESPONSE_KEYS
