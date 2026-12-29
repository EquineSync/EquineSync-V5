"""FF-17-R010: withdrawal impact preview, cancel exactly as previewed, changed event.

Real app and MongoDB (replica set for the cancel transaction).
"""
from __future__ import annotations

import pytest

from core import training_events as te
from core.auth import create_token

BARN = "barn_wd"
ROOT = "/api/training-events"
ROLES = {"trainer_wd": "trainer", "owner_wd": "horse_owner"}


def h(user="trainer_wd"):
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
    d.barns.insert_one({"id": BARN, "name": "WD Barn", "status": "active"})
    for uid, role in ROLES.items():
        d.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                            "email_verified": True, "account_status": "active", "role_status": "active"})
    d.riders.insert_many([{"id": f"r{n}", "barn_id": BARN, "full_name": f"Rider {n}", "minor_status": "adult",
                           **({"account_user_id": "owner_wd"} if n == 1 else {})} for n in (1, 2, 3)])
    d.horses.insert_many([{"id": f"h{n}", "barn_id": BARN, "name": f"Horse {n}"} for n in (1, 2, 3)])
    return d


def make_event(client, rid="wd-event"):
    event = ok(client.post(ROOT, headers=h(), json={"request_id": rid, "title": "Autumn show", "start_date": "2026-11-14",
                                                    "end_date": "2026-11-15", "location": "Grounds",
                                                    "divisions": [{"name": "Open", "capacity": 1, "waitlist": True}]}))
    return ok(client.post(f"{ROOT}/{event['id']}/status", headers=h(),
                          json={"request_id": f"{rid}-open", "version": event["version"], "status": "open"}))


def enter(client, event, rid, rider, horse, intent="enter"):
    return ok(client.post(f"{ROOT}/{event['id']}/entries", headers=h(), json={
        "request_id": rid, "intent": intent, "rider_id": rider, "horse_id": horse, "division_id": event["divisions"][0]["id"]}))


def staff_entries(client, event):
    return ok(client.get(f"{ROOT}/{event['id']}", headers=h()))["entries"]


def pin_active_page(db, scope, monkeypatch, *, order="_id"):
    """Use one valid indexed plan for the original unsorted active-roster query."""
    from motor.motor_asyncio import AsyncIOMotorCollection

    entries = db[te.ENTRIES]
    index = entries.create_index([("barn_id", 1), ("event_id", 1), ("active", 1), (order, 1)])
    query = {**scope, "active": True}
    original_find = AsyncIOMotorCollection.find

    def find_with_roster_plan(collection, *args, **kwargs):
        cursor = original_find(collection, *args, **kwargs)
        actual = args[0] if args else kwargs.get("filter")
        if collection.full_name == entries.full_name and actual == query:
            return cursor.hint(index)
        return cursor

    monkeypatch.setattr(AsyncIOMotorCollection, "find", find_with_roster_plan)

    def read_old_page():
        return [row["id"] for row in entries.find(query, {"id": 1}).hint(index).limit(5000)]

    return read_old_page


def populated(client, db):
    event = make_event(client)
    enter(client, event, "entry-wd-1", "r1", "h1")
    enter(client, event, "entry-wd-2", "r2", "h2")
    enter(client, event, "entry-wd-3", "r3", "h3", intent="interest")
    first = next(e for e in staff_entries(client, event) if e["state"] == "entered")
    ok(client.post(f"{ROOT}/{event['id']}/entries/{first['id']}/confirmation", headers=h(),
                   json={"request_id": "wd-conf", "version": first["version"], "state": "confirmed"}))
    return event


def test_the_preview_shows_everything_the_cancellation_touches(client, db, on):
    event = populated(client, db)
    preview = ok(client.get(f"{ROOT}/{event['id']}/withdrawal-preview", headers=h()))
    assert preview["scope"] == "event" and len(preview["affected"]) == 3
    assert preview["counts"] == {"entered": 1, "interested": 1, "waitlisted": 1}
    assert preview["show_office_to_contact"] == 1 and preview["families"] == 3 and preview["places_freed"] == 1
    assert preview["downstream"] == {"transport": "not_recorded_in_equinesync", "shared_costs": "not_recorded_in_equinesync",
                                     "event_duties": "not_recorded_in_equinesync", "refunds": "never_automatic", "notices": "not_sent"}
    assert {r["rider_name"] for r in preview["affected"]} == {"Rider 1", "Rider 2", "Rider 3"}
    again = ok(client.get(f"{ROOT}/{event['id']}/withdrawal-preview", headers=h()))
    assert again["preview_version"] == preview["preview_version"]


