"""Support's rider age correction (#1512), the fresh review at 60d9f8e0: what a waiting move to 18 or over leaves behind
when it ends, which records can hold it back, and whose rows and horse access it may touch. Real MongoDB, in process;
dates are relative to today (UTC), never in test ids.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

import test_birthdate_corrections as accounts
from core import adulthood
from core import barn_age_corrections as rider_ages
from core import birthdate_corrections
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


@pytest.mark.parametrize("ended_link_read", ["first", "last"])
def test_a_guardian_linked_again_who_continues_horse_care_keeps_the_horse(on, ended_link_read, audit_rows):
    """They came of age, were corrected to 15, the guardian was linked again, and then the rider really is 30. The
    guardian's first link, long ended, must not take the horse care their new link continues."""
    async def check(db):
        await _came_of_age(db)
        assert (await _call(db, PA, "rider-1", {"birthdate": _born(15), "reason": REASON})).status_code == 200
        new = (await _link_again(db)).json()
        assert new["id"] != "gl-1" and new["status"] == "active", new
        if ended_link_read == "last":
            old = await db.guardian_links.find_one_and_delete({"id": "gl-1"}, {"_id": 0})
            await db.guardian_links.insert_one(old)
        links = [row["id"] async for row in db.guardian_links.find({"student_profile_id": "stu-1"})]
        assert links.index("gl-1") == (0 if ended_link_read == "first" else 1)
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


# --- a step that stopped part-way, and what changed before it was tried again ----------------------------------------

async def _stale(db):
    old = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    done = await db[adulthood.COLLECTION].update_one({"student_profile_id": "stu-1", "status": adulthood.COMPLETING},
                                                     {"$set": {"completing_at": old}})
    assert done.matched_count == 1


async def _notes(db, user_id, event):
    return await db.notifications.find({"user_id": user_id, "event_type": event}, {"_id": 0}).to_list(10)


@pytest.mark.parametrize("dated", [True, False])
def test_a_step_that_stopped_before_its_first_write_reads_every_record_again(on, monkeypatch, dated, audit_rows):
    real = rider_ages.record_waiting_date

    async def stops(*_a, **_k):
        raise RuntimeError("the server stopped")

    async def check(db):
        await _seed(db)
        if not dated:
            await db.student_profiles.update_one({"id": "stu-1"}, {"$unset": {"birthdate": ""}, "$set": {"minor_status": TEEN}})
        monkeypatch.setattr(rider_ages, "record_waiting_date", stops)
        first = await _call(db, PA, "rider-1", {"birthdate": _born(30), **ADULT})
        assert first.json()["adulthood_step"] == "waiting", first.text
        monkeypatch.setattr(rider_ages, "record_waiting_date", real)
        await _stale(db)
        await db.riders.update_one({"id": "rider-1"}, {"$set": BACK_TO_15})
        await adulthood.sweep(db)
        prof = await _profile(db)
        assert MARK not in prof and prof.get("minor_status") != "adult" and await _link_status(db) == "active", prof
    run_db(check)


