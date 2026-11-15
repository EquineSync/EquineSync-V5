"""FF-48-R005 PR A: the rider's corrections, what the device reported it may read, reading confidence, and a ride
draft built in code (lead, 15 Nov 2026: readings never go to a model provider). Dormant behind
AI_FEATURES=rider_health. Real local Mongo (INPUT_RECOVERY_TEST_MONGO_URL), as test_rider_health.py. Synthetic only.
"""
import uuid
from pathlib import Path
from unittest.mock import patch

from core import rider_health as rh
from test_rider_health import ADULT, ON, Harness, hr, pytestmark, run  # noqa: F401

START, END = "2026-10-26T14:00:00+00:00", "2026-10-26T15:00:00+00:00"


async def _ride(h, *, close=True, client_id="client_session_1"):
    """A consented session with two segments (a pause between them) and heart-rate and energy readings."""
    for t in ("workout", "heart_rate", "active_energy"):
        assert (await h.grant(t)).status_code == 200
    sid = (await h.session(client_id)).json()["session"]["id"]
    await h.segment(sid, "segment_0001", START, "2026-10-26T14:20:00+00:00", "complete")
    await h.segment(sid, "segment_0002", "2026-10-26T14:30:00+00:00", "2026-10-26T14:55:00+00:00", "complete")
    rows = [hr("hk_hr_0001", 110, "2026-10-26T14:05:00+00:00"), hr("hk_hr_0002", 140, "2026-10-26T14:10:00+00:00"),
            {**hr("hk_en_0001", 50, "2026-10-26T14:06:00+00:00", "active_energy", "kcal"), "confidence": 0.8}]
    assert (await h.samples(sid, "segment_0001", rows)).status_code == 200
    if close:
        assert (await h.http.post(f"/api/rider-health/sessions/{sid}/close", json={"ended_at": END})).status_code == 200
    return sid


def _correct(h, sid, request_id="correction_0001", target="session", segment_id=None,
             started_at="2026-10-26T13:59:00+00:00", ended_at="2026-10-26T14:58:00+00:00", reason="Started early"):
    return h.http.post(f"/api/rider-health/sessions/{sid}/corrections", json={
        "request_id": request_id, "target": target, "segment_id": segment_id, "started_at": started_at,
        "ended_at": ended_at, "reason": reason})


def test_switch_off_the_new_routes_answer_not_found():
    async def go():
        with patch.dict("os.environ", {"AI_FEATURES": ""}):
            async with Harness() as h:
                for method, path in (("POST", "/sessions/rhs_x/corrections"),
                                     ("POST", "/sessions/rhs_x/source-permissions"),
                                     ("GET", "/sessions/rhs_x/ride-draft"),
                                     ("POST", "/sessions/rhs_x/ride-draft/confirm")):
                    r = await h.http.request(method, "/api/rider-health" + path, json={})
                    assert r.status_code == 404, path
                assert await h.db.list_collection_names() == ["users"], "nothing stored with the switch off"
    run(go())


def test_a_correction_keeps_the_recorded_times_and_says_who_when_and_why():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                sid = await _ride(h, close=False)
                still_open = await _correct(h, sid)
                assert still_open.status_code == 409
                assert still_open.json()["detail"]["code"] == "rider_health_session_open"
                await h.http.post(f"/api/rider-health/sessions/{sid}/close", json={"ended_at": END})
                done = await _correct(h, sid)
                assert done.status_code == 200, done.text
                session = done.json()["session"]
                assert (session["started_at"], session["ended_at"]) == (START, END), "the recorded times stay"
                assert (session["effective"]["started_at"], session["effective"]["ended_at"]) == (
                    "2026-10-26T13:59:00+00:00", "2026-10-26T14:58:00+00:00")
                [c] = session["corrections"]
                assert c["before"] == {"started_at": START, "ended_at": END} and c["reason"] == "Started early"
                assert c["by_user_id"] == ADULT["id"] and c["created_at"] and session["effective"]["corrected"]
                replay = await _correct(h, sid)
                assert len(replay.json()["session"]["corrections"]) == 1, "a replay adds nothing"
                reused = await _correct(h, sid, reason="Something else")
                assert reused.status_code == 409 and reused.json()["detail"]["code"] == "rider_health_request_conflict"
    run(go())


def test_a_segment_correction_moves_the_pause_and_bad_corrections_are_refused():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                sid = await _ride(h)
                moved = await _correct(h, sid, "correction_seg1", "segment", "segment_0001",
                                       START, "2026-10-26T14:25:00+00:00", "Stopped the watch late")
                eff = moved.json()["session"]["effective"]
                assert eff["missing_segments"] == [{"from": "2026-10-26T14:25:00+00:00",
                                                    "to": "2026-10-26T14:30:00+00:00"}]
                assert moved.json()["session"]["missing_segments"][0]["from"] == "2026-10-26T14:20:00+00:00"
                backwards = await _correct(h, sid, "correction_bad1", ended_at="2026-10-26T13:00:00+00:00")
                assert backwards.status_code == 422
                missing = await _correct(h, sid, "correction_bad2", "segment", "segment_9999")
                assert missing.status_code == 404
                no_reason = await _correct(h, sid, "correction_bad3", reason="")
                assert no_reason.status_code == 422
                no_segment = await _correct(h, sid, "correction_bad4", "segment", None)
                assert no_segment.status_code == 422
    run(go())


