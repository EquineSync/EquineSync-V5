"""FF-17-R003: source-grounded ride times — import, review, apply exactly once.

Real app and MongoDB (replica set for the apply transaction).
"""
from __future__ import annotations

import pytest

from core import training_events as te
from core import training_event_ride_times as rt
from core.auth import create_token

BARN = "barn_rt"
ROOT = "/api/training-events"
ROLES = {"trainer_rt": "trainer", "owner_rt": "horse_owner"}


def h(user="trainer_rt"):
    return {"Authorization": f"Bearer {create_token(user, ROLES[user], BARN)}", "Content-Type": "application/json"}


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


def code(response):
    return response.json()["detail"]["code"]


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "events")


@pytest.fixture
def db(isolated_app_database):
    d = isolated_app_database
    d.barns.insert_one({"id": BARN, "name": "RT Barn", "status": "active"})
    for uid, role in ROLES.items():
        d.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                            "email_verified": True, "account_status": "active", "role_status": "active"})
    d.riders.insert_many([
        {"id": "r1", "barn_id": BARN, "full_name": "Ada Lane", "minor_status": "adult", "account_user_id": "owner_rt"},
        {"id": "r2", "barn_id": BARN, "full_name": "Bea Moss", "minor_status": "adult"},
        {"id": "r3", "barn_id": BARN, "full_name": "Ada Lane", "minor_status": "adult"},  # same name as r1
    ])
    d.horses.insert_many([{"id": "h1", "barn_id": BARN, "name": "Bramble"}, {"id": "h2", "barn_id": BARN, "name": "Clover"},
                          {"id": "h3", "barn_id": BARN, "name": "Dune"}])
    return d


@pytest.fixture
def event(client, db, on):
    made = ok(client.post(ROOT, headers=h(), json={"request_id": "rt-event", "title": "Fall show", "start_date": "2026-11-14",
                                                   "divisions": [{"name": "Hunter 2'6"}, {"name": "Equitation"}]}))
    opened = ok(client.post(f"{ROOT}/{made['id']}/status", headers=h(),
                            json={"request_id": "rt-open", "version": made["version"], "status": "open"}))
    for rid, rider, horse, div in (("rt-e1-req", "r1", "h1", 0), ("rt-e2-req", "r2", "h2", 0), ("rt-e3-req", "r1", "h1", 1)):
        ok(client.post(f"{ROOT}/{opened['id']}/entries", headers=h(), json={
            "request_id": rid, "intent": "enter", "rider_id": rider, "horse_id": horse, "division_id": opened["divisions"][div]["id"]}))
    return opened


ROWS = [
    {"rider_name": "Ada Lane", "horse_name": "Bramble", "division_name": "Hunter 2'6", "ride_time": "2026-11-14T09:10", "ring": "Ring 1"},
    {"rider_name": "  bea   moss ", "horse_name": "CLOVER", "division_name": "hunter 2'6", "ride_time": "2026-11-14T09:14", "ring": "Ring 1"},
    {"rider_name": "Cy Unknown", "horse_name": "Dune", "division_name": "Hunter 2'6", "ride_time": "2026-11-14T09:18", "ring": "Ring 1"},
    {"rider_name": "Ada Lane", "horse_name": "Bramble", "division_name": "Equitation", "ride_time": "14 Nov 10am", "ring": "Ring 2"},
]


def make_import(client, event, rows=ROWS, rid="rt-import", version="Prize list v2, 12 Nov 10:00"):
    return ok(client.post(f"{ROOT}/{event['id']}/ride-time-imports", headers=h(),
                          json={"request_id": rid, "source_name": "Show office", "source_version": version, "rows": rows}))


def apply(client, event, view, rows, rid="rt-apply"):
    return client.post(f"{ROOT}/{event['id']}/ride-time-imports/{view['id']}/apply", headers=h(),
                       json={"request_id": rid, "import_version": view["import_version"], "rows": rows})


