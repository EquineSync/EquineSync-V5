"""Founder answer 23 (14 Nov 2026: "23 correct. Barn owner/ managers and Trainers may fix typos for profiles within
their barns or programs") and 23-1 (15 Nov 2026: "Support only"), lead's rulings 15 Nov: correcting a rider's age
(core/barn_age_corrections) needs a reason, is audited with the old and new age before the change, is limited for a
trainer to riders in their programs, and tells a minor's guardians; moving a minor to a looser band, or leaving their
next birthday boundary a year away or less, is refused for every barn role. Recording a missing age needs no reason.

The real app over a real MongoDB; sent as the screen and the API send it (PUT /api/riders/{id}/age). Every date is
relative to today, so no test ages out (a fixed date plus a rolling window is a time bomb)."""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

import pytest

from core import barn_age_corrections as corrections
from core import trainer_clients
from test_c103_minor_owner_writes import BARN, _headers, _person, _seed

MANAGER = _headers("manager", "barn_manager")
REASON = "Typed the wrong year at intake"
def _today():
    """Today as the server reckons it (UTC), read at each use: a local date fixed at import fails the exact-day cases
    across a UTC midnight and on machines behind UTC (lead's review)."""
    return datetime.now(timezone.utc).date()


def _born(years: int, days: int = 0) -> str:
    """A birthdate that makes the person ``years`` old today, ``days`` further back."""
    return (corrections._plus_years(_today(), -years) - timedelta(days=days)).isoformat()


def _world(db, client):
    _seed(db, client)   # C103: student profile stu_minor with guardian "guardian" linked and standing
    db.student_profiles.update_one({"id": "stu_minor"}, {"$set": {"birthdate": _born(15)}})
    db.users.insert_many([_person("trainer_a", "trainer", minor_status="adult"),
                          _person("trainer_b", "trainer", minor_status="adult")])
    db.riders.insert_many([
        {"id": "rider-minor", "barn_id": BARN, "full_name": "Minor Rider", "student_profile_id": "stu_minor",
         "birthdate": _born(15), "minor_status": "minor_13_to_17", "trainer_id": "trainer_a",
         "created_at": "2026-09-01T00:00:00+00:00"},
        {"id": "rider-adult", "barn_id": BARN, "full_name": "Adult Rider", "age": 40, "minor_status": "adult",
         "account_user_id": "adult", "created_at": "2026-09-01T00:00:00+00:00"},
        {"id": "rider-noage", "barn_id": BARN, "full_name": "No Age Rider", "created_at": "2026-09-01T00:00:00+00:00"},
        {"id": "rider-child", "barn_id": BARN, "full_name": "Child Rider", "birthdate": _born(8),
         "minor_status": "under_13", "trainer_id": "trainer_a", "created_at": "2026-09-01T00:00:00+00:00"},
    ])


def _put(client, rider_id, headers=MANAGER, **body):
    return client.put(f"/api/riders/{rider_id}/age", headers=headers, json=body)


def _audit(db, rider_id, action=corrections.AUDIT_ACTION):
    return list(db.audit_log.find({"resource_id": rider_id, "action": {"$regex": "^" + action.replace(".", r"\.")}},
                                  {"_id": 0}))


def _intent(db, rider_id):
    return next(r for r in _audit(db, rider_id) if r["metadata"].get("phase") == "intent")["metadata"]


@pytest.fixture(autouse=True)
def _notices_settle():
    """Every notice task this test started finishes before the next test's database (lead's review)."""
    yield
    for _ in range(100):
        if not corrections._tasks:
            break
        time.sleep(0.05)
    assert not corrections._tasks, "a guardian notice task outlived its test"


def _told(db, user_id, *, expect=0):
    """The notices written for this guardian. They are written in a held task the response does not wait for, so wait
    for the expected number (at most 3 s); expecting none, wait the full time a notice would take, so a late one is
    seen."""
    rows = []
    for _ in range(30):
        rows = list(db.notifications.find({"user_id": user_id, "event_type": corrections.AUDIT_ACTION}, {"_id": 0}))
        if expect and len(rows) >= expect:
            return rows
        time.sleep(0.1)
    return rows


def _nothing_told_now(db):
    """A refused request starts no notice task, so nothing can arrive later: check at once (lead's review)."""
    return not corrections._tasks and db.notifications.count_documents({"event_type": corrections.AUDIT_ACTION}) == 0


