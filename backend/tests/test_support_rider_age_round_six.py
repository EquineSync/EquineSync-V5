"""Support's rider age correction (#1512), the sixth review round: what must stay true for the child and their guardians
whatever else the app holds about them. Each test was written before its fix and says what a person would see, not how
the code does it. Real MongoDB, in process; dates are relative to today (UTC), never in test ids.
"""
from __future__ import annotations

import pytest

from core import barn_age_corrections as rider_ages
from test_birthdate_corrections import NOTE, PA, REASON, _link
from test_care_editor_recovery import run_db
from test_support_rider_age_corrections import (_born, _call, _seed, _today, _waiting,
                                                audit_rows)  # noqa: F401 - audit_rows is an autouse fixture

ADULT = {"reason": REASON, "evidence_note": NOTE}


def _case(status, adult_on, **extra):
    return {"id": "adt_1", "student_profile_id": "stu-1", "barn_id": "barn-1", "status": status, "adult_on": adult_on,
            "majority_age": 18, "threshold_version": "v1", "notices": {}, "continuations": {},
            "created_at": "2026-11-01T00:00:00+00:00", "history": [], **extra}


# --- F1: a correction down to a minor, with an adulthood case open ---------------------------------------------------

def test_a_child_corrected_down_is_not_made_an_adult_on_the_old_date(monkeypatch):
    """A wrong year had the child turning 18 now, so a case is scheduled. Support corrects them to 15. The sweep on the
    old date leaves them a minor and their guardian's access as it was."""
    from core import adulthood
    monkeypatch.setenv("IDENTITY_FEATURES", "adulthood_transition")

    async def check(db):
        await _seed(db, years=17)
        await db[adulthood.COLLECTION].insert_one(_case(adulthood.SCHEDULED, _today().isoformat()))
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(15), "reason": REASON})
        assert resp.status_code == 200, resp.text
        await adulthood.sweep(db)
        prof = await db.student_profiles.find_one({"id": "stu-1"}, {"_id": 0})
        assert prof["minor_status"] == "minor_13_to_17", prof
        assert (await db.guardian_links.find_one({"id": "gl-1"}))["status"] == "active"
    run_db(check)


# --- F2: a rider row tied to a profile that isn't this barn's, or has ended ------------------------------------------

@pytest.mark.parametrize("tie", ["another barn's", "ended"])
def test_a_profile_this_row_has_no_claim_on_is_left_alone(tie):
    """The row's tie names another barn's child, or a profile that has ended: their date, their guardian's link and
    their guardian's notices don't change because of this barn's rider."""
    change = {"barn_id": "barn-2"} if tie == "another barn's" else {"status": "archived"}

    async def check(db):
        await _seed(db)
        await db.student_profiles.update_one({"id": "stu-1"}, {"$set": change})
        await _call(db, PA, "rider-1", {"birthdate": _born(30), **ADULT})
        prof = await db.student_profiles.find_one({"id": "stu-1"}, {"_id": 0})
        assert prof["birthdate"] == _born(15), prof
        assert (await db.guardian_links.find_one({"id": "gl-1"}))["status"] == "active"
        assert await db.notifications.count_documents({"user_id": "par-1"}) == 0
    run_db(check)


# --- F3: a guardian withheld by a protected report, when a wait ends -------------------------------------------------

def test_a_guardian_under_a_protected_report_is_not_told_the_wait_ended(monkeypatch):
    """The correction left this guardian out of its notice. The sweep that ends the wait leaves them out too."""
    from core import adulthood

    async def check(db):
        await _waiting(db)
        await db.notifications.delete_many({})
        await db.safeguarding_reports.insert_one({"id": "rep-1", "student_profile_id": "stu-1", "barn_id": "barn-1",
                                                  "about_user_id": "par-1", "guardian_notice_exception": True,
                                                  "status": "open"})
        await db.users.update_one({"id": "kid-1"}, {"$set": {"birthdate": _born(30), "minor_status": "adult"}})
        monkeypatch.setenv("IDENTITY_FEATURES", "adulthood_transition")
        await adulthood.sweep(db)
        assert (await db.student_profiles.find_one({"id": "stu-1"}))["minor_status"] == "adult"   # the wait did end
        assert await db.notifications.count_documents({"user_id": "par-1"}) == 0
    run_db(check)


