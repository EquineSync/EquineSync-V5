"""FF-26-R002 flexible visit timing and FF-26-R005 per-horse results
(core/provider_visits.py, routes/provider_visits.py) behind
PROVIDER_FEATURES=provider_visits. Real application, normal JWT, test DB."""
import asyncio
import os
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from core import provider_visits as pv
from core.auth import create_token

BARN, OTHER = "pv-barn", "pv-barn-2"
VET, OWNER1, OWNER2, MANAGER, OUTSIDER = "pv-vet", "pv-owner-1", "pv-owner-2", "pv-manager", "pv-outsider"
TZ = ZoneInfo("America/Los_Angeles")


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "provider_visits")


def headers(uid, role, barn=BARN):
    return {"Authorization": "Bearer " + create_token(uid, role, barn), "X-Active-Barn": barn}


VET_H = lambda: headers(VET, "veterinarian")  # noqa: E731


def seed(db, *, premium=True):
    db.barns.insert_many([{"id": BARN, "name": "Visit Barn", "status": "active", "timezone": "America/Los_Angeles"},
                          {"id": OTHER, "name": "Other Barn", "status": "active"}])
    for uid, role, barn in ((VET, "veterinarian", BARN), (OWNER1, "horse_owner", BARN), (OWNER2, "horse_owner", BARN),
                            (MANAGER, "barn_manager", BARN), (OUTSIDER, "horse_owner", OTHER)):
        db.users.insert_one({"id": uid, "barn_id": barn, "role": role, "full_name": uid.title(),
                             "email": uid + "@example.invalid", "email_verified": True,
                             "account_status": "active", "role_status": "active"})
        db.account_memberships.insert_one({"id": f"m-{uid}", "user_id": uid, "account_id": barn, "barn_id": barn,
                                           "account_type": "facility", "role": role, "role_status": "active",
                                           "membership_status": "active"})
    if premium:
        db.subscriptions.insert_one({"id": "pv-sub", "owner_user_id": VET,
                                     "plan_tier_code": "service_provider_premium", "status": "active"})
    db.horses.insert_many([
        {"id": "pv-h1", "barn_id": BARN, "name": "Bella", "owner_id": OWNER1},
        {"id": "pv-h2", "barn_id": BARN, "name": "Comet", "owner_id": OWNER2},
        {"id": "pv-h3", "barn_id": OTHER, "name": "Far", "owner_id": OUTSIDER},
    ])
    db.horse_provider_assignments.insert_many([
        {"id": f"pv-hpa-{h}", "horse_id": h, "barn_id": b, "provider_user_id": VET, "status": "active",
         "category": "vet"} for h, b in (("pv-h1", BARN), ("pv-h2", BARN), ("pv-h3", OTHER))])
    return db


def future(hours=48):
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()


def local_today(offset_days=0):
    return (datetime.now(TZ) + timedelta(days=offset_days)).date().isoformat()


def plan(client, timing=None, horses=("pv-h1", "pv-h2"), **over):
    body = {"horse_ids": list(horses), "category": "vet", "service": "Spring vaccinations",
            "timing": timing or {"mode": "exact", "at": future()}, **over}
    return client.post("/api/service-provider/visits", headers=VET_H(), json=body)


def result(client, vid, revision, **over):
    body = {"horse_id": "pv-h1", "outcome": "completed", "service_performed": "Vaccinated", "expected_revision": revision,
            **over}
    return client.post(f"/api/service-provider/visits/{vid}/results", headers=VET_H(), json=body)


def test_every_route_is_404_while_the_switch_is_off(client, isolated_app_database, monkeypatch):
    monkeypatch.delenv("PROVIDER_FEATURES", raising=False)
    seed(isolated_app_database)
    assert plan(client).status_code == 404
    assert client.post("/api/service-provider/visits", headers=VET_H(), json={"bad": 1}).status_code == 404
    assert client.get("/api/horses/pv-h1/provider-visits", headers=headers(OWNER1, "horse_owner")).status_code == 404


@pytest.mark.parametrize("timing,keys", [
    ({"mode": "exact", "at": "2030-05-01T09:30:00-07:00"}, {"mode", "at"}),
    ({"mode": "window", "window_start": "2030-05-01T08:00:00Z", "window_end": "2030-05-01T12:00:00Z"},
     {"mode", "window_start", "window_end"}),
    ({"mode": "day", "day": "2030-05-01"}, {"mode", "day"}),
])
def test_three_timing_modes_are_kept_as_given(client, isolated_app_database, enabled, timing, keys):
    seed(isolated_app_database)
    r = plan(client, timing)
    assert r.status_code == 201, r.text
    assert set(r.json()["timing"]) == keys and r.json()["timing"]["mode"] == timing["mode"]
    assert r.json()["state"] == "planned"


