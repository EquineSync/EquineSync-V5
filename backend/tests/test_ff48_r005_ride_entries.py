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


GROOM = {"id": "groom-1", "role": "groom", "barn_id": BARN}
LEGACY_TRAINER = {"id": "trainer-legacy", "role": "trainer", "barn_id": BARN}
# The horses this rider's saved ride may go to, of everything _seed stores at the barn (founder RH-1).
ALLOWED = {"h_mine", "h_lesson", "h_sub_in", "h_swapped", "h_ridden"}


async def _seed(h):
    entries._indexed = False
    await h.db.users.insert_many([dict(OWNER), dict(MANAGER), dict(TRAINER), dict(OTHER_TRAINER), dict(STRANGER),
                                  dict(ELSEWHERE), dict(GROOM), dict(LEGACY_TRAINER)])
    horse = lambda hid, name, **kw: {"id": hid, "barn_id": BARN, "name": name, "owner_user_id": OWNER["id"], **kw}  # noqa: E731
    await h.db.horses.insert_many([
        horse("h_mine", "Juniper", owner_user_id=ADULT["id"], trainer_id=TRAINER["id"],
              trainer_user_id=LEGACY_TRAINER["id"]),
        horse("h_rider", "Copper", rider_user_id=ADULT["id"]),
        horse("h_lesson", "Maple"), horse("h_other_day", "Willow"), horse("h_cancelled", "Hazel"),
        horse("h_sub_out", "Birch"), horse("h_sub_in", "Cedar"), horse("h_booked", "Aspen"), horse("h_swapped", "Rowan"),
        horse("h_ridden", "Elm"), horse("h_deleted", "Fir"), horse("h_no_show", "Larch"), horse("h_late", "Poplar"),
        horse("h_payer", "Spruce"), horse("h_not_mine", "Secret Name"),
        horse("h_merged", "Juniper", owner_user_id=ADULT["id"], lifecycle_state="merged", merged_into_horse_id="h_mine"),
        {"id": "h_away", "barn_id": "barn-other", "name": "Faraway", "owner_user_id": ADULT["id"]},
    ])
    # The rider's own record, through their own student profile; another adult the rider only pays for.
    await h.db.student_profiles.insert_many([{"id": "sp_self", "barn_id": BARN, "linked_user_id": ADULT["id"]},
                                             {"id": "sp_paid", "barn_id": BARN, "linked_user_id": "someone-else"}])
    await h.db.riders.insert_many([
        {"id": "rider_rec_1", "barn_id": BARN, "student_profile_id": "sp_self", "name": "Synthetic Rider"},
        {"id": "rider_paid", "barn_id": BARN, "student_profile_id": "sp_paid", "account_user_id": ADULT["id"],
         "name": "Synthetic Paid-For Rider"},
        {"id": "rider_other", "barn_id": BARN, "name": "Synthetic Other Rider"}])
    day = "2026-10-26T09:30:00-04:00"   # the ride is 14:00Z on 26 Oct: 10:00 in the barn's default zone (EDT)
    lesson = lambda lid, rider, hid, **kw: {"id": lid, "barn_id": BARN, "rider_id": rider, "horse_id": hid,  # noqa: E731
                                            "start_time": day, "status": "scheduled", **kw}
    await h.db.lessons.insert_many([
        lesson("les_1", "rider_rec_1", "h_lesson"),
        lesson("les_2", "rider_rec_1", "h_other_day", start_time="2026-10-27T09:30:00-04:00"),
        lesson("les_3", "rider_rec_1", "h_cancelled", start_time="2026-10-26T15:00:00", status="cancelled"),
        lesson("les_4", "rider_rec_1", "h_sub_out", substitute_rider_id="rider_other"),       # another rode in their place
        lesson("les_5", "rider_other", "h_sub_in", substitute_rider_id="rider_rec_1"),        # they rode in another's place
        lesson("les_6", "rider_rec_1", "h_booked", substitute_horse_id="h_swapped"),          # another horse substituted in
        lesson("les_7", "rider_rec_1", "h_lesson", actual_horse_id="h_ridden", start_time="2026-10-26T14:30:00Z",
               actuals_history=[{"lesson_start_time": "2026-10-26T14:30:00Z", "actual_horse_id": "h_ridden",
                                 "attendance": "attended"}]),
        lesson("les_8", "rider_rec_1", "h_deleted", deleted_at="2026-10-25T00:00:00+00:00"),
        lesson("les_9", "rider_rec_1", "h_no_show", attendance="no_show",
               actuals_history=[{"lesson_start_time": day, "attendance": "no_show"}]),
        lesson("les_10", "rider_rec_1", "h_late", attendance="late_cancel",
               actuals_history=[{"lesson_start_time": day, "attendance": "late_cancel"}]),
        lesson("les_11", "rider_paid", "h_payer"),                                            # the rider only pays for it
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
                                    "duration_seconds", "added_at", "request_ids", "removed_at"}
                text = repr(row)
                for reading in ("heart_rate", "active_energy", "confidence", "apple_watch", "values", "kcal"):
                    assert reading not in text, reading
                # Never a training session, never a lesson (founder TQ1).
                assert await h.db.training.count_documents({}) == 0
                assert await h.db.lessons.count_documents({}) == 11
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


@pytest.mark.parametrize("horse", ["h_mine", "h_rider", "h_lesson", "h_sub_in", "h_swapped", "h_ridden", "h_other_day",
                                   "h_cancelled", "h_sub_out", "h_booked", "h_deleted", "h_no_show", "h_late", "h_payer",
                                   "h_not_mine", "h_merged", "h_away", "h_missing"])
def test_which_horses_a_ride_may_be_added_to(horse):
    """Founder RH-1 (2026-11-22T10:56:46Z): "RH-1 a horse they own, lease, or rode in a lesson that day". Lessons
    follow substitutions and the horse actually ridden, never a cancelled, deleted, no-show or late-cancelled one.
    Never a horse they are only the assigned rider of (h_rider), one they only pay for a rider on, a merged profile, or
    one in another barn. A refused horse is answered alike, naming nothing."""
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await _seed(h)
                sid = await _saved(h)
                r = await _add(h, sid, horse)
                if horse in ALLOWED:
                    assert r.status_code == 200, r.text
                else:
                    assert r.status_code == 404, r.text
                    assert r.json()["detail"]["code"] == "rider_health_horse_unavailable"
                    assert "Secret" not in r.text and "Faraway" not in r.text and "Spruce" not in r.text
                    assert await h.db[entries.COLLECTION].count_documents({}) == 0
                choices = (await h.http.get(f"/api/rider-health/sessions/{sid}/ride-entry-horses")).json()["horses"]
                assert {c["id"] for c in choices} == ALLOWED
    run(go())


def test_a_rescheduled_lesson_reads_attendance_and_the_horse_ridden_for_its_current_start_only():
    """core/lesson_outcome: a move doesn't clear the stored attendance or actual horse; only the actuals recorded for
    the lesson's current start count."""
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await _seed(h)
                old = "2026-10-20T09:30:00-04:00"
                await h.db.lessons.insert_many([
                    {"id": "les_moved_ns", "barn_id": BARN, "rider_id": "rider_rec_1", "horse_id": "h_other_day",
                     "start_time": "2026-10-26T11:00:00-04:00", "status": "scheduled", "attendance": "no_show",
                     "actuals_history": [{"lesson_start_time": old, "attendance": "no_show"}]},
                    {"id": "les_moved_horse", "barn_id": BARN, "rider_id": "rider_rec_1", "horse_id": "h_cancelled",
                     "start_time": "2026-10-26T12:00:00-04:00", "status": "scheduled", "actual_horse_id": "h_not_mine",
                     "actuals_history": [{"lesson_start_time": old, "actual_horse_id": "h_not_mine",
                                          "attendance": "attended"}]}])
                sid = await _saved(h)
                assert (await _add(h, sid, "h_other_day")).status_code == 200, "an old no-show doesn't follow a move"
                assert (await _add(h, sid, "h_cancelled")).status_code == 200, "the booked horse for the new start"
                assert (await _add(h, sid, "h_not_mine")).status_code == 404, "an old occurrence's ridden horse"
    run(go())


def test_an_owner_record_counts_only_for_its_own_people_never_its_paying_account():
    """CodeRabbit on #1641, and founder C27 (2 Nov 2026: "Owners only"): an owner record linked to the rider only as
    the account that pays for it doesn't make the horse theirs."""
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await _seed(h)
                await h.db.owners.insert_many([
                    {"id": "own_self", "barn_id": BARN, "user_id": ADULT["id"], "name": "Synthetic Owner Record"},
                    {"id": "own_paid", "barn_id": BARN, "account_user_id": ADULT["id"], "name": "Synthetic Paid Owner"}])
                await h.db.horses.insert_many([
                    {"id": "h_by_record", "barn_id": BARN, "name": "Holly", "owner_id": "own_self"},
                    {"id": "h_by_payer", "barn_id": BARN, "name": "Ivy", "primary_owner_id": "own_paid"}])
                sid = await _saved(h)
                assert (await _add(h, sid, "h_by_record")).status_code == 200
                refused = await _add(h, sid, "h_by_payer")
                assert refused.status_code == 404 and "Ivy" not in refused.text
    run(go())


def test_a_co_owned_horse_counts_as_their_own():
    """Review at 998542b6: RH-1 "own" includes co-owning, named on the horse or through one of their own owner
    records."""
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await _seed(h)
                await h.db.owners.insert_one({"id": "own_self", "barn_id": BARN, "user_id": ADULT["id"],
                                              "name": "Synthetic Owner Record"})
                await h.db.horses.insert_many([
                    {"id": "h_co_named", "barn_id": BARN, "name": "Thistle",
                     "owner_user_id": OWNER["id"], "owner_user_ids": [OWNER["id"], ADULT["id"]]},
                    {"id": "h_co_record", "barn_id": BARN, "name": "Bramble",
                     "primary_owner_id": "own_other", "secondary_owner_ids": ["own_self"]}])
                sid = await _saved(h)
                assert (await _add(h, sid, "h_co_named")).status_code == 200
                assert (await _add(h, sid, "h_co_record")).status_code == 200
    run(go())


def test_the_owner_record_fields_stay_those_of_ff07_r001():
    """The copied field list must not drift from FF-07-R001's (founder C27)."""
    from core import leasee_grants
    assert entries.OWN_OWNER_RECORD_FIELDS == leasee_grants.RECORD_PEOPLE_FIELDS


def test_a_horse_the_rider_leases_now_may_have_the_ride_added():
    """RH-1 "lease": the lease decides (leasee_grants.leased_horse_ids: an active, unexpired lease), as the owner portal
    reads it. Patched here to the one leased horse; the lease rule itself is leasee_grants' and tested there."""
    async def go():
        from core import leasee_grants
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await _seed(h)
                await h.db.horses.insert_one({"id": "h_leased", "barn_id": BARN, "name": "Laurel",
                                              "owner_user_id": OWNER["id"], "lessee_user_ids": [ADULT["id"]]})
                sid = await _saved(h)
                assert (await _add(h, sid, "h_leased")).status_code == 404, "listed as lessee, but no lease in force"

                async def leased(db, user, now=None):
                    return ["h_leased"] if user.get("id") == ADULT["id"] else []
                with patch.object(leasee_grants, "leased_horse_ids", side_effect=leased):
                    assert (await _add(h, sid, "h_leased")).status_code == 200
    run(go())


def test_the_barn_the_request_is_in_decides_not_the_home_barn():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await _seed(h)
                sid = await _saved(h)
                h.actor = {**ADULT, "barn_id": "barn-other", "home_barn_id": BARN}   # as get_current_user applies it
                away = await _add(h, sid, "h_away")
                assert away.status_code == 200, away.text
                [row] = await h.db[entries.COLLECTION].find({}, {"_id": 0}).to_list(5)
                assert row["barn_id"] == "barn-other"
                assert (await _add(h, sid, "h_mine")).status_code == 404, "a home-barn horse is not in this barn"
    run(go())


def test_the_ride_day_and_a_lessons_day_are_the_barns_not_utcs():
    """Near midnight: 14:00Z on 26 Oct is 04:00 on 27 Oct at a barn on UTC+14."""
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await _seed(h)
                await h.db.barns.insert_one({"id": BARN, "timezone": "Pacific/Kiritimati"})
                await h.db.lessons.delete_many({})
                await h.db.lessons.insert_many([
                    {"id": "les_k1", "barn_id": BARN, "rider_id": "rider_rec_1", "horse_id": "h_lesson",
                     "start_time": "2026-10-26T13:30:00Z", "status": "scheduled"},           # 03:30 on the 27th there
                    {"id": "les_k2", "barn_id": BARN, "rider_id": "rider_rec_1", "horse_id": "h_other_day",
                     "start_time": "2026-10-26T15:00:00", "status": "scheduled"}])           # barn-local 26th
                sid = await _saved(h)
                r = await _add(h, sid, "h_lesson")
                assert r.status_code == 200, r.text
                assert r.json()["entry"]["ride_date"] == "2026-10-27"
                assert (await _add(h, sid, "h_other_day")).status_code == 404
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
                reused = await _add(h, sid, "h_lesson", "entry_req_0001")
                assert reused.status_code == 409 and reused.json()["detail"]["code"] == "rider_health_request_conflict"
                other = await _add(h, sid, "h_lesson", "entry_req_0003")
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
                await _add(h, sid, "h_lesson")
                for reader, horse in ((MANAGER, "h_mine"), (GROOM, "h_mine"), (TRAINER, "h_mine"),
                                      (LEGACY_TRAINER, "h_mine"), (ADULT, "h_mine"), (OWNER, "h_lesson")):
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
                assert entries.ENTRIES_SURVIVE_RIDE_DELETION is True, "founder RH-2: the entry stays"
                deleted = await h.http.post("/api/rider-health/data/delete",
                                            json={"request_id": uuid.uuid4().hex, "data_types": ["workout"]})
                assert deleted.status_code == 200
                assert await h.db[rh.SESSIONS].count_documents({}) == 0
                assert len((await h.http.get("/api/rider-health/ride-entries")).json()["entries"]) == 1
                sid2 = await _saved(h, client_id="client_session_2")
                await _add(h, sid2, "h_lesson")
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


def test_a_deleted_riders_entries_leave_the_horse_log_while_their_removal_is_pending():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await _seed(h)
                sid = await _saved(h)
                await _add(h, sid, "h_mine")
                await h.db.users.update_one({"id": ADULT["id"]}, {"$set": {"account_status": "deleted"}})
                await _as(h, MANAGER)
                assert (await h.http.get("/api/rider-health/horses/h_mine/ride-entries")).json()["entries"] == []
    run(go())


def test_adding_again_after_saving_the_ride_again_brings_the_entry_up_to_date():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await _seed(h)
                sid = await _saved(h)
                first = (await _add(h, sid, "h_mine")).json()["entry"]
                assert first["duration_seconds"] == 3600
                await h.http.post(f"/api/rider-health/sessions/{sid}/corrections", json={
                    "request_id": "correction_0002", "target": "session", "segment_id": None,
                    "started_at": START, "ended_at": "2026-10-26T14:56:00+00:00", "reason": "Stopped late"})
                draft = (await h.http.get(f"/api/rider-health/sessions/{sid}/ride-draft")).json()["draft"]
                await h.http.post(f"/api/rider-health/sessions/{sid}/ride-draft/confirm",
                                  json={"request_id": uuid.uuid4().hex, "version": draft["version"]})
                again = (await _add(h, sid, "h_mine")).json()["entry"]
                assert again["id"] == first["id"] and again["duration_seconds"] == 3360
                assert await h.db[entries.COLLECTION].count_documents({}) == 1
    run(go())


def test_a_ride_whose_save_is_still_being_checked_cannot_be_added_yet():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await _seed(h)
                sid = await _saved(h)
                await h.db[rh.SESSIONS].update_one({"id": sid}, {"$set": {"confirmed_ride.consent_checked": False}})
                r = await _add(h, sid, "h_mine")
                assert r.status_code == 409 and r.json()["detail"]["code"] == "rider_health_ride_saving"
                assert await h.db[entries.COLLECTION].count_documents({}) == 0
    run(go())


def test_every_request_id_that_reached_an_entry_replays_as_it_answered_and_is_audited_once():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await _seed(h)
                sid = await _saved(h)
                first = await _add(h, sid, "h_mine", "entry_req_0101")
                second = await _add(h, sid, "h_mine", "entry_req_0102")   # the once-per-ride branch
                assert second.json()["entry"]["id"] == first.json()["entry"]["id"]
                await h.grant("workout", action="revoke", version=None)
                replay = await _add(h, sid, "h_mine", "entry_req_0102")
                assert replay.status_code == 200 and replay.json()["entry"]["id"] == first.json()["entry"]["id"]
                assert await h.db.audit_log.count_documents({"action": "rider_health.ride_entry.add"}) == 2, \
                    "one per write that changed something; the replay adds none"
    run(go())


def test_concurrent_requests_with_one_id_answer_as_one_and_never_500():
    async def go():
        import asyncio
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await _seed(h)
                sid = await _saved(h)
                await entries.ensure_indexes(h.db)
                same = await asyncio.gather(*[_add(h, sid, "h_mine", "entry_req_0201") for _ in range(4)])
                assert {r.status_code for r in same} == {200}
                assert len({r.json()["entry"]["id"] for r in same}) == 1
                assert await h.db.audit_log.count_documents({"action": "rider_health.ride_entry.add"}) == 1
                split = await asyncio.gather(_add(h, sid, "h_lesson", "entry_req_0202"), _add(h, sid, "h_sub_in", "entry_req_0202"))
                assert sorted(r.status_code for r in split) == [200, 409], [r.text for r in split]
                assert await h.db[entries.COLLECTION].count_documents({}) == 2
    run(go())


def test_a_legal_hold_keeps_a_deleted_accounts_entries_until_it_lifts():
    async def go():
        from datetime import datetime, timezone

        from core import account_lifecycle as lifecycle
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await _seed(h)
                sid = await _saved(h)
                await _add(h, sid, "h_mine")
                await h.db[rh.SESSIONS].delete_many({})
                await h.db[rh.SAMPLES].delete_many({})
                await h.db.users.update_one({"id": ADULT["id"]}, {"$set": {"account_status": "deleted"}})

                async def held(db, row, *, collections):
                    return [{"id": "hold_x"}] if entries.COLLECTION in list(collections) else []
                with patch.object(lifecycle, "_all_active_holds", return_value=[{"id": "hold_x"}]), \
                        patch.object(lifecycle, "deletion_holds", side_effect=held):
                    await lifecycle.retry_rider_health_purges(h.db, now=datetime(2026, 11, 1, tzinfo=timezone.utc))
                assert await h.db[entries.COLLECTION].count_documents({}) == 1, "held: kept"
    run(go())


def test_the_hourly_purge_retry_removes_a_deleted_accounts_entries_and_asks_about_holds_for_them():
    async def go():
        from datetime import datetime, timezone

        from core import account_lifecycle as lifecycle
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await _seed(h)
                sid = await _saved(h)
                await _add(h, sid, "h_mine")
                await h.db[rh.SESSIONS].delete_many({})
                await h.db[rh.SAMPLES].delete_many({})
                await h.db.users.update_one({"id": ADULT["id"]}, {"$set": {"account_status": "deleted"}})
                asked = []

                async def holds(db, row, *, collections):
                    asked.append(list(collections))
                    return []
                with patch.object(lifecycle, "_all_active_holds", return_value=[{"id": "hold_x"}]), \
                        patch.object(lifecycle, "deletion_holds", side_effect=holds):
                    counts = await lifecycle.retry_rider_health_purges(h.db, now=datetime(2026, 11, 1, tzinfo=timezone.utc))
                assert counts["due"] == 1, counts
                assert any(entries.COLLECTION in names for names in asked)
                assert await h.db[entries.COLLECTION].count_documents({}) == 0
    run(go())


def test_a_capped_export_says_it_is_not_complete():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await _seed(h)
                sid = await _saved(h)
                await _add(h, sid, "h_mine")
                await _add(h, sid, "h_lesson")
                with patch.object(entries, "EXPORT_LIMIT", 1):
                    out = await rh.export_for_account(h.db, ADULT["id"])
                assert len(out["ride_entries"]) == 1 and out["complete"] is False
    run(go())


def test_a_horse_merge_leaves_entries_on_the_old_profile_and_tells_the_person_merging():
    """HLC (22 Nov 2026): past rides stay, like past training, and are named on the merge preview as staying."""
    from core import horse_merge_registry as registry
    assert entries.COLLECTION in registry.STAYS and entries.COLLECTION not in registry.MOVES
    assert registry.SHOWN_STAYING[entries.COLLECTION] == "horse_id"


def test_the_merge_preview_counts_entries_as_the_log_shows_them():
    """CodeRabbit on #1641: the person merging is told how many entries stay, never counting a removed entry or a
    deleted rider's, which the log shows to no one."""
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await _seed(h)
                sid = await _saved(h)
                eid = (await _add(h, sid, "h_mine")).json()["entry"]["id"]
                await _add(h, sid, "h_lesson")
                assert await entries.count_on_log(h.db, BARN, "h_mine") == 1
                await h.http.post(f"/api/rider-health/ride-entries/{eid}/remove", json={})
                assert await entries.count_on_log(h.db, BARN, "h_mine") == 0, "a removed entry"
                assert await entries.count_on_log(h.db, BARN, "h_lesson") == 1
                await h.db.users.update_one({"id": ADULT["id"]}, {"$set": {"account_status": "deleted"}})
                assert await entries.count_on_log(h.db, BARN, "h_lesson") == 0, "a deleted rider's"
    run(go())


def test_the_merge_preview_itself_names_the_entries_staying_as_the_log_shows_them():
    """Review at d66285c7: the preview the person merging reads, not only the count beneath it, names the entries
    staying on the old profile, and a removed one is not among them."""
    from core import horse_merge_preview

    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await _seed(h)
                sid = await _saved(h)
                eid = (await _add(h, sid, "h_mine")).json()["entry"]["id"]
                source = await h.db.horses.find_one({"id": "h_mine"}, {"_id": 0})
                target = await h.db.horses.find_one({"id": "h_lesson"}, {"_id": 0})
                picture = await horse_merge_preview.build(h.db, target=target, source=source)
                assert picture["stays"].get(entries.COLLECTION) == 1
                await h.http.post(f"/api/rider-health/ride-entries/{eid}/remove", json={})
                picture = await horse_merge_preview.build(h.db, target=target, source=source)
                assert entries.COLLECTION not in picture["stays"], "a removed entry is shown to no one"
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
               "core/horse_merge_registry.py",   # classifies it for a horse merge (STAYS); reads nothing
               "core/horse_merge_preview.py",    # counts staying entries for the person merging, as the log shows them
               "core/training_program_week.py",  # FF-13-R002 C2: a ride's day and length on a program week, log readers only
               "tests/test_training_program_week_rides.py",  # FF-13-R002 C2: seeds entries for the week's ride tests
               "tests/test_student_reach_guard.py"}  # lists a function of core/rider_ride_entries.py; reads nothing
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
