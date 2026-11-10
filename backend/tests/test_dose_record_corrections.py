"""Founder C59 (3 Nov 2026) on both dose stores: the person who recorded a dose may correct or void it within 24 hours,
barn management at any time, a reason is always required and the original is kept (FF-10-R003, core/dose_corrections).
The Health Care Logs store is the ``medication-logs`` feature module (``medication_administration_logs``); the other
store is ``medication_logs`` behind /medication-logs. Real app and MongoDB."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from core import dose_corrections
from core.auth import create_token

BARN = "barn_dose_corrections"
RECORDS = "/api/feature-modules/medication-logs/records"
DOSE = {"horse_name": "Comet", "medication_name": "Bute", "dosage": "1 g"}


def _iso(hours_ago: float = 0) -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).isoformat()


def _person(db, uid: str, role: str):
    db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role,
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                         "created_at": _iso()})
    return {"Authorization": f"Bearer {create_token(uid, role, BARN)}"}


@pytest.fixture
def barn(client, app_database):   # after the client, which clears the database: seeds made here stay
    db = app_database
    db.barns.insert_one({"id": BARN, "name": "Dose Corrections Barn", "status": "active"})
    db.horses.insert_one({"id": "comet", "barn_id": BARN, "name": "Comet", "status": "active", "created_at": _iso()})
    people = {name: _person(db, f"dose_{name}", role) for name, role in (
        ("groom", "groom"), ("other_groom", "groom"), ("manager", "barn_manager"), ("barn_owner", "barn_owner"),
        ("trainer", "trainer"), ("admin", "admin"))}
    return db, people


def _seed(db, *, status="administered", recorded_by="dose_groom", hours_ago=1.0, stamped=True, **data):
    record_id = f"hcl_{uuid.uuid4().hex}"
    row = {"id": record_id, "barn_id": BARN, "data": {**DOSE, "status": status, **data}, "created_at": _iso(hours_ago),
           "updated_at": _iso(hours_ago), "created_by": recorded_by, "updated_by": recorded_by}
    if stamped:
        row.update({"recorded_by": recorded_by, "recorded_at": _iso(hours_ago)})
    db.medication_administration_logs.insert_one(row)
    return record_id


def _stored(db, record_id):
    return db.medication_administration_logs.find_one({"id": record_id}, {"_id": 0})


def _patch(client, who, record_id, data, reason=None):
    return client.patch(f"{RECORDS}/{record_id}", headers=who,
                        json={"data": data, **({"reason": reason} if reason is not None else {})})


def _archive(client, who, record_id, reason=None):
    return client.request("DELETE", f"{RECORDS}/{record_id}", headers=who,
                          json={"reason": reason} if reason is not None else None)


# ---------------- who recorded the dose ----------------

def test_a_dose_recorded_from_the_start_says_who_recorded_it_and_when(client, barn):
    db, people = barn
    made = client.post(RECORDS, headers=people["groom"], json={"data": {**DOSE, "status": "administered"}})
    assert made.status_code == 200, made.text
    row = _stored(db, made.json()["id"])
    assert row["recorded_by"] == "dose_groom" and row["recorded_at"] == row["created_at"]
    assert "recorded_by" not in row["data"]


def test_a_planned_dose_is_not_a_record_until_its_outcome_is_set(client, barn):
    db, people = barn
    made = client.post(RECORDS, headers=people["manager"], json={"data": {**DOSE, "status": "scheduled"}})
    assert made.status_code == 200, made.text
    assert "recorded_by" not in _stored(db, made.json()["id"])
    given = _patch(client, people["groom"], made.json()["id"], {"status": "administered"})   # no reason: first record
    assert given.status_code == 200, given.text
    row = _stored(db, made.json()["id"])
    assert row["recorded_by"] == "dose_groom" and row["recorded_at"] and "corrections" not in row


def test_a_plan_can_change_without_a_reason(client, barn):
    db, people = barn
    record_id = _seed(db, status="scheduled", stamped=False)
    moved = _patch(client, people["other_groom"], record_id, {"dosage": "2 g"})
    assert moved.status_code == 200, moved.text
    assert _stored(db, record_id)["data"]["dosage"] == "2 g" and "corrections" not in _stored(db, record_id)


# ---------------- correcting a dose record ----------------

def test_the_recorder_corrects_within_24_hours_and_the_original_is_kept(client, barn):
    db, people = barn
    record_id = _seed(db, hours_ago=23)
    fixed = _patch(client, people["groom"], record_id, {"dosage": "2 g"}, reason="wrote the wrong amount")
    assert fixed.status_code == 200, fixed.text
    row = _stored(db, record_id)
    assert row["data"]["dosage"] == "2 g"
    (entry,) = row["corrections"]
    assert {k: entry[k] for k in ("action", "reason", "by_user_id", "before", "after")} == {
        "action": "corrected", "reason": "wrote the wrong amount", "by_user_id": "dose_groom",
        "before": {"dosage": "1 g"}, "after": {"dosage": "2 g"}}
    assert row["recorded_by"] == "dose_groom"   # correcting doesn't make someone else the recorder
    audit = db.backlog_audit_events.find_one({"record_id": record_id, "action": "record_updated"}, {"_id": 0})
    assert audit["metadata"]["correction_reason"] == "wrote the wrong amount"


def test_each_correction_is_added_and_none_is_rewritten(client, barn):
    db, people = barn
    record_id = _seed(db)
    assert _patch(client, people["groom"], record_id, {"dosage": "2 g"}, reason="first").status_code == 200
    assert _patch(client, people["manager"], record_id, {"status": "held"}, reason="second").status_code == 200
    first, second = _stored(db, record_id)["corrections"]
    assert (first["reason"], first["before"], first["after"]) == ("first", {"dosage": "1 g"}, {"dosage": "2 g"})
    assert (second["reason"], second["before"], second["after"]) == ("second", {"status": "administered"},
                                                                     {"status": "held"})


@pytest.mark.parametrize("reason", [None, "", "   "])
def test_a_correction_needs_a_reason_and_without_one_nothing_changes(client, barn, reason):
    db, people = barn
    record_id = _seed(db)
    refused = _patch(client, people["groom"], record_id, {"dosage": "2 g"}, reason=reason)
    assert (refused.status_code, refused.json()["detail"]) == (422, dose_corrections.REASON_REQUIRED)
    row = _stored(db, record_id)
    assert row["data"]["dosage"] == "1 g" and "corrections" not in row


@pytest.mark.parametrize("who,hours_ago,detail", [
    ("other_groom", 1, dose_corrections.NOT_YOURS),
    ("trainer", 1, dose_corrections.NOT_YOURS),
    ("groom", 25, dose_corrections.WINDOW_PASSED),
])
def test_only_the_recorder_within_24_hours_or_management(client, barn, who, hours_ago, detail):
    db, people = barn
    record_id = _seed(db, hours_ago=hours_ago)
    refused = _patch(client, people[who], record_id, {"dosage": "2 g"}, reason="a reason")
    assert (refused.status_code, refused.json()["detail"]) == (403, detail)
    assert _stored(db, record_id)["data"]["dosage"] == "1 g"


@pytest.mark.parametrize("who", ["manager", "admin"])   # a barn owner has no health:write on this module at all
def test_barn_management_corrects_at_any_time(client, barn, who):
    db, people = barn
    record_id = _seed(db, hours_ago=24 * 30)
    fixed = _patch(client, people[who], record_id, {"status": "missed"}, reason="was not given")
    assert fixed.status_code == 200, fixed.text
    assert _stored(db, record_id)["corrections"][0]["by_user_id"] == f"dose_{who}"


def test_a_record_that_never_said_who_recorded_it_is_managements_to_correct(client, barn):
    db, people = barn
    record_id = _seed(db, stamped=False)   # written before recorders were stamped; created_by alone proves nothing
    refused = _patch(client, people["groom"], record_id, {"dosage": "2 g"}, reason="mine")
    assert (refused.status_code, refused.json()["detail"]) == (403, dose_corrections.NOT_YOURS)
    assert _patch(client, people["manager"], record_id, {"dosage": "2 g"}, reason="checked").status_code == 200


def test_saving_a_dose_record_unchanged_writes_nothing_and_asks_nothing(client, barn):
    db, people = barn
    record_id = _seed(db)
    before = _stored(db, record_id)
    same = _patch(client, people["other_groom"], record_id, {"status": "administered"})
    assert same.status_code == 200, same.text
    assert _stored(db, record_id) == before
    assert db.backlog_audit_events.count_documents({"record_id": record_id}) == 0


def test_a_correction_made_against_a_stale_read_is_refused(client, barn, monkeypatch):
    db, people = barn
    record_id = _seed(db)
    real = dose_corrections.require_reason

    def someone_else_writes_first(value):
        db.medication_administration_logs.update_one({"id": record_id}, {"$set": {"data.notes": "meanwhile"}})
        return real(value)
    monkeypatch.setattr(dose_corrections, "require_reason", someone_else_writes_first)
    stale = _patch(client, people["groom"], record_id, {"dosage": "2 g"}, reason="mine")
    assert stale.status_code == 409, stale.text
    row = _stored(db, record_id)
    assert row["data"]["dosage"] == "1 g" and "corrections" not in row


def test_setting_a_dose_record_back_to_a_plan_never_frees_it(client, barn):
    db, people = barn
    record_id = _seed(db, hours_ago=23)
    first_recorded = _stored(db, record_id)["recorded_at"]
    back = _patch(client, people["groom"], record_id, {"status": "scheduled"}, reason="not given yet")
    assert back.status_code == 200, back.text
    refused = _patch(client, people["other_groom"], record_id, {"dosage": "5 g"})
    assert (refused.status_code, refused.json()["detail"]) == (403, dose_corrections.NOT_YOURS)
    no_reason = _patch(client, people["groom"], record_id, {"dosage": "5 g"})
    assert (no_reason.status_code, no_reason.json()["detail"]) == (422, dose_corrections.REASON_REQUIRED)
    assert _archive(client, people["other_groom"], record_id).status_code == 403
    again = _patch(client, people["manager"], record_id, {"status": "administered"}, reason="given after all")
    assert again.status_code == 200, again.text
    row = _stored(db, record_id)
    assert row["recorded_by"] == "dose_groom" and row["recorded_at"] == first_recorded   # no fresh 24 hours
    assert [c["after"] for c in row["corrections"]] == [{"status": "scheduled"}, {"status": "administered"}]


def test_a_null_added_to_someone_elses_dose_record_is_a_change(client, barn):
    db, people = barn
    record_id = _seed(db)
    refused = _patch(client, people["other_groom"], record_id, {"notes": None})
    assert (refused.status_code, refused.json()["detail"]) == (403, dose_corrections.NOT_YOURS)
    assert "notes" not in _stored(db, record_id)["data"]
    assert db.backlog_audit_events.count_documents({"record_id": record_id}) == 0


def test_a_status_in_another_case_is_still_a_dose_record(client, barn):
    db, people = barn
    record_id = _seed(db, status="Administered ")   # older data; archive reads it as the server does
    refused = _archive(client, people["other_groom"], record_id, reason="x")
    assert (refused.status_code, refused.json()["detail"]) == (403, dose_corrections.NOT_YOURS)


@pytest.mark.parametrize("status", ["given", "Administered", "administered\u200b", ["administered"], {}, 1, None])
def test_a_status_outside_the_four_is_refused(client, barn, status):
    db, people = barn
    made = client.post(RECORDS, headers=people["groom"], json={"data": {**DOSE, "status": status}})
    assert (made.status_code, made.json()["detail"]) == (
        422, "Medication log status must be scheduled, administered, missed or held")
    assert db.medication_administration_logs.count_documents({}) == 0
    plan = _seed(db, status="scheduled", stamped=False)
    moved = _patch(client, people["groom"], plan, {"status": status})
    assert moved.status_code == 422 and _stored(db, plan)["data"]["status"] == "scheduled"


def test_a_quick_add_refused_for_its_status_is_answered_as_a_refusal(client, barn):
    """A refusal inside refusal_writes_nothing: the Quick Add claim is released, not left held as uncertain."""
    db, people = barn
    sent = client.post(RECORDS, headers={**people["groom"], "X-Editor-Request-ID": "qa-dose-status-1"},
                       json={"data": {**DOSE, "status": "given"}})
    assert sent.status_code == 422, sent.text
    assert sent.json() == {"detail": "Medication log status must be scheduled, administered, missed or held",
                           "code": "quick_add_rejected"}
    assert db.medication_administration_logs.count_documents({}) == 0


# ---------------- archiving a dose record ----------------

def test_archiving_a_dose_record_needs_a_reason_and_keeps_it(client, barn):
    db, people = barn
    record_id = _seed(db)
    refused = _archive(client, people["groom"], record_id)
    assert (refused.status_code, refused.json()["detail"]) == (422, dose_corrections.REASON_REQUIRED)
    assert "archived_at" not in _stored(db, record_id)
    done = _archive(client, people["groom"], record_id, reason="entered twice")
    assert done.status_code == 200, done.text
    row = _stored(db, record_id)
    assert row["archived_at"] and row["archive_reason"] == "entered twice"
    (entry,) = row["corrections"]
    assert (entry["action"], entry["reason"], entry["before"], entry["after"]) == (
        "archived", "entered twice", {"archived_at": None}, {"archived_at": row["archived_at"]})
    assert row["data"] == {**DOSE, "status": "administered"}   # the record itself is untouched


def test_archiving_someone_elses_dose_record_is_refused(client, barn):
    db, people = barn
    record_id = _seed(db)
    refused = _archive(client, people["other_groom"], record_id, reason="not mine")
    assert (refused.status_code, refused.json()["detail"]) == (403, dose_corrections.NOT_YOURS)
    assert "archived_at" not in _stored(db, record_id)


def test_management_archives_an_old_dose_record_with_a_reason(client, barn):
    db, people = barn
    record_id = _seed(db, hours_ago=24 * 30)
    assert _archive(client, people["manager"], record_id, reason="duplicate").status_code == 200
    assert _stored(db, record_id)["corrections"][0]["by_user_id"] == "dose_manager"


def test_a_plan_is_archived_without_a_reason(client, barn):
    db, people = barn
    record_id = _seed(db, status="scheduled", stamped=False)
    assert _archive(client, people["other_groom"], record_id).status_code == 200
    assert "archive_reason" not in _stored(db, record_id)


# ---------------- the same rule on /medication-logs ----------------

def _seed_med_log(db, *, author_id: str, hours_ago: float):
    db.medications.insert_one({"id": "dose_med", "barn_id": BARN, "horse_id": "comet", "name": "Bute",
                               "dosage": "1g", "frequency": "daily", "created_at": _iso()})
    db.medication_logs.insert_one({"id": "dose_log", "barn_id": BARN, "medication_id": "dose_med",
                                   "scheduled_time": "2026-09-02T08:00:00+00:00", "status": "scheduled",
                                   "notes": "original", "completed_by": author_id, "completed_at": _iso(hours_ago)})


def test_the_medication_log_author_has_24_hours(client, barn):
    db, people = barn
    _seed_med_log(db, author_id="dose_groom", hours_ago=25)
    late = client.patch("/api/medication-logs/dose_log", headers=people["groom"],
                        json={"notes": "fixed", "reason": "typo"})
    assert (late.status_code, late.json()["detail"]) == (403, dose_corrections.WINDOW_PASSED)
    void = client.post("/api/medication-logs/dose_log/void", headers=people["groom"], json={"reason": "typo"})
    assert void.status_code == 403
    assert db.medication_logs.find_one({"id": "dose_log"})["notes"] == "original"


def test_the_barn_owner_is_management_for_a_medication_log(client, barn):
    db, people = barn
    _seed_med_log(db, author_id="dose_groom", hours_ago=25)
    fixed = client.patch("/api/medication-logs/dose_log", headers=people["barn_owner"],
                         json={"notes": "fixed", "reason": "typo"})
    assert fixed.status_code == 200, fixed.text
    assert db.medication_logs.find_one({"id": "dose_log"})["corrections"][0]["by_user_id"] == "dose_barn_owner"


# ---------------- the rule itself ----------------

def test_a_recorded_time_without_a_zone_or_unreadable_is_managements_only():
    groom = {"id": "g", "role": "groom"}
    for when in ("2026-11-10T08:00:00", "yesterday", None, 12):
        assert not dose_corrections.may_correct(groom, recorded_by="g", recorded_at=when)
    assert dose_corrections.may_correct({"id": "m", "role": "barn_manager"}, recorded_by="g", recorded_at=None)


def test_a_recording_time_in_the_future_proves_nothing():
    groom = {"id": "g", "role": "groom"}
    at = datetime(2026, 11, 1, 8, tzinfo=timezone.utc)
    assert dose_corrections.may_correct(groom, recorded_by="g", recorded_at=(at + timedelta(minutes=4)).isoformat(),
                                        now=at)   # a few minutes of clock difference is fine
    assert not dose_corrections.may_correct(groom, recorded_by="g", recorded_at="2099-01-01T00:00:00+00:00", now=at)
    assert dose_corrections.may_correct({"id": "m", "role": "barn_manager"}, recorded_by="g",
                                        recorded_at="2099-01-01T00:00:00+00:00", now=at)


def test_the_window_is_24_hours_from_the_recording():
    groom = {"id": "g", "role": "groom"}
    at = datetime(2026, 11, 1, 8, tzinfo=timezone.utc)
    assert dose_corrections.may_correct(groom, recorded_by="g", recorded_at=at.isoformat(),
                                        now=at + timedelta(hours=24))
    assert not dose_corrections.may_correct(groom, recorded_by="g", recorded_at=at.isoformat(),
                                            now=at + timedelta(hours=24, seconds=1))