def test_a_retry_leaves_a_row_or_login_corrected_to_a_minor_since_and_lists_it(on, monkeypatch, audit_rows):
    """The date was written, then the server stopped. Before the retry the barn typed the age 15 with no date, and the
    login was corrected too. The step is finished; those newer corrections stand."""
    real = rider_ages.record_waiting_date

    async def stops_after(*a, **k):
        assert await real(*a, **k)
        raise RuntimeError("the server stopped")

    async def check(db):
        await _seed(db)
        await _login(db, years=30, band="adult")
        await db.users.insert_one({"id": "kid-2", "role": "rider", "barn_id": "barn-1", "full_name": "Sam Rider",
                                   "birthdate": _born(30), "minor_status": TEEN, "student_profile_id": "stu-1"})
        monkeypatch.setattr(rider_ages, "record_waiting_date", stops_after)
        first = await _call(db, PA, "rider-1", {"birthdate": _born(30), **ADULT})
        assert first.json()["adulthood_step"] == "waiting", first.text
        monkeypatch.setattr(rider_ages, "record_waiting_date", real)
        await _stale(db)
        typed = {"birthdate": None, "age": 15, "minor_status": TEEN}
        await db.riders.update_one({"id": "rider-1"}, {"$set": typed})
        await db.users.update_one({"id": "kid-1"}, {"$set": {"birthdate": _born(15), "minor_status": TEEN}})
        assert (await adulthood.sweep(db))["completed"] == 1
        row = await db.riders.find_one({"id": "rider-1"}, {"_id": 0})
        assert {k: row[k] for k in typed} == typed
        kid = await db.users.find_one({"id": "kid-1"})
        assert kid["minor_status"] == TEEN and "adult_since" not in kid
        assert (await db.users.find_one({"id": "kid-2"}))["minor_status"] == "adult"   # agreed by its date: lifted
        outcome = (await adulthood.case_for(db, "stu-1"))["outcome"]
        assert (outcome["rider_ids_left_minor"], outcome["account_ids_left_minor"]) == (["rider-1"], ["kid-1"])
        assert not await _notes(db, "kid-1", "adulthood_completed") and await _notes(db, "kid-2", "adulthood_completed")
        assert await _link_status(db) == "revoked"
    run_db(check)


# --- a waiting change never delays the birthday the profile's own date gives -----------------------------------------

RIDER_WORDS = ("{on} {day} your account becomes an adult account. Guardian access ends {then}, except billing or horse care "
               "a guardian chooses to continue. You can end that at any time.")


def _turns_18(days):
    """A date of birth whose 18th birthday is this many days from today."""
    on_ = adulthood.today_utc() + timedelta(days=days)
    try:
        return on_.replace(year=on_.year - 18).isoformat()
    except ValueError:
        return date(on_.year - 18, 3, 1).isoformat()


async def _waits_on_its_login(db, born):
    """Support moved the row to 30. The login was made from the profile's own (wrong) date and still holds it."""
    await _seed(db)
    await db.student_profiles.update_one({"id": "stu-1"}, {"$set": {"birthdate": born}})
    await db.riders.update_one({"id": "rider-1"}, {"$set": {"birthdate": born}})
    await _login(db, years=15, band=TEEN)
    await db.users.update_one({"id": "kid-1"}, {"$set": {"birthdate": born}})
    resp = await _call(db, PA, "rider-1", {"birthdate": _born(30), **ADULT})
    assert resp.json()["adulthood_step"] == "waiting", resp.text
    return resp.json()


def test_a_waiting_profile_still_gets_its_birthday_notices_in_words_that_fit_the_correction(on, audit_rows):
    async def check(db):
        born = _turns_18(20)
        await _waits_on_its_login(db, born)
        await adulthood.sweep(db)
        case = await adulthood.case_for(db, "stu-1")
        day = (adulthood.today_utc() + timedelta(days=20)).isoformat()
        assert case["adult_on"] == day and case["status"] == adulthood.SCHEDULED
        [told] = await _notes(db, "par-1", "adulthood_notice_30")
        assert told["title"] == "Guardian access ends in 20 days"
        assert told["summary"] == (f"Guardian access for this rider ends by {day}, except billing or horse care a guardian "
                                   "chooses to continue. The rider can end that at any time.")
        [rider] = await _notes(db, "kid-1", "adulthood_notice_30")
        assert rider["summary"] == RIDER_WORDS.format(on="By", day=day, then="by then")
        assert MARK in await _profile(db) and await _link_status(db) == "active"
    run_db(check)


