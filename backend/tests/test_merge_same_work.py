"""21k: after a merge the work stays live and nothing is doubled (founder 15 Nov 2026, "21k move, no doubles").

The lead's rulings (15 Nov 2026), behind HLC_FEATURES=merge_moves_records:
- An exact double ends on the merged profile's side: a task is cancelled with cancel_reason "merged_duplicate" and
  duplicate_of, a template paused (active False, duplicate_of) with its open future instances cancelled the same way.
- Anything less than exact moves as today and is listed for a person ("check"): a different amount, time, assignee or
  note, a care-bound template, a pair across barns, a task shared with another horse, one already started.
- Feed ignores the title (it names the horse) and compares the meal, the ration (supplements as a set), recurrence and
  time. Other work compares category, title (trimmed, case-folded), rrule, time, window and payload.
- The journal holds ids and changed fields, never text; titles reach the preview only where the merging person reads
  both rows.
"""
from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, timedelta, timezone

import pytest

from core import hlc_features, horse_merge_run as run_module
from core.auth import create_token

BARN = "barn_21k"
# Not the materializer's tenant: the app's loop (core/lifespan._materialize_loop, 60 s after boot, then every 15 min)
# sweeps tenant "default" only, so it never adds instances under a test's exact counts (the lead's review, 17 Nov 2026).
TENANT = "k21_tenant"
TEXT = "k21-private-instructions"


def _headers(uid="k21_admin", role="admin"):
    return {"Authorization": f"Bearer {create_token(uid, role, BARN)}"}


@pytest.fixture(autouse=True)
def switched_on(monkeypatch):
    monkeypatch.setenv(hlc_features.ENV_VAR, "merge_moves_records")