def _as(who):
    return _headers(who, "barn_manager" if who == "manager" else "trainer")


# --- reason, audit, trainer scope ----------------------------------------------------------------------------------

def test_a_correction_needs_a_reason_and_is_audited_with_the_old_and_new_age_before_it_changes(client, isolated_app_database):
    db = isolated_app_database
    _world(db, client)
    refused = _put(client, "rider-adult", age=41)
    assert (refused.status_code, refused.json()["detail"]) == (422, corrections.REASON_MISSING)
    assert db.riders.find_one({"id": "rider-adult"})["age"] == 40
    done = _put(client, "rider-adult", age=41, reason=REASON)
    assert done.status_code == 200, done.text
    assert db.riders.find_one({"id": "rider-adult"})["age"] == 41
    rows = {r["metadata"]["phase"]: r for r in _audit(db, "rider-adult") if r["metadata"].get("phase")}
    assert set(rows) == {"intent", "outcome"} and rows["outcome"]["outcome"] == "success"
    meta = rows["intent"]["metadata"]
    assert (meta["old_age"], meta["new_age"], meta["old_minor_status"], meta["new_minor_status"], meta["reason"]) == (
        40, 41, "adult", "adult", REASON)
    assert rows["intent"]["actor_user_id"] == "manager"


def test_recording_a_missing_age_needs_no_reason_and_any_trainer_may_record_it(client, isolated_app_database):
    """Unchanged: the missing-ages prompt and the Riders page send only the age or date for a row with none."""
    db = isolated_app_database
    _world(db, client)
    saved = _put(client, "rider-noage", headers=_headers("trainer_b", "trainer"), birthdate="1990-01-01")
    assert saved.status_code == 200, saved.text
    assert db.riders.find_one({"id": "rider-noage"})["minor_status"] == "adult"
    assert _audit(db, "rider-noage") == []
    assert db.audit_log.find_one({"action": "rider.age_recorded", "resource_id": "rider-noage"})


def test_a_trainer_corrects_only_riders_in_their_programs(client, isolated_app_database):
    db = isolated_app_database
    _world(db, client)
    outsider = _put(client, "rider-adult", headers=_headers("trainer_b", "trainer"), age=41, reason=REASON)
    assert (outsider.status_code, outsider.json()["detail"]) == (403, corrections.TRAINER_REFUSED)
    assert db.riders.find_one({"id": "rider-adult"})["age"] == 40 and _audit(db, "rider-adult") == []
    # Their current trainer: allowed (a date within the band, its boundary years away).
    assert _put(client, "rider-minor", headers=_headers("trainer_a", "trainer"), birthdate=_born(15, days=30),
                reason=REASON).status_code == 200
    # An active trainer-client link with the rider's account: allowed.
    db[trainer_clients.LINKS].insert_one({"id": "tcl-1", "barn_id": BARN, "trainer_user_id": "trainer_b",
                                          "client_user_id": "adult", "state": trainer_clients.ACTIVE, "live": True})
    assert _put(client, "rider-adult", headers=_headers("trainer_b", "trainer"), age=41, reason=REASON).status_code == 200
    # An ended link does not count.
    db[trainer_clients.LINKS].update_one({"id": "tcl-1"}, {"$set": {"state": trainer_clients.ENDED, "live": False}})
    assert _put(client, "rider-adult", headers=_headers("trainer_b", "trainer"), age=42, reason=REASON).status_code == 403


# --- guardians told -------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("years, band", [(14, "13 to 17"), (10, "under 13")])
def test_a_minors_guardian_is_told_with_the_barn_no_link_and_never_the_old_date(client, isolated_app_database, years,
                                                                               band):
    """Within the band, and toward more protection (13-17 to under 13): the barn corrects, the guardian is told."""
    db = isolated_app_database
    _world(db, client)
    old_birthdate = db.riders.find_one({"id": "rider-minor"})["birthdate"]
    new_birthdate = _born(years)
    done = _put(client, "rider-minor", birthdate=new_birthdate, reason=REASON)
    assert done.status_code == 200, done.text
    intent = _intent(db, "rider-minor")
    assert (intent["old_birthdate"], intent["new_birthdate"]) == (old_birthdate, new_birthdate)   # both dates kept
    [notice] = _told(db, "guardian", expect=1)
    assert notice["title"] == "Minor Rider's age was corrected"
    assert notice["summary"] == f"C103 corrected the age on Minor Rider's rider record. Minor Rider is now recorded as {band}."
    assert (notice["barn_id"], notice["barn_name"]) == (BARN, "C103")
    assert old_birthdate not in notice["summary"] and notice["task_id"] is None
    assert not any(key in notice for key in ("url", "link", "href"))