def entry_for(client, event, rider, division_index):
    division = event["divisions"][division_index]["id"]
    return next(e for e in ok(client.get(f"{ROOT}/{event['id']}", headers=h()))["entries"]
                if e["rider_id"] == rider and e["division_id"] == division)


def test_rows_are_matched_per_pair_and_division_and_problems_are_held(client, event):
    view = make_import(client, event)
    assert [r["state"] for r in view["rows"]] == ["matched", "matched", "unmatched", "invalid"]
    assert view["counts"] == {"matched": 2, "unmatched": 1, "conflicting": 0, "invalid": 1}
    assert view["source_version"] == "Prize list v2, 12 Nov 10:00" and view["status"] == "review"
    assert [c["to"]["at"] for c in view["changes"]] == ["2026-11-14T09:10", "2026-11-14T09:14"]
    assert all(c["from"]["at"] is None and c["changes"] for c in view["changes"])


def test_ambiguous_pairs_and_double_claims_are_conflicting(client, db, event):
    ok(client.post(f"{ROOT}/{event['id']}/entries", headers=h(), json={
        "request_id": "rt-twin", "intent": "enter", "rider_id": "r3", "horse_id": "h1", "division_id": event["divisions"][1]["id"]}))
    rows = [ROWS[0], {**ROWS[0], "ride_time": "2026-11-14T11:00"},
            {"rider_name": "Ada Lane", "horse_name": "Bramble", "division_name": "Equitation", "ride_time": "2026-11-14T10:00", "ring": "2"}]
    view = make_import(client, event, rows=rows, rid="rt-conflict")
    assert [r["state"] for r in view["rows"]] == ["conflicting", "conflicting", "conflicting"]
    assert apply(client, event, view, [1]).status_code == 409


def test_applying_selected_matched_rows_records_the_source_once(client, db, event):
    view = make_import(client, event)
    applied = ok(apply(client, event, view, [1]))
    assert applied["status"] == "applied" and applied["applied_rows"] == [1]
    first = entry_for(client, event, "r1", 0)
    assert first["ride_time"]["at"] == "2026-11-14T09:10" and first["ride_time"]["source_version"] == "Prize list v2, 12 Nov 10:00"
    assert first["ride_time"]["source_import_id"] == view["id"]
    assert entry_for(client, event, "r2", 0).get("ride_time") is None  # row 2 matched but was not selected
    replay = ok(apply(client, event, view, [1]))
    assert replay["applied_rows"] == [1] and entry_for(client, event, "r1", 0)["version"] == first["version"]
    reused = apply(client, event, view, [1, 2])
    assert reused.status_code == 409 and code(reused) == "request_id_reused"
    again = apply(client, event, view, [2], rid="rt-apply-2")
    assert again.status_code == 409 and code(again) == "import_already_applied"


@pytest.mark.parametrize("rows", [[3], [4], [99]])
def test_only_matched_rows_can_be_applied_and_nothing_changes_otherwise(client, db, event, rows):
    view = make_import(client, event)
    refused = apply(client, event, view, [1] + rows)
    assert refused.status_code == 409 and code(refused) == "row_not_matched"
    assert entry_for(client, event, "r1", 0).get("ride_time") is None
    assert db[rt.IMPORTS].find_one({"id": view["id"]})["status"] == "review"


def test_entries_changing_after_review_make_the_import_stale(client, db, event):
    view = make_import(client, event)
    leaving = entry_for(client, event, "r2", 0)
    ok(client.post(f"{ROOT}/{event['id']}/entries/{leaving['id']}/withdraw", headers=h(),
                   json={"request_id": "rt-leave", "version": leaving["version"], "reason": "Lame"}))
    refused = apply(client, event, view, [1])
    assert refused.status_code == 409 and code(refused) == "import_changed"
    fresh = refused.json()["detail"]["current"]
    assert [r["state"] for r in fresh["rows"]][:2] == ["matched", "unmatched"]
    assert entry_for(client, event, "r1", 0).get("ride_time") is None