@pytest.mark.parametrize("timing", [
    {"mode": "sometime"}, {"mode": "exact"}, {"mode": "exact", "at": "2030-05-01T09:30:00"},
    {"mode": "window", "window_start": "2030-05-01T12:00:00Z", "window_end": "2030-05-01T08:00:00Z"},
    {"mode": "day", "day": "May 1st"}, {"mode": "day", "day": "9999-12-31"},
    {"mode": "exact", "at": "1990-01-01T00:00:00Z"},
])
def test_malformed_timing_is_refused(client, isolated_app_database, enabled, timing):
    seed(isolated_app_database)
    assert plan(client, timing).status_code == 422


def test_a_visit_is_missed_only_after_its_own_timing(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    past = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    assert plan(client, {"mode": "exact", "at": past}).json()["state"] == "missed"
    window = {"mode": "window", "window_start": (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat(),
              "window_end": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}
    assert plan(client, window).json()["state"] == "planned"
    # A day-only visit for today in the barn is never missed during that day.
    assert plan(client, {"mode": "day", "day": local_today()}).json()["state"] == "planned"
    assert plan(client, {"mode": "day", "day": local_today(-2)}).json()["state"] == "missed"


def test_a_day_ends_at_midnight_in_the_barns_time_zone(isolated_app_database):
    seed(isolated_app_database)

    async def ends():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await pv.timing_ends(motor[os.environ["DB_NAME"]], {"mode": "day", "day": "2026-10-25"}, BARN)
        finally:
            motor.close()

    assert asyncio.run(ends()) == datetime(2026, 10, 26, 7, 0, tzinfo=timezone.utc)  # PDT is UTC-7


def test_rescheduling_keeps_the_mode_and_the_earlier_timing(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    v = plan(client, {"mode": "day", "day": "2030-05-01"}).json()
    r = client.post(f"/api/service-provider/visits/{v['id']}/reschedule", headers=VET_H(),
                    json={"timing": {"day": "2030-05-03"}, "reason": "Rain", "expected_revision": 0})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["timing"] == {"mode": "day", "day": "2030-05-03"}
    assert body["timing_history"][0]["timing"] == {"mode": "day", "day": "2030-05-01"}
    assert body["timing_history"][0]["reason"] == "Rain"
    stale = client.post(f"/api/service-provider/visits/{v['id']}/reschedule", headers=VET_H(),
                        json={"timing": {"day": "2030-05-04"}, "expected_revision": 0})
    assert stale.status_code == 409
    changed = client.post(f"/api/service-provider/visits/{v['id']}/reschedule", headers=VET_H(),
                          json={"timing": {"mode": "window", "window_start": "2030-05-04T08:00:00Z",
                                           "window_end": "2030-05-04T10:00:00Z"}, "expected_revision": 1})
    assert changed.json()["timing"]["mode"] == "window" and len(changed.json()["timing_history"]) == 2


def test_per_horse_results_partial_follow_up_and_corrections(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    v = plan(client).json()
    assert result(client, v["id"], 0, outcome="partial").status_code == 422  # say what remains
    r = result(client, v["id"], 0)
    assert r.status_code == 200 and r.json()["state"] == "in_progress"
    r = result(client, v["id"], 1, horse_id="pv-h2", outcome="partial", remaining_work="Second dose in 3 weeks",
               follow_up_due="2030-05-22")
    body = r.json()
    assert body["state"] == "recorded_with_unresolved"
    assert body["summary"]["completed"] == ["pv-h1"] and body["summary"]["unresolved"] == ["pv-h2"]
    # A second result on a horse must say which version it corrects.
    assert result(client, v["id"], 2, horse_id="pv-h2", outcome="completed").status_code == 409
    assert result(client, v["id"], 2, horse_id="pv-h1", corrects_version=1, outcome="completed",
                  notes="Lot number added").status_code == 200
    r = result(client, v["id"], 3, horse_id="pv-h2", outcome="completed", corrects_version=1)
    body = r.json()
    assert body["state"] == "completed"
    assert [(x["horse_id"], x["version"], x["corrects_version"]) for x in body["result_history"]] == [
        ("pv-h1", 1, None), ("pv-h1", 2, 1), ("pv-h2", 1, None), ("pv-h2", 2, 1)]
    # A planned-with-results visit can no longer be rescheduled or cancelled.
    assert client.post(f"/api/service-provider/visits/{v['id']}/cancel", headers=VET_H(),
                       json={"expected_revision": 4}).status_code == 409


def test_retries_with_the_same_operation_write_once(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    a = plan(client, operation_id="op-visit-0001").json()
    b = plan(client, operation_id="op-visit-0001").json()
    assert a["id"] == b["id"] and db.provider_visits.count_documents({}) == 1
    result(client, a["id"], 0, operation_id="op-result-0001")
    again = result(client, a["id"], 0, operation_id="op-result-0001")
    assert again.status_code == 200 and len(again.json()["result_history"]) == 1


def test_owners_see_only_their_horse_of_a_group_visit_even_after_the_provider_leaves(
        client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    v = plan(client).json()
    result(client, v["id"], 0, notes="Bella note")
    result(client, v["id"], 1, horse_id="pv-h2", outcome="deferred", remaining_work="Comet was lame; rebook",
           notes="Comet private note")
    db.horse_provider_assignments.update_many({"provider_user_id": VET}, {"$set": {"status": "revoked"}})
    # The provider can no longer write to these horses.
    assert result(client, v["id"], 2, horse_id="pv-h1", corrects_version=1).status_code == 404
    one = client.get("/api/horses/pv-h1/provider-visits", headers=headers(OWNER1, "horse_owner")).json()["items"][0]
    assert one["horse_id"] == "pv-h1" and one["state"] == "completed"
    assert "pv-h2" not in repr(one) and "Comet private note" not in repr(one)
    two = client.get("/api/horses/pv-h2/provider-visits", headers=headers(OWNER2, "horse_owner")).json()["items"][0]
    assert two["state"] == "unresolved" and two["result"]["remaining_work"] == "Comet was lame; rebook"
    staff = client.get("/api/horses/pv-h2/provider-visits", headers=headers(MANAGER, "barn_manager"))
    assert staff.status_code == 200 and staff.json()["items"][0]["id"] == v["id"]
    assert client.get("/api/horses/pv-h2/provider-visits",
                      headers=headers(OUTSIDER, "horse_owner", OTHER)).status_code == 404
    assert client.get("/api/horses/pv-h1/provider-visits", headers=headers(OWNER2, "horse_owner")).status_code in {403, 404}


@pytest.mark.parametrize("case,status", [("free_plan", 403), ("not_granted", 404), ("two_barns", 422),
                                         ("bad_category", 422), ("no_service", 422)])
def test_what_planning_refuses(client, isolated_app_database, enabled, case, status):
    db = seed(isolated_app_database, premium=case != "free_plan")
    over = {}
    horses = ("pv-h1",)
    if case == "not_granted":
        db.horse_provider_assignments.update_one({"id": "pv-hpa-pv-h1"}, {"$set": {"status": "revoked"}})
    elif case == "two_barns":
        horses = ("pv-h1", "pv-h3")
    elif case == "bad_category":
        over = {"category": "astrology"}
    elif case == "no_service":
        over = {"service": "   "}
    r = plan(client, horses=horses, **over)
    assert r.status_code == status, r.text
    assert db.provider_visits.count_documents({}) == 0


def test_a_provider_sees_and_changes_only_their_own_visits(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    v = plan(client).json()
    db.users.insert_one({"id": "pv-vet-2", "barn_id": BARN, "role": "veterinarian", "full_name": "Other Vet",
                         "email": "pv-vet-2@example.invalid", "email_verified": True,
                         "account_status": "active", "role_status": "active"})
    db.subscriptions.insert_one({"id": "pv-sub-2", "owner_user_id": "pv-vet-2",
                                 "plan_tier_code": "service_provider_premium", "status": "active"})
    other = headers("pv-vet-2", "veterinarian")
    assert client.get("/api/service-provider/visits", headers=other).json()["items"] == []
    r = client.post(f"/api/service-provider/visits/{v['id']}/cancel", headers=other, json={"expected_revision": 0})
    assert r.status_code == 404
    assert client.get("/api/service-provider/visits", headers=VET_H()).json()["items"][0]["id"] == v["id"]


def test_a_first_result_cannot_claim_to_correct_and_a_recorded_visit_cannot_be_rescheduled(
        client, isolated_app_database, enabled):
    seed(isolated_app_database)
    v = plan(client).json()
    assert result(client, v["id"], 0, corrects_version=1).status_code == 409
    assert result(client, v["id"], 0).status_code == 200
    r = client.post(f"/api/service-provider/visits/{v['id']}/reschedule", headers=VET_H(),
                    json={"timing": {"at": future(72)}, "expected_revision": 1})
    assert r.status_code == 409


def test_a_group_visit_tells_one_owner_nothing_about_the_other_horse(client, isolated_app_database, enabled):
    seed(isolated_app_database)
    v = plan(client, {"mode": "day", "day": "2030-05-01"}).json()
    client.post(f"/api/service-provider/visits/{v['id']}/reschedule", headers=VET_H(),
                json={"timing": {"day": "2030-05-02"}, "reason": "Comet's owner asked", "expected_revision": 0})
    result(client, v["id"], 1, horse_id="pv-h2", outcome="completed")
    one = client.get("/api/horses/pv-h1/provider-visits", headers=headers(OWNER1, "horse_owner")).json()["items"][0]
    # Horse 1 has no result: it reads planned, exactly as if horse 2 had none either.
    assert one["state"] == "planned" and one["result"] is None and one["result_history"] == []
    assert not {"revision", "updated_at", "timing_history", "summary", "horse_ids"} & set(one)
    assert "Comet" not in repr(one) and one["rescheduled"] is True


def test_the_owner_still_sees_open_work_after_the_horse_moves_but_the_new_barn_does_not(
        client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    v = plan(client, horses=("pv-h1",)).json()
    result(client, v["id"], 0, outcome="deferred", remaining_work="Recheck the left fore")
    db.horses.update_one({"id": "pv-h1"}, {"$set": {"barn_id": OTHER}})
    owner = client.get("/api/horses/pv-h1/provider-visits", headers=headers(OWNER1, "horse_owner")).json()["items"]
    assert [i["id"] for i in owner] == [v["id"]] and owner[0]["result"]["remaining_work"] == "Recheck the left fore"
    db.users.insert_one({"id": "pv-other-manager", "barn_id": OTHER, "role": "barn_manager", "full_name": "Other",
                         "email": "pv-other-manager@example.invalid", "email_verified": True,
                         "account_status": "active", "role_status": "active"})
    db.account_memberships.insert_one({"id": "m-pv-other-manager", "user_id": "pv-other-manager", "account_id": OTHER,
                                       "barn_id": OTHER, "account_type": "facility", "role": "barn_manager",
                                       "role_status": "active", "membership_status": "active"})
    staff = client.get("/api/horses/pv-h1/provider-visits", headers=headers("pv-other-manager", "barn_manager", OTHER))
    assert staff.status_code == 200 and staff.json()["items"] == []


def test_concurrent_creates_with_one_operation_store_one_visit(isolated_app_database):
    db = seed(isolated_app_database)
    vet = db.users.find_one({"id": VET}, {"_id": 0})

    async def race():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        adb = motor[os.environ["DB_NAME"]]
        try:
            return await asyncio.gather(*[pv.plan(adb, vet, horse_ids=["pv-h1"], category="vet", service="Check",
                                                  timing={"mode": "day", "day": "2030-05-01"},
                                                  operation_id="op-race-visit-1") for _ in range(4)])
        finally:
            motor.close()

    results = asyncio.run(race())
    assert len({row["id"] for row, _ in results}) == 1 and sum(created for _, created in results) == 1
    assert db.provider_visits.count_documents({}) == 1


def test_replays_are_audited_once_and_an_operation_id_belongs_to_one_horse(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    a = plan(client, operation_id="op-visit-audit").json()
    plan(client, operation_id="op-visit-audit")
    assert db.audit_log.count_documents({"action": "provider.visit.planned"}) == 1
    result(client, a["id"], 0, operation_id="op-result-audit")
    result(client, a["id"], 0, operation_id="op-result-audit")
    assert db.audit_log.count_documents({"action": "provider.visit.result_recorded"}) == 1
    other = result(client, a["id"], 1, horse_id="pv-h2", operation_id="op-result-audit")
    assert other.status_code == 409


def test_a_custodian_the_owner_removed_cannot_read_the_horses_visits(client, isolated_app_database, enabled):
    db = seed(isolated_app_database)
    assert plan(client).status_code == 201
    mgr = headers(MANAGER, "barn_manager")
    assert client.get("/api/horses/pv-h1/provider-visits", headers=mgr).status_code == 200
    db.horses.update_one({"id": "pv-h1"}, {"$set": {"removed_custodian_user_ids": [MANAGER]}})
    assert client.get("/api/horses/pv-h1/provider-visits", headers=mgr).status_code == 404