def test_an_adult_riders_correction_tells_no_guardian_even_when_one_is_linked(client, isolated_app_database):
    """An adult before and after: nobody is told, though the rider's profile has a guardian ("always tell" must fail)."""
    db = isolated_app_database
    _world(db, client)
    db.riders.insert_one({"id": "rider-adult-g", "barn_id": BARN, "full_name": "Grown Rider", "age": 30,
                          "minor_status": "adult", "student_profile_id": "stu_minor",
                          "created_at": "2026-09-01T00:00:00+00:00"})
    assert _put(client, "rider-adult-g", age=31, reason=REASON).status_code == 200
    assert _told(db, "guardian") == []
    assert _audit(db, "rider-adult-g", corrections.AUDIT_ACTION + ".notice") == []


def test_a_minor_with_no_guardian_is_recorded_as_such(client, isolated_app_database):
    """No guardian to tell: a warning and a counts-only audit row, so support can see nobody was told."""
    db = isolated_app_database
    _world(db, client)
    db.riders.insert_one({"id": "rider-alone", "barn_id": BARN, "full_name": "Alone Rider", "birthdate": _born(15),
                          "minor_status": "minor_13_to_17", "created_at": "2026-09-01T00:00:00+00:00"})
    assert _put(client, "rider-alone", birthdate=_born(14), reason=REASON).status_code == 200
    rows = []
    for _ in range(30):
        rows = _audit(db, "rider-alone", corrections.AUDIT_ACTION + ".notice")
        if rows:
            break
        time.sleep(0.1)
    [row] = rows
    assert row["metadata"]["guardians"] == 0 and row["metadata"]["told"] == 0
    assert set(row["metadata"]) <= {"guardians", "told", "client_origin"}   # counts only, no names


def test_a_guardian_withheld_for_the_riders_own_profile_is_not_told_through_another_linked_one(
        client, isolated_app_database, monkeypatch):
    """CodeRabbit on #1504: guardians are gathered from every profile linked to the rider's accounts; one withheld for
    any of them (an open protected report, HLF-115) is told through none."""
    db = isolated_app_database
    _world(db, client)
    db.riders.update_one({"id": "rider-minor"}, {"$set": {"user_id": "minor_rider"}})
    db.student_profiles.insert_one({"id": "stu_other", "barn_id": BARN, "full_name": "Other", "birthdate": _born(15),
                                    "minor_status": "minor_13_17", "user_id": "minor_rider", "status": "lesson_ready",
                                    "created_at": "2026-09-01T00:00:00+00:00"})
    linked = client.post("/api/student-profiles/stu_other/guardian-links", headers=MANAGER,
                         json={"guardian_user_id": "guardian", "relationship": "parent", "is_primary": True})
    assert linked.status_code in (200, 201), linked.text
    from core import safeguarding

    async def withheld(db_, profile_id):
        return {"guardian"} if profile_id == "stu_minor" else set()
    monkeypatch.setattr(safeguarding, "guardian_notice_exceptions", withheld)
    assert _put(client, "rider-minor", birthdate=_born(14), reason=REASON).status_code == 200
    assert _told(db, "guardian") == []