def test_the_birthday_on_the_old_date_finishes_a_waiting_change_as_an_ordinary_one(on, audit_rows):
    """The login can't be corrected and still says what it did. On the day, everything is written as main writes it:
    another row of theirs with a typed age too. The date recorded is the corrected one."""
    async def check(db):
        await _waits_on_its_login(db, _turns_18(20))
        old = _turns_18(-1)     # the days pass
        await db.student_profiles.update_one({"id": "stu-1"}, {"$set": {"birthdate": old, f"{MARK}.over.birthdate": old}})
        await db.users.update_one({"id": "kid-1"}, {"$set": {"birthdate": old}})
        await db.riders.insert_one({"id": "rider-2", "barn_id": "barn-1", "full_name": "Sam Rider", "age": 17,
                                    "minor_status": TEEN, "student_profile_id": "stu-1"})
        for _hour in range(2):
            await adulthood.sweep(db)
        day = (adulthood.today_utc() - timedelta(days=1)).isoformat()
        prof = await _profile(db)
        assert (prof["birthdate"], prof["minor_status"], prof["adult_since"]) == (_born(30), "adult", day), prof
        assert MARK not in prof
        kid = await db.users.find_one({"id": "kid-1"})
        assert (kid["minor_status"], kid["adult_since"]) == ("adult", day)
        assert (await db.riders.find_one({"id": "rider-2"}))["minor_status"] == "adult"
        assert await _link_status(db) == "revoked"
        [told] = await _notes(db, "par-1", "adulthood_wait_ended")
        assert told["summary"] == ("Sam Rider is now recorded as 18 or over, so your guardian access has ended, as it does "
                                   "at 18.")
    run_db(check)


@pytest.mark.parametrize("had_a_case", [True, False])
def test_a_case_given_back_returns_to_its_own_date_with_the_guardians_answer(on, monkeypatch, had_a_case, audit_rows):
    real, calls = rider_ages.records_that_disagree, []

    async def appears_later(db_, rider_after, new_status, **kw):
        if kw.get("skip_profile_ids"):
            calls.append(1)
            return [] if len(calls) == 1 else [{"kind": "account", "id": "kid-1", "minor_status": TEEN}]
        return await real(db_, rider_after, new_status, **kw)

    async def check(db):
        await _seed(db)
        born, day = _turns_18(20), (adulthood.today_utc() + timedelta(days=20)).isoformat()
        for rows, rid in ((db.student_profiles, "stu-1"), (db.riders, "rider-1")):
            await rows.update_one({"id": rid}, {"$set": {"birthdate": born}})
        answer = {"gl-1": {"billing": True, "horse_care": False}}
        if had_a_case:
            await adulthood.sweep(db)
            await db[adulthood.COLLECTION].update_one({"student_profile_id": "stu-1"}, {"$set": {"continuations": answer}})
        monkeypatch.setattr(rider_ages, "records_that_disagree", appears_later)
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(30), **ADULT})
        assert resp.json()["adulthood_step"] == "waiting" and len(calls) == 2, resp.text
        case = await adulthood.case_for(db, "stu-1")
        assert (case["adult_on"], case["status"]) == (day, adulthood.SCHEDULED), case
        assert adulthood.FOR_MARK_FIELD not in case
        assert case["continuations"] == (answer if had_a_case else {})
    run_db(check)


def test_a_case_left_due_by_a_crash_is_put_back_while_the_change_waits(on, audit_rows):
    async def check(db):
        await _waits_on_its_login(db, _turns_18(20))
        day = (adulthood.today_utc() + timedelta(days=20)).isoformat()
        await db[adulthood.COLLECTION].insert_one({
            "id": "adt_1", "student_profile_id": "stu-1", "barn_id": "barn-1", "status": adulthood.SCHEDULED,
            "adult_on": adulthood.today_utc().isoformat(), "majority_age": 18, "notices": {}, "continuations": {},
            "history": [], adulthood.FOR_MARK_FIELD: {"since": "x", "adult_on": day}})
        await adulthood.sweep(db)
        case = await adulthood.case_for(db, "stu-1")
        assert case["adult_on"] == day and adulthood.FOR_MARK_FIELD not in case
        assert await _notes(db, "par-1", "adulthood_notice_30") and await _link_status(db) == "active"
    run_db(check)


# --- what support and the guardian are told --------------------------------------------------------------------------

@pytest.mark.parametrize("switches,tail", [
    ("adulthood_transition", " That login's date of birth can't be corrected here yet."),
    ("adulthood_transition,birthdate_required", "")])
