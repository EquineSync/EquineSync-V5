"""The Care Ledger's turnout and stall under C72 (Facilities #992/#997; FACILITY_FEATURES=turnout_plans,
trainer_authority). Lead rulings, 3 Nov 2026: the horse record is the one source of the turnout group, stall and
turnout time; the ledger shows them and writes through to the horse record, keeping no copy (an old copy shows only
where the horse record has none, and a differing one is noted until a save clears it). The ledger's paddock and slot
paddocks stay on the ledger, gated as location. Location is the barn's or a trainer's decision, never the owner's;
time is the owner's say or the barn's under standing care authority. One owner notice per save. Off, the ledger is
exactly as before. Real app and MongoDB."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi import HTTPException

from scripts import migrate_c72_ledger_turnout as cli

from core import care_ledger_turnout as clt
from core.auth import create_token

BARN = "barn_clt"
ROOT = "/api/trainer-authority"
PROFILE = "/api/horse-ledger/h_ace/care-profile"
CHANGES = "/api/horse-ledger/h_ace/care-plan-changes"
USERS = {"owner_o": "horse_owner", "mgr_m": "barn_manager", "trainer_t": "trainer"}
SLOT = [{"time": "07:00", "label": "Out", "paddock": "North"}]


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}", "Content-Type": "application/json"}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Ledger Turnout Barn", "status": "active"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.replace("_", " ").title(),
                             "role": role, "barn_id": BARN, "email_verified": True, "account_status": "active",
                             "role_status": "active"})
    db.horses.insert_one({"id": "h_ace", "barn_id": BARN, "name": "Ace", "owner_id": "owner_o", "turnout_group": "mares"})
    db.horse_care_profiles.insert_one({"id": "hcp_ace", "horse_id": "h_ace", "barn_id": BARN,
                                       "turnout": {"turnout_group": "geldings", "pasture_paddock_assignment": "North",
                                                   "buddies": "Juno", "schedule": SLOT},
                                       "stall_bedding": {"stall_number": "A1", "bedding_type": "shavings"},
                                       "feeding": {"amount": "2 qt"}})
    return db


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans,trainer_authority")


def ledger(db):
    return db.horse_care_profiles.find_one({"horse_id": "h_ace"}, {"_id": 0})


def horse(db):
    return db.horses.find_one({"id": "h_ace"}, {"_id": 0})


def note(db, section):
    """The stored "Care Ledger had" note without its stamps (barn, the horse value it was made against)."""
    stored = (ledger(db).get(section) or {}).get("ledger_had") or {}
    return {k: v for k, v in stored.items() if not k.startswith("_")}


def view(client, user="mgr_m"):
    return client.get("/api/horse-ledger/h_ace", headers=h(user)).json()


def notices(db):
    return list(db.notifications.find({"user_id": "owner_o", "event_type": "turnout.changed_by_facility"}))


def withdraw_authority(client):
    r = client.put(f"{ROOT}/horses/h_ace/facility-care", headers=h("owner_o"), json={"granted": False, "version": 0})
    assert r.status_code == 200, r.text


def grant_trainer(client):
    assert client.post(f"{ROOT}/horses/h_ace/grants", headers=h("owner_o"),
                       json={"trainer_user_id": "trainer_t", "kind": "care_changes"}).status_code == 200


def ask(client, value, user="trainer_t"):
    return client.post(f"{ROOT}/horses/h_ace/turnout-requests", headers=h(user),
                       json={"target": "care_ledger", "field": "pasture_paddock_assignment", "value": value})


def decide(client, req, user="mgr_m"):
    return client.post(f"{ROOT}/turnout-requests/{req['id']}/decide", headers=h(user),
                       json={"decision": "approve", "version": req["version"]})


def turnout(**over):
    return {"turnout": {"pasture_paddock_assignment": "North", "buddies": "Juno", "schedule": SLOT, **over}}


# --- off: exactly as before -----------------------------------------------------------

def test_off_the_ledger_keeps_and_shows_its_own_turnout_and_never_takes_a_time(client, db, monkeypatch):
    monkeypatch.delenv("FACILITY_FEATURES", raising=False)
    shown = view(client)["turnout"]["structured"]
    assert shown["turnout_group"] == "geldings" and "turnout_schedule" not in shown   # the ledger's own
    r = client.patch(PROFILE, headers=h("mgr_m"), json=turnout(turnout_group="pairs"))
    assert r.status_code == 200, r.text
    assert ledger(db)["turnout"]["turnout_group"] == "pairs" and horse(db)["turnout_group"] == "mares"
    assert client.patch(PROFILE, headers=h("mgr_m"), json={"turnout": {"turnout_schedule": "night"}}).status_code == 422
    assert "turnout_schedule" not in horse(db) and notices(db) == []


# --- on: one source, read ----------------------------------------------------------------

def test_on_the_ledger_shows_only_the_horse_records_values_never_a_ledger_copy(client, db, on):
    db.horses.update_one({"id": "h_ace"}, {"$set": {"turnout_schedule": "night"}})
    shown = view(client)
    t, s = shown["turnout"]["structured"], shown["stall_bedding"]["structured"]
    assert t["turnout_group"] == "mares" and t["turnout_schedule"] == "night" and "ledger_had" not in t
    assert "stall_number" not in s and s["bedding_type"] == "shavings"   # the horse record has no stall: none shown


# --- on: writes go to the horse record; one notice per save ------------------------------

def test_management_sets_location_directly_the_ledger_copy_clears_and_the_owner_is_told_once(client, db, on):
    withdraw_authority(client)   # location is the barn's decision either way
    r = client.patch(PROFILE, headers=h("mgr_m"), json={**turnout(turnout_group="geldings"),
                                                        "stall_bedding": {"stall_number": "B4", "bedding_type": "shavings"}})
    assert r.status_code == 200, r.text
    assert horse(db)["turnout_group"] == "geldings" and horse(db)["stall"] == "B4"
    assert "turnout_group" not in ledger(db)["turnout"] and "stall_number" not in ledger(db)["stall_bedding"]
    assert ledger(db)["turnout"]["buddies"] == "Juno" and ledger(db)["stall_bedding"]["bedding_type"] == "shavings"
    sent = notices(db)
    assert len(sent) == 1 and "turnout group" in sent[0]["summary"] and "stall" in sent[0]["summary"]
    assert "ledger_had" not in view(client)["turnout"]["structured"]


def test_a_save_that_resends_the_horse_records_value_clears_the_old_copy_without_a_change(client, db, on):
    r = client.patch(PROFILE, headers=h("mgr_m"), json=turnout(turnout_group="mares"))
    assert r.status_code == 200, r.text
    assert "turnout_group" not in ledger(db)["turnout"] and notices(db) == []
    assert "ledger_had" not in view(client)["turnout"]["structured"]


def test_a_time_change_needs_standing_authority_and_a_mixed_save_tells_the_owner_once(client, db, on):
    r = client.patch(PROFILE, headers=h("mgr_m"), json=turnout(turnout_schedule="night", pasture_paddock_assignment="South"))
    assert r.status_code == 200, r.text   # C73: standing authority starts granted
    assert horse(db)["turnout_schedule"] == "night" and ledger(db)["turnout"]["pasture_paddock_assignment"] == "South"
    sent = notices(db)
    assert len(sent) == 1 and "turnout time" in sent[0]["summary"] and "turnout location" in sent[0]["summary"]
    withdraw_authority(client)
    refused = client.patch(PROFILE, headers=h("mgr_m"), json=turnout(turnout_schedule="day"))
    assert refused.status_code == 403 and refused.json()["detail"]["code"] == "owner_approval_required"
    assert horse(db)["turnout_schedule"] == "night"


def test_a_slot_paddock_is_gated_as_location_and_a_slot_time_is_not(client, db, on):
    moved = client.patch(PROFILE, headers=h("mgr_m"), json=turnout(schedule=[{**SLOT[0], "paddock": "South"}]))
    assert moved.status_code == 200, moved.text
    assert len(notices(db)) == 1 and "turnout paddock" in notices(db)[0]["summary"]
    timed = client.patch(PROFILE, headers=h("mgr_m"), json=turnout(schedule=[{**SLOT[0], "paddock": "South", "time": "08:30"}]))
    assert timed.status_code == 200 and len(notices(db)) == 1


def test_a_care_plan_change_to_the_horse_records_fields_is_kept_in_its_history(client, db, on):
    r = client.post(CHANGES, headers=h("mgr_m"), json={"reason": "Summer nights", "sections": {"turnout": {"turnout_schedule": "night"}}})
    assert r.status_code == 200, r.text
    row = db.care_plan_changes.find_one({"id": r.json()["id"]})
    assert row["sections"]["turnout"]["turnout_schedule"] == "night" and row["previous"]["turnout"]["turnout_schedule"] is None
    assert "turnout.turnout_schedule" in row["changed_paths"] and horse(db)["turnout_schedule"] == "night"
    assert "turnout_schedule" not in ledger(db)["turnout"]


# --- on: requests ------------------------------------------------------------------------

def test_a_trainers_paddock_request_is_decided_by_the_barn_never_the_owner(client, db, on):
    grant_trainer(client)
    assert client.patch(PROFILE, headers=h("trainer_t"), json=turnout(pasture_paddock_assignment="South")).status_code == 403
    req = ask(client, "South")
    assert req.status_code == 200, req.text
    req = req.json()
    assert decide(client, req, "owner_o").status_code == 403
    ok = decide(client, req)
    assert ok.status_code == 200, ok.text
    assert ledger(db)["turnout"]["pasture_paddock_assignment"] == "South" and ledger(db)["turnout"]["buddies"] == "Juno"
    assert db.horse_ledger_audit.find_one({"action": "turnout_request_applied"})["field_paths"] == ["turnout.pasture_paddock_assignment"]


def test_an_owner_never_asks_for_the_ledgers_location(client, db, on):
    r = ask(client, "South", user="owner_o")
    assert r.status_code == 403 and r.json()["detail"]["code"] == "turnout_location_is_the_barns"


def test_an_approved_paddock_request_never_overwrites_a_change_made_since_and_handles_odd_ledgers(client, db, on):
    grant_trainer(client)
    req = ask(client, "East").json()
    db.horse_care_profiles.update_one({"horse_id": "h_ace"}, {"$set": {"turnout.pasture_paddock_assignment": "West"}})
    stale = decide(client, req)
    assert stale.status_code == 409 and ledger(db)["turnout"]["pasture_paddock_assignment"] == "West"
    db.horse_care_profiles.delete_many({"horse_id": "h_ace"})
    assert decide(client, ask(client, "South").json()).status_code == 200
    assert ledger(db)["turnout"] == {"pasture_paddock_assignment": "South"}
    db.horse_care_profiles.update_one({"horse_id": "h_ace"}, {"$set": {"turnout": None}})
    assert decide(client, ask(client, "North").json()).status_code == 200
    assert ledger(db)["turnout"] == {"pasture_paddock_assignment": "North"}


def test_an_approved_request_asks_the_horses_workers_to_review_where_reviews_are_on(client, db, on, monkeypatch):
    monkeypatch.setenv("CARE_INSTRUCTION_REVIEWS_ENABLED", "1")
    from core import care_instruction_reviews as cir
    monkeypatch.setattr(cir, "_indexed", set())
    db.users.insert_one({"id": "groom_g", "email": "g@example.test", "full_name": "Groom", "role": "groom", "barn_id": BARN,
                         "email_verified": True, "account_status": "active", "role_status": "active"})
    db.tasks.insert_one({"id": "t1", "tenant_id": "default", "barn_id": BARN, "category": "custom", "title": "Turn out",
                         "linked_horse_ids": ["h_ace"], "assignee_user_id": "groom_g", "status": "scheduled",
                         "scheduled_at": datetime.now(timezone.utc).isoformat()})
    grant_trainer(client)
    assert decide(client, ask(client, "South").json()).status_code == 200
    change = db.care_instruction_changes.find_one({"horse_id": "h_ace"})
    assert change["source"] == "turnout_request" and change["paths"] == ["turnout.pasture_paddock_assignment"]
    assert db.care_instruction_reviews.find_one({"worker_id": "groom_g"})["status"] == "open"


# --- units ---------------------------------------------------------------------------------

def test_a_plan_only_writer_never_changes_the_horse_records_turnout_through_the_ledger():
    with pytest.raises(HTTPException) as refused:
        clt.horse_changes({"turnout_group": "mares"}, {"turnout_group": "geldings"}, plan_only=True)
    assert refused.value.status_code == 403 and refused.value.detail["code"] == "plan_fields_only"
    assert clt.horse_changes({"turnout_group": "mares"}, {"turnout_group": "mares"}, plan_only=True) == {}


# --- the switch-on migration (lead, 3 Nov) ------------------------------------------------------------------
# Fixture: horse group "mares" vs ledger "geldings" (differs); horse stall none vs ledger "A1" (blank).

def migrate(client, apply=True):
    from core.db import db as app_db

    async def run():
        return await clt.migrate_ledger_copies(app_db, apply=apply)
    return client.portal.call(run)


def take_audits(db):
    return list(db.horse_ledger_audit.find({"action": "c72_ledger_copy_taken"}))


def owner_notices(db):
    return [n for n in notices(db) if n["event_id"].startswith("c72-ledger-migration:")]


def add_groom(db):
    db.users.insert_one({"id": "groom_n", "email": "n@example.test", "full_name": "Groom N", "role": "groom",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active"})
    USERS["groom_n"] = "groom"


def test_a_dry_run_counts_and_writes_nothing(client, db, on):
    before_horse, before_ledger = horse(db), ledger(db)
    counts = migrate(client, apply=False)
    assert counts["rows"] == 1 and counts["taken"] == 1 and counts["noted"] == 1 and counts["horses_with_a_take"] == 1
    assert horse(db) == before_horse and ledger(db) == before_ledger and notices(db) == [] and take_audits(db) == []
    assert db[clt.JOURNAL].count_documents({}) == 0


def test_blank_takes_the_copy_differing_keeps_a_note_and_the_owner_is_told_once(client, db, on):
    counts = migrate(client)
    assert counts["taken"] == 1 and counts["noted"] == 1 and counts["horses_told"] == 1
    assert horse(db)["stall"] == "A1" and horse(db)["turnout_group"] == "mares" and horse(db)["profile_version"] == 1
    assert "stall_number" not in ledger(db)["stall_bedding"] and "turnout_group" not in ledger(db)["turnout"]
    assert note(db, "turnout") == {"turnout_group": "geldings"}
    assert ledger(db)["turnout"]["ledger_had"][clt.NOTE_BARN] == BARN   # made at, and shown only at, this barn
    assert [a["field_paths"] for a in take_audits(db)] == [["stall_bedding.stall_number"]]
    told = owner_notices(db)
    assert len(told) == 1 and "stall shown in its Care Ledger is now kept" in told[0]["summary"]
    shown = view(client)
    assert shown["stall_bedding"]["structured"]["stall_number"] == "A1"
    assert shown["turnout"]["structured"]["ledger_had"] == {"turnout_group": "geldings"}   # management sees the note
    again = migrate(client)   # nothing to do, nobody told twice
    assert again["rows"] == 0 and again["taken"] == 0 and len(owner_notices(db)) == 1 and len(take_audits(db)) == 1


def test_an_equal_copy_is_only_dropped(client, db, on):
    db.horses.update_one({"id": "h_ace"}, {"$set": {"turnout_group": "geldings", "stall": "A1"}})
    counts = migrate(client)
    assert counts["same"] == 2 and counts["taken"] == 0 and counts["horses_told"] == 0
    assert "turnout_group" not in ledger(db)["turnout"] and "ledger_had" not in ledger(db)["turnout"]
    assert notices(db) == [] and take_audits(db) == [] and "profile_version" not in horse(db)


def test_a_moved_horses_copy_is_never_taken_but_kept_as_a_note_for_barn_management(client, db, on):
    # Ace came from another barn (the move cleared its stall). At this barn a manager changed only the bedding: the
    # drawer re-sent the old barn's "A1", so the audit lists the stall and the ledger is stamped with this barn.
    db.horses.update_one({"id": "h_ace"}, {"$set": {"moved_at": "2026-10-01T00:00:00+00:00", "moved_from_barn_id": "b0"}})
    db.horse_ledger_audit.insert_one({"id": "hla_stall", "horse_id": "h_ace", "barn_id": BARN, "ts": "2026-10-02T00:00:00+00:00",
                                      "actor_role": "barn_manager", "section": "stall_bedding", "action": "updated",
                                      "field_paths": ["stall_bedding.bedding_type", "stall_bedding.stall_number"]})
    counts = migrate(client)
    assert counts["moved_noted"] == 2 and counts["taken"] == 0 and counts["horses_told"] == 0
    assert horse(db).get("stall") is None and horse(db)["turnout_group"] == "mares" and notices(db) == []
    assert note(db, "stall_bedding") == {"stall_number": "A1"}
    assert note(db, "turnout") == {"turnout_group": "geldings"}
    assert ledger(db)["stall_bedding"]["ledger_had"][clt.NOTE_BARN] == BARN   # a moved horse's note: this barn's
    shown = view(client)
    assert shown["stall_bedding"]["structured"]["ledger_had"] == {"stall_number": "A1"}   # for management to decide
    assert "stall_number" not in shown["stall_bedding"]["structured"]
    assert migrate(client)["taken"] == 0


def test_a_ledger_still_stamped_with_another_barn_is_dropped(client, db, on):
    db.horse_care_profiles.update_one({"horse_id": "h_ace"}, {"$set": {"barn_id": "barn_before"}})
    counts = migrate(client)
    assert counts["other_barn"] == 2 and horse(db).get("stall") is None and notices(db) == []


def test_odd_ledgers_are_counted_and_never_crash_the_run(client, db, on):
    db.horse_care_profiles.update_one({"horse_id": "h_ace"}, {"$set": {"stall_bedding.stall_number": "   "},
                                                              "$unset": {"barn_id": ""}})
    db.horse_care_profiles.insert_many([
        {"id": "hcp_ghost", "horse_id": "h_ghost", "barn_id": BARN, "stall_bedding": {"stall_number": "Z9"}},
        {"id": "hcp_nobarn", "horse_id": "h_nobarn", "barn_id": BARN, "turnout": {"turnout_group": "colts"}},
        {"id": "hcp_odd", "horse_id": "h_odd", "barn_id": BARN, "stall_bedding": {"stall_number": 12},
         "turnout": "out at night"}])
    db.horses.insert_many([{"id": "h_nobarn", "name": "Nobarn"}, {"id": "h_odd", "barn_id": BARN, "name": "Odd"}])
    counts = migrate(client)
    assert counts["no_horse"] == 1 and counts["no_barn"] == 1 and counts["odd_value"] == 2
    assert counts["noted"] == 1   # Ace's group: a ledger with no barn_id is read as the horse's own
    assert db.horses.find_one({"id": "h_odd"}).get("stall") is None and db.horses.find_one({"id": "h_nobarn"}).get("turnout_group") is None
    assert db.horse_care_profiles.find_one({"horse_id": "h_odd"})["stall_bedding"]["stall_number"] == 12   # left alone


def test_a_horse_field_set_meanwhile_is_left_alone_and_never_taken_later(client, db, on, monkeypatch):
    real = clt._same_barn

    def meanwhile(horse_row, ledger_barn_id):   # the horse page sets the stall after the horse was read
        db.horses.update_one({"id": "h_ace"}, {"$set": {"stall": "C3"}})
        return real(horse_row, ledger_barn_id)
    monkeypatch.setattr(clt, "_same_barn", meanwhile)
    counts = migrate(client)
    assert counts["changed_since_read"] == 1 and counts["taken"] == 0 and counts["noted"] == 1
    assert horse(db)["stall"] == "C3" and ledger(db)["stall_bedding"]["stall_number"] == "A1"
    assert take_audits(db) == [] and owner_notices(db) == []
    monkeypatch.setattr(clt, "_same_barn", real)
    db.horses.update_one({"id": "h_ace"}, {"$set": {"stall": None}})   # then cleared on purpose
    again = migrate(client)
    assert again["dealt_with_before"] == 1 and again["taken"] == 0 and horse(db)["stall"] is None
    assert "stall_number" not in ledger(db)["stall_bedding"]
    assert note(db, "stall_bedding") == {"stall_number": "A1"}   # kept for management, never taken


def test_a_run_that_stops_after_the_horse_write_is_finished_by_the_next(client, db, on, monkeypatch):
    real = clt._record_take

    async def stop(*a, **kw):
        raise RuntimeError("connection lost")
    monkeypatch.setattr(clt, "_record_take", stop)
    with pytest.raises(RuntimeError):
        migrate(client)
    assert horse(db)["stall"] == "A1" and take_audits(db) == [] and owner_notices(db) == []
    monkeypatch.setattr(clt, "_record_take", real)
    counts = migrate(client)
    assert counts["taken"] == 1 and counts["horses_told"] == 1 and horse(db)["profile_version"] == 1
    assert len(take_audits(db)) == 1 and len(owner_notices(db)) == 1 and "stall_number" not in ledger(db)["stall_bedding"]


def test_a_notice_that_could_not_be_written_is_sent_by_the_next_run(client, db, on, monkeypatch):
    from core import turnout_approvals
    real = turnout_approvals.owner_side_recipients

    async def down(*a, **kw):
        raise RuntimeError("down")
    monkeypatch.setattr(turnout_approvals, "owner_side_recipients", down)
    counts = migrate(client)
    assert counts["taken"] == 1 and counts["horses_told"] == 0 and counts["notices_failed"] == 1
    assert horse(db)["stall"] == "A1" and len(take_audits(db)) == 1 and owner_notices(db) == []
    monkeypatch.setattr(turnout_approvals, "owner_side_recipients", real)
    counts = migrate(client)
    assert counts["rows"] == 0 and counts["horses_told"] == 1 and len(owner_notices(db)) == 1


def test_a_take_on_the_run_after_the_switch_gets_its_own_notice(client, db, on, monkeypatch):
    migrate(client)   # just before the switch: the stall taken and told
    assert len(owner_notices(db)) == 1
    # Before the switch a manager entered a turnout group where the horse record had none, on a ledger the C72-off
    # drawer still writes.
    db.horses.update_one({"id": "h_ace"}, {"$unset": {"turnout_group": ""}})
    db.horse_care_profiles.update_one({"horse_id": "h_ace"}, {"$set": {"turnout.turnout_group": "pairs"},
                                                              "$unset": {"turnout.ledger_had": ""}})
    db[clt.JOURNAL].delete_one({"horse_id": "h_ace", "path": "turnout.turnout_group"})   # a path never seen before
    counts = migrate(client)   # just after the switch
    assert counts["taken"] == 1 and counts["horses_told"] == 1 and horse(db)["turnout_group"] == "pairs"
    told = {n["event_id"].rpartition(":")[2]: n["summary"] for n in owner_notices(db)}
    assert set(told) == {"stall", "turnout_group"}
    assert "turnout group shown" in told["turnout_group"] and "stall" not in told["turnout_group"]


def test_a_take_whose_horse_field_changed_after_a_stop_is_settled_and_never_taken_later(client, db, on, monkeypatch):
    real = clt._record_take

    async def stop(*a, **kw):
        raise RuntimeError("connection lost")
    monkeypatch.setattr(clt, "_record_take", stop)
    with pytest.raises(RuntimeError):
        migrate(client)
    monkeypatch.setattr(clt, "_record_take", real)
    db.horses.update_one({"id": "h_ace"}, {"$set": {"stall": "E5"}})   # changed on the horse page meanwhile
    again = migrate(client)
    assert again["taken"] == 0 and again["noted"] == 1 and horse(db)["stall"] == "E5"   # the group was noted before the stop
    assert db[clt.JOURNAL].find_one({"horse_id": "h_ace", "path": "stall_bedding.stall_number"})["state"] == "noted"
    db.horses.update_one({"id": "h_ace"}, {"$set": {"stall": None}})
    db.horse_care_profiles.update_one({"horse_id": "h_ace"}, {"$set": {"stall_bedding.stall_number": "A1"}})
    assert migrate(client)["taken"] == 0 and horse(db)["stall"] is None


def test_finishing_a_stopped_take_keeps_a_copy_saved_since_as_the_note(client, db, on, monkeypatch):
    real = clt._record_take

    async def stop(*a, **kw):
        raise RuntimeError("connection lost")
    monkeypatch.setattr(clt, "_record_take", stop)
    with pytest.raises(RuntimeError):
        migrate(client)
    monkeypatch.setattr(clt, "_record_take", real)
    db.horse_care_profiles.update_one({"horse_id": "h_ace"}, {"$set": {"stall_bedding.stall_number": "B7"}})   # saved since
    counts = migrate(client)
    assert counts["taken"] == 1 and horse(db)["stall"] == "A1" and len(take_audits(db)) == 1
    assert note(db, "stall_bedding") == {"stall_number": "B7"}


def test_a_stopped_take_is_finished_even_once_its_ledger_copy_is_gone(client, db, on, monkeypatch):
    real = clt._record_take

    async def stop(*a, **kw):
        raise RuntimeError("connection lost")
    monkeypatch.setattr(clt, "_record_take", stop)
    with pytest.raises(RuntimeError):
        migrate(client)
    monkeypatch.setattr(clt, "_record_take", real)
    db.horse_care_profiles.update_one({"horse_id": "h_ace"}, {"$unset": {"stall_bedding.stall_number": ""}})   # emptied
    dry = migrate(client, apply=False)
    assert dry["taken"] == 1 and dry["horses_with_a_take"] == 1
    counts = migrate(client)
    assert counts["taken"] == 1 and counts["horses_with_a_take"] == 1 and horse(db)["stall"] == "A1"
    assert len(take_audits(db)) == 1 and len(owner_notices(db)) == 1
    assert db[clt.JOURNAL].find_one({"path": "stall_bedding.stall_number"})["state"] == "taken"


def test_a_stopped_take_cleared_since_is_never_claimed_when_the_barn_sets_the_value_again(client, db, on, monkeypatch):
    real = clt._record_take

    async def stop(*a, **kw):
        raise RuntimeError("connection lost")
    monkeypatch.setattr(clt, "_record_take", stop)
    with pytest.raises(RuntimeError):
        migrate(client)
    monkeypatch.setattr(clt, "_record_take", real)
    db.horses.update_one({"id": "h_ace"}, {"$set": {"stall": None}, "$inc": {"profile_version": 1}})   # cleared
    db.horse_care_profiles.update_one({"horse_id": "h_ace"}, {"$unset": {"stall_bedding.stall_number": ""}})
    dry = migrate(client, apply=False)
    assert dry["taken"] == 0
    assert migrate(client)["taken"] == 0
    assert db[clt.JOURNAL].find_one({"path": "stall_bedding.stall_number"})["state"] == "left"
    db.horses.update_one({"id": "h_ace"}, {"$set": {"stall": "A1"}, "$inc": {"profile_version": 1}})   # set again by hand
    assert migrate(client)["taken"] == 0 and take_audits(db) == [] and owner_notices(db) == []


def test_a_clear_made_after_a_stopped_take_stands(client, db, on):
    # What a stopped run leaves: the take journalled at horse version 0 (the horse write may or may not have landed),
    # then the stall cleared on the horse page (version 1). The next run must not fill the field the barn cleared.
    db[clt.JOURNAL].insert_one({"horse_id": "h_ace", "path": "stall_bedding.stall_number", "barn_id": BARN,
                                "state": "taking", "value": "A1", "version_before": 0})
    db.horses.update_one({"id": "h_ace"}, {"$set": {"stall": None, "profile_version": 1}})
    counts = migrate(client)
    assert counts["taken"] == 0 and counts["dealt_with_before"] == 1 and horse(db)["stall"] is None
    assert note(db, "stall_bedding") == {"stall_number": "A1"} and owner_notices(db) == []
    assert db[clt.JOURNAL].find_one({"path": "stall_bedding.stall_number"})["state"] == "dealt_with_before"


def test_a_take_stopped_before_its_horse_write_is_taken_by_the_next_run(client, db, on):
    db[clt.JOURNAL].insert_one({"horse_id": "h_ace", "path": "stall_bedding.stall_number", "barn_id": BARN,
                                "state": "taking", "value": "A1", "version_before": 0})
    counts = migrate(client)
    assert counts["taken"] == 1 and horse(db)["stall"] == "A1" and len(owner_notices(db)) == 1


def test_a_copy_changed_between_the_take_and_its_drop_is_counted_and_left(client, db, on, monkeypatch):
    real = clt._record_take

    async def meanwhile(dbx, horse_row, path):
        await real(dbx, horse_row, path)
        db.horse_care_profiles.update_one({"horse_id": "h_ace"}, {"$set": {"stall_bedding.stall_number": "B7"}})
    monkeypatch.setattr(clt, "_record_take", meanwhile)
    counts = migrate(client)
    assert counts["taken"] == 1 and counts["copy_changed_after_take"] == 1 and horse(db)["stall"] == "A1"
    monkeypatch.setattr(clt, "_record_take", real)
    again = migrate(client)
    assert again["noted"] == 1 and note(db, "stall_bedding") == {"stall_number": "B7"}


def test_after_the_migration_a_cleared_horse_field_never_takes_a_leftover_copy(client, db, on):
    migrate(client)
    db.horses.update_one({"id": "h_ace"}, {"$set": {"stall": None}})   # cleared on the horse page
    db.horse_care_profiles.update_one({"horse_id": "h_ace"}, {"$set": {"stall_bedding.stall_number": "A1"}})   # left over
    assert "stall_number" not in view(client)["stall_bedding"]["structured"]
    before = len(notices(db))
    r = client.patch(PROFILE, headers=h("mgr_m"), json={"stall_bedding": {"bedding_type": "straw"}})
    assert r.status_code == 200, r.text
    assert horse(db)["stall"] is None and len(notices(db)) == before   # no change, no new notice
    r = client.patch(PROFILE, headers=h("mgr_m"), json={"stall_bedding": {"stall_number": "A1", "bedding_type": "straw"}})
    assert r.status_code == 200, r.text   # sent on purpose: a real change, gated, audited and told
    assert horse(db)["stall"] == "A1" and "stall_number" not in ledger(db)["stall_bedding"]
    assert db.horse_ledger_audit.find_one({"field_paths": "stall_bedding.stall_number", "action": "updated"})
    assert len(notices(db)) == before + 1 and "stall" in notices(db)[-1]["summary"]
    assert migrate(client)["taken"] == 0


def test_a_save_of_the_noted_field_clears_its_note(client, db, on):
    migrate(client)
    r = client.patch(PROFILE, headers=h("mgr_m"), json=turnout(turnout_group="pairs"))
    assert r.status_code == 200, r.text
    assert horse(db)["turnout_group"] == "pairs" and "turnout_group" not in ledger(db)["turnout"]
    assert not (ledger(db)["turnout"].get("ledger_had") or {})
    r = client.post(CHANGES, headers=h("mgr_m"), json={"reason": "Stall", "sections": {
        "stall_bedding": {"stall_number": "D9", "bedding_type": "straw"}}})
    assert r.status_code == 200, r.text
    assert horse(db)["stall"] == "D9" and "stall_number" not in ledger(db)["stall_bedding"]


def note_free_for_everyone_but_management(client, db, management_sees):
    add_groom(db)
    db.horse_access_grants.insert_one({"id": "lg_clt", "horse_id": "h_ace", "grant_type": "ledger_view",
                                       "category": "provider", "redactions": [], "status": "active"})
    try:
        mgr = view(client)["turnout"]["structured"]
        assert ("ledger_had" in mgr) is management_sees
        assert "ledger_had" not in view(client, "owner_o")["turnout"]["structured"]
        groom = client.get("/api/horse-ledger/h_ace", headers=h("groom_n"))
        assert groom.status_code == 200, groom.text
        assert "ledger_had" not in groom.text
        summary = client.get("/api/horse-ledger/h_ace/owner-summary", headers=h("owner_o"))
        assert summary.status_code == 200 and "ledger_had" not in summary.text and "geldings" not in summary.text
        granted = client.get("/api/horses/h_ace/ledger-view", params={"grant_id": "lg_clt"}, headers=h("owner_o"))
        assert granted.status_code == 200, granted.text
        assert "ledger_had" not in granted.text and "geldings" not in granted.text
    finally:
        USERS.pop("groom_n")


def test_the_note_reaches_no_reader_but_barn_management(client, db, on):
    migrate(client)
    note_free_for_everyone_but_management(client, db, management_sees=True)


def test_with_c72_off_after_the_migration_the_note_reaches_nobody(client, db, on, monkeypatch):
    migrate(client)
    monkeypatch.delenv("FACILITY_FEATURES", raising=False)   # the run is just before the switch, and C72 can go off
    note_free_for_everyone_but_management(client, db, management_sees=False)


def test_the_granted_view_and_the_ai_handoff_read_the_horse_records_turnout(client, db, on):
    from core import ai_care_handoffs, leasee_grants
    migrate(client)
    db[leasee_grants.COLLECTION].insert_one({"id": "lg_clt", "horse_id": "h_ace", "grant_type": "ledger_view",
                                             "category": "provider", "redactions": [], "status": "active"})
    db.horses.update_one({"id": "h_ace"}, {"$set": {"stall": None}})
    db.horse_care_profiles.update_one({"horse_id": "h_ace"}, {"$set": {"stall_bedding.stall_number": "A1"}})
    r = client.get("/api/horses/h_ace/ledger-view", params={"grant_id": "lg_clt"}, headers=h("owner_o"))
    assert r.status_code == 200, r.text
    care = r.json()["care_profile"]
    assert care["turnout"]["turnout_group"] == "mares" and "ledger_had" not in care["turnout"]
    assert "stall_number" not in care["stall_bedding"]   # a ledger copy is never shown
    plan = ai_care_handoffs.planned_snapshot(horse(db), ledger(db))
    assert plan["turnout"]["turnout_group"] == "mares"


# --- the script ---------------------------------------------------------------------------------------------

def test_the_script_refuses_anything_but_the_environment_named_twice(monkeypatch):
    remote = "mongodb+srv://cluster.example.test/"
    staging = {"MONGO_URL": remote, "DB_NAME": cli.STAGING_DB}
    assert cli.refusal("staging", cli.STAGING_DB, staging) is None
    assert "does not match" in cli.refusal("staging", "other_db", staging)
    assert "not the staging" in cli.refusal("staging", "prod_db", {**staging, "DB_NAME": "prod_db"})
    for host in ("127.0.0.1:27017", "127.0.0.2", "0.0.0.0", "[::1]", "db.localhost"):
        assert "loopback" in cli.refusal("staging", cli.STAGING_DB, {**staging, "MONGO_URL": f"mongodb://{host}/"}), host
    assert "not the production" in cli.refusal("production", "prod_db", {**staging, "DB_NAME": "prod_db"})
    monkeypatch.setattr(cli, "PRODUCTION_DB", "prod_db")
    assert "production cluster" in cli.refusal("production", "prod_db", {**staging, "DB_NAME": "prod_db"})
    production = {"MONGO_URL": "mongodb+srv://esproduction.example.test/", "DB_NAME": "prod_db"}
    assert cli.refusal("production", "prod_db", production) is None
    assert "not the production" in cli.refusal("production", "rehearsal", {**staging, "DB_NAME": "rehearsal"})
    assert "loopback" in cli.refusal("production", "prod_db", {"MONGO_URL": "mongodb://localhost/", "DB_NAME": "prod_db"})
    assert "loopback" in cli.refusal("local", cli.STAGING_DB, staging)
    assert "loopback" in cli.refusal("local", "x", {"MONGO_URL": "mongodb://db.example.test:27017/", "DB_NAME": "x"})
    assert "loopback" in cli.refusal("local", "x", {"MONGO_URL": "mongodb://127.0.0.1,db.example.test/", "DB_NAME": "x"})
    assert cli.refusal("local", "x", {"MONGO_URL": "mongodb://127.0.0.1:27079/?replicaSet=rs", "DB_NAME": "x"}) is None
    assert "must both be set" in cli.refusal("local", "x", {"DB_NAME": "x"})
    said = "".join(filter(None, (cli.refusal(e, "y", staging) for e in ("local", "staging", "production"))))
    assert "example.test" not in said and "mongodb" not in said


def test_every_apply_outside_local_needs_the_promoted_tree(monkeypatch, capsys):
    import asyncio
    import sys
    from scripts import backfill_trainer_package_pricing as sr04
    monkeypatch.setattr(sr04, "promoted_tree_problem", lambda: "HEAD is not an ancestor of origin/release/production")
    monkeypatch.setenv("MONGO_URL", "mongodb+srv://cluster.example.test/")
    monkeypatch.setenv("DB_NAME", cli.STAGING_DB)

    def run(*args):
        monkeypatch.setattr(sys, "argv", ["migrate", *args])
        with pytest.raises(SystemExit) as stopped:
            asyncio.run(cli._main())
        return stopped.value.code, capsys.readouterr().out
    code, out = run("--environment", "staging", "--database", cli.STAGING_DB, "--apply")
    assert code == 3 and "SR-04" in out
    monkeypatch.setattr(cli, "PRODUCTION_DB", "prod_db")
    monkeypatch.setenv("DB_NAME", "prod_db")
    monkeypatch.setenv("MONGO_URL", "mongodb+srv://esproduction.example.test/")
    code, out = run("--environment", "production", "--database", "prod_db", "--apply", "--allow-unpromoted")
    assert code == 3 and "staging only" in out
    code, out = run("--environment", "production", "--database", "prod_db", "--apply")
    assert code == 3 and "SR-04" in out and "example.test" not in out


def test_the_script_dry_runs_end_to_end_printing_counts_only(db):
    import os
    import subprocess
    import sys
    from pathlib import Path
    backend = Path(__file__).resolve().parents[1]
    url, name = os.environ["MONGO_URL"], db.name
    if not any(host in url for host in ("localhost", "127.0.0.1")):
        pytest.skip("needs a loopback MongoDB")
    env = {**os.environ, "MONGO_URL": url, "DB_NAME": name}
    run = lambda *args: subprocess.run([sys.executable, "-m", "scripts.migrate_c72_ledger_turnout", *args],
                                       cwd=backend, env=env, capture_output=True, text=True, timeout=120)
    dry = run("--environment", "local", "--database", name)
    assert dry.returncode == 0, dry.stderr[-2000:]
    assert '"taken": 1' in dry.stdout and "Dry run on local" in dry.stdout and url not in dry.stdout + dry.stderr
    assert ledger(db)["stall_bedding"]["stall_number"] == "A1"   # nothing written
    refused = run("--environment", "local", "--database", "someone_elses_db", "--apply")
    assert refused.returncode == 3 and "REFUSED" in refused.stdout and url not in refused.stdout + refused.stderr


# --- the note screen (#1016 review, 3 Nov): what clears a note, and where it shows -------------------------

DISMISS = "/api/horse-ledger/h_ace/ledger-had/dismiss"


def test_a_drawer_save_that_resends_the_field_keeps_the_note_a_changed_value_clears_it(client, db, on):
    migrate(client)   # horse "mares", note "Care Ledger had: geldings"
    # The drawer resends the shown group with every save: a paddock-only change keeps the note (lead, 3 Nov).
    r = client.patch(PROFILE, headers=h("mgr_m"), json=turnout(turnout_group="mares", pasture_paddock_assignment="South"))
    assert r.status_code == 200, r.text
    assert view(client)["turnout"]["structured"]["ledger_had"] == {"turnout_group": "geldings"}
    assert ledger(db)["turnout"]["pasture_paddock_assignment"] == "South"
    r = client.post(CHANGES, headers=h("mgr_m"), json={"reason": "Same group", "sections": {"turnout": {"turnout_group": "mares"}}})
    assert r.status_code == 200, r.text
    assert view(client)["turnout"]["structured"]["ledger_had"] == {"turnout_group": "geldings"}   # a plan change too
    r = client.patch(PROFILE, headers=h("mgr_m"), json=turnout(turnout_group="pairs"))
    assert r.status_code == 200, r.text
    assert "ledger_had" not in view(client)["turnout"]["structured"] and not note(db, "turnout")


def test_the_stall_note_stays_through_a_resent_stall_and_clears_when_the_stall_changes(client, db, on):
    db.horses.update_one({"id": "h_ace"}, {"$set": {"stall": "B2"}})
    migrate(client)   # stall "B2", note "Care Ledger had: A1"
    r = client.patch(PROFILE, headers=h("mgr_m"), json={"stall_bedding": {"stall_number": "B2", "bedding_type": "straw"}})
    assert r.status_code == 200, r.text
    assert view(client)["stall_bedding"]["structured"]["ledger_had"] == {"stall_number": "A1"}
    r = client.post(CHANGES, headers=h("mgr_m"), json={"reason": "Move", "sections": {"stall_bedding": {"stall_number": "C1"}}})
    assert r.status_code == 200, r.text
    assert "ledger_had" not in view(client)["stall_bedding"]["structured"]
    assert "ledger_had" not in ledger(db)["stall_bedding"]   # nor a bare barn stamp


def test_barn_management_dismisses_a_note_once_and_others_cannot(client, db, on):
    migrate(client)
    add_groom(db)
    try:
        assert client.post(DISMISS, headers=h("groom_n"), json={"section": "turnout", "field": "turnout_group"}).status_code == 403
        assert client.post(DISMISS, headers=h("owner_o"), json={"section": "turnout", "field": "turnout_group"}).status_code == 403
    finally:
        USERS.pop("groom_n")
    assert client.post(DISMISS, headers=h("mgr_m"), json={"section": "feeding", "field": "amount"}).status_code == 422
    assert client.post(DISMISS, headers=h("mgr_m"), json={"section": "turnout", "field": "turnout_schedule"}).status_code == 422
    first = client.post(DISMISS, headers=h("mgr_m"), json={"section": "turnout", "field": "turnout_group"})
    assert first.status_code == 200 and first.json() == {"ok": True, "dismissed": True}, first.text
    assert "ledger_had" not in view(client)["turnout"]["structured"] and "ledger_had" not in ledger(db)["turnout"]
    again = client.post(DISMISS, headers=h("mgr_m"), json={"section": "turnout", "field": "turnout_group"})
    assert again.status_code == 200 and again.json()["dismissed"] is False   # a no-op, not an error
    rows = list(db.horse_ledger_audit.find({"action": "ledger_had_dismissed"}, {"_id": 0}))
    assert len(rows) == 1 and rows[0]["field_paths"] == ["turnout.turnout_group"] and rows[0]["actor_user_id"] == "mgr_m"
    assert "geldings" not in str(rows)   # field path only, never the value
    assert horse(db)["turnout_group"] == "mares"   # dismissing changes nothing on the horse record


def test_dismiss_is_404_with_c72_off_and_a_note_from_another_barn_cannot_be_dismissed(client, db, on, monkeypatch):
    migrate(client)
    db.horse_care_profiles.update_one({"horse_id": "h_ace"}, {"$set": {"turnout.ledger_had._barn_id": "barn_before"}})
    r = client.post(DISMISS, headers=h("mgr_m"), json={"section": "turnout", "field": "turnout_group"})
    assert r.status_code == 200 and r.json()["dismissed"] is False   # not shown here, so not dismissed here
    assert note(db, "turnout") == {"turnout_group": "geldings"}
    monkeypatch.delenv("FACILITY_FEATURES", raising=False)
    assert client.post(DISMISS, headers=h("mgr_m"), json={"section": "turnout", "field": "turnout_group"}).status_code == 404


def test_a_moved_horses_stall_note_survives_a_bedding_only_save(client, db, on):
    db.horses.update_one({"id": "h_ace"}, {"$set": {"moved_at": "2026-10-01T00:00:00+00:00", "moved_from_barn_id": "b0"}})
    migrate(client)
    r = client.patch(PROFILE, headers=h("mgr_m"), json={"stall_bedding": {"bedding_type": "straw"}})
    assert r.status_code == 200, r.text
    assert view(client)["stall_bedding"]["structured"]["ledger_had"] == {"stall_number": "A1"}


def test_with_c72_off_a_section_save_keeps_the_note_for_when_c72_is_on(client, db, on, monkeypatch):
    migrate(client)
    monkeypatch.delenv("FACILITY_FEATURES", raising=False)
    r = client.patch(PROFILE, headers=h("mgr_m"), json={"turnout": {"pasture_paddock_assignment": "South"}})
    assert r.status_code == 200, r.text
    assert "ledger_had" not in view(client)["turnout"]["structured"]   # never shown with C72 off
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans,trainer_authority")
    assert view(client)["turnout"]["structured"]["ledger_had"] == {"turnout_group": "geldings"}


def test_a_note_equal_to_the_horse_record_or_made_at_another_barn_is_not_shown(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans,trainer_authority")
    note = {"turnout_group": "geldings", clt.NOTE_BARN: "barn_a", clt.NOTE_HORSE: {"turnout_group": "mares"}}
    here = {"id": "h", "barn_id": "barn_a", "turnout_group": "mares"}
    shown = clt.project("turnout", {"ledger_had": note}, here, show_had=True, ledger_barn_id="barn_a")
    assert shown["ledger_had"] == {"turnout_group": "geldings"}   # the barn stamp is never shown
    same = clt.project("turnout", {"ledger_had": note}, {**here, "turnout_group": "geldings"}, show_had=True,
                       ledger_barn_id="barn_a")
    assert "ledger_had" not in same   # the horse page set the same value: nothing to say
    # Moved to barn_b, whose save stamped the ledger with barn_b: barn_a's note stays out of sight.
    moved = clt.project("turnout", {"ledger_had": note}, {**here, "barn_id": "barn_b", "turnout_group": None},
                        show_had=True, ledger_barn_id="barn_b")
    assert not (moved or {}).get("ledger_had")
    unstamped = clt.project("turnout", {"ledger_had": {"turnout_group": "geldings"}}, here, show_had=True,
                            ledger_barn_id="barn_a")
    assert "ledger_had" not in unstamped
    # Changed since the note was made, by any writer: the note has nothing left to say.
    changed = clt.project("turnout", {"ledger_had": note}, {**here, "turnout_group": "pairs"}, show_had=True,
                          ledger_barn_id="barn_a")
    assert "ledger_had" not in changed
    blank_then = {**note, clt.NOTE_HORSE: {"turnout_group": None}}
    assert clt.project("turnout", {"ledger_had": blank_then}, {**here, "turnout_group": ""}, show_had=True,
                       ledger_barn_id="barn_a")["ledger_had"] == {"turnout_group": "geldings"}   # blank is blank
    # Never an instruction change (FF-08-R005), however the note changes.
    from core import care_instruction_reviews as cir
    assert cir.material_paths({"turnout": {"buddies": "Juno", "ledger_had": note}}, {"turnout": {"buddies": "Juno"}},
                              ["turnout"]) == []


def test_a_change_on_the_horse_page_hides_the_note(client, db, on):
    migrate(client)   # horse "mares", note "geldings"
    r = client.patch("/api/horses/h_ace", headers=h("mgr_m"), json={"turnout_group": "pairs"})
    assert r.status_code == 200, r.text
    assert "ledger_had" not in view(client)["turnout"]["structured"]   # the field changed: nothing left to say
    assert client.post(DISMISS, headers=h("mgr_m"), json={"section": "turnout", "field": "turnout_group"}).json()["dismissed"] is False


def test_the_dismissal_is_in_management_history_only(client, db, on):
    migrate(client)
    assert client.post(DISMISS, headers=h("mgr_m"), json={"section": "turnout", "field": "turnout_group"}).json()["dismissed"]
    def actions(user):
        r = client.get("/api/horse-ledger/h_ace/history", headers=h(user))
        assert r.status_code == 200, r.text
        return str(r.json())
    assert "ledger_had_dismissed" in actions("mgr_m")
    assert "ledger_had_dismissed" not in actions("owner_o")


def test_a_note_on_a_ledger_written_at_another_barn_is_not_dismissed(client, db, on):
    migrate(client)
    db.horse_care_profiles.update_one({"horse_id": "h_ace"}, {"$set": {"barn_id": "barn_before"}})
    r = client.post(DISMISS, headers=h("mgr_m"), json={"section": "turnout", "field": "turnout_group"})
    assert r.status_code == 200 and r.json()["dismissed"] is False
    assert note(db, "turnout") == {"turnout_group": "geldings"}
    assert ledger(db)["turnout"]["ledger_had"][clt.NOTE_HORSE] == {"turnout_group": "mares"}


# --- notes follow the horse record outside the ledger (lead, 3 Nov: a production switch-on blocker) ----------

def run_app(client, fn):
    from core.db import db as app_db

    async def run():
        return await fn(app_db)
    return client.portal.call(run)


def test_a_horse_page_change_clears_the_note_for_good_and_a_resent_value_keeps_it(client, db, on):
    migrate(client)   # horse "mares", note "geldings"
    r = client.patch("/api/horses/h_ace", headers=h("mgr_m"), json={"turnout_group": "mares"})
    assert r.status_code == 200, r.text
    assert view(client)["turnout"]["structured"]["ledger_had"] == {"turnout_group": "geldings"}   # unchanged: kept
    assert client.patch("/api/horses/h_ace", headers=h("mgr_m"), json={"turnout_group": "pairs"}).status_code == 200
    assert not note(db, "turnout")
    # Set back to the value the note was made against: the note does not come back.
    assert client.patch("/api/horses/h_ace", headers=h("mgr_m"), json={"turnout_group": "mares"}).status_code == 200
    assert "ledger_had" not in view(client)["turnout"]["structured"] and not note(db, "turnout")


def test_an_approved_turnout_request_on_the_horse_clears_the_note(client, db, on):
    migrate(client)
    grant_trainer(client)
    asked = client.post(f"{ROOT}/horses/h_ace/turnout-requests", headers=h("trainer_t"),
                        json={"target": "horse", "field": "turnout_group", "value": "pairs"})
    assert asked.status_code == 200, asked.text
    done = decide(client, asked.json())
    assert done.status_code == 200, done.text
    assert horse(db)["turnout_group"] == "pairs" and not note(db, "turnout")


def test_a_move_leaves_every_note_behind(client, db, on):
    db.horses.update_one({"id": "h_ace"}, {"$set": {"stall": "B2"}})
    migrate(client)   # both fields noted
    assert note(db, "turnout") and note(db, "stall_bedding")
    run_app(client, lambda app_db: clt.horse_moved(app_db, "h_ace"))
    assert "ledger_had" not in ledger(db)["turnout"] and "ledger_had" not in ledger(db)["stall_bedding"]
    assert ledger(db)["turnout"]["buddies"] == "Juno" and ledger(db)["stall_bedding"]["bedding_type"] == "shavings"
    run_app(client, lambda app_db: clt.horse_moved(app_db, "h_ace"))   # nothing left: a no-op


def test_the_passport_transfer_summary_reads_the_group_from_the_horse_record(client, db, on):
    from routes.horse_ledger import build_owner_safe_transfer_care_summary
    summary = run_app(client, lambda app_db: build_owner_safe_transfer_care_summary(app_db, horse(db)))
    assert summary["turnout"]["structured"]["turnout_group"] == "mares"   # the horse record, not the ledger's "geldings"
    assert "ledger_had" not in str(summary) and "geldings" not in str(summary)


# --- #1024 review: every path, and a clear that fails never fails the write -----------------------------------

def test_the_guarded_horse_page_path_and_the_stall_clear_notes_too(client, db, on):
    db.horses.update_one({"id": "h_ace"}, {"$set": {"stall": "B2"}})
    migrate(client)   # both noted
    r = client.patch("/api/horses/h_ace", headers=h("mgr_m"),
                     json={"request_id": "c72-guarded-1", "base": {"stall": "B2"}, "stall": "C3"})
    assert r.status_code == 200, r.text
    assert horse(db)["stall"] == "C3" and not note(db, "stall_bedding") and note(db, "turnout")
    stale = client.patch("/api/horses/h_ace", headers=h("mgr_m"),
                         json={"request_id": "c72-guarded-2", "base": {"turnout_group": "geldings"}, "turnout_group": "pairs"})
    assert stale.status_code == 409, stale.text   # refused: the note stays
    assert note(db, "turnout") == {"turnout_group": "geldings"}


def test_blank_written_over_blank_keeps_the_note(client, db, on):
    db.horses.update_one({"id": "h_ace"}, {"$set": {"moved_at": "2026-10-01T00:00:00+00:00", "moved_from_barn_id": "b0",
                                                   "stall": ""}})
    migrate(client)   # a moved horse: the stall note kept for management
    r = client.patch("/api/horses/h_ace", headers=h("mgr_m"), json={"stall": None})
    assert r.status_code == 200, r.text
    assert note(db, "stall_bedding") == {"stall_number": "A1"}


def test_a_refused_approval_keeps_the_note(client, db, on):
    migrate(client)
    grant_trainer(client)
    asked = client.post(f"{ROOT}/horses/h_ace/turnout-requests", headers=h("trainer_t"),
                        json={"target": "horse", "field": "turnout_group", "value": "pairs"}).json()
    db.horses.update_one({"id": "h_ace"}, {"$set": {"turnout_group": "colts"}})   # changed meanwhile
    assert decide(client, asked).status_code == 409
    assert note(db, "turnout") == {"turnout_group": "geldings"}


def test_a_note_made_before_the_horses_last_move_never_shows_even_if_its_clear_failed(client, db, on):
    db.horses.update_one({"id": "h_ace"}, {"$set": {"moved_at": "2026-10-01T00:00:00+00:00", "moved_from_barn_id": "b0"}})
    migrate(client)   # made after that move: shown
    assert view(client)["stall_bedding"]["structured"]["ledger_had"] == {"stall_number": "A1"}
    # Away and back with the stall cleared both times, and the move's clear missed: the note stays out of sight.
    db.horses.update_one({"id": "h_ace"}, {"$set": {"moved_at": "2099-01-01T00:00:00+00:00", "stall": None}})
    assert "ledger_had" not in (view(client)["stall_bedding"]["structured"] or {})
    assert client.post(DISMISS, headers=h("mgr_m"), json={"section": "stall_bedding", "field": "stall_number"}).json()["dismissed"] is False


def test_a_failed_clear_never_fails_the_horse_write_nor_loses_the_owner_notice(client, db, on, monkeypatch):
    migrate(client)

    async def broken(*a, **kw):
        raise RuntimeError("database blip")
    monkeypatch.setattr(clt, "_clear_notes", broken)
    r = client.patch("/api/horses/h_ace", headers=h("mgr_m"), json={"turnout_group": "pairs"})
    assert r.status_code == 200, r.text
    assert horse(db)["turnout_group"] == "pairs"
    assert any("turnout group" in n["summary"] for n in notices(db))
    def broken_paths(*a, **kw):
        raise RuntimeError("database blip")
    monkeypatch.setattr(clt, "_copy_paths", broken_paths)   # inside horse_moved: logged, never raised to the move
    run_app(client, lambda app_db: clt.horse_moved(app_db, "h_ace"))


def test_with_c72_off_a_horse_page_change_still_clears_the_note(client, db, on, monkeypatch):
    migrate(client)
    monkeypatch.delenv("FACILITY_FEATURES", raising=False)
    assert client.patch("/api/horses/h_ace", headers=h("mgr_m"), json={"turnout_group": "pairs"}).status_code == 200
    assert not note(db, "turnout")


def test_production_is_its_one_pinned_database_on_a_non_loopback_host():
    # Not monkeypatched: the value the script ships with.
    assert cli.PRODUCTION_DB == "equinesync_production"
    good = "equinesync_production"
    for remote in ("mongodb+srv://esproduction.bubcyor.mongodb.net/", "mongodb+srv://u:p@ESProduction.x.mongodb.net./",
                   "mongodb://esproduction.a.example.test:27017,esproduction.b.example.test:27017/?replicaSet=rs"):
        assert cli.refusal("production", good, {"MONGO_URL": remote, "DB_NAME": good}) is None, remote
    # The production database name on any other cluster is a copy of it, never production.
    for remote in ("mongodb+srv://cluster.example.test/", "mongodb://203.0.113.5:27017/", "mongodb+srv://esproduction/",
                   "mongodb+srv://esproduction./", "mongodb+srv://notesproduction.x.mongodb.net/",
                   "mongodb+srv://esproduction-copy.x.mongodb.net/",
                   "mongodb+srv://staging.esproduction.x.mongodb.net/",
                   "mongodb://esproduction.a.example.test:27017,203.0.113.5:27017/?replicaSet=rs"):
        said = cli.refusal("production", good, {"MONGO_URL": remote, "DB_NAME": good})
        assert said == "production runs only on the production cluster", remote
        assert "example" not in said and "mongodb" not in said and "203.0" not in said
    remote = {"MONGO_URL": "mongodb+srv://esproduction.bubcyor.mongodb.net/"}
    for other in ("equinesync_prod", "equinesync_production_copy", "Equinesync_production", " equinesync_production",
                  "equinesync_production\n", cli.STAGING_DB, "rehearsal"):
        assert cli.refusal("production", other, {**remote, "DB_NAME": other}) == "DB_NAME is not the production database", other
    # A local restore of the production backup keeps its name: no form of this machine passes.
    for url in ("mongodb://localhost:27017/", "mongodb://127.0.0.1/", "mongodb://[::1]/", "mongodb://0.0.0.0/",
                "mongodb://127.1/", "mongodb://localhost./", "mongodb://2130706433/", "mongodb://0x7f000001/",
                "mongodb://ip6-localhost/", "mongodb://[::ffff:127.0.0.1]/", "mongodb+srv://localhost/",
                "mongodb://%2Ftmp%2Fmongodb-27017.sock/", "mongodb://203.0.113.5,127.0.0.1/",
                "mongodb://[fe80::1%25lo0]:27017/", "mongodb://[fe80::1]:27017/", "mongodb+srv://LOCALHOST.:27017/"):
        assert cli.refusal("production", good, {"MONGO_URL": url, "DB_NAME": good}) == \
            "production runs never use a loopback MongoDB", url
    assert "does not match" in cli.refusal("production", "equinesync_staging", {**remote, "DB_NAME": good})