# --- 23-1: support only ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("who", ["manager", "trainer_a"])
# (years, days), never a computed date: a date in the parametrize ids changes at 00:00 UTC, so a CI run whose collect
# and run straddle midnight fails the gate's named inventory.
@pytest.mark.parametrize("rider_id, years, days", [
    ("rider-minor", 30, 0),                      # 13-17 to 18 or over
    ("rider-child", 30, 0),                      # under 13 to 18 or over
    ("rider-child", 14, 0),                      # under 13 to 13-17
    ("rider-minor", 17, 364),                    # still 17 today, 18 tomorrow: the two-step
    ("rider-minor", 17, 30),                     # 18 within the year
    ("rider-minor", 17, 0),                      # 18 exactly a year from today: within the year
    ("rider-child", 12, 200),                    # under 13, 13 within the year
])
def test_a_looser_band_or_a_boundary_within_a_year_is_support_only(client, isolated_app_database, who, rider_id,
                                                                    years, days):
    """Founder 23-1 with the lead's next-boundary rule: refused for every barn role, in words true today; nothing
    changes, nothing is audited as a correction, nobody is told."""
    db = isolated_app_database
    _world(db, client)
    before = db.riders.find_one({"id": rider_id}, {"_id": 0})
    r = _put(client, rider_id, headers=_as(who), birthdate=_born(years, days), reason=REASON)
    assert (r.status_code, r.json()["detail"]) == (403, corrections.SUPPORT_ONLY)
    assert corrections.SUPPORT_ONLY == "The barn can't make this change. Email support@equine-sync.com."
    assert db.riders.find_one({"id": rider_id}, {"_id": 0}) == before
    assert _audit(db, rider_id) == [] and _nothing_told_now(db)


def test_the_boundary_a_day_past_a_year_and_a_move_inside_under_13_stay_with_the_barn(client, isolated_app_database):
    """The other side of the line: 18 a year and a day away is the barn's (catches <= written as <), and so is a move
    inside under 13 that keeps the 13th birthday years away (8 to 10)."""
    db = isolated_app_database
    _world(db, client)
    day_after = (corrections._plus_years(_today(), -17) + timedelta(days=1)).isoformat()
    assert _put(client, "rider-minor", birthdate=day_after, reason=REASON).status_code == 200
    assert _put(client, "rider-child", birthdate=_born(10), reason=REASON).status_code == 200
    assert db.riders.find_one({"id": "rider-child"})["minor_status"] == "under_13"


@pytest.mark.parametrize("new_age, allowed", [(16, True), (15, True), (17, False)])
def test_an_age_alone_for_a_minor_is_refused_when_the_next_boundary_could_be_within_the_year(
        client, isolated_app_database, new_age, allowed):
    db = isolated_app_database
    _world(db, client)
    db.riders.insert_one({"id": "rider-agey", "barn_id": BARN, "full_name": "Agey", "age": 15,
                          "created_at": "2026-09-01T00:00:00+00:00"})
    r = _put(client, "rider-agey", age=new_age, reason=REASON)
    assert (r.status_code == 200) is allowed, r.text


@pytest.mark.parametrize("who", ["manager", "trainer_a"])
def test_every_other_correction_stays_with_the_barn(client, isolated_app_database, who):
    """Toward more protection, clear of the boundary, is the barn's: 13-17 to under 13 (their own trainer included), and
    an adult to 13-17."""
    db = isolated_app_database
    _world(db, client)
    assert _put(client, "rider-minor", headers=_as(who), birthdate=_born(10), reason=REASON).status_code == 200
    assert db.riders.find_one({"id": "rider-minor"})["minor_status"] == "under_13"
    if who == "manager":   # the adult rider is not trainer_a's
        assert _put(client, "rider-adult", age=16, reason=REASON).status_code == 200
        assert db.riders.find_one({"id": "rider-adult"})["minor_status"] == "minor_13_to_17"


def test_toward_more_protection_is_the_barns_even_with_a_boundary_within_the_year(client, isolated_app_database):
    """Lead's review (2a): 15 corrected to 12 and a half is more protection, so the 13th birthday in six months doesn't
    make it support's."""
    db = isolated_app_database
    _world(db, client)
    r = _put(client, "rider-minor", birthdate=_born(12, days=182), reason=REASON)
    assert r.status_code == 200, r.text
    assert db.riders.find_one({"id": "rider-minor"})["minor_status"] == "under_13"
    # With no old date (a stored band only), the boundary check would refuse it: toward protection skips it.
    db.riders.insert_one({"id": "rider-banded", "barn_id": BARN, "full_name": "Banded", "minor_status": "minor_13_to_17",
                          "created_at": "2026-09-01T00:00:00+00:00"})
    banded = _put(client, "rider-banded", birthdate=_born(12, days=182), reason=REASON)
    assert banded.status_code == 200, banded.text


