"""FF-15-R010 slice 1: a safety stop joins the subject revision fence lesson completion uses.

Completion bumps lesson_completion_authority_revision on the lesson's rider and horse inside its snapshot
transaction. The stop now bumps the same row in its own transaction, so a completion and a stop on one subject
can no longer interleave (a lesson completed, its credit drawn, after a stop; or cancelled by a stop after it was
completed), and two stops on one subject cannot both be raised. In-process, against a replica set."""
from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor

from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from test_safety_stop_ui_routes import BARN, _headers, _lesson, _seed


def _stop(client, lid, subject="horse", reason="Bolted at the gate."):
    return client.post(f"/api/lessons/{lid}/safety-stop", headers=_headers("a16_trainer", "trainer"),
                       json={"subject": subject, "reason": reason})


def test_a_stop_bumps_the_subject_revision_completion_fences_on(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    lid = _lesson(client, _headers("a16_admin", "admin")).json()["id"]
    before = db.horses.find_one({"id": "horse_a16"}).get("lesson_completion_authority_revision", 0)
    assert _stop(client, lid).status_code == 200
    assert db.horses.find_one({"id": "horse_a16"})["lesson_completion_authority_revision"] == before + 1
    assert db.lessons.find_one({"id": lid})["cancelled"] is True  # the lesson still ends now


def test_a_stop_on_a_horse_moved_to_another_barn_is_still_raised_and_ends_the_lesson(client, isolated_app_database):
    """FD-48/50: a horse moved away leaves no row here to fence on; completion refuses such a lesson anyway."""
    db = isolated_app_database
    _seed(db)
    lid = _lesson(client, _headers("a16_admin", "admin")).json()["id"]
    db.horses.update_one({"id": "horse_a16"}, {"$set": {"barn_id": "barn_elsewhere"}})
    assert _stop(client, lid).status_code == 200
    assert db.lessons.find_one({"id": lid})["cancelled"] is True
    assert db.safety_stops.count_documents({"subject_id": "horse_a16", "status": "active"}) == 1
    assert db.lesson_training_events.count_documents({"record_id": lid, "event_type": "lesson.safety_stop"}) == 1


def test_a_stop_on_a_completed_lesson_never_cancels_it(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    lid = _lesson(client, _headers("a16_admin", "admin")).json()["id"]
    db.lessons.update_one({"id": lid}, {"$set": {"completed": True, "status": "completed"}})  # delivered and charged
    assert _stop(client, lid).status_code == 200  # the subject is still stopped for later lessons
    lesson = db.lessons.find_one({"id": lid})
    assert lesson["completed"] is True and lesson["status"] == "completed" and not lesson.get("cancelled")
    assert db.safety_stops.count_documents({"subject_id": "horse_a16", "status": "active"}) == 1
    # FF-15-R010 slice 4: its outcome is still the completed lesson, not a stopped one
    rows = {row["id"]: row for row in client.get("/api/lessons", headers=_headers("a16_admin", "admin")).json()}
    assert rows[lid]["outcome"]["booking"] == "completed"


def test_a_lesson_a_stop_ends_reads_stopped_and_stays_so_after_the_lift(client, isolated_app_database):
    """FF-15-R010 slice 4: "stopped" is the lesson the stop cancelled; lifting the stop frees the subject for later
    lessons and leaves this one as it ended."""
    db = isolated_app_database
    _seed(db)
    admin = _headers("a16_admin", "admin")
    lid = _lesson(client, admin).json()["id"]
    stop = _stop(client, lid).json()
    rows = {row["id"]: row for row in client.get("/api/lessons", headers=admin).json()}
    assert rows[lid]["outcome"]["booking"] == "stopped" and rows[lid]["cancel_reason"].startswith("Safety stop:")
    assert client.post(f"/api/safety-stops/{stop['id']}/lift", headers=admin, json={"reason": "Vet cleared him."}).status_code == 200
    rows = {row["id"]: row for row in client.get("/api/lessons", headers=admin).json()}
    assert rows[lid]["outcome"]["booking"] == "stopped"


def test_two_stops_raised_at_once_leave_one(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    lid = _lesson(client, _headers("a16_admin", "admin")).json()["id"]
    with ThreadPoolExecutor(2) as pool:
        codes = sorted(pool.map(lambda r: _stop(client, lid, reason=r).status_code, ["first", "second"]))
    assert codes == [200, 409]
    assert db.safety_stops.count_documents({"subject_id": "horse_a16", "status": "active"}) == 1


def test_a_stop_that_retries_on_its_lesson_records_one_stop_and_succeeds(client, isolated_app_database):
    """A conflict on the lesson row (after the stop is written) retries the whole raise: the stop is one record
    and the answer is a success, not a 409 against its own first attempt."""
    db = isolated_app_database
    _seed(db)
    lid = _lesson(client, _headers("a16_admin", "admin")).json()["id"]
    result = {}
    with db.client.start_session() as session:
        session.start_transaction(read_concern=ReadConcern("snapshot"), write_concern=WriteConcern("majority"))
        db.lessons.update_one({"id": lid}, {"$set": {"notes": "edited meanwhile"}}, session=session)
        worker = threading.Thread(target=lambda: result.update(code=_stop(client, lid).status_code))
        worker.start()
        time.sleep(1.5)
        session.commit_transaction()
    worker.join(30)
    assert result.get("code") == 200
    assert db.safety_stops.count_documents({"subject_id": "horse_a16"}) == 1
    assert db.lessons.find_one({"id": lid})["cancelled"] is True


def test_a_stop_from_another_lesson_waits_behind_a_completion_on_the_same_rider(client, isolated_app_database):
    """A completion's uncommitted bump of the rider's revision holds back a stop raised from another lesson of that
    rider (the two share only the rider row) until the completion commits."""
    db = isolated_app_database
    _seed(db)
    admin = _headers("a16_admin", "admin")
    lid = _lesson(client, admin).json()["id"]
    other = _lesson(client, admin, start="2026-10-02T10:00:00").json()["id"]
    db.riders.update_one({"id": "rider_a16"}, {"$set": {"lesson_completion_authority_revision": 0}})
    result = {}
    with db.client.start_session() as session:
        session.start_transaction(read_concern=ReadConcern("snapshot"), write_concern=WriteConcern("majority"))
        db.riders.update_one({"id": "rider_a16", "barn_id": BARN}, {"$inc": {"lesson_completion_authority_revision": 1}},
                             session=session)  # what completion does in its transaction
        db.lessons.update_one({"id": lid}, {"$set": {"completed": True, "status": "completed"}}, session=session)
        worker = threading.Thread(target=lambda: result.update(code=_stop(client, other, subject="rider").status_code))
        worker.start()
        time.sleep(1.5)
        assert worker.is_alive()  # the stop conflicts on the rider row and retries; it has not slipped past
        session.commit_transaction()
    worker.join(30)
    assert result.get("code") == 200
    assert db.lessons.find_one({"id": lid})["completed"] is True  # the completion that came first stands
    assert db.lessons.find_one({"id": other})["cancelled"] is True  # the stop's own lesson ends
    assert db.riders.find_one({"id": "rider_a16"})["lesson_completion_authority_revision"] == 2