def test_cancel_applies_exactly_the_previewed_set_once(client, db, on):
    event = populated(client, db)
    preview = ok(client.get(f"{ROOT}/{event['id']}/withdrawal-preview", headers=h()))
    body = {"request_id": "wd-cancel", "preview_version": preview["preview_version"], "reason": "Show cancelled by organiser"}
    cancelled = ok(client.post(f"{ROOT}/{event['id']}/cancel", headers=h(), json=body))
    assert cancelled["status"] == "cancelled" and cancelled["entries"] == []
    rows = list(db[te.ENTRIES].find({"event_id": event["id"]}, {"_id": 0}))
    assert all(r["state"] == "withdrawn" and r["active"] is False and r["withdrawn_reason"] == "Event cancelled: Show cancelled by organiser"
               for r in rows)
    assert sorted(r["withdrawn_from_state"] for r in rows) == ["entered", "interested", "waitlisted"]
    assert sorted(w["from_state"] for w in cancelled["withdrawn"]) == ["entered", "interested", "waitlisted"]
    assert {w["entry_id"] for w in cancelled["withdrawn"]} == {r["entry_id"] for r in preview["affected"]}
    replay = ok(client.post(f"{ROOT}/{event['id']}/cancel", headers=h(), json=body))
    assert replay["version"] == cancelled["version"] and replay["withdrawn"] == cancelled["withdrawn"]
    reused = client.post(f"{ROOT}/{event['id']}/cancel", headers=h(), json={**body, "reason": "Different"})
    assert reused.status_code == 409 and code(reused) == "request_id_reused"


@pytest.fixture
def cancel_limit(client, db, on, monkeypatch):
    event = populated(client, db)
    other = make_event(client, rid="wd-limit-other")
    enter(client, other, "wd-limit-other-entry", "r1", "h1")
    scope = {"barn_id": BARN, "event_id": event["id"]}
    entries = db[te.ENTRIES]
    foreign = entries.find_one({"event_id": other["id"]}, {"_id": 0})
    entries.insert_one({**foreign, "id": "wd-limit-foreign", "barn_id": "wd-limit-other-barn", "event_id": event["id"],
                        "create_request_id": "wd-limit-foreign"})
    template = entries.find_one({**scope, "state": te.INTERESTED}, {"_id": 0})
    entries.insert_many([
        {**template, "id": f"wd-limit-{i:04d}", "rider_id": f"wd-rider-{i:04d}", "create_request_id": f"wd-limit-{i:04d}"}
        for i in range(4997)
    ])
    old_page = pin_active_page(db, scope, monkeypatch)
    return event, scope, old_page


def test_event_cancellation_refuses_overflow_before_durable_changes(client, db, cancel_limit):
    event, scope, old_page = cancel_limit
    path = f"{ROOT}/{event['id']}"
    entries = db[te.ENTRIES]
    initial_page = old_page()
    assert len(initial_page) == entries.count_documents({**scope, "active": True}) == 5000
    shown = ok(client.get(path + "/withdrawal-preview", headers=h()))
    assert {r["entry_id"] for r in shown["affected"]} == set(initial_page)
    enter(client, event, "wd-limit-late-interest", "r1", "h3", intent="interest")
    late = entries.find_one({**scope, "create_request_id": "wd-limit-late-interest"})
    assert late["active"] and late["state"] == te.INTERESTED
    assert entries.count_documents({**scope, "active": True}) == 5001
    assert old_page() == initial_page and late["id"] not in initial_page

    before_entries = list(entries.find().sort("_id", 1))
    before_events = list(db[te.EVENTS].find().sort("_id", 1))
    before_receipts = list(db.training_event_shared_allocations.find().sort("_id", 1))
    fresh = client.get(path + "/withdrawal-preview", headers=h())
    refused = client.post(path + "/cancel", headers=h(), json={
        "request_id": "wd-limit-stale-cancel", "reason": "Organiser cancelled", "preview_version": shown["preview_version"],
    })
    # Record both outcomes before asserting, so a partial success cannot hide the other observation.
    assert (fresh.status_code, refused.status_code) == (409, 409), {
        "preview": fresh.json().get("detail", {"affected": len(fresh.json().get("affected", []))}),
        "confirm": refused.json().get("detail", {"withdrawn": len(refused.json().get("withdrawn", []))}),
    }
    for reply in (fresh, refused):
        detail = reply.json()["detail"]
        message = detail["message"] if isinstance(detail, dict) else detail
        assert "5,000" in message or "5000" in message
        assert "active" in message.lower()
        assert not isinstance(detail, dict) or not (detail.get("current") or {}).get("preview_version")
    assert list(entries.find().sort("_id", 1)) == before_entries
    assert list(db[te.EVENTS].find().sort("_id", 1)) == before_events
    assert list(db.training_event_shared_allocations.find().sort("_id", 1)) == before_receipts


