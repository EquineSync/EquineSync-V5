"""Founder answer 23 (14 Nov 2026: "23 correct. Barn owner/ managers and Trainers may fix typos for profiles within
their barns or programs"), lead's rulings 15 Nov: correcting a rider's age (core/barn_age_corrections) needs a reason,
is audited with the old and new age before the change, is limited for a trainer to riders in their programs, and tells
a minor's guardians. Recording a missing age is unchanged. The real app over a real MongoDB; sent as the screen and the
API send it (PUT /api/riders/{id}/age)."""
from __future__ import annotations

import pytest

from core import barn_age_corrections as corrections
from core import trainer_clients
from test_c103_minor_owner_writes import BARN, _headers, _person, _seed

MANAGER = _headers("manager", "barn_manager")
REASON = "Typed the wrong year at intake"


def _world(db, client):
    _seed(db, client)   # C103: student profile stu_minor (13-17) with guardian "guardian" linked and standing
    db.users.insert_many([_person("trainer_a", "trainer", minor_status="adult"),
                          _person("trainer_b", "trainer", minor_status="adult")])
    db.riders.insert_many([
        {"id": "rider-minor", "barn_id": BARN, "full_name": "Minor Rider", "student_profile_id": "stu_minor",
         "birthdate": "2011-05-01", "minor_status": "minor_13_to_17", "trainer_id": "trainer_a",
         "created_at": "2026-09-01T00:00:00+00:00"},
        {"id": "rider-adult", "barn_id": BARN, "full_name": "Adult Rider", "age": 40, "minor_status": "adult",
         "account_user_id": "adult", "created_at": "2026-09-01T00:00:00+00:00"},
        {"id": "rider-noage", "barn_id": BARN, "full_name": "No Age Rider", "created_at": "2026-09-01T00:00:00+00:00"},
        {"id": "rider-child", "barn_id": BARN, "full_name": "Child Rider", "birthdate": "2018-05-01",
         "minor_status": "under_13", "trainer_id": "trainer_a", "created_at": "2026-09-01T00:00:00+00:00"},
    ])


def _put(client, rider_id, headers=MANAGER, **body):
    return client.put(f"/api/riders/{rider_id}/age", headers=headers, json=body)


def _audit(db, rider_id):
    return list(db.audit_log.find({"resource_id": rider_id, "action": {"$regex": "^rider.age_corrected"}}, {"_id": 0}))


def _told(db, user_id, *, expect=0):
    """The notices written for this guardian; they are written after the response, so wait (at most 3 s) for the
    expected number."""
    import time
    for _ in range(30):
        rows = list(db.notifications.find({"user_id": user_id, "event_type": corrections.AUDIT_ACTION}, {"_id": 0}))
        if len(rows) >= expect:
            return rows
        time.sleep(0.1)
    return rows


def test_a_correction_needs_a_reason_and_is_audited_with_the_old_and_new_age_before_it_changes(client, isolated_app_database):
    db = isolated_app_database
    _world(db, client)
    refused = _put(client, "rider-adult", age=41)
    assert (refused.status_code, refused.json()["detail"]) == (422, corrections.REASON_MISSING)
    assert db.riders.find_one({"id": "rider-adult"})["age"] == 40
    done = _put(client, "rider-adult", age=41, reason=REASON)
    assert done.status_code == 200, done.text
    assert db.riders.find_one({"id": "rider-adult"})["age"] == 41
    rows = {r["metadata"]["phase"]: r for r in _audit(db, "rider-adult")}
    assert set(rows) == {"intent", "outcome"} and rows["outcome"]["outcome"] == "success"
    meta = rows["intent"]["metadata"]
    assert (meta["old_age"], meta["new_age"], meta["old_minor_status"], meta["new_minor_status"], meta["reason"]) == (
        40, 41, "adult", "adult", REASON)
    assert rows["intent"]["actor_user_id"] == "manager"
    import time
    time.sleep(0.5)                              # time for a notice that should not come
    assert _told(db, "guardian") == []          # an adult before and after: no guardian notice


def test_recording_a_missing_age_needs_no_reason_and_any_trainer_may_record_it(client, isolated_app_database):
    """Unchanged: the missing-ages prompt sends only the date, and trainers are asked to record the barn's riders."""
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
    # Their current trainer: allowed.
    assert _put(client, "rider-minor", headers=_headers("trainer_a", "trainer"), birthdate="2011-06-01",
                reason=REASON).status_code == 200
    # An active trainer-client link with the rider's account: allowed.
    db[trainer_clients.LINKS].insert_one({"id": "tcl-1", "barn_id": BARN, "trainer_user_id": "trainer_b",
                                          "client_user_id": "adult", "state": trainer_clients.ACTIVE, "live": True})
    assert _put(client, "rider-adult", headers=_headers("trainer_b", "trainer"), age=41, reason=REASON).status_code == 200
    # An ended link does not count.
    db[trainer_clients.LINKS].update_one({"id": "tcl-1"}, {"$set": {"state": trainer_clients.ENDED, "live": False}})
    assert _put(client, "rider-adult", headers=_headers("trainer_b", "trainer"), age=42, reason=REASON).status_code == 403


