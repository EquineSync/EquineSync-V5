"""FF-48-R005 PR D (founder FF48-1, 2026-11-15T12:50:01Z: "FF48-1 duration may be shared"): a rider adds a saved
ride's date and duration, never readings, to a horse's training log. Its own collection (lead, 22 Nov 2026): never a
training session (founder TQ1, 2026-11-22T02:40:55Z: "Training sessions only occur when trainer is the rider."), never
read by an AI draft builder, removed with the rider's account. Dormant behind AI_FEATURES=rider_health. Real local
Mongo (INPUT_RECOVERY_TEST_MONGO_URL), as test_rider_health.py. Synthetic only.
"""
import re
import uuid
from pathlib import Path
from unittest.mock import patch

import pytest

from core import rider_health as rh
from core import rider_ride_entries as entries
from test_ff48_r005_ride_drafts import START, _ride
from test_rider_health import ADULT, ON, Harness, pytestmark, run  # noqa: F401

BARN = ADULT["barn_id"]
BACKEND = Path(__file__).resolve().parents[1]
OWNER = {"id": "horse-owner-1", "role": "horse_owner", "barn_id": BARN, "minor_status": "adult", "birthdate": "1980-01-01"}
MANAGER = {"id": "manager-1", "role": "barn_manager", "barn_id": BARN}
TRAINER = {"id": "trainer-1", "role": "trainer", "barn_id": BARN}
OTHER_TRAINER = {"id": "trainer-2", "role": "trainer", "barn_id": BARN}
STRANGER = {"id": "stranger-1", "role": "rider", "barn_id": BARN, "minor_status": "adult", "birthdate": "1990-01-01"}
ELSEWHERE = {"id": "manager-x", "role": "barn_manager", "barn_id": "barn-other"}


async def _seed(h):
    entries._indexed = False
    await h.db.users.insert_many([dict(OWNER), dict(MANAGER), dict(TRAINER), dict(OTHER_TRAINER), dict(STRANGER),
                                  dict(ELSEWHERE)])
    await h.db.horses.insert_many([
        {"id": "h_mine", "barn_id": BARN, "name": "Juniper", "owner_user_id": ADULT["id"], "trainer_id": TRAINER["id"]},
        {"id": "h_rider", "barn_id": BARN, "name": "Copper", "owner_user_id": OWNER["id"], "rider_user_id": ADULT["id"]},
        {"id": "h_lesson", "barn_id": BARN, "name": "Maple", "owner_user_id": OWNER["id"]},
        {"id": "h_other_day", "barn_id": BARN, "name": "Willow", "owner_user_id": OWNER["id"]},
        {"id": "h_cancelled", "barn_id": BARN, "name": "Hazel", "owner_user_id": OWNER["id"]},
        {"id": "h_not_mine", "barn_id": BARN, "name": "Secret Name", "owner_user_id": OWNER["id"]},
        {"id": "h_away", "barn_id": "barn-other", "name": "Faraway", "owner_user_id": ADULT["id"]},
    ])
    await h.db.riders.insert_one({"id": "rider_rec_1", "barn_id": BARN, "account_user_id": ADULT["id"],
                                  "name": "Synthetic Rider"})
    await h.db.lessons.insert_many([
        # The ride is 14:00Z on 26 Oct: 10:00 in the barn's default zone (America/New_York, EDT).
        {"id": "les_1", "barn_id": BARN, "rider_id": "rider_rec_1", "horse_id": "h_lesson",
         "start_time": "2026-10-26T09:30:00-04:00", "status": "scheduled"},
        {"id": "les_2", "barn_id": BARN, "rider_id": "rider_rec_1", "horse_id": "h_other_day",
         "start_time": "2026-10-27T09:30:00-04:00", "status": "scheduled"},
        {"id": "les_3", "barn_id": BARN, "rider_id": "rider_rec_1", "horse_id": "h_cancelled",
         "start_time": "2026-10-26T15:00:00", "status": "cancelled"},
    ])