def test_support_is_told_which_kind_of_record_holds_the_change_and_no_ids(monkeypatch, switches, tail, audit_rows):
    async def check(db):
        monkeypatch.setenv("IDENTITY_FEATURES", switches)
        answer = await _waits_on_its_login(db, _born(15))
        assert answer["adulthood_waits_on"] == (
            "This change is waiting. Still recorded as under 18: the rider's login." + tail), answer
    run_db(check)


def test_a_waiting_change_names_every_kind_once():
    words = birthdate_corrections.waiting_words
    records = [{"kind": "rider", "id": "r-1"}, {"kind": "student_profile", "id": "s-1"}, {"kind": "rider", "id": "r-2"}]
    assert words(records) == ("This change is waiting. Still recorded as under 18: another student profile, another rider "
                              "record.")
    assert words("unread") == "This change is waiting because the rider's other records couldn't be read."
    assert words(None) is None


@pytest.mark.parametrize("switches,promise", [
    ("adulthood_transition", " We'll tell you if your guardian access ends."), ("", "")])
def test_a_failed_step_tells_the_guardian_so_and_the_sweep_tells_them_once_when_it_ends(monkeypatch, switches, promise,
                                                                                        audit_rows):
    real = birthdate_corrections.come_of_age_one

    async def stops(*_a, **_k):
        raise RuntimeError("the server stopped")

    async def check(db):
        monkeypatch.setenv("IDENTITY_FEATURES", switches)
        await _seed(db)
        monkeypatch.setattr(birthdate_corrections, "come_of_age_one", stops)
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(30), **ADULT})
        assert resp.json()["adulthood_step"] == "waiting", resp.text
        [first] = await _notes(db, "par-1", rider_ages.SUPPORT_AUDIT_ACTION)
        assert first["summary"] == ("EquineSync support corrected the date of birth on Sam Rider's rider record at Synthetic "
                                    f"Barn. The change isn't finished yet.{promise} If this is wrong, contact "
                                    f"{rider_ages.SUPPORT}.")
        monkeypatch.setattr(birthdate_corrections, "come_of_age_one", real)
        for _hour in range(2):
            await adulthood.sweep(db)
        told = await _notes(db, "par-1", "adulthood_wait_ended")
        assert len(told) == (1 if switches else 0) and await _link_status(db) == ("revoked" if switches else "active")
    run_db(check)


def test_a_correction_replaced_by_a_newer_one_says_so_and_tells_no_guardian(on, monkeypatch, audit_rows):
    real = birthdate_corrections.come_of_age_profiles

    async def a_newer_one_lands(db_, ids, **kw):
        await db_.student_profiles.update_one({"id": "stu-1"}, {"$set": {f"{MARK}.for_birthdate": _born(40)}})
        await db_.riders.update_one({"id": "rider-1"}, {"$set": {"birthdate": _born(40)}})
        return await real(db_, ids, **kw)

    async def check(db):
        await _seed(db)
        monkeypatch.setattr(birthdate_corrections, "come_of_age_profiles", a_newer_one_lands)
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(30), **ADULT})
        assert resp.status_code == 200 and resp.json()["adulthood_step"] == "replaced", resp.text
        assert resp.json()["notified"] == 0 and not await _notes(db, "par-1", rider_ages.SUPPORT_AUDIT_ACTION)
        assert [m["replaced"] for _action, m in audit_rows if "replaced" in m] == [True]
    run_db(check)


def test_waiting_wins_over_replaced_and_replaced_over_done():
    done, replaced = {"outcome": {}}, {"skipped": birthdate_corrections.REPLACED}
    waiting, minors = {"skipped": birthdate_corrections.WAITS_SKIP}, {"skipped": birthdate_corrections.ROW_SAYS_MINOR}
    answer = birthdate_corrections.step_answer
    assert answer([done, replaced, waiting]) == "waiting" and answer([replaced, {"error": "X"}]) == "waiting"
    assert answer([done, replaced]) == "replaced" and answer([done, minors]) == "done" and answer([minors]) is None


