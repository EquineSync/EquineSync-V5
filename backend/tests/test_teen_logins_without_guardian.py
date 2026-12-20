"""backend/scripts/teen_logins_without_guardian.py: totals only, before IDENTITY_FEATURES=guardian_terms goes on.

The lead (#1587, comment 7797977793): a 13-to-17 login with no guardian left who counts is left as it is, not asked and
not held. A small script prints totals only: 13-to-17 logins, and how many have no guardian who counts under point 2
(the rule that lets staff issue the login). If the second isn't zero, the list gets built.

The script imports no app code and runs under ``python -I``, as the other founder-run counts do, so it restates the
two rules it reads. These tests fail if either drifts from the app's.
"""
import json
import os
import re
import subprocess
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from core import minor_safety
from core import terms_prompt

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "teen_logins_without_guardian.py"
sys.path.insert(0, str(SCRIPT.parent))
import teen_logins_without_guardian as counter  # noqa: E402

TODAY = date(2026, 12, 15)
NOW = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
BARN = "tc_barn"
TEEN, CHILD, ADULT = "2010-05-01", "2018-05-01", "1985-01-01"
COUNTS = {"authority_scopes": ["ACCOUNT_CREATION"], "status": "active", "barn_id": BARN, "guardian_user_id": "g"}

LINK_VARIANTS = [
    {},
    {"authority_scopes": ["COMMUNICATION"]},
    {"authority_scopes": "ACCOUNT_CREATION, COMMUNICATION"},           # a string of scopes, as the app reads it
    {"authority_scopes": ["account_creation"]},
    {"authority_scopes": None},
    {"restricted_scopes": ["ACCOUNT_CREATION"]},
    {"restricted_scopes": ["MEDIA_RELEASE"]},
    {"restricted_workflows": ["Account_Creation"]},
    {"restricted_workflows": ["media_release"]},
    {"status": "revoked"},
    {"status": " Active "},
    {"status": None},
    {"suspended_at": "2026-12-01"},
    {"suspended": True},
    {"suspended": 0},
    {"disputed": True},
    {"expires_at": "2026-12-01T00:00:00Z"},
    {"expires_at": "2027-01-01"},
    {"expires_at": "soon"},
    {"expires_at": ""},
    {"barn_id": "elsewhere"},
    {"barn_id": None},
    {"barn_id": None, "migration_verified_barn_id": BARN},
    {"barn_id": None, "legacy_barn_id": "elsewhere"},
    {"barn_id": None, "barn_scope_verified": True},
    {"guardian_user_id": None},
    {"guardian_user_id": ""},
]


@pytest.mark.parametrize("change", LINK_VARIANTS, ids=[str(v) for v in LINK_VARIANTS])
def test_the_link_rule_is_the_apps(change):
    link = {**COUNTS, **change}
    student = {"id": "s", "barn_id": BARN}
    assert counter.counts(link, student, NOW) is minor_safety.guardian_counts_for_login(link, student=student, as_of=NOW)


AGE_VARIANTS = [
    ({"birthdate": TEEN}, None), ({"birthdate": ADULT, "minor_status": "minor_13_to_17"}, None),
    ({"birthdate": "2008-12-01"}, None), ({"birthdate": "not a date", "minor_status": "minor_13_to_17"}, None),
    ({"minor_status": " MINOR_13_TO_17 "}, None), ({"minor_status": 17}, None), ({}, None), ({}, {"birthdate": TEEN}),
    ({}, {"minor_status": "minor_13_to_17"}), ({}, {"birthdate": ADULT}), ({"birthdate": "2030-01-01"}, {"birthdate": TEEN}),
    ({"birthdate": CHILD}, None),
]


@pytest.mark.parametrize(("own", "profile"), AGE_VARIANTS, ids=[str(v) for v in AGE_VARIANTS])
def test_the_age_rule_is_the_prompts(monkeypatch, own, profile):
    monkeypatch.setattr(minor_safety, "_today_utc", lambda: TODAY)
    user = {"id": "u", **own}
    if profile is not None or terms_prompt._age_of(user) == minor_safety.MINOR_STATUS_UNKNOWN:
        user[terms_prompt.LINKED_AGE] = terms_prompt._age_of(profile) if profile else minor_safety.MINOR_STATUS_UNKNOWN
    assert counter.age(own, profile, TODAY) == terms_prompt.recorded_age(user)


