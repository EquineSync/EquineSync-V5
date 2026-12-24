"""Support's rider age correction (#1512): a move to 18 or over waits on the student profile until every record agrees,
and a correction back to a minor undoes what an 18th birthday set. What each person's record, login and guardian link
hold afterwards. Real MongoDB, in process; dates are relative to today (UTC), never in test ids.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core import adulthood
from core import barn_age_corrections as rider_ages
from test_birthdate_corrections import NOTE, PA, REASON
from test_care_editor_recovery import run_db
from test_support_rider_age_corrections import (_born, _call, _seed, _today, _waiting,
                                                audit_rows)  # noqa: F401 - audit_rows is an autouse fixture

ADULT = {"reason": REASON, "evidence_note": NOTE}
MARK = rider_ages.WAITS_FIELD
MANAGER = {"id": "mgr-1", "role": "barn_manager", "barn_id": "barn-1"}


async def _profile(db):
    return await db.student_profiles.find_one({"id": "stu-1"}, {"_id": 0})


async def _link_status(db):
    return (await db.guardian_links.find_one({"id": "gl-1"}))["status"]


async def _account_agrees(db):
    await db.users.update_one({"id": "kid-1"}, {"$set": {"birthdate": _born(30), "minor_status": "adult"}})


def _outcomes(audit_rows):
    return [m for action, m in audit_rows if action == rider_ages.SUPPORT_AUDIT_ACTION and m.get("phase") == "outcome"]


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("IDENTITY_FEATURES", "adulthood_transition")


# --- a move to adult: what waits, and how it ends --------------------------------------------------------------------

def test_the_mark_is_written_with_the_row_even_when_no_other_record_disagrees(monkeypatch, audit_rows):
    """F5: the step fails right after the row is written. The profile still carries the waiting date, so the same
    request again finishes it."""
    from core import birthdate_corrections
    real = birthdate_corrections.come_of_age_one

    async def stops(*_a, **_k):
        raise RuntimeError("the server stopped")

    async def check(db):
        await _seed(db)
        monkeypatch.setattr(birthdate_corrections, "come_of_age_one", stops)
        first = await _call(db, PA, "rider-1", {"birthdate": _born(30), **ADULT})
        assert first.status_code == 200 and first.json()["adulthood_step"] == "waiting", first.text
        prof = await _profile(db)
        assert prof[MARK]["for_birthdate"] == _born(30) and prof["birthdate"] == _born(15)
        monkeypatch.setattr(birthdate_corrections, "come_of_age_one", real)
        again = await _call(db, PA, "rider-1", {"birthdate": _born(30), **ADULT})
        assert again.status_code == 200 and again.json()["adulthood_step"] == "done", again.text
        prof = await _profile(db)
        assert (prof["birthdate"], prof["minor_status"]) == (_born(30), "adult") and MARK not in prof
        assert await _link_status(db) == "active"   # turning 18 ends no link (#1672)
    run_db(check)


def test_the_same_date_again_is_a_retry_only_while_it_waits(audit_rows):
    """F7, with adulthood off (no sweep runs): support's retry finishes the wait once the account agrees; after that
    the same date is refused as already on record."""
    async def check(db):
        await _waiting(db)
        still = await _call(db, PA, "rider-1", {"birthdate": _born(30), **ADULT})
        assert still.status_code == 200 and still.json()["adulthood_step"] == "waiting", still.text
        await _account_agrees(db)
        done = await _call(db, PA, "rider-1", {"birthdate": _born(30), **ADULT})
        assert done.json()["adulthood_step"] == "done" and done.json()["profile_corrected"] is True, done.text
        assert (await _profile(db))["birthdate"] == _born(30)
        refused = await _call(db, PA, "rider-1", {"birthdate": _born(30), **ADULT})
        assert refused.status_code == 409 and "already the date" in refused.text
    run_db(check)


def test_a_profile_with_no_age_of_its_own_waits_too_and_its_retry_needs_the_note(audit_rows):
    """Its row says adult at once, so only the mark shows the move isn't finished: the retry is allowed, needs the
    evidence note again, and gives the profile the date with the band."""
    async def check(db):
        await _seed(db)
        await db.student_profiles.update_one({"id": "stu-1"}, {"$unset": {"birthdate": ""}})
        await db.users.insert_one({"id": "kid-1", "role": "rider", "barn_id": "barn-1", "full_name": "Sam Rider",
                                   "birthdate": _born(15), "minor_status": "minor_13_to_17", "account_status": "active"})
        await db.riders.update_one({"id": "rider-1"}, {"$set": {"user_id": "kid-1"}})
        first = await _call(db, PA, "rider-1", {"birthdate": _born(30), **ADULT})
        assert first.json()["adulthood_step"] == "waiting", first.text
        assert "birthdate" not in await _profile(db)
        await _account_agrees(db)
        bare = await _call(db, PA, "rider-1", {"birthdate": _born(30), "reason": REASON})
        assert bare.status_code == 422 and "evidence" in bare.text
        done = await _call(db, PA, "rider-1", {"birthdate": _born(30), **ADULT})
        assert done.json()["adulthood_step"] == "done", done.text
        prof = await _profile(db)
        assert (prof["birthdate"], prof["minor_status"]) == (_born(30), "adult")
    run_db(check)


def test_the_sweep_finds_the_waiting_profile_and_records_date_and_band(on, monkeypatch, audit_rows):
    """The profile's own date is a 15-year-old's, so only the mark can lead the sweep to it. The case uses the mark's
    date: a typed age on another of their rows becomes the age that date gives."""
    async def check(db):
        await _waiting(db)
        await db.riders.insert_one({"id": "rider-2", "barn_id": "barn-1", "full_name": "Sam Rider", "age": 31,
                                    "student_profile_id": "stu-1", "minor_status": "adult"})
        await _account_agrees(db)
        counts = await adulthood.sweep(db)
        assert counts["completed"] == 1 and counts["failed"] == 0, counts
        prof = await _profile(db)
        assert (prof["birthdate"], prof["minor_status"]) == (_born(30), "adult") and MARK not in prof
        assert (await adulthood.case_for(db, "stu-1"))["status"] == adulthood.COMPLETED
        assert await _link_status(db) == "active"   # turning 18 ends no link (#1672)
    run_db(check)


def test_the_completion_takes_a_typed_age_from_the_waiting_date(on, audit_rows):
    """On the birthday the profile's own old date gives, when a row that still says minor is written as on any other
    (a step for the correction alone leaves such a row: round seven)."""
    async def check(db):
        await _waiting(db)
        await db.riders.insert_one({"id": "rider-2", "barn_id": "barn-1", "full_name": "Sam Rider", "age": 15,
                                    "student_profile_id": "stu-1"})
        await db.student_profiles.update_one({"id": "stu-1"}, {"$set": {
            "birthdate": _born(19), f"{MARK}.over.birthdate": _born(19)}})
        assert (await adulthood.sweep(db))["completed"] == 1
        row = await db.riders.find_one({"id": "rider-2"})
        assert (row["age"], row["minor_status"]) == (30, "adult")
    run_db(check)


def test_a_step_that_stopped_after_writing_the_date_is_finished_not_left(on, monkeypatch, audit_rows):
    """The completion writes the date, then stops. The mark is still there, so the next sweep past the stale limit
    finishes it and the guardian is told their access ended."""
    async def check(db):
        await _waiting(db)
        await db.notifications.delete_many({})
        await _account_agrees(db)
        real = adulthood._settle_rider_rows

        async def stops(*_a, **_k):
            raise RuntimeError("the server stopped")
        monkeypatch.setattr(adulthood, "_settle_rider_rows", stops)
        await adulthood.sweep(db)
        prof = await _profile(db)
        assert prof["birthdate"] == _born(30) and prof[MARK]["started"], prof
        monkeypatch.setattr(adulthood, "_settle_rider_rows", real)
        old = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        await db[adulthood.COLLECTION].update_one({"student_profile_id": "stu-1"}, {"$set": {"completing_at": old}})
        await adulthood.sweep(db)
        assert MARK not in await _profile(db) and await _link_status(db) == "active"
        notes = await db.notifications.find({"user_id": "par-1"}, {"_id": 0}).to_list(10)
        assert len([n for n in notes if n["event_type"] == "adulthood_wait_ended"]) == 1, notes
    run_db(check)


@pytest.mark.parametrize("later", ["the row points elsewhere", "the row has ended", "the row's date changed",
                                   "the profile's age was recorded", "the profile moved barn", "the mark is damaged"])
def test_a_mark_that_no_longer_stands_is_dropped_and_the_profile_left_alone(on, later, audit_rows):
    """F9, and any later age: every record would now agree, but this correction no longer speaks for the profile."""
    async def check(db):
        await _waiting(db)
        await _account_agrees(db)
        before = {"birthdate": _born(15)}
        if later == "the row points elsewhere":
            await db.riders.update_one({"id": "rider-1"}, {"$set": {"student_profile_id": "stu-9"}})
        elif later == "the row has ended":
            await db.riders.update_one({"id": "rider-1"}, {"$set": {"status": "archived"}})
        elif later == "the row's date changed":
            await db.riders.update_one({"id": "rider-1"}, {"$set": {"birthdate": _born(40)}})
        elif later == "the profile's age was recorded":
            before = {"birthdate": _born(14)}
            await db.student_profiles.update_one({"id": "stu-1"}, {"$set": before})
        elif later == "the profile moved barn":
            await db.student_profiles.update_one({"id": "stu-1"}, {"$set": {"barn_id": "barn-2"}})
        else:
            await db.student_profiles.update_one({"id": "stu-1"}, {"$set": {MARK: "damaged"}})
        await adulthood.sweep(db)
        prof = await _profile(db)
        assert MARK not in prof and prof["birthdate"] == before["birthdate"], prof
        assert prof.get("minor_status") != "adult" and await _link_status(db) == "active"
        [why] = [m["because"] for action, m in audit_rows if action == "identity.adulthood.wait_ended"]
        assert why == {"the row has ended": "rider_record_ended", "the mark is damaged": "mark_unreadable",
                       "the row's date changed": "newer_age_on_the_rider_record",
                       "the profile's age was recorded": "newer_age_on_the_profile"}.get(later, "profile_link_changed")
    run_db(check)


def test_barn_management_sees_the_recorded_date_and_no_waiting_mark(audit_rows):
    """1g, through the routes barn management reads."""
    import httpx
    from fastapi import FastAPI
    from routes.student_guardians import build_router

    async def check(db):
        await _waiting(db)
        app = FastAPI()
        app.include_router(build_router(db=db, get_current_user=lambda: MANAGER, mailer_send=None,
                                        base_url_from_request=None, new_id=None), prefix="/api")
        paths = [r.path for r in app.routes if getattr(r, "methods", None) == {"GET"} and "student" in r.path]
        listing = next(p for p in paths if p.endswith("student-profiles"))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            listed = await client.get(listing)
            assert listed.status_code == 200, listed.text
            [row] = listed.json()
            one = (await client.get(listing + "/stu-1")).json()
        for doc in (row, one):
            assert doc["birthdate"] == _born(15) and MARK not in doc and _born(30) not in str(doc), doc
    run_db(check)


# --- the account route and a waiting profile -------------------------------------------------------------------------

async def _correct_account(db, monkeypatch, body):
    import test_birthdate_corrections as accounts
    monkeypatch.setenv("IDENTITY_FEATURES", "adulthood_transition,birthdate_required")
    return await accounts._call(db, PA, "kid-1", body)


def test_correcting_the_account_finishes_the_waiting_profile_on_the_marks_date(monkeypatch, audit_rows):
    """1e: the account was the last record to disagree. The profile gets the rider correction's date, not the
    account's."""
    async def check(db):
        await _waiting(db)
        await db.student_profiles.update_one({"id": "stu-1"}, {"$set": {"linked_user_id": "kid-1"}})
        resp = await _correct_account(db, monkeypatch, {"birthdate": _born(31), **ADULT})
        assert resp.status_code == 200, resp.text
        prof = await _profile(db)
        assert (prof["birthdate"], prof["minor_status"]) == (_born(30), "adult") and MARK not in prof
        assert await _link_status(db) == "active"   # turning 18 ends no link (#1672)
        assert resp.json()["adulthood_step"] == "done"
    run_db(check)