def test_a_correction_needs_ride_consent_still_in_force():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                sid = await _ride(h)
                await h.grant("workout", action="revoke", version=None)
                refused = await _correct(h, sid)
                assert refused.status_code == 403
                assert refused.json()["detail"]["code"] == "rider_health_consent_required"
    run(go())


def test_source_permissions_are_appended_and_kept_apart_from_consent():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                sid = await _ride(h)
                url = f"/api/rider-health/sessions/{sid}/source-permissions"
                first = await h.http.post(url, json={"reported_at": START, "statuses": {
                    "heart_rate": "granted", "active_energy": "denied", "workout": "granted"}})
                assert first.status_code == 200, first.text
                again = await h.http.post(url, json={"reported_at": START, "statuses": {
                    "workout": "granted", "active_energy": "denied", "heart_rate": "granted"}})
                assert len(again.json()["session"]["source_permissions"]["reports"]) == 1, "a replay adds nothing"
                later = await h.http.post(url, json={"reported_at": END, "statuses": {"active_energy": "granted"}})
                latest = later.json()["session"]["source_permissions"]["latest"]
                assert latest["active_energy"] == {"status": "granted", "reported_at": END}
                assert latest["heart_rate"]["status"] == "granted"
                listed = (await h.http.get("/api/rider-health/consents")).json()["consents"]
                consents = {c["data_type"]: c["effective"] for c in listed}
                assert consents["active_energy"] is True, "a device permission never changes consent"
                unknown = await h.http.post(url, json={"reported_at": END, "statuses": {"blood_pressure": "granted"}})
                bad = await h.http.post(url, json={"reported_at": END, "statuses": {"heart_rate": "maybe"}})
                assert unknown.status_code == bad.status_code == 422
    run(go())


def test_a_readings_confidence_is_stored_as_reported_and_checked():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                sid = await _ride(h)
                stored = {r["source_sample_id"]: r.get("confidence") for r in
                          await h.db[rh.SAMPLES].find({"user_id": ADULT["id"]}, {"_id": 0}).to_list(10)}
                assert stored == {"hk_hr_0001": None, "hk_hr_0002": None, "hk_en_0001": 0.8}
                too_high = await h.samples(sid, "segment_0001", [{**hr("hk_hr_0003"), "confidence": 1.5}])
                assert too_high.status_code == 422
    run(go())


def test_the_ride_draft_is_built_from_the_corrected_times_and_names_its_sources():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                sid = await _ride(h, close=False)
                early = await h.http.get(f"/api/rider-health/sessions/{sid}/ride-draft")
                assert early.status_code == 409 and early.json()["detail"]["code"] == "rider_health_session_open"
                await h.http.post(f"/api/rider-health/sessions/{sid}/close", json={"ended_at": END})
                await _correct(h, sid)
                before = await h.db[rh.SESSIONS].find_one({"id": sid}, {"_id": 0})
                got = await h.http.get(f"/api/rider-health/sessions/{sid}/ride-draft")
                assert got.status_code == 200, got.text
                draft = got.json()["draft"]
                f = draft["fields"]
                assert f["duration_seconds"]["value"] == 59 * 60 and f["duration_seconds"]["provenance"]["corrected"]
                assert f["moving_seconds"]["value"] == (20 + 25) * 60 and f["pauses"]["value"] == 1
                assert f["heart_rate"]["value"] == {"unit": "count/min", "count": 2, "min": 110, "mean": 125.0,
                                                    "max": 140}
                assert f["heart_rate"]["provenance"] == {
                    "session_id": sid, "device": "apple_watch", "basis": "observation",
                    "segment_ids": ["segment_0001", "segment_0002"], "readings": 2, "readings_cut": False}
                assert f["active_energy"]["value"]["total"] == 50
                assert draft["model_used"] is False and draft["proves_ride_occurred"] is False
                assert draft["basis"] == "observation" and draft["label"] == rh.RIDE_DRAFT_LABEL
                assert draft["training_record_id"] is None and draft["corrections_applied"] == 1
                assert await h.db[rh.SESSIONS].find_one({"id": sid}, {"_id": 0}) == before, "reading it changes nothing"
                h.actor = {"id": "other-adult", "role": "trainer", "barn_id": "barn-r", "minor_status": "adult"}
                other = await h.http.get(f"/api/rider-health/sessions/{sid}/ride-draft")
                assert other.status_code == 404, "only the rider's own session"
    run(go())