def test_a_later_import_shows_the_change_from_the_earlier_source(client, db, event):
    ok(apply(client, event, make_import(client, event), [1]))
    later = make_import(client, event, rows=[{**ROWS[0], "ride_time": "2026-11-14T09:40", "ring": "Ring 3"}],
                        rid="rt-import-2", version="Prize list v3, 13 Nov 08:00")
    change = later["changes"][0]
    assert change["from"] == {"at": "2026-11-14T09:10", "ring": "Ring 1", "source_version": "Prize list v2, 12 Nov 10:00"}
    assert change["to"] == {"at": "2026-11-14T09:40", "ring": "Ring 3"} and change["changes"] is True
    ok(apply(client, event, later, [1], rid="rt-apply-3"))
    assert entry_for(client, event, "r1", 0)["ride_time"]["source_version"] == "Prize list v3, 13 Nov 08:00"


def test_the_import_record_is_immutable_and_idempotent(client, db, event):
    first = make_import(client, event)
    again = make_import(client, event)
    assert again["id"] == first["id"] and db[rt.IMPORTS].count_documents({}) == 1
    reused = client.post(f"{ROOT}/{event['id']}/ride-time-imports", headers=h(),
                         json={"request_id": "rt-import", "source_name": "Show office", "source_version": "Other", "rows": ROWS})
    assert reused.status_code == 409 and code(reused) == "request_id_reused"


@pytest.mark.parametrize("body", [{"source_version": "v1", "rows": ROWS}, {"source_name": "x", "rows": ROWS},
                                  {"source_name": "x", "source_version": "v", "rows": []},
                                  {"source_name": "x", "source_version": "v", "rows": [{"rider_name": "a", "extra": 1}]}])
def test_imports_need_a_source_name_version_and_clean_rows(client, event, body):
    assert client.post(f"{ROOT}/{event['id']}/ride-time-imports", headers=h(), json={"request_id": "rt-bad", **body}).status_code == 422


def test_participants_cannot_import_or_apply_but_see_their_own_ride_time(client, db, event):
    assert client.post(f"{ROOT}/{event['id']}/ride-time-imports", headers=h("owner_rt"),
                       json={"request_id": "rt-owner", "source_name": "x", "source_version": "v", "rows": ROWS}).status_code == 403
    ok(apply(client, event, make_import(client, event), [1]))
    mine = ok(client.get(f"{ROOT}/{event['id']}", headers=h("owner_rt")))["my_entries"]
    assert {e["ride_time"]["at"] for e in mine if e.get("ride_time")} == {"2026-11-14T09:10"}


def test_a_reviewer_removed_from_one_horse_cannot_write_past_the_same_name_guard(client, db, event):
    db.horses.update_one({"id": "h3"}, {"$set": {"name": "Bramble"}})
    ok(client.post(f"{ROOT}/{event['id']}/entries", headers=h(), json={
        "request_id": "rt-twin-horse", "intent": "enter", "rider_id": "r1", "horse_id": "h3", "division_id": event["divisions"][0]["id"]}))
    assert make_import(client, event, rows=[ROWS[0]], rid="rt-before")["rows"][0]["state"] == "conflicting"
    db.horses.update_one({"id": "h1"}, {"$set": {"removed_custodian_user_ids": ["trainer_rt"]}})
    view = make_import(client, event, rows=[ROWS[0], {**ROWS[3], "ride_time": "2026-11-14T10:00"}], rid="rt-after")
    assert [(r["state"], r["entry_id"]) for r in view["rows"]] == [("unmatched", None), ("unmatched", None)]  # with a twin, and with none
    refused = apply(client, event, view, [1], rid="rt-after-apply")
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "row_not_matched"
    assert db.training_event_entries.count_documents({"ride_time": {"$ne": None}, "ride_time.at": {"$exists": True}}) == 0