def test_event_cancellation_with_5000_active_entries_withdraws_and_replays_every_entry(client, db, cancel_limit):
    event, scope, old_page = cancel_limit
    path = f"{ROOT}/{event['id']}"
    entries = db[te.ENTRIES]
    rows = list(entries.find({**scope, "active": True}))
    assert len(rows) == len(old_page()) == 5000
    unscoped = {"$nor": [scope]}
    unrelated = list(entries.find(unscoped).sort("_id", 1))
    other_events = list(db[te.EVENTS].find({"id": {"$ne": event["id"]}}).sort("_id", 1))
    shown = ok(client.get(path + "/withdrawal-preview", headers=h()))
    assert shown["counts"] == {te.ENTERED: 1, te.WAITLISTED: 1, te.INTERESTED: 4998}
    assert {row["entry_id"] for row in shown["affected"]} == {row["id"] for row in rows}
    body = {"request_id": "wd-limit-exact-cancel", "reason": "Organiser cancelled", "preview_version": shown["preview_version"]}
    cancelled = ok(client.post(path + "/cancel", headers=h(), json=body))
    expected = sorted(
        ({"entry_id": row["id"], "from_state": row["state"], "version": row["version"] + 1} for row in rows),
        key=lambda row: row["entry_id"],
    )
    assert cancelled["status"] == te.CANCELLED and cancelled["entries"] == []
    assert cancelled["withdrawn"] == expected
    committed = list(entries.find(scope).sort("_id", 1))
    assert len(committed) == 5000 and all(not r["active"] and r["state"] == te.WITHDRAWN for r in committed)
    assert {r["id"]: (r["withdrawn_from_state"], r["version"]) for r in committed} == {
        r["entry_id"]: (r["from_state"], r["version"]) for r in expected
    }
    stored = db[te.EVENTS].find_one({"id": event["id"]})
    replay = ok(client.post(path + "/cancel", headers=h(), json=body))
    assert (replay["status"], replay["version"], replay["withdrawn"]) == (te.CANCELLED, cancelled["version"], expected)
    assert db[te.EVENTS].find_one({"id": event["id"]}) == stored
    assert list(entries.find(scope).sort("_id", 1)) == committed
    assert list(entries.find(unscoped).sort("_id", 1)) == unrelated
    assert list(db[te.EVENTS].find({"id": {"$ne": event["id"]}}).sort("_id", 1)) == other_events


@pytest.mark.parametrize("change", ["new_entry", "entry_withdrawn", "event_edited"])
def test_a_stale_preview_changes_nothing(client, db, on, change):
    event = populated(client, db)
    preview = ok(client.get(f"{ROOT}/{event['id']}/withdrawal-preview", headers=h()))
    if change == "new_entry":
        enter(client, event, "wd-late", "r1", "h3", intent="interest")
    elif change == "entry_withdrawn":
        entry = next(e for e in staff_entries(client, event) if e["state"] == "interested")
        ok(client.post(f"{ROOT}/{event['id']}/entries/{entry['id']}/withdraw", headers=h(),
                       json={"request_id": "wd-early", "version": entry["version"], "reason": "Changed mind"}))
    else:
        current = ok(client.get(f"{ROOT}/{event['id']}", headers=h()))
        ok(client.patch(f"{ROOT}/{event['id']}", headers=h(), json={"request_id": "wd-edit", "version": current["version"], "title": "Renamed"}))
    before = sorted((r["id"], r["state"], r["version"]) for r in db[te.ENTRIES].find({"event_id": event["id"]}))
    refused = client.post(f"{ROOT}/{event['id']}/cancel", headers=h(),
                          json={"request_id": "wd-stale", "preview_version": preview["preview_version"], "reason": "Late"})
    assert refused.status_code == 409 and code(refused) == "preview_changed"
    assert refused.json()["detail"]["current"]["preview_version"] != preview["preview_version"]
    assert sorted((r["id"], r["state"], r["version"]) for r in db[te.ENTRIES].find({"event_id": event["id"]})) == before
    assert db[te.EVENTS].find_one({"id": event["id"]})["status"] == "open"


