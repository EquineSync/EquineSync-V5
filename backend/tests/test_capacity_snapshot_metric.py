"""FF-37-R003: barn and pasture capacity, per place kind, now.

Usable capacity is the capacity of live, active places, given only when every one of them has a capacity; a place
with no capacity is counted, never read as zero, and the rate (occupied plus held over usable capacity) is shown
only when the capacity is whole. Restricted and quarantined places are kept apart; unavailable and retired places
are not capacity. Occupancy follows the stall map's own rules (core/facility_locations.py): live until ended,
occupied or hold, on a place by id or by name. One horse is one horse as #1887's admission check reads it (the
current horse through merges, by id or by its one name), else by the row's own id or name. Turnout is never read.

Real Mongo, behind COMMS_FEATURES=report_metrics and FACILITY_FEATURES=locations.
"""
import asyncio
import uuid

import pytest

from core import facility_locations as fl
from core import metric_contracts as mc
from core.mongo import mongo_client_kwargs

EMPTY = {"value": None, "missing": "no_telemetry"}
METRIC = "facility.capacity_snapshot"
BARN = "barn_cap"
SERIES = ("usable_capacity", "places_without_capacity", "occupied", "held", "occupancy_rate",
          "restricted_capacity", "in_restricted_places", "over_capacity")


def rec(value):
    return {"value": value, "fact_kind": "recorded"}


def place(name, kind="stall", capacity=1, status="active", live=True, barn=BARN):
    return {"id": "loc_" + uuid.uuid4().hex[:12], "barn_id": barn, "name": name, "name_key": fl.name_key(name),
            "kind": kind, "capacity": capacity, "status": status, "live": live}


def stay(stall, horse=None, status="occupied", horse_id=None, location_id=None, ended=False, barn=BARN):
    data = {"stall_id": stall, "status": status}
    if horse:
        data["horse_name"] = horse
    if horse_id:
        data["horse_id"] = horse_id
    if location_id:
        data["location_id"] = location_id
    row = {"id": "sa_" + uuid.uuid4().hex[:12], "barn_id": barn, "data": data, "created_at": "2026-11-01T00:00:00+00:00"}
    if ended:
        row.update(archived_at="2026-11-10T00:00:00+00:00", ended_reason="Moved")
    return row


@pytest.fixture
def on_mongo(mongo_url, _require_mongo):
    from motor.motor_asyncio import AsyncIOMotorClient

    def run(places, stays, check, horses=()):
        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_capacity_metric_test_" + uuid.uuid4().hex]
            try:
                if places:
                    await db.facility_locations.insert_many(places)
                if stays:
                    await db.stall_assignments.insert_many(stays)
                if horses:
                    await db.horses.insert_many([dict(h) for h in horses])
                result = mc.conform(mc.CAPACITY_SNAPSHOT, await mc.capacity_snapshot(db, BARN))
                await check(db, result)
            finally:
                try:
                    await client.drop_database(db.name)
                finally:
                    client.close()
        asyncio.run(go())
    return run


def test_no_places_reads_no_telemetry_never_zero(on_mongo):
    async def check(db, r):
        assert all(r[name] == EMPTY for name in SERIES)
        # A stall map used before any place is set up: its stays are said, not dropped.
        assert r["unplaced_assignments"] == 1 and r["complete"] is False and r["unavailable_places"] == 0
    on_mongo([], [stay("A1", "Comet")], check)


def test_usable_occupied_held_and_restricted_are_kept_apart(on_mongo):
    s1, s2, s3 = place("S1"), place("S2"), place("S3")
    p1 = place("North Pasture", kind="pasture", capacity=4)
    q1 = place("Q1", capacity=2, status="quarantined")
    u1 = place("U1", status="unavailable")
    stays = [stay("S1", "Comet"), stay("S2", "Dash", status="hold"),
             stay("S3", "Gone", ended=True),                       # ended: history, not occupancy
             stay("north pasture", "Fern"), stay("North Pasture", "Gale"),   # matched by name, as the stall map does
             stay("Q1", "Echo"), stay("U1", "Ivy"), stay("S3", "Joy", status="vacant")]

    async def check(db, r):
        assert r["usable_capacity"] == {"pasture": rec(4), "stall": rec(3)}
        assert r["occupied"] == {"pasture": rec(2), "stall": rec(1)}
        assert r["held"] == {"pasture": rec(0), "stall": rec(1)}
        assert r["occupancy_rate"] == {"pasture": rec(0.5), "stall": rec(0.6667)}   # hold takes a place, as the row check counts it
        assert r["restricted_capacity"] == {"pasture": rec(0), "stall": rec(2)}
        assert r["in_restricted_places"] == {"pasture": rec(0), "stall": rec(1)}
        assert r["places_without_capacity"] == {"pasture": rec(0), "stall": rec(0)}
        assert r["unavailable_places"] == 1 and r["assignments_on_unavailable_places"] == 1
        assert r["complete"] is True
    on_mongo([s1, s2, s3, p1, q1, u1], stays, check)


