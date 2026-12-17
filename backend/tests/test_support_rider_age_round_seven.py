"""Support's rider age correction (#1512), the fresh review at 60d9f8e0: what a waiting move to 18 or over leaves behind
when it ends, which records can hold it back, and whose rows and horse access it may touch. Real MongoDB, in process;
dates are relative to today (UTC), never in test ids.
"""
from __future__ import annotations

import pytest

import test_birthdate_corrections as accounts
from core import adulthood
from core import barn_age_corrections as rider_ages
from test_birthdate_corrections import PA, REASON
from test_care_editor_recovery import run_db
from test_support_rider_age_corrections import _born, _call, _seed, audit_rows  # noqa: F401 - an autouse fixture
from test_support_rider_age_waiting import ADULT, MARK, _came_of_age, _link_again, _link_status, _profile

TEEN = "minor_13_to_17"
BACK_TO_15 = {"birthdate": _born(15), "minor_status": TEEN, "age": None}


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("IDENTITY_FEATURES", "adulthood_transition")


async def _login(db, *, years, band, **extra):
    """The rider's own login, named on the profile; the barn's row names no account, as no code writes one there."""
    await db.users.insert_one({"id": "kid-1", "role": "rider", "barn_id": "barn-1", "full_name": "Sam Rider",
                               "birthdate": _born(years), "minor_status": band, "account_status": "active", **extra})
    await db.student_profiles.update_one({"id": "stu-1"}, {"$set": {"linked_user_id": "kid-1"}})


@pytest.mark.parametrize("switches", ["adulthood_transition,birthdate_required", "birthdate_required"])
@pytest.mark.parametrize("swept_first", [False, True])
def test_an_ended_wait_never_lets_the_account_route_finish_a_profile_with_no_date(monkeypatch, switches, swept_first,
                                                                                 audit_rows):
    """The barn corrected the row back to 15. Support then corrects the login; the profile has no age of its own, so
    only the row can say they are a minor."""
    async def check(db):
        await _seed(db)
        await db.student_profiles.update_one({"id": "stu-1"}, {"$unset": {"birthdate": ""}})
        await _login(db, years=15, band=TEEN)
        first = await _call(db, PA, "rider-1", {"birthdate": _born(30), **ADULT})
        assert first.json()["adulthood_step"] == "waiting", first.text
        await db.riders.update_one({"id": "rider-1"}, {"$set": BACK_TO_15})
        if swept_first:
            monkeypatch.setenv("IDENTITY_FEATURES", "adulthood_transition")
            await adulthood.sweep(db)
            assert MARK not in await _profile(db)
        monkeypatch.setenv("IDENTITY_FEATURES", switches)
        resp = await accounts._call(db, PA, "kid-1", {"birthdate": _born(30), **ADULT})
        assert resp.status_code == 200, resp.text
        prof = await _profile(db)
        assert await _link_status(db) == "active" and prof.get("minor_status") != "adult" and MARK not in prof, prof
        assert resp.json()["adulthood_step"] is None, resp.text     # nothing is waiting, and nothing was done
    run_db(check)


@pytest.mark.parametrize("ended_by", ["the row says 15 again", "the row has ended", "the row points elsewhere"])
def test_a_case_brought_forward_for_a_wait_never_completes_once_the_wait_has_ended(on, monkeypatch, ended_by, audit_rows):
    """The case was made due for support's correction, then given back because a stricter record appeared. The profile
    holds a band and no date, so nothing on it moves the case again."""
    real, calls = rider_ages.records_that_disagree, []

    async def appears_later(db_, rider_after, new_status, **kw):
        if kw.get("skip_profile_ids"):
            calls.append(1)
            return [] if len(calls) == 1 else [{"kind": "account", "id": "kid-1", "minor_status": TEEN}]
        return await real(db_, rider_after, new_status, **kw)

    async def check(db):
        await _seed(db)
        await db.student_profiles.update_one({"id": "stu-1"}, {"$unset": {"birthdate": ""}, "$set": {"minor_status": TEEN}})
        monkeypatch.setattr(rider_ages, "records_that_disagree", appears_later)
        first = await _call(db, PA, "rider-1", {"birthdate": _born(30), **ADULT})
        assert first.json()["adulthood_step"] == "waiting" and len(calls) == 2, first.text
        monkeypatch.setattr(rider_ages, "records_that_disagree", real)
        change = {"the row says 15 again": BACK_TO_15, "the row has ended": {"status": "archived"}}
        await db.riders.update_one({"id": "rider-1"}, {"$set": change.get(ended_by, {"student_profile_id": "stu-9"})})
        for _hour in range(2):
            await adulthood.sweep(db)
            prof = await _profile(db)
            assert MARK not in prof and prof["minor_status"] == TEEN, prof
            assert await _link_status(db) == "active"
        # Not stuck: a new correction finishes it.
        await db.riders.update_one({"id": "rider-1"}, {"$set": {**BACK_TO_15, "student_profile_id": "stu-1"},
                                                       "$unset": {"status": ""}})
        again = await _call(db, PA, "rider-1", {"birthdate": _born(30), **ADULT})
        assert again.json()["adulthood_step"] == "done" and await _link_status(db) == "revoked", again.text
    run_db(check)


