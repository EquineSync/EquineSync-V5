"""FF-37-R003 PR 2: a dry lot is its own kind of place, so the capacity report keeps it apart (FACILITY_FEATURES=drylot_kind).

FF-37-R003's behaviour: "Separate stall/pasture/drylot categories and actual residence ... Unknown denominator is not
0%." Places' kinds had a paddock and a pasture but no dry lot, so a dry lot had to be recorded as one of those and was
counted with them. With ``drylot_kind`` on, ``drylot`` is a kind a place may have (core/facility_locations.KINDS and
the card's list), and the capacity report (core/metric_contracts.capacity_snapshot) gives it its own line. Off,
nothing changes: ``drylot`` is refused as before and the card offers today's kinds.

Real app and MongoDB, through the places' and stall map's own routes and the analytics route, as in
test_capacity_snapshot_metric.py.
"""
import pytest

from core import facility_locations as fl
from test_capacity_snapshot_metric import BARN, EMPTY, METRIC, _h, app_db, rec  # noqa: F401  (app_db is a fixture)

PLACES = "/api/facility-locations"
STALLS = "/api/feature-modules/stall-map"


def make(client, who, name, kind, capacity):
    return client.post(PLACES, headers=who, json={"request_id": "req-" + name, "name": name, "kind": kind,
                                                  "parent_id": None, "capacity": capacity})


def occupy(client, who, place, horse):
    made = client.post(f"{STALLS}/records", headers=who, json={"data": {"stall_id": place, "horse_name": horse,
                                                                         "status": "occupied"}})
    assert made.status_code == 200, made.text


@pytest.fixture
def drylot(app_db, monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "locations,drylot_kind")
    return app_db


def kinds_offered(client, who):
    r = client.get(f"{PLACES}/capabilities", headers=who)
    assert r.status_code == 200, r.text
    return r.json()["kinds"]


def test_switched_on_a_dry_lot_is_a_kind_and_the_card_offers_it_after_pasture(client, drylot):
    mgr = _h("mgr_cap", "barn_manager")
    offered = kinds_offered(client, mgr)
    assert offered == ["barn", "wing", "stall", "paddock", "pasture", "drylot", "arena", "wash_rack", "area"]
    made = make(client, mgr, "Dry Lot", "drylot", 3)
    assert made.status_code == 200, made.text
    assert made.json()["kind"] == "drylot"


def test_the_capacity_report_keeps_a_dry_lot_apart_from_stalls_and_pastures(client, drylot):
    """FF-37-AC003's fixture with a dry lot: 8 stalls with 6 residents, a pasture with 4 and no capacity set, and a
    dry lot of 3 with 2. Stalls read 6/8, the pasture's rate is unknown (never 0%), and the dry lot reads 2/3 on its own
    line, counted with neither."""
    mgr = _h("mgr_cap", "barn_manager")
    for n in range(1, 9):
        assert make(client, mgr, f"S{n}", "stall", 1).status_code == 200
    assert make(client, mgr, "North Pasture", "pasture", None).status_code == 200
    assert make(client, mgr, "Dry Lot", "drylot", 3).status_code == 200
    for n, horse in enumerate(("Ash", "Bay", "Cob", "Dun", "Elm", "Fox"), start=1):
        occupy(client, mgr, f"S{n}", horse)
    for horse in ("Gil", "Hal", "Ivy", "Jet"):
        occupy(client, mgr, "North Pasture", horse)
    for horse in ("Kit", "Lux"):
        occupy(client, mgr, "Dry Lot", horse)

    r = client.get(f"/api/analytics/metrics/{METRIC}", headers=mgr)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["usable_capacity"] == {"drylot": rec(3), "pasture": EMPTY, "stall": rec(8)}
    assert body["occupied"] == {"drylot": rec(2), "pasture": rec(4), "stall": rec(6)}
    assert body["occupancy_rate"] == {"drylot": rec(0.6667), "pasture": EMPTY, "stall": rec(0.75)}
    assert body["places_without_capacity"]["pasture"] == rec(1)


def test_switched_off_a_dry_lot_is_refused_and_nothing_else_changes(client, app_db):
    mgr = _h("mgr_cap", "barn_manager")
    assert kinds_offered(client, mgr) == list(fl.KINDS)
    refused = make(client, mgr, "Dry Lot", "drylot", 3)
    assert refused.status_code == 422, refused.text
    assert "drylot" not in refused.text.split("one of:")[-1]
    assert make(client, mgr, "Dry Lot", "paddock", 3).status_code == 200   # today's way still works


def test_a_place_can_be_moved_to_the_dry_lot_kind_only_with_the_switch_on(client, app_db, monkeypatch):
    mgr = _h("mgr_cap", "barn_manager")
    made = make(client, mgr, "Dry Lot", "paddock", 3).json()
    off = client.patch(f"{PLACES}/{made['id']}", headers=mgr, json={"version": made["version"], "kind": "drylot"})
    assert off.status_code == 422, off.text
    monkeypatch.setenv("FACILITY_FEATURES", "locations,drylot_kind")
    on = client.patch(f"{PLACES}/{made['id']}", headers=mgr, json={"version": made["version"], "kind": "drylot"})
    assert on.status_code == 200 and on.json()["kind"] == "drylot", on.text