async def _saved(h, client_id="client_session_1"):
    sid = await _ride(h, client_id=client_id)
    draft = (await h.http.get(f"/api/rider-health/sessions/{sid}/ride-draft")).json()["draft"]
    done = await h.http.post(f"/api/rider-health/sessions/{sid}/ride-draft/confirm",
                             json={"request_id": uuid.uuid4().hex, "version": draft["version"]})
    assert done.status_code == 200, done.text
    return sid


def _add(h, sid, horse_id, request_id=None):
    return h.http.post(f"/api/rider-health/sessions/{sid}/ride-entries",
                       json={"request_id": request_id or uuid.uuid4().hex, "horse_id": horse_id})


async def _as(h, user):
    h.actor = dict(user)


def test_switch_off_the_entry_routes_answer_not_found_and_store_nothing():
    async def go():
        with patch.dict("os.environ", {"AI_FEATURES": ""}):
            async with Harness() as h:
                for method, path in (("POST", "/sessions/rhs_x/ride-entries"), ("GET", "/ride-entries"),
                                     ("GET", "/sessions/rhs_x/ride-entry-horses"),
                                     ("POST", "/ride-entries/rre_x/remove"), ("GET", "/horses/h_x/ride-entries")):
                    r = await h.http.request(method, "/api/rider-health" + path, json={})
                    assert r.status_code == 404, path
                assert entries.COLLECTION not in await h.db.list_collection_names()
    run(go())


def test_a_saved_ride_adds_only_its_day_and_length_and_nothing_else():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await _seed(h)
                sid = await _saved(h)
                r = await _add(h, sid, "h_mine")
                assert r.status_code == 200, r.text
                body = r.json()
                assert body["label"] == "Ride added by the rider from their own device"
                assert body["entry"]["ride_date"] == "2026-10-26" and body["entry"]["duration_seconds"] == 3600  # start to stop
                [row] = await h.db[entries.COLLECTION].find({}, {"_id": 0}).to_list(5)
                assert set(row) == {"id", "barn_id", "horse_id", "rider_user_id", "session_id", "ride_date",
                                    "duration_seconds", "added_at", "request_id", "removed_at"}
                text = repr(row)
                for reading in ("heart_rate", "active_energy", "confidence", "apple_watch", "values", "kcal"):
                    assert reading not in text, reading
                # Never a training session, never a lesson (founder TQ1).
                assert await h.db.training.count_documents({}) == 0
                assert await h.db.lessons.count_documents({}) == 3
    run(go())


def test_the_duration_is_the_saved_one_including_corrections():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await _seed(h)
                sid = await _ride(h)
                fixed = await h.http.post(f"/api/rider-health/sessions/{sid}/corrections", json={
                    "request_id": "correction_0001", "target": "session", "segment_id": None,
                    "started_at": START, "ended_at": "2026-10-26T14:56:00+00:00", "reason": "Stopped late"})
                assert fixed.status_code == 200, fixed.text
                draft = (await h.http.get(f"/api/rider-health/sessions/{sid}/ride-draft")).json()["draft"]
                await h.http.post(f"/api/rider-health/sessions/{sid}/ride-draft/confirm",
                                  json={"request_id": uuid.uuid4().hex, "version": draft["version"]})
                r = await _add(h, sid, "h_mine")
                assert r.json()["entry"]["duration_seconds"] == 3360
    run(go())


def test_only_a_saved_ride_can_be_added():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await _seed(h)
                sid = await _ride(h)
                r = await _add(h, sid, "h_mine")
                assert r.status_code == 409 and r.json()["detail"]["code"] == "rider_health_ride_not_saved"
                assert await h.db[entries.COLLECTION].count_documents({}) == 0
    run(go())


