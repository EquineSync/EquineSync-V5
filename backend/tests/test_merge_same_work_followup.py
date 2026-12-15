"""21k follow-up, before merge_moves_records goes on (the lead's review of #1531, 17 Nov 2026).

1. An occurrence a person touched is never ended with its template: one moved on its own (occurrence_exception) or
   reassigned (last_reassignment), as a template edit keeps them (care_recurrence.replaceable_filter, FF-21-R003). It
   moves with the horse and is listed in the preview to check.
3. A due or overdue occurrence of an ended template is paired by slot with the kept template's own: where the kept
   template has that slot, it is a double and ends; where it doesn't, it moves as open work.
7. A missing priority is "standard", as task_engine writes it.
Real app and Mongo.
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from test_merge_same_work import _ended, _headers, _merged, _preview, _seed, _soon, _task, _tpl, switched_on  # noqa: F401 (autouse)


def _pair(db):
    db.task_templates.insert_many([_tpl("kept", "h_main"), _tpl("dup", "h_dup")])


# -- 1: touched occurrences ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("touch", [{"occurrence_exception": True, "occurrence_key": "slot"},
                                   {"last_reassignment": {"id": "re_1", "to": "someone"}}],
                         ids=["moved_on_its_own", "reassigned"])
def test_a_touched_future_occurrence_is_never_ended_with_its_template(client, isolated_app_database, touch):
    db = isolated_app_database
    _seed(db)
    _pair(db)
    later = _soon(3)
    db.tasks.insert_many([
        _task("i_plain", "h_dup", later, template_id="dup", category="turnout", title="Turn out to the big field"),
        _task("i_touched", "h_dup", later + timedelta(hours=2), template_id="dup", category="turnout",
              title="Turn out to the big field", **touch)])
    assert any(item.get("why") == "touched" for item in _preview(client)["same_work"]["check"])   # no kept slot: it moves
    assert _merged(client)["state"] == "completed"
    assert db.task_templates.find_one({"id": "dup"})["active"] is False
    assert db.tasks.find_one({"id": "i_plain"})["status"] == "cancelled"
    touched = db.tasks.find_one({"id": "i_touched"})
    assert (touched["status"], touched["linked_horse_ids"]) == ("scheduled", ["h_main"])   # moved with the horse
    entry = next(e for (c, _), e in _ended(db).items() if c == "task_templates")
    assert [c["id"] for c in entry["cancelled"]] == ["i_plain"]


# -- 3: due occurrences paired by slot -------------------------------------------------------------------------------

def test_a_due_occurrence_whose_slot_the_kept_template_has_ends_and_one_without_moves(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _pair(db)
    due, lonely = _soon(-1), _soon(-2)
    db.tasks.insert_many([
        _task("k_due", "h_main", due, template_id="kept", category="turnout", title="Turn out to the big field"),
        _task("d_due", "h_dup", due, template_id="dup", category="turnout", title="Turn out to the big field"),
        _task("d_lonely", "h_dup", lonely, template_id="dup", category="turnout", title="Turn out to the big field")])
    assert _merged(client)["state"] == "completed"
    doubled = db.tasks.find_one({"id": "d_due"})
    assert (doubled["status"], doubled["cancel_reason"], doubled["duplicate_of"]) == ("cancelled", "merged_duplicate", "kept")
    assert doubled["linked_horse_ids"] == ["h_dup"]   # ends where it was
    moved = db.tasks.find_one({"id": "d_lonely"})
    assert (moved["status"], moved["linked_horse_ids"]) == ("scheduled", ["h_main"])
    assert db.tasks.find_one({"id": "k_due"})["status"] == "scheduled"


def test_a_due_occurrence_paired_with_a_finished_kept_one_still_ends(client, isolated_app_database):
    """The kept template's slot was done: the merged copy of it is still the same work, not new work."""
    db = isolated_app_database
    _seed(db)
    _pair(db)
    due = _soon(-1)
    db.tasks.insert_many([
        _task("k_done", "h_main", due, template_id="kept", status="completed"),
        _task("d_due", "h_dup", due, template_id="dup")])
    assert _merged(client)["state"] == "completed"
    assert db.tasks.find_one({"id": "d_due"})["status"] == "cancelled"


def test_a_touched_occurrence_whose_slot_the_kept_template_fills_ends_and_nothing_is_carried(client, isolated_app_database):
    """The lead's review of #1567 (care safety): a reassigned occurrence keeps its time, so moving it would put two of
    the same task at one time (a dose given twice). Where the kept template already has that slot, the merged one ends.
    Its person is not carried (the lead's round-2 ruling): the kept occurrence keeps its own, and the journal and the
    owners' notice say a reassignment was not carried, so someone checks the kept task's person."""
    db = isolated_app_database
    _seed(db)
    _pair(db)
    due = _soon(-1)
    db.tasks.insert_many([
        _task("k_due", "h_main", due, template_id="kept", assignee_user_id=None),
        _task("d_due", "h_dup", due, template_id="dup", assignee_user_id="k21_groom",
              last_reassignment={"id": "re_2", "to": "k21_groom"})])
    assert _merged(client)["state"] == "completed"
    ended = db.tasks.find_one({"id": "d_due"})
    assert (ended["status"], ended["cancel_reason"], ended["linked_horse_ids"]) == ("cancelled", "merged_duplicate", ["h_dup"])
    kept = db.tasks.find_one({"id": "k_due"})
    assert (kept["status"], kept["assignee_user_id"]) == ("scheduled", None)   # its own person, untouched
    entry = next(e for e in db.horse_merge_move_items.find({"state": "ended", "collection": "tasks"}))
    assert "carried" not in entry and entry["reassignment_not_carried"] is True
    notice = db.notifications.find_one({"event_type": "horse_merge.completed"})
    assert "check who the kept task is assigned to" in notice["summary"]


def test_a_touched_occurrence_whose_kept_slot_is_done_ends_with_nothing_carried(client, isolated_app_database):
    """Finished work never comes back overdue: the kept slot was done, so the merged copy ends and nothing changes."""
    db = isolated_app_database
    _seed(db)
    _pair(db)
    due = _soon(-1)
    db.tasks.insert_many([
        _task("k_done", "h_main", due, template_id="kept", status="completed"),
        _task("d_due", "h_dup", due, template_id="dup", assignee_user_id="k21_groom",
              last_reassignment={"id": "re_4", "to": "k21_groom"})])
    assert _merged(client)["state"] == "completed"
    assert db.tasks.find_one({"id": "d_due"})["status"] == "cancelled"
    kept = db.tasks.find_one({"id": "k_done"})
    assert (kept["status"], kept.get("assignee_user_id")) == ("completed", None)
    entry = next(e for e in db.horse_merge_move_items.find({"state": "ended", "collection": "tasks"}))
    assert "carried" not in entry and entry["reassignment_not_carried"] is True