def test_a_minor_near_the_line_corrected_younger_stays_the_barns_and_older_does_not(client, isolated_app_database):
    """Lead's review (2b): a date is refused only when its boundary is within a year AND earlier than the old date's. A
    17 and a half year old corrected younger keeps the barn's say; corrected older, closer to 18, is support's. With no
    old date (only a stored band), any boundary within the year is refused, as before."""
    db = isolated_app_database
    _world(db, client)
    db.riders.insert_many([
        {"id": "rider-near", "barn_id": BARN, "full_name": "Near", "birthdate": _born(17, days=182),
         "minor_status": "minor_13_to_17", "created_at": "2026-09-01T00:00:00+00:00"},
        {"id": "rider-banded", "barn_id": BARN, "full_name": "Banded", "minor_status": "minor_13_to_17",
         "created_at": "2026-09-01T00:00:00+00:00"}])
    older = _put(client, "rider-near", birthdate=_born(17, days=300), reason=REASON)
    assert (older.status_code, older.json()["detail"]) == (403, corrections.SUPPORT_ONLY)
    younger = _put(client, "rider-near", birthdate=_born(17, days=90), reason=REASON)
    assert younger.status_code == 200, younger.text
    same = _put(client, "rider-near", birthdate=_born(17, days=90), reason="Confirmed against the passport")
    assert same.status_code == 200, same.text   # the same boundary is not earlier
    no_old_date = _put(client, "rider-banded", birthdate=_born(17, days=90), reason=REASON)
    assert (no_old_date.status_code, no_old_date.json()["detail"]) == (403, corrections.SUPPORT_ONLY)


def test_the_barns_first_recording_near_the_line_is_still_support_only(client, isolated_app_database):
    """The lead's ruling on #1512 (5): support's first-recording exception is support's alone. On the barn's route a
    first date for a row whose linked profile holds only a band (no date) is refused when its boundary is within the
    year, as the docstring says."""
    db = isolated_app_database
    _world(db, client)
    db.student_profiles.update_one({"id": "stu_minor"}, {"$set": {"minor_status": "minor_13_to_17"},
                                                         "$unset": {"birthdate": ""}})
    db.riders.insert_one({"id": "rider-first", "barn_id": BARN, "full_name": "First", "student_profile_id": "stu_minor",
                          "created_at": "2026-09-01T00:00:00+00:00"})
    r = _put(client, "rider-first", birthdate=_born(17, days=300), reason=REASON)
    assert (r.status_code, r.json()["detail"]) == (403, corrections.SUPPORT_ONLY)
    assert "birthdate" not in db.riders.find_one({"id": "rider-first"})


@pytest.mark.parametrize("years, band", [(17, "minor_13_to_17"), (12, "under_13")])
def test_a_first_recording_of_a_profile_known_minors_true_age_is_the_barns(client, isolated_app_database, years, band):
    """Lead's review (2c): Save age for a row with no age, whose profile says 17 (or 12), may record that true age; an
    age alone is refused only on a correction."""
    db = isolated_app_database
    _world(db, client)
    db.student_profiles.update_one({"id": "stu_minor"}, {"$set": {"birthdate": _born(years, days=100),
                                                                  "minor_status": band}})
    db.riders.insert_one({"id": "rider-new", "barn_id": BARN, "full_name": "New", "student_profile_id": "stu_minor",
                          "created_at": "2026-09-01T00:00:00+00:00"})
    r = _put(client, "rider-new", headers=_as("trainer_b"), age=years)
    assert r.status_code == 200, r.text
    assert db.riders.find_one({"id": "rider-new"})["minor_status"] == band


@pytest.mark.parametrize("row", [
    {"user_id": "minor_rider"},                              # a minor account, no profile (missing_ages' KIND_RIDER)
    {"user_id": "no_age", "linked_profile": True},           # an account with no age whose linked profile is a minor
    {"user_id": "adult", "linked_profile": True},            # an account stored adult whose linked profile is 16: strictest
    {"user_id": "minor_rider", "birthdate": "not-a-date"},   # an age that can't be read: today's band unknown
])
def test_a_row_without_a_readable_age_takes_the_strictest_linked_record(client, isolated_app_database, row):
    """Lead's review (1): a legacy row naming a minor's account (user_id, no student_profile_id) can't be saved as 30
    by any trainer; its band is the strictest of the profiles linked to its accounts and those accounts' own age."""
    db = isolated_app_database
    _world(db, client)
    if row.get("linked_profile"):
        db.student_profiles.insert_one({"id": "stu_noage", "barn_id": BARN, "full_name": "Linked", "user_id": row["user_id"],
                                        "birthdate": _born(16), "status": "lesson_ready",
                                        "created_at": "2026-09-01T00:00:00+00:00"})
    doc = {"id": "rider-legacy-acct", "barn_id": BARN, "full_name": "Legacy Account", "user_id": row["user_id"],
           "created_at": "2026-09-01T00:00:00+00:00", **({"birthdate": row["birthdate"]} if "birthdate" in row else {})}
    db.riders.insert_one(doc)
    body = {"age": 30, **({"reason": REASON} if "birthdate" in row else {})}
    r = _put(client, "rider-legacy-acct", headers=_as("trainer_b") if "birthdate" not in row else MANAGER, **body)
    assert (r.status_code, r.json()["detail"]) == (403, corrections.SUPPORT_ONLY)
    assert db.riders.find_one({"id": "rider-legacy-acct"}).get("age") is None


