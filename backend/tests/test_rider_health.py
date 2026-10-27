"""FF-48-R005 rider half: consent ledger and observation store.

Real local Mongo (INPUT_RECOVERY_TEST_MONGO_URL) for the unique indexes.
Synthetic people and values only.
"""
import asyncio
import os
import uuid
from unittest.mock import patch

import httpx
import pytest
from fastapi import FastAPI
from motor.motor_asyncio import AsyncIOMotorClient

from core import rider_health as rh

ON = {"AI_FEATURES": "rider_health"}
pytestmark = pytest.mark.skipif(not os.environ.get("INPUT_RECOVERY_TEST_MONGO_URL"),
                                reason="Set INPUT_RECOVERY_TEST_MONGO_URL to an isolated local Mongo instance")
ADULT = {"id": "rider-adult", "role": "rider", "barn_id": "barn-r", "minor_status": "adult", "birthdate": "1990-04-02"}
TEXT = rh.CURRENT_TEXT_VERSION


class Harness:
    async def __aenter__(self):
        self.client = AsyncIOMotorClient(os.environ["INPUT_RECOVERY_TEST_MONGO_URL"], serverSelectionTimeoutMS=3000)
        self.db = self.client["es_rider_health_test_" + uuid.uuid4().hex]
        rh._indexed = False
        await self.db.users.insert_many([dict(ADULT), {"id": "other-adult", "role": "trainer", "barn_id": "barn-r",
                                                       "minor_status": "adult", "birthdate": "1985-01-01"}])
        self.actor = dict(ADULT)
        from routes.rider_health import build_router

        async def current():
            return dict(self.actor)
        app = FastAPI()
        app.include_router(build_router(db=self.db, get_current_user=current), prefix="/api")
        self.http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local")
        return self

    async def __aexit__(self, *args):
        await self.http.aclose()
        await self.client.drop_database(self.db.name)
        self.client.close()
        rh._indexed = False

    async def grant(self, data_type, request_id=None, action="grant", version=TEXT):
        return await self.http.post("/api/rider-health/consents", json={
            "request_id": request_id or uuid.uuid4().hex, "data_type": data_type, "action": action,
            "consent_text_version": version})

    async def session(self, client_id="client_session_1"):
        r = await self.http.post("/api/rider-health/sessions", json={
            "client_session_id": client_id, "platform": "ios_healthkit", "device": "apple_watch",
            "started_at": "2026-10-26T14:00:00+00:00", "app_version": "1.0"})
        return r

    async def segment(self, sid, seg, start, end=None, state="open"):
        return await self.http.put(f"/api/rider-health/sessions/{sid}/segments/{seg}",
                                   json={"started_at": start, "ended_at": end, "state": state})

    async def samples(self, sid, seg, rows):
        return await self.http.post(f"/api/rider-health/sessions/{sid}/samples", json={"segment_id": seg, "samples": rows})


def hr(sample_id, value=120, at="2026-10-26T14:01:00+00:00", data_type="heart_rate", unit="count/min"):
    return {"source_sample_id": sample_id, "data_type": data_type, "unit": unit, "value": value, "start_at": at}


def run(coro):
    asyncio.run(coro)


def test_switch_off_answers_not_found_everywhere():
    async def go():
        with patch.dict("os.environ", {"AI_FEATURES": ""}):
            async with Harness() as h:
                for method, path in (("GET", "/consent-text"), ("GET", "/consents"), ("GET", "/sessions"),
                                     ("POST", "/sessions"), ("POST", "/data/delete")):
                    r = await h.http.request(method, "/api/rider-health" + path, json={})
                    assert r.status_code == 404, path
                assert await h.db.list_collection_names() == ["users"]
    run(go())