def _seed(db):
    db.users.insert_many([
        {"id": "u_counted", "account_status": "active", "birthdate": TEEN, "student_profile_id": "sp_counted"},
        {"id": "u_suspended", "account_status": "active", "birthdate": TEEN},
        {"id": "u_no_profile", "account_status": "active", "minor_status": "minor_13_to_17"},
        {"id": "u_profile_age", "account_status": "active", "email": "Kid@Example.test"},
        {"id": "u_rider_record", "account_status": "active"},
        {"id": "u_adult", "account_status": "active", "birthdate": ADULT},
        {"id": "u_child", "account_status": "active", "birthdate": CHILD},
        {"id": "u_deleted", "account_status": "deleted", "birthdate": TEEN},
        {"id": "u_two_guardians", "account_status": "active", "birthdate": TEEN},
        {"id": "u_child_counted", "account_status": "active", "birthdate": CHILD},
    ])
    db.student_profiles.insert_many([
        {"id": "sp_counted", "barn_id": BARN, "birthdate": TEEN},                          # by the login's own link
        {"id": "sp_suspended", "barn_id": BARN, "linked_user_id": "u_suspended", "birthdate": TEEN},
        {"id": "sp_profile_age", "barn_id": BARN, "email": "kid@example.test", "birthdate": TEEN},
        {"id": "sp_two", "barn_id": BARN, "linked_user_id": "u_two_guardians", "birthdate": TEEN},
        {"id": "sp_child_counted", "barn_id": BARN, "linked_user_id": "u_child_counted", "birthdate": CHILD},
    ])
    db.riders.insert_one({"id": "r_1", "barn_id": BARN, "user_id": "u_rider_record", "minor_status": "minor_13_to_17"})
    db.guardian_links.insert_many([
        {**COUNTS, "id": "l1", "student_profile_id": "sp_counted"},
        {**COUNTS, "id": "l2", "student_profile_id": "sp_suspended", "suspended": True},
        {**COUNTS, "id": "l3", "student_profile_id": "sp_two", "status": "revoked"},
        {**COUNTS, "id": "l4", "student_profile_id": "sp_two"},
        {**COUNTS, "id": "l5", "student_profile_id": "sp_profile_age", "barn_id": "elsewhere"},
        {**COUNTS, "id": "l6", "student_profile_id": "sp_child_counted"},
    ])


def test_it_counts_13_to_17_and_under_13_logins_and_those_with_no_guardian_who_counts(isolated_app_database):
    """The lead (#2102 review): under-13 logins too, counted by the same rule and kept apart from the 13-to-17 pair."""
    _seed(isolated_app_database)
    # 13 to 17: counted, two guardians (one revoked): have one. Suspended link, no profile, profile matched by email with
    # only a cross-barn link, rider record with no links: have none. Under 13: one with a counting link, one with no
    # profile. Adult and deleted: neither.
    assert counter.count(isolated_app_database, today=TODAY, now=NOW) == {
        "logins_13_to_17": 6, "without_a_guardian_who_counts": 4,
        "logins_under_13": 2, "under_13_without_a_guardian_who_counts": 1}


def test_the_script_writes_nothing_imports_no_app_code_and_prints_only_totals(isolated_app_database):
    code = SCRIPT.read_text().split('"""', 2)[2]
    # Collection writes only: str.replace and datetime.replace are reads.
    assert not re.search(r"\.(insert_\w+|update_\w+|delete_\w+|replace_one|bulk_write|drop\w*|find_one_and_\w+|rename|"
                         r"create_index\w*)\(", code)
    assert not re.search(r"^\s*(from|import)\s+(core|routes|server|services)\b", code, re.M)
    _seed(isolated_app_database)
    url = os.environ.get("MONGO_URL", "mongodb://localhost:27017")
    env = {**os.environ, "MONGO_URL": url, "DB_NAME": isolated_app_database.name}
    done = subprocess.run([sys.executable, "-I", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert set(json.loads(done.stdout)) == {"logins_13_to_17", "without_a_guardian_who_counts", "logins_under_13",
                                            "under_13_without_a_guardian_who_counts"}
    for private in ("u_", "sp_", "example", BARN):
        assert private not in done.stdout


def test_it_refuses_without_its_settings_and_never_echoes_the_connection_string():
    env = {key: value for key, value in os.environ.items() if key not in ("MONGO_URL", "DB_NAME")}
    done = subprocess.run([sys.executable, "-I", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 2 and "Set MONGO_URL and DB_NAME" in done.stderr
    env = {**os.environ, "MONGO_URL": "mongodb://secret-user:secret-pass@127.0.0.1:1/?bad=option", "DB_NAME": "x"}
    done = subprocess.run([sys.executable, "-I", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 1 and "secret" not in done.stderr + done.stdout