def test_one_place_without_a_capacity_makes_the_total_and_rate_unknown(on_mongo):
    places = [place("P1", kind="pasture", capacity=4), place("P2", kind="pasture", capacity=None), place("A1")]
    stays = [stay("P1", "Comet"), stay("P2", "Dash"), stay("A1", "Fern")]

    async def check(db, r):
        assert r["usable_capacity"]["pasture"] == EMPTY and r["occupancy_rate"]["pasture"] == EMPTY
        assert r["places_without_capacity"]["pasture"] == rec(1)
        assert r["occupied"]["pasture"] == rec(2)                    # the horses are still counted
        assert r["usable_capacity"]["stall"] == rec(1) and r["occupancy_rate"]["stall"] == rec(1.0)
    on_mongo(places, stays, check)


def test_a_restricted_place_without_a_capacity_is_unknown_not_zero(on_mongo):
    places = [place("R1", status="restricted", capacity=None), place("R2", status="restricted", capacity=3)]

    async def check(db, r):
        assert r["restricted_capacity"]["stall"] == EMPTY
        assert r["usable_capacity"]["stall"] == EMPTY and r["occupancy_rate"]["stall"] == EMPTY   # no active place
    on_mongo(places, [], check)


def test_rows_the_dictionary_cannot_place_or_name_mark_it_incomplete(on_mongo):
    stays = [stay("Nowhere", "Comet"), stay("A1"), stay("A1", "Dash")]

    async def check(db, r):
        assert r["unplaced_assignments"] == 1 and r["unidentified_assignments"] == 1 and r["complete"] is False
        # The stay with no horse still takes a place, as the stall map's row check counts it.
        assert r["occupied"]["stall"] == rec(2) and r["occupancy_rate"]["stall"] == rec(1.0)
    on_mongo([place("A1", capacity=2)], stays, check)


def test_two_stays_with_no_horse_take_two_places(on_mongo):
    async def check(db, r):
        assert r["occupied"]["stall"] == rec(2) and r["unidentified_assignments"] == 2
    on_mongo([place("A1", capacity=2)], [stay("A1"), stay("A1")], check)


def test_a_stay_with_no_status_occupies_and_hold_is_read_in_any_case(on_mongo):
    no_status = stay("A1", "Comet")
    del no_status["data"]["status"]

    async def check(db, r):
        assert r["occupied"]["stall"] == rec(1) and r["held"]["stall"] == rec(1)
    on_mongo([place("A1", capacity=2)], [no_status, stay("A1", "Dash", status="Hold")], check)


def test_one_horse_is_counted_once_by_id_then_by_name(on_mongo):
    a1 = place("A1", capacity=2)
    stays = [stay("A1", "Comet", horse_id="h1"), stay("A1", "Comet II", horse_id="h1"),   # same id, renamed: one horse
             stay("A1", "Dash"), stay("a1", "DASH")]                                    # no id: same name is one horse

    async def check(db, r):
        assert r["occupied"]["stall"] == rec(2)
    on_mongo([a1], stays, check)


def test_a_stay_linked_by_location_id_counts_on_that_place(on_mongo):
    a1 = place("A1", capacity=1)

    async def check(db, r):
        assert r["occupied"]["stall"] == rec(1) and r["unplaced_assignments"] == 0
    on_mongo([a1], [stay("Old name", "Comet", location_id=a1["id"])], check)