def test_a_due_case_waits_while_a_rider_row_says_minor_and_the_profile_has_no_date(on):
    async def check(db):
        await _seed(db)
        await db.student_profiles.update_one({"id": "stu-1"}, {"$unset": {"birthdate": ""}})
        await db[adulthood.COLLECTION].insert_one({
            "id": "adt_1", "student_profile_id": "stu-1", "barn_id": "barn-1", "status": adulthood.SCHEDULED,
            "adult_on": adulthood.today_utc().isoformat(), "majority_age": 18, "notices": {}, "continuations": {},
            "history": []})
        await adulthood.sweep(db)
        assert (await _profile(db)).get("minor_status") != "adult" and await _link_status(db) == "active"
        # Another barn's row says nothing about this profile.
        await db.riders.update_one({"id": "rider-1"}, {"$set": {"barn_id": "barn-2"}})
        await adulthood.sweep(db)
        assert (await _profile(db))["minor_status"] == "adult" and await _link_status(db) == "revoked"
    run_db(check)


@pytest.mark.parametrize("ended", [False, True])
@pytest.mark.parametrize("age", ["a date", "none, with a guardian"])
def test_another_profile_of_the_same_login_holds_the_step_while_it_is_current(on, ended, age, audit_rows):
    async def check(db):
        await _seed(db)
        await _login(db, years=30, band="adult")
        await db.student_profiles.insert_one({
            "id": "stu-2", "barn_id": "barn-1", "display_name": "Sam Rider", "linked_user_id": "kid-1",
            **({"birthdate": _born(14)} if age == "a date" else {}),
            "status": "archived" if ended else "lesson_ready"})
        if age != "a date":
            link = await db.guardian_links.find_one({"id": "gl-1"}, {"_id": 0})
            await db.guardian_links.insert_one({**link, "id": "gl-2", "student_profile_id": "stu-2"})
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(30), **ADULT})
        assert resp.json()["adulthood_step"] == ("done" if ended else "waiting"), resp.text
        assert await _link_status(db) == ("revoked" if ended else "active")
        noted = [m["adulthood_waits_for"] for _action, m in audit_rows if m.get("adulthood_waits_for")]
        assert [[r["id"] for r in records] for records in noted] == ([] if ended else [["stu-2"]]), noted
    run_db(check)


def test_the_step_leaves_another_barns_row_that_points_at_the_profile_alone(on, audit_rows):
    async def check(db):
        await _seed(db)
        other = {"id": "rider-9", "barn_id": "barn-2", "full_name": "Someone Else", "age": 15, "minor_status": TEEN,
                 "student_profile_id": "stu-1"}
        await db.riders.insert_one(dict(other))
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(30), **ADULT})
        assert resp.json()["adulthood_step"] == "done", resp.text
        assert await db.riders.find_one({"id": "rider-9"}, {"_id": 0}) == other
        case = await adulthood.case_for(db, "stu-1")
        assert "rider-9" not in case[adulthood.MADE_ADULT_FIELD]["rider_ids"]
        assert "rider-9" not in case["outcome"]["rider_ids_updated"]
    run_db(check)


def test_a_guardian_linked_again_who_continues_horse_care_keeps_the_horse(on, audit_rows):
    """They came of age, were corrected to 15, the guardian was linked again, and then the rider really is 30. The
    guardian's first link, long ended, must not take the horse care their new link continues."""
    async def check(db):
        await _came_of_age(db)
        assert (await _call(db, PA, "rider-1", {"birthdate": _born(15), "reason": REASON})).status_code == 200
        new = (await _link_again(db)).json()
        assert new["id"] != "gl-1" and new["status"] == "active", new
        await db.horses.insert_one({"id": "h-1", "barn_id": "barn-1", "owner_id": "kid-1", "guardian_user_ids": ["par-1"]})
        await db.riders.delete_one({"id": "rider-2"})
        await db.users.update_one({"id": "kid-1"}, {"$set": {"birthdate": _born(30), "minor_status": "adult"}})
        await db[adulthood.COLLECTION].update_one({"student_profile_id": "stu-1"}, {"$set": {
            f"continuations.{new['id']}": {"billing": False, "horse_care": True}}})
        done = await _call(db, PA, "rider-1", {"birthdate": _born(30), **ADULT})
        assert done.json()["adulthood_step"] == "done", done.text
        assert (await db.guardian_links.find_one({"id": new["id"]}))["status"] == adulthood.LINK_CONTINUING
        assert (await db.horses.find_one({"id": "h-1"}))["guardian_user_ids"] == ["par-1"]
    run_db(check)