# --- the birthday notices and a guardian under a protected report ----------------------------------------------------

async def _due_notice(db, waiting):
    """Their 18th birthday is 20 days away; a login, and two guardians."""
    born = _turns_18(20)
    if waiting:
        await _waits_on_its_login(db, born)
        await db.notifications.delete_many({})
    else:
        await _seed(db)
        await db.student_profiles.update_one({"id": "stu-1"}, {"$set": {"birthdate": born}})
        await db.riders.update_one({"id": "rider-1"}, {"$set": {"birthdate": born}})
        await _login(db, years=15, band=TEEN)
        await db.users.update_one({"id": "kid-1"}, {"$set": {"birthdate": born}})
    await db.users.insert_one({"id": "par-2", "role": "parent", "barn_id": "barn-1", "full_name": "Other Parent",
                               "account_status": "active"})
    link = await db.guardian_links.find_one({"id": "gl-1"}, {"_id": 0})
    await db.guardian_links.insert_one({**link, "id": "gl-2", "guardian_user_id": "par-2"})


async def _reported(db, profile_id):
    """An open protected report about par-1; stu-2 is another profile of the same login, with no age of its own."""
    if profile_id == "stu-2":
        await db.student_profiles.insert_one({"id": "stu-2", "barn_id": "barn-1", "display_name": "Sam Rider",
                                              "linked_user_id": "kid-1", "status": "lesson_ready"})
    await db.safeguarding_reports.insert_one({"id": "rep-1", "student_profile_id": profile_id, "barn_id": "barn-1",
                                              "about_user_id": "par-1", "guardian_notice_exception": True, "status": "open"})


@pytest.mark.parametrize("waiting", [False, True])
@pytest.mark.parametrize("named", ["stu-1", "stu-2"])
def test_a_withheld_guardian_gets_no_birthday_notice_and_the_others_do(on, waiting, named, audit_rows):
    async def check(db):
        await _due_notice(db, waiting)
        await _reported(db, named)
        assert (await adulthood.sweep(db))["failed"] == 0
        assert not await _notes(db, "par-1", "adulthood_notice_30")
        assert len(await _notes(db, "par-2", "adulthood_notice_30")) == 1
        assert len(await _notes(db, "kid-1", "adulthood_notice_30")) == 1
        case = await adulthood.case_for(db, "stu-1")
        assert list(case["notices"]) == ["d30"]
        assert "par-1" not in str(adulthood.view_for(case, audience="management"))
    run_db(check)


@pytest.mark.parametrize("waiting", [False, True])
@pytest.mark.parametrize("guardian", ["withheld", "ordinary", "none"])
def test_the_rider_reads_the_same_words_whoever_was_told(on, waiting, guardian, audit_rows):
    async def check(db):
        await _due_notice(db, waiting)
        await db.guardian_links.delete_one({"id": "gl-2"})
        if guardian == "withheld":
            await _reported(db, "stu-1")
        elif guardian == "none":
            await db.guardian_links.delete_many({})
        for _hour in range(2):
            await adulthood.sweep(db)
        day = (adulthood.today_utc() + timedelta(days=20)).isoformat()
        [note] = await _notes(db, "kid-1", "adulthood_notice_30")
        assert note["summary"] == RIDER_WORDS.format(on="By" if waiting else "On", day=day,
                                                     then="by then" if waiting else "then")
        assert list((await adulthood.case_for(db, "stu-1"))["notices"]) == ["d30"]   # sent, whoever was told
    run_db(check)


@pytest.mark.parametrize("waiting", [False, True])
def test_a_birthday_notice_waits_for_the_next_sweep_when_the_withholding_cannot_be_read(on, monkeypatch, waiting, audit_rows):
    from core import safeguarding
    real = safeguarding.guardian_notice_exceptions

    async def fails(*_a, **_k):
        raise RuntimeError("no answer")

    async def check(db):
        await _due_notice(db, waiting)
        monkeypatch.setattr(safeguarding, "guardian_notice_exceptions", fails)
        assert (await adulthood.sweep(db))["failed"] == 1
        assert await db.notifications.count_documents({"event_type": "adulthood_notice_30"}) == 0
        assert (await adulthood.case_for(db, "stu-1"))["notices"] == {}
        monkeypatch.setattr(safeguarding, "guardian_notice_exceptions", real)
        for _hour in range(2):
            assert (await adulthood.sweep(db))["failed"] == 0
        for person in ("par-1", "par-2", "kid-1"):
            assert len(await _notes(db, person, "adulthood_notice_30")) == 1, person
    run_db(check)