@pytest.mark.parametrize("new_birthdate, band", [("2012-05-01", "13 to 17"), ("2016-05-01", "under 13")])
def test_a_minors_guardian_is_told_with_no_link_and_never_the_old_date(client, isolated_app_database, new_birthdate, band):
    """Within the band, and toward more protection (13-17 to under 13): the barn corrects, the guardian is told."""
    db = isolated_app_database
    _world(db, client)
    done = _put(client, "rider-minor", birthdate=new_birthdate, reason=REASON)
    assert done.status_code == 200, done.text
    intent = next(r for r in _audit(db, "rider-minor") if r["metadata"]["phase"] == "intent")["metadata"]
    assert (intent["old_birthdate"], intent["new_birthdate"]) == ("2011-05-01", new_birthdate)   # both dates kept
    [notice] = _told(db, "guardian", expect=1)
    assert notice["title"] == "Minor Rider's age was corrected"
    assert notice["summary"] == f"The barn corrected the age on Minor Rider's rider record. Minor Rider is now recorded as {band}."
    assert "2011" not in notice["summary"] and notice["task_id"] is None
    assert not any(key in notice for key in ("url", "link", "href"))


def test_a_correction_racing_another_change_is_refused_and_its_intent_says_so(client, isolated_app_database, monkeypatch):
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
    rows = {x["metadata"]["phase"]: x for x in _audit(db, "rider-adult")}
    assert rows["outcome"]["outcome"] == "refused"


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



@pytest.mark.parametrize("who", ["manager", "trainer_a"])
@pytest.mark.parametrize("rider_id, new_birthdate, words", [
    ("rider-minor", "2000-05-01", corrections.TO_ADULT_REFUSED),        # 13-17 to 18 or over
    ("rider-child", "2000-05-01", corrections.TO_ADULT_REFUSED),        # under 13 to 18 or over
    ("rider-child", "2012-05-01", corrections.FROM_UNDER_13_REFUSED),   # under 13 to 13-17
])
def test_the_two_crossings_that_loosen_guardian_control_are_support_only(client, isolated_app_database, who, rider_id,
                                                                        new_birthdate, words):
    """Founder answer 23-1 (15 Nov 2026): "Support only". A barn role, management or the rider's own trainer, is refused
    with words that send them to support; nothing changes, nothing is audited as a correction, no guardian is told."""
    db = isolated_app_database
    _world(db, client)
    before = db.riders.find_one({"id": rider_id}, {"_id": 0})
    r = _put(client, rider_id, headers=_headers(who, "barn_manager" if who == "manager" else "trainer"),
             birthdate=new_birthdate, reason=REASON)
    assert (r.status_code, r.json()["detail"]) == (403, words)
    assert "support@equine-sync.com" in words
    assert db.riders.find_one({"id": rider_id}, {"_id": 0}) == before
    assert _audit(db, rider_id) == [] and _told(db, "guardian") == []


@pytest.mark.parametrize("who", ["manager", "trainer_a"])
def test_every_other_correction_stays_with_the_barn(client, isolated_app_database, who):
    """Toward more protection is the barn's: 13-17 to under 13 (their own trainer included), and an adult to 13-17."""
    db = isolated_app_database
    _world(db, client)
    headers = _headers(who, "barn_manager" if who == "manager" else "trainer")
    assert _put(client, "rider-minor", headers=headers, birthdate="2016-05-01", reason=REASON).status_code == 200
    assert db.riders.find_one({"id": "rider-minor"})["minor_status"] == "under_13"
    if who == "manager":   # the adult rider is not trainer_a's
        assert _put(client, "rider-adult", headers=headers, age=16, reason=REASON).status_code == 200
        assert db.riders.find_one({"id": "rider-adult"})["minor_status"] == "minor_13_to_17"


def test_a_guardian_withheld_for_the_riders_own_profile_is_not_told_through_another_linked_one(
        client, isolated_app_database, monkeypatch):
    """CodeRabbit on #1504: guardians are gathered from every profile linked to the rider's accounts; one withheld for
    any of them (an open protected report, HLF-115) is told through none."""
    db = isolated_app_database
    _world(db, client)
    # A second profile, linked to the rider's own account, with the same guardian standing for it.
    db.riders.update_one({"id": "rider-minor"}, {"$set": {"user_id": "minor_rider"}})
    db.student_profiles.insert_one({"id": "stu_other", "barn_id": BARN, "full_name": "Other", "birthdate": "2011-05-01",
                                    "minor_status": "minor_13_17", "user_id": "minor_rider", "status": "lesson_ready",
                                    "created_at": "2026-09-01T00:00:00+00:00"})
    linked = client.post("/api/student-profiles/stu_other/guardian-links", headers=MANAGER,
                         json={"guardian_user_id": "guardian", "relationship": "parent", "is_primary": True})
    assert linked.status_code in (200, 201), linked.text
    from core import safeguarding

    async def withheld(db_, profile_id):
        return {"guardian"} if profile_id == "stu_minor" else set()
    monkeypatch.setattr(safeguarding, "guardian_notice_exceptions", withheld)
    assert _put(client, "rider-minor", birthdate="2012-05-01", reason=REASON).status_code == 200
    import time
    time.sleep(0.5)
    assert _told(db, "guardian") == []


def test_a_legacy_rider_with_only_an_age_records_its_old_band(client, isolated_app_database):
    """CodeRabbit on #1504: an age-only row has no stored band; the audit keeps the band its age gives."""
    db = isolated_app_database
    _world(db, client)
    db.riders.insert_one({"id": "rider-legacy", "barn_id": BARN, "full_name": "Legacy", "age": 14,
                          "created_at": "2026-09-01T00:00:00+00:00"})
    assert _put(client, "rider-legacy", age=15, reason=REASON).status_code == 200
    intent = next(r for r in _audit(db, "rider-legacy") if r["metadata"]["phase"] == "intent")["metadata"]
    assert (intent["old_minor_status"], intent["new_minor_status"]) == ("minor_13_to_17", "minor_13_to_17")