def test_adult_consent_is_per_type_append_only_and_idempotent():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                text = (await h.http.get("/api/rider-health/consent-text")).json()
                assert text["version"] == TEXT and text["status"] == "placeholder_pending_legal_review"
                first = await h.grant("heart_rate", "consent_hr_0001")
                assert first.status_code == 200
                states = {c["data_type"]: c for c in first.json()["consents"]}
                assert states["heart_rate"]["effective"] and not states["workout"]["effective"]
                assert states["active_energy"]["state"] == "not_given"
                replay = await h.grant("heart_rate", "consent_hr_0001")
                assert replay.json()["event"]["id"] == first.json()["event"]["id"]
                reused = await h.grant("workout", "consent_hr_0001")
                assert reused.status_code == 409 and reused.json()["detail"]["code"] == "rider_health_request_conflict"
                stale = await h.grant("workout", version="rider-health-old")
                assert stale.status_code == 409 and stale.json()["detail"]["code"] == "rider_health_consent_text_changed"
                revoked = await h.grant("heart_rate", "consent_hr_0002", action="revoke", version=None)
                again = await h.grant("heart_rate", "consent_hr_0002", action="revoke", version=None)
                assert again.json()["event"]["id"] == revoked.json()["event"]["id"]
                assert {c["data_type"]: c["state"] for c in revoked.json()["consents"]}["heart_rate"] == "revoke"
                events = await h.db[rh.CONSENT_EVENTS].find({"subject_user_id": ADULT["id"]}).sort("created_at", 1).to_list(10)
                assert [e["action"] for e in events] == ["grant", "revoke"]  # a replay adds no event
                audits = await h.db.audit_log.count_documents({"action": {"$regex": "^rider_health.consent"}})
                assert audits in (0, 2)  # audit is fail-open; when written, replays add none
                assert events[0]["consent_text_status"] == "placeholder_pending_legal_review"
                assert all(e["relation"] == "self" and e["granted_by_user_id"] == ADULT["id"] for e in events)
    run(go())


@pytest.mark.parametrize("row", [
    {"minor_status": "minor_13_to_17", "birthdate": "2011-05-05"},
    {"minor_status": "adult", "birthdate": "2012-05-05"},  # a minor birthdate wins over a stale label
    {"minor_status": None, "birthdate": None},              # unknown age fails closed
    {"disabled": True},
])
def test_minors_unknown_age_and_disabled_accounts_are_refused(row):
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await h.db.users.update_one({"id": ADULT["id"]}, {"$set": row})
                r = await h.grant("heart_rate")
                assert r.status_code == 403
                code = r.json()["detail"]["code"]
                assert code == ("rider_health_account_unavailable" if row.get("disabled")
                                else "rider_health_guardian_consent_unavailable")
                assert await h.db[rh.CONSENT_EVENTS].count_documents({}) == 0
    run(go())


def test_each_write_rechecks_consent_for_every_type_it_stores():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                denied = await h.session()
                assert denied.status_code == 403 and denied.json()["detail"]["data_types"] == ["workout"]
                await h.grant("workout")
                sid = (await h.session()).json()["session"]["id"]
                assert (await h.segment(sid, "segment_0001", "2026-10-26T14:00:00+00:00")).status_code == 200
                no_hr = await h.samples(sid, "segment_0001", [hr("hk_sample_0001")])
                assert no_hr.status_code == 403 and no_hr.json()["detail"]["data_types"] == ["heart_rate"]
                await h.grant("heart_rate")
                ok = await h.samples(sid, "segment_0001", [hr("hk_sample_0001"), hr("hk_sample_0002", 130)])
                assert ok.json() == {"stored": 2, "duplicates": 0, "conflicts": []}
                await h.grant("heart_rate", action="revoke", version=None)
                stopped = await h.samples(sid, "segment_0001", [hr("hk_sample_0003")])
                assert stopped.status_code == 403
                assert await h.db[rh.SAMPLES].count_documents({}) == 2  # revoking does not delete
    run(go())


def test_samples_keep_units_ranges_and_never_overwrite():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                for t in ("workout", "heart_rate", "active_energy"):
                    await h.grant(t)
                sid = (await h.session()).json()["session"]["id"]
                await h.segment(sid, "segment_0001", "2026-10-26T14:00:00+00:00")
                bad_unit = await h.samples(sid, "segment_0001", [hr("hk_unit_00001", unit="bpm")])
                assert bad_unit.status_code == 422 and bad_unit.json()["detail"]["code"] == "rider_health_unit_mismatch"
                too_high = await h.samples(sid, "segment_0001", [hr("hk_range_0001", value=400)])
                assert too_high.json()["detail"]["code"] == "rider_health_value_out_of_range"
                energy = hr("hk_energy_001", value=12.5, data_type="active_energy", unit="kcal")
                assert (await h.samples(sid, "segment_0001", [hr("hk_dup_000001"), energy])).json()["stored"] == 2
                again = await h.samples(sid, "segment_0001", [hr("hk_dup_000001"), hr("hk_dup_000001", value=99)])
                assert again.json() == {"stored": 0, "duplicates": 1, "conflicts": ["hk_dup_000001"]}
                kept = await h.db[rh.SAMPLES].find_one({"source_sample_id": "hk_dup_000001"})
                assert kept["value"] == 120 and kept["unit"] == "count/min" and kept["basis"] == "observation"
                assert "barn_id" not in kept
                missing_segment = await h.samples(sid, "segment_9999", [hr("hk_orphan_001")])
                assert missing_segment.status_code == 404
    run(go())