def test_corrections_and_permission_reports_go_with_the_export_and_the_account_deletion():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                sid = await _ride(h)
                await _correct(h, sid)
                await h.http.post(f"/api/rider-health/sessions/{sid}/source-permissions",
                                  json={"reported_at": START, "statuses": {"heart_rate": "granted"}})
                version = (await h.http.get(f"/api/rider-health/sessions/{sid}/ride-draft")).json()["draft"]["version"]
                await _confirm(h, sid, version)
                export = await rh.export_for_account(h.db, ADULT["id"])
                [session] = export["sessions"]
                assert len(session["corrections"]) == 1 and len(session["source_permissions"]) == 1
                assert session["confirmed_ride"]["status"] == "confirmed_by_rider"
                stored = await h.db[rh.SESSIONS].find_one({"id": sid}, {"_id": 0})
                assert stored["corrections"] and stored["source_permissions"] and stored["confirmed_ride"], \
                    "the new fields exist before the purge"
                assert await h.db[rh.SAMPLES].count_documents({"user_id": ADULT["id"], "confidence": 0.8}) == 1
                await rh.purge_for_account(h.db, ADULT["id"], at=END)
                assert await h.db[rh.SAMPLES].count_documents({"user_id": ADULT["id"]}) == 0
                assert await h.db[rh.SESSIONS].count_documents({"user_id": ADULT["id"]}) == 0
    run(go())


def _confirm(h, sid, version, request_id="confirm_ride_0001"):
    return h.http.post(f"/api/rider-health/sessions/{sid}/ride-draft/confirm",
                       json={"request_id": request_id, "version": version})


def test_the_rider_confirms_the_draft_they_read_into_their_own_rider_health_only():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                sid = await _ride(h)
                draft = (await h.http.get(f"/api/rider-health/sessions/{sid}/ride-draft")).json()["draft"]
                done = await _confirm(h, sid, draft["version"])
                assert done.status_code == 200, done.text
                body = done.json()
                assert body["label"] == rh.CONFIRMED_RIDE_LABEL == "Saved to your rider health. Only you can see it."
                ride = body["confirmed_ride"]
                assert ride["status"] == "confirmed_by_rider" and ride["confirmed_by_user_id"] == ADULT["id"]
                assert ride["values"] == {k: v["value"] for k, v in draft["fields"].items()}
                assert ride["proves_ride_occurred"] is False and ride["training_record_id"] is None
                assert ride["basis"] == "observation" and ride["confirmed_at"]
                stored = await h.db[rh.SESSIONS].find_one({"id": sid}, {"_id": 0})
                assert stored["confirmed_ride"] == ride
                replay = await _confirm(h, sid, draft["version"])
                assert replay.json()["confirmed_ride"] == ride, "a replay changes nothing"
                reused = await _confirm(h, sid, "0" * 64)
                assert reused.status_code == 409 and reused.json()["detail"]["code"] == "rider_health_request_conflict"
                # Nothing lands anywhere a barn reads: only the rider-health collections and the people seeded.
                names = set(await h.db.list_collection_names())
                assert names <= {"users", rh.CONSENT_EVENTS, rh.CONSENT_STATE, rh.CONSENT_SEQ, rh.SESSIONS, rh.SAMPLES,
                                 "audit_log"}, names
    run(go())


def test_a_late_reading_or_a_correction_after_reading_the_draft_refuses_the_confirmation():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                sid = await _ride(h)
                seen = (await h.http.get(f"/api/rider-health/sessions/{sid}/ride-draft")).json()["draft"]["version"]
                await h.samples(sid, "segment_0002", [hr("hk_hr_late", 150, "2026-10-26T14:40:00+00:00")])
                late = await _confirm(h, sid, seen)
                assert late.status_code == 409 and late.json()["detail"]["code"] == "rider_health_draft_changed"
                seen = (await h.http.get(f"/api/rider-health/sessions/{sid}/ride-draft")).json()["draft"]["version"]
                await _correct(h, sid)
                corrected = await _confirm(h, sid, seen, "confirm_ride_0002")
                assert corrected.status_code == 409
                assert corrected.json()["detail"]["code"] == "rider_health_draft_changed"
                assert (await h.db[rh.SESSIONS].find_one({"id": sid}, {"_id": 0})).get("confirmed_ride") is None
    run(go())


def test_only_the_rider_with_ride_consent_in_force_may_confirm():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                sid = await _ride(h)
                version = (await h.http.get(f"/api/rider-health/sessions/{sid}/ride-draft")).json()["draft"]["version"]
                h.actor = {"id": "other-adult", "role": "trainer", "barn_id": "barn-r", "minor_status": "adult",
                           "birthdate": "1985-01-01"}
                other = await _confirm(h, sid, version)
                assert other.status_code == 404
                h.actor = dict(ADULT)
                await h.grant("workout", action="revoke", version=None)
                revoked = await _confirm(h, sid, version)
                assert revoked.status_code == 403
                assert (await h.db[rh.SESSIONS].find_one({"id": sid}, {"_id": 0})).get("confirmed_ride") is None
    run(go())


