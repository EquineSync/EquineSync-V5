"""A workspace-editor action refused before its write began is released, not held (Facilities, 7 Nov 2026).

Before this, every refusal after the receipt was claimed left the receipt pending for good: "Check saved action" could
never finish it, and the page's actions stayed off. Now a refusal the save proves came before its write (execute's own
checks, the pre-write steps of a page in SAVES_THAT_MARK_THEIR_WRITE, an aborted arena transaction) is recorded as
"nothing saved". Anything after the write began, any 5xx, and any other page stay held. Real app and MongoDB.

FF-25-R010 (15 Dec 2026): two refusals raised after the write began also prove nothing was saved, and are released: the
conditional write matched nothing (someone else's change got there first), and an archive put back whole because the
item went out on loan meanwhile. The races below are real: the other person's request lands inside this one.
"""
import asyncio

import pytest
from fastapi import HTTPException

from core.auth import create_token

BARN = "barn_release"
BLOCKS = "/api/feature-modules/arena-schedule/records"
HELD = "This action is not yet confirmed. Check its receipt; do not repeat it."


def h(user="mgr_rel"):
    return {"Authorization": f"Bearer {create_token(user, 'barn_manager', BARN)}", "Content-Type": "application/json"}


def booking(**changes):
    return {"arena_name": "Indoor", "title": "Lesson", "date": "2026-11-10", "start_time": "10:00",
            "end_time": "11:00", "status": "reserved", **changes}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Release Barn", "status": "active"})
    db.users.insert_one({"id": "mgr_rel", "email": "mgr_rel@example.test", "full_name": "Manager", "role": "barn_manager",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active"})
    db.equipment_items.insert_one({"id": "eq_1", "barn_id": BARN, "data": {"name": "Spare bridle", "condition": "good"}})
    return db


def act(client, subject, action, target, data, rid, user="mgr_rel"):
    version = client.get("/api/editor-sources/workspace_module", params={"subject_id": subject}, headers=h(user)).json()["source_version"]
    return client.post(f"/api/editor-commands/workspace_module/{action}", headers=h(user), json={
        "request_id": rid, "base_version": version,
        "context": {"subject_id": subject, "record_id": None, "source_version": "everyday-editor:v1"},
        "data": {"target_id": target, "data": data}})


def receipt(client, action, rid):
    return client.get(f"/api/editor-commands/workspace_module/{action}/{rid}", headers=h()).json()


def refuse_on_call(monkeypatch, module, name, call, error):
    """Let the real function run, except on the n-th call, which raises."""
    real, calls = getattr(module, name), []
    async def wrapped(*args, **kwargs):
        calls.append(1)
        if len(calls) == call:
            raise error
        return await real(*args, **kwargs)
    monkeypatch.setattr(module, name, wrapped)
    return calls


def released(response, db, rid, client, action="update"):
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["state"], body["rejection_code"], body["requires_source_review"]) == ("rejected", "module_action_not_applied", True)
    stored = db.registered_editor_command_receipts.find_one({"request_id": rid})
    assert stored["state"] == "rejected" and stored["no_effect_proof"]["effect"] == "not_recorded"
    assert receipt(client, action, rid)["rejection_code"] == "module_action_not_applied"  # a lost response finds it too
    return body


def held(response, db, rid):
    assert response.status_code >= 400, response.text
    assert db.registered_editor_command_receipts.find_one({"request_id": rid})["state"] == "pending"


def test_execute_own_check_refusing_after_the_claim_is_released(client, db, monkeypatch):
    # The race #1185 left: the preflight passed, then a booking landed before execute checked again.
    from core import arena_admission
    made = client.post(BLOCKS, headers=h(), json={"data": booking()}).json()
    refuse_on_call(monkeypatch, arena_admission, "classify", 2,
                   HTTPException(409, {"code": "calendar_conflict_review_required", "message": "This overlaps another block in this arena."}))
    body = released(act(client, "arena-schedule", "update", made["id"], {"status": "maintenance"}, "rel-0001"), db, "rel-0001", client)
    assert body["message"] == "This overlaps another block in this arena."
    assert db.arena_schedule_blocks.find_one({"id": made["id"]})["data"]["status"] == "reserved"
    again = act(client, "arena-schedule", "update", made["id"], {"status": "maintenance"}, "rel-0002")
    assert again.status_code == 200 and again.json()["state"] == "completed", again.text  # the page is free again


def test_a_refusal_inside_the_arena_transaction_is_released(client, db, monkeypatch):
    from core import arena_admission
    made = client.post(BLOCKS, headers=h(), json={"data": booking()}).json()
    revision = db.arena_admission_revisions.find_one({"_id": BARN})["revision"]
    refuse_on_call(monkeypatch, arena_admission, "classify", 3,  # preflight, execute's preflight, then the transaction
                   HTTPException(409, {"code": "calendar_conflict_review_required", "message": "Overlap."}))
    released(act(client, "arena-schedule", "update", made["id"], {"status": "maintenance"}, "rel-0003"), db, "rel-0003", client)
    assert db.arena_admission_revisions.find_one({"_id": BARN})["revision"] == revision  # the transaction aborted
    assert db.arena_schedule_blocks.find_one({"id": made["id"]})["data"]["status"] == "reserved"


def test_an_arena_archive_the_admission_refuses_is_released(client, db, monkeypatch):
    from core import arena_admission
    made = client.post(BLOCKS, headers=h(), json={"data": booking()}).json()
    async def refuse(*args, **kwargs):
        raise HTTPException(409, "The reservation changed. Review the current record before acting.")
    monkeypatch.setattr(arena_admission, "update", refuse)
    released(act(client, "arena-schedule", "archive", made["id"], {}, "rel-0004"), db, "rel-0004", client, "archive")
    assert "archived_at" not in db.arena_schedule_blocks.find_one({"id": made["id"]})


def test_an_equipment_save_refused_before_its_write_is_released(client, db, monkeypatch):
    from core import turnout_plans
    refuse_on_call(monkeypatch, turnout_plans, "check", 1, HTTPException(409, {"message": "Not now."}))
    body = released(act(client, "equipment", "update", "eq_1", {"condition": "repair"}, "rel-0005"), db, "rel-0005", client)
    assert body["message"] == "Not now."
    assert db.equipment_items.find_one({"id": "eq_1"})["data"]["condition"] == "good"


def test_a_refusal_after_the_write_began_stays_held(client, db, monkeypatch):
    from core import turnout_approvals
    async def refuse(*args, **kwargs):
        raise HTTPException(409, "after the write")
    monkeypatch.setattr(turnout_approvals, "send_owner_notices", refuse)
    held(act(client, "equipment", "update", "eq_1", {"condition": "repair"}, "rel-0006"), db, "rel-0006")
    assert db.equipment_items.find_one({"id": "eq_1"})["data"]["condition"] == "repair"  # it was written
    assert receipt(client, "update", "rel-0006")["message"] == HELD


def test_a_server_error_before_the_write_stays_held(client, db, monkeypatch):
    from core import arena_admission
    made = client.post(BLOCKS, headers=h(), json={"data": booking()}).json()
    refuse_on_call(monkeypatch, arena_admission, "classify", 3, HTTPException(503, "unavailable"))
    held(act(client, "arena-schedule", "update", made["id"], {"status": "maintenance"}, "rel-0007"), db, "rel-0007")


def test_a_page_whose_save_is_not_listed_stays_held(client, db, monkeypatch):
    from core import turnout_plans
    from routes import backlog
    monkeypatch.setattr(backlog, "SAVES_THAT_MARK_THEIR_WRITE", frozenset({"arena-schedule"}))
    refuse_on_call(monkeypatch, turnout_plans, "check", 1, HTTPException(409, "Not now."))
    held(act(client, "equipment", "update", "eq_1", {"condition": "repair"}, "rel-0008"), db, "rel-0008")


@pytest.mark.parametrize("tamper", [{"target_id": "another_block"}, {"extra": "field"}])
def test_a_proof_that_does_not_match_the_claim_stays_held(client, db, monkeypatch, tamper):
    from core import arena_admission, editor_commands
    made = client.post(BLOCKS, headers=h(), json={"data": booking()}).json()
    real = editor_commands.ModuleActionNotApplied
    class Tampered(real):
        def __init__(self, proof, detail):
            super().__init__({**proof, **tamper}, detail)
    monkeypatch.setattr(editor_commands, "ModuleActionNotApplied", Tampered)
    refuse_on_call(monkeypatch, arena_admission, "classify", 2, HTTPException(409, "Overlap."))
    held(act(client, "arena-schedule", "update", made["id"], {"status": "maintenance"}, "rel-0009"), db, "rel-0009")


def test_an_equipment_archive_refused_by_its_loan_check_in_the_save_is_released(client, db, monkeypatch):
    from core import tack_loans
    refuse_on_call(monkeypatch, tack_loans, "check_archive", 3,  # preflight, execute's preflight, then archive_record
                   HTTPException(409, "This item is out on loan. Record its return before archiving it."))
    released(act(client, "equipment", "archive", "eq_1", {}, "rel-0010"), db, "rel-0010", client, "archive")
    assert "archived_at" not in db.equipment_items.find_one({"id": "eq_1"})


def test_an_equipment_archive_undone_after_its_write_stays_held(client, db, monkeypatch):
    from core import tack_loans
    async def undo(*args, **kwargs):
        raise HTTPException(409, "This item went out on loan while it was being archived.")
    monkeypatch.setattr(tack_loans, "undo_archive_if_on_loan", undo)
    held(act(client, "equipment", "archive", "eq_1", {}, "rel-0011"), db, "rel-0011")
    assert "archived_at" in db.equipment_items.find_one({"id": "eq_1"})  # the write happened


def test_a_page_not_listed_is_held_even_when_execute_own_check_refuses(client, db, monkeypatch):
    from core import arena_admission
    from routes import backlog
    made = client.post(BLOCKS, headers=h(), json={"data": booking()}).json()
    monkeypatch.setattr(backlog, "SAVES_THAT_MARK_THEIR_WRITE", frozenset({"equipment"}))
    refuse_on_call(monkeypatch, arena_admission, "classify", 2, HTTPException(409, "Overlap."))
    held(act(client, "arena-schedule", "update", made["id"], {"status": "maintenance"}, "rel-0012"), db, "rel-0012")


# ---- FF-25-R010: refused after the write began, with nothing saved ----

@pytest.fixture
def second_manager(db):
    db.users.insert_one({"id": "mgr_two", "email": "mgr_two@example.test", "full_name": "Second manager",
                         "role": "barn_manager", "barn_id": BARN, "email_verified": True, "account_status": "active",
                         "role_status": "active"})


def land_during(monkeypatch, module, name, call, other_request):
    """On the n-th call of a step this save only reads in, the real step runs and then another person's whole request
    lands, through the same app, before this save goes on to its write. Returns that request's response."""
    real, calls, landed = getattr(module, name), [], []
    async def wrapped(*args, **kwargs):
        calls.append(1)
        mine = len(calls) == call
        result = await real(*args, **kwargs)
        if mine:
            landed.append(await asyncio.to_thread(other_request))  # off the app's loop, which serves it
        return result
    monkeypatch.setattr(module, name, wrapped)
    return landed


def refusals_of(monkeypatch, module, name):
    """What the real step raises, by class. Other refusals say the same words, so the words don't prove which one it was."""
    real, raised = getattr(module, name), []
    async def wrapped(*args, **kwargs):
        try:
            return await real(*args, **kwargs)
        except HTTPException as refusal:
            raised.append(type(refusal))
            raise
    monkeypatch.setattr(module, name, wrapped)
    return raised


def equipment(db, item="eq_1"):
    return db.equipment_items.find_one({"id": item}, {"_id": 0})


def test_an_equipment_edit_that_loses_a_race_is_released(client, db, second_manager, monkeypatch):
    from core import onboarding_commands as commands, turnout_plans
    raised = refusals_of(monkeypatch, commands, "cas_fields")
    landed = land_during(monkeypatch, turnout_plans, "check", 1, lambda: act(
        client, "equipment", "update", "eq_1", {"condition": "repair"}, "rel-win-1", "mgr_two"))
    lost = act(client, "equipment", "update", "eq_1", {"location": "Rack 3"}, "rel-0013")
    assert landed[0].json()["state"] == "completed", landed[0].text
    assert raised == [commands.FieldConflict]  # the conditional write itself, not a check before it
    body = released(lost, db, "rel-0013", client)
    assert body["message"] == "The record changed while this action was being submitted."
    now = equipment(db)  # the other person's change stands and none of this one is in it
    assert now["data"] == {"name": "Spare bridle", "condition": "repair"} and now["updated_by"] == "mgr_two"
    again = act(client, "equipment", "update", "eq_1", {"location": "Rack 3"}, "rel-0014")
    assert again.status_code == 200 and again.json()["state"] == "completed", again.text
    assert equipment(db)["data"] == {"name": "Spare bridle", "condition": "repair", "location": "Rack 3"}


def test_an_equipment_archive_that_loses_a_race_is_released(client, db, second_manager, monkeypatch):
    from core import onboarding_commands as commands, turnout_plans
    raised = refusals_of(monkeypatch, commands, "cas_fields")
    landed = land_during(monkeypatch, turnout_plans, "check", 1, lambda: act(
        client, "equipment", "update", "eq_1", {"condition": "repair"}, "rel-win-2", "mgr_two"))
    lost = act(client, "equipment", "archive", "eq_1", {}, "rel-0015")
    assert landed[0].json()["state"] == "completed", landed[0].text
    assert raised == [commands.FieldConflict]
    body = released(lost, db, "rel-0015", client, "archive")
    assert body["message"] == "The record changed while this action was being submitted."
    now = equipment(db)
    assert "archived_at" not in now and now["data"]["condition"] == "repair" and now["updated_by"] == "mgr_two"
    again = act(client, "equipment", "archive", "eq_1", {}, "rel-0016")
    assert again.status_code == 200 and again.json()["state"] == "completed", again.text
    assert equipment(db)["archived_at"]


def test_a_lost_race_on_a_page_not_listed_stays_held(client, db, second_manager, monkeypatch):
    from core import turnout_plans
    from routes import backlog
    monkeypatch.setattr(backlog, "SAVES_THAT_MARK_THEIR_WRITE", frozenset({"arena-schedule"}))
    landed = land_during(monkeypatch, turnout_plans, "check", 1, lambda: act(
        client, "equipment", "update", "eq_1", {"condition": "repair"}, "rel-win-3", "mgr_two"))
    held(act(client, "equipment", "update", "eq_1", {"location": "Rack 3"}, "rel-0017"), db, "rel-0017")
    assert landed[0].json()["state"] == "completed", landed[0].text
    assert equipment(db)["data"] == {"name": "Spare bridle", "condition": "repair"}


@pytest.fixture
def lendable(client, db, monkeypatch):
    """Loans on, and eq_1 may be lent: lend() is a real checkout."""
    monkeypatch.setenv("FACILITY_FEATURES", "tack_loans")
    db.users.insert_one({"id": "rider_rel", "email": "rider_rel@example.test", "full_name": "Rider", "role": "rider",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                         "minor_status": "adult"})
    made = client.put("/api/tack-loans/items/eq_1", headers=h(), json={"version": 0, "loanable": True})
    assert made.status_code == 200, made.text
    return lambda: client.post("/api/tack-loans", headers=h(), json={
        "request_id": "loan-rel-1", "item_id": "eq_1", "holder_user_id": "rider_rel"})


def test_an_archive_put_back_for_a_loan_is_released(client, db, lendable, monkeypatch):
    from core import tack_loans
    before = equipment(db)
    raised = refusals_of(monkeypatch, tack_loans, "undo_archive_if_on_loan")
    landed = land_during(monkeypatch, tack_loans, "check_archive", 3, lendable)  # the save's own check, the last one
    refused = act(client, "equipment", "archive", "eq_1", {}, "rel-0018")
    assert landed[0].status_code == 200 and landed[0].json()["state"] == "out", landed[0].text
    assert raised == [tack_loans.ArchiveUndone]
    body = released(refused, db, "rel-0018", client, "archive")
    assert body["message"] == "This item is out on loan. Record its return before archiving it."
    assert equipment(db) == before  # put back exactly, and the loan stands
    assert db.tack_loans.count_documents({"item_id": "eq_1", "state": "out"}) == 1
    again = act(client, "equipment", "update", "eq_1", {"location": "Rack 3"}, "rel-0019")
    assert again.status_code == 200 and again.json()["state"] == "completed", again.text


def test_an_archive_that_could_not_be_put_back_stays_held(client, db, lendable, monkeypatch):
    from core import tack_loans
    land_during(monkeypatch, tack_loans, "check_archive", 3, lendable)
    real = tack_loans.active_loan
    async def moved_on(*args, **kwargs):  # the archived row changed before the undo reached it
        db.equipment_items.update_one({"id": "eq_1", "archived_at": {"$exists": True}},
                                      {"$set": {"archived_at": "2026-12-15T00:00:00+00:00"}})
        return await real(*args, **kwargs)
    monkeypatch.setattr(tack_loans, "active_loan", moved_on)
    held(act(client, "equipment", "archive", "eq_1", {}, "rel-0020"), db, "rel-0020")
    assert equipment(db)["archived_at"] == "2026-12-15T00:00:00+00:00"  # still archived
