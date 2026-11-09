"""A rider reads their own readings back (lead, 9 Nov 2026; read-back plan part A).

GET /api/rider-health/sessions/{id}/readings returns the person's own session with its readings by segment and type,
in time order, and plain arithmetic summaries: heart rate min, mean and max, active energy totals, durations. Nothing
is interpreted. A revoked type still shows, with collecting false, because revoking stops collection and the readings
stay the person's until they delete them; a deleted type is gone. Nobody else reaches a session. Real local Mongo;
synthetic people and values only.
"""
from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path
from unittest.mock import patch

import pytest

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))
from test_rider_health import ON, Harness, hr, run  # noqa: E402

from core import rider_health as rh  # noqa: E402

pytestmark = pytest.mark.skipif(not os.environ.get("INPUT_RECOVERY_TEST_MONGO_URL"),
                                reason="Set INPUT_RECOVERY_TEST_MONGO_URL to an isolated local Mongo instance")

S1 = ("2026-10-26T14:00:00+00:00", "2026-10-26T14:10:00+00:00")
S2 = ("2026-10-26T14:15:00+00:00", "2026-10-26T14:20:30+00:00")


def energy(sample_id, value, at):
    return hr(sample_id, value=value, at=at, data_type="active_energy", unit="kcal")


async def _ride(h):
    for t in ("workout", "heart_rate", "active_energy"):
        assert (await h.grant(t)).status_code == 200
    sid = (await h.session("ride_" + uuid.uuid4().hex[:8])).json()["session"]["id"]
    await h.segment(sid, "segment_0001", S1[0], S1[1], state="complete")
    await h.segment(sid, "segment_0002", S2[0], S2[1], state="complete")
    one = await h.samples(sid, "segment_0001", [
        hr("hk_ride_a_1", value=150, at="2026-10-26T14:05:00+00:00"),
        hr("hk_ride_a_0", value=110, at="2026-10-26T14:01:00+00:00"),
        hr("hk_ride_a_2", value=131, at="2026-10-26T14:09:00+00:00"),
        energy("hk_ride_e_1", 12.5, "2026-10-26T14:05:00+00:00"),
        energy("hk_ride_e_2", 7.25, "2026-10-26T14:09:00+00:00")])
    assert one.status_code == 200 and one.json()["stored"] == 5, one.text
    two = await h.samples(sid, "segment_0002", [hr("hk_ride_b_1", value=90, at="2026-10-26T14:16:00+00:00")])
    assert two.json()["stored"] == 1
    return sid


def test_a_rider_reads_their_own_ride_back_as_plain_numbers_in_time_order():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                sid = await _ride(h)
                r = await h.http.get(f"/api/rider-health/sessions/{sid}/readings")
                assert r.status_code == 200, r.text
                body = r.json()
                assert body["truncated"] is False
                assert body["collecting"] == {"workout": True, "heart_rate": True, "active_energy": True}
                session = body["session"]
                assert session["sample_counts"] == {"active_energy": 2, "heart_rate": 4} == session["returned_counts"]
                assert not any(seg["readings_cut"] for seg in session["segments"])
                assert session["proves_ride_occurred"] is False and session["basis"] == "observation"
                assert session["missing_segments"] == [{"from": S1[1], "to": S2[0]}]
                first, second = session["segments"]
                assert first["duration_seconds"] == 600 and second["duration_seconds"] == 330
                assert [p["value"] for p in first["readings"]["heart_rate"]] == [110, 150, 131], "time order"
                assert first["summary"] == {
                    "heart_rate": {"unit": "count/min", "count": 3, "min": 110, "mean": 130.3, "max": 150},
                    "active_energy": {"unit": "kcal", "count": 2, "total": 19.8}}
                assert second["summary"] == {"heart_rate": {"unit": "count/min", "count": 1, "min": 90, "mean": 90.0,
                                                            "max": 90}}
                assert session["summary"]["heart_rate"] == {"unit": "count/min", "count": 4, "min": 90,
                                                            "mean": 120.2, "max": 150}
                # Nothing judges the numbers: no zones, scores or advice anywhere in the payload.
                text = r.text.lower()
                assert not any(word in text for word in ("zone", "score", "advice", "healthy", "normal", "risk"))
                # The list says which types each ride saved, without a second read per ride.
                listed = (await h.http.get("/api/rider-health/sessions")).json()["sessions"]
                assert [s["sample_counts"] for s in listed if s["id"] == sid] == [{"active_energy": 2, "heart_rate": 4}]
    run(go())


def test_nobody_else_reads_a_session_and_the_switch_hides_the_route():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                sid = await _ride(h)
                h.actor = {"id": "other-adult", "role": "trainer", "barn_id": "barn-r",
                           "minor_status": "adult", "birthdate": "1985-01-01"}
                other = await h.http.get(f"/api/rider-health/sessions/{sid}/readings")
                assert other.status_code == 404 and "131" not in other.text
                # The switch off hides the route itself, for the owner too: the gate's 404, not "session not found".
                h.actor = {"id": "rider-adult", "role": "rider", "barn_id": "barn-r", "minor_status": "adult",
                           "birthdate": "1990-04-02"}
                with patch.dict("os.environ", {"AI_FEATURES": ""}):
                    hidden = await h.http.get(f"/api/rider-health/sessions/{sid}/readings")
                assert hidden.status_code == 404 and hidden.json() == {"detail": "Not found"}, hidden.text
    run(go())


def test_a_revoked_type_still_shows_and_a_deleted_type_is_gone():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                sid = await _ride(h)
                assert (await h.grant("heart_rate", action="revoke")).status_code == 200
                body = (await h.http.get(f"/api/rider-health/sessions/{sid}/readings")).json()
                assert body["collecting"]["heart_rate"] is False and body["collecting"]["active_energy"] is True
                assert body["session"]["sample_counts"]["heart_rate"] == 4, "revoking deletes nothing"

                deleted = await h.http.post("/api/rider-health/data/delete", json={
                    "request_id": uuid.uuid4().hex, "data_types": ["heart_rate"]})
                assert deleted.status_code == 200, deleted.text
                body = (await h.http.get(f"/api/rider-health/sessions/{sid}/readings")).json()
                assert body["session"]["sample_counts"] == {"active_energy": 2, "heart_rate": 0}
                assert all("heart_rate" not in seg["readings"] for seg in body["session"]["segments"])
                assert "heart_rate" not in body["session"]["summary"]
                assert body["session"]["summary"]["active_energy"]["total"] == 19.8
    run(go())


def test_a_very_long_ride_comes_back_in_part_and_says_so():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                sid = await _ride(h)
                with patch.object(rh, "READINGS_LIMIT", 5):
                    body = (await h.http.get(f"/api/rider-health/sessions/{sid}/readings")).json()
                assert body["truncated"] is True
                session = body["session"]
                assert session["sample_counts"] == {"active_energy": 2, "heart_rate": 4}, "what is stored, as on the list"
                assert session["returned_counts"] == {"active_energy": 2, "heart_rate": 3}, "the earliest five, in time order"
                first, second = session["segments"]
                assert first["readings_cut"] is False and [p["value"] for p in first["readings"]["heart_rate"]] == [110, 150, 131]
                assert second["readings_cut"] is True and second["readings"] == {}
                assert second["state"] == "complete", "the segment's own state is separate from the cut"
    run(go())