@pytest.mark.parametrize("horse,allowed", [
    ("h_mine", True), ("h_rider", True), ("h_lesson", True),
    ("h_other_day", False), ("h_cancelled", False), ("h_not_mine", False), ("h_away", False), ("h_missing", False),
])
def test_which_horses_a_ride_may_be_added_to(horse, allowed):
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await _seed(h)
                sid = await _saved(h)
                r = await _add(h, sid, horse)
                if allowed:
                    assert r.status_code == 200, r.text
                else:
                    assert r.status_code == 404
                    assert r.json()["detail"]["code"] == "rider_health_horse_unavailable"
                    assert "Secret" not in r.text and "Faraway" not in r.text
                    assert await h.db[entries.COLLECTION].count_documents({}) == 0
                choices = (await h.http.get(f"/api/rider-health/sessions/{sid}/ride-entry-horses")).json()["horses"]
                assert (horse in {c["id"] for c in choices}) is allowed
                assert [c["name"] for c in choices] == ["Copper", "Juniper", "Maple"]
    run(go())


@pytest.mark.parametrize("row", [
    {"minor_status": "minor_13_to_17", "birthdate": "2011-05-05"},
    {"minor_status": None, "birthdate": None},
])
def test_an_account_under_18_or_of_unknown_age_cannot_add(row):
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await _seed(h)
                sid = await _saved(h)
                await h.db.users.update_one({"id": ADULT["id"]}, {"$set": row})
                r = await _add(h, sid, "h_mine")
                assert r.status_code == 403
                assert r.json()["detail"]["code"] == "rider_health_guardian_consent_unavailable"
                assert await h.db[entries.COLLECTION].count_documents({}) == 0
    run(go())


def test_ride_sessions_off_means_nothing_new_is_added():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await _seed(h)
                sid = await _saved(h)
                await h.grant("workout", action="revoke", version=None)
                r = await _add(h, sid, "h_mine")
                assert r.status_code == 403 and r.json()["detail"]["code"] == "rider_health_consent_required"
    run(go())


def test_adding_is_idempotent_and_once_per_ride_per_horse():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await _seed(h)
                sid = await _saved(h)
                first = await _add(h, sid, "h_mine", "entry_req_0001")
                replay = await _add(h, sid, "h_mine", "entry_req_0001")
                assert replay.json()["entry"]["id"] == first.json()["entry"]["id"]
                again = await _add(h, sid, "h_mine", "entry_req_0002")
                assert again.status_code == 200 and again.json()["entry"]["id"] == first.json()["entry"]["id"]
                reused = await _add(h, sid, "h_rider", "entry_req_0001")
                assert reused.status_code == 409 and reused.json()["detail"]["code"] == "rider_health_request_conflict"
                other = await _add(h, sid, "h_rider", "entry_req_0003")
                assert other.status_code == 200
                assert await h.db[entries.COLLECTION].count_documents({}) == 2
    run(go())


def test_the_horse_log_shows_entries_to_its_readers_only():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await _seed(h)
                sid = await _saved(h)
                await _add(h, sid, "h_mine")
                await _add(h, sid, "h_rider")
                for reader, horse in ((MANAGER, "h_mine"), (TRAINER, "h_mine"), (ADULT, "h_mine"), (OWNER, "h_rider")):
                    await _as(h, reader)
                    r = await h.http.get(f"/api/rider-health/horses/{horse}/ride-entries")
                    assert r.status_code == 200, (reader["id"], horse, r.text)
                    [item] = r.json()["entries"]
                    assert set(item) == {"id", "horse_id", "ride_date", "duration_seconds", "added_at", "label"}
                    assert item["label"] == "Ride added by the rider from their own device"
                for reader, horse in ((OTHER_TRAINER, "h_mine"), (STRANGER, "h_mine"), (OWNER, "h_mine"),
                                      (ELSEWHERE, "h_mine")):
                    await _as(h, reader)
                    r = await h.http.get(f"/api/rider-health/horses/{horse}/ride-entries")
                    assert r.status_code == 404, (reader["id"], horse)
                    assert "Juniper" not in r.text
    run(go())