def test_a_moved_on_its_own_future_occurrence_whose_slot_the_kept_template_fills_ends(client, isolated_app_database):
    """Paired by where the series put it (occurrence_key), not where the person moved it."""
    db = isolated_app_database
    _seed(db)
    _pair(db)
    slot = _soon(3)
    from test_merge_same_work import _iso
    db.tasks.insert_many([
        _task("k_slot", "h_main", slot, template_id="kept"),
        _task("d_moved", "h_dup", slot + timedelta(hours=2), template_id="dup", occurrence_exception=True,
              occurrence_key=_iso(slot))])
    assert _merged(client)["state"] == "completed"
    assert db.tasks.find_one({"id": "d_moved"})["status"] == "cancelled"
    assert db.tasks.find_one({"id": "k_slot"})["status"] == "scheduled"


def test_slots_pair_at_the_minute(client, isolated_app_database):
    """The reviewer's minor: a template made with a seconds-precise start (create_template) makes occurrences seconds
    off the other template's; compared as exact strings they never paired, so both stayed."""
    db = isolated_app_database
    _seed(db)
    _pair(db)
    due = _soon(-1)
    db.tasks.insert_many([_task("k_due", "h_main", due, template_id="kept"),
                          _task("d_due", "h_dup", due + timedelta(seconds=37), template_id="dup")])
    assert _merged(client)["state"] == "completed"
    assert db.tasks.find_one({"id": "d_due"})["status"] == "cancelled"


# -- 7: a missing priority is "standard" -----------------------------------------------------------------------------

@pytest.mark.parametrize("dup_priority", [None, "standard"], ids=["missing", "standard"])
def test_a_missing_priority_matches_standard(client, isolated_app_database, dup_priority):
    db = isolated_app_database
    _seed(db)
    extra = {} if dup_priority is None else {"priority": dup_priority}
    db.task_templates.insert_many([_tpl("kept", "h_main", priority="standard"), _tpl("dup", "h_dup", **extra)])
    assert _merged(client)["state"] == "completed"
    assert db.task_templates.find_one({"id": "dup"})["active"] is False


# -- the materializer's insert gap -----------------------------------------------------------------------------------

def _sweep(db):
    """horse_merge_run.sweep on this test's database, as the app's loop calls it."""
    import asyncio
    import os

    async def call():
        from motor.motor_asyncio import AsyncIOMotorClient
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            from core import horse_merge_run
            return await horse_merge_run.sweep(motor[db.name])
        finally:
            motor.close()
    return asyncio.run(call())


def test_an_occurrence_the_generator_adds_after_the_run_finished_is_ended_by_the_sweep(client, isolated_app_database):
    """The materializer read the template before the merge paused it, and its insert landed after the run's last
    pass: the sweep after the finish ends it with its template, journalled, so restore can reopen it."""
    db = isolated_app_database
    _seed(db)
    _pair(db)
    run = _merged(client)
    assert run["state"] == "completed"
    later = _soon(4)
    db.tasks.insert_one(_task("i_late", "h_dup", later, template_id="dup", category="turnout",
                              title="Turn out to the big field"))
    _sweep(db)
    late = db.tasks.find_one({"id": "i_late"})
    assert (late["status"], late["cancel_reason"], late["duplicate_of"]) == ("cancelled", "merged_duplicate", "kept")
    entry = next(e for e in db.horse_merge_move_items.find({"state": "ended", "collection": "tasks"}))
    assert entry["template_id"] == "dup"
    assert db.horse_merge_runs.find_one({"id": run["id"]})["ended"] == 2   # the template and the late occurrence
    _sweep(db)   # a second sweep finds nothing more
    assert db.horse_merge_move_items.count_documents({"state": "ended"}) == 2


