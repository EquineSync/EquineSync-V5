"""#1587 (the lead, comment 7797977793, point 9): a login whose own row records no age reads its linked profile's age.

`terms_prompt.asked` and `held` read only the user row, so a 13-to-17 login whose age is recorded only on its linked
student profile (or rider record) was asked as an adult, and with the hold on, held as one. Now, only when the
account's own age isn't known, the age on the profile behind the login (`account_lifecycle.find_linked_minor_profile`)
decides, read the same way: its date of birth first, then its band.
- No read is added to anyone else's request: an account whose own row records an age is never looked up, and with
  the prompt off nothing is read at all.
- If the read fails, nobody is held, it is logged once, and /auth/me leaves the status out, as for any status that
  can't be worked out. The agreement itself waits (503) rather than record an adult's agreement for a possible child.
- The payment gate reads it the same way, so it never mistakes such a teen for a held adult and stands aside.

Real app over a real MongoDB. The clock is pinned (minor_safety._today_utc).
"""
from __future__ import annotations

from datetime import date

import pytest

from core import account_lifecycle
from core import paywall_gate as gate
from core import signup_requirements as rules
from core import terms_prompt
from core.auth import create_token

BARN = "linked_age_barn"
CURRENT = {"terms_version": rules.TERMS_VERSION, "privacy_version": rules.PRIVACY_VERSION}
ACCEPT = {"accept_terms": True, "accept_privacy": True, **CURRENT}
HELD = (403, terms_prompt.HOLD_REFUSAL)
CONTEXT = "/api/account/context"        # 200 for any signed-in member who isn't held
TEEN, CHILD, ADULT = "2010-05-01", "2018-05-01", "1985-01-01"   # on 15 Dec 2026: 16, 8, 41


@pytest.fixture(autouse=True)
def _switches_off_and_a_fixed_day(monkeypatch):
    monkeypatch.delenv("IDENTITY_FEATURES", raising=False)
    monkeypatch.setattr(terms_prompt, "_LOGGED", set())
    from core import minor_safety
    monkeypatch.setattr(minor_safety, "_today_utc", lambda: date(2026, 12, 15))


@pytest.fixture
def reads(monkeypatch):
    """Every lookup of a login's linked profile, by account id; `reads.fail = True` makes the lookup raise."""
    real = account_lifecycle.find_linked_minor_profile
    seen = []

    async def _spy(db, user):
        seen.append(user.get("id"))
        if _spy.fail:
            raise RuntimeError("profiles unreachable")
        return await real(db, user)

    _spy.fail = False
    _spy.seen = seen
    monkeypatch.setattr(account_lifecycle, "find_linked_minor_profile", _spy)
    return _spy


def _hold_on(monkeypatch):
    monkeypatch.setenv("IDENTITY_FEATURES", "barn_staff_end, terms_prompt, terms_hold")


def _login(db, uid, *, own_age=None, profile=None, collection="student_profiles", role="rider"):
    """A rider login with ``own_age`` on its row (none by default) and, if given, a linked profile with ``profile``."""
    if not db.barns.find_one({"id": BARN}):
        db.barns.insert_one({"id": BARN, "name": "Linked Age Barn", "status": "active", "owner_user_id": "someone"})
    db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role,
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                         **(own_age or {})})
    if profile is not None:
        link = {"linked_user_id": uid} if collection == "student_profiles" else {"user_id": uid}
        db[collection].insert_one({"id": f"p_{uid}", "barn_id": BARN, "display_name": uid.title(), **link, **profile})
    return {"Authorization": f"Bearer {create_token(uid, role, BARN)}"}


def _answer(response):
    return response.status_code, response.json().get("detail")


def _me(client, headers):
    me = client.get("/api/auth/me", headers=headers)
    assert me.status_code == 200, me.text
    return me.json()


@pytest.mark.parametrize(("profile", "collection"), [
    ({"birthdate": TEEN}, "student_profiles"),
    ({"minor_status": "minor_13_to_17"}, "student_profiles"),
    ({"birthdate": TEEN, "minor_status": "adult"}, "student_profiles"),       # the date decides before the band
    ({"birthdate": CHILD}, "student_profiles"),
    ({"birthdate": TEEN}, "riders"),
])
def test_a_child_whose_age_is_only_on_the_linked_profile_is_neither_asked_nor_held(
        client, isolated_app_database, monkeypatch, reads, profile, collection):
    _hold_on(monkeypatch)
    headers = _login(isolated_app_database, "linked_teen", profile=profile, collection=collection)
    assert client.get(CONTEXT, headers=headers).status_code == 200
    me = _me(client, headers)
    assert me["terms_status"] == {"state": "not_asked", **CURRENT, "held": False}
    assert not any(key.startswith("_terms") for key in me)                   # nothing private reaches the response
    refused = client.post("/api/auth/terms/accept", headers=headers, json=ACCEPT)
    assert refused.status_code == 403 and refused.json()["detail"]["code"] == "terms_not_asked", refused.text