def test_a_correction_stays_inside_the_session_and_off_the_other_segments():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                sid = await _ride(h)
                for request_id, target, seg, start, end in (
                        ("bounds_0001", "session", None, "2026-10-26T14:05:00+00:00", END),  # cuts off segment 1
                        ("bounds_0002", "segment", "segment_0001", START, "2026-10-26T14:35:00+00:00"),  # overlaps 2
                        ("bounds_0003", "segment", "segment_0002", "2026-10-26T14:30:00+00:00",
                         "2026-10-26T15:10:00+00:00")):  # past the session's end
                    r = await _correct(h, sid, request_id, target, seg, start, end)
                    assert r.status_code == 422, request_id
                    assert r.json()["detail"]["code"] == "rider_health_correction_out_of_bounds"
    run(go())


def test_a_replay_after_a_revoke_answers_the_original_and_new_writes_are_refused():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                sid = await _ride(h)
                first = await _correct(h, sid)
                url = f"/api/rider-health/sessions/{sid}/source-permissions"
                report = {"reported_at": START, "statuses": {"heart_rate": "granted"}}
                assert (await h.http.post(url, json=report)).status_code == 200
                await h.grant("workout", action="revoke", version=None)
                replayed = await _correct(h, sid)
                assert replayed.status_code == 200
                assert replayed.json()["session"]["corrections"] == first.json()["session"]["corrections"]
                assert (await h.http.post(url, json=report)).status_code == 200, "a replay answers as before"
                new = await h.http.post(url, json={"reported_at": END, "statuses": {"heart_rate": "denied"}})
                assert new.status_code == 403 and new.json()["detail"]["code"] == "rider_health_consent_required"
    run(go())


def test_a_minor_or_an_inactive_account_cannot_make_the_new_writes():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                sid = await _ride(h)
                version = (await h.http.get(f"/api/rider-health/sessions/{sid}/ride-draft")).json()["draft"]["version"]
                for change in ({"minor_status": "minor_13_to_17", "birthdate": "2012-01-01"},
                               {"account_status": "suspended"}):
                    await h.db.users.update_one({"id": ADULT["id"]}, {"$set": change})
                    assert (await _correct(h, sid, "minor_0001")).status_code == 403
                    perm = await h.http.post(f"/api/rider-health/sessions/{sid}/source-permissions",
                                             json={"reported_at": END, "statuses": {"heart_rate": "granted"}})
                    assert perm.status_code == 403
                    assert (await _confirm(h, sid, version, "minor_conf_01")).status_code == 403
                    await h.db.users.update_one({"id": ADULT["id"]}, {
                        "$set": {"minor_status": "adult", "birthdate": ADULT["birthdate"]},
                        "$unset": {"account_status": ""}})
                stored = await h.db[rh.SESSIONS].find_one({"id": sid}, {"_id": 0})
                assert not stored.get("corrections") and not stored.get("confirmed_ride")
    run(go())


def test_a_permission_report_during_a_ride_never_makes_a_segment_write_retry():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                sid = await _ride(h, close=False)
                before = (await h.db[rh.SESSIONS].find_one({"id": sid}))["updated_at"]
                await h.http.post(f"/api/rider-health/sessions/{sid}/source-permissions",
                                  json={"reported_at": START, "statuses": {"heart_rate": "granted"}})
                assert (await h.db[rh.SESSIONS].find_one({"id": sid}))["updated_at"] == before
                seg = await h.segment(sid, "segment_0003", "2026-10-26T14:56:00+00:00")
                assert seg.status_code == 200
    run(go())


def test_deleting_one_reading_type_takes_it_out_of_a_confirmed_ride_too():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                sid = await _ride(h)
                version = (await h.http.get(f"/api/rider-health/sessions/{sid}/ride-draft")).json()["draft"]["version"]
                await _confirm(h, sid, version)
                r = await h.http.post("/api/rider-health/data/delete",
                                      json={"request_id": "delete_hr_0001", "data_types": ["heart_rate"]})
                assert r.status_code == 200, r.text
                values = (await h.db[rh.SESSIONS].find_one({"id": sid}))["confirmed_ride"]["values"]
                assert "heart_rate" not in values and "active_energy" in values
                export = await rh.export_for_account(h.db, ADULT["id"])
                assert "heart_rate" not in export["sessions"][0]["confirmed_ride"]["values"]
    run(go())


def test_a_confirmation_leaves_out_a_type_whose_consent_was_revoked():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                sid = await _ride(h)
                await h.grant("heart_rate", action="revoke", version=None)
                version = (await h.http.get(f"/api/rider-health/sessions/{sid}/ride-draft")).json()["draft"]["version"]
                ride = (await _confirm(h, sid, version)).json()["confirmed_ride"]
                assert "heart_rate" not in ride["values"] and ride["left_out"] == ["heart_rate"]
                assert "active_energy" in ride["values"]
    run(go())


def test_a_correction_after_confirming_sets_corrected_since_confirmed():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                sid = await _ride(h)
                version = (await h.http.get(f"/api/rider-health/sessions/{sid}/ride-draft")).json()["draft"]["version"]
                await _confirm(h, sid, version)
                got = (await h.http.get(f"/api/rider-health/sessions/{sid}")).json()["session"]
                assert got["corrected_since_confirmed"] is False
                later = (await _correct(h, sid)).json()["session"]
                assert later["corrected_since_confirmed"] is True
    run(go())