def test_the_youngest_linked_date_sets_the_old_boundary(client, isolated_app_database):
    """Two linked records in one band: the youngest date (the latest boundary) is the old one, so the rule errs toward
    protection. Account 17y300d and profile 15: a first recording of 17y200d brings 18 closer than 15 did: refused."""
    db = isolated_app_database
    _world(db, client)
    db.users.update_one({"id": "minor_rider"}, {"$set": {"birthdate": _born(17, days=300)}})
    db.student_profiles.insert_one({"id": "stu_young", "barn_id": BARN, "full_name": "Young", "user_id": "minor_rider",
                                    "birthdate": _born(15), "status": "lesson_ready",
                                    "created_at": "2026-09-01T00:00:00+00:00"})
    db.riders.insert_one({"id": "rider-two", "barn_id": BARN, "full_name": "Two Records", "user_id": "minor_rider",
                          "created_at": "2026-09-01T00:00:00+00:00"})
    r = _put(client, "rider-two", birthdate=_born(17, days=200))
    assert (r.status_code, r.json()["detail"]) == (403, corrections.SUPPORT_ONLY)


@pytest.mark.parametrize("stored, stored_years, new_years, new_days", [
    ("under_13", 13, 12, 364),          # stored under 13, its date 13y30d ago: recording 12y364d (13 tomorrow)
    ("minor_13_to_17", 18, 17, 364),    # stored 13-17, its date says adult: recording 17y364d (18 tomorrow)
])
def test_a_linked_date_that_does_not_give_the_stored_band_sets_no_old_boundary(client, isolated_app_database, stored,
                                                                               stored_years, new_years, new_days):
    """Lead's review (blocker): a profile stored stricter than its own date has a boundary already past. That date is
    not the old one, so with no old date a boundary within the year is refused: no trainer can record a minor a day
    from the line, to be read as the looser band tomorrow."""
    db = isolated_app_database
    _world(db, client)
    db.student_profiles.update_one({"id": "stu_minor"}, {"$set": {"minor_status": stored,
                                                                  "birthdate": _born(stored_years, days=30)},
                                                         "$unset": {"minor_status_basis": ""}})
    db.riders.insert_one({"id": "rider-new", "barn_id": BARN, "full_name": "New", "student_profile_id": "stu_minor",
                          "created_at": "2026-09-01T00:00:00+00:00"})
    r = _put(client, "rider-new", headers=_as("trainer_b"), birthdate=_born(new_years, days=new_days))
    assert (r.status_code, r.json()["detail"]) == (403, corrections.SUPPORT_ONLY)
    assert db.riders.find_one({"id": "rider-new"}).get("birthdate") is None


def test_an_accounts_under_13_written_from_a_date_reads_13_to_17_once_the_date_says_so(client, isolated_app_database):
    """Lead's review (2): the account's age basis is read, so a user stored under 13 from a date who has since turned 13
    is 13-17, and recording their true age (13) is the barn's."""
    db = isolated_app_database
    _world(db, client)
    db.users.update_one({"id": "little"}, {"$set": {"birthdate": _born(13, days=30), "minor_status_basis": "birthdate"}})
    db.riders.insert_one({"id": "rider-grown", "barn_id": BARN, "full_name": "Grown", "user_id": "little",
                          "created_at": "2026-09-01T00:00:00+00:00"})
    r = _put(client, "rider-grown", headers=_as("trainer_b"), age=13)
    assert r.status_code == 200, r.text
    assert db.riders.find_one({"id": "rider-grown"})["minor_status"] == "minor_13_to_17"


