"""FF-15-R010 slice 3a: a new lesson is fenced against a safety stop raised on its rider or horse.

create_lesson checks stops, then inserts. The insert now bumps a fence document per subject (lesson_subject_fences)
and re-checks active stops in one snapshot transaction, and raising a stop bumps the same fence in its own, so a stop
raised between the check and the insert can no longer let a lesson be booked on a stopped subject. The rider and
horse rows are not written, so a booking leaves the source version editors and hay assignments read from them as it
was. In-process, against a replica set."""
from __future__ import annotations

import threading
import time

from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from test_safety_stop_ui_routes import BARN, _headers, _lesson, _seed

RIDER_FENCE, HORSE_FENCE = f"{BARN}:riders:rider_a16", f"{BARN}:horses:horse_a16"


def _fence(db, key):
    row = db.lesson_subject_fences.find_one({"_id": key})
    return row and row["revision"]


def test_a_new_lesson_bumps_its_subject_fences_and_leaves_the_rows_alone(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    rider, horse = db.riders.find_one({"id": "rider_a16"}), db.horses.find_one({"id": "horse_a16"})
    made = _lesson(client, _headers("a16_admin", "admin"))
    assert made.status_code == 200, made.text
    assert _fence(db, RIDER_FENCE) == 1 and _fence(db, HORSE_FENCE) == 1
    assert db.riders.find_one({"id": "rider_a16"}) == rider and db.horses.find_one({"id": "horse_a16"}) == horse
    assert db.lessons.count_documents({"id": made.json()["id"]}) == 1


def test_raising_a_stop_bumps_the_subject_fence(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    lid = _lesson(client, _headers("a16_admin", "admin")).json()["id"]
    raised = client.post(f"/api/lessons/{lid}/safety-stop", headers=_headers("a16_trainer", "trainer"),
                         json={"subject": "horse", "reason": "Bolted at the gate."})
    assert raised.status_code == 200, raised.text
    assert _fence(db, HORSE_FENCE) == 2 and _fence(db, RIDER_FENCE) == 1


def test_a_lesson_booked_while_a_stop_is_being_raised_is_refused(client, isolated_app_database):
    """The lesson's check reads no stop (it is not committed yet); its insert conflicts on the horse's fence with
    the stop's transaction, retries after the stop commits, and is refused. No lesson is written."""
    db = isolated_app_database
    _seed(db)
    for name in ("lessons", "safety_stops", "lesson_subject_fences"):  # as on any barn already in use
        if name not in db.list_collection_names():
            db.create_collection(name)
    db.lesson_subject_fences.insert_one({"_id": HORSE_FENCE, "revision": 0})
    result = {}
    with db.client.start_session() as session:
        session.start_transaction(read_concern=ReadConcern("snapshot"), write_concern=WriteConcern("majority"))
        db.lesson_subject_fences.update_one({"_id": HORSE_FENCE}, {"$inc": {"revision": 1}},
                                            session=session)  # what raising a stop does in its transaction
        db.safety_stops.insert_one({"id": "stop_race", "barn_id": BARN, "subject_type": "horse", "subject_id": "horse_a16",
                                    "status": "active", "reason": "Bolted."}, session=session)
        worker = threading.Thread(target=lambda: result.update(made=_lesson(client, _headers("a16_admin", "admin"))))
        worker.start()
        time.sleep(1.5)
        assert worker.is_alive()  # the insert conflicts on the fence and retries; it has not slipped past
        session.commit_transaction()
    worker.join(30)
    made = result.get("made")
    assert made is not None and made.status_code == 409, made and made.text
    assert "Safety Stop" in made.json()["detail"]
    assert db.lessons.count_documents({}) == 0


def test_a_lesson_on_a_rider_alone_is_fenced_on_the_rider(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    made = client.post("/api/lessons", headers=_headers("a16_admin", "admin"),
                       json={"rider_id": "rider_a16", "start_time": "2026-10-01T10:00:00", "duration_min": 45})
    assert made.status_code == 200, made.text
    assert _fence(db, RIDER_FENCE) == 1 and _fence(db, HORSE_FENCE) is None