def test_a_resend_with_a_different_confidence_is_a_conflict_not_a_duplicate():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                sid = await _ride(h)
                again = await h.samples(sid, "segment_0001", [
                    {**hr("hk_en_0001", 50, "2026-10-26T14:06:00+00:00", "active_energy", "kcal"), "confidence": 0.3}])
                assert again.json()["duplicates"] == 0 and again.json()["conflicts"] == ["hk_en_0001"]
                readings = (await h.http.get(f"/api/rider-health/sessions/{sid}/readings")).json()
                energy = readings["session"]["segments"][0]["readings"]["active_energy"]
                assert energy[0]["confidence"] == 0.8, "shown with the reading, never overwritten"
    run(go())


def _interleave(monkeypatch, action):
    """Run ``action`` right after confirm_ride's own consent read (the second call: ride_draft's readings read is the
    first) and before its write: the window the lead's review found (15 Nov 2026)."""
    original, calls = rh.consent_states, []

    async def wrapped(db, user_id):
        result = await original(db, user_id)
        calls.append(True)
        if len(calls) == 2:
            await action()
        return result
    monkeypatch.setattr(rh, "consent_states", wrapped)


def test_a_deletion_landing_during_a_confirmation_leaves_no_figures_anywhere(monkeypatch):
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                sid = await _ride(h)
                version = (await h.http.get(f"/api/rider-health/sessions/{sid}/ride-draft")).json()["draft"]["version"]
                me = await rh.own_account(h.db, ADULT)

                async def delete_heart_rate():
                    await rh.delete_data(h.db, me, request_id="race_delete_hr1", data_types=["heart_rate"])
                _interleave(monkeypatch, delete_heart_rate)
                ride = (await _confirm(h, sid, version)).json()["confirmed_ride"]
                assert "heart_rate" not in ride["values"] and "heart_rate" in ride["left_out"]
                stored = (await h.db[rh.SESSIONS].find_one({"id": sid}))["confirmed_ride"]
                assert "heart_rate" not in stored["values"] and "active_energy" in stored["values"]
                export = await rh.export_for_account(h.db, ADULT["id"])
                assert "heart_rate" not in export["sessions"][0]["confirmed_ride"]["values"]
    run(go())


def test_a_revoke_landing_during_a_confirmation_takes_its_type_back_out(monkeypatch):
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                sid = await _ride(h)
                version = (await h.http.get(f"/api/rider-health/sessions/{sid}/ride-draft")).json()["draft"]["version"]

                async def revoke_energy():
                    await h.grant("active_energy", action="revoke", version=None)
                _interleave(monkeypatch, revoke_energy)
                ride = (await _confirm(h, sid, version)).json()["confirmed_ride"]
                assert "active_energy" not in ride["values"] and ride["left_out"] == ["active_energy"]
                assert "heart_rate" in ride["values"]
    run(go())


def test_a_correction_between_the_draft_read_and_the_write_refuses_the_confirmation(monkeypatch):
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                sid = await _ride(h)
                version = (await h.http.get(f"/api/rider-health/sessions/{sid}/ride-draft")).json()["draft"]["version"]

                async def correct():
                    assert (await _correct(h, sid, "race_correction")).status_code == 200
                _interleave(monkeypatch, correct)
                refused = await _confirm(h, sid, version)
                assert refused.status_code == 409 and refused.json()["detail"]["code"] == "rider_health_draft_changed"
                assert (await h.db[rh.SESSIONS].find_one({"id": sid})).get("confirmed_ride") is None
    run(go())


def test_a_revoke_after_confirming_keeps_the_figures_until_the_rider_deletes_that_type():
    # Lead, 15 Nov 2026: revoking stops new copies; confirmed figures follow the raw readings and go when deleted.
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                sid = await _ride(h)
                version = (await h.http.get(f"/api/rider-health/sessions/{sid}/ride-draft")).json()["draft"]["version"]
                await _confirm(h, sid, version)
                await h.grant("heart_rate", action="revoke", version=None)
                kept = (await h.db[rh.SESSIONS].find_one({"id": sid}))["confirmed_ride"]["values"]
                assert "heart_rate" in kept
                replay = (await _confirm(h, sid, version)).json()["confirmed_ride"]
                assert "heart_rate" in replay["values"], "a replay of a checked confirmation keeps the figures"
                export = await rh.export_for_account(h.db, ADULT["id"])
                assert "heart_rate" in export["sessions"][0]["confirmed_ride"]["values"]
                await h.http.post("/api/rider-health/data/delete",
                                  json={"request_id": "after_revoke_del", "data_types": ["heart_rate"]})
                assert "heart_rate" not in (await h.db[rh.SESSIONS].find_one({"id": sid}))["confirmed_ride"]["values"]
                export = await rh.export_for_account(h.db, ADULT["id"])
                assert "heart_rate" not in export["sessions"][0]["confirmed_ride"]["values"]
                assert await h.db[rh.SAMPLES].count_documents({"user_id": ADULT["id"], "data_type": "heart_rate"}) == 0
    run(go())