def test_segments_record_gaps_final_states_and_never_prove_a_ride():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await h.grant("workout")
                opened = await h.session()
                assert (await h.session()).json()["session"]["id"] == opened.json()["session"]["id"]  # idempotent
                sid = opened.json()["session"]["id"]
                await h.segment(sid, "segment_0001", "2026-10-26T14:00:00+00:00", "2026-10-26T14:20:00+00:00", "complete")
                final = await h.segment(sid, "segment_0001", "2026-10-26T14:00:00+00:00", "2026-10-26T14:25:00+00:00", "complete")
                assert final.status_code == 409 and final.json()["detail"]["code"] == "rider_health_segment_final"
                await h.segment(sid, "segment_0002", "2026-10-26T14:30:00+00:00")
                closed = await h.http.post(f"/api/rider-health/sessions/{sid}/close", json={"ended_at": "2026-10-26T15:00:00+00:00"})
                body = closed.json()["session"]
                assert body["state"] == "closed"
                assert body["missing_segments"] == [{"from": "2026-10-26T14:20:00+00:00", "to": "2026-10-26T14:30:00+00:00"}]
                assert [s["state"] for s in body["segments"]] == ["complete", "partial"]  # interrupted, not invented
                assert body["proves_ride_occurred"] is False and body["training_record_id"] is None
                assert body["basis"] == "observation"
                late = await h.segment(sid, "segment_0003", "2026-10-26T15:10:00+00:00")
                assert late.status_code == 409
    run(go())


def test_nobody_else_can_read_a_session():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await h.grant("workout")
                sid = (await h.session()).json()["session"]["id"]
                h.actor = {"id": "other-adult", "role": "trainer", "barn_id": "barn-r"}
                assert (await h.http.get(f"/api/rider-health/sessions/{sid}")).status_code == 404
                assert (await h.http.get("/api/rider-health/sessions")).json()["sessions"] == []
    run(go())


def test_deletion_is_explicit_scoped_and_recorded():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                for t in ("workout", "heart_rate", "active_energy"):
                    await h.grant(t)
                sid = (await h.session()).json()["session"]["id"]
                await h.segment(sid, "segment_0001", "2026-10-26T14:00:00+00:00")
                await h.samples(sid, "segment_0001", [hr("hk_del_000001"),
                                                     hr("hk_del_000002", 5, data_type="active_energy", unit="kcal")])
                hr_only = await h.http.post("/api/rider-health/data/delete", json={"request_id": "delete_hr_0001", "data_types": ["heart_rate"]})
                assert hr_only.json()["deleted"] == {"samples": 1}
                assert await h.db[rh.SESSIONS].count_documents({}) == 1
                everything = await h.http.post("/api/rider-health/data/delete", json={"request_id": "delete_all_01", "data_types": ["workout"]})
                assert everything.json()["deleted"] == {"samples": 1, "sessions": 1}
                logged = await h.db[rh.CONSENT_EVENTS].find({"action": "delete_data"}).to_list(5)
                assert [sorted(e["data_types"]) for e in logged] == [["heart_rate"], ["workout"]]
    run(go())


def test_a_newly_published_consent_text_requires_consent_again():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await h.grant("workout")
                assert (await h.session()).status_code == 201
                approved = "rider-health-v1"
                with patch.dict(rh.CONSENT_TEXTS, {approved: {"status": "approved", "text": "Approved text."}}), \
                     patch.object(rh, "CURRENT_TEXT_VERSION", approved):
                    states = {c["data_type"]: c for c in (await h.http.get("/api/rider-health/consents")).json()["consents"]}
                    assert states["workout"]["state"] == "grant" and states["workout"]["effective"] is False
                    assert (await h.session("client_session_2")).status_code == 403
                    await h.grant("workout", version=approved)
                    assert (await h.session("client_session_2")).status_code == 201
    run(go())