def test_other_barns_retired_places_and_turnout_are_never_read(on_mongo):
    places = [place("A1", capacity=1), place("A1", capacity=9, barn="barn_other"),
              place("Old", capacity=5, status="retired", live=False)]
    stays = [stay("A1", "Comet"), stay("A1", "Dash", barn="barn_other")]

    async def check(db, r):
        await db.pasture_schedules.insert_one({"id": "pb", "barn_id": BARN, "horse_ids": ["h9"], "data": {"status": "active"}})
        again = mc.conform(mc.CAPACITY_SNAPSHOT, await mc.capacity_snapshot(db, BARN))
        for result in (r, again):
            assert result["usable_capacity"] == {"stall": rec(1)} and result["occupied"] == {"stall": rec(1)}
            assert result["unavailable_places"] == 0
    on_mongo(places, stays, check)


def test_the_metric_needs_both_switches(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "report_metrics")
    monkeypatch.delenv("FACILITY_FEATURES", raising=False)
    assert not mc.available(METRIC) and METRIC not in [c.id for c in mc.listed()]
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans")
    assert not mc.available(METRIC)
    monkeypatch.setenv("FACILITY_FEATURES", "locations")
    assert mc.available(METRIC)
    monkeypatch.delenv("COMMS_FEATURES")
    assert not mc.available(METRIC)
    assert asyncio.run(mc.serve(METRIC, None, {"barn_id": BARN})) is None


def test_the_contract_names_its_denominator_and_answers_now_only():
    c = mc.CAPACITY_SNAPSHOT
    assert c.aggregation == "ratio" and "every one of them has a capacity" in c.denominator
    assert "past date is not answered" in c.date_basis
    assert {s.collection for s in c.sources} == {"facility_locations", "stall_assignments", "horses"}   # never pasture_schedules
    assert all(kind == "recorded" for _, kind in c.series)
    assert [name for name, _ in c.series] == list(SERIES)                   # over_capacity included
    assert "usable capacity" in c.title and "usable places" not in c.title  # it sums capacity; it doesn't count places


# Review 1: the rate counts each place as the stall map's row check does, one place at a time.


def test_an_over_full_place_never_cancels_out_a_free_one(on_mongo):
    """A place can hold more stays than its capacity (its capacity was lowered later, or rows from before the location
    dictionary): it counts as full, never more, and the horses beyond it are said apart. A free place stays free."""
    async def check(db, r):
        assert r["occupancy_rate"]["stall"] == rec(0.5)                 # S1 full, S2 free: half taken, not 100%
        assert r["over_capacity"]["stall"] == rec(1)                    # the second horse in S1, said apart
        assert r["occupied"]["stall"] == rec(2)
    on_mongo([place("S1", capacity=1), place("S2", capacity=1)], [stay("S1", "Comet"), stay("S1", "Dash")], check)


def test_the_rate_counts_stays_place_by_place_as_the_row_check_does(on_mongo):
    """One horse with a stay in each of two places: the stall map refuses a new horse into either, so both are taken."""
    async def check(db, r):
        assert r["occupancy_rate"]["stall"] == rec(1.0)
        assert r["occupied"]["stall"] == rec(1)                         # still one horse in
        assert r["over_capacity"]["stall"] == rec(0)
    on_mongo([place("S1", capacity=1), place("S2", capacity=1)], [stay("S1", "Comet"), stay("S2", "Comet")], check)


def test_a_horse_in_one_place_and_held_in_another_is_counted_once(on_mongo):
    """Horses in and held are kept apart: a horse that is in counts as in, even with another place held for it."""
    async def check(db, r):
        assert r["occupied"]["stall"] == rec(1) and r["held"]["stall"] == rec(0)
        assert r["occupancy_rate"]["stall"] == rec(1.0)                 # the held place is still taken
    on_mongo([place("S1", capacity=1), place("S2", capacity=1)],
             [stay("S1", "Comet"), stay("S2", "Comet", status="hold")], check)


def test_a_stay_with_no_horse_on_an_unavailable_place_gets_one_note(on_mongo):
    """It's left out as a stay on an unavailable place; it isn't also counted as a horse, and it doesn't make the
    answer incomplete."""
    async def check(db, r):
        assert r["assignments_on_unavailable_places"] == 1 and r["unidentified_assignments"] == 0
        assert r["complete"] is True
    on_mongo([place("S1", capacity=1), place("U1", capacity=1, status="unavailable")], [stay("U1")], check)


