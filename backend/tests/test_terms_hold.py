"""#1587 PR 5b: an account with no Terms agreement on record is held until it agrees, behind IDENTITY_FEATURES=terms_hold.

The lead's decision (#1587, 15 Dec): a person with no Terms agreement on record must agree before they continue. PR 5a
gave them a way to agree (POST /auth/terms/accept, the /agree page) and held nobody. This PR holds them, built like the
hold on accounts awaiting review: get_current_user refuses every route but a list of allowed paths, and the payment gate
gives the same answer. The allowed paths (approved by the lead, 15 Dec) are sign-in and sign-out, password, sessions and
two-step sign-in (all of /api/auth, which also answers /auth/me and the agreement itself), data export and account
deletion. The documents are public pages that call no route.

The hold needs both switches: without terms_prompt there is no way to agree, so terms_hold alone holds nobody.

Who is held: an adult, or an account whose age isn't known, with no agreement on record. Never a child's own login (the
lead, 15 Dec), never someone who agreed to an earlier version (that is a reminder). The lead's additions (15 Dec):
- accepting ends the hold at once, on the session the person is in, with no new sign-in;
- if agreement status can't be read, the person isn't held, and it is logged;
- saved work waiting on the person's device stays queued and sends after they agree. The server's part is here: the hold
  refuses before the route runs, so the refused write stores nothing and the same write is stored once afterwards. The
  queue's part is tested with the real write queue (frontend/src/lib/writeQueue.termsHold.test.js).
In-process, real app; each switch-off case shows main's behaviour."""
from __future__ import annotations

import logging
import re
from pathlib import Path

import pytest

from core import paywall_gate as gate
from core import signup_requirements as rules
from core import terms_prompt
from core.auth import PENDING_REFUSAL, create_token

BARN = "hold_barn"
CURRENT = {"terms_version": rules.TERMS_VERSION, "privacy_version": rules.PRIVACY_VERSION}
OLDER = {"terms_version": rules.PUBLISHED_TERMS_VERSIONS[0], "privacy_version": rules.PUBLISHED_PRIVACY_VERSIONS[0]}
ACCEPT = {"accept_terms": True, "accept_privacy": True, **CURRENT}
HELD = (403, terms_prompt.HOLD_REFUSAL)
ORDINARY = "/api/horses"          # a barn manager's horse list: 200 when not held
REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _switches_off(monkeypatch):
    monkeypatch.delenv("IDENTITY_FEATURES", raising=False)
    monkeypatch.setattr(terms_prompt, "_LOGGED", set())        # each test starts with nothing logged yet
    from datetime import date
    from core import minor_safety
    monkeypatch.setattr(minor_safety, "_today_utc", lambda: date(2026, 12, 15))   # ages never drift


def _hold_on(monkeypatch):
    monkeypatch.setenv("IDENTITY_FEATURES", "barn_staff_end, terms_prompt, terms_hold")


def _barn(db):
    if not db.barns.find_one({"id": BARN}):
        db.barns.insert_one({"id": BARN, "name": "Hold Barn", "status": "active", "owner_user_id": "hold_owner"})


def _person(db, uid, *, role="barn_manager", age=None, **extra):
    """A signed-in member of the barn with no agreement on record unless given one (an adult unless `age` says)."""
    _barn(db)
    db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role,
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                         **(age if age is not None else {"birthdate": "1985-01-01", "minor_status": "adult"}),
                         **extra})
    return {"Authorization": f"Bearer {create_token(uid, role, BARN)}"}


def _receipt(versions, at="2026-10-01T00:00:00+00:00", **extra):
    return {**versions, "versions_presented": True, "terms_accepted_at": at, "privacy_accepted_at": at,
            "source": "marketplace_signup", "ip": "203.0.113.9", **extra}


def _me(client, headers):
    me = client.get("/api/auth/me", headers=headers)
    assert me.status_code == 200, me.text
    return me.json()


def _answer(response):
    return response.status_code, response.json().get("detail")


# ------------------------------------------------------------------ the switch

@pytest.mark.parametrize(("raw", "on"), [
    ("terms_prompt,terms_hold", True), (" Terms_Hold , TERMS_PROMPT ", True), ("terms_hold,account_terms,terms_prompt", True),
    ("terms_hold", False),            # no way to agree: nobody is held
    ("terms_prompt", False), ("terms_prompt,terms_hold_x", False), ("terms_prompt,x_terms_hold", False), ("", False),
])
def test_the_hold_needs_its_own_name_and_the_prompt_s(raw, on):
    assert terms_prompt.hold_enabled({"IDENTITY_FEATURES": raw}) is on