def test_correcting_the_account_leaves_the_profile_waiting_while_another_record_disagrees(monkeypatch, audit_rows):
    async def check(db):
        await _waiting(db)
        await db.student_profiles.update_one({"id": "stu-1"}, {"$set": {"linked_user_id": "kid-1"}})
        await db.riders.insert_one({"id": "rider-2", "barn_id": "barn-1", "full_name": "Sam Rider", "birthdate": _born(15),
                                    "minor_status": "minor_13_to_17", "student_profile_id": "stu-1"})
        resp = await _correct_account(db, monkeypatch, {"birthdate": _born(30), **ADULT})
        assert resp.status_code == 200, resp.text
        prof = await _profile(db)
        assert prof[MARK]["for_birthdate"] == _born(30) and prof["birthdate"] == _born(15)
        assert await _link_status(db) == "active" and resp.json()["adulthood_step"] == "waiting"
    run_db(check)


def test_a_failed_step_leaves_the_accounts_correction_standing_and_says_waiting(monkeypatch, audit_rows):
    """Point 4."""
    from core import birthdate_corrections

    async def stops(*_a, **_k):
        raise RuntimeError("the server stopped")

    async def check(db):
        await _waiting(db)
        await db.student_profiles.update_one({"id": "stu-1"}, {"$set": {"linked_user_id": "kid-1"}})
        monkeypatch.setattr(birthdate_corrections, "come_of_age_one", stops)
        resp = await _correct_account(db, monkeypatch, {"birthdate": _born(30), **ADULT})
        assert resp.status_code == 200 and resp.json()["adulthood_step"] == "waiting", resp.text
        assert (await db.users.find_one({"id": "kid-1"}))["birthdate"] == _born(30)
        prof = await _profile(db)
        assert prof[MARK]["for_birthdate"] == _born(30) and prof["birthdate"] == _born(15)
        assert await _link_status(db) == "active"
    run_db(check)