def test_another_rider_cannot_correct_or_report_on_a_session_that_is_not_theirs():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                sid = await _ride(h)
                before = await h.db[rh.SESSIONS].find_one({"id": sid}, {"_id": 0})
                h.actor = {"id": "other-adult", "role": "trainer", "barn_id": "barn-r", "minor_status": "adult",
                           "birthdate": "1985-01-01"}
                for t in ("workout",):
                    assert (await h.grant(t)).status_code == 200
                assert (await _correct(h, sid, "other_correct_1")).status_code == 404
                perm = await h.http.post(f"/api/rider-health/sessions/{sid}/source-permissions",
                                         json={"reported_at": END, "statuses": {"heart_rate": "granted"}})
                assert perm.status_code == 404
                assert await h.db[rh.SESSIONS].find_one({"id": sid}, {"_id": 0}) == before
    run(go())


def _on_call(monkeypatch, actions):
    """Wrap rh.consent_states: before returning call N, run actions[N] (an awaitable factory); a factory may raise.
    Calls made by an action itself (a revoke answers with the consent states) are not counted."""
    original, calls, busy = rh.consent_states, [], []

    async def wrapped(db, user_id):
        result = await original(db, user_id)
        if busy:
            return result
        calls.append(True)
        action = actions.get(len(calls))
        if action:
            busy.append(True)
            try:
                await action()
            finally:
                busy.clear()
        return result
    monkeypatch.setattr(rh, "consent_states", wrapped)
    return lambda: monkeypatch.setattr(rh, "consent_states", original)


def test_a_failure_between_the_write_and_its_recheck_is_repaired_by_the_replay(monkeypatch):
    # Lead's review (15 Nov 2026): a deletion lands after the confirmation's consent read, then the process fails
    # before the recheck. The figures are written; the exact replay must take them back.
    import pytest

    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                sid = await _ride(h)
                version = (await h.http.get(f"/api/rider-health/sessions/{sid}/ride-draft")).json()["draft"]["version"]
                me = await rh.own_account(h.db, ADULT)

                async def delete_heart_rate():
                    await rh.delete_data(h.db, me, request_id="crash_delete_hr", data_types=["heart_rate"])

                async def crash():
                    raise RuntimeError("synthetic failure before the recheck")
                restore = _on_call(monkeypatch, {2: delete_heart_rate, 3: crash})
                with pytest.raises(RuntimeError):
                    await _confirm(h, sid, version)
                stored = (await h.db[rh.SESSIONS].find_one({"id": sid}))["confirmed_ride"]["values"]
                assert "heart_rate" in stored, "the failure left the deleted figures written"
                assert await rh._holds_data(h.db, ADULT["id"], "heart_rate"), "so the type is still stored"
                restore()
                again = await _confirm(h, sid, version)
                assert again.status_code == 200, again.text
                ride = again.json()["confirmed_ride"]
                assert "heart_rate" not in ride["values"] and "heart_rate" in ride["left_out"]
                export = await rh.export_for_account(h.db, ADULT["id"])
                assert "heart_rate" not in export["sessions"][0]["confirmed_ride"]["values"]
                assert not await rh._holds_data(h.db, ADULT["id"], "heart_rate")
    run(go())


def test_confirmed_figures_count_as_stored_for_the_ledgers_retention_clock():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                sid = await _ride(h)
                await h.db[rh.SAMPLES].delete_many({"user_id": ADULT["id"], "data_type": "heart_rate"})
                assert not await rh._holds_data(h.db, ADULT["id"], "heart_rate")
                await h.db[rh.SESSIONS].update_one({"id": sid}, {"$set": {"confirmed_ride": {
                    "request_id": "seeded_conf_01", "values": {"heart_rate": {"count": 2}}}}})
                assert await rh._holds_data(h.db, ADULT["id"], "heart_rate")
    run(go())


def test_a_ride_deleted_while_being_saved_answers_410_not_a_saved_ride(monkeypatch):
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                sid = await _ride(h)
                version = (await h.http.get(f"/api/rider-health/sessions/{sid}/ride-draft")).json()["draft"]["version"]
                me = await rh.own_account(h.db, ADULT)

                async def delete_rides():
                    await rh.delete_data(h.db, me, request_id="race_delete_wk1", data_types=["workout"])
                _on_call(monkeypatch, {3: delete_rides})
                gone = await _confirm(h, sid, version)
                assert gone.status_code == 410 and gone.json()["detail"]["code"] == "rider_health_session_deleted"
                assert await h.db[rh.SESSIONS].count_documents({"user_id": ADULT["id"]}) == 0
    run(go())