def test_a_stored_minor_band_with_an_unreadable_date_still_counts(client, isolated_app_database):
    """Lead's review (4): a profile stored 13-17 whose date can't be read is not dropped, so an account stored adult does
    not make the row adult: recording 30 is refused."""
    db = isolated_app_database
    _world(db, client)
    db.student_profiles.update_one({"id": "stu_minor"}, {"$set": {"birthdate": "not-a-date", "minor_status": "minor_13_to_17"}})
    db.riders.insert_one({"id": "rider-mixed-links", "barn_id": BARN, "full_name": "Mixed Links", "user_id": "adult",
                          "student_profile_id": "stu_minor", "created_at": "2026-09-01T00:00:00+00:00"})
    r = _put(client, "rider-mixed-links", headers=_as("trainer_b"), age=30)
    assert (r.status_code, r.json()["detail"]) == (403, corrections.SUPPORT_ONLY)


def test_an_unknown_age_with_a_standing_guardian_is_a_minor_for_the_barn_too(client, isolated_app_database):
    """Lead's review of #1512 (4): no age on the row or its profile, but a guardian's link stands for the profile, so
    recording the rider as adult is support's (refuse_support_only is shared), while a true minor age is the barn's."""
    db = isolated_app_database
    _world(db, client)
    db.student_profiles.update_one({"id": "stu_minor"}, {"$unset": {"birthdate": "", "minor_status": ""}})
    db.riders.insert_one({"id": "rider-new", "barn_id": BARN, "full_name": "New", "student_profile_id": "stu_minor",
                          "created_at": "2026-09-01T00:00:00+00:00"})
    r = _put(client, "rider-new", headers=_as("trainer_b"), age=30)
    assert (r.status_code, r.json()["detail"]) == (403, corrections.SUPPORT_ONLY)
    assert _put(client, "rider-new", headers=_as("trainer_b"), age=15).status_code == 200


def test_a_stale_minor_band_on_a_rider_now_adult_by_date_is_corrected_as_the_adult_they_are(client, isolated_app_database):
    """The old band comes from the date as of today: a row stored "13-17" whose date says 20 is an adult; correcting its
    year is not refused as a crossing, and the audit records the band it really had."""
    db = isolated_app_database
    _world(db, client)
    db.riders.insert_one({"id": "rider-stale", "barn_id": BARN, "full_name": "Stale", "birthdate": _born(20),
                          "minor_status": "minor_13_to_17", "created_at": "2026-09-01T00:00:00+00:00"})
    assert _put(client, "rider-stale", birthdate=_born(21), reason=REASON).status_code == 200
    assert _intent(db, "rider-stale")["old_minor_status"] == "adult"


def test_a_stored_minor_band_without_a_date_wins_over_an_adult_age(client, isolated_app_database):
    """Without a date, the stricter of the stored band and the typed age."""
    db = isolated_app_database
    _world(db, client)
    db.riders.insert_one({"id": "rider-mixed", "barn_id": BARN, "full_name": "Mixed", "age": 30,
                          "minor_status": "minor_13_to_17", "created_at": "2026-09-01T00:00:00+00:00"})
    r = _put(client, "rider-mixed", age=31, reason=REASON)
    assert (r.status_code, r.json()["detail"]) == (403, corrections.SUPPORT_ONLY)


@pytest.mark.parametrize("who", ["manager", "trainer_b"])
def test_save_age_cannot_record_a_known_minor_as_adult(client, isolated_app_database, who):
    """A first recording takes the old band from the linked student profile (minor_status_for_student): a row with no
    age whose profile is a minor is never recorded as adult by a barn role (the Riders page's Save age)."""
    db = isolated_app_database
    _world(db, client)
    db.riders.insert_one({"id": "rider-new", "barn_id": BARN, "full_name": "New", "student_profile_id": "stu_minor",
                          "created_at": "2026-09-01T00:00:00+00:00"})
    r = _put(client, "rider-new", headers=_as(who), age=30)
    assert (r.status_code, r.json()["detail"]) == (403, corrections.SUPPORT_ONLY)
    assert db.riders.find_one({"id": "rider-new"}).get("age") is None
    assert _put(client, "rider-new", headers=_as(who), age=15).status_code == 200