def test_an_accounts_move_to_adult_ends_no_link_while_the_profile_says_minor(monkeypatch, audit_rows):
    """2f: support set the profile to 14, then moves the login to adult. The profile says minor, so nothing of its
    guardian's ends and its case stays on the minor's date."""
    async def check(db):
        await _seed(db)
        await db.users.insert_one({"id": "kid-1", "role": "rider", "barn_id": "barn-1", "full_name": "Sam Rider",
                                   "birthdate": _born(15), "minor_status": "minor_13_to_17", "account_status": "active"})
        await db.student_profiles.update_one({"id": "stu-1"}, {"$set": {"linked_user_id": "kid-1"}})
        await db[adulthood.COLLECTION].insert_one(_case(adulthood.SCHEDULED, _today().isoformat()))
        down = await _call(db, PA, "rider-1", {"birthdate": _born(14), "reason": REASON})
        assert down.status_code == 200, down.text
        on_ = (await adulthood.case_for(db, "stu-1"))["adult_on"]
        resp = await _correct_account(db, monkeypatch, {"birthdate": _born(30), **ADULT})
        assert resp.status_code == 200, resp.text
        assert [r.get("skipped") for r in resp.json()["adulthood"]] == ["profile_date_says_minor"], resp.text
        assert await _link_status(db) == "active" and (await _profile(db))["birthdate"] == _born(14)
        assert (await adulthood.case_for(db, "stu-1"))["adult_on"] == on_
        note = await db.notifications.find_one({"user_id": "par-1", "event_id": "birthdate_correction:kid-1"})
        assert note and "Messages to them still copy you for now." in note["summary"]
    run_db(check)


# --- a correction back to a minor, and the 18th-birthday case --------------------------------------------------------

def _case(status, adult_on, **extra):
    return {"id": "adt_1", "student_profile_id": "stu-1", "barn_id": "barn-1", "status": status, "adult_on": adult_on,
            "majority_age": 18, "threshold_version": "v1", "notices": {}, "continuations": {},
            "created_at": "2026-11-01T00:00:00+00:00", "history": [], **extra}


async def _came_of_age(db):
    """The profile's own (wrong) date made them 18 a little while ago, and the app's own sweep did the rest: two
    logins, a second rider row, and a contact limit their guardian had set."""
    await _seed(db)
    born = (datetime.fromisoformat(_born(18)).date() - timedelta(days=5)).isoformat()
    await db.student_profiles.update_one({"id": "stu-1"}, {"$set": {
        "birthdate": born, "minor_status": "minor_13_to_17", "linked_user_id": "kid-1"}})
    await db.riders.update_one({"id": "rider-1"}, {"$set": {"birthdate": born}})
    await db.riders.insert_one({"id": "rider-2", "barn_id": "barn-1", "full_name": "Sam Rider", "age": 17,
                                "minor_status": "minor_13_to_17", "student_profile_id": "stu-1"})
    await db.users.insert_many([
        {"id": "kid-1", "role": "rider", "barn_id": "barn-1", "full_name": "Sam Rider", "account_status": "active",
         "minor_status": "minor_13_to_17"},
        {"id": "kid-2", "role": "rider", "barn_id": "barn-1", "full_name": "Sam Rider", "account_status": "active",
         "student_profile_id": "stu-1", "birthdate": _born(30), "minor_status": "adult"}])
    await db.minor_contact_restrictions.insert_many([
        {"id": "lim-1", "student_profile_id": "stu-1", "adult_user_id": "t-9", "status": "active"},
        {"id": "lim-2", "student_profile_id": "stu-1", "adult_user_id": "t-8", "status": "withdrawn"}])
    assert (await adulthood.sweep(db))["completed"] == 1
    assert await _link_status(db) == "active"   # turning 18 ends no link (#1672)
    assert (await db.minor_contact_restrictions.find_one({"id": "lim-1"}))["status"] == "ended_at_adulthood"
    case = await adulthood.case_for(db, "stu-1")
    assert case["status"] == adulthood.COMPLETED
    return case