def test_one_entry_preview_shows_the_place_freed_and_who_waits_but_admits_nobody(client, db, on):
    event = populated(client, db)
    entered = next(e for e in staff_entries(client, event) if e["state"] == "entered")
    preview = ok(client.get(f"{ROOT}/{event['id']}/withdrawal-preview", headers=h(), params={"entry_id": entered["id"]}))
    assert preview["scope"] == "entry" and [r["entry_id"] for r in preview["affected"]] == [entered["id"]]
    assert preview["show_office_to_contact"] == 1 and preview["places_freed"] == 1
    assert preview["waitlist"] == [{"division": "Open", "places_freed": 1, "waiting": 1, "other_requests": 1, "admitted_automatically": 0}]
    missing = client.get(f"{ROOT}/{event['id']}/withdrawal-preview", headers=h(), params={"entry_id": "tee_nope"})
    assert missing.status_code == 404


@pytest.mark.parametrize("body", [{"request_id": "wd-noreason", "preview_version": "x"}, {"request_id": "wd-noversion", "reason": "x"}])
def test_cancel_needs_a_reason_and_a_reviewed_preview(client, db, on, body):
    event = populated(client, db)
    assert client.post(f"{ROOT}/{event['id']}/cancel", headers=h(), json=body).status_code == 422


def test_participants_cannot_preview_or_cancel(client, db, on):
    event = populated(client, db)
    assert client.get(f"{ROOT}/{event['id']}/withdrawal-preview", headers=h("owner_wd")).status_code == 403
    assert client.post(f"{ROOT}/{event['id']}/cancel", headers=h("owner_wd"),
                       json={"request_id": "wd-owner", "preview_version": "x", "reason": "x"}).status_code == 403


def test_a_changed_date_or_place_marks_the_show_office_confirmation_for_re_confirmation(client, db, on):
    event = populated(client, db)
    confirmed = next(e for e in staff_entries(client, event) if e["state"] == "entered")
    assert confirmed["confirmation_current"] is True
    mine = ok(client.get(f"{ROOT}/{event['id']}", headers=h("owner_wd")))["my_entries"]
    assert [e["confirmation_current"] for e in mine] == [True]
    current = ok(client.get(f"{ROOT}/{event['id']}", headers=h()))
    ok(client.patch(f"{ROOT}/{event['id']}", headers=h(), json={"request_id": "wd-notes", "version": current["version"], "notes": "Bring hay"}))
    assert next(e for e in staff_entries(client, event) if e["id"] == confirmed["id"])["confirmation_current"] is True
    current = ok(client.get(f"{ROOT}/{event['id']}", headers=h()))
    ok(client.patch(f"{ROOT}/{event['id']}", headers=h(), json={"request_id": "wd-move", "version": current["version"], "start_date": "2026-11-13"}))
    assert next(e for e in staff_entries(client, event) if e["id"] == confirmed["id"])["confirmation_current"] is False
    unconfirmed = [e for e in staff_entries(client, event) if e["id"] != confirmed["id"]]
    assert all(e["confirmation_current"] is None for e in unconfirmed)


def test_an_already_cancelled_event_cannot_be_cancelled_again(client, db, on):
    event = make_event(client, rid="wd-empty")
    preview = ok(client.get(f"{ROOT}/{event['id']}/withdrawal-preview", headers=h()))
    ok(client.post(f"{ROOT}/{event['id']}/cancel", headers=h(), json={"request_id": "req-wd-c1", "preview_version": preview["preview_version"], "reason": "x"}))
    again = client.post(f"{ROOT}/{event['id']}/cancel", headers=h(), json={"request_id": "req-wd-c2", "preview_version": preview["preview_version"], "reason": "x"})
    assert again.status_code == 409 and code(again) == "event_cancelled"



def test_withdrawing_one_entry_can_name_its_previewed_impact(client, db, on):
    event = populated(client, db)
    entered = next(e for e in staff_entries(client, event) if e["state"] == "entered")
    preview = ok(client.get(f"{ROOT}/{event['id']}/withdrawal-preview", headers=h(), params={"entry_id": entered["id"]}))
    enter(client, event, "entry-late-one", "r2", "h3", intent="interest")  # the waiting picture changes
    refused = client.post(f"{ROOT}/{event['id']}/entries/{entered['id']}/withdraw", headers=h(),
                          json={"request_id": "wd-one-stale", "version": entered["version"], "reason": "Lame",
                                "preview_version": preview["preview_version"]})
    assert refused.status_code == 409 and code(refused) == "preview_changed"
    fresh = ok(client.get(f"{ROOT}/{event['id']}/withdrawal-preview", headers=h(), params={"entry_id": entered["id"]}))
    ok(client.post(f"{ROOT}/{event['id']}/entries/{entered['id']}/withdraw", headers=h(),
                   json={"request_id": "wd-one-fresh", "version": entered["version"], "reason": "Lame",
                         "preview_version": fresh["preview_version"]}))
    assert db[te.ENTRIES].find_one({"id": entered["id"]})["state"] == "withdrawn"