def test_the_sweep_leaves_a_touched_late_occurrence_for_the_move(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _pair(db)
    assert _merged(client)["state"] == "completed"
    db.tasks.insert_one(_task("i_late", "h_dup", _soon(4), template_id="dup", last_reassignment={"id": "re_3"}))
    _sweep(db)
    late = db.tasks.find_one({"id": "i_late"})
    assert (late["status"], late["linked_horse_ids"]) == ("scheduled", ["h_main"])   # moved with the horse


# -- an edit never switches an ended double back on ------------------------------------------------------------------


def _pair_in_the_routes_tenant(db):
    """The template route edits tenant "default" only (task_engine.update_template)."""
    db.task_templates.insert_many([_tpl("kept", "h_main", tenant_id="default"), _tpl("dup", "h_dup", tenant_id="default")])


def _edit(client, tid, **change):
    from test_merge_same_work import _headers
    body = {"category": "turnout_out", "title": "Turn out to the big field", "linked_horse_ids": ["h_dup"],
            "rrule": "FREQ=DAILY", "dtstart": "2026-11-02T15:00:00+00:00", **change}
    return client.patch(f"/api/task-templates/{tid}", json=body, headers=_headers())


def test_an_edit_that_would_switch_an_ended_double_back_on_is_refused(client, isolated_app_database):
    """TaskTemplateIn's active defaults to True, so any plain edit would restart the double the merge ended. Refused,
    naming the kept template; restoring the merge is the way back (the lead's review of #1531, 17 Nov 2026)."""
    db = isolated_app_database
    _seed(db)
    _pair_in_the_routes_tenant(db)
    assert _merged(client)["state"] == "completed"
    refused = _edit(client, "dup")
    assert refused.status_code == 409, refused.text
    detail = refused.json()["detail"]
    assert (detail["code"], detail["duplicate_of"]) == ("template_ended_as_duplicate", "kept")
    assert "keep it paused" in detail["message"]   # a way forward (the lead, 17 Nov 2026)
    dup = db.task_templates.find_one({"id": "dup"})
    assert (dup["active"], dup["duplicate_of"]) == (False, "kept")
    assert db.tasks.count_documents({"template_id": "dup", "status": "scheduled"}) == 0


def test_an_edit_that_keeps_an_ended_double_paused_is_allowed(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _pair_in_the_routes_tenant(db)
    assert _merged(client)["state"] == "completed"
    assert _edit(client, "dup", active=False, title="Old turnout").status_code == 200
    dup = db.task_templates.find_one({"id": "dup"})
    assert (dup["active"], dup["title"]) == (False, "Old turnout")


def test_an_ordinary_paused_template_can_still_be_switched_back_on(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.task_templates.insert_one(_tpl("paused", "h_main", active=False, tenant_id="default"))
    assert _edit(client, "paused", linked_horse_ids=["h_main"]).status_code == 200
    assert db.task_templates.find_one({"id": "paused"})["active"] is True


# -- the history and the owners' notice say what ended ---------------------------------------------------------------

def test_the_history_and_the_notice_say_duplicates_ended(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _pair(db)
    assert _merged(client)["state"] == "completed"
    event = db.horse_lifecycle_events.find_one({"horse_id": "h_main", "event_type": "horse.merge_records_moved"})
    assert event["payload"]["ended"] == 1
    from core import horse_history
    item = horse_history._lifecycle_item(event, "h_main", True, True)
    assert "1 ended as a duplicate of work this horse already had" in item["payload_snapshot"]["title"]
    notice = db.notifications.find_one({"event_type": "horse_merge.completed"})
    assert "kept once, not doubled" in notice["summary"]


def test_with_nothing_ended_the_history_and_the_notice_read_as_before(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.task_templates.insert_one(_tpl("only", "h_dup"))
    assert _merged(client)["state"] == "completed"
    event = db.horse_lifecycle_events.find_one({"horse_id": "h_main", "event_type": "horse.merge_records_moved"})
    from core import horse_history
    assert "ended" not in horse_history._lifecycle_item(event, "h_main", True, True)["payload_snapshot"]["title"]
    assert "doubled" not in db.notifications.find_one({"event_type": "horse_merge.completed"})["summary"]


# -- the merge carries the ownership stamp ---------------------------------------------------------------------------

SALE_AT = "2026-10-01T12:00:00+00:00"


def test_the_kept_horse_takes_the_merged_profiles_newer_ownership_stamp(client, isolated_app_database):
    """F5a-1 (the lead, 17 Nov 2026): rows dated before a sale must not reach the new owner through a merge. The merged
    profile was sold (stamped), the kept one never was: without the stamp, its pre-sale billing and incident updates
    would read on the kept horse as if no sale had happened. The kept horse takes the newer stamp."""
    db = isolated_app_database
    _seed(db)
    db.horses.update_one({"id": "h_dup"}, {"$set": {"ownership_transfer_last_id": "t_sale", "ownership_transfer_last_at": SALE_AT}})
    assert _merged(client)["state"] == "completed"
    kept = db.horses.find_one({"id": "h_main"})
    assert (kept["ownership_transfer_last_id"], kept["ownership_transfer_last_at"]) == ("t_sale", SALE_AT)
    merge = db.horse_merges.find_one({"target_horse_id": "h_main"})
    assert merge["ownership_stamp_carried"] == {"ownership_transfer_last_id": "t_sale", "ownership_transfer_last_at": SALE_AT}
    assert "owner_copied" not in merge   # not an owner coming across


@pytest.mark.parametrize("signed", ["before-the-note", "after-the-note"])
@pytest.mark.parametrize("duplicate_owner", ["same-owner", "linked-owner-record", "billing-only-record", "unresolved-record-on-both",
                                            "verified-contact-and-account", "historical-contact-only"])
def test_same_owner_merge_keeps_the_kept_vet_record_only_when_signed_after_the_carried_stamp(
        client, isolated_app_database, duplicate_owner, signed):
    """The kept instruction survives a same-owner merge that carries the duplicate's stamp only when it was signed after
    that stamp. Older than the stamp, it ends whatever the duplicate's notes say (the lead's ruling on #2024)."""
    from core.safeguarding import authorization_view
    db = isolated_app_database
    _seed(db)
    barn_id = db.horses.find_one({"id": "h_main"})["barn_id"]
    db.owners.insert_many([{"id": "linked-owner-record", "barn_id": barn_id, "user_id": "k21_owner"},
                           {"id": "billing-only-record", "barn_id": barn_id, "account_user_id": "k21_owner"}])
    if duplicate_owner == "unresolved-record-on-both":
        db.owners.insert_one({"id": duplicate_owner, "barn_id": barn_id})
        db.horses.update_many({"id": {"$in": ["h_dup", "h_main"]}}, {"$set": {"owner_id": duplicate_owner}})
    elif duplicate_owner in ("verified-contact-and-account", "historical-contact-only"):
        db.horses.update_one({"id": "h_dup"}, {"$set": {
            "owner_id": "linked-owner-record", "owner_user_id": "k21_owner", "owner_user_ids": ["k21_owner"]}})
    elif duplicate_owner == "linked-owner-record":
        # The kept profile names the owner's linked record. The duplicate's dated note names
        # the actual account in its before/after fields and in its captured prior people.
        db.horses.update_one({"id": "h_main"}, {"$set": {"owner_id": duplicate_owner}})
    elif duplicate_owner == "billing-only-record":
        db.horses.update_one({"id": "h_dup"}, {"$set": {"owner_id": duplicate_owner}})
    db.horses.update_one({"id": "h_main"}, {"$set": {"emergency_vet_authorization": {
        "owner_period": [None, None], "authorized": True, "max_amount": 275,
        "updated_by_user_id": "k21_owner",
        "updated_at": "2026-09-01T12:00:00Z" if signed == "before-the-note" else "2026-10-05T12:00:00Z"}}})
    owner_ref = duplicate_owner if duplicate_owner in ("billing-only-record", "unresolved-record-on-both") else "k21_owner"
    note = _duplicate_note(db, owner_ref)
    if duplicate_owner == "historical-contact-only":
        db.horse_transfers.update_one({"id": note["id"]}, {"$set": {
            "from_owner_id": "linked-owner-record", "to_owner_id": "linked-owner-record"}})
    assert _merged(client)["state"] == "completed"
    kept = db.horses.find_one({"id": "h_main"})
    assert kept["ownership_transfer_last_id"] == note["id"]
    # A billing-only record names no owner by itself, so the two profiles' owners are not shown to be the same.
    if signed == "before-the-note" or duplicate_owner == "billing-only-record":
        assert authorization_view(kept).get("state") == "lapsed"
        assert kept["emergency_vet_authorization"] is None
    else:
        assert authorization_view(kept)["max_amount"] == 275


@pytest.mark.parametrize("signed", ["before-the-other-sale", "after-the-other-sale"])
def test_a_merge_that_keeps_its_own_newer_stamp_checks_the_other_profiles_sale(client, isolated_app_database, signed):
    """The kept profile's stamp is newer, so the other profile's stays behind, but it names a different change of hands:
    the kept instruction must also have been signed after that one."""
    from core.emergency_vet_record import CHANGE, RECORD
    from core.safeguarding import authorization_view

    db = isolated_app_database
    _seed(db)
    kept_stamp = {"ownership_transfer_last_id": "kept-note", "ownership_transfer_last_at": "2026-11-20T12:00:00Z"}
    # Signed on 1 Nov (carried through the kept profile's same-owner note of 20 Nov) or on 25 Nov.
    signed_at, bound = (("2026-11-01T12:00:00Z", [None, None]) if signed == "before-the-other-sale"
                        else ("2026-11-25T12:00:00Z", ["kept-note", "2026-11-20T12:00:00Z"]))
    db.horses.update_one({"id": "h_main"}, {"$set": {
        **kept_stamp, RECORD: {"owner_period": bound, "authorized": True, "max_amount": 275,
                               "updated_by_user_id": "k21_owner", "updated_at": signed_at},
        **({CHANGE: {"transfer_id": None, "at": None, "through_transfer": {
            "transfer_id": "kept-note", "at": "2026-11-20T12:00:00Z"}}} if bound == [None, None] else {})}})
    assert authorization_view(db.horses.find_one({"id": "h_main"}))["max_amount"] == 275
    db.horses.update_one({"id": "h_dup"}, {"$set": {"ownership_transfer_last_id": "other-sale",
                                                     "ownership_transfer_last_at": "2026-11-10T12:00:00Z"}})
    assert _merged(client)["state"] == "completed"
    kept = db.horses.find_one({"id": "h_main"})
    assert (kept["ownership_transfer_last_id"], kept["ownership_transfer_last_at"]) == ("kept-note", "2026-11-20T12:00:00Z")
    if signed == "before-the-other-sale":
        assert authorization_view(kept).get("state") == "lapsed" and kept[RECORD] is None
        assert kept[CHANGE]["ended_record"] is True and not authorization_view(kept).get("owner_change_confirmed")
    else:
        assert authorization_view(kept)["max_amount"] == 275


@pytest.mark.parametrize("kept_stamp", ["unstamped", "stamped-before-it"])
@pytest.mark.parametrize("history", ["change-after-it", "change-before-it", "undated-change", "no-change",
                                     "change-after-it-on-a-profile-merged-into-the-other"])
def test_a_merge_of_two_unstamped_profiles_checks_the_other_profiles_recorded_changes(client, isolated_app_database, history,
                                                                                       kept_stamp):
    """The other profile has no stamp, so none is carried, and its recorded changes of hands stay with it, as do those of
    any profile merged into it earlier: the kept instruction stays only when it is newer than every one of them."""
    from core.emergency_vet_record import CHANGE, RECORD
    from core.safeguarding import authorization_view

    db = isolated_app_database
    _seed(db)
    db.horses.update_one({"id": "h_main"}, {"$set": {RECORD: {"authorized": True, "max_amount": 275,
                                                              "updated_by_user_id": "k21_owner",
                                                              "updated_at": "2026-09-01T12:00:00Z"}}})
    if kept_stamp == "stamped-before-it":
        db.horses.update_one({"id": "h_main"}, {"$set": {"ownership_transfer_last_id": "kept-note",
                                                         "ownership_transfer_last_at": "2026-08-15T12:00:00Z"}})
    on = "h_dup"
    if history == "change-after-it-on-a-profile-merged-into-the-other":
        # An earlier merge left this profile merged into the other one; its recorded change stayed with it.
        db.horses.insert_one({"id": "h_older", "barn_id": "barn_21k", "name": "comet (old)", "status": "active",
                              "owner_id": "k21_owner", "lifecycle_state": "merged", "merged_into_horse_id": "h_dup"})
        on = "h_older"
    when = {"change-after-it": "2026-09-15T12:00:00Z", "change-before-it": "2026-08-01T12:00:00Z",
            "undated-change": "not a date",
            "change-after-it-on-a-profile-merged-into-the-other": "2026-09-15T12:00:00Z"}.get(history)
    if when:
        db.horse_transfers.insert_one({"id": "dup-change", "horse_id": on, "status": "completed", "created_at": when,
                                       "from_owner_id": "k21_owner", "to_owner_id": "k21_owner"})
    assert _merged(client)["state"] == "completed"
    kept = db.horses.find_one({"id": "h_main"})
    assert kept.get("ownership_transfer_last_id") == ("kept-note" if kept_stamp == "stamped-before-it" else None)
    if history in ("change-before-it", "no-change"):
        assert kept[RECORD]["max_amount"] == 275 and authorization_view(kept)["max_amount"] == 275
    else:
        assert kept[RECORD] is None and kept[CHANGE]["ended_record"] is True
        assert authorization_view(kept).get("state") == "lapsed"
        assert not authorization_view(kept).get("owner_change_confirmed")


def test_startup_indexes_the_profiles_merged_into_a_horse(client, isolated_app_database):
    """The emergency vet record's recorded-change walk reads, for a horse, every profile merged into it, by
    merged_into_horse_id. The test client has run the app's startup against this database: one index on that key,
    found by its keys, not unique (most horses carry no such field)."""
    made = {name: spec for name, spec in isolated_app_database.horses.index_information().items()
            if spec.get("key") == [("merged_into_horse_id", 1)]}
    assert len(made) == 1, sorted(isolated_app_database.horses.index_information())
    assert not next(iter(made.values())).get("unique")


def _duplicate_note(db, owner):
    note = {"id": "duplicate-note", "horse_id": "h_dup", "status": "completed", "created_at": SALE_AT,
            "from_owner_id": owner, "to_owner_id": owner, "from_owner_people": [owner]}
    db.horse_transfers.insert_one(dict(note))
    db.horses.update_one({"id": "h_dup"}, {"$set": {"ownership_transfer_last_id": note["id"],
                                                      "ownership_transfer_last_at": SALE_AT}})
    return note


@pytest.mark.parametrize("history", ["sale-and-return", "missing", "no-stamp", "note-before-instruction"])
def test_kept_instruction_follows_the_duplicates_recorded_history(client, isolated_app_database, history):
    from core.emergency_vet_record import RECORD, CHANGE
    from core.safeguarding import authorization_view

    db = isolated_app_database
    _seed(db)
    old = {"authorized": True, "max_amount": 275, "updated_at": "2026-09-01T12:00:00Z"}
    if history == "note-before-instruction":
        old["updated_at"] = "2026-10-05T12:00:00Z"
    db.horses.update_one({"id": "h_main"}, {"$set": {RECORD: old}})
    if history != "no-stamp":
        note = _duplicate_note(db, "k21_owner")
        if history == "missing":
            db.horse_transfers.delete_one({"id": note["id"]})
        elif history == "sale-and-return":
            db.horse_transfers.insert_many([
                {**note, "id": "sold-away", "created_at": "2026-09-15T12:00:00Z", "to_owner_id": "buyer"},
                {**note, "id": "returned", "created_at": "2026-09-25T12:00:00Z",
                 "from_owner_id": "buyer", "from_owner_people": ["buyer"]}])
    assert _merged(client)["state"] == "completed"
    kept = db.horses.find_one({"id": "h_main"})
    if history == "no-stamp":
        assert kept[RECORD] == old
        assert CHANGE not in kept
    elif history == "note-before-instruction":
        assert kept[RECORD] == old and authorization_view(kept)["set"]
    else:
        assert authorization_view(kept).get("state") == "lapsed"
        assert kept[RECORD] is None and kept[CHANGE]["ended_record"] is True
        assert not authorization_view(kept).get("owner_change_confirmed")
        assert not authorization_view(kept).get("owner_changed_at")


@pytest.mark.parametrize(("signed_at", "verified_owner", "keep"), [
    ("2026-10-05T12:00:00Z", True, True),
    ("2026-09-25T12:00:00Z", True, False),
    (SALE_AT, True, False),
    ("2026-10-05T12:00:00Z", False, False),
], ids=["sale-before-signature", "sale-after-signature", "same-instant", "unverified-owner"])
def test_merge_carries_an_accepted_sale_without_discarding_the_buyers_later_instruction(
        client, isolated_app_database, signed_at, verified_owner, keep):
    from core.emergency_vet_record import CHANGE, RECORD
    from test_merge_same_work import BARN

    db = isolated_app_database
    _seed(db)
    owner = _headers("k21_owner", "horse_owner")
    path = "/api/horses/h_main/emergency-authorization"
    saved = client.put(path, headers=owner, json={"authorized": True, "max_amount": 275})
    assert saved.status_code == 200, saved.text
    db.horses.update_one({"id": "h_main"}, {"$set": {f"{RECORD}.updated_at": signed_at}})
    owner_ref = "k21_owner"
    if not verified_owner:
        # Billing contact alone cannot prove that the sole owners of the two profiles are the same.
        owner_ref = "buyer-contact"
        db.owners.insert_one({"id": owner_ref, "barn_id": BARN, "account_user_id": "k21_owner"})
    sale = {"id": "duplicate-sale", "horse_id": "h_dup", "status": "accepted", "accepted_at": SALE_AT,
            "from_owner_user_id": "seller", "from_owner_people": ["seller"], "to_owner_user_id": "k21_owner"}
    db.horse_transfer_requests.insert_one(dict(sale))
    db.horses.update_one({"id": "h_dup"}, {"$set": {
        "owner_id": owner_ref, "ownership_transfer_last_id": sale["id"], "ownership_transfer_last_at": SALE_AT}})
    assert _merged(client)["state"] == "completed"
    kept = db.horses.find_one({"id": "h_main"})
    assert (kept["ownership_transfer_last_id"], kept["ownership_transfer_last_at"]) == (sale["id"], SALE_AT)
    card = client.get(path, headers=owner)
    assert card.status_code == 200, card.text
    assert card.json()["set"] is keep
    if keep:
        assert card.json()["max_amount"] == 275
        assert kept[RECORD]["updated_at"] == signed_at
        assert kept[CHANGE]["through_transfer"] == {"transfer_id": sale["id"], "at": SALE_AT}
    else:
        assert kept[RECORD] is None and kept[CHANGE]["ended_record"] is True


def test_a_billing_only_merge_then_a_same_owner_note_stays_lapsed_for_all_readers(client, isolated_app_database):
    from core.emergency_vet_record import RECORD, CHANGE
    from test_merge_same_work import BARN

    db = isolated_app_database
    _seed(db)
    db.owners.insert_one({"id": "payer-contact", "barn_id": BARN, "account_user_id": "k21_owner"})
    db.horses.update_one({"id": "h_dup"}, {"$set": {"owner_id": "payer-contact"}})
    db.horses.update_one({"id": "h_main"}, {"$set": {RECORD: {
        "authorized": True, "notes": "Private seller instruction", "updated_at": "2026-09-01T12:00:00Z"}}})
    _duplicate_note(db, "payer-contact")
    provider_id = "k21_provider"
    db.users.insert_one({"id": provider_id, "email": "provider@example.test", "role": "service_provider",
                         "barn_id": BARN, "account_status": "active", "role_status": "active"})
    db.horse_provider_assignments.insert_one({"id": "vet-merge-grant", "horse_id": "h_main", "barn_id": BARN,
                                             "provider_user_id": provider_id, "status": "active", "category": "farrier"})
    assert _merged(client)["state"] == "completed"
    kept = db.horses.find_one({"id": "h_main"})
    assert kept.get(CHANGE, {}).get("ended_record") is True, "the merge must persist the lapse"
    assert kept[RECORD] is None
    note = client.post("/api/horses/h_main/transfer", headers=_headers(),
                       json={"transfer_status": "completed", "to_owner_id": "k21_owner", "reason": "Same owner"})
    assert note.status_code == 200, note.text
    card = client.get("/api/horses/h_main/emergency-authorization", headers=_headers("k21_owner", "horse_owner"))
    assert card.status_code == 200, card.text
    assert card.json()["state"] == "lapsed" and not card.json()["set"]
    assert not card.json().get("owner_change_confirmed") and not card.json().get("owner_changed_at")
    for headers in (_headers(), _headers(provider_id, "service_provider")):
        detail = client.get("/api/horses/h_main", headers=headers)
        listing = client.get("/api/horses", headers=headers)
        assert detail.status_code == listing.status_code == 200
        listed = next(row for row in listing.json() if row["id"] == "h_main")
        for row in (detail.json(), listed):
            assert not row.get(RECORD) and CHANGE not in row
    editor = client.get("/api/editor-sources/care_editor_emergency", params={"subject_id": "h_main", "review": True},
                        headers=_headers("k21_owner", "horse_owner"))
    assert editor.status_code == 200, editor.text
    assert all(item["label"] != "Emergency veterinary authorization" for item in editor.json()["review"])
    fresh = client.put("/api/horses/h_main/emergency-authorization", headers=_headers("k21_owner", "horse_owner"),
                       json={"authorized": True, "max_amount": 190, "notes": "Current owner's fresh instruction"})
    assert fresh.status_code == 200, fresh.text
    assert fresh.json()["set"] is True and fresh.json()["max_amount"] == 190
    assert not fresh.json().get("owner_changed_at")


@pytest.mark.parametrize("had_record", [True, False], ids=["legacy-grant", "never-set"])
def test_unstamped_owner_copy_expires_only_an_existing_instruction(client, isolated_app_database, had_record):
    from core.emergency_vet_record import CHANGE, RECORD
    from core.safeguarding import authorization_view

    db = isolated_app_database
    _seed(db)
    db.horses.update_one({"id": "h_main"}, {"$unset": {"owner_id": ""}})
    if had_record:
        db.horses.update_one({"id": "h_main"}, {"$set": {RECORD: {"authorized": True, "max_amount": 333}}})
    assert _merged(client)["state"] == "completed"
    kept = db.horses.find_one({"id": "h_main"})
    assert kept["owner_id"] == "k21_owner" and not kept.get("ownership_transfer_last_id")
    view = authorization_view(kept)
    assert not view["set"] and not kept.get(RECORD)
    if had_record:
        assert view["state"] == "lapsed" and kept[CHANGE]["ended_record"] is True
        assert not view.get("owner_changed_at") and not view.get("owner_change_confirmed")
        current = client.put("/api/horses/h_main/emergency-authorization", headers=_headers("k21_owner", "horse_owner"),
                             json={"authorized": True, "max_amount": 125})
        assert current.status_code == 200 and current.json()["max_amount"] == 125
    else:
        assert view.get("state") != "lapsed" and CHANGE not in kept


def test_the_kept_horses_own_newer_stamp_stands(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.horses.update_one({"id": "h_dup"}, {"$set": {"ownership_transfer_last_id": "t_old", "ownership_transfer_last_at": SALE_AT}})
    db.horses.update_one({"id": "h_main"}, {"$set": {"ownership_transfer_last_id": "t_new",
                                                     "ownership_transfer_last_at": "2026-11-01T12:00:00+00:00"}})
    assert _merged(client)["state"] == "completed"
    assert db.horses.find_one({"id": "h_main"})["ownership_transfer_last_id"] == "t_new"
    assert "ownership_stamp_carried" not in db.horse_merges.find_one({"target_horse_id": "h_main"})


def test_with_no_stamp_on_either_nothing_is_written(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    assert _merged(client)["state"] == "completed"
    assert "ownership_transfer_last_id" not in db.horses.find_one({"id": "h_main"})


def test_a_due_occurrence_whose_kept_slot_was_cancelled_moves(client, isolated_app_database):
    """The kept template's occurrence at that slot was cancelled: the kept horse no longer has that work, so the merged
    copy is not a double. It moves as open work (the hlc-mutate-mfu F5 survivor)."""
    db = isolated_app_database
    _seed(db)
    _pair(db)
    due = _soon(-1)
    db.tasks.insert_many([
        _task("k_cancelled", "h_main", due, template_id="kept", status="cancelled"),
        _task("d_due", "h_dup", due, template_id="dup")])
    assert _merged(client)["state"] == "completed"
    moved = db.tasks.find_one({"id": "d_due"})
    assert (moved["status"], moved["linked_horse_ids"]) == ("scheduled", ["h_main"])


def test_a_dated_stamp_with_no_transfer_id_carries_both_fields():
    """Delta review: the two stamp fields move together, so the kept horse never pairs a new date with an old id."""
    from core.horse_owner_needed import stamp_to_carry
    kept = {"ownership_transfer_last_id": "t_old", "ownership_transfer_last_at": "2026-09-01T00:00:00+00:00"}
    merged = {"ownership_transfer_last_at": SALE_AT}
    assert stamp_to_carry(kept, merged) == {"ownership_transfer_last_id": None, "ownership_transfer_last_at": SALE_AT}


# -- CodeRabbit on #1567 ---------------------------------------------------------------------------------------------

def test_the_sweep_moves_a_late_occurrence_someone_already_started(client, isolated_app_database):
    """Started before the sweep came round: open work, never ended, and it must not stay on the merged profile."""
    db = isolated_app_database
    _seed(db)
    _pair(db)
    assert _merged(client)["state"] == "completed"
    db.tasks.insert_one(_task("i_started", "h_dup", _soon(1), template_id="dup", status="in_progress"))
    _sweep(db)
    started = db.tasks.find_one({"id": "i_started"})
    assert (started["status"], started["linked_horse_ids"]) == ("in_progress", ["h_main"])


def test_the_sweep_takes_the_counts_again_even_with_nothing_left_to_settle(client, isolated_app_database):
    """A late row settled, then the count write failed: the next sweep has no rows, and still puts the counts right."""
    db = isolated_app_database
    _seed(db)
    _pair(db)
    run = _merged(client)
    db.tasks.insert_one(_task("i_late", "h_dup", _soon(4), template_id="dup"))
    _sweep(db)
    db.horse_merge_runs.update_one({"id": run["id"]}, {"$set": {"ended": 0}})   # as if the count write had failed
    _sweep(db)
    assert db.horse_merge_runs.find_one({"id": run["id"]})["ended"] == 2


def test_a_late_occurrence_left_for_a_person_marks_the_run_as_having_items_left(client, isolated_app_database):
    """The kept template was paused before the sweep: the late occurrence is left, and the run says so, as _finish does."""
    db = isolated_app_database
    _seed(db)
    _pair(db)
    run = _merged(client)
    assert run["state"] == "completed"
    db.task_templates.update_one({"id": "kept"}, {"$set": {"active": False}})
    db.tasks.insert_one(_task("i_late", "h_dup", _soon(4), template_id="dup"))
    _sweep(db)
    after = db.horse_merge_runs.find_one({"id": run["id"]})
    assert (after["state"], after["left"]) == ("completed_with_items_left", 1)


def test_an_edit_racing_the_merge_never_switches_the_double_back_on(client, isolated_app_database, monkeypatch):
    """The edit read the template before the merge paused it: the write itself holds the condition, so the merge's
    pause stands and the edit is refused the same way."""
    db = isolated_app_database
    _seed(db)
    _pair_in_the_routes_tenant(db)
    from core import care_rehab_limits
    real, raced = care_rehab_limits.check_authored_limits, []

    def merge_lands(*args, **kwargs):   # between the edit's read and its write
        if not raced:
            raced.append(True)
            db.task_templates.update_one({"id": "dup"}, {"$set": {"active": False, "duplicate_of": "kept"}})
        return real(*args, **kwargs)

    monkeypatch.setattr(care_rehab_limits, "check_authored_limits", merge_lands)
    refused = _edit(client, "dup")
    assert raced and refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "template_ended_as_duplicate"
    assert db.task_templates.find_one({"id": "dup"})["active"] is False


def test_a_kept_occurrence_cancelled_during_the_pairing_leaves_the_merged_one_live(client, isolated_app_database, monkeypatch):
    """CodeRabbit on #1567: the pairing reads the kept occurrence, then a cancellation of it commits before the merge's
    transaction does. The transaction writes the kept occurrence as read, so the cancel conflicts (or it no longer
    matches), and the merged occurrence moves as open work instead of both ending cancelled."""
    db = isolated_app_database
    _seed(db)
    _pair(db)
    due = _soon(-1)
    db.tasks.insert_many([_task("k_due", "h_main", due, template_id="kept"), _task("d_due", "h_dup", due, template_id="dup")])
    from motor.motor_asyncio import AsyncIOMotorCollection
    real, cancelled = AsyncIOMotorCollection.find_one, []

    async def cancel_after_the_read(self, query=None, *args, **kwargs):
        found = await real(self, query, *args, **kwargs)
        if (self.name == "tasks" and isinstance(query, dict) and query.get("template_id") == "kept" and found
                and not cancelled):
            cancelled.append(True)
            db.tasks.update_one({"id": "k_due"}, {"$set": {"status": "cancelled"}})   # a person cancels it, now
        return found

    monkeypatch.setattr(AsyncIOMotorCollection, "find_one", cancel_after_the_read)
    assert _merged(client)["state"] in ("completed", "completed_with_items_left")
    assert cancelled
    merged_copy = db.tasks.find_one({"id": "d_due"})
    assert merged_copy["status"] == "scheduled"   # never both cancelled


def test_the_sweep_looks_at_every_run_finished_in_the_window(client, isolated_app_database, monkeypatch):
    """CodeRabbit on #1567: not only the first batch. Runs that need nothing still count, so a burst of finished runs
    must not hide a later one that has a late occurrence."""
    db = isolated_app_database
    _seed(db)
    _pair(db)
    run = _merged(client)
    finished = db.horse_merge_runs.find_one({"id": run["id"]})
    filler = [{**{k: v for k, v in finished.items() if k != "_id"}, "id": f"filler_{n}", "merge_id": f"m_filler_{n}",
               "finished_at": "2000-01-01T00:00:00+00:00"} for n in range(60)]
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    for n, row in enumerate(filler):   # inside the window, all earlier than the real run: read first, oldest first
        row["finished_at"] = (now - timedelta(hours=2) + timedelta(seconds=n)).isoformat()
    db.horse_merge_runs.delete_one({"id": run["id"]})
    db.horse_merge_runs.insert_many(filler)   # sixty runs needing nothing
    db.horse_merge_runs.insert_one({**{k: v for k, v in finished.items() if k != "_id"}, "finished_at": now.isoformat()})
    db.tasks.insert_one(_task("i_late", "h_dup", _soon(4), template_id="dup"))
    _sweep(db)
    assert db.tasks.find_one({"id": "i_late"})["status"] == "cancelled"



# -- the lead's review of #1567, round 1 -----------------------------------------------------------------------------

def test_the_preview_says_a_touched_occurrence_on_a_kept_slot_ends(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _pair(db)
    slot = _soon(3)
    db.tasks.insert_many([_task("k_slot", "h_main", slot, template_id="kept"),
                          _task("d_slot", "h_dup", slot, template_id="dup", last_reassignment={"id": "re_5"})])
    items = _preview(client)["same_work"]["check"]
    assert [i.get("why") for i in items] == ["touched_slot_kept"]
    assert items[0]["person_not_carried"] is True   # a reassignment on the merged profile: check the kept task's person


def test_an_undated_merged_stamp_is_carried_fail_closed():
    """Blocking 1: a merged profile naming a change with no readable date is fenced from every row today; carrying
    nothing would let its moved rows read under the kept horse's dated stamp."""
    from core.horse_owner_needed import stamp_to_carry
    kept = {"ownership_transfer_last_id": "t_k", "ownership_transfer_last_at": "2026-11-01T00:00:00+00:00"}
    assert stamp_to_carry(kept, {"ownership_transfer_last_id": "t_d"}) == {
        "ownership_transfer_last_id": "t_d", "ownership_transfer_last_at": None}
    assert stamp_to_carry(kept, {"ownership_transfer_last_id": "t_d", "ownership_transfer_last_at": "not a date"}) == {
        "ownership_transfer_last_id": "t_d", "ownership_transfer_last_at": "not a date"}


def _cut(db, readers, horse_id):
    import asyncio
    import os

    async def call():
        from motor.motor_asyncio import AsyncIOMotorClient
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            from core import ownership_period
            return await ownership_period.cut_for(motor[db.name], readers, horse_id)
        finally:
            motor.close()
    return asyncio.run(call())


KEPT_AT, MERGED_AT = "2026-11-01T12:00:00+00:00", "2026-10-01T12:00:00+00:00"


def _stamped_pair(db, kept_at, merged_at):
    """Both profiles stamped with different changes. The kept horse's own change is a buyout its owner continued
    through (named on its before-list)."""
    db.horses.update_one({"id": "h_main"}, {"$set": {"ownership_transfer_last_id": "t_k", "ownership_transfer_last_at": kept_at}})
    db.horses.update_one({"id": "h_dup"}, {"$set": {"ownership_transfer_last_id": "t_d", "ownership_transfer_last_at": merged_at}})
    db.horse_transfer_requests.insert_many([
        {"id": "t_k", "horse_id": "h_main", "status": "accepted", "accepted_at": kept_at,
         "from_owner_people": ["k21_owner", "k21_co"]},
        {"id": "t_d", "horse_id": "h_dup", "status": "accepted", "accepted_at": merged_at, "from_owner_people": ["k21_prev"]}])


def test_with_both_stamped_the_kept_horse_grants_no_continuing_exemption_kept_newer(client, isolated_app_database):
    """Blocking 2: the kept stamp stands, and its owner continued through it, so today they read every fenced row,
    including the merged profile's previous owner's billing moved across. With both stamped, the fence is the stamp."""
    db = isolated_app_database
    _seed(db)
    _stamped_pair(db, KEPT_AT, MERGED_AT)
    assert _cut(db, ["k21_owner"], "h_main") is None   # before the merge: they owned it throughout
    assert _merged(client)["state"] == "completed"
    kept = db.horses.find_one({"id": "h_main"})
    assert kept["ownership_transfer_last_id"] == "t_k" and kept["ownership_fence_from_merge"] is True
    assert _cut(db, ["k21_owner"], "h_main") == KEPT_AT


def test_with_both_stamped_the_kept_horse_grants_no_continuing_exemption_merged_newer(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _stamped_pair(db, MERGED_AT, KEPT_AT)   # now the merged profile's change is the newer one, and it is carried
    assert _merged(client)["state"] == "completed"
    kept = db.horses.find_one({"id": "h_main"})
    assert kept["ownership_transfer_last_id"] == "t_d" and kept["ownership_fence_from_merge"] is True
    assert _cut(db, ["k21_owner"], "h_main") == KEPT_AT   # the carried stamp's date (the merged profile's change)


def test_one_stamped_profile_sets_no_marker(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.horses.update_one({"id": "h_dup"}, {"$set": {"ownership_transfer_last_id": "t_d", "ownership_transfer_last_at": MERGED_AT}})
    assert _merged(client)["state"] == "completed"
    assert "ownership_fence_from_merge" not in db.horses.find_one({"id": "h_main"})


def test_the_feed_switch_never_switches_an_ended_double_back_on(client, isolated_app_database):
    """Blocking 3: the meal switch set active True on the existing template and materialized it, with no check, so the
    horse was fed twice. The merged profile is refused (horse_merged); set_horse_meal itself refuses an ended double."""
    db = isolated_app_database
    _seed(db)
    from test_merge_same_work import _feed, _headers
    db.task_templates.insert_many([_feed("kept", "h_main", "Comet"), _feed("dup", "h_dup", "comet")])
    db.task_templates.update_many({}, {"$set": {"tenant_id": "default"}})
    db.feed_templates.insert_many([{"id": "ft_dup", "barn_id": "barn_21k", "meal": "am", "name": "AM"},
                                   {"id": "ft_kept", "barn_id": "barn_21k", "meal": "am", "name": "AM"}])
    assert _merged(client)["state"] == "completed"
    dup = db.task_templates.find_one({"id": "dup"})
    assert (dup["active"], dup["duplicate_of"]) == (False, "kept")
    refused = client.put("/api/horses/h_dup/feed/ft_dup", json={"on": True}, headers=_headers())
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "horse_merged", refused.text
    assert db.task_templates.find_one({"id": "dup"})["active"] is False

    import asyncio
    import os

    async def call():
        from motor.motor_asyncio import AsyncIOMotorClient
        from core import feed_schedule
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            horse = await motor[db.name].horses.find_one({"id": "h_dup"}, {"_id": 0})
            meal = await motor[db.name].feed_templates.find_one({"id": "ft_dup"}, {"_id": 0})
            return await feed_schedule.set_horse_meal(motor[db.name], None, user={"id": "k21_admin"}, barn_id="barn_21k",
                                                      horse=horse, feed_template=meal, on=True)
        finally:
            motor.close()
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as caught:
        asyncio.run(call())
    assert caught.value.status_code == 409 and caught.value.detail["code"] == "template_ended_as_duplicate"
    assert db.task_templates.find_one({"id": "dup"})["active"] is False


def test_the_merge_fence_marker_follows_a_chained_merge():
    """Delta review of round 1: merge A into B (both stamped, B marked), then B into an unstamped C. C takes B's stamp,
    and must take the marker too, or an owner continuing through B's change reads A's earlier owner's rows again."""
    from core.horse_owner_needed import merge_fence_marker
    marked_b = {"ownership_transfer_last_id": "t_b", "ownership_transfer_last_at": KEPT_AT, "ownership_fence_from_merge": True}
    assert merge_fence_marker({}, marked_b) == {"ownership_fence_from_merge": True}
    assert merge_fence_marker({"ownership_transfer_last_id": "t_b", "ownership_transfer_last_at": KEPT_AT},
                              {"ownership_transfer_last_id": "t_b", "ownership_transfer_last_at": KEPT_AT}) == {}



# -- the lead's review of #1567, round 2 -----------------------------------------------------------------------------

def test_a_retry_of_a_refused_dose_moves_rather_than_ending_against_the_refused_slot(client, isolated_app_database):
    """Blocking (round 2): the kept horse's 07:00 dose was refused (skipped); on the merged profile someone moved the
    same dose to 19:00 to retry. A refused slot was never given, so it doesn't fill the slot: the retry moves, and the
    dose can still be given that day."""
    db = isolated_app_database
    _seed(db)
    _pair(db)
    slot = _soon(-1)
    from test_merge_same_work import _iso
    db.tasks.insert_many([
        _task("k_refused", "h_main", slot, template_id="kept", status="skipped"),
        _task("d_retry", "h_dup", slot + timedelta(hours=12), template_id="dup", occurrence_exception=True,
              occurrence_key=_iso(slot))])
    assert _merged(client)["state"] == "completed"
    retry = db.tasks.find_one({"id": "d_retry"})
    assert (retry["status"], retry["linked_horse_ids"]) == ("scheduled", ["h_main"])


def test_an_untouched_due_copy_beside_a_refused_kept_slot_moves(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _pair(db)
    due = _soon(-1)
    db.tasks.insert_many([_task("k_refused", "h_main", due, template_id="kept", status="skipped"),
                          _task("d_due", "h_dup", due, template_id="dup")])
    assert _merged(client)["state"] == "completed"
    moved = db.tasks.find_one({"id": "d_due"})
    assert (moved["status"], moved["linked_horse_ids"]) == ("scheduled", ["h_main"])


def test_a_kept_occurrence_moved_from_its_slot_is_paired_by_its_series_place(client, isolated_app_database):
    """CodeRabbit on #1567 (round 2): the kept occurrence was moved 10:00 -> 08:00 (key 10:00). A merged copy at the
    08:00 slot is a different slot, so it moves; the kept one stands for 10:00."""
    db = isolated_app_database
    _seed(db)
    _pair(db)
    ten = _soon(-1, hour=10)
    eight = ten - timedelta(hours=2)
    from test_merge_same_work import _iso
    db.tasks.insert_many([
        _task("k_moved", "h_main", eight, template_id="kept", occurrence_exception=True, occurrence_key=_iso(ten)),
        _task("d_eight", "h_dup", eight, template_id="dup")])
    assert _merged(client)["state"] == "completed"
    moved = db.tasks.find_one({"id": "d_eight"})
    assert (moved["status"], moved["linked_horse_ids"]) == ("scheduled", ["h_main"])