def test_a_type_revoked_before_the_confirmation_is_never_written_even_if_the_recheck_never_runs(monkeypatch):
    # Mutant M03 (15 Nov 2026): the post-write recheck hid a missing pre-write consent filter. With a failure before
    # the recheck, only the filter keeps a revoked type's figures from being written at all.
    import pytest

    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                sid = await _ride(h)
                await h.grant("heart_rate", action="revoke", version=None)
                version = (await h.http.get(f"/api/rider-health/sessions/{sid}/ride-draft")).json()["draft"]["version"]

                async def crash():
                    raise RuntimeError("synthetic failure before the recheck")
                _on_call(monkeypatch, {3: crash})
                with pytest.raises(RuntimeError):
                    await _confirm(h, sid, version)
                stored = (await h.db[rh.SESSIONS].find_one({"id": sid}))["confirmed_ride"]
                assert "heart_rate" not in stored["values"] and stored["left_out"] == ["heart_rate"]
    run(go())


def test_ride_consent_withdrawn_during_a_confirmation_keeps_nothing_of_it(monkeypatch):
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                sid = await _ride(h)
                version = (await h.http.get(f"/api/rider-health/sessions/{sid}/ride-draft")).json()["draft"]["version"]

                async def revoke_rides():
                    await h.grant("workout", action="revoke", version=None)
                _on_call(monkeypatch, {2: revoke_rides})
                refused = await _confirm(h, sid, version)
                assert refused.status_code == 403
                assert refused.json()["detail"]["code"] == "rider_health_consent_required"
                assert (await h.db[rh.SESSIONS].find_one({"id": sid})).get("confirmed_ride") is None
    run(go())


def test_a_replay_finishes_a_recheck_that_failed_after_a_revoke(monkeypatch):
    # CodeRabbit, 15 Nov 2026: a type revoked just before the write, then the recheck's consent read fails. The
    # confirmation stays unchecked, so its replay finishes the consent part too.
    import pytest

    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                sid = await _ride(h)
                version = (await h.http.get(f"/api/rider-health/sessions/{sid}/ride-draft")).json()["draft"]["version"]

                async def revoke_energy():
                    await h.grant("active_energy", action="revoke", version=None)

                async def crash():
                    raise RuntimeError("synthetic failure at the recheck")
                restore = _on_call(monkeypatch, {2: revoke_energy, 3: crash})
                with pytest.raises(RuntimeError):
                    await _confirm(h, sid, version)
                stored = (await h.db[rh.SESSIONS].find_one({"id": sid}))["confirmed_ride"]
                assert "active_energy" in stored["values"] and stored["consent_checked"] is False
                restore()
                ride = (await _confirm(h, sid, version)).json()["confirmed_ride"]
                assert "active_energy" not in ride["values"] and "active_energy" in ride["left_out"]
                assert ride["consent_checked"] is True and "heart_rate" in ride["values"]
    run(go())


def test_a_replay_that_takes_back_the_last_figures_restamps_a_replaced_grant(monkeypatch):
    # CodeRabbit, 15 Nov 2026: readings deleted, a failure before the recheck leaves the figures, then the rider
    # revokes (the grant is replaced but still relied on, by the figures). The replay removes the figures, so the
    # replaced grant must start its retention count then, not wait for the next consent change.
    import pytest

    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                sid = await _ride(h)
                version = (await h.http.get(f"/api/rider-health/sessions/{sid}/ride-draft")).json()["draft"]["version"]
                me = await rh.own_account(h.db, ADULT)

                async def delete_heart_rate():
                    await rh.delete_data(h.db, me, request_id="stamp_delete_hr", data_types=["heart_rate"])

                async def crash():
                    raise RuntimeError("synthetic failure at the recheck")
                restore = _on_call(monkeypatch, {2: delete_heart_rate, 3: crash})
                with pytest.raises(RuntimeError):
                    await _confirm(h, sid, version)
                restore()
                await h.grant("heart_rate", action="revoke", version=None)
                grant = await h.db[rh.CONSENT_EVENTS].find_one(
                    {"subject_user_id": ADULT["id"], "data_type": "heart_rate", "action": "grant"})
                assert "retention_from" not in grant, "still relied on by the stored figures"
                await _confirm(h, sid, version)
                grant = await h.db[rh.CONSENT_EVENTS].find_one({"id": grant["id"]})
                assert grant.get("retention_from"), "the last figures went with the replay, so it counts down now"
    run(go())


async def _crashed_after_deleting_heart_rate(h, monkeypatch, sid, version):
    """A confirmation whose readings were deleted after its consent read, then a failure before the recheck: the
    figures are stored and the confirmation is unchecked."""
    import pytest
    me = await rh.own_account(h.db, ADULT)

    async def delete_heart_rate():
        await rh.delete_data(h.db, me, request_id="fu_delete_hr_01", data_types=["heart_rate"])

    async def crash():
        raise RuntimeError("synthetic failure at the recheck")
    restore = _on_call(monkeypatch, {2: delete_heart_rate, 3: crash})
    with pytest.raises(RuntimeError):
        await _confirm(h, sid, version)
    restore()
    stored = (await h.db[rh.SESSIONS].find_one({"id": sid}))["confirmed_ride"]
    assert "heart_rate" in stored["values"] and stored["consent_checked"] is False


