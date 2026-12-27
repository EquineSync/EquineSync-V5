"""scripts/set_display_name.py renames no login of a student or rider who isn't known to be an adult.

Such a login's name is copied from the student profile the barn keeps when the login is issued, and no route lets
anyone edit either, so a name changed here would no longer match the profile.
"""
import sys

import pytest

from scripts import set_display_name
from test_care_editor_recovery import run_db

THEN = "2026-12-01T00:00:00+00:00"
CHILD, GROWN = "2012-05-04", "1990-05-04"

# What the account says of itself, and the records that name it.
REFUSED = {
    "13 to 17": ({"student_profile_id": "stu", "minor_status": "minor_13_to_17"}, {"minor_status": "minor_13_to_17"}),
    "a child's birthdate": ({"student_profile_id": "stu"}, {"birthdate": CHILD, "minor_status": "adult"}),
    "no age on the profile": ({"student_profile_id": "stu"}, {"minor_status": "unknown"}),
    "only the profile names the login": ({}, {"linked_user_id": "u-1", "minor_status": "minor_13_to_17"}),
    "the login says adult and the profile doesn't": (
        {"student_profile_id": "stu", "minor_status": "adult"}, {"minor_status": "minor_13_to_17"}),
    "a rider with no age anywhere": ({}, None),
}
RENAMED = {
    "a grown student": (
        {"student_profile_id": "stu", "minor_status": "adult"}, {"minor_status": "adult", "birthdate": GROWN}),
    "staff with no student record": ({"role": "read_only_auditor"}, None),
}


def _run(monkeypatch, account, profile, check):
    async def body(db):
        user = {"id": "u-1", "email": "lee@example.test", "full_name": "Lee Before", "role": "rider", "barn_id": "barn",
                "account_status": "active", "updated_at": THEN, **account}
        await db.users.insert_one(dict(user))
        if profile is not None:
            await db.student_profiles.insert_one(
                {"id": "stu", "barn_id": "barn", "display_name": "Lee Before", **profile})
        monkeypatch.setenv("DB_NAME", db.name)
        monkeypatch.setattr(
            sys, "argv", ["set_display_name", "--email", "Lee@Example.test", "--full-name", "Lee After"])
        await check(db, user)
    run_db(body)


@pytest.mark.parametrize("case", REFUSED, ids=[name.replace(" ", "-").replace("'", "") for name in REFUSED])
def test_a_login_of_someone_not_known_to_be_an_adult_is_refused_and_nothing_is_written(monkeypatch, capsys, case):
    async def check(db, user):
        with pytest.raises(SystemExit) as stopped:
            await set_display_name._main()
        assert stopped.value.code == 4
        assert await db.users.find_one({}, {"_id": 0}) == user
        assert await db.audit_log.count_documents({}) == 0
        said = capsys.readouterr()
        assert "Nothing was changed." in said.err
        assert "Lee" not in said.out + said.err and "lee@" not in said.out + said.err
    _run(monkeypatch, *REFUSED[case], check)


@pytest.mark.parametrize("case", RENAMED, ids=[name.replace(" ", "-") for name in RENAMED])
def test_an_adults_login_is_renamed_and_recorded_as_before(monkeypatch, case):
    async def check(db, user):
        await set_display_name._main()
        after = await db.users.find_one({}, {"_id": 0})
        assert after == {**user, "full_name": "Lee After", "updated_at": after["updated_at"]}
        assert after["updated_at"] != THEN
        [line] = await db.audit_log.find({}).to_list(None)
        assert (line["action"], line["resource_id"]) == ("admin.user.display_name.set", "u-1")
        assert line["metadata"] == {"target_email": "lee@example.test", "previous_full_name": "Lee Before",
                                    "new_full_name": "Lee After"}
    _run(monkeypatch, *RENAMED[case], check)