def test_a_lost_state_write_is_repaired_by_the_retry_and_order_follows_events():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await h.grant("heart_rate", "grant_hr_00001")
                real = rh._apply_state
                calls = {"n": 0}

                async def lose_once(db, event):
                    calls["n"] += 1
                    if calls["n"] == 1:
                        raise RuntimeError("state write lost")
                    return await real(db, event)
                with patch.object(rh, "_apply_state", lose_once):
                    with pytest.raises(RuntimeError):
                        await rh.record_consent(h.db, {"id": ADULT["id"]}, request_id="revoke_hr_0001",
                                                data_type="heart_rate", action="revoke", consent_text_version=None)
                    states = {c["data_type"]: c["state"] for c in await rh.consent_states(h.db, ADULT["id"])}
                    assert states["heart_rate"] == "grant"  # event recorded, state not yet
                    await rh.record_consent(h.db, {"id": ADULT["id"]}, request_id="revoke_hr_0001",
                                            data_type="heart_rate", action="revoke", consent_text_version=None)
                states = {c["data_type"]: c["state"] for c in await rh.consent_states(h.db, ADULT["id"])}
                assert states["heart_rate"] == "revoke"
                # A late state write from an older event never overrides a newer one.
                old = await h.db[rh.CONSENT_EVENTS].find_one({"request_id": "grant_hr_00001"}, {"_id": 0})
                await rh._apply_state(h.db, old)
                states = {c["data_type"]: c["state"] for c in await rh.consent_states(h.db, ADULT["id"])}
                assert states["heart_rate"] == "revoke"
    run(go())


def test_consent_and_delete_request_ids_are_separate_and_deletion_is_always_recorded():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await h.grant("workout", "shared_request_1")
                d = await h.http.post("/api/rider-health/data/delete", json={"request_id": "shared_request_1", "data_types": ["heart_rate"]})
                assert d.status_code == 200
                again = await h.grant("workout", "shared_request_1")
                assert again.status_code == 200  # consent replay, no KeyError
                changed = await h.http.post("/api/rider-health/data/delete", json={"request_id": "shared_request_1", "data_types": ["workout"]})
                assert changed.status_code == 409
                logged = await h.db[rh.CONSENT_EVENTS].find({"kind": "delete"}, {"_id": 0}).to_list(5)
                assert len(logged) == 1 and logged[0]["state"] == "completed" and logged[0]["data_types"] == ["heart_rate"]
    run(go())


def test_mixed_time_zone_offsets_compare_as_instants():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await h.grant("workout")
                sid = (await h.session()).json()["session"]["id"]
                # 09:00-05:00 is 14:00Z; 14:10Z follows it; 09:20-05:00 (14:20Z) ends the second.
                await h.segment(sid, "segment_0001", "2026-10-26T09:00:00-05:00", "2026-10-26T09:05:00-05:00", "complete")
                body = (await h.segment(sid, "segment_0002", "2026-10-26T14:10:00+00:00", "2026-10-26T09:20:00-05:00", "complete")).json()
                assert [s["id"] for s in body["session"]["segments"]] == ["segment_0001", "segment_0002"]
                assert body["session"]["missing_segments"] == [{"from": "2026-10-26T14:05:00+00:00", "to": "2026-10-26T14:10:00+00:00"}]
                backwards = await h.segment(sid, "segment_0003", "2026-10-26T15:00:00+00:00", "2026-10-26T09:30:00-05:00", "complete")
                assert backwards.status_code == 422
    run(go())


@pytest.mark.parametrize("row", [{"minor_status": "minor_13_to_17", "birthdate": "2011-05-05"}, {"account_status": "suspended"}])
def test_revoke_and_delete_work_when_granting_would_not(row):
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await h.grant("workout")
                sid = (await h.session()).json()["session"]["id"]
                await h.db.users.update_one({"id": ADULT["id"]}, {"$set": row})
                assert (await h.grant("heart_rate")).status_code == 403
                assert (await h.grant("workout", action="revoke", version=None)).status_code == 200
                assert (await h.http.get(f"/api/rider-health/sessions/{sid}")).status_code == 200
                gone = await h.http.post("/api/rider-health/data/delete", json={"request_id": "delete_all_02", "data_types": ["workout"]})
                assert gone.status_code == 200 and gone.json()["deleted"]["sessions"] == 1
    run(go())