def test_cancel_includes_guardian_pending_requests_and_leaves_other_events_alone(client, db, on):
    event = populated(client, db)
    other = make_event(client, rid="wd-other")
    enter(client, other, "entry-other", "r1", "h1")
    db.student_profiles.insert_one({"id": "sp4", "barn_id": BARN, "full_name": "Rider 4", "minor_status": "minor_13_to_17",
                                    "linked_user_id": "rider4_wd"})
    db.riders.insert_one({"id": "r4", "barn_id": BARN, "full_name": "Rider 4", "student_profile_id": "sp4"})
    db[te.ENTRIES].insert_one({"id": "tee_pending", "barn_id": BARN, "event_id": event["id"], "division_id": event["divisions"][0]["id"],
                               "rider_id": "r4", "horse_id": None, "horse_key": "", "state": "requested", "active": True, "version": 1,
                               "confirmation": {"state": "not_recorded"}, "created_at": "x", "create_request_id": "seed-pending"})
    preview = ok(client.get(f"{ROOT}/{event['id']}/withdrawal-preview", headers=h()))
    assert preview["counts"]["requested"] == 1
    cancelled = ok(client.post(f"{ROOT}/{event['id']}/cancel", headers=h(),
                               json={"request_id": "wd-with-pending", "preview_version": preview["preview_version"], "reason": "Rain"}))
    assert "tee_pending" in {w["entry_id"] for w in cancelled["withdrawn"]}
    assert db[te.ENTRIES].find_one({"event_id": other["id"]})["state"] == "entered"
    assert db[te.EVENTS].find_one({"id": other["id"]})["status"] == "open"


def test_participant_views_carry_no_schedule_snapshot_or_note(client, db, on):
    event = populated(client, db)
    mine = ok(client.get(f"{ROOT}/{event['id']}", headers=h("owner_wd")))
    assert mine["my_entries"][0]["confirmation"] == {"state": "confirmed"}
    assert "schedule" not in str(mine["my_entries"]) and "by_user_id" not in str(mine)


def test_a_legacy_confirmation_without_a_schedule_reads_as_unknown(client, db, on):
    event = populated(client, db)
    db[te.ENTRIES].update_many({"confirmation.state": "confirmed"}, {"$unset": {"confirmation.schedule": ""}})
    confirmed = next(e for e in staff_entries(client, event) if e["state"] == "entered")
    assert confirmed["confirmation_current"] is None


def test_a_cancel_racing_a_new_entry_never_leaves_an_active_entry_on_a_cancelled_event(client, db, on, mongo_url):
    import asyncio
    from fastapi import HTTPException
    from motor.motor_asyncio import AsyncIOMotorClient
    event = populated(client, db)
    preview = ok(client.get(f"{ROOT}/{event['id']}/withdrawal-preview", headers=h()))
    trainer = {"id": "trainer_wd", "role": "trainer", "barn_id": BARN}

    async def race():
        motor = AsyncIOMotorClient(mongo_url)
        try:
            mdb = motor[db.name]
            async def one(fn, *args):
                try:
                    await fn(mdb, trainer, *args)
                    return "ok"
                except HTTPException as exc:
                    return exc.detail["code"] if isinstance(exc.detail, dict) else exc.detail
            return await asyncio.gather(
                one(te.cancel_with_withdrawals, event["id"], {"request_id": "wd-race-cancel", "preview_version": preview["preview_version"], "reason": "Race"}),
                one(te.create_entry, event["id"], {"request_id": "wd-race-enter", "intent": "interest", "rider_id": "r1",
                                                   "horse_id": "h3", "division_id": event["divisions"][0]["id"]}))
        finally:
            motor.close()

    outcomes = asyncio.run(race())
    status = db[te.EVENTS].find_one({"id": event["id"]})["status"]
    active = db[te.ENTRIES].count_documents({"event_id": event["id"], "active": True})
    assert outcomes in (["ok", "event_not_open"], ["preview_changed", "ok"]), outcomes
    assert (status == "cancelled" and active == 0) or (status == "open" and active == 4), (status, active)