def test_the_rider_removes_an_entry_and_no_one_else_can():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await _seed(h)
                sid = await _saved(h)
                eid = (await _add(h, sid, "h_mine")).json()["entry"]["id"]
                await _as(h, MANAGER)
                assert (await h.http.post(f"/api/rider-health/ride-entries/{eid}/remove", json={})).status_code == 404
                await _as(h, ADULT)
                gone = await h.http.post(f"/api/rider-health/ride-entries/{eid}/remove", json={})
                assert gone.status_code == 200 and gone.json()["entry"]["removed_at"]
                assert (await h.http.get("/api/rider-health/ride-entries")).json()["entries"] == []
                await _as(h, MANAGER)
                assert (await h.http.get("/api/rider-health/horses/h_mine/ride-entries")).json()["entries"] == []
                await _as(h, ADULT)
                back = await _add(h, sid, "h_mine")
                assert back.status_code == 200 and back.json()["entry"]["removed_at"] is None, "adding again puts it back"
    run(go())


def test_rh2_default_deleting_rides_keeps_the_entries_and_one_switch_decides():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await _seed(h)
                sid = await _saved(h)
                await _add(h, sid, "h_mine")
                assert entries.ENTRIES_SURVIVE_RIDE_DELETION is True, "RH-2 open: built as the recommendation"
                deleted = await h.http.post("/api/rider-health/data/delete",
                                            json={"request_id": uuid.uuid4().hex, "data_types": ["workout"]})
                assert deleted.status_code == 200
                assert await h.db[rh.SESSIONS].count_documents({}) == 0
                assert len((await h.http.get("/api/rider-health/ride-entries")).json()["entries"]) == 1
                sid2 = await _saved(h, client_id="client_session_2")
                await _add(h, sid2, "h_rider")
                with patch.object(entries, "ENTRIES_SURVIVE_RIDE_DELETION", False):
                    await h.http.post("/api/rider-health/data/delete",
                                      json={"request_id": uuid.uuid4().hex, "data_types": ["workout"]})
                assert await h.db[entries.COLLECTION].count_documents({}) == 0, "the other answer removes them"
    run(go())


def test_account_deletion_removes_the_riders_entries_and_the_export_carries_them():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await _seed(h)
                sid = await _saved(h)
                await _add(h, sid, "h_mine")
                await h.http.post("/api/rider-health/data/delete",
                                  json={"request_id": uuid.uuid4().hex, "data_types": ["workout"]})
                exported = await rh.export_for_account(h.db, ADULT["id"])
                assert exported and len(exported["ride_entries"]) == 1, "kept entries are the rider's data"
                assert exported["ride_entries"][0]["horse_id"] == "h_mine"
                await rh.purge_for_account(h.db, ADULT["id"], at="2026-10-30T00:00:00+00:00")
                assert await h.db[entries.COLLECTION].count_documents({"rider_user_id": ADULT["id"]}) == 0
    run(go())


def test_legal_holds_and_deletion_bookkeeping_name_the_collection():
    from core import account_lifecycle
    assert account_lifecycle.deletion_rows()[entries.COLLECTION] == ("rider_user_id",)


def test_only_these_files_name_the_collection_so_no_training_reader_or_ai_draft_reads_it():
    """Founder TQ1 and the lead (22 Nov 2026): an entry is never a training session, never counted toward an allowance,
    never in an AI draft or sent to the model provider. Every backend file that names the collection is listed here,
    so a new reader is a deliberate change. The three AI draft builders that read ``training`` are checked by name."""
    allowed = {"core/rider_ride_entries.py", "core/rider_health.py", "core/account_lifecycle.py",
               "routes/rider_health.py", "tests/test_ff48_r005_ride_entries.py",
               "core/horse_merge_registry.py"}   # classifies it for a horse merge (STAYS); reads nothing
    found = set()
    for path in BACKEND.rglob("*.py"):
        rel = path.relative_to(BACKEND).as_posix()
        if ".venv" in rel or "node_modules" in rel:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        if "rider_ride_entries" in text or re.search(r"\bride_entries\b", text):
            found.add(rel)
    assert found <= allowed, sorted(found - allowed)
    for builder in ("core/ai_horse_week.py", "core/ai_lesson_prep.py", "core/ai_owner_update_draft.py"):
        source = (BACKEND / builder).read_text(encoding="utf-8")
        assert "training" in source, f"{builder} still reads the training log"
        assert "rider_ride_entries" not in source and "ride_entries" not in source, builder
