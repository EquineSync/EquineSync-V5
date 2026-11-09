"""A child's own login under 13 is managed by their guardian (founder answer 13 for Communications, 9 Nov 2026).

Behind ``IDENTITY_FEATURES=under_13_guardian_profiles``, off. With it on, a rider account whose age (its own, its
student profile's or its rider row's) is under 13 and whose profile has an active guardian link cannot be used:

- a token ends on its next request, and a refresh is refused, with the guardian message the app shows;
- signing in says so only after the password passed; a wrong password stays "Invalid credentials";
- the lock lifts when the link ends, or on the child's 13th birthday by a recorded date (a pinned clock here);
- a guardian, staff, a teen and an adult are never locked;
- the guardian and the barn see "managed by their guardian" on the child's profile.

Each case has a switch-off twin showing main's behaviour. In-process, real app."""
from __future__ import annotations

import pathlib
from datetime import date

import pytest

from core import guardian_managed_login as gml
from core.auth import hash_pwd
from test_c47_minor_sender_policy import BARN, _h, _seed

MESSAGE = gml.GUARDIAN_MANAGED_MESSAGE
PASSWORD = "kid-password-1"
ROOT = pathlib.Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _switch_off(monkeypatch):
    monkeypatch.delenv("IDENTITY_FEATURES", raising=False)


def _on(monkeypatch):
    monkeypatch.setenv("IDENTITY_FEATURES", "barn_staff_end, under_13_guardian_profiles")


def _kid(db, *, link_status="active"):
    """c47_kid: a rider login whose profile stu_kid (born 2018-05-01) has guardian c47_parent."""
    db.users.update_one({"id": "c47_kid"}, {"$set": {"password_hash": hash_pwd(PASSWORD)}})
    db.guardian_links.update_many({"student_profile_id": "stu_kid"}, {"$set": {"status": link_status}})


def _login(client, password=PASSWORD):
    return client.post("/api/auth/login", json={"email": "c47_kid@example.test", "password": password})


# ------------------------------------------------------------------ the switch off: main's behaviour