def test_a_stay_with_no_horse_on_a_usable_place_makes_the_answer_incomplete(on_mongo):
    async def check(db, r):
        assert r["unidentified_assignments"] == 1 and r["unplaced_assignments"] == 0 and r["complete"] is False
    on_mongo([place("S1", capacity=1)], [stay("S1")], check)


def test_the_place_bound_refuses_rather_than_read_part(on_mongo):
    """Up to the bound everything is read; one more and the read is refused, never a partial answer."""
    from fastapi import HTTPException
    assert mc.CAPACITY_MAX_PLACES == 5000                      # the bound the PR states; a change is deliberate
    at_bound = [place(f"P{i}") for i in range(mc.CAPACITY_MAX_PLACES)]

    async def check(db, r):
        assert r["usable_capacity"]["stall"] == rec(mc.CAPACITY_MAX_PLACES)
        await db.facility_locations.insert_one(place("one-more"))
        with pytest.raises(HTTPException) as refused:
            await mc.capacity_snapshot(db, BARN)
        assert refused.value.status_code == 409
    on_mongo(at_bound, [], check)


def test_a_barn_clock_that_cannot_be_read_never_withholds_the_counts(on_mongo, monkeypatch):
    import core.barn_clock as barn_clock

    async def broken(db, barn_id):
        raise RuntimeError("no clock")
    monkeypatch.setattr(barn_clock, "barn_zone", broken)

    async def check(db, r):
        assert r["time_zone"] is None and r["usable_capacity"]["stall"] == rec(1)
    on_mongo([place("S1")], [], check)


# End to end: places and stays written by their own routes, read through the analytics route.


def _h(uid, role):
    from core.auth import create_token
    return {"Authorization": f"Bearer {create_token(uid, role, BARN)}", "Content-Type": "application/json"}


@pytest.fixture
def app_db(isolated_app_database, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "report_metrics")
    monkeypatch.setenv("FACILITY_FEATURES", "locations")
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Capacity Barn", "status": "active", "timezone": "America/Chicago"})
    for uid, role in (("mgr_cap", "barn_manager"), ("own_cap", "horse_owner")):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active"})
    return db


def test_places_and_stays_made_through_the_app_are_read_as_capacity(client, app_db):
    mgr = _h("mgr_cap", "barn_manager")
    for name, kind, cap in (("A1", "stall", 1), ("A2", "stall", 1), ("Back Paddock", "paddock", None)):
        made = client.post("/api/facility-locations", headers=mgr, json={"request_id": "req-" + name, "name": name, "kind": kind,
                                                                         "parent_id": None, "capacity": cap})
        assert made.status_code == 200, made.text
    stalls = "/api/feature-modules/stall-map"
    first = client.post(f"{stalls}/records", headers=mgr, json={"data": {"stall_id": "A1", "horse_name": "Comet", "status": "occupied"}})
    assert first.status_code == 200, first.text
    assert client.post(f"{stalls}/records", headers=mgr,
                       json={"data": {"stall_id": "Back Paddock", "horse_name": "Dash", "status": "occupied"}}).status_code == 200
    moving = client.post(f"{stalls}/records", headers=mgr, json={"data": {"stall_id": "A2", "horse_name": "Fern", "status": "occupied"}})
    record = moving.json()
    record = record.get("record", record)
    version = next(r for r in client.get(stalls, headers=mgr).json()["records"] if r["id"] == record["id"])["record_version"]
    ended = client.delete(f"{stalls}/records/{record['id']}?reason=Moved%20to%20pasture", headers={**mgr, "If-Match": version})
    assert ended.status_code == 200, ended.text

    listed = client.get("/api/analytics/metrics", headers=mgr).json()["metrics"]
    assert METRIC in [m["id"] for m in listed]
    r = client.get(f"/api/analytics/metrics/{METRIC}", headers=mgr)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["usable_capacity"] == {"paddock": EMPTY, "stall": rec(2)}
    assert body["occupied"] == {"paddock": rec(1), "stall": rec(1)}     # Fern's ended stay is history
    assert body["occupancy_rate"] == {"paddock": EMPTY, "stall": rec(0.5)}
    assert body["places_without_capacity"]["paddock"] == rec(1)
    assert body["time_zone"] == "America/Chicago" and body["complete"] is True
    assert client.get(f"/api/analytics/metrics/{METRIC}", headers=_h("own_cap", "horse_owner")).status_code == 403