def test_a_guardian_withheld_through_another_profile_is_not_told_the_wait_ended(on, audit_rows):
    async def check(db):
        await _due_notice(db, True)
        await _reported(db, "stu-2")
        await db.users.update_one({"id": "kid-1"}, {"$set": {"birthdate": _born(30), "minor_status": "adult"}})
        await adulthood.sweep(db)
        assert await _link_status(db) == "revoked"
        assert not await _notes(db, "par-1", "adulthood_wait_ended")
        assert len(await _notes(db, "par-2", "adulthood_wait_ended")) == 1
    run_db(check)


# --- the review at 81dc3370 -----------------------------------------------------------------------------------------

def test_with_adulthood_off_no_birthday_is_made_and_the_login_still_holds_the_change(monkeypatch, audit_rows):
    """With the switch off, nothing on main writes an 18th birthday. The profile's old date passed 18 and it still says
    13 to 17, as its login does: the change waits, rather than end the guardian's link and leave the login a minor."""
    async def check(db):
        monkeypatch.delenv("IDENTITY_FEATURES", raising=False)
        old = _turns_18(-1)
        await _seed(db)
        await db.student_profiles.update_one({"id": "stu-1"}, {"$set": {"birthdate": old, "minor_status": TEEN}})
        await db.riders.update_one({"id": "rider-1"}, {"$set": {"birthdate": old, "minor_status": TEEN}})
        await _login(db, years=15, band=TEEN)
        await db.users.update_one({"id": "kid-1"}, {"$set": {"birthdate": old}})
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(30), **ADULT})
        assert resp.json()["adulthood_step"] == "waiting", resp.text
        prof = await _profile(db)
        assert (prof["birthdate"], prof["minor_status"]) == (old, TEEN) and MARK in prof
        assert await _link_status(db) == "active"
        assert (await db.users.find_one({"id": "kid-1"}))["minor_status"] == TEEN
    run_db(check)


def test_a_case_claimed_and_then_held_goes_back_so_support_can_still_correct_the_rider(on, monkeypatch, audit_rows):
    """The step claimed the case and stopped before its first write. The login is then corrected to 15, so the change
    waits: the case must not stay "completing", which would refuse every correction and answer."""
    async def stops(*_a, **_k):
        raise RuntimeError("the server stopped")
    real = rider_ages.record_waiting_date

    async def check(db):
        await _seed(db)
        born, day = _turns_18(20), (adulthood.today_utc() + timedelta(days=20)).isoformat()
        for rows, rid in ((db.student_profiles, "stu-1"), (db.riders, "rider-1")):
            await rows.update_one({"id": rid}, {"$set": {"birthdate": born}})
        await _login(db, years=30, band="adult")
        monkeypatch.setattr(rider_ages, "record_waiting_date", stops)
        await _call(db, PA, "rider-1", {"birthdate": _born(30), **ADULT})
        monkeypatch.setattr(rider_ages, "record_waiting_date", real)
        await db.users.update_one({"id": "kid-1"}, {"$set": {"birthdate": _born(15), "minor_status": TEEN}})
        await adulthood.sweep(db)
        assert (await adulthood.case_for(db, "stu-1"))["status"] == adulthood.COMPLETING   # it may still be running
        await _stale(db)
        await adulthood.sweep(db)
        case = await adulthood.case_for(db, "stu-1")
        assert (case["status"], case["adult_on"]) == (adulthood.SCHEDULED, day), case
        assert len(await _notes(db, "par-1", "adulthood_notice_30")) == 1
        down = await _call(db, PA, "rider-1", {"birthdate": _born(15), "reason": REASON})
        assert down.status_code == 200 and await _link_status(db) == "active", down.text
    run_db(check)