def test_an_adult_by_the_linked_profile_is_asked_and_held_as_before(client, isolated_app_database, monkeypatch, reads):
    _hold_on(monkeypatch)
    headers = _login(isolated_app_database, "linked_adult", profile={"birthdate": ADULT})
    assert _answer(client.get(CONTEXT, headers=headers)) == HELD
    assert _me(client, headers)["terms_status"]["state"] == "none"


@pytest.mark.parametrize("own_age", [{"birthdate": ADULT, "minor_status": "adult"}, {"minor_status": "minor_13_to_17"},
                                     {"birthdate": TEEN}])
def test_an_account_whose_own_row_records_an_age_is_never_looked_up(client, isolated_app_database, monkeypatch, reads,
                                                                     own_age):
    """The profile says the opposite, and isn't read: the account's own age decides, as before."""
    _hold_on(monkeypatch)
    opposite = {"birthdate": TEEN} if own_age.get("minor_status") == "adult" else {"birthdate": ADULT}
    headers = _login(isolated_app_database, "own_age", own_age=own_age, profile=opposite)
    client.get(CONTEXT, headers=headers)
    _me(client, headers)
    assert reads.seen == []


def test_with_the_prompt_off_nothing_is_read(client, isolated_app_database, reads):
    headers = _login(isolated_app_database, "prompt_off", profile={"birthdate": TEEN})
    assert client.get(CONTEXT, headers=headers).status_code == 200
    assert "terms_status" not in _me(client, headers)
    assert reads.seen == []


def test_a_profile_read_that_fails_holds_nobody_is_logged_and_the_agreement_waits(
        client, isolated_app_database, monkeypatch, reads, caplog):
    _hold_on(monkeypatch)
    reads.fail = True
    headers = _login(isolated_app_database, "unreadable_age", profile={"birthdate": TEEN})
    with caplog.at_level("WARNING", logger="core.terms_prompt"):
        assert client.get(CONTEXT, headers=headers).status_code == 200      # not held
        assert "terms_status" not in _me(client, headers)                   # left out, as any unreadable status
    assert any("unreadable_age" in r.getMessage() for r in caplog.records), [r.getMessage() for r in caplog.records]
    waits = client.post("/api/auth/terms/accept", headers=headers, json=ACCEPT)
    assert waits.status_code == 503, waits.text
    db = isolated_app_database
    assert "terms_acceptance" not in db.users.find_one({"id": "unreadable_age"})


@pytest.fixture
def gate_on(monkeypatch):
    monkeypatch.delenv(gate.DISABLE_ENV, raising=False)


def test_the_payment_gate_reads_the_linked_age_too(client, isolated_app_database, monkeypatch, reads, gate_on):
    """An unpaid owner whose age is only on a linked profile: the payment gate answers, as for any unheld person. If
    the gate took them for a held adult, it would stand aside for the hold, and the route would answer instead."""
    from test_paywall_read_gate import _call, _signup
    db = isolated_app_database
    user, headers = _signup(client)
    db.users.update_one({"id": user["id"]}, {"$unset": {"signup_consent": "", "birthdate": "", "minor_status": ""}})
    db.student_profiles.insert_one({"id": "p_unpaid_teen", "barn_id": user.get("barn_id"), "display_name": "Teen",
                                    "linked_user_id": user["id"], "birthdate": TEEN})
    _hold_on(monkeypatch)
    r = _call(client, "/api/horses", headers)
    assert r.status_code == 402, r.text


def test_with_the_prompt_alone_the_reminder_and_the_agreement_read_the_linked_age(
        client, isolated_app_database, monkeypatch, reads):
    """Without the hold, sign-in reads nothing more, so /auth/me and the agreement read the profile themselves."""
    monkeypatch.setenv("IDENTITY_FEATURES", "barn_staff_end, terms_prompt")
    headers = _login(isolated_app_database, "prompt_only_teen", profile={"birthdate": TEEN})
    assert client.get(CONTEXT, headers=headers).status_code == 200
    assert reads.seen == []                                                   # no read on an ordinary request
    assert _me(client, headers)["terms_status"] == {"state": "not_asked", **CURRENT}
    refused = client.post("/api/auth/terms/accept", headers=headers, json=ACCEPT)
    assert refused.status_code == 403 and refused.json()["detail"]["code"] == "terms_not_asked", refused.text


def test_the_linked_age_never_leaves_in_a_response():
    """Any route that returns the signed-in user through the one serializer leaves the per-request linked age out."""
    from core.helpers import USER_SECRET_FIELDS, _user_safe
    user = {"id": "u1", "full_name": "U", terms_prompt.LINKED_AGE: "minor_13_to_17"}
    assert terms_prompt.LINKED_AGE in USER_SECRET_FIELDS
    assert _user_safe(user) == {"id": "u1", "full_name": "U"}