# Review 4: the restricted column counts horses in or held there, each horse once.


def test_a_hold_on_a_restricted_place_is_counted_there_and_each_horse_once(on_mongo):
    q1 = place("Q1", capacity=3, status="quarantined")
    r1 = place("R1", capacity=2, status="restricted")
    stays = [stay("Q1", "Echo"), stay("Q1", "Fern", status="hold"),          # one in, one held: two horses
             stay("Q1", "Echo", status="hold"),                               # Echo again: still one horse
             stay("R1", "Echo", status="hold"),                               # and on another restricted place: still one
             stay("R1", "Gale", status="hold")]                               # a hold on a restricted (not quarantined) place

    async def check(db, r):
        assert r["in_restricted_places"] == {"stall": rec(3)}                 # Echo, Fern, Gale
        assert r["restricted_capacity"] == {"stall": rec(5)}
        assert r["occupied"] == {"stall": rec(0)} and r["held"] == {"stall": rec(0)}   # never counted as usable
    on_mongo([q1, r1], stays, check)


# Review 6: the docstring's claims, each pinned.


def test_in_and_held_are_kept_apart_within_each_kind_only(on_mongo):
    """A horse in a stall and held on a paddock is in among stalls and held among paddocks."""
    s1, p1 = place("S1"), place("P1", kind="paddock", capacity=2)

    async def check(db, r):
        assert r["occupied"] == {"paddock": rec(0), "stall": rec(1)}
        assert r["held"] == {"paddock": rec(1), "stall": rec(0)}
    on_mongo([s1, p1], [stay("S1", "Comet"), stay("P1", "Comet", status="hold")], check)


def test_only_usable_places_count_as_missing_a_capacity(on_mongo):
    """A restricted place with no capacity isn't counted there: a kind with no usable place reads as having none."""
    r1 = place("R1", capacity=None, status="restricted")

    async def check(db, r):
        assert r["places_without_capacity"] == {"stall": rec(0)}            # so the card says "No usable places"
    on_mongo([r1], [], check)


@pytest.mark.parametrize("flags,expected", [("locations", 2), ("locations,location_ids", 1)])
def test_the_server_stamped_horse_id_is_read_under_location_ids(on_mongo, monkeypatch, flags, expected):
    """With no horse records, the index names no current horse and the row's own key is used: a row whose data names
    the horse only by name carries the id the server stamped on it under FACILITY_FEATURES=location_ids only, as the
    stall map compares it (fl._compared). A current horse is read by its stamped id whatever the flag says."""
    monkeypatch.setenv("FACILITY_FEATURES", flags)
    s1, s2 = place("S1", capacity=2), place("S2", capacity=2)
    by_name = stay("S1", "Comet")
    by_name["horse_id"] = "h1"                                         # stamped by the server on the row
    by_id = stay("S2", "Comet II", horse_id="h1")

    async def check(db, r):
        assert r["occupied"] == {"stall": rec(expected)}
    on_mongo([s1, s2], [by_name, by_id], check)


# ---------------- Review 8: one horse as the stall map's admission check reads it (after #1887) ----------------

def horse(hid, name, merged_into=None, barn=BARN):
    row = {"id": hid, "barn_id": barn, "name": name}
    if merged_into:
        row.update(lifecycle_state="merged", merged_into_horse_id=merged_into)
    return row


@pytest.mark.parametrize("second", ["occupied", "hold"])
def test_a_merged_horses_stay_counts_as_the_horse_it_was_merged_into(on_mongo, second):
    """#1887 lets two profiles with open stalls on the same place merge; the stay left on the merged profile is the
    survivor's, as the stall map's admission check (location_ids.Index.stored) and the board read it."""
    spare = place("Spare", capacity=2)
    stays = [stay("Spare", "Old", horse_id="h_old"), stay("Spare", "Kept", horse_id="h_kept", status=second)]

    async def check(db, r):
        assert r["occupied"] == {"stall": rec(1)} and r["held"] == {"stall": rec(0)}
    on_mongo([spare], stays, check, horses=[horse("h_old", "Old", merged_into="h_kept"), horse("h_kept", "Kept")])