def test_a_case_whose_wait_ended_before_it_was_put_back_keeps_its_answers(on, audit_rows):
    async def check(db):
        await _seed(db)
        day = (adulthood.today_utc() + timedelta(days=20)).isoformat()
        await db.student_profiles.update_one({"id": "stu-1"}, {"$set": {"birthdate": _turns_18(20)}})
        answers = {"gl-1": {"billing": True, "horse_care": False}}
        await db[adulthood.COLLECTION].insert_one({
            "id": "adt_1", "student_profile_id": "stu-1", "barn_id": "barn-1", "status": adulthood.SCHEDULED,
            "adult_on": adulthood.today_utc().isoformat(), "majority_age": 18, "notices": {"d30": "sent"},
            "continuations": answers, "history": [], adulthood.FOR_MARK_FIELD: {"since": "x", "adult_on": day}})
        await adulthood.sweep(db)
        case = await adulthood.case_for(db, "stu-1")
        assert (case["id"], case["adult_on"], case["status"]) == ("adt_1", day, adulthood.SCHEDULED), case
        assert case["continuations"] == answers and case["notices"] == {"d30": "sent"}
        assert adulthood.FOR_MARK_FIELD not in case and await _link_status(db) == "active"
    run_db(check)


def test_a_birthday_that_stopped_after_its_first_write_is_finished_as_a_birthday(on, monkeypatch, audit_rows):
    real = rider_ages.record_waiting_date

    async def stops_after(*a, **k):
        assert await real(*a, **k)
        raise RuntimeError("the server stopped")

    async def check(db):
        await _waits_on_its_login(db, _turns_18(20))
        old = _turns_18(-1)
        await db.student_profiles.update_one({"id": "stu-1"}, {"$set": {"birthdate": old, f"{MARK}.over.birthdate": old}})
        await db.users.update_one({"id": "kid-1"}, {"$set": {"birthdate": old}})
        await db.riders.insert_one({"id": "rider-2", "barn_id": "barn-1", "full_name": "Sam Rider", "age": 17,
                                    "minor_status": TEEN, "student_profile_id": "stu-1"})
        monkeypatch.setattr(rider_ages, "record_waiting_date", stops_after)
        await adulthood.sweep(db)
        monkeypatch.setattr(rider_ages, "record_waiting_date", real)
        await _stale(db)
        await adulthood.sweep(db)
        assert (await db.users.find_one({"id": "kid-1"}))["minor_status"] == "adult"
        assert (await db.riders.find_one({"id": "rider-2"}))["minor_status"] == "adult"
        assert MARK not in await _profile(db) and await _link_status(db) == "revoked"
    run_db(check)


def test_a_second_run_that_read_the_profile_first_never_reopens_a_completed_case(on, monkeypatch, audit_rows):
    """Two runs at once: the other one finishes between this one's read and its writes. Reopened, the case would forget
    which logins it made adult, and a later correction to a minor would leave them."""
    real, calls = rider_ages.waiting_state, []

    async def the_other_run_finishes(db_, profile, **kw):
        calls.append(1)
        state = await real(db_, profile, **kw)
        if len(calls) == 1:
            row = await birthdate_corrections.come_of_age_one(db_, profile["id"], today=adulthood.today_utc())
            assert birthdate_corrections.step_done(row), row
        return state

    async def check(db):
        await _seed(db)
        await db.users.insert_one({"id": "kid-2", "role": "rider", "barn_id": "barn-1", "full_name": "Sam Rider",
                                   "birthdate": _born(30), "minor_status": TEEN, "student_profile_id": "stu-1"})
        monkeypatch.setattr(rider_ages, "waiting_state", the_other_run_finishes)
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(30), **ADULT})
        assert resp.status_code == 200, resp.text
        assert resp.json()["adulthood_step"] == "done", resp.text
        case = await adulthood.case_for(db, "stu-1")
        assert case["status"] == adulthood.COMPLETED
        assert case[adulthood.MADE_ADULT_FIELD]["account_ids"] == ["kid-2"]
        assert len(await _notes(db, "kid-2", "adulthood_completed")) == 1
        [told] = await _notes(db, "par-1", rider_ages.SUPPORT_AUDIT_ACTION)   # the other run ended this link
        assert "hasn't changed yet" not in told["summary"] and "as it does at 18" in told["summary"], told["summary"]
    run_db(check)