def test_a_correction_to_a_minor_undoes_what_the_birthday_set(on, audit_rows):
    """2a, b, d, e."""
    async def check(db):
        old = await _came_of_age(db)
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(15), "reason": REASON})
        assert resp.status_code == 200, resp.text
        prof = await _profile(db)
        assert (prof["birthdate"], prof["minor_status"]) == (_born(15), "minor_13_to_17")
        assert "adult_since" not in prof and "minor_status_source" not in prof
        login = await db.users.find_one({"id": "kid-1"})
        assert login["minor_status"] == "minor_13_to_17" and "adult_since" not in login
        assert (await db.users.find_one({"id": "kid-2"}))["minor_status"] == "adult"      # its own date says 30
        row = await db.riders.find_one({"id": "rider-2"})
        assert (row["minor_status"], row["age"]) == ("minor_13_to_17", None)
        limits = {r["id"]: r["status"] for r in await db.minor_contact_restrictions.find({}).to_list(5)}
        assert limits == {"lim-1": "active", "lim-2": "withdrawn"}
        assert await _link_status(db) == "active"
        want = {"accounts_put_back": ["kid-1"], "accounts_left_adult": ["kid-2"], "rider_ids_put_back": ["rider-2"],
                "contact_limits_put_back": 1}
        assert resp.json()["adulthood_undone"] == want, resp.text
        assert resp.json()["guardian_access"] is None   # turning 18 ended no link (#1672): nobody to invite again
        assert "Only a guardian linked to this rider can lift" in resp.json()["contact_limits"]
        [outcome] = _outcomes(audit_rows)
        assert outcome["adulthood_undone"] == want and "guardian_links_not_restored" not in outcome
        case = await adulthood.case_for(db, "stu-1")
        assert case["status"] == adulthood.SCHEDULED and case["notices"] == {} and case["id"] != old["id"]
        assert case["adult_on"] == adulthood.adult_on(datetime.fromisoformat(_born(15)).date(), 18).isoformat()
        assert "outcome" not in case and "completed_at" not in case
        earlier = case["history"][-1]["earlier"]
        assert earlier["id"] == old["id"] and earlier["outcome"] == old["outcome"]
    run_db(check)


def test_an_account_goes_back_to_the_band_the_corrected_date_gives_not_the_one_it_had(on, audit_rows):
    async def check(db):
        await _came_of_age(db)
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(11), "reason": REASON})
        assert resp.status_code == 200, resp.text
        assert (await db.users.find_one({"id": "kid-1"}))["minor_status"] == "under_13"   # it had 13 to 17 before
        assert (await db.riders.find_one({"id": "rider-2"}))["minor_status"] == "under_13"
    run_db(check)


def test_an_account_whose_own_date_says_under_13_is_never_put_back_looser(on, audit_rows):
    async def check(db):
        await _came_of_age(db)
        await db.users.update_one({"id": "kid-1"}, {"$set": {"birthdate": _born(11)}})
        assert (await _call(db, PA, "rider-1", {"birthdate": _born(15), "reason": REASON})).status_code == 200
        assert (await db.users.find_one({"id": "kid-1"}))["minor_status"] == "under_13"
    run_db(check)


@pytest.mark.parametrize("recorded", [True, False])
@pytest.mark.parametrize("since_matches", [True, False])
def test_an_account_made_adult_some_other_way_is_left_alone_and_named(on, recorded, since_matches, audit_rows):
    """Only what the completion turned adult is put back. A completion before this change recorded nothing: there the
    account's adult_since must be that case's own date."""
    async def check(db):
        case = await _came_of_age(db)
        assert case[adulthood.MADE_ADULT_FIELD]["account_ids"] == ["kid-1"]
        if recorded:   # kid-1 was an adult before the completion ran
            await db[adulthood.COLLECTION].update_one({"id": case["id"]},
                                                      {"$set": {f"{adulthood.MADE_ADULT_FIELD}.account_ids": []}})
        else:
            await db[adulthood.COLLECTION].update_one({"id": case["id"]}, {"$unset": {adulthood.MADE_ADULT_FIELD: ""}})
        if not since_matches:
            await db.users.update_one({"id": "kid-1"}, {"$set": {"adult_since": "2026-01-02"}})
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(15), "reason": REASON})
        back = not recorded and since_matches
        assert (await db.users.find_one({"id": "kid-1"}))["minor_status"] == ("minor_13_to_17" if back else "adult")
        assert ("kid-1" in resp.json()["adulthood_undone"].get("accounts_left_adult", [])) is not back, resp.text
    run_db(check)