def test_a_name_only_stay_and_an_id_stay_for_one_current_horse_count_once(on_mongo):
    """A row naming the horse only by name is the one current horse with that name, as admission reads it."""
    a1, a2 = place("A1", capacity=1), place("A2", capacity=1)

    async def check(db, r):
        assert r["occupied"] == {"stall": rec(1)}
    on_mongo([a1, a2], [stay("A1", "Comet", horse_id="h1"), stay("A2", "comet")], check, horses=[horse("h1", "Comet")])


def test_a_name_two_current_horses_share_still_counts_by_name(on_mongo):
    """Where the name can't be tied to one horse, the stay is counted by its name, as before."""
    a1 = place("A1", capacity=2)

    async def check(db, r):
        assert r["occupied"] == {"stall": rec(1)}
    on_mongo([a1], [stay("A1", "Comet"), stay("A1", "COMET")], check,
             horses=[horse("h1", "Comet"), horse("h2", "Comet")])


def test_the_id_stamped_on_the_row_comes_before_the_one_in_its_data(on_mongo):
    """Admission reads the row's own horse_id first, whatever FACILITY_FEATURES=location_ids says; a row written
    directly with two different ids counts as the stamped one."""
    a1, a2 = place("A1", capacity=1), place("A2", capacity=1)
    two_ids = stay("A1", "Comet", horse_id="h2")
    two_ids["horse_id"] = "h1"

    async def check(db, r):
        assert r["occupied"] == {"stall": rec(1)}
    on_mongo([a1, a2], [two_ids, stay("A2", "Comet", horse_id="h1")], check,
             horses=[horse("h1", "Comet"), horse("h2", "Dash")])


def test_the_contract_says_planned_placements_are_not_counted():
    """#1887's admission check also counts approved placements toward a place being full; this metric counts
    assignments only, and says so (review 8, a decision for the lead)."""
    c = mc.CAPACITY_SNAPSHOT
    assert "placement" in c.numerator and "full-place check" not in c.numerator


# ---------------- Review 9: one key per horse, occupants over capacity, and identities the index can't read -------

def test_one_horse_read_two_ways_gets_one_key(on_mongo):
    """A row whose stamped id names an archived horse falls back to the id in its data; the same horse read through
    the index on another row must land on the same key, so it isn't counted as both in and held."""
    s1, s2 = place("S1", capacity=1), place("S2", capacity=1)
    odd = stay("S1", "Comet", horse_id="h_x")
    odd["horse_id"] = "h_gone"                                         # a direct write: stamped id of an archived horse
    archived = {**horse("h_gone", "Old"), "archived_at": "2026-10-01T00:00:00+00:00"}

    async def check(db, r):
        assert r["occupied"] == {"stall": rec(1)} and r["held"] == {"stall": rec(0)}
    on_mongo([s1, s2], [odd, stay("S2", "Comet", horse_id="h_x", status="hold")], check,
             horses=[archived, horse("h_x", "Comet")])


def test_a_merged_pair_on_a_one_horse_place_is_not_over_capacity(on_mongo):
    """#1887's location edit lets a place holding a merged pair be set to capacity 1 (it counts horses); the place is
    full, not over: a horse's stays on one place count once beyond its capacity."""
    spare = place("Spare", capacity=1)

    async def check(db, r):
        assert r["occupied"] == {"stall": rec(1)} and r["occupancy_rate"] == {"stall": rec(1.0)}
        assert r["over_capacity"] == {"stall": rec(0)}
    on_mongo([spare], [stay("Spare", "Old", horse_id="h_old"), stay("Spare", "Kept", horse_id="h_kept")], check,
             horses=[horse("h_old", "Old", merged_into="h_kept"), horse("h_kept", "Kept")])


def test_two_horses_on_a_one_horse_place_are_still_over_capacity(on_mongo):
    spare = place("Spare", capacity=1)

    async def check(db, r):
        assert r["occupancy_rate"] == {"stall": rec(1.0)} and r["over_capacity"] == {"stall": rec(1)}
    on_mongo([spare], [stay("Spare", "Ada", horse_id="h1"), stay("Spare", "Bea", horse_id="h2")], check,
             horses=[horse("h1", "Ada"), horse("h2", "Bea")])