@pytest.mark.parametrize("days", [20, -1])
def test_a_case_put_back_with_no_date_follows_the_date_recorded_later(on, days, audit_rows):
    """Brought to today for a correction while the profile had no date, then given back with none to return to. The
    correction ended; later the profile's date is recorded. The case follows that date: notices before it, the
    guardian's access ending on it."""
    async def check(db):
        await _seed(db)
        born = _turns_18(days)
        await db.student_profiles.update_one({"id": "stu-1"}, {"$set": {"birthdate": born, "minor_status": TEEN}})
        await db.riders.update_one({"id": "rider-1"}, {"$set": {"birthdate": born}})
        await db[adulthood.COLLECTION].insert_one({
            "id": "adt_1", "student_profile_id": "stu-1", "barn_id": "barn-1", "status": adulthood.SCHEDULED,
            "adult_on": adulthood.today_utc().isoformat(), "majority_age": 18, "notices": {}, "continuations": {},
            "history": [], adulthood.FOR_MARK_FIELD: {"since": "x", "adult_on": None}})
        for _hour in range(2):
            await adulthood.sweep(db)
        case = await adulthood.case_for(db, "stu-1")
        if days > 0:
            day = (adulthood.today_utc() + timedelta(days=days)).isoformat()
            assert (case["status"], case["adult_on"]) == (adulthood.SCHEDULED, day), case
            assert adulthood.FOR_MARK_FIELD not in case and await _link_status(db) == "active"
            assert len(await _notes(db, "par-1", "adulthood_notice_30")) == 1
        else:
            assert case["status"] == adulthood.COMPLETED, case
            assert await _link_status(db) == "revoked"
    run_db(check)


def test_a_withheld_guardian_gets_no_copy_of_the_riders_birthday_notice_through_routing(on, monkeypatch, audit_rows):
    """With minor notice routing on, the rider's notice is copied to their standing guardians. Routing reads the
    withholding for one profile; the report here names another profile of the same login."""
    from core import minor_sender_policy

    async def check(db):
        await _due_notice(db, False)
        await _reported(db, "stu-2")
        monkeypatch.setattr(minor_sender_policy, "in_effect", lambda: True)
        assert (await adulthood.sweep(db))["failed"] == 0
        assert await db.notifications.count_documents({"user_id": "par-1"}) == 0
        assert await db.notifications.count_documents({"user_id": "par-2"}) >= 1
    run_db(check)


def test_a_guardian_withheld_through_the_profile_the_login_itself_names_gets_no_birthday_notice(on, audit_rows):
    """The login is this profile's linked user and carries another profile id of its own; the report names that one."""
    async def check(db):
        await _due_notice(db, False)
        await db.student_profiles.update_one({"id": "stu-1"}, {"$set": {"linked_user_id": "kid-1"}})
        await db.users.update_one({"id": "kid-1"}, {"$set": {"student_profile_id": "stu-3"}})
        await db.student_profiles.insert_one({"id": "stu-3", "barn_id": "barn-2", "display_name": "Sam Rider",
                                              "status": "lesson_ready"})
        await db.safeguarding_reports.insert_one({"id": "rep-3", "student_profile_id": "stu-3", "barn_id": "barn-2",
                                                  "about_user_id": "par-1", "guardian_notice_exception": True,
                                                  "status": "open"})
        assert (await adulthood.sweep(db))["failed"] == 0
        assert not await _notes(db, "par-1", "adulthood_notice_30")
        assert len(await _notes(db, "par-2", "adulthood_notice_30")) == 1
    run_db(check)