def test_only_the_contact_limits_that_completion_ended_come_back(on, audit_rows):
    """Point 2: not one withdrawn, one ended for another reason, or one a newer active limit on the same person
    already covers. The answer and the audit row hold a count, no names."""
    async def check(db):
        case = await _came_of_age(db)
        ended = case["outcome"]["ended_restriction_ids"]
        assert ended == ["lim-1"]
        limits = db.minor_contact_restrictions
        base = {"student_profile_id": "stu-1", "barn_id": "barn-1", "status": "ended_at_adulthood"}
        await limits.insert_many([
            {**base, "id": "lim-3", "scope": "adult", "adult_user_id": "t-3", "ended_reason": "something_else"},
            {**base, "id": "lim-4", "scope": "adult", "adult_user_id": "t-4", "ended_reason": "rider_reached_adulthood"},
            {**base, "id": "lim-5", "scope": "adult", "adult_user_id": "t-4", "status": "active"},
            {**base, "id": "lim-6", "scope": "adult", "adult_user_id": "t-6", "ended_reason": "rider_reached_adulthood"}])
        await db[adulthood.COLLECTION].update_one({"id": case["id"]}, {"$set": {
            "outcome.ended_restriction_ids": ["lim-1", "lim-3", "lim-4"]}})      # lim-6 wasn't this completion's
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(15), "reason": REASON})
        assert resp.json()["adulthood_undone"]["contact_limits_put_back"] == 1, resp.text
        now = {r["id"]: r["status"] for r in await limits.find({}).to_list(10)}
        assert now == {"lim-1": "active", "lim-2": "withdrawn", "lim-3": "ended_at_adulthood",
                       "lim-4": "ended_at_adulthood", "lim-5": "active", "lim-6": "ended_at_adulthood"}
        [outcome] = _outcomes(audit_rows)
        assert outcome["adulthood_undone"]["contact_limits_put_back"] == 1
        assert "t-9" not in resp.text and "t-9" not in str(outcome)
    run_db(check)


def test_only_a_linked_guardian_can_lift_a_limit_that_came_back(on, audit_rows):
    """Turning 18 ended no link (#1672), so the guardian is still linked and may lift it; staff, support and the rider
    may not."""
    from fastapi import HTTPException
    from core import minor_contact_restrictions as limits

    async def check(db):
        await _came_of_age(db)
        assert (await _call(db, PA, "rider-1", {"birthdate": _born(15), "reason": REASON})).status_code == 200
        for who in (MANAGER, PA, {"id": "kid-1", "role": "rider"}):
            with pytest.raises(HTTPException) as refused:
                await limits.withdraw_restriction(db, guardian_user=who, restriction_id="lim-1")
            assert refused.value.status_code == 403
        assert await limits.is_active_guardian_of(db, "par-1", "stu-1")   # the check withdraw_restriction makes
    run_db(check)


# --- a guardian who chose to continue, after the rider turns out to be a minor ---------------------------------------

def _guardian_app(db):
    from uuid import uuid4
    from fastapi import FastAPI
    from routes.student_guardians import build_router

    async def mail(*_a, **_k):
        return {"status": "sent", "id": "m-1"}
    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=lambda: MANAGER, mailer_send=mail,
                                    base_url_from_request=lambda _r: "http://test", new_id=lambda: uuid4().hex),
                       prefix="/api")
    return app


async def _ready_to_link(db):
    """The barn and its manager, who sends the invitation. Written before any link request runs: two requests at once
    must never write them together (G-054)."""
    if not await db.barns.find_one({"id": "barn-1"}):
        await db.barns.insert_one({"id": "barn-1", "status": "active"})
    await db.users.update_one({"id": "mgr-1"}, {"$set": {**MANAGER, "account_status": "active"}}, upsert=True)


async def _link_again(db):
    """The barn's two steps: an invitation (accepted here by the same person's account) and the link made from it."""
    await _ready_to_link(db)
    return await _link_request(db)


async def _link_request(db):
    """The invitation and the link, for a barn and manager already written (_ready_to_link)."""
    import httpx
    parent = await db.users.find_one({"id": "par-1"})
    email = parent.get("email") or "par1@example.com"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_guardian_app(db)), base_url="http://test") as client:
        invited = await client.post("/api/student-profiles/stu-1/guardian-invites",
                                    json={"email": email, "relationship": "parent"})
        assert invited.status_code == 200, invited.text
        await db.invites.update_one({"id": invited.json()["id"]},
                                    {"$set": {"status": "accepted", "accepted_user_id": "par-1"}})
        return await client.post("/api/student-profiles/stu-1/guardian-links",
                                 json={"invite_id": invited.json()["id"], "relationship": "parent"})


async def _continuing(db):
    await _came_of_age(db)
    await db.guardian_links.update_one({"id": "gl-1"}, {
        "$set": {"status": adulthood.LINK_CONTINUING, "authority_scopes": [],
                 "continuation": {"billing": True, "horse_care": False}},
        "$unset": {"revoked_reason": "", "revoked_at": ""}})


def test_a_continuing_guardian_can_be_invited_again_and_gets_a_full_link(on, audit_rows):
    """Point 7. The correction doesn't turn the link back on; the barn's invitation replaces it with a full one."""
    from core.minor_safety import GUARDIAN_AUTHORITY_SCOPES

    async def check(db):
        await _continuing(db)
        down = await _call(db, PA, "rider-1", {"birthdate": _born(15), "reason": REASON})
        assert down.json()["guardian_access"], down.text
        assert await _link_status(db) == adulthood.LINK_CONTINUING
        resp = await _link_again(db)
        assert resp.status_code == 200, resp.text
        new = resp.json()
        assert new["id"] != "gl-1" and new["status"] == "active", new
        assert sorted(new["authority_scopes"]) == sorted(GUARDIAN_AUTHORITY_SCOPES)
        old = await db.guardian_links.find_one({"id": "gl-1"})
        assert (old["status"], old["revoked_reason"]) == ("revoked", "replaced_by_new_guardian_link")
        again = await _link_again(db)   # a second link request still answers the one that stands
        assert again.json()["id"] == new["id"]
        assert await db.guardian_links.count_documents({"student_profile_id": "stu-1"}) == 2
    run_db(check)