def test_a_horse_record_without_an_id_never_withholds_the_counts(on_mongo):
    """The horse index can't be built over a record without an id; the counts are still answered, by each row's own
    key."""
    a1 = place("A1", capacity=1)

    async def check(db, r):
        assert r["occupied"] == {"stall": rec(1)}
    on_mongo([a1], [stay("A1", "Comet", horse_id="h1")], check,
             horses=[horse("h1", "Comet"), {"barn_id": BARN, "name": "No id"}])


@pytest.mark.parametrize("second", ["id-of-the-archived-horse", "its-name"])
def test_an_archived_horses_stay_keeps_its_own_key(on_mongo, second):
    """The index holds current horses only: an archived horse's row keeps its own key, and its name isn't tied to it
    or to a current horse that shares the name."""
    a1, a2 = place("A1", capacity=1), place("A2", capacity=1)
    gone = {**horse("h1", "Comet"), "archived_at": "2026-10-01T00:00:00+00:00"}
    other = stay("A2", "Comet", horse_id="h2") if second == "id-of-the-archived-horse" else stay("A2", "Comet")

    async def check(db, r):
        assert r["occupied"] == {"stall": rec(2)}
    on_mongo([a1, a2], [stay("A1", "Comet", horse_id="h1"), other], check,
             horses=[gone] + ([horse("h2", "Comet")] if second == "id-of-the-archived-horse" else []))


def test_a_nickname_names_the_horse(on_mongo):
    a1, a2 = place("A1", capacity=1), place("A2", capacity=1)

    async def check(db, r):
        assert r["occupied"] == {"stall": rec(1)}
    on_mongo([a1, a2], [stay("A1", "Comet Star", horse_id="h1"), stay("A2", "comet")], check,
             horses=[{**horse("h1", "Comet Star"), "barn_name": "Comet"}])


def test_a_shared_name_never_picks_one_of_the_horses(on_mongo):
    a1, a2 = place("A1", capacity=1), place("A2", capacity=1)

    async def check(db, r):
        assert r["occupied"] == {"stall": rec(2)}
    on_mongo([a1, a2], [stay("A1", "Comet", horse_id="h1"), stay("A2", "Comet")], check,
             horses=[horse("h1", "Comet"), horse("h2", "Comet")])


# ---------------- Reviews 10 and 11: over capacity counts the horses shown; what the index can't read is said ----

def _no_horse(stall, with_id=True):
    row = stay(stall)
    if not with_id:
        row.pop("id")
    return row


@pytest.mark.parametrize("case,horses_in", [("shared-name", 1), ("archived-id", 1), ("no-horse-no-row-id", 2),
                                             ("no-horse", 2)])
def test_over_capacity_counts_the_horses_the_card_shows(on_mongo, case, horses_in):
    """over_capacity counts, per place, the same horses as Horses in and Held (review 11): rows the index can't name
    are one horse by their own key (a shared name, an archived horse's id), and each stay with no horse is one horse.
    #1887's location edit counts such named rows one per row instead; the docstring says so."""
    a1 = place("A1", capacity=1)
    rows, horses = {
        "shared-name": ([stay("A1", "Comet"), stay("A1", "COMET")], [horse("h1", "Comet"), horse("h2", "Comet")]),
        "archived-id": ([stay("A1", "Old", horse_id="h_gone"), stay("A1", "Old", horse_id="h_gone")],
                        [{**horse("h_gone", "Old"), "archived_at": "2026-10-01T00:00:00+00:00"}]),
        "no-horse-no-row-id": ([_no_horse("A1", False), _no_horse("A1", False)], []),
        "no-horse": ([_no_horse("A1"), _no_horse("A1")], []),
    }[case]

    async def check(db, r):
        assert r["occupancy_rate"] == {"stall": rec(1.0)} and r["occupied"] == {"stall": rec(horses_in)}
        assert r["over_capacity"] == {"stall": rec(horses_in - 1)}           # one place: never more over than in
        if case.startswith("no-horse"):
            assert r["unidentified_assignments"] == 2                       # one horse each, an id-less row included
    on_mongo([a1], rows, check, horses=horses)