def _seed(db):
    db.barns.insert_many([{"id": BARN, "name": "21k", "status": "active", "timezone": "America/Denver"},
                          {"id": "barn_before", "name": "Before", "status": "active", "timezone": "America/Denver"}])
    db.users.insert_many([{"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                           "email_verified": True, "account_status": "active", "role_status": "active", "minor_status": "adult"}
                          for uid, role in (("k21_admin", "admin"), ("k21_owner", "horse_owner"))])
    db.horses.insert_many([{"id": "h_main", "barn_id": BARN, "name": "Comet", "status": "active", "owner_id": "k21_owner"},
                           {"id": "h_dup", "barn_id": BARN, "name": "comet", "status": "active", "owner_id": "k21_owner"},
                           {"id": "h_other", "barn_id": BARN, "name": "Dasher", "status": "active"}])


def _iso(dt):
    return dt.astimezone(timezone.utc).isoformat()


def _soon(days=2, hour=15):
    """A slot some days ahead, at a fixed UTC hour, so a pair's two rows name the same instant."""
    day = datetime.now(timezone.utc) + timedelta(days=days)
    return day.replace(hour=hour, minute=0, second=0, microsecond=0)


def _tpl(tid, horse, **extra):
    row = {"id": tid, "tenant_id": TENANT, "barn_id": BARN, "category": "turnout", "title": "Turn out to the big field",
           "description": None, "linked_horse_ids": [horse], "rrule": "FREQ=DAILY", "dtstart": "2026-11-02T15:00:00+00:00",
           "window_minutes_before": 30, "window_minutes_after": 120, "default_assignee_user_id": None,
           "default_assignee_role": None, "payload_defaults": {"notes": TEXT}, "active": True}
    return {**row, **extra}


def _feed(tid, horse, name, **ration):
    """As core/feed_schedule.task_template_doc makes it: the description is the ration's own text."""
    from core.feed_schedule import ration_text
    payload = {"meal": "am", "hay_type": "timothy", "hay_lbs": 6, "grain_type": "senior", "grain_lbs": 2,
               "supplements": "biotin, salt", "instructions": TEXT, **ration}
    return _tpl(tid, horse, category="feed", title=f"AM feed · {name}", feed_horse_id=horse, feed_template_id=f"ft_{tid}",
                description=ration_text(payload) or None, payload_defaults=payload)


def _task(tid, horse, at, **extra):
    row = {"id": tid, "tenant_id": TENANT, "barn_id": BARN, "category": "health", "title": "Check the left fore",
           "linked_horse_ids": [horse], "scheduled_at": _iso(at), "window_start": _iso(at - timedelta(minutes=30)),
           "window_end": _iso(at + timedelta(minutes=120)), "assignee_user_id": None, "assignee_role": None,
           "status": "scheduled", "payload": {"notes": TEXT}, "notes": None}
    return {**row, **extra}


def _preview(client):
    response = client.get("/api/horses/h_main/merge-preview?source_horse_id=h_dup", headers=_headers())
    assert response.status_code == 200, response.text
    return response.json()


def _merge(client, version=None):
    version = version or _preview(client)["version"]
    return client.post("/api/horses/h_main/merge", json={"source_horse_id": "h_dup", "reason": "Entered twice",
                                                          "preview_version": version}, headers=_headers())


def _finish(client, run_id):
    for _ in range(20):
        run = client.post(f"/api/horses/h_main/merge-runs/{run_id}/continue", headers=_headers()).json()
        if run["state"] != "running":
            return run
    raise AssertionError("the run never finished")


def _merged(client):
    response = _merge(client)
    assert response.status_code == 200, response.text
    return _finish(client, response.json()["run"]["id"])


def _restore(db, merge_id):
    """horse_merge_run.restore_ended on this test's database, as the merge's own code calls it."""
    async def call():
        from motor.motor_asyncio import AsyncIOMotorClient
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await run_module.restore_ended(motor[db.name], merge_id)
        finally:
            motor.close()
    return asyncio.run(call())


def _ended(db):
    return {(row["collection"], row["row_id"]): row for row in db.horse_merge_move_items.find({"state": "ended"})}


# -- recurring work -------------------------------------------------------------------------------------------------

def test_an_exact_recurring_double_is_paused_and_its_open_future_instances_end(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.task_templates.insert_many([_tpl("kept", "h_main"), _tpl("dup", "h_dup", title="  turn OUT to the big field ")])
    later, earlier = _soon(2), _soon(-2)
    db.tasks.insert_many([
        _task("i_future", "h_dup", later, template_id="dup", category="turnout", title="Turn out to the big field"),
        _task("i_started", "h_dup", later + timedelta(days=1), template_id="dup", status="in_progress"),
        _task("i_done", "h_dup", earlier, template_id="dup", status="completed"),
        _task("i_overdue", "h_dup", earlier + timedelta(hours=1), template_id="dup")])
    run = _merged(client)
    assert run["state"] == "completed"
    dup, kept = db.task_templates.find_one({"id": "dup"}), db.task_templates.find_one({"id": "kept"})
    assert (dup["active"], dup["duplicate_of"], dup["linked_horse_ids"]) == (False, "kept", ["h_dup"])   # ends where it was
    assert kept["active"] is True and "duplicate_of" not in kept
    future = db.tasks.find_one({"id": "i_future"})
    assert (future["status"], future["cancel_reason"], future["duplicate_of"]) == ("cancelled", "merged_duplicate", "kept")
    # Never a started or finished one; one already past is open work, and moves as today.
    assert db.tasks.find_one({"id": "i_started"})["status"] == "in_progress"
    assert db.tasks.find_one({"id": "i_started"})["linked_horse_ids"] == ["h_main"]
    assert db.tasks.find_one({"id": "i_done"})["status"] == "completed"
    assert db.tasks.find_one({"id": "i_overdue"})["linked_horse_ids"] == ["h_main"]
    entry = _ended(db)[("task_templates", dup["_id"])]
    assert [c["path"] for c in entry["changes"]] == ["active", "duplicate_of"]
    assert entry["cancelled"] == [{"id": "i_future", "before": "scheduled"}]


def test_titles_with_other_words_both_move(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.task_templates.insert_many([_tpl("kept", "h_main"), _tpl("dup", "h_dup", title="Turn out to the small field")])
    _merged(client)
    assert db.task_templates.find_one({"id": "dup"})["linked_horse_ids"] == ["h_main"]
    assert db.task_templates.find_one({"id": "dup"})["active"] is True
    assert _ended(db) == {}


@pytest.mark.parametrize("difference", [
    {"rrule": "FREQ=WEEKLY"}, {"dtstart": "2026-11-02T16:00:00+00:00"}, {"window_minutes_after": 60},
    {"payload_defaults": {"notes": "something else"}}, {"default_assignee_user_id": "groom_1"}, {"description": "Bring in at 4"},
    {"window_minutes_before": 10}, {"default_assignee_role": "groom"}, {"priority": "critical"},
    {"linked_location_id": "loc_far_paddock"}],
    ids=["rrule", "time", "window", "payload", "assignee", "notes", "window_before", "assignee_role", "priority",
         "location"])
def test_a_recurring_near_double_moves_and_is_listed_to_check(client, isolated_app_database, difference):
    db = isolated_app_database
    _seed(db)
    db.task_templates.insert_many([_tpl("kept", "h_main"), _tpl("dup", "h_dup", **difference)])
    shown = _preview(client)["same_work"]
    assert shown["will_end"] == [] and [p["why"] for p in shown["check"]] == ["differs"]
    _merged(client)
    assert db.task_templates.find_one({"id": "dup"})["linked_horse_ids"] == ["h_main"]
    assert db.task_templates.find_one({"id": "dup"})["active"] is True


def test_the_time_is_the_barns_clock_across_a_daylight_change(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)   # 08:00 in Denver, once in summer time (14:00Z) and once in winter time (15:00Z)
    db.task_templates.insert_many([_tpl("kept", "h_main", dtstart="2026-10-05T14:00:00+00:00"),
                                   _tpl("dup", "h_dup", dtstart="2026-11-05T15:00:00+00:00")])
    _merged(client)
    assert db.task_templates.find_one({"id": "dup"})["duplicate_of"] == "kept"


@pytest.mark.parametrize("case", ["care_bound", "other_barn", "shared_with_another_horse", "kept_one_paused"])
def test_a_double_that_must_not_end_by_rule_moves_and_is_listed(client, isolated_app_database, case):
    db = isolated_app_database
    _seed(db)
    kept, dup = _tpl("kept", "h_main"), _tpl("dup", "h_dup")
    if case == "care_bound":
        dup["care_instruction_binding_id"] = "bind_1"
    elif case == "other_barn":
        kept["barn_id"] = "barn_before"
    elif case == "shared_with_another_horse":
        dup["linked_horse_ids"] = ["h_dup", "h_other"]
    else:
        kept["active"] = False
    db.task_templates.insert_many([kept, dup])
    shown = _preview(client)["same_work"]
    assert shown["will_end"] == []
    if case == "kept_one_paused":
        assert shown["check"] == []   # a paused template does no work, so there is nothing to double
    else:
        assert [p["why"] for p in shown["check"]] == [{"care_bound": "care_bound", "other_barn": "other_barn",
                                                      "shared_with_another_horse": "shared"}[case]]
    _merged(client)
    row = db.task_templates.find_one({"id": "dup"})
    assert row.get("active", True) is True and "duplicate_of" not in row and "h_main" in row["linked_horse_ids"]


# -- feed ------------------------------------------------------------------------------------------------------------

def test_a_feed_double_ignores_the_title_and_reads_supplements_as_a_set(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.task_templates.insert_many([_feed("kept", "h_main", "Comet"), _feed("dup", "h_dup", "comet", supplements="Salt,biotin")])
    assert len(_preview(client)["same_work"]["will_end"]) == 1
    _merged(client)
    assert db.task_templates.find_one({"id": "dup"})["duplicate_of"] == "kept"


@pytest.mark.parametrize("difference", [{"hay_lbs": 7}, {"grain_type": "pellet"}, {"supplements": "biotin"},
                                        {"instructions": "soak first"}], ids=["amount", "item", "supplement", "note"])
def test_a_feed_double_that_differs_keeps_both_live_and_names_the_pair(client, isolated_app_database, difference):
    db = isolated_app_database
    _seed(db)
    db.task_templates.insert_many([_feed("kept", "h_main", "Comet"), _feed("dup", "h_dup", "comet", **difference)])
    assert [p["why"] for p in _preview(client)["same_work"]["check"]] == ["differs"]
    _merged(client)
    assert db.task_templates.find_one({"id": "dup"})["active"] is True
    assert db.task_templates.find_one({"id": "dup"})["linked_horse_ids"] == ["h_main"]


def test_a_feed_double_at_another_time_is_listed_never_ended(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.task_templates.insert_many([_feed("kept", "h_main", "Comet"),
                                   {**_feed("dup", "h_dup", "comet"), "dtstart": "2026-11-02T16:00:00+00:00"}])
    assert [p["why"] for p in _preview(client)["same_work"]["check"]] == ["differs"]
    _merged(client)
    assert db.task_templates.find_one({"id": "dup"})["active"] is True


def test_older_feed_tasks_move_as_they_are_and_are_counted(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.feed_tasks.insert_many([{"id": "f1", "barn_id": BARN, "horse_id": "h_dup", "completed": False},
                               {"id": "f2", "barn_id": BARN, "horse_id": "h_main", "completed": False}])
    assert _preview(client)["same_work"]["older_feed_tasks"] == 1
    _merged(client)
    assert db.feed_tasks.find_one({"id": "f1"})["horse_id"] == "h_main"


# -- one-off tasks ---------------------------------------------------------------------------------------------------

def test_a_one_off_double_on_the_same_slot_is_cancelled_and_one_on_another_day_moves(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    at = _soon(3)
    db.tasks.insert_many([_task("kept", "h_main", at), _task("dup", "h_dup", at, title="check the left fore "),
                          _task("next_day", "h_dup", at + timedelta(days=1))])
    shown = _preview(client)["same_work"]
    assert [p["kind"] for p in shown["will_end"]] == ["task"]
    _merged(client)
    dup = db.tasks.find_one({"id": "dup"})
    assert (dup["status"], dup["cancel_reason"], dup["duplicate_of"], dup["linked_horse_ids"]) == (
        "cancelled", "merged_duplicate", "kept", ["h_dup"])
    assert db.tasks.find_one({"id": "next_day"})["linked_horse_ids"] == ["h_main"]
    assert db.tasks.find_one({"id": "kept"})["status"] == "scheduled"


def test_a_started_double_is_never_cancelled(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    at = _soon(3)
    db.tasks.insert_many([_task("kept", "h_main", at), _task("dup", "h_dup", at, status="in_progress")])
    assert [p["why"] for p in _preview(client)["same_work"]["check"]] == ["started"]
    _merged(client)
    assert db.tasks.find_one({"id": "dup"})["status"] == "in_progress"
    assert db.tasks.find_one({"id": "dup"})["linked_horse_ids"] == ["h_main"]


# -- the journal, repeats and text -----------------------------------------------------------------------------------

def test_the_journal_and_the_preview_carry_no_text_and_a_repeat_ends_nothing_twice(client, isolated_app_database, caplog):
    db = isolated_app_database
    _seed(db)
    db.task_templates.insert_many([_tpl("kept", "h_main"), _tpl("dup", "h_dup")])
    shown = _preview(client)
    assert TEXT not in str(shown)
    response = _merge(client, shown["version"])
    run_id = response.json()["run"]["id"]
    _finish(client, run_id)
    db.horse_merge_runs.update_one({"id": run_id}, {"$set": {"state": "running", "claim_until": None}})
    _finish(client, run_id)   # resumed: the paused template is not read again as work to move
    assert len(_ended(db)) == 1
    journal = str(list(db.horse_merge_move_items.find({})))
    assert TEXT not in journal and "Turn out" not in journal
    assert TEXT not in caplog.text
    assert db.horse_merge_runs.find_one({"id": run_id})["ended"] == 1


def test_titles_are_shown_only_where_the_merging_person_reads_both_rows(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.task_templates.insert_many([_tpl("kept", "h_main", linked_horse_ids=["h_main"]),
                                   _tpl("dup", "h_dup", linked_horse_ids=["h_dup"])])
    assert _preview(client)["same_work"]["will_end"][0]["title"] == "Turn out to the big field"
    # Shared with a horse whose owner removed the merging person (FD-27): listed, and its title is not theirs to read.
    db.task_templates.update_one({"id": "dup"}, {"$set": {"linked_horse_ids": ["h_dup", "h_other"]}})
    db.horses.update_one({"id": "h_other"}, {"$set": {"removed_custodian_user_ids": ["k21_admin"]}})
    shown = _preview(client)["same_work"]["check"]
    assert shown and shown[0]["title"] is None   # "a recurring task you can't see", with its time
    assert (shown[0]["time"], shown[0]["why"]) == ("08:00", "shared")


def test_a_double_appearing_after_the_preview_makes_it_stale(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.task_templates.insert_one(_tpl("dup", "h_dup"))
    version = _preview(client)["version"]
    db.task_templates.insert_one(_tpl("kept", "h_main"))
    refused = _merge(client, version)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "horse_merge_preview_stale"


# -- restoring what ended ---------------------------------------------------------------------------------------------

def test_restoring_what_a_merge_ended_reopens_it_and_a_second_restore_does_nothing(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.task_templates.insert_many([_tpl("kept", "h_main"), _tpl("dup", "h_dup")])
    later = _soon(2)
    db.tasks.insert_many([_task("i_future", "h_dup", later, template_id="dup"),
                          _task("one_kept", "h_main", later + timedelta(days=4)),
                          _task("one_dup", "h_dup", later + timedelta(days=4))])
    response = _merge(client)
    merge_id = response.json()["run"]["id"]
    _finish(client, merge_id)
    assert db.tasks.find_one({"id": "one_dup"})["status"] == "cancelled"
    first = _restore(db, merge_id)
    assert first == {"restored": 3, "skipped": 0}   # the template, its instance and the one-off task
    dup = db.task_templates.find_one({"id": "dup"})
    assert dup["active"] is True and "duplicate_of" not in dup
    for tid in ("i_future", "one_dup"):
        row = db.tasks.find_one({"id": tid})
        assert row["status"] == "scheduled" and "cancel_reason" not in row and "duplicate_of" not in row
    again = _restore(db, merge_id)
    assert again == {"restored": 0, "skipped": 0}


def test_restoring_leaves_an_instance_that_has_passed_or_changed_since(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.task_templates.insert_many([_tpl("kept", "h_main"), _tpl("dup", "h_dup")])
    db.tasks.insert_many([_task("i_a", "h_dup", _soon(2), template_id="dup"), _task("i_b", "h_dup", _soon(3), template_id="dup")])
    merge_id = _merge(client).json()["run"]["id"]
    _finish(client, merge_id)
    db.tasks.update_one({"id": "i_a"}, {"$set": {"scheduled_at": _iso(_soon(-1))}})      # its time has passed
    db.tasks.update_one({"id": "i_b"}, {"$set": {"cancel_reason": "barn closed"}})       # someone cancelled it again
    done = _restore(db, merge_id)
    assert done == {"restored": 1, "skipped": 2}   # the template comes back; neither instance reopens
    assert db.tasks.find_one({"id": "i_a"})["status"] == "cancelled"
    assert db.tasks.find_one({"id": "i_b"})["status"] == "cancelled"


# -- the review's findings (15 Nov 2026) -------------------------------------------------------------------------------

def test_a_restore_that_fails_part_way_finishes_on_the_next_call(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    db.task_templates.insert_many([_tpl("kept", "h_main"), _tpl("dup", "h_dup")])
    db.tasks.insert_many([_task("i_a", "h_dup", _soon(2), template_id="dup"), _task("i_b", "h_dup", _soon(3), template_id="dup")])
    merge_id = _merge(client).json()["run"]["id"]
    _finish(client, merge_id)
    from core import horse_merge_same_work as same_work
    real, calls = same_work._parse, []

    def flaky(value):
        calls.append(value)
        if len(calls) == 2:
            raise RuntimeError("the database went away")
        return real(value)

    monkeypatch.setattr(same_work, "_parse", flaky)
    with pytest.raises(RuntimeError):
        _restore(db, merge_id)
    monkeypatch.setattr(same_work, "_parse", real)
    assert _restore(db, merge_id) == {"restored": 3, "skipped": 0}
    assert db.task_templates.find_one({"id": "dup"})["active"] is True
    assert {db.tasks.find_one({"id": t})["status"] for t in ("i_a", "i_b")} == {"scheduled"}


def test_a_restore_whose_template_is_gone_reopens_none_of_its_tasks(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.task_templates.insert_many([_tpl("kept", "h_main"), _tpl("dup", "h_dup")])
    db.tasks.insert_one(_task("i_a", "h_dup", _soon(2), template_id="dup"))
    merge_id = _merge(client).json()["run"]["id"]
    _finish(client, merge_id)
    db.task_templates.delete_one({"id": "dup"})
    assert _restore(db, merge_id) == {"restored": 0, "skipped": 2}
    assert db.tasks.find_one({"id": "i_a"})["status"] == "cancelled"


def test_the_kept_template_paused_during_the_move_keeps_the_other_live(client, isolated_app_database, monkeypatch):
    """Write skew: the run reads the kept template, someone pauses it, and the run must not then pause the other."""
    db = isolated_app_database
    _seed(db)
    db.task_templates.insert_many([_tpl("kept", "h_main"), _tpl("dup", "h_dup")])
    from core import horse_merge_same_work as same_work
    real, raced = same_work.kept_work, []

    async def racing(mdb, collection, target, session=None, not_ids=None):
        rows = await real(mdb, collection, target, session=session, not_ids=not_ids)
        if session is not None and collection == "task_templates" and not raced:
            raced.append(True)   # a manager pauses it while the move is under way
            db.task_templates.update_one({"id": "kept"}, {"$set": {"active": False}})
        return rows

    monkeypatch.setattr(same_work, "kept_work", racing)
    _merged(client)
    dup = db.task_templates.find_one({"id": "dup"})
    assert raced and dup["active"] is True and "duplicate_of" not in dup and dup["linked_horse_ids"] == ["h_main"]


def test_a_template_with_more_open_future_tasks_than_one_step_ends_stays_whole(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    from core import horse_merge_same_work as same_work
    monkeypatch.setattr(same_work, "INSTANCES_MAX", 2)
    db.task_templates.insert_many([_tpl("kept", "h_main"), _tpl("dup", "h_dup")])
    db.tasks.insert_many([_task(f"past_{n}", "h_dup", _soon(-n - 1), template_id="dup") for n in range(3)]
                         + [_task(f"next_{n}", "h_dup", _soon(n + 1), template_id="dup") for n in range(3)])
    run = _merged(client)
    dup = db.task_templates.find_one({"id": "dup"})
    assert run["left"] >= 1 and dup["active"] is True and dup["linked_horse_ids"] == ["h_dup"]
    assert db.tasks.count_documents({"cancel_reason": "merged_duplicate"}) == 0
    # Its open tasks stay with it, never split onto the kept horse (CodeRabbit on #1531).
    for n in range(3):
        row = db.tasks.find_one({"id": f"next_{n}"})
        assert (row["status"], row["linked_horse_ids"]) == ("scheduled", ["h_dup"])


def test_a_feed_template_named_only_by_its_feed_horse_is_listed(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.task_templates.insert_many([_feed("kept", "h_main", "Comet"), {**_feed("dup", "h_dup", "comet"), "linked_horse_ids": ["h_other"]}])
    assert [p["why"] for p in _preview(client)["same_work"]["check"]] == ["shared"]


def test_a_start_time_that_cannot_be_read_on_the_barns_clock_never_stops_the_move(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.task_templates.insert_many([_tpl("kept", "h_main"), _tpl("dup", "h_dup", dtstart="0001-01-01T00:00:00+00:00")])
    assert [p["why"] for p in _preview(client)["same_work"]["check"]] == ["differs"]
    assert _merged(client)["state"] == "completed"
    assert db.task_templates.find_one({"id": "dup"})["linked_horse_ids"] == ["h_main"]


# -- mutants M1 and M11 survived (15 Nov 2026): pins --------------------------------------------------------------------

def test_a_feed_double_whose_horses_have_different_names_still_ends(client, isolated_app_database):
    """Feed is paired by the meal, never the title, which names each horse (feed_schedule.task_template_doc)."""
    db = isolated_app_database
    _seed(db)
    db.task_templates.insert_many([_feed("kept", "h_main", "Comet"), _feed("dup", "h_dup", "Comet (old profile)")])
    _merged(client)
    assert db.task_templates.find_one({"id": "dup"}).get("duplicate_of") == "kept"


def test_tasks_of_two_near_double_templates_on_one_slot_follow_their_templates(client, isolated_app_database):
    """The templates differ (daily and weekly), so both stay. Their tasks on the same slot look alike but follow their
    template: the merged profile's moves, and is never cancelled on its own."""
    db = isolated_app_database
    _seed(db)
    db.task_templates.insert_many([_tpl("kept", "h_main"), _tpl("dup", "h_dup", rrule="FREQ=WEEKLY")])
    at = _soon(2)
    db.tasks.insert_many([_task("k_i", "h_main", at, template_id="kept"), _task("d_i", "h_dup", at, template_id="dup")])
    assert [p["why"] for p in _preview(client)["same_work"]["check"]] == ["differs"]   # the templates: both stay
    _merged(client)
    moved = db.tasks.find_one({"id": "d_i"})
    assert (moved["status"], moved["linked_horse_ids"]) == ("scheduled", ["h_main"]) and "duplicate_of" not in moved


def test_a_templates_task_is_never_cancelled_against_a_one_off_task_on_the_kept_horse(client, isolated_app_database):
    """The run's own side of the rule (review, 15 Nov 2026): the merged profile's task comes from the move's pass, not
    open_query, so only classify keeps a template's task from pairing with a one-off on the kept horse."""
    db = isolated_app_database
    _seed(db)
    db.task_templates.insert_one(_tpl("dup", "h_dup", rrule="FREQ=WEEKLY"))
    at = _soon(2)
    db.tasks.insert_many([_task("k_1", "h_main", at), _task("d_i", "h_dup", at, template_id="dup")])
    _merged(client)
    moved = db.tasks.find_one({"id": "d_i"})
    assert (moved["status"], moved["linked_horse_ids"]) == ("scheduled", ["h_main"]) and "duplicate_of" not in moved


# -- CodeRabbit on #1531 (15 Nov 2026) -----------------------------------------------------------------------------------

@pytest.mark.parametrize("kept_start, dup_start, rrule, verdict", [
    ("2026-11-02T15:00:00+00:00", "2026-11-05T15:00:00+00:00", "FREQ=WEEKLY", "differs"),        # Monday, Thursday
    ("2026-11-02T15:00:00+00:00", "2026-11-16T15:00:00+00:00", "FREQ=WEEKLY", "same"),           # both Mondays
    ("2026-11-02T15:00:00+00:00", "2026-11-03T15:00:00+00:00", "FREQ=DAILY;INTERVAL=2", "differs"),   # other days
    ("2026-11-02T15:00:00+00:00", "2026-11-09T15:00:00+00:00", "FREQ=DAILY", "same"),            # every day either way
    ("AHEAD", "2026-11-02T15:00:00+00:00", "FREQ=DAILY", "differs"),         # the kept one hasn't started: a gap until it does
    ("2026-11-09T15:00:00+00:00", "2026-11-02T15:00:00+00:00", "FREQ=DAILY", "same"),   # it started later, and runs now
], ids=["weekly_other_weekday", "weekly_same_weekday", "every_other_day_out_of_step", "daily_any_start", "kept_starts_ahead",
        "kept_started_later_and_runs"])
def test_a_rule_that_takes_its_day_from_the_start_compares_the_start(client, isolated_app_database, kept_start, dup_start, rrule, verdict):
    db = isolated_app_database
    _seed(db)
    if kept_start == "AHEAD":   # 20 days from today at 08:00 on the barn's clock, worked out here so the ids stay fixed
        from zoneinfo import ZoneInfo
        day = (datetime.now(timezone.utc) + timedelta(days=20)).date()
        kept_start = _iso(datetime(day.year, day.month, day.day, 8, tzinfo=ZoneInfo("America/Denver")))
    db.task_templates.insert_many([_tpl("kept", "h_main", rrule=rrule, dtstart=kept_start),
                                   _tpl("dup", "h_dup", rrule=rrule, dtstart=dup_start)])
    shown = _preview(client)["same_work"]
    if verdict == "same":
        assert len(shown["will_end"]) == 1 and shown["check"] == []
    else:
        assert shown["will_end"] == [] and [p["why"] for p in shown["check"]] == ["differs"]


def test_restoring_skips_a_template_edited_since_the_merge(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.task_templates.insert_many([_tpl("kept", "h_main"), _tpl("dup", "h_dup")])
    db.tasks.insert_one(_task("i_a", "h_dup", _soon(2), template_id="dup"))
    merge_id = _merge(client).json()["run"]["id"]
    _finish(client, merge_id)
    db.task_templates.update_one({"id": "dup"}, {"$set": {"rrule": "FREQ=WEEKLY", "updated_at": "2099-01-01T00:00:00+00:00"}})
    assert _restore(db, merge_id) == {"restored": 0, "skipped": 2}
    assert db.task_templates.find_one({"id": "dup"})["active"] is False


def test_restoring_reads_the_time_at_each_check(client, isolated_app_database, monkeypatch):
    """A task that comes due while the restore runs stays ended: each check reads the clock, not one read at the start."""
    db = isolated_app_database
    _seed(db)
    db.task_templates.insert_many([_tpl("kept", "h_main"), _tpl("dup", "h_dup")])
    db.tasks.insert_one(_task("i_a", "h_dup", _soon(2), template_id="dup"))
    merge_id = _merge(client).json()["run"]["id"]
    _finish(client, merge_id)
    start, calls = datetime.now(timezone.utc), []

    def clock():
        calls.append(1)
        return start if len(calls) == 1 else start + timedelta(days=5)   # the task is past by the time it is checked

    monkeypatch.setattr(run_module, "_now", clock)
    assert _restore(db, merge_id) == {"restored": 1, "skipped": 1}
    assert db.tasks.find_one({"id": "i_a"})["status"] == "cancelled"


def test_a_task_generated_for_a_template_after_it_ended_ends_too_and_never_moves(client, isolated_app_database, monkeypatch):
    """CodeRabbit on #1531: the generator can insert a task for a template the merge has just paused. During the run
    such a task ends with its template, so the kept horse never gets a second copy."""
    db = isolated_app_database
    _seed(db)
    db.task_templates.insert_many([_tpl("kept", "h_main"), _tpl("dup", "h_dup")])
    real, late = run_module._end_if_doubled, _soon(4)

    async def generator_races(mdb, run, collection, row, *rest):
        ended = await real(mdb, run, collection, row, *rest)
        if ended and collection == "task_templates":   # the generator read the template before the pause, inserts after
            db.tasks.insert_one(_task("late", "h_dup", late, template_id="dup"))
        return ended

    monkeypatch.setattr(run_module, "_end_if_doubled", generator_races)
    _merged(client)
    row = db.tasks.find_one({"id": "late"})
    assert (row["status"], row["cancel_reason"], row["duplicate_of"], row["linked_horse_ids"]) == (
        "cancelled", "merged_duplicate", "kept", ["h_dup"])


@pytest.mark.parametrize("side", ["dup", "kept"])
def test_a_feed_template_whose_feed_horse_is_another_horse_is_shared_never_ended(client, isolated_app_database, side):
    """CodeRabbit on #1531: "this horse only" reads both references. A template linked to one horse but fed for
    another is shared, so it is listed and never ended (a later merge of that horse could move it unseen)."""
    db = isolated_app_database
    _seed(db)
    kept, dup = _feed("kept", "h_main", "Comet"), _feed("dup", "h_dup", "comet")
    (dup if side == "dup" else kept)["feed_horse_id"] = "h_other"
    db.task_templates.insert_many([kept, dup])
    assert [p["why"] for p in _preview(client)["same_work"]["check"]] == ["shared"]
    _merged(client)
    row = db.task_templates.find_one({"id": "dup"})
    assert row["active"] is True and "duplicate_of" not in row


# -- CodeRabbit on #1531, third round (16 Nov 2026) ---------------------------------------------------------------------

def test_a_late_task_stays_when_the_kept_template_was_paused_meanwhile(client, isolated_app_database, monkeypatch):
    """A task generated for an ended template is ended against the kept template only while that one still runs: if a
    person paused the kept template in between, the late task stays where it is, for a person."""
    db = isolated_app_database
    _seed(db)
    db.task_templates.insert_many([_tpl("kept", "h_main"), _tpl("dup", "h_dup")])
    real, late = run_module._end_if_doubled, _soon(4)

    async def generator_races(mdb, run, collection, row, *rest):
        if collection == "tasks" and row.get("id") == "late":   # after the template's ending committed, before the late task
            db.task_templates.update_one({"id": "kept"}, {"$set": {"active": False}})   # a person paused it meanwhile
        ended = await real(mdb, run, collection, row, *rest)
        if ended and collection == "task_templates":
            db.tasks.insert_one(_task("late", "h_dup", late, template_id="dup"))
        return ended

    monkeypatch.setattr(run_module, "_end_if_doubled", generator_races)
    _merged(client)
    row = db.tasks.find_one({"id": "late"})
    assert (row["status"], row["linked_horse_ids"]) == ("scheduled", ["h_dup"]) and "duplicate_of" not in row


def test_a_late_task_reopens_only_with_its_template(client, isolated_app_database, monkeypatch):
    """Restoring follows the template: a late task whose template stays ended (edited since) stays ended too, whatever
    order the journal is read in."""
    db = isolated_app_database
    _seed(db)
    db.task_templates.insert_many([_tpl("kept", "h_main"), _tpl("dup", "h_dup")])
    real, late = run_module._end_if_doubled, _soon(4)

    async def generator_races(mdb, run, collection, row, *rest):
        ended = await real(mdb, run, collection, row, *rest)
        if ended and collection == "task_templates":
            db.tasks.insert_one(_task("late", "h_dup", late, template_id="dup"))
        return ended

    monkeypatch.setattr(run_module, "_end_if_doubled", generator_races)
    merge_id = _merge(client).json()["run"]["id"]
    _finish(client, merge_id)
    assert db.tasks.find_one({"id": "late"})["status"] == "cancelled"
    db.task_templates.update_one({"id": "dup"}, {"$set": {"updated_at": "2099-01-01T00:00:00+00:00"}})   # edited since
    assert _restore(db, merge_id)["restored"] == 0
    assert db.tasks.find_one({"id": "late"})["status"] == "cancelled"


def test_a_late_task_stays_ended_when_its_template_was_deleted_since(client, isolated_app_database, monkeypatch):
    """CodeRabbit on #1531: the late task's journal names its template, so a template deleted since can't let it
    reopen (a lookup of templates that still exist would miss it)."""
    db = isolated_app_database
    _seed(db)
    db.task_templates.insert_many([_tpl("kept", "h_main"), _tpl("dup", "h_dup")])
    real, late = run_module._end_if_doubled, _soon(4)

    async def generator_races(mdb, run, collection, row, *rest):
        ended = await real(mdb, run, collection, row, *rest)
        if ended and collection == "task_templates":
            db.tasks.insert_one(_task("late", "h_dup", late, template_id="dup"))
        return ended

    monkeypatch.setattr(run_module, "_end_if_doubled", generator_races)
    merge_id = _merge(client).json()["run"]["id"]
    _finish(client, merge_id)
    assert db.tasks.find_one({"id": "late"})["status"] == "cancelled"
    db.task_templates.delete_one({"id": "dup"})
    _restore(db, merge_id)
    assert db.tasks.find_one({"id": "late"})["status"] == "cancelled"



class _JournalReadBackwards:
    """The merge journal read in reverse, so a task's entry comes before its template's (the index order is by collection
    name, templates first); every other read and write goes to the real database."""
    def __init__(self, db):
        self._db = db

    def __getitem__(self, name):
        real = self._db[name]
        if name != run_module.ITEMS:
            return real

        class Backwards:
            def find(self, *args, **kwargs):
                cursor = real.find(*args, **kwargs)

                class Listed:
                    async def to_list(self, length):
                        return list(reversed(await cursor.to_list(length)))
                return Listed()

            def __getattr__(self, attr):
                return getattr(real, attr)
        return Backwards()

    def __getattr__(self, name):
        return getattr(self._db, name)


def test_a_late_task_reopens_with_its_template_even_when_its_entry_is_read_first(client, isolated_app_database, monkeypatch):
    """Review on #1531: restored as left, the template and the late task made for it both come back, even when the
    journal hands over the task's entry first: only restoring templates first lets it find its template running."""
    db = isolated_app_database
    _seed(db)
    db.task_templates.insert_many([_tpl("kept", "h_main"), _tpl("dup", "h_dup")])
    real, late = run_module._end_if_doubled, _soon(4)

    async def generator_races(mdb, run, collection, row, *rest):
        ended = await real(mdb, run, collection, row, *rest)
        if ended and collection == "task_templates":
            db.tasks.insert_one(_task("late", "h_dup", late, template_id="dup"))
        return ended

    monkeypatch.setattr(run_module, "_end_if_doubled", generator_races)
    merge_id = _merge(client).json()["run"]["id"]
    _finish(client, merge_id)
    assert db.tasks.find_one({"id": "late"})["status"] == "cancelled"

    async def call():
        from motor.motor_asyncio import AsyncIOMotorClient
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            backwards = _JournalReadBackwards(motor[db.name])
            listed = [e["collection"] for e in await backwards[run_module.ITEMS].find(
                {"merge_id": merge_id, "state": "ended"}).to_list(None)]
            assert listed == ["tasks", "task_templates"]   # the task's entry first
            return await run_module.restore_ended(backwards, merge_id)
        finally:
            motor.close()
    assert asyncio.run(call()) == {"restored": 2, "skipped": 0}
    assert db.task_templates.find_one({"id": "dup"})["active"] is True
    back = db.tasks.find_one({"id": "late"})
    assert back["status"] == "scheduled" and "duplicate_of" not in back and "cancel_reason" not in back


# -- CodeRabbit on #1531, fifth round (16 Nov 2026) -----------------------------------------------------------------------

def test_a_feed_horse_fenced_from_the_merger_hides_the_title(client, isolated_app_database):
    """The title names the horse it feeds: fenced from the person merging, it is not theirs to read (FD-27)."""
    db = isolated_app_database
    _seed(db)
    # Fed for Dasher (h_other), as feed_schedule names a feed template after the horse it feeds.
    db.task_templates.insert_many([_feed("kept", "h_main", "Comet"),
                                   {**_feed("dup", "h_dup", "Dasher"), "feed_horse_id": "h_other"}])
    db.horses.update_one({"id": "h_other"}, {"$set": {"removed_custodian_user_ids": ["k21_admin"]}})
    preview = _preview(client)
    assert [(p["why"], p["title"]) for p in preview["same_work"]["check"]] == [("shared", None)]
    assert "Dasher" not in json.dumps(preview)   # the fenced horse is named nowhere in the preview


def test_a_late_task_stays_when_the_kept_template_changed_its_work_meanwhile(client, isolated_app_database, monkeypatch):
    """Still running, but no longer the same work (a ration changed since the template ended): the late task made from
    the old work stays where it is, for a person."""
    db = isolated_app_database
    _seed(db)
    db.task_templates.insert_many([_feed("kept", "h_main", "Comet"), _feed("dup", "h_dup", "comet")])
    real, late = run_module._end_if_doubled, _soon(4)

    async def generator_races(mdb, run, collection, row, *rest):
        if collection == "tasks" and row.get("id") == "late":   # after the template's ending committed
            db.task_templates.update_one({"id": "kept"}, {"$set": {"payload_defaults.hay_lbs": 7}})
        ended = await real(mdb, run, collection, row, *rest)
        if ended and collection == "task_templates":
            db.tasks.insert_one(_task("late", "h_dup", late, template_id="dup", category="feed"))
        return ended

    monkeypatch.setattr(run_module, "_end_if_doubled", generator_races)
    _merged(client)
    row = db.tasks.find_one({"id": "late"})
    assert (row["status"], row["linked_horse_ids"]) == ("scheduled", ["h_dup"]) and "duplicate_of" not in row


def test_restoring_a_late_task_writes_its_template_so_a_pause_meanwhile_conflicts(client, isolated_app_database, monkeypatch):
    """The restore reads the late task's template and writes it (as the ending does), so a person pausing that template
    during the restore makes the restore try again and leave the task ended."""
    db = isolated_app_database
    _seed(db)
    db.task_templates.insert_many([_tpl("kept", "h_main"), _tpl("dup", "h_dup")])
    real, late = run_module._end_if_doubled, _soon(4)

    async def generator_races(mdb, run, collection, row, *rest):
        ended = await real(mdb, run, collection, row, *rest)
        if ended and collection == "task_templates":
            db.tasks.insert_one(_task("late", "h_dup", late, template_id="dup"))
        return ended

    monkeypatch.setattr(run_module, "_end_if_doubled", generator_races)
    merge_id = _merge(client).json()["run"]["id"]
    _finish(client, merge_id)
    real_parse, paused = run_module.same_work._parse, []

    def pause_while_restoring(value):   # called when the late task's time is checked, inside its transaction
        if not paused and value == _iso(late):
            paused.append(True)
            db.task_templates.update_one({"id": "dup"}, {"$set": {"active": False}})
        return real_parse(value)

    monkeypatch.setattr(run_module.same_work, "_parse", pause_while_restoring)
    _restore(db, merge_id)
    assert paused and db.tasks.find_one({"id": "late"})["status"] == "cancelled"


def test_two_late_tasks_of_one_template_each_conflict_with_a_pause_during_their_own_restore(client, isolated_app_database, monkeypatch):
    """CodeRabbit on #1531: each late task's restore writes its template with a value of its own, so the second write is
    never a no-op the database lets pass, and a pause during the second task's restore still conflicts."""
    db = isolated_app_database
    _seed(db)
    db.task_templates.insert_many([_tpl("kept", "h_main"), _tpl("dup", "h_dup")])
    real, first, second = run_module._end_if_doubled, _soon(4), _soon(5)

    async def generator_races(mdb, run, collection, row, *rest):
        ended = await real(mdb, run, collection, row, *rest)
        if ended and collection == "task_templates":
            db.tasks.insert_many([_task("late_1", "h_dup", first, template_id="dup"),
                                  _task("late_2", "h_dup", second, template_id="dup")])
        return ended

    monkeypatch.setattr(run_module, "_end_if_doubled", generator_races)
    merge_id = _merge(client).json()["run"]["id"]
    _finish(client, merge_id)
    real_parse, paused = run_module.same_work._parse, []

    def pause_during_the_second(value):
        if not paused and value == _iso(second):
            paused.append(True)
            db.task_templates.update_one({"id": "dup"}, {"$set": {"active": False}})
        return real_parse(value)

    monkeypatch.setattr(run_module.same_work, "_parse", pause_during_the_second)
    _restore(db, merge_id)
    assert paused
    assert db.tasks.find_one({"id": "late_1"})["status"] == "scheduled"
    assert db.tasks.find_one({"id": "late_2"})["status"] == "cancelled"



# -- the lead's review of #1531 (17 Nov 2026): a one-off pair that differs is never ended ---------------------------------

@pytest.mark.parametrize("difference", [{"payload": {"dose": "Bute 2g"}}, {"priority": "critical"},
                                        {"linked_location_id": "loc_wash_rack"}, {"assignee_role": "groom"}],
                         ids=["payload", "priority", "location", "assignee_role"])
def test_a_one_off_pair_that_differs_moves_and_is_listed_never_ended(client, isolated_app_database, difference):
    db = isolated_app_database
    _seed(db)
    at = _soon(3)
    db.tasks.insert_many([_task("kept", "h_main", at, payload={"dose": "Bute 1g"}),
                          _task("dup", "h_dup", at, **{"payload": {"dose": "Bute 1g"}, **difference})])
    shown = _preview(client)["same_work"]
    assert shown["will_end"] == [] and [p["why"] for p in shown["check"]] == ["differs"]
    _merged(client)
    dup = db.tasks.find_one({"id": "dup"})
    assert (dup["status"], dup["linked_horse_ids"]) == ("scheduled", ["h_main"]) and "duplicate_of" not in dup