def test_replacing_a_continuing_link_keeps_the_horse_and_is_audited_once(on, audit_rows):
    """Only this guardian's link to this profile; the person keeps the horse they cared for."""
    async def check(db):
        await _continuing(db)
        await db.horses.insert_one({"id": "h-1", "barn_id": "barn-1", "owner_id": "kid-1",
                                    "guardian_user_ids": ["par-1"], "guardian_user_id": "par-1"})
        kept = {"barn_id": "barn-1", "status": adulthood.LINK_CONTINUING}
        await db.guardian_links.insert_many([
            {**kept, "id": "gl-other-guardian", "student_profile_id": "stu-1", "guardian_user_id": "par-2"},
            {**kept, "id": "gl-other-child", "student_profile_id": "stu-2", "guardian_user_id": "par-1"}])
        assert (await _call(db, PA, "rider-1", {"birthdate": _born(15), "reason": REASON})).status_code == 200
        new = (await _link_again(db)).json()
        horse = await db.horses.find_one({"id": "h-1"})
        assert horse["guardian_user_ids"] == ["par-1"] and horse["guardian_user_id"] == "par-1"
        rows = await db.guardian_links.find({"id": {"$regex": "^gl-other"}}).to_list(5)
        assert {r["status"] for r in rows} == {adulthood.LINK_CONTINUING}
        [made] = [m for action, m in audit_rows if action == "student_guardian.link_created"]
        assert made["replaced_guardian_link_ids"] == ["gl-1"] and new["id"] != "gl-1"
    run_db(check)


async def _two_link_requests_at_once(db):
    import asyncio
    await _continuing(db)
    assert (await _call(db, PA, "rider-1", {"birthdate": _born(15), "reason": REASON})).status_code == 200
    await _ready_to_link(db)
    first, second = await asyncio.gather(_link_request(db), _link_request(db))
    assert 200 in (first.status_code, second.status_code), (first.text, second.text)
    links = await db.guardian_links.find({"student_profile_id": "stu-1", "guardian_user_id": "par-1"}).to_list(5)
    [active] = [r for r in links if r["status"] == "active"]
    assert len(links) == 2 and {r["id"] for r in links} == {"gl-1", active["id"]}
    for resp in (first, second):
        assert resp.status_code != 200 or resp.json()["id"] == active["id"], resp.text


def test_two_link_requests_at_once_leave_one_active_link(on, audit_rows):
    run_db(_two_link_requests_at_once)


def _upserts_that_can_insert_twice(monkeypatch):
    """Two `users` upserts of one id at once both insert, as they can where no unique index on `id` stops them: each
    looks, finds no row, and inserts. A test database has no such index, since run_db (test_care_editor_recovery.py)
    makes a fresh database for each test. An upsert that finds no row waits up to half a second for a second upsert of
    that id to have looked. If one did, each waits again after its insert, up to half a second, until the other has
    inserted, so neither caller reads `users` before both rows are there. Only a `$set`-only
    `update_one(..., upsert=True)` is diverted."""
    import asyncio
    from motor.motor_asyncio import AsyncIOMotorCollection
    real, looked, inserted = AsyncIOMotorCollection.update_one, [], []

    async def until_two(seen, key):
        for _ in range(50):
            if seen.count(key) > 1:
                return
            await asyncio.sleep(0.01)

    async def update_one(self, query, update, *args, upsert=False, **kwargs):
        if self.name != "users" or not upsert or set(update) != {"$set"} or await self.find_one(query):
            return await real(self, query, update, *args, upsert=upsert, **kwargs)
        looked.append(query["id"])
        await until_two(looked, query["id"])
        result = await self.insert_one({**query, **update["$set"]})
        inserted.append(query["id"])
        if looked.count(query["id"]) > 1:
            await until_two(inserted, query["id"])
        return result
    monkeypatch.setattr(AsyncIOMotorCollection, "update_one", update_one)


def test_two_link_requests_at_once_leave_one_active_link_where_upserts_can_insert_twice(on, audit_rows, monkeypatch):
    """G-054: when both requests also wrote the barn's manager, two upserts could both insert it, and the route reads
    the acting manager only when exactly one row has that id (core/student_contact_authority.py unique), so both
    answered 404. The manager is written once before the requests run, so even where upserts insert twice, the race
    above can only be between the two link requests."""
    _upserts_that_can_insert_twice(monkeypatch)
    run_db(_two_link_requests_at_once)


def test_a_link_in_any_other_state_still_stands(on, audit_rows):
    async def check(db):
        await _continuing(db)
        assert (await _call(db, PA, "rider-1", {"birthdate": _born(15), "reason": REASON})).status_code == 200
        await db.guardian_links.update_one({"id": "gl-1"}, {"$set": {"status": "suspended"}})
        assert (await _link_again(db)).json()["id"] == "gl-1"
        assert await _link_status(db) == "suspended"
    run_db(check)


def test_a_profile_waiting_on_a_move_to_adult_is_a_minor_for_a_new_link(on, audit_rows):
    async def check(db):
        await _continuing(db)
        assert (await _call(db, PA, "rider-1", {"birthdate": _born(15), "reason": REASON})).status_code == 200
        up = await _call(db, PA, "rider-1", {"birthdate": _born(30), **ADULT})
        assert up.json()["adulthood_step"] == "waiting", up.text
        new = (await _link_again(db)).json()
        assert new["id"] != "gl-1" and new["status"] == "active" and new["authority_scopes"], new
    run_db(check)


def test_the_audit_row_says_a_later_correction_ended_the_wait(audit_rows):
    async def check(db):
        await _waiting(db)
        assert (await _call(db, PA, "rider-1", {"birthdate": _born(14), "reason": REASON})).status_code == 200
        intents = [m for action, m in audit_rows if action == rider_ages.SUPPORT_AUDIT_ACTION + ".intent"]
        assert [bool(m.get("ends_an_earlier_waiting_move_to_adult")) for m in intents] == [False, True]
    run_db(check)


def test_a_continuing_link_of_an_adult_is_not_replaced(on, audit_rows):
    """Only a minor's: an adult rider's continuing guardian keeps exactly what was chosen."""
    async def check(db):
        await _continuing(db)
        resp = await _link_again(db)
        assert resp.status_code == 200 and resp.json()["id"] == "gl-1", resp.text
        assert await _link_status(db) == adulthood.LINK_CONTINUING
        assert await db.guardian_links.count_documents({"student_profile_id": "stu-1"}) == 1
    run_db(check)