def test_a_late_second_recheck_never_applies_a_revoke_made_after_the_first_finished(monkeypatch):
    # CodeRabbit, 15 Nov 2026: two replays of one unchecked confirmation. The first finishes the check; the rider
    # then revokes energy; the second, already inside _finish_check, must not take the confirmed energy figures back.
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                sid = await _ride(h)
                version = (await h.http.get(f"/api/rider-health/sessions/{sid}/ride-draft")).json()["draft"]["version"]
                await _crashed_after_deleting_heart_rate(h, monkeypatch, sid, version)
                first = (await _confirm(h, sid, version)).json()["confirmed_ride"]
                assert first["consent_checked"] is True and "active_energy" in first["values"]
                await h.grant("active_energy", action="revoke", version=None)
                me = await rh.own_account(h.db, ADULT)
                await rh._finish_check(h.db, me, sid, first["request_id"], ["active_energy"])  # the late second
                kept = (await h.db[rh.SESSIONS].find_one({"id": sid}))["confirmed_ride"]["values"]
                assert "active_energy" in kept, "a revoke after the check finished keeps the figures"
    run(go())


def test_ride_consent_withdrawn_before_a_replay_restamps_the_replaced_grant(monkeypatch):
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                sid = await _ride(h)
                version = (await h.http.get(f"/api/rider-health/sessions/{sid}/ride-draft")).json()["draft"]["version"]
                await _crashed_after_deleting_heart_rate(h, monkeypatch, sid, version)
                await h.grant("heart_rate", action="revoke", version=None)
                await h.grant("workout", action="revoke", version=None)
                grant = await h.db[rh.CONSENT_EVENTS].find_one(
                    {"subject_user_id": ADULT["id"], "data_type": "heart_rate", "action": "grant"})
                assert "retention_from" not in grant, "still relied on by the stored figures"
                refused = await _confirm(h, sid, version)
                assert refused.status_code == 403
                assert (await h.db[rh.SESSIONS].find_one({"id": sid})).get("confirmed_ride") is None
                assert (await h.db[rh.CONSENT_EVENTS].find_one({"id": grant["id"]})).get("retention_from")
    run(go())


def test_a_restamp_that_failed_after_a_take_back_is_retried_by_the_next_replay(monkeypatch):
    import pytest

    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                sid = await _ride(h)
                version = (await h.http.get(f"/api/rider-health/sessions/{sid}/ride-draft")).json()["draft"]["version"]
                await _crashed_after_deleting_heart_rate(h, monkeypatch, sid, version)
                await h.grant("heart_rate", action="revoke", version=None)
                grant = await h.db[rh.CONSENT_EVENTS].find_one(
                    {"subject_user_id": ADULT["id"], "data_type": "heart_rate", "action": "grant"})
                original = rh._stamp_retention_from

                async def failing(*args, **kwargs):
                    raise RuntimeError("synthetic stamp failure")
                monkeypatch.setattr(rh, "_stamp_retention_from", failing)
                with pytest.raises(RuntimeError):
                    await _confirm(h, sid, version)
                monkeypatch.setattr(rh, "_stamp_retention_from", original)
                stored = (await h.db[rh.SESSIONS].find_one({"id": sid}))["confirmed_ride"]
                assert "heart_rate" not in stored["values"] and "heart_rate" in stored["left_out"]
                assert "retention_from" not in await h.db[rh.CONSENT_EVENTS].find_one({"id": grant["id"]})
                assert (await _confirm(h, sid, version)).status_code == 200
                assert (await h.db[rh.CONSENT_EVENTS].find_one({"id": grant["id"]})).get("retention_from")
    run(go())


def test_a_delayed_older_permission_report_never_replaces_a_newer_one():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                sid = await _ride(h)
                url = f"/api/rider-health/sessions/{sid}/source-permissions"
                await h.http.post(url, json={"reported_at": END, "statuses": {"heart_rate": "granted"}})
                late = await h.http.post(url, json={"reported_at": START, "statuses": {"heart_rate": "denied"}})
                latest = late.json()["session"]["source_permissions"]["latest"]
                assert latest["heart_rate"] == {"status": "granted", "reported_at": END}
                assert len(late.json()["session"]["source_permissions"]["reports"]) == 2, "both kept in history"
                tie = await h.http.post(url, json={"reported_at": END, "statuses": {"heart_rate": "not_determined"}})
                assert tie.json()["session"]["source_permissions"]["latest"]["heart_rate"]["status"] == "not_determined"
    run(go())


def test_no_model_provider_is_reachable_from_the_rider_health_store():
    # The ride draft is arithmetic over the rider's own readings: the module imports no AI client at all.
    source = (Path(rh.__file__)).read_text()
    for name in ("ai_draft_extractor", "openai", "anthropic", "ai_model_shapes", "httpx"):
        assert name not in source, name
    assert uuid  # imported for the harness's ids