def test_prompt_on_hold_off_nobody_is_held_and_me_is_5a_s(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("IDENTITY_FEATURES", "terms_prompt")
    headers = _person(isolated_app_database, "hold_off")
    assert client.get(ORDINARY, headers=headers).status_code == 200
    assert _me(client, headers)["terms_status"] == {"state": "none", **CURRENT}       # no "held" key


def test_hold_alone_holds_nobody_and_me_is_main_s(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("IDENTITY_FEATURES", "terms_hold")
    headers = _person(isolated_app_database, "hold_alone")
    assert client.get(ORDINARY, headers=headers).status_code == 200
    assert "terms_status" not in _me(client, headers)


# ------------------------------------------------------------------ who is held

def test_no_agreement_on_record_is_held_and_me_says_so(client, isolated_app_database, monkeypatch):
    _hold_on(monkeypatch)
    headers = _person(isolated_app_database, "hold_none")
    assert _answer(client.get(ORDINARY, headers=headers)) == HELD
    assert _answer(client.get("/api/account/context", headers=headers)) == HELD
    assert _me(client, headers)["terms_status"] == {"state": "none", **CURRENT, "held": True}


def test_a_sign_up_without_both_yeses_left_no_record_and_is_held(client, isolated_app_database, monkeypatch):
    """Sign-up stores None when a box was left unticked: no agreement on record."""
    _hold_on(monkeypatch)
    headers = _person(isolated_app_database, "hold_null", signup_consent=None, terms_acceptance=None)
    assert _answer(client.get(ORDINARY, headers=headers)) == HELD


def test_an_account_whose_age_is_not_known_is_held_as_an_adult(client, isolated_app_database, monkeypatch):
    _hold_on(monkeypatch)
    headers = _person(isolated_app_database, "hold_unknown", age={})
    assert _answer(client.get(ORDINARY, headers=headers)) == HELD
    assert _me(client, headers)["terms_status"]["held"] is True


@pytest.mark.parametrize("age", [
    {"birthdate": "2018-05-01"},                                         # under 13 by the recorded date of birth
    {"birthdate": "2010-05-01", "minor_status": "adult"},                # 16: the date decides before the band
    {"minor_status": "minor_13_to_17"},                                  # no date: the band
    {"minor_status": "under_13"},
])
def test_a_child_s_own_login_is_never_held(client, isolated_app_database, monkeypatch, age):
    _hold_on(monkeypatch)
    headers = _person(isolated_app_database, "hold_child", role="rider", age=age)
    assert client.get("/api/account/context", headers=headers).status_code == 200
    assert _me(client, headers)["terms_status"] == {"state": "not_asked", **CURRENT, "held": False}


@pytest.mark.parametrize(("record", "state"), [
    ({"signup_consent": _receipt(OLDER)}, "older"),                      # a reminder, never a hold
    ({"signup_consent": _receipt(CURRENT)}, "current"),
    ({"terms_acceptance": _receipt(OLDER, source="sign_in_prompt")}, "older"),
    ({"terms_acceptance": _receipt(CURRENT, source="sign_in_prompt")}, "current"),
])
def test_an_agreement_on_record_is_never_held(client, isolated_app_database, monkeypatch, caplog, record, state):
    """And it isn't logged as a record that can't be read: it was read."""
    _hold_on(monkeypatch)
    headers = _person(isolated_app_database, f"hold_{state}", **record)
    with caplog.at_level(logging.WARNING, logger="core.terms_prompt"):
        assert client.get(ORDINARY, headers=headers).status_code == 200
        assert _me(client, headers)["terms_status"]["held"] is False
    assert [r.getMessage() for r in caplog.records if r.name == "core.terms_prompt"] == []
    assert _me(client, headers)["terms_status"]["state"] == state


def test_an_account_awaiting_review_gets_the_review_s_answer_first(client, isolated_app_database, monkeypatch):
    _hold_on(monkeypatch)
    headers = _person(isolated_app_database, "hold_rejected", role_status="rejected")
    assert _answer(client.get(ORDINARY, headers=headers)) == (403, PENDING_REFUSAL)


# ------------------------------------------------------------------ status that can't be read: never held, logged

@pytest.mark.parametrize(("uid", "damaged"), [
    ("hold_damaged_text", {"signup_consent": "yes"}),                    # not a record at all
    ("hold_damaged_half", {"signup_consent": _receipt(CURRENT, privacy_accepted_at=None)}),   # an accepted time missing
    ("hold_damaged_empty", {"terms_acceptance": {}}),
    ("hold_damaged_list", {"terms_acceptance": ["2026-12-15"]}),
])
def test_a_record_that_can_t_be_read_holds_nobody_and_is_logged(client, isolated_app_database, monkeypatch, caplog,
                                                                uid, damaged):
    _hold_on(monkeypatch)
    headers = _person(isolated_app_database, uid, **damaged)
    with caplog.at_level(logging.WARNING, logger="core.terms_prompt"):
        assert client.get(ORDINARY, headers=headers).status_code == 200
    logged = [r for r in caplog.records if r.name == "core.terms_prompt"]
    assert logged and all(uid in r.getMessage() and "not held" in r.getMessage() for r in logged)
    assert _me(client, headers)["terms_status"]["held"] is False


def test_a_record_that_can_t_be_read_is_logged_once_per_account_not_on_every_request(
        client, isolated_app_database, monkeypatch, caplog):
    """The app polls; one line per account per process says what's wrong without flooding the log."""
    _hold_on(monkeypatch)
    once = _person(isolated_app_database, "hold_logged_once", signup_consent="yes")
    other = _person(isolated_app_database, "hold_logged_other", terms_acceptance={})
    with caplog.at_level(logging.WARNING, logger="core.terms_prompt"):
        for _ in range(3):
            assert client.get(ORDINARY, headers=once).status_code == 200
            assert client.get("/api/horses", headers=other).status_code == 200
    logged = [r.getMessage() for r in caplog.records if r.name == "core.terms_prompt"]
    assert len([m for m in logged if "hold_logged_once" in m]) == 1, logged
    assert len([m for m in logged if "hold_logged_other" in m]) == 1, logged


def test_the_two_kinds_of_unreadable_status_are_each_logged_for_the_same_account(
        client, isolated_app_database, monkeypatch, caplog):
    _hold_on(monkeypatch)
    headers = _person(isolated_app_database, "hold_two_kinds", signup_consent="yes")

    def unreadable(user):
        raise ValueError("a field this code doesn't expect")

    with caplog.at_level(logging.WARNING, logger="core.terms_prompt"):
        assert client.get(ORDINARY, headers=headers).status_code == 200       # the record isn't an agreement
        monkeypatch.setattr(terms_prompt, "status_for", unreadable)
        assert client.get(ORDINARY, headers=headers).status_code == 200       # the status can't be worked out
    logged = [r.getMessage() for r in caplog.records if r.name == "core.terms_prompt" and "not held" in r.getMessage()]
    assert len(logged) == 2, logged
    assert any("can't be read as an agreement" in m for m in logged), logged
    assert any("agreement status" in m for m in logged), logged


def test_status_that_can_t_be_worked_out_holds_nobody_is_logged_and_me_still_answers(
        client, isolated_app_database, monkeypatch, caplog):
    _hold_on(monkeypatch)
    headers = _person(isolated_app_database, "hold_unreadable")

    def unreadable(user):
        raise ValueError("a field this code doesn't expect")

    def answer(path):
        try:
            return client.get(path, headers=headers)
        except ValueError as raised:      # the test client re-raises what the app raised; a real client gets a 500
            return raised

    monkeypatch.setattr(terms_prompt, "status_for", unreadable)
    with caplog.at_level(logging.WARNING, logger="core.terms_prompt"):
        route, me = answer(ORDINARY), answer("/api/auth/me")
    assert getattr(route, "status_code", None) == 200, route
    assert getattr(me, "status_code", None) == 200, me                  # not a 500: the person can still sign in
    assert "terms_status" not in me.json()
    logged = [r.getMessage() for r in caplog.records if r.name == "core.terms_prompt"]
    assert any("hold_unreadable" in m and "not held" in m for m in logged), logged
    assert any("hold_unreadable" in m and "terms_status" in m for m in logged), logged


# ------------------------------------------------------------------ what a held person can still do

@pytest.mark.parametrize(("method", "path", "body", "status"), [
    ("get", "/api/auth/me", None, 200),
    ("get", "/api/auth/mfa", None, 200),                                 # two-step sign-in
    ("get", "/api/account/export", None, 200),                           # data export
    ("get", "/api/account/deletion-check", None, 200),                   # account deletion
    ("get", "/api/account/deletion-preview", None, 200),
    ("post", "/api/account/delete", {}, 422),                            # refused for its own reason: not confirmed
    ("get", "/api/account/private-export", None, 200),                   # the person's own private drafts
    ("post", "/api/account/private-closure-export", {}, 200),
])
def test_a_held_person_can_still_use_the_allowed_paths(client, isolated_app_database, monkeypatch, method, path, body,
                                                       status):
    _hold_on(monkeypatch)
    headers = _person(isolated_app_database, "hold_allowed")
    r = getattr(client, method)(path, headers=headers, **({"json": body} if body is not None else {}))
    assert r.status_code == status, (path, r.status_code, r.text)


def test_a_held_person_with_no_date_of_birth_can_record_it_first(client, isolated_app_database, monkeypatch):
    """The date of birth comes first (it can decide the account is a child's, which is never held), so the hold lets
    the person record it; otherwise the birthdate step could never be saved and the agreement never shown (review H1)."""
    monkeypatch.setenv("IDENTITY_FEATURES", "barn_staff_end, terms_prompt, terms_hold, birthdate_required")
    headers = _person(isolated_app_database, "hold_no_birthdate", age={})
    me = _me(client, headers)
    assert me["birthdate_required"] is True and me["terms_status"]["held"] is True
    r = client.post("/api/me/birthdate", headers=headers, json={"birthdate": "1990-02-03"})
    assert r.status_code == 200, r.text
    assert _me(client, headers)["terms_status"]["held"] is True                  # an adult: still asked to agree


def test_a_held_person_who_is_a_child_by_the_date_they_record_is_no_longer_held(
        client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("IDENTITY_FEATURES", "barn_staff_end, terms_prompt, terms_hold, birthdate_required")
    headers = _person(isolated_app_database, "hold_records_child", role="rider", age={})
    assert client.post("/api/me/birthdate", headers=headers, json={"birthdate": "2011-02-03"}).status_code == 200
    assert _me(client, headers)["terms_status"] == {"state": "not_asked", **CURRENT, "held": False}
    assert client.get("/api/account/context", headers=headers).status_code == 200


def test_signing_out_a_held_person_s_device_turns_off_its_push_notifications(client, isolated_app_database,
                                                                              monkeypatch):
    """The app's sign-out disables this device's push token first (review M1); the review hold allows it too."""
    from notifications import PUSH_TOKEN_COLLECTION
    _hold_on(monkeypatch)
    db = isolated_app_database
    headers = _person(db, "hold_push")
    db[PUSH_TOKEN_COLLECTION].insert_one({"user_id": "hold_push", "device_id": "phone_1", "enabled": True})
    r = client.post("/api/notifications/push-token/disable", headers=headers, json={"device_id": "phone_1"})
    assert r.status_code == 200, r.text
    assert db[PUSH_TOKEN_COLLECTION].find_one({"user_id": "hold_push"})["enabled"] is False


def test_a_held_person_can_end_every_session_and_sign_out(client, isolated_app_database, monkeypatch):
    _hold_on(monkeypatch)
    headers = _person(isolated_app_database, "hold_sessions")
    assert client.post("/api/auth/logout-all", headers=headers).status_code == 200
    assert client.get("/api/auth/me", headers=headers).status_code == 401   # that ended this session too


@pytest.mark.parametrize("path", [
    "/api/auth", "/api/auth/me", "/api/auth/terms/accept", "/api/auth/mfa/verify", "/api/auth/google/link",
    "/api/account/export", "/api/account/delete", "/api/account/deletion-check", "/api/account/deletion-preview",
    "/api/account/private-export", "/api/account/private-export/d_1/attachments",
    "/api/account/private-closure-export/download", "/api/me/birthdate", "/api/notifications/push-token/disable",
])
def test_the_allowed_paths_are_exact_prefixes(path):
    assert terms_prompt.hold_allows(path) is True


@pytest.mark.parametrize("path", [
    None, "", "/", "/api", "/api/authority", "/api/auth-security", "/auth/me", "/api/horses/api/auth/me",
    "/api/account", "/api/account/context", "/api/account/exports", "/api/account/deleted", "/api/account/u_1/delete",
    "/api/horses?next=/api/account/export", "/api/x/account/export",
    # Routes that take no path below them: a longer path is another route (here /account/{target_user_id}/delete).
    "/api/account/export/delete", "/api/account/delete/x", "/api/me/birthdate/x", "/api/me",
    "/api/notifications/push-token", "/api/notifications/push-token/disable/x",
])
def test_nothing_else_is_allowed_however_it_is_spelled(path):
    assert terms_prompt.hold_allows(path) is False


def test_the_refusal_names_the_web_for_an_app_with_no_form_and_the_web_app_reads_the_same_words():
    """The retired proof app (mobile/App.tsx) has no agreement form and shows a refusal's words when they are text."""
    assert isinstance(terms_prompt.HOLD_REFUSAL, str) and "on the web" in terms_prompt.HOLD_REFUSAL
    source = (REPO / "frontend/src/lib/termsHold.js").read_text()
    match = re.search(r'export const TERMS_HOLD_REFUSAL\s*=\s*\n?\s*"([^"]+)";', source)
    assert match and match.group(1) == terms_prompt.HOLD_REFUSAL


# ------------------------------------------------------------------ agreeing ends the hold at once

def test_agreeing_ends_the_hold_at_once_on_the_same_session(client, isolated_app_database, monkeypatch):
    _hold_on(monkeypatch)
    headers = _person(isolated_app_database, "hold_agrees")
    assert _answer(client.get(ORDINARY, headers=headers)) == HELD
    r = client.post("/api/auth/terms/accept", headers=headers, json=ACCEPT)
    assert r.status_code == 200, r.text
    assert r.json()["terms_status"] == {"state": "current", **CURRENT, "held": False,
                                        "agreed_terms_version": CURRENT["terms_version"],
                                        "agreed_privacy_version": CURRENT["privacy_version"]}
    assert client.get(ORDINARY, headers=headers).status_code == 200      # the same token, no new sign-in
    assert _me(client, headers)["terms_status"]["held"] is False


def test_a_write_refused_by_the_hold_stores_nothing_and_the_same_write_is_stored_once_after(
        client, isolated_app_database, monkeypatch):
    """What a device's saved work meets: the hold answers before the route runs, so a resend after agreeing is the
    first time the write reaches the route."""
    _hold_on(monkeypatch)
    db = isolated_app_database
    headers = _person(db, "hold_queued")
    _person(db, "hold_queued_owner", role="horse_owner", signup_consent=_receipt(CURRENT))
    write = {"name": "Queued Horse", "owner_id": "hold_queued_owner"}
    assert _answer(client.post("/api/horses", headers=headers, json=write)) == HELD
    assert db.horses.count_documents({"name": "Queued Horse"}) == 0
    assert client.post("/api/auth/terms/accept", headers=headers, json=ACCEPT).status_code == 200
    r = client.post("/api/horses", headers=headers, json=write)
    assert r.status_code == 200, r.text
    assert db.horses.count_documents({"name": "Queued Horse"}) == 1


# ------------------------------------------------------------------ the payment gate gives the hold's answer

@pytest.fixture
def gate_on(monkeypatch):
    monkeypatch.delenv(gate.DISABLE_ENV, raising=False)


def test_an_unpaid_owner_who_is_held_gets_the_hold_s_answer_not_payment_required(
        client, isolated_app_database, monkeypatch, gate_on):
    from test_paywall_read_gate import OWNER, _call, _signup
    db = isolated_app_database
    user, headers = _signup(client)
    db.users.update_one({"id": user["id"]}, {"$unset": {"signup_consent": ""}})
    assert _call(client, "/api/horses", headers).status_code == 402      # switch off: the payment gate answers
    _hold_on(monkeypatch)
    for path in OWNER:
        assert _answer(_call(client, path, headers)) == HELD, path
    assert client.get("/api/account/export", headers=headers).status_code == 200
    assert client.post("/api/auth/terms/accept", headers=headers, json=ACCEPT).status_code == 200
    assert _call(client, "/api/horses", headers).status_code == 402      # agreed: the payment gate answers again
