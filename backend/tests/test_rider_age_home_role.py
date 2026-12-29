"""FF-02-R005 (a), the plan's PR 1: one rule for "a rider account with no age", judged on the person's own role.

The recipient rules classify an account by its stored role, which is the home role
(core/minor_communication._student_for_user reads the users row): a rider with no age anywhere is unknown age, so
guardian-only, in every barn; an owner or trainer with no age is an adult by the account rule, even where they ride
(test_ff04_r008_unknown_age_riders.py). Billing already judged it on the home role (routes/subscriptions.py).

``routes/adulthood.rider_age_missing`` read the role of the barn the person was standing in, so:
- a rider with no age, standing where they own a horse, was not asked for their date of birth (``/auth/me``
  ``needs_birthdate``) and could not record it there (``POST /me/birthdate`` answered 409), though held as unknown age;
- an owner with no age, standing where they ride, was asked for it, though never held.

Now the prompt, the route and billing read the one rule on the home role. No switch: a fix. The real app over a real
MongoDB; synthetic people only.
"""
from __future__ import annotations

import pytest

from core.active_barn import HEADER
from core.auth import create_token
from routes import adulthood, subscriptions

HOME, ELSEWHERE = "barn_age_home", "barn_age_elsewhere"


@pytest.fixture(autouse=True)
def _rider_rule(monkeypatch):
    """The FF-04-R008 rule, not IDENTITY_FEATURES=birthdate_required (which asks every account with no age)."""
    monkeypatch.setenv("IDENTITY_FEATURES", "")


@pytest.fixture
def people(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_many([{"id": HOME, "name": "Home Barn", "status": "active"},
                          {"id": ELSEWHERE, "name": "Other Barn", "status": "active"}])
    base = {"barn_id": HOME, "workspace": "barn", "email_verified": True, "account_status": "active",
            "role_status": "active", "session_version": 0}
    out = {}
    for uid, home, there in (("age_rider", "rider", "horse_owner"), ("age_owner", "horse_owner", "rider")):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.invalid", "full_name": uid, "role": home, **base})
        db.account_memberships.insert_one({"id": f"am_{uid}", "user_id": uid, "barn_id": ELSEWHERE,
                                           "account_id": ELSEWHERE, "account_type": "facility", "source": "invite",
                                           "role": there, "role_status": "active", "membership_status": "active"})
        token = create_token(uid, home, HOME)
        out[uid] = {"home": {"Authorization": f"Bearer {token}"},
                    "elsewhere": {"Authorization": f"Bearer {token}", HEADER: ELSEWHERE}}
    return out


@pytest.mark.parametrize("user, missing", [
    ({"role": "rider"}, True),
    ({"role": "horse_owner"}, False),
    ({"role": "horse_owner", "home_role": "rider"}, True),      # a rider standing where they own a horse
    ({"role": "rider", "home_role": "horse_owner"}, False),     # an owner standing where they ride
    ({"role": "horse_owner", "home_role": "rider", "birthdate": "1990-01-02"}, False),
    ({"role": "horse_owner", "home_role": "rider", "minor_status": "adult"}, False),
])
def test_the_rule_is_judged_on_the_home_role(user, missing):
    assert adulthood.rider_age_missing(user) is missing
    assert subscriptions._rider_age_unknown(user) is missing     # billing reads the same rule


def test_a_rider_with_no_age_is_asked_for_it_where_they_own_a_horse(client, people):
    me = client.get("/api/auth/me", headers=people["age_rider"]["elsewhere"]).json()
    assert (me["barn_id"], me["role"], me.get("needs_birthdate")) == (ELSEWHERE, "horse_owner", True)
    # The page judges the same rule on the home barn's role, which /auth/me lists (lib/billingAccess.riderAgeUnknown).
    assert [barn["role"] for barn in me["barns"] if barn["home"]] == ["rider"]
    assert client.get("/api/auth/me", headers=people["age_rider"]["home"]).json().get("needs_birthdate") is True


def test_an_owner_with_no_age_is_not_asked_for_it_where_they_ride(client, people):
    me = client.get("/api/auth/me", headers=people["age_owner"]["elsewhere"]).json()
    assert (me["barn_id"], me["role"], "needs_birthdate" in me) == (ELSEWHERE, "rider", False)
    assert "needs_birthdate" not in client.get("/api/auth/me", headers=people["age_owner"]["home"]).json()


def test_a_rider_with_no_age_records_it_where_they_own_a_horse(client, people, isolated_app_database):
    saved = client.post("/api/me/birthdate", headers=people["age_rider"]["elsewhere"], json={"birthdate": "1991-04-05"})
    assert saved.status_code == 200, saved.text
    row = isolated_app_database.users.find_one({"id": "age_rider"}, {"_id": 0, "birthdate": 1, "minor_status": 1})
    assert row == {"birthdate": "1991-04-05", "minor_status": "adult"}


def test_an_owner_with_no_age_cannot_record_one_where_they_ride(client, people, isolated_app_database):
    refused = client.post("/api/me/birthdate", headers=people["age_owner"]["elsewhere"],
                          json={"birthdate": "1991-04-05"})
    assert refused.status_code == 409, refused.text
    assert "birthdate" not in isolated_app_database.users.find_one({"id": "age_owner"}, {"_id": 0})