def test_every_notice_goes_out_again_for_the_new_date(on, audit_rows):
    """Point 1: the 30, 15 and 3-day notices and the completion's, for the guardian and the rider, although each heard
    them for the old date."""
    stages = ["adulthood_notice_30", "adulthood_notice_15", "adulthood_notice_3"]

    async def check(db):
        old = await _came_of_age(db)
        await db.notifications.insert_many([{"id": f"n-{u}-{e}", "user_id": u, "event_id": old["id"], "event_type": e}
                                            for u in ("par-1", "kid-1") for e in stages])
        assert (await _call(db, PA, "rider-1", {"birthdate": _born(15), "reason": REASON})).status_code == 200
        await db.guardian_links.update_one({"id": "gl-1"}, {"$set": {"status": "active"},
                                                            "$unset": {"revoked_reason": "", "revoked_at": ""}})
        case = await adulthood.case_for(db, "stu-1")
        day = datetime.fromisoformat(case["adult_on"]).date()
        for left in (30, 15, 3, 0):
            await adulthood.sweep(db, today=day - timedelta(days=left))
        for user in ("par-1", "kid-1"):
            for event in stages:
                assert await db.notifications.count_documents({"user_id": user, "event_type": event}) == 2, (user, event)
        done = await db.notifications.find({"user_id": "kid-1", "event_type": "adulthood_completed"}).to_list(5)
        assert sorted(n["event_id"] for n in done) == sorted([old["id"], case["id"]])
        assert (await adulthood.case_for(db, "stu-1"))["status"] == adulthood.COMPLETED
        assert await _link_status(db) == "active"   # turning 18 ends no link (#1672)
    run_db(check)


def test_a_moved_cases_old_id_can_not_be_completed_or_answered_on(on, audit_rows):
    """Point 1. An answer given for the old date isn't one for the new: it is kept in the history only. (Nothing can
    be answered on any case now: no choice is needed at 18, #1672.)"""
    async def check(db):
        await _seed(db)
        soon = (_today() + timedelta(days=10)).isoformat()
        choice = {"gl-1": {"billing": True, "horse_care": False}}
        await db[adulthood.COLLECTION].insert_one(_case(adulthood.SCHEDULED, soon, continuations=choice))
        stale = await adulthood.case_for(db, "stu-1")
        assert (await _call(db, PA, "rider-1", {"birthdate": _born(14), "reason": REASON})).status_code == 200
        assert await adulthood.complete(db, "adt_1", today=_today() + timedelta(days=4000)) is None
        assert stale["id"] == "adt_1"
        case = await adulthood.case_for(db, "stu-1")
        assert case["id"] != "adt_1" and case["status"] == adulthood.SCHEDULED and case["continuations"] == {}
        assert case["history"][-1]["earlier"]["continuations"] == choice
    run_db(check)


def test_a_case_years_away_is_no_card_for_a_guardian_or_the_rider(on):
    far = _case(adulthood.SCHEDULED, (_today() + timedelta(days=31)).isoformat())
    near = _case(adulthood.SCHEDULED, (_today() + timedelta(days=30)).isoformat())
    for audience in ("guardian", "rider"):
        assert adulthood.view_for(far, audience=audience, link_id="gl-1") is None
        assert adulthood.view_for(near, audience=audience, link_id="gl-1")["adult_on"] == near["adult_on"]
    assert adulthood.view_for(far, audience="management")["adult_on"] == far["adult_on"]
    shown = adulthood.view_for({**far, adulthood.MADE_ADULT_FIELD: {"account_ids": ["kid-1"]}}, audience="management")
    assert adulthood.MADE_ADULT_FIELD not in shown


@pytest.mark.parametrize("years", [15, 30])
def test_a_correction_while_a_completion_runs_is_refused_and_writes_nothing(on, years, audit_rows):
    """2a."""
    async def check(db):
        await _seed(db)
        await db[adulthood.COLLECTION].insert_one(_case(
            adulthood.COMPLETING, _today().isoformat(), completing_at=datetime.now(timezone.utc).isoformat()))
        row, prof = await db.riders.find_one({"id": "rider-1"}), await _profile(db)
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(years, days=20), **ADULT})
        assert resp.status_code == 409 and "being completed right now" in resp.text, resp.text
        assert await db.riders.find_one({"id": "rider-1"}) == row and await _profile(db) == prof
        assert [m.get("outcome") for m in _outcomes(audit_rows)] != ["uncertain"]
    run_db(check)


def test_a_due_case_stops_on_a_readable_date_that_says_minor(on):
    """2c: however the case came to be due, the child stays a child and the case moves to their own date."""
    async def check(db):
        await _seed(db)
        await db[adulthood.COLLECTION].insert_one(_case(adulthood.SCHEDULED, _today().isoformat()))
        assert await adulthood.complete(db, "adt_1") is None
        assert (await _profile(db)).get("minor_status") != "adult" and await _link_status(db) == "active"
        case = await adulthood.case_for(db, "stu-1")
        assert case["status"] == adulthood.SCHEDULED and case["adult_on"] > _today().isoformat()
    run_db(check)


def test_a_due_case_still_completes_for_a_profile_with_no_date(on):
    """No record of theirs holds an age (a rider row that says minor holds it: round seven)."""
    async def check(db):
        await _seed(db)
        await db.student_profiles.update_one({"id": "stu-1"}, {"$unset": {"birthdate": ""}})
        await db.riders.update_one({"id": "rider-1"}, {"$unset": {"birthdate": "", "minor_status": ""}})
        await db[adulthood.COLLECTION].insert_one(_case(adulthood.SCHEDULED, _today().isoformat()))
        assert await adulthood.complete(db, "adt_1") is not None
        assert (await _profile(db))["minor_status"] == "adult" and await _link_status(db) == "active"
    run_db(check)