# --- F4: a second rider row for the same person ----------------------------------------------------------------------

@pytest.mark.parametrize("by", ["profile", "account"])
def test_another_rider_row_that_still_says_minor_keeps_the_guardian(by):
    """Two rows for one person, by the same profile or the same account. Correcting one to 30 ends nobody's access
    while the other still says 15."""
    async def check(db):
        await _seed(db)
        second = {"id": "rider-2", "barn_id": "barn-1", "full_name": "Sam Rider", "birthdate": _born(15),
                  "minor_status": "minor_13_to_17", "created_at": "2026-09-02T00:00:00+00:00"}
        if by == "profile":
            second["student_profile_id"] = "stu-1"
        else:
            await db.users.insert_one({"id": "kid-1", "role": "rider", "barn_id": "barn-1", "full_name": "Sam Rider",
                                       "account_status": "active"})
            await db.riders.update_one({"id": "rider-1"}, {"$set": {"user_id": "kid-1"}})
            second["user_id"] = "kid-1"
        await db.riders.insert_one(second)
        resp = await _call(db, PA, "rider-1", {"birthdate": _born(30), **ADULT})
        assert resp.status_code == 200, resp.text
        assert (await db.guardian_links.find_one({"id": "gl-1"}))["status"] == "active"
    run_db(check)


# --- A and Q4: what the rider's own login sees while the change waits ------------------------------------------------

async def _waiting_on_the_account(db, *, years, before=None):
    """stu-1, the profile behind login kid-1 (no age of its own), corrected to 30 while the account the row names still
    says 15: the step waits. ``before`` must already be true of kid-1's login ahead of the correction."""
    await _seed(db, years=years)
    await db.users.insert_many([
        {"id": "kid-1", "role": "rider", "barn_id": "barn-1", "full_name": "Sam Rider", "account_status": "active"},
        {"id": "old-1", "role": "rider", "barn_id": "barn-1", "full_name": "Sam Rider", "account_status": "active",
         "birthdate": _born(15), "minor_status": "minor_13_to_17"}])
    band = rider_ages.minor_status_from_birthdate(_born(years))
    await db.student_profiles.update_one({"id": "stu-1"}, {"$set": {"linked_user_id": "kid-1", "minor_status": band}})
    await db.riders.update_one({"id": "rider-1"}, {"$set": {"user_id": "old-1"}})
    if before:
        assert await before(db, await db.users.find_one({"id": "kid-1"}, {"_id": 0})) is True
    resp = await _call(db, PA, "rider-1", {"birthdate": _born(30), **ADULT})
    assert resp.status_code == 200 and resp.json()["adulthood"] == [], resp.text
    assert (await db.guardian_links.find_one({"id": "gl-1"}))["status"] == "active"
    return await db.users.find_one({"id": "kid-1"}, {"_id": 0})


def test_an_under_13s_login_stays_locked_while_the_change_waits(monkeypatch):
    from core import guardian_managed_login as managed

    async def check(db):
        monkeypatch.setenv("IDENTITY_FEATURES", "under_13_guardian_profiles")
        user = await _waiting_on_the_account(db, years=10, before=managed.guardian_managed)
        assert await managed.guardian_managed(db, user) is True
    run_db(check)


def test_a_teens_login_is_not_asked_to_agree_to_the_terms_while_the_change_waits(monkeypatch):
    from core import terms_prompt

    async def check(db):
        user = await _waiting_on_the_account(db, years=15)
        await terms_prompt.load_linked_age(db, user, always=True)
        assert terms_prompt.asked(user) is False
    run_db(check)