def test_a_waitlisted_same_name_pair_holds_the_row(client, db, event):
    db.horses.update_one({"id": "h1"}, {"$set": {"name": "Bramble"}})
    full = event["divisions"][0]["id"]
    current = ok(client.get(f"{ROOT}/{event['id']}", headers=h()))
    divisions = [{k: d[k] for k in ("id", "name", "capacity", "waitlist")} for d in current["divisions"]]
    divisions[0].update(capacity=2, waitlist=True)
    ok(client.patch(f"{ROOT}/{event['id']}", headers=h(), json={"request_id": "rt-cap-2", "version": current["version"], "divisions": divisions}))
    ok(client.post(f"{ROOT}/{event['id']}/entries", headers=h(), json={
        "request_id": "rt-twin-wait", "intent": "enter", "rider_id": "r3", "horse_id": "h1", "division_id": full}))
    assert any(e["state"] == "waitlisted" for e in ok(client.get(f"{ROOT}/{event['id']}", headers=h()))["entries"])
    view = make_import(client, event, rows=[ROWS[0]], rid="rt-twin-imp")
    assert view["rows"][0]["state"] == "conflicting"


def test_a_row_without_a_horse_never_matches_an_entry_whose_horse_is_gone(client, db, event):
    db.horses.delete_one({"id": "h2"})
    view = make_import(client, event, rows=[{**ROWS[1], "horse_name": None}, ROWS[1]], rid="rt-gone-horse")
    assert [r["state"] for r in view["rows"]] == ["unmatched", "unmatched"]


def test_a_row_without_a_horse_matches_a_pair_without_one(client, db, event):
    ok(client.post(f"{ROOT}/{event['id']}/entries", headers=h(), json={
        "request_id": "rt-nohorse", "intent": "enter", "rider_id": "r2", "horse_id": None, "division_id": event["divisions"][1]["id"]}))
    view = make_import(client, event, rows=[{"rider_name": "Bea Moss", "horse_name": "", "division_name": "Equitation",
                                             "ride_time": "2026-11-14T12:00", "ring": "2"}], rid="rt-nohorse-imp")
    assert view["rows"][0]["state"] == "matched"


def test_a_rename_after_review_makes_the_import_stale(client, db, event):
    view = make_import(client, event)
    db.riders.update_one({"id": "r2"}, {"$set": {"full_name": "Bea Moss-Hart"}})
    refused = apply(client, event, view, [1])
    assert refused.status_code == 409 and code(refused) == "import_changed"


@pytest.mark.parametrize("when", ["2026-11-13T09:00", "2025-11-14T09:00"])
def test_times_outside_the_event_dates_are_invalid(client, event, when):
    view = make_import(client, event, rows=[{**ROWS[0], "ride_time": when}], rid=f"rt-window-{when[:4]}{when[8:10]}")
    assert view["rows"][0]["state"] == "invalid"


def test_ride_times_are_not_applied_to_a_cancelled_event(client, db, event):
    view = make_import(client, event)
    db[te.EVENTS].update_one({"id": event["id"]}, {"$set": {"status": "cancelled"}})
    refused = apply(client, event, view, [1])
    assert refused.status_code == 409 and code(refused) == "event_not_active"
    assert entry_for(client, event, "r1", 0).get("ride_time") is None


def test_row_order_does_not_change_the_request(client, event):
    view = make_import(client, event)
    ok(apply(client, event, view, [2, 1]))
    assert ok(apply(client, event, view, [1, 2]))["applied_rows"] == [1, 2]


def test_participants_see_only_time_ring_and_source_version(client, db, event):
    ok(apply(client, event, make_import(client, event), [1]))
    mine = ok(client.get(f"{ROOT}/{event['id']}", headers=h("owner_rt")))["my_entries"]
    times = [e["ride_time"] for e in mine if e.get("ride_time")]
    assert times == [{"at": "2026-11-14T09:10", "ring": "Ring 1", "source_version": "Prize list v2, 12 Nov 10:00"}]
    view = make_import(client, event, rid="rt-import-p")
    assert client.get(f"{ROOT}/{event['id']}/ride-time-imports/{view['id']}", headers=h("owner_rt")).status_code == 403
    assert client.post(f"{ROOT}/{event['id']}/ride-time-imports/{view['id']}/apply", headers=h("owner_rt"),
                       json={"request_id": "rt-owner-apply", "import_version": view["import_version"], "rows": [1]}).status_code == 403