def test_down_and_up_again_comes_of_age_a_second_time(on, audit_rows):
    """F6: the case completed once. Corrected to 15, the guardian invited again, then corrected to 30: their access
    ends again and the login is an adult's."""
    async def check(db):
        await _came_of_age(db)
        await db.users.delete_one({"id": "kid-2"})
        assert (await _call(db, PA, "rider-1", {"birthdate": _born(15), "reason": REASON})).status_code == 200
        await db.guardian_links.update_one({"id": "gl-1"}, {"$set": {"status": "active"},
                                                            "$unset": {"revoked_reason": "", "revoked_at": ""}})
        held = await _call(db, PA, "rider-1", {"birthdate": _born(30), **ADULT})
        assert held.json()["adulthood_step"] == "waiting", held.text      # rider-2 and the login still say 13 to 17
        await db.riders.delete_one({"id": "rider-2"})
        await db.users.update_one({"id": "kid-1"}, {"$set": {"birthdate": _born(30), "minor_status": "adult"}})
        done = await _call(db, PA, "rider-1", {"birthdate": _born(30), **ADULT})
        assert done.json()["adulthood_step"] == "done", done.text
        assert await _link_status(db) == "active" and (await _profile(db))["birthdate"] == _born(30)
        assert (await adulthood.case_for(db, "stu-1"))["status"] == adulthood.COMPLETED
    run_db(check)


# --- a tie to someone else's profile ---------------------------------------------------------------------------------

@pytest.mark.parametrize("tie", ["another barn's", "ended", "two with one id"])
def test_a_broken_tie_refuses_the_move_to_adult_and_lets_the_row_be_made_a_minor(tie, audit_rows):
    """3a: refused with fixed words, nothing written; a correction to a minor fixes the row alone. The other child
    appears in neither answer nor audit row."""
    async def check(db):
        await _seed(db)
        if tie == "another barn's":
            await db.student_profiles.update_one({"id": "stu-1"}, {"$set": {"barn_id": "barn-2"}})
        elif tie == "ended":
            await db.student_profiles.update_one({"id": "stu-1"}, {"$set": {"status": "archived"}})
        else:
            await db.student_profiles.insert_one({"id": "stu-1", "barn_id": "barn-2", "birthdate": _born(9)})
        profiles = await db.student_profiles.find({}).to_list(5)
        row = await db.riders.find_one({"id": "rider-1"})
        up = await _call(db, PA, "rider-1", {"birthdate": _born(30), **ADULT})
        assert up.status_code == 409 and up.json()["detail"] == rider_ages.TIE_BROKEN, up.text
        assert await db.riders.find_one({"id": "rider-1"}) == row
        down = await _call(db, PA, "rider-1", {"birthdate": _born(14), "reason": REASON})
        assert down.status_code == 200 and down.json()["profile_corrected"] is False, down.text
        assert (await db.riders.find_one({"id": "rider-1"}))["birthdate"] == _born(14)
        assert await db.student_profiles.find({}).to_list(5) == profiles
        assert await _link_status(db) == "active"
        assert await db.notifications.count_documents({"user_id": "par-1"}) == 0
        assert "stu-1" not in down.text and "stu-1" not in str(audit_rows), audit_rows
        assert _outcomes(audit_rows)
    run_db(check)


# --- 1h: a login the profile doesn't name ----------------------------------------------------------------------------

async def _sees(db, uid):
    from core import guardian_managed_login as managed
    from core import terms_prompt
    user = await db.users.find_one({"id": uid}, {"_id": 0})
    locked = await managed.guardian_managed(db, user)
    await terms_prompt.load_linked_age(db, user, always=True)
    return {"locked": locked, "asked": terms_prompt.asked(user)}


HELD = {"locked": False, "asked": False}


@pytest.mark.parametrize("reached,years,before,during", [
    # Only the account carries the profile's id: the lock follows the profile. The Terms never read that field, so this
    # login was asked before the correction too. Nothing changes while it waits.
    ("the account's student_profile_id", 10, {"locked": True, "asked": True}, {"locked": True, "asked": True}),
    ("the account's student_profile_id", 15, {"locked": False, "asked": True}, {"locked": False, "asked": True}),
    # Reached only through the rider row, which says adult at once: the Terms and the under-13 lock read that row and
    # not the profile behind it, so this login is treated as an adult's early. No code here writes an account's id to a
    # rider row, so only an older record can be in this state.
    ("the row's user_id", 10, {"locked": True, "asked": False}, {"locked": False, "asked": True}),
    ("the row's user_id", 15, HELD, {"locked": False, "asked": True}),
    ("the row's linked_user_id", 10, HELD, {"locked": False, "asked": True}),
    ("the row's linked_user_id", 15, HELD, {"locked": False, "asked": True}),
])
def test_what_a_login_the_profile_does_not_name_sees_while_the_change_waits(monkeypatch, reached, years, before, during,
                                                                           audit_rows):
    monkeypatch.setenv("IDENTITY_FEATURES", "under_13_guardian_profiles")

    async def check(db):
        await _seed(db, years=years)
        login = {"id": "kid-9", "role": "rider", "barn_id": "barn-1", "full_name": "Sam Rider", "account_status": "active"}
        field = {"the row's user_id": "user_id", "the row's linked_user_id": "linked_user_id"}.get(reached)
        if field:
            await db.riders.update_one({"id": "rider-1"}, {"$set": {field: "kid-9"}})
        else:
            login["student_profile_id"] = "stu-1"
        await db.users.insert_one(login)
        await db.riders.insert_one({"id": "rider-2", "barn_id": "barn-1", "full_name": "Sam Rider", "birthdate": _born(years),
                                    "student_profile_id": "stu-1"})
        assert await _sees(db, "kid-9") == before
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(30), **ADULT})
        assert resp.json()["adulthood_step"] == "waiting", resp.text
        assert await _sees(db, "kid-9") == during
        assert await _link_status(db) == "active"
    run_db(check)