def test_a_legacy_rider_with_only_an_age_records_its_old_band(client, isolated_app_database):
    """CodeRabbit on #1504: an age-only row has no stored band; the audit keeps the band its age gives."""
    db = isolated_app_database
    _world(db, client)
    db.riders.insert_one({"id": "rider-legacy", "barn_id": BARN, "full_name": "Legacy", "age": 14,
                          "created_at": "2026-09-01T00:00:00+00:00"})
    assert _put(client, "rider-legacy", age=15, reason=REASON).status_code == 200
    intent = _intent(db, "rider-legacy")
    assert (intent["old_minor_status"], intent["new_minor_status"]) == ("minor_13_to_17", "minor_13_to_17")


# --- failure paths --------------------------------------------------------------------------------------------------

def test_a_failed_guardian_read_is_recorded_as_failed_not_as_no_guardian(client, isolated_app_database, monkeypatch,
                                                                         caplog):
    """Lead's review (5): the counts-only row says "failed", and the "no guardian" warning is not logged."""
    db = isolated_app_database
    _world(db, client)

    async def broken(db_, rider):
        raise RuntimeError("synthetic guardian read failure")
    monkeypatch.setattr(corrections, "guardians_for_rider", broken)
    with caplog.at_level("WARNING"):
        assert _put(client, "rider-minor", birthdate=_born(14), reason=REASON).status_code == 200
        rows = []
        for _ in range(30):
            rows = _audit(db, "rider-minor", corrections.AUDIT_ACTION + ".notice")
            if rows:
                break
            time.sleep(0.1)
    [row] = rows
    assert (row["metadata"]["failed"], row["metadata"]["guardians"], row["metadata"]["told"]) == (True, 0, 0)
    assert "has no guardian to tell" not in caplog.text and "not told" in caplog.text


def test_a_correction_racing_another_change_is_refused_and_its_outcome_says_refused(client, isolated_app_database,
                                                                                    monkeypatch):
    db = isolated_app_database
    _world(db, client)
    from core import finance_editor_commands
    real = finance_editor_commands.proven_update

    def moved(update):
        db.riders.update_one({"id": "rider-adult"}, {"$set": {"age": 39}})   # someone else changed it meanwhile
        return real(update)
    monkeypatch.setattr(finance_editor_commands, "proven_update", moved)
    r = _put(client, "rider-adult", age=41, reason=REASON)
    assert r.status_code == 409, r.text
    assert db.riders.find_one({"id": "rider-adult"})["age"] == 39
    rows = {x["metadata"]["phase"]: x for x in _audit(db, "rider-adult") if x["metadata"].get("phase")}
    assert rows["outcome"]["outcome"] == "refused"   # effect started, then cleared: nothing was written


@pytest.mark.parametrize("field, value", [("trainer_id", "trainer_b"), ("user_id", "minor_rider")])
def test_a_trainer_reassigned_or_an_account_relinked_during_the_correction_is_refused(client, isolated_app_database,
                                                                                    monkeypatch, field, value):
    """CodeRabbit on #1504: the write is guarded on every field the checks read, so a change between the check and the
    write (trainer_a's rider given to trainer_b; the row linked to a minor's account) matches nothing: 409, unchanged."""
    db = isolated_app_database
    _world(db, client)
    from core import finance_editor_commands
    real = finance_editor_commands.proven_update

    def moved(update):
        db.riders.update_one({"id": "rider-child"}, {"$set": {field: value}})   # committed meanwhile
        return real(update)
    monkeypatch.setattr(finance_editor_commands, "proven_update", moved)
    r = _put(client, "rider-child", headers=_headers("trainer_a", "trainer"), birthdate=_born(9), reason=REASON)
    assert r.status_code == 409, r.text
    assert db.riders.find_one({"id": "rider-child"})["birthdate"] == _born(8)


def test_no_correction_is_made_when_its_audit_row_cannot_be_written(client, isolated_app_database, monkeypatch):
    """The intent row is required before the change: an audit store that refuses leaves the age as it was (503)."""
    db = isolated_app_database
    _world(db, client)
    from core import audit

    async def refused(**kwargs):
        raise audit.AuditUnavailable(kwargs.get("action", "x"))
    monkeypatch.setattr(audit, "record_required", refused)
    r = _put(client, "rider-adult", age=41, reason=REASON)
    assert r.status_code == 503, r.text
    assert db.riders.find_one({"id": "rider-adult"})["age"] == 40