def test_sample_batches_are_all_or_nothing_and_need_ride_consent():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                for t in ("workout", "heart_rate"):
                    await h.grant(t)
                sid = (await h.session()).json()["session"]["id"]
                await h.segment(sid, "segment_0001", "2026-10-26T14:00:00+00:00")
                bad = await h.samples(sid, "segment_0001", [hr("hk_batch_0001"), hr("hk_batch_0002", value=999)])
                assert bad.status_code == 422 and await h.db[rh.SAMPLES].count_documents({}) == 0
                backwards = await h.samples(sid, "segment_0001", [{**hr("hk_batch_0003"), "end_at": "2026-10-26T13:00:00+00:00"}])
                assert backwards.status_code == 422
                await h.grant("workout", action="revoke", version=None)
                no_ride = await h.samples(sid, "segment_0001", [hr("hk_batch_0004")])
                assert no_ride.status_code == 403 and no_ride.json()["detail"]["data_types"] == ["workout"]
                await h.grant("workout")
                real = rh.require_consent
                calls = {"n": 0}

                async def revoke_mid_batch(db, user_id, types):
                    calls["n"] += 1
                    if calls["n"] == 2:
                        raise rh.HTTPException(403, {"code": "rider_health_consent_required", "data_types": ["heart_rate"]})
                    return await real(db, user_id, types)
                with patch.object(rh, "require_consent", revoke_mid_batch):
                    mid = await h.samples(sid, "segment_0001", [hr("hk_batch_0005"), hr("hk_batch_0006")])
                assert mid.status_code == 403 and await h.db[rh.SAMPLES].count_documents({}) == 0
    run(go())


def test_other_people_cannot_touch_a_session_on_any_route():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await h.grant("workout")
                await h.grant("heart_rate")
                sid = (await h.session()).json()["session"]["id"]
                await h.segment(sid, "segment_0001", "2026-10-26T14:00:00+00:00")
                h.actor = {"id": "other-adult", "role": "trainer", "barn_id": "barn-r"}
                await h.grant("workout")
                await h.grant("heart_rate")
                assert (await h.segment(sid, "segment_0002", "2026-10-26T14:30:00+00:00")).status_code == 404
                assert (await h.samples(sid, "segment_0001", [hr("hk_other_0001")])).status_code == 404
                closed = await h.http.post(f"/api/rider-health/sessions/{sid}/close", json={"ended_at": "2026-10-26T15:00:00+00:00"})
                assert closed.status_code == 404
                assert await h.db[rh.SAMPLES].count_documents({}) == 0
    run(go())


def test_account_deletion_purges_health_data_and_export_includes_it_only_when_present():
    async def go():
        from core.account_lifecycle import anonymize_and_deactivate_user, export_user_data
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                user = await h.db.users.find_one({"id": ADULT["id"]}, {"_id": 0})
                assert "rider_health" not in await export_user_data(h.db, user)
                await h.grant("workout")
                await h.grant("heart_rate")
                sid = (await h.session()).json()["session"]["id"]
                await h.segment(sid, "segment_0001", "2026-10-26T14:00:00+00:00")
                await h.samples(sid, "segment_0001", [hr("hk_purge_0001")])
                exported = await export_user_data(h.db, user)
                assert len(exported["rider_health"]["samples"]) == 1 and len(exported["rider_health"]["sessions"]) == 1
                result = await anonymize_and_deactivate_user(h.db, user, performed_by=user)
                assert "rider_health" not in (await h.db.users.find_one({"id": ADULT["id"]})).get("deletion_cleanup_incomplete", [])
                assert result["user_id"] == ADULT["id"]
                assert await h.db[rh.SAMPLES].count_documents({}) == 0
                assert await h.db[rh.SESSIONS].count_documents({}) == 0
                states = {c["data_type"]: c["state"] for c in await rh.consent_states(h.db, ADULT["id"])}
                assert states["workout"] == "revoke" and states["heart_rate"] == "revoke"
    run(go())