def test_switch_off_a_guardian_linked_child_under_13_signs_in_and_uses_the_app(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    _kid(db)
    assert client.get("/api/auth/me", headers=_h("c47_kid")).status_code == 200
    assert client.get("/api/horses", headers=_h("c47_kid")).status_code != 401
    assert _login(client).status_code == 200


def test_switch_off_nothing_shows_a_login_state(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    _kid(db)
    links = client.get("/api/student-profiles/stu_kid/guardian-links", headers=_h("c47_admin")).json()
    assert "login_state" not in links
    students = client.get("/api/minor-contact-restrictions", headers=_h("c47_parent")).json()["students"]
    assert all("login_state" not in s for s in students)


# ------------------------------------------------------------------ the switch on: the lock

def test_switch_on_a_live_token_ends_with_the_guardian_message(client, isolated_app_database, monkeypatch):
    _on(monkeypatch)
    db = isolated_app_database
    _seed(db, client)
    _kid(db)
    for path in ("/api/auth/me", "/api/horses"):            # the auth router's check and the shared one
        refused = client.get(path, headers=_h("c47_kid"))
        assert (refused.status_code, refused.json()["detail"]) == (401, MESSAGE), path


def test_switch_on_signing_in_says_so_only_after_the_password(client, isolated_app_database, monkeypatch):
    _on(monkeypatch)
    db = isolated_app_database
    _seed(db, client)
    _kid(db)
    wrong = _login(client, "not-the-password")
    assert wrong.status_code == 401 and wrong.json()["detail"] == "Invalid credentials"
    right = _login(client)
    assert (right.status_code, right.json()["detail"]) == (403, MESSAGE)
    assert "access_token" not in right.json()


def test_switch_on_a_refresh_is_refused_with_the_guardian_message(client, isolated_app_database, monkeypatch):
    _on(monkeypatch)
    db = isolated_app_database
    _seed(db, client)
    _kid(db, link_status="pending")                         # no active guardian yet: the child may sign in
    signed_in = _login(client)
    assert signed_in.status_code == 200, signed_in.text
    db.guardian_links.update_many({"student_profile_id": "stu_kid"}, {"$set": {"status": "active"}})
    refused = client.post("/api/auth/refresh", json={"refresh_token": signed_in.json()["refresh_token"]})
    assert (refused.status_code, refused.json()["detail"]) == (401, MESSAGE)


def test_switch_on_the_lock_lifts_when_the_link_ends(client, isolated_app_database, monkeypatch):
    _on(monkeypatch)
    db = isolated_app_database
    _seed(db, client)
    _kid(db)
    assert client.get("/api/auth/me", headers=_h("c47_kid")).status_code == 401
    db.guardian_links.update_many({"student_profile_id": "stu_kid"}, {"$set": {"status": "revoked"}})
    assert client.get("/api/auth/me", headers=_h("c47_kid")).status_code == 200


def test_switch_on_the_lock_lifts_on_the_13th_birthday_by_the_recorded_date(client, isolated_app_database, monkeypatch):
    """stu_kid was born 2018-05-01 and says "under_13"; the date decides, read on a pinned day (not now())."""
    _on(monkeypatch)
    db = isolated_app_database
    _seed(db, client)
    _kid(db)
    from core import minor_safety
    monkeypatch.setattr(minor_safety, "_today_utc", lambda: date(2031, 4, 30))
    assert client.get("/api/auth/me", headers=_h("c47_kid")).status_code == 401
    monkeypatch.setattr(minor_safety, "_today_utc", lambda: date(2031, 5, 1))
    assert client.get("/api/auth/me", headers=_h("c47_kid")).status_code == 200


def test_switch_on_a_band_with_no_date_stays_locked_until_a_date_is_recorded(client, isolated_app_database, monkeypatch):
    _on(monkeypatch)
    db = isolated_app_database
    _seed(db, client)
    _kid(db)
    db.student_profiles.update_one({"id": "stu_kid"}, {"$set": {"birthdate": None, "minor_status": "under_13"}})
    from core import minor_safety
    monkeypatch.setattr(minor_safety, "_today_utc", lambda: date(2040, 1, 1))
    assert client.get("/api/auth/me", headers=_h("c47_kid")).status_code == 401


def test_switch_on_a_child_with_no_active_guardian_is_not_locked(client, isolated_app_database, monkeypatch):
    _on(monkeypatch)
    db = isolated_app_database
    _seed(db, client)
    _kid(db, link_status="pending")
    assert client.get("/api/auth/me", headers=_h("c47_kid")).status_code == 200


def test_switch_on_a_rider_row_under_13_with_a_guardian_locks_its_login(client, isolated_app_database, monkeypatch):
    """The rider row speaks for the age too (the same fields core.minor_communication reads)."""
    _on(monkeypatch)
    db = isolated_app_database
    _seed(db, client)
    db.users.insert_one({"id": "c47_rowkid", "email": "c47_rowkid@example.test", "full_name": "Rowkid", "role": "rider",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active"})
    db.riders.insert_one({"id": "row-kid", "barn_id": BARN, "full_name": "Rowkid", "user_id": "c47_rowkid",
                          "birthdate": "2019-02-02", "student_profile_id": "stu_kid"})
    db.guardian_links.update_many({"student_profile_id": "stu_kid"}, {"$set": {"status": "active"}})
    from test_c47_minor_sender_policy import create_token
    token = {"Authorization": f"Bearer {create_token('c47_rowkid', 'rider', BARN)}"}
    assert client.get("/api/auth/me", headers=token).json()["detail"] == MESSAGE


@pytest.mark.parametrize("who", ["c47_parent", "c47_admin", "c47_trainer", "c47_mgr", "c47_teen", "c47_adult"])
def test_switch_on_a_guardian_staff_a_teen_or_an_adult_is_never_locked(client, isolated_app_database, monkeypatch, who):
    _on(monkeypatch)
    db = isolated_app_database
    _seed(db, client)
    _kid(db)
    # c47_adult pays for the child's lessons through a rider row; paying is not being the child.
    db.riders.insert_one({"id": "row-paid", "barn_id": BARN, "full_name": "Kid", "account_user_id": "c47_adult",
                          "birthdate": "2018-05-01", "student_profile_id": "stu_kid"})
    assert client.get("/api/auth/me", headers=_h(who)).status_code == 200


# ------------------------------------------------------------------ one read per check

def test_the_check_is_one_aggregation_for_a_rider_and_none_for_anyone_else(monkeypatch):
    """No find, no cache: one aggregation (profiles, rider rows and their guardian links) for a rider account."""
    import asyncio
    _on(monkeypatch)

    class Cursor:
        async def to_list(self, _n):
            return [{"sid": "stu", "birthdate": "2018-05-01", "guardian": [{"id": "gl"}]}]

    class Collection:
        def __init__(self, calls):
            self.calls = calls

        def aggregate(self, pipeline):
            self.calls.append(pipeline)
            return Cursor()

        def __getattr__(self, name):
            raise AssertionError(f"unexpected read: {name}")

    calls: list = []
    db = {"student_profiles": Collection(calls)}
    rider = {"id": "u1", "role": "rider", "student_profile_id": "stu"}
    assert asyncio.run(gml.guardian_managed(db, rider, as_of=date(2026, 11, 9))) is True
    assert len(calls) == 1
    assert asyncio.run(gml.guardian_managed(db, {"id": "u2", "role": "parent"})) is False
    assert len(calls) == 1


# ------------------------------------------------------------------ what the guardian and the barn see

def test_switch_on_the_barn_and_the_guardian_see_the_login_is_managed(client, isolated_app_database, monkeypatch):
    _on(monkeypatch)
    db = isolated_app_database
    _seed(db, client)
    _kid(db)
    links = client.get("/api/student-profiles/stu_kid/guardian-links", headers=_h("c47_admin")).json()
    assert links["login_state"] == "guardian_managed"
    students = {s["id"]: s for s in client.get("/api/minor-contact-restrictions", headers=_h("c47_parent")).json()["students"]}
    assert students["stu_kid"]["login_state"] == "guardian_managed"
    assert students["stu_teen"]["login_state"] == "active"


def test_the_app_shows_the_same_words_the_server_sends():
    source = (ROOT / "frontend/src/lib/guardianManaged.js").read_text()
    assert f'export const GUARDIAN_MANAGED_MESSAGE = "{MESSAGE}";' in source
    assert MESSAGE == "This account is managed by your parent or guardian. Ask them to sign in to EquineSync."