def test_an_unreadable_horse_index_with_nothing_to_count_leaves_the_answer_complete(on_mongo):
    async def check(db, r):
        assert r["horse_index_unreadable"] is True and r["complete"] is True
    on_mongo([place("A1")], [], check, horses=[{"barn_id": BARN, "name": "No id"}])


def test_an_unreadable_horse_index_is_said_and_the_answer_incomplete(on_mongo):
    a1 = place("A1", capacity=1)

    async def check(db, r):
        assert r["horse_index_unreadable"] is True and r["complete"] is False
        assert r["occupied"] == {"stall": rec(1)}
    on_mongo([a1], [stay("A1", "Comet", horse_id="h1")], check,
             horses=[horse("h1", "Comet"), {"barn_id": BARN, "name": "No id"}])


def test_a_readable_horse_index_is_said_as_read(on_mongo):
    async def check(db, r):
        assert r["horse_index_unreadable"] is False and r["complete"] is True
    on_mongo([place("A1")], [stay("A1", "Comet", horse_id="h1")], check, horses=[horse("h1", "Comet")])


def test_a_horse_id_stored_as_a_number_is_read(on_mongo):
    a1, a2 = place("A1", capacity=1), place("A2", capacity=1)

    async def check(db, r):
        assert r["occupied"] == {"stall": rec(1)}
    on_mongo([a1, a2], [stay("A1", "Comet")], check, horses=[{"id": 7, "barn_id": BARN, "name": "Comet"}])


def test_the_contract_counts_horses_over_capacity():
    c = mc.CAPACITY_SNAPSHOT
    assert "horses (over capacity" in c.unit and "stays (over capacity)" not in c.unit
    assert "horses beyond a capacity are over_capacity" in c.numerator


# ---------------- Review 12: what the unreadable-index flag counts, holds over capacity, horses on two places -----

@pytest.mark.parametrize("rows", ["vacant", "on-an-unavailable-place"])
def test_an_unreadable_index_with_no_horse_counted_leaves_the_answer_complete(on_mongo, rows):
    a1, gone = place("A1"), place("Gone", status="unavailable")
    row = stay("A1", "Comet", status="vacant") if rows == "vacant" else stay("Gone", "Comet")

    async def check(db, r):
        assert r["horse_index_unreadable"] is True and r["complete"] is True
    on_mongo([a1, gone], [row], check, horses=[{"barn_id": BARN, "name": "No id"}])


def test_holds_beyond_a_places_capacity_are_over_capacity(on_mongo):
    async def check(db, r):
        assert r["held"] == {"stall": rec(2)} and r["over_capacity"] == {"stall": rec(1)}
    on_mongo([place("A1", capacity=1)], [stay("A1", "Ada", status="hold"), stay("A1", "Bea", status="hold")], check)


def test_a_horse_on_two_over_full_places_counts_on_each(on_mongo):
    """Summed place by place: rows the stall map's own checks now refuse (a horse in two places) count on each."""
    s1, s2 = place("S1", capacity=1), place("S2", capacity=1)
    rows = [stay(name, horse, horse_id=hid) for name in ("S1", "S2") for horse, hid in (("Ada", "h1"), ("Bea", "h2"))]

    async def check(db, r):
        assert r["occupied"] == {"stall": rec(2)} and r["over_capacity"] == {"stall": rec(2)}
    on_mongo([s1, s2], rows, check, horses=[horse("h1", "Ada"), horse("h2", "Bea")])


# ---------------- CodeRabbit on #1893: a stored location id that is no id ------------------------------------------

@pytest.mark.parametrize("stored", [["loc_x"], {"id": "loc_x"}], ids=["list", "dict"])
def test_a_location_id_that_is_not_an_id_falls_back_to_the_name(on_mongo, stored):
    """A row saved while locations was off keeps the data.location_id it was sent. The stall map compares it
    (fl._on_location), so a list or a dict never names a place and the row is on its place by name. The metric reads
    it the same way, rather than failing for the whole barn."""
    row = stay("A1", "Comet")
    row["data"]["location_id"] = stored

    async def check(db, r):
        assert r["occupied"] == {"stall": rec(1)} and r["unplaced_assignments"] == 0 and r["complete"] is True
    on_mongo([place("A1")], [row], check)