def test_a_revoke_racing_the_first_grant_still_takes_effect():
    async def go():
        from motor.motor_asyncio import AsyncIOMotorCollection
        from pymongo.errors import DuplicateKeyError
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await rh.ensure_indexes(h.db)
                person = {"id": ADULT["id"]}
                grant = {"id": "rhc_grant", "subject_user_id": person["id"], "data_type": "heart_rate", "action": "grant",
                         "seq": 1, "consent_text_version": TEXT, "consent_text_status": "placeholder_pending_legal_review",
                         "created_at": "2026-10-27T10:00:00+00:00"}
                revoke = {**grant, "id": "rhc_revoke", "action": "revoke", "seq": 2, "consent_text_version": None,
                          "consent_text_status": None, "created_at": "2026-10-27T10:00:01+00:00"}
                real = AsyncIOMotorCollection.update_one
                state = {"raced": False}

                async def racing(self, flt, change, upsert=False, **kw):
                    if upsert and change["$set"]["seq"] == 2 and not state["raced"]:
                        state["raced"] = True
                        await real(self, {"subject_user_id": person["id"], "data_type": "heart_rate", "purpose": rh.PURPOSE},
                                   {"$set": {k: grant[k] for k in ("action", "seq", "consent_text_version")} | {"event_id": grant["id"]}},
                                   upsert=True)
                        raise DuplicateKeyError("first grant inserted the state doc first")
                    return await real(self, flt, change, upsert=upsert, **kw)
                with patch.object(AsyncIOMotorCollection, "update_one", racing):
                    await rh._apply_state(h.db, revoke)
                states = {c["data_type"]: c["state"] for c in await rh.consent_states(h.db, person["id"])}
                assert state["raced"] and states["heart_rate"] == "revoke"
    run(go())


def test_replaying_a_completed_deletion_returns_its_original_counts():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                for t in ("workout", "heart_rate"):
                    await h.grant(t)
                sid = (await h.session()).json()["session"]["id"]
                await h.segment(sid, "segment_0001", "2026-10-26T14:00:00+00:00")
                await h.samples(sid, "segment_0001", [hr("hk_replay_001"), hr("hk_replay_002", 121)])
                body = {"request_id": "delete_replay_1", "data_types": ["heart_rate"]}
                first = (await h.http.post("/api/rider-health/data/delete", json=body)).json()
                again = (await h.http.post("/api/rider-health/data/delete", json=body)).json()
                assert first["deleted"] == again["deleted"] == {"samples": 2}
                logged = await h.db[rh.CONSENT_EVENTS].find_one({"kind": "delete", "request_id": "delete_replay_1"})
                assert logged["deleted_counts"] == {"samples": 2}
    run(go())


def test_session_id_reuse_bad_times_and_suspended_close():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await h.grant("workout")
                sid = (await h.session()).json()["session"]["id"]
                other = await h.http.post("/api/rider-health/sessions", json={
                    "client_session_id": "client_session_1", "platform": "ios_healthkit", "device": "iphone",
                    "started_at": "2026-10-26T14:00:00+00:00"})
                assert other.status_code == 409 and other.json()["detail"]["code"] == "rider_health_request_conflict"
                overflow = await h.segment(sid, "segment_0001", "0001-01-01T00:00:00+05:00")
                assert overflow.status_code == 422
                await h.db.users.update_one({"id": ADULT["id"]}, {"$set": {"account_status": "suspended"}})
                closed = await h.http.post(f"/api/rider-health/sessions/{sid}/close", json={"ended_at": "2026-10-26T15:00:00+00:00"})
                assert closed.status_code == 200 and closed.json()["session"]["state"] == "closed"
    run(go())


def test_purge_writes_a_revoke_event_per_type_and_export_says_if_it_is_complete():
    async def go():
        with patch.dict("os.environ", ON):
            async with Harness() as h:
                await h.grant("workout")
                exported = await rh.export_for_account(h.db, ADULT["id"])
                assert exported["complete"] is True and len(exported["consent_events"]) == 1
                await rh.purge_for_account(h.db, ADULT["id"], at="2026-10-27T12:00:00+00:00")
                events = await h.db[rh.CONSENT_EVENTS].find({"relation": "account_deletion"}).to_list(10)
                assert {e["data_type"] for e in events} == set(rh.DATA_TYPES) and all(e["action"] == "revoke" for e in events)
                states = {c["data_type"]: c["state"] for c in await rh.consent_states(h.db, ADULT["id"])}
                assert set(states.values()) == {"revoke"}
    run(go())
