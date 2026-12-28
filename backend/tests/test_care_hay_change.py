"""One change to a horse's hay instruction, or its end: the plan, the records it writes and what Identity's A1 policy
admits (FF-08-R003, FF-08-R004). Pure: the rows changed are the ones core/feed_schedule.build_w1_hay_records writes for
a new instruction, so no state here is one a save could not leave. The saves themselves, on a real database, are in
test_care_hay_change_save.py.
"""
from __future__ import annotations

import asyncio
import copy
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import task_engine  # noqa: E402
from core import care_authority_policies as policies  # noqa: E402
from core import care_hay_change as change  # noqa: E402
from core import care_instruction_versions as w1  # noqa: E402
from core import editor_commands as commands  # noqa: E402
from core.care_editor_commands import hay_horse_source_version  # noqa: E402
from core.feed_schedule import build_w1_hay_records  # noqa: E402
from core.recovery_care_editors import CareAuthorityUnavailable  # noqa: E402

BARN, HORSE, MEAL, ZONE = "barn-1", "horse-1", "meal-am", "America/Chicago"
NOW = datetime(2026, 12, 24, 15, 0, tzinfo=timezone.utc)   # 9:00 AM in Chicago
LAST = "2026-12-31T06:00:00.000000Z"                      # the end of Dec 30 there
HORSE_ROW = {"_id": "h", "id": HORSE, "barn_id": BARN, "name": "Comet"}
MEAL_ROW = {"_id": "m", "id": MEAL, "barn_id": BARN,
            **w1._ProducerMeal.model_validate({"meal": "morning", "hay_type": "Timothy", "hay_lbs": 2.0}).model_dump()}


def seven(day):
    """7:00 AM on that day of December in Chicago."""
    return f"2026-12-{day}T13:00:00.000000Z"


def eight(day):
    return f"2026-12-{day}T14:00:00.000000Z"


def _operation(action, data, base, request_id="r-1"):
    key = commands.domain_receipt_locator(original_scope={"actor_id": "lead", "barn_id": BARN}, adapter=w1.ADAPTER,
                                          action=action, request_id=request_id)
    context = {"adapter": w1.ADAPTER, "subject_id": HORSE, "record_id": MEAL, "source_version": "care-hay:v1"}
    return {"receipt_key": key, "context": context, "base_version": base,
            "fingerprint": commands.version({"context": context, "data": data, "base_version": base})}


def saved(**asked):
    """What the database holds after a new instruction: 2 lb Timothy at 7:00 AM, Dec 25 to Dec 30."""
    data = {"on": True, "horse_id": HORSE, "meal_id": MEAL, "horse_source_version": hay_horse_source_version(HORSE_ROW),
            "producer": {"actor_id": "lead", "request_id": "save-meal", "base_version": "new"},
            "producer_input": {"meal": "morning", "hay_type": "Timothy", "hay_lbs": 2},
            "effective_from": w1.stamp(NOW), "effective_until": LAST, "zone": ZONE, "local_time": "07:00",
            "window_minutes_before": 30, "window_minutes_after": 120, "as_of": w1.stamp(NOW), "horizon": LAST, **asked}
    operation = _operation(w1.ACTION, data, "new", "r-0")
    content = {k: MEAL_ROW[k] for k in w1.CONTENT_FIELDS}
    plan = w1.build_hay_plan(operation=operation, raw_data=data, source={
        "barn_id": BARN, "meal_id": MEAL, "content": content, "content_digest": w1._digest(content)})
    rows = {}
    for collection, row in build_w1_hay_records(plan, "d" * 64, operation, staged_at=w1.stamp(NOW)):
        rows.setdefault(collection, []).append(row)
    assert len(rows["tasks"]) == 6 or asked
    return {"template": rows["task_templates"][0], "selection": rows["care_instruction_selections"][0],
            "versions": {v["id"]: v for v in rows["care_instruction_versions"]}, "tasks": rows["tasks"],
            "live": set(), "recorded": set(), "can_act": set(), "meal": copy.deepcopy(MEAL_ROW), "horse": copy.deepcopy(HORSE_ROW)}


def current(state, now=NOW):
    """The version the form was opened on: the one in force, else the next to start."""
    return change.in_force(state, now)["version_id"]


def asked(state, now=NOW, **changes):
    data = {"horse_id": HORSE, "meal_id": MEAL, "horse_source_version": hay_horse_source_version(HORSE_ROW),
            "intervals_digest": change.intervals_digest(state["selection"]), "feedings_digest": "0" * 64, "ends": False, "reason": "Losing weight",
            "hay_type": "Alfalfa", "hay_lbs": 4, "effective_from": "2026-12-26T06:00:00.000000Z",
            "effective_until": LAST, "zone": ZONE, "local_time": "07:00", "window_minutes_before": 30,
            "window_minutes_after": 120, "as_of": w1.stamp(now), **changes}
    if data["ends"]:
        for field in ("hay_type", "hay_lbs", "effective_until", "local_time", "window_minutes_before",
                      "window_minutes_after"):
            data.pop(field, None) if field not in changes else None
    return data


def planned(state, data, *, base=None, request_id="r-1"):
    operation = _operation(change.ACTION, data, base or current(state, w1.utc(data["as_of"])), request_id)
    return change.build_change_plan(operation=operation, data=change.HayChangeIn.model_validate(data),
                                    state=state), operation


def made(state, data, staged_at="2026-12-24T15:00:05.000000Z", **more):
    """(plan, operation, the records it writes)."""
    plan, operation = planned(state, data, **more)
    frozen = commands._plan_snapshot(plan, operation["receipt_key"])   # the size and shape a claim can freeze
    records = change.change_records(plan, frozen["digest"], operation, state, actor_name="Lee Lead",
                                    staged_at=staged_at)
    return plan, operation, records


def admitted(plan, operation, records):
    """The records through Identity's own scope check, in the shape the writer hands them over."""
    expected = w1.identity_plan(operation, {"plan": plan, "digest": "d" * 64}, {
        "records": records, "projection": next(r[-1]["result"] for r in records if r[1] == policies.PROOFS)})
    return policies._scoped_records(expected["expected_postimage"], operation=operation, actor_id="lead", barn_id=BARN,
                                    horse_id=HORSE, meal_id=MEAL)


def applied(state, records):
    """The database once those records are written."""
    state = copy.deepcopy(state)
    for op, collection, *rows in records:
        row = copy.deepcopy(rows[-1])
        if collection == "tasks":
            state["tasks"] = [t for t in state["tasks"] if t["_id"] != row["_id"]] + [row]
        elif collection == "task_templates":
            state["template"] = row
        elif collection == "care_instruction_selections":
            state["selection"] = row
        elif collection == "care_instruction_versions":
            state["versions"][row["id"]] = row
    return state


def rows_of(records, collection, op=None):
    return [r[-1] for r in records if r[1] == collection and op in (None, r[0])]


def problem(error):
    [found] = error.value.problems
    return found["field"], found["code"], found["message"]


# ---------------------------------------------------------------- a change

def test_new_hay_at_the_same_time_updates_the_later_feedings_and_leaves_the_earlier_one():
    state = saved()
    old = current(state)
    plan, operation, records = made(state, asked(state))
    assert admitted(plan, operation, records)["result"]["updated"] == 5
    assert plan["occurrences"] == [] and plan["before_version_id"] == old
    updated = rows_of(records, "tasks")
    assert sorted(t["scheduled_at"] for t in updated) == [seven(d) for d in (26, 27, 28, 29, 30)]
    before = {t["_id"]: t for t in state["tasks"]}
    for task in updated:
        assert (task["payload"]["hay_type"], task["payload"]["hay_lbs"]) == ("Alfalfa", 4.0)
        assert task["instruction_version_id"] == task["payload"]["instruction_version_id"] == plan["version_id"]
        assert task["status"] == "scheduled" and "cancel_reason" not in task
        kept = {k: v for k, v in before[task["_id"]].items() if k not in policies._UPDATE_FIELDS["tasks"]}
        assert {k: task[k] for k in kept} == kept
    [version] = rows_of(records, "care_instruction_versions")
    assert (version["reason"], version["replaces_version_id"]) == ("Losing weight", old)
    assert version["source"]["content"]["meal"] == "morning"
    [selection] = rows_of(records, "care_instruction_selections")
    cut = "2026-12-26T06:00:00.000000Z"
    assert selection["intervals"] == [{"from": w1.stamp(NOW), "until": cut, "version_id": old},
                                      {"from": cut, "until": LAST, "version_id": plan["version_id"]}]
    [template] = rows_of(records, "task_templates")
    assert (template["instruction_version_id"], template["materialized_until"]) == (plan["version_id"], LAST)
    [audit] = rows_of(records, "audit_log")
    assert audit["action"] == policies.CHANGED and audit["metadata"]["reason"] == "Losing weight"
    assert (audit["metadata"]["updated_count"], audit["metadata"]["planned_count"]) == (5, 0)


def test_the_setup_meal_other_horses_share_is_never_written():
    state = saved()
    _, _, records = made(state, asked(state))
    assert "feed_templates" not in {r[1] for r in records}


def test_the_old_version_is_kept_as_it_was():
    state = saved()
    _, _, records = made(state, asked(state))
    assert [r[0] for r in records if r[1] == "care_instruction_versions"] == ["insert"]


def test_a_new_time_cancels_the_old_feedings_naming_the_new_version_and_plans_its_own():
    state = saved()
    plan, operation, records = made(state, asked(state, local_time="08:00"))
    result = admitted(plan, operation, records)["result"]
    assert (result["created"], result["updated"], result["cancelled"], result["ended"]) == (5, 0, 5, False)
    for task in rows_of(records, "tasks", "update"):
        assert (task["status"], task["cancel_reason"], task["superseded_by_version_id"]) == (
            "cancelled", change.CANCEL_REASON, plan["version_id"])
        assert task["payload"]["hay_type"] == "Timothy"   # what it was is not rewritten
    assert [t["scheduled_at"] for t in rows_of(records, "tasks", "insert")] == [eight(d) for d in (26, 27, 28, 29, 30)]


def test_a_change_from_now_leaves_a_feeding_whose_window_is_open_and_that_day_alone():
    """7:10 AM on the 25th: the 7:00 feeding is open, so it keeps the old hay, and nothing else is planned that day."""
    state, now = saved(), datetime(2026, 12, 25, 13, 10, tzinfo=timezone.utc)
    plan, operation, records = made(state, asked(state, now=now, effective_from=w1.stamp(now), local_time="08:00"))
    admitted(plan, operation, records)
    touched = {t["scheduled_at"] for t in rows_of(records, "tasks")}
    assert seven(25) not in touched and eight(25) not in touched and plan["skipped"] == [eight(25)]
    assert eight(26) in touched


def test_a_later_time_changed_back_reopens_the_feedings_this_writer_cancelled():
    state = saved()
    first = made(state, asked(state, local_time="08:00"))
    state = applied(state, first[2])
    plan, operation, records = made(state, asked(state, reason="Back to seven"), request_id="r-2")
    result = admitted(plan, operation, records)["result"]
    assert (result["reopened"], result["cancelled"], result["created"]) == (5, 5, 0)
    back = [t for t in rows_of(records, "tasks") if t["scheduled_at"] == seven(27)]
    assert back[0]["status"] == "scheduled" and not {"cancel_reason", "superseded_by_version_id"} & set(back[0])
    assert back[0]["instruction_version_id"] == plan["version_id"]


def test_the_version_taken_over_from_is_the_one_the_chosen_day_had_not_todays():
    """A second change to a day that already has a scheduled one: Before is the scheduled hay, never today's."""
    state = saved()
    today = current(state)
    first = made(state, asked(state))
    state = applied(state, first[2])
    assert current(state) == today
    plan, operation, records = made(state, asked(state, hay_type="Brome", reason="Alfalfa ran out"), request_id="r-2")
    admitted(plan, operation, records)
    assert plan["before_version_id"] == first[0]["version_id"] != today
    [version] = rows_of(records, "care_instruction_versions")
    [owed] = rows_of(records, w1.OWED_NOTICES)
    assert version["replaces_version_id"] == owed["before_version_id"] == first[0]["version_id"]
    # Earlier than the scheduled one, it takes over from today's.
    assert made(state, asked(state, hay_type="Brome", effective_from="2026-12-25T06:00:00.000000Z"),
                request_id="r-3")[0]["before_version_id"] == today


def test_a_time_whose_feeding_cannot_come_back_holds_the_change_and_names_the_day():
    """The 7:00 AM feeding had a note, then a change to 8:00 cancelled it. Back to 7:00, it stays as it was."""
    state = saved()
    state["tasks"][2]["notes"] = "Soak it first"
    state = applied(state, made(state, asked(state, local_time="08:00"))[2])
    with pytest.raises(change.HayChangeRefused) as refused:
        planned(state, asked(state, reason="Back to seven"), request_id="r-2")
    assert problem(refused) == ("time", "time_used",
                                "The 7:00 AM feeding on Sunday, December 27, 2026 was already planned once, then moved "
                                "or cancelled, so a change can't plan it again. Choose another time, or a first day "
                                "after it.")


@pytest.mark.parametrize("still_can", [True, False], ids=["can_still_be_given_it", "cannot"])
def test_a_reopened_feeding_keeps_whoever_had_it_only_while_they_can_be_given_it(still_can):
    state = saved()
    state["tasks"][2].update(assignee_user_id="groom-1", assignee_role="groom", last_reassignment={"id": "r1"})
    state = applied(state, made(state, asked(state, local_time="08:00"))[2])
    state["can_act"] = {"groom-1"} if still_can else set()
    plan, operation, records = made(state, asked(state, reason="Back to seven"), request_id="r-2")
    assert admitted(plan, operation, records)["result"]["reopened"] == 5
    [back] = [t for t in rows_of(records, "tasks") if t["scheduled_at"] == seven(27)]
    assert (back["status"], back["assignee_user_id"]) == ("scheduled", "groom-1" if still_can else None)
    assert back["assignee_role"] == "groom" and back["last_reassignment"] == {"id": "r1"}
    assert plan["unassigned"] == ([] if still_can else [back["_id"]])   # frozen: an account ended since is a conflict


def test_who_can_still_be_given_a_feeding(monkeypatch):
    """Staff of this barn with a current account, whom the horse's owner has not removed."""
    from core import facility_maintenance

    async def here(db, barn_id, people, *, session=None):   # one whose account ended, or who left, is not among them
        assert barn_id == BARN and "left" in people
        return {p: {"id": p, "role": "rider" if p == "a-rider" else "groom"} for p in people if p != "left"}
    monkeypatch.setattr(facility_maintenance, "barn_principals", here)
    horse = {**HORSE_ROW, "removed_custodian_user_ids": ["removed", "its-owner"], "owner_id": "its-owner"}
    given = [{"assignee_user_id": p} for p in ("groom-1", "left", "a-rider", "removed", "its-owner", None)]
    assert asyncio.run(change.can_act(None, BARN, horse, given)) == {"groom-1", "its-owner"}
    assert asyncio.run(change.can_act(None, BARN, None, given)) == set()


def test_a_feeding_moved_then_cancelled_never_has_its_id_planned_twice():
    """Moved from 7:00 AM to 6:00 AM, cancelled by a change to 8:00, and 6:00 has gone by when it is changed back."""
    state = saved()
    at_six = "2026-12-27T12:00:00.000000Z"
    state["tasks"][2].update(scheduled_at=at_six, window_start="2026-12-27T11:30:00.000000Z")
    state = applied(state, made(state, asked(state, local_time="08:00"))[2])
    now = datetime(2026, 12, 27, 12, 10, tzinfo=timezone.utc)   # 6:10 AM on the 27th
    with pytest.raises(change.HayChangeRefused) as refused:
        planned(state, asked(state, now=now, effective_from=w1.stamp(now)), request_id="r-2")
    assert problem(refused)[:2] == ("time", "time_used")


def _merged(state, kept="horse-2"):
    """What a merge leaves for the kept horse: the template and its open feedings, and never the cancelled ones."""
    state = copy.deepcopy(state)
    state["template"].update(linked_horse_ids=[kept], feed_horse_id=kept)
    for row in state["tasks"]:
        if row["status"] not in {"completed", "skipped", "cancelled"}:
            row["linked_horse_ids"] = [kept]
    state["horse"] = {**HORSE_ROW, "_id": "h2", "id": kept}
    return state


def test_a_change_across_the_day_the_clocks_go_forward_keeps_one_feeding_a_day():
    """7:00 AM is 13:00 UTC on March 13 and 12:00 from the 14th: the same feedings, and later ones, by the barn's clock."""
    now = datetime(2027, 3, 12, 15, 0, tzinfo=timezone.utc)
    last = "2027-03-17T05:00:00.000000Z"   # the end of March 16 there
    state = saved(as_of=w1.stamp(now), effective_from=w1.stamp(now), effective_until=last, horizon=last)
    sevens = ["2027-03-13T13:00:00.000000Z", *(f"2027-03-{day}T12:00:00.000000Z" for day in (14, 15, 16))]
    assert sorted(t["scheduled_at"] for t in state["tasks"]) == sevens
    more = {"now": now, "effective_from": "2027-03-13T06:00:00.000000Z", "effective_until": last}
    _, _, same_time = made(state, asked(state, **more))
    assert sorted(t["scheduled_at"] for t in rows_of(same_time, "tasks", "update")) == sevens
    assert rows_of(same_time, "tasks", "insert") == []
    _, _, later = made(state, asked(state, local_time="08:00", **more))
    assert sorted(t["scheduled_at"] for t in rows_of(later, "tasks", "insert")) == [
        "2027-03-13T14:00:00.000000Z", *(f"2027-03-{day}T13:00:00.000000Z" for day in (14, 15, 16))]
    assert {t["status"] for t in rows_of(later, "tasks", "update")} == {"cancelled"}


def test_a_time_cancelled_before_a_merge_comes_back_on_the_kept_horse():
    state = saved()
    state = _merged(applied(state, made(state, asked(state, local_time="08:00"))[2]))
    data = asked(state, horse_id="horse-2", horse_source_version=hay_horse_source_version(state["horse"]),
                 reason="Back to seven")
    operation = _operation(change.ACTION, data, current(state), "r-2")
    operation["context"]["subject_id"] = "horse-2"
    plan = change.build_change_plan(operation=operation, data=change.HayChangeIn.model_validate(data), state=state)
    records = change.change_records(plan, "d" * 64, operation, state, actor_name="Lee Lead", staged_at=w1.stamp(NOW))
    expected = w1.identity_plan(operation, {"plan": plan, "digest": "d" * 64}, {
        "records": records, "projection": next(r[-1]["result"] for r in records if r[1] == policies.PROOFS)})
    proof = policies._scoped_records(expected["expected_postimage"], operation=operation, actor_id="lead",
                                     barn_id=BARN, horse_id="horse-2", meal_id=MEAL)
    assert (proof["result"]["reopened"], proof["result"]["cancelled"]) == (5, 5)
    assert {tuple(t["linked_horse_ids"]) for t in rows_of(records, "tasks")} == {("horse-2",)}


@pytest.mark.parametrize("ends", [False, True], ids=["changed", "ended"])
def test_a_feeding_a_merge_left_with_the_other_profile_comes_to_the_kept_horse(ends):
    """Recorded early, so the merge left it; the record was then withdrawn, and it is work to do again."""
    state = saved()
    early = next(t for t in state["tasks"] if t["scheduled_at"] == seven(27))
    early["status"] = "completed"
    state = _merged(state)
    early = next(t for t in state["tasks"] if t["scheduled_at"] == seven(27))
    early["status"], state["recorded"] = "scheduled", {early["id"]}
    assert early["linked_horse_ids"] == [HORSE]
    data = asked(state, horse_id="horse-2", horse_source_version=hay_horse_source_version(state["horse"]), ends=ends)
    operation = _operation(change.ACTION, data, current(state), "r-2")
    operation["context"]["subject_id"] = "horse-2"
    plan = change.build_change_plan(operation=operation, data=change.HayChangeIn.model_validate(data), state=state)
    records = change.change_records(plan, "d" * 64, operation, state, actor_name="Lee Lead", staged_at=w1.stamp(NOW))
    assert {tuple(t["linked_horse_ids"]) for t in rows_of(records, "tasks")} == {("horse-2",)}
    assert seven(27) in {t["scheduled_at"] for t in rows_of(records, "tasks")}
    expected = w1.identity_plan(operation, {"plan": plan, "digest": "d" * 64}, {
        "records": records, "projection": next(r[-1]["result"] for r in records if r[1] == policies.PROOFS)})
    policies._scoped_records(expected["expected_postimage"], operation=operation, actor_id="lead", barn_id=BARN,
                             horse_id="horse-2", meal_id=MEAL)   # and Identity admits it


# ---------------------------------------------------------------- feedings a person moved: one a day, and no day lost

def _move(state, at, to):
    """A person moves the feeding planned at one time to another, as the task board does."""
    row = next(t for t in state["tasks"] if t["scheduled_at"] == at)
    when = w1.utc(to)
    row.update(scheduled_at=to, window_start=w1.stamp(when - timedelta(minutes=30)),
               window_end=w1.stamp(when + timedelta(minutes=120)))


def _what_happens(state, data, **more):
    """Every feeding it writes, as {time: status}, or the reason it is refused."""
    try:
        _, _, records = made(state, data, **more)
    except change.HayChangeRefused as refused:
        return str(refused)
    return {t["scheduled_at"]: t["status"] for t in rows_of(records, "tasks")}


def test_todays_feeding_moved_to_later_today_takes_the_new_hay_there():
    """7:00 AM moved to 5:00 PM; at 8:00 AM the hay changes from today, at the same 7:00. Today is still fed at 5:00."""
    now, five = datetime(2026, 12, 26, 14, 0, tzinfo=timezone.utc), "2026-12-26T23:00:00.000000Z"
    state = saved()
    _move(state, seven(26), five)
    done = _what_happens(state, asked(state, now=now, effective_from=w1.stamp(now)))
    assert done == {five: "scheduled", **{seven(day): "scheduled" for day in (27, 28, 29, 30)}}


def test_a_moved_feeding_is_written_only_in_what_a_change_may_write():
    """Moved, it takes the new hay. Moved with a note, it stays whole, and no other feeding is planned that day."""
    state, four = saved(), "2026-12-27T22:00:00.000000Z"
    _move(state, seven(27), four)
    plan, operation, records = made(state, asked(state))
    admitted(plan, operation, records)
    [(pre, post)] = [r[2:] for r in records if r[:2] == ("update", "tasks") and r[2]["scheduled_at"] == four]
    assert policies._changed(pre, post) <= policies._UPDATE_FIELDS["tasks"] and post["payload"]["hay_type"] == "Alfalfa"
    next(t for t in state["tasks"] if t["scheduled_at"] == four)["notes"] = "Fed in the far paddock"
    done = _what_happens(state, asked(state))
    assert done == {seven(day): "scheduled" for day in (26, 28, 29, 30)}


@pytest.mark.parametrize("ends", [False, True])
def test_the_proof_says_what_a_record_kept_from_it_and_where_that_stood(ends):
    """The 26th's has a note and was recorded ahead, where a person had moved it to; the 27th's was stood down."""
    state = saved()
    recorded, down = [next(t for t in state["tasks"] if t["scheduled_at"] == seven(day)) for day in (26, 27)]
    recorded.update(scheduled_at="2026-12-26T15:00:00+00:00", window_start="2026-12-26T14:30:00+00:00", notes="Soak it")
    down.update(status="cancelled", cancel_reason=change.FED_REASON)
    state["live"] = state["recorded"] = {recorded["id"]}
    _, _, records = made(state, asked(state, ends=ends))
    [proof] = rows_of(records, policies.PROOFS)
    [its] = state["versions"]
    assert proof["held"] == [
        {"task_id": recorded["id"], "recorded": True, "noted": True, "scheduled_at": "2026-12-26T15:00:00+00:00",
         "window_start": "2026-12-26T14:30:00+00:00", "version_id": its, "off": False},
        {"task_id": down["id"], "recorded": False, "noted": False, "scheduled_at": seven(27),
         "window_start": down["window_start"], "version_id": its, "off": False}]
    assert proof["off_plan"] == []


@pytest.mark.parametrize("ends", [False, True], ids=["changed", "ended"])
def test_the_proof_says_where_each_feeding_stood_that_a_change_left_open(ends):
    state = saved()
    opened = next(t for t in state["tasks"] if t["scheduled_at"] == seven(26))
    opened["window_start"] = w1.stamp(NOW)
    _, _, records = made(state, asked(state, **({"ends": True} if ends else {"local_time": "10:00"})))
    [proof] = rows_of(records, policies.PROOFS)
    assert proof["left"] == [{"task_id": opened["id"], "scheduled_at": seven(26)}]


@pytest.mark.parametrize("ends", [False, True], ids=["changed", "ended"])
def test_the_proof_says_how_a_change_found_each_other_feeding_off_the_plan(ends):
    """The 25th is before its first day, and the 27th's was called off by the barn itself: neither is listed."""
    state = saved()
    before, off, theirs, noted, recorded = (next(t for t in state["tasks"] if t["scheduled_at"] == seven(d)) for d in range(25, 30))
    before.update(status="cancelled", cancel_reason=change.CANCEL_REASON)
    off.update(status="cancelled", cancel_reason=change.CANCEL_REASON, scheduled_at="2026-12-26T15:00:00+00:00")
    theirs.update(status="cancelled", cancel_reason="Horse shows today")
    noted.update(status="cancelled", cancel_reason=change.END_REASON, notes="Soaked")
    recorded.update(status="cancelled", cancel_reason=change.CANCEL_REASON)
    state["recorded"] = {recorded["id"]}   # its record was withdrawn since
    _, _, records = made(state, asked(state, **({"ends": True} if ends else {"local_time": "10:00"})))
    [proof] = rows_of(records, policies.PROOFS)
    [its] = state["versions"]
    assert proof["held"] == [] and proof["off_plan"] == [
        {"task_id": off["id"], "noted": False, "scheduled_at": "2026-12-26T15:00:00+00:00",
         "window_start": off["window_start"], "version_id": its},
        {"task_id": noted["id"], "noted": True, "scheduled_at": seven(28), "window_start": noted["window_start"],
         "version_id": its},
        {"task_id": recorded["id"], "noted": True, "scheduled_at": seven(29), "window_start": recorded["window_start"],
         "version_id": its}]


def test_a_change_never_cancels_todays_feeding_with_none_in_its_place():
    """Fed at 7:00 PM; at noon it is changed to 6:00 AM from today."""
    now = datetime(2026, 12, 26, 18, 0, tzinfo=timezone.utc)
    state = saved(local_time="19:00")
    with pytest.raises(change.HayChangeRefused) as refused:
        planned(state, asked(state, now=now, effective_from=w1.stamp(now), local_time="06:00"))
    assert problem(refused) == ("start", "day_left_without",
                                "6:00 AM has already passed on Saturday, December 26, 2026, and that day's 7:00 PM "
                                "feeding would be cancelled. Choose a later time, or a first day after it.")
    with pytest.raises(change.HayChangeRefused) as alone:   # for today alone, a later last day would not put it right
        planned(state, asked(state, now=now, effective_from=w1.stamp(now), local_time="06:00",
                             effective_until="2026-12-27T06:00:00.000000Z"))
    assert problem(alone) == problem(refused)
    tomorrow = _what_happens(state, asked(state, now=now, effective_from="2026-12-27T06:00:00.000000Z", local_time="06:00"))
    assert "2026-12-27T01:00:00.000000Z" not in tomorrow   # tonight's, 7:00 PM on the 26th, stays as it is
    ended = _what_happens(state, asked(state, now=now, effective_from=w1.stamp(now), ends=True))
    assert ended["2026-12-27T01:00:00.000000Z"] == "cancelled"   # an end is for that


def test_a_feeding_moved_past_the_last_day_never_takes_the_new_versions_hay():
    state = saved()
    _move(state, seven(27), "2026-12-29T18:00:00.000000Z")
    with pytest.raises(change.HayChangeRefused) as refused:
        planned(state, asked(state, effective_until="2026-12-29T06:00:00.000000Z"))   # to the end of the 28th
    assert problem(refused)[:2] == ("time", "time_used")


def test_a_time_changed_and_changed_back_never_feeds_one_day_twice_and_another_not_at_all():
    """The 27th's feeding was moved to noon on the 28th before a change to 8:00 cancelled it."""
    state = saved()
    _move(state, seven(27), "2026-12-28T18:00:00.000000Z")
    state = applied(state, made(state, asked(state, local_time="08:00"))[2])
    with pytest.raises(change.HayChangeRefused) as refused:
        planned(state, asked(state, reason="Back to seven"), request_id="r-2")
    assert problem(refused)[:2] == ("time", "time_used") and "December 27" in problem(refused)[2]


def test_a_day_given_another_days_feeding_is_not_given_a_second_one():
    """The instruction ended on the 28th, and the 28th's feeding was moved to the 29th. Its days now reach the 30th."""
    state = saved(effective_until="2026-12-29T06:00:00.000000Z", horizon="2026-12-29T06:00:00.000000Z")
    noon = "2026-12-29T18:00:00.000000Z"
    _move(state, seven(28), noon)
    done = _what_happens(state, asked(state))
    assert done == {seven(26): "scheduled", seven(27): "scheduled", noon: "scheduled", seven(30): "scheduled"}


def test_a_feeding_left_on_a_version_no_day_holds_is_still_ended():
    """Done early, so a change that dropped its version left it; the record was then withdrawn, and it is open again."""
    state = saved()
    first = made(state, asked(state))
    state = applied(state, first[2])
    early = next(t for t in state["tasks"] if t["scheduled_at"] == seven(27))
    state["live"], state["recorded"] = {early["id"]}, {early["id"]}
    early["status"] = "completed"
    state = applied(state, made(state, asked(state, hay_type="Brome", reason="Alfalfa ran out"), request_id="r-2")[2])
    held = {i["version_id"] for i in state["selection"]["intervals"]}
    early = next(t for t in state["tasks"] if t["scheduled_at"] == seven(27))
    assert early["instruction_version_id"] == first[0]["version_id"] not in held
    early["status"], state["live"] = "scheduled", set()
    _, _, records = made(state, asked(state, ends=True, effective_from=w1.stamp(NOW), reason="Sold"), request_id="r-3")
    assert seven(27) in {t["scheduled_at"] for t in rows_of(records, "tasks") if t["status"] == "cancelled"}


# ---------------------------------------------------------------- an end

def test_an_end_cancels_what_is_left_and_saves_no_version():
    state = saved()
    old = current(state)
    plan, operation, records = made(state, asked(state, ends=True))
    result = admitted(plan, operation, records)["result"]
    assert (result["ended"], result["version_id"], result["cancelled"], result["created"]) == (True, None, 5, 0)
    assert rows_of(records, "care_instruction_versions") == []
    for task in rows_of(records, "tasks"):
        assert (task["status"], task["cancel_reason"]) == ("cancelled", change.END_REASON)
        assert "superseded_by_version_id" not in task and task["instruction_version_id"] == old
    [selection] = rows_of(records, "care_instruction_selections")
    cut = "2026-12-26T06:00:00.000000Z"
    assert selection["intervals"] == [{"from": w1.stamp(NOW), "until": cut, "version_id": old}]
    [template] = rows_of(records, "task_templates")
    assert (template["materialized_until"], template["instruction_version_id"]) == (cut, old)
    [owed] = rows_of(records, w1.OWED_NOTICES)
    assert (owed["_id"], owed["version_id"], owed["before_version_id"]) == (operation["receipt_key"]["_id"], None, old)
    [audit] = rows_of(records, "audit_log")
    assert (audit["action"], audit["metadata"]["reason"]) == (policies.ENDED, "Losing weight")


def test_an_instruction_ended_before_it_started_says_ended_and_plans_nothing_more():
    state = saved(effective_from="2026-12-26T06:00:00.000000Z")
    plan, operation, records = made(state, asked(state, ends=True, effective_from=w1.stamp(NOW)))
    admitted(plan, operation, records)
    after = applied(state, records)
    assert after["selection"]["intervals"] == []
    assert w1.instruction_in_force(after["selection"]["intervals"], NOW) == (w1.ENDED, None)
    assert after["template"]["materialized_until"] == w1.stamp(NOW)


@pytest.mark.parametrize("ends", [False, True], ids=["a_change", "an_end"])
@pytest.mark.parametrize("asks, urgent", [({}, False), ({"urgent": False}, False), ({"urgent": True}, True)],
                         ids=["left_out", "no", "yes"])
def test_the_urgent_mark_is_kept_with_what_the_save_owes_and_its_audit_entry(asks, urgent, ends):
    state = saved()
    plan, operation, records = made(state, asked(state, ends=ends, **asks))
    admitted(plan, operation, records)
    [owed] = [r[-1] for r in records if r[1] == w1.OWED_NOTICES]
    [audit] = [r[-1] for r in records if r[1] == "audit_log"]
    assert (plan["urgent"], owed["urgent"], audit["metadata"]["urgent"]) == (urgent,) * 3
    assert (owed["review"], owed["reason"], owed["state"]) == ("owed", "Losing weight", "owed")


def test_an_ended_instruction_cannot_be_changed_or_ended_again():
    state = saved()
    state = applied(state, made(state, asked(state, ends=True, effective_from=w1.stamp(NOW)))[2])
    for ends in (True, False):
        with pytest.raises(change.HayChanged):
            planned(state, asked(state, ends=ends, now=NOW + timedelta(hours=1)), base="any")


# ---------------------------------------------------------------- refused in the form's own words

@pytest.mark.parametrize("changes", [
    {"hay_type": "Timothy", "hay_lbs": 2}, {"hay_type": " Timothy ", "hay_lbs": 2.0},
    {"ends": True, "effective_from": LAST}, {"hay_type": "Timothy", "hay_lbs": 2, "urgent": True}],
    ids=["the_same_terms", "the_same_hay_typed_with_spaces", "an_end_at_the_end", "an_urgent_mark_alone"])
def test_a_change_that_changes_nothing_is_refused(changes):
    state = saved()
    with pytest.raises(change.HayChangeRefused) as refused:
        planned(state, asked(state, **changes))
    assert problem(refused)[1:] == ("nothing_changes", "Nothing would change.")


@pytest.mark.parametrize("changes", [
    {"hay_lbs": 2.5}, {"local_time": "07:15"}, {"window_minutes_after": 60},
    {"effective_until": "2026-12-30T06:00:00.000000Z"}],
    ids=["amount", "time", "window", "last_day"])
def test_any_one_term_that_differs_is_a_change(changes):
    state = saved()
    plan, _ = planned(state, asked(state, **{"hay_type": "Timothy", "hay_lbs": 2, **changes}))
    assert plan["version_id"]


def test_a_first_day_past_the_end_leaves_a_gap_and_is_refused_and_the_day_after_the_end_is_not():
    state = saved(effective_until="2026-12-27T06:00:00.000000Z", horizon="2026-12-27T06:00:00.000000Z")
    with pytest.raises(change.HayChangeRefused) as refused:
        planned(state, asked(state, effective_from="2026-12-28T06:00:00.000000Z"))
    assert problem(refused) == ("start", "gap", "Choose Sunday, December 27, 2026 or earlier as the first day, so no "
                                                "day is left without a hay instruction.")
    plan, _ = planned(state, asked(state, effective_from="2026-12-27T06:00:00.000000Z"))
    assert plan["intervals"][0] == state["selection"]["intervals"][0] and len(plan["occurrences"]) == 4


@pytest.mark.parametrize("minute,done", [((12, 45), False), ((12, 0), True)], ids=["its_window_is_open", "done_early"])
def test_a_change_for_a_day_whose_feeding_stays_never_says_its_time_has_passed(minute, done):
    """New hay at the same time, for today alone, before 7:00 AM: the feeding itself stays, and its time is to come."""
    now = datetime(2026, 12, 25, *minute, tzinfo=timezone.utc)
    state = saved()
    if done:
        state["tasks"][0]["status"] = "completed"
        state["live"], state["recorded"] = {state["tasks"][0]["id"]}, {state["tasks"][0]["id"]}
    with pytest.raises(change.HayChangeRefused) as stays:
        planned(state, asked(state, now=now, effective_from=w1.stamp(now), effective_until="2026-12-26T06:00:00.000000Z"))
    assert problem(stays)[:2] == ("end", "feeding_stays")


def test_a_change_that_would_reach_no_feeding_is_refused():
    now = datetime(2026, 12, 25, 13, 10, tzinfo=timezone.utc)
    one_day = {"effective_from": w1.stamp(now), "effective_until": "2026-12-26T06:00:00.000000Z"}
    state = saved()
    with pytest.raises(change.HayChangeRefused) as stays:
        planned(state, asked(state, now=now, local_time="08:00", **one_day))
    assert problem(stays)[:2] == ("end", "feeding_stays")
    state["tasks"] = state["tasks"][1:]   # nothing planned that day at all
    with pytest.raises(change.HayChangeRefused) as passed:
        planned(state, asked(state, now=now, local_time="06:00", **one_day))
    assert problem(passed)[:2] == ("time", "time_passed")


# ---------------------------------------------------------------- changed meanwhile

@pytest.mark.parametrize("moved", ["another_version_in_force", "a_later_version_added", "the_horse", "the_meal_gone",
                                   "its_template_gone"])
def test_what_changed_since_the_form_was_opened_is_a_conflict(moved):
    state = saved()
    data, base = asked(state), current(state)
    if moved == "another_version_in_force":
        base = "v-earlier"
    elif moved == "a_later_version_added":
        state["selection"]["intervals"].append({"from": LAST, "until": "2027-01-02T06:00:00.000000Z", "version_id": base})
    elif moved == "the_horse":
        state["horse"]["name"] = "Comet II"
    elif moved == "the_meal_gone":
        state["meal"] = None
    else:
        state["template"] = None
    with pytest.raises(change.HayChanged):
        planned(state, data, base=base)


@pytest.mark.parametrize("meanwhile", ["a_completion", "a_note", "a_move", "a_cancelled_one"])
def test_a_feeding_touched_after_the_plan_makes_another_plan(meanwhile):
    """The save builds the plan again from its own transaction and needs the same one, so each of these refuses it."""
    state = saved()
    data = asked(state)
    first, _ = planned(state, data)
    later = copy.deepcopy(state)
    task = later["tasks"][3]
    if meanwhile == "a_completion":
        later["live"].add(task["_id"])
    elif meanwhile == "a_note":
        task["notes"] = "Soak it"
    elif meanwhile == "a_move":
        task["scheduled_at"] = eight(28)
    else:
        task.update(status="cancelled", cancel_reason=change.CANCEL_REASON)
    assert w1._json(planned(later, data)[0]) != w1._json(first)
    assert w1._json(planned(copy.deepcopy(state), data)[0]) == w1._json(first)


def test_what_is_shown_is_what_happens_to_each_feeding_and_nothing_else():
    state = saved()
    data = asked(state)
    shown = change.feedings_digest(planned(state, data)[0], state)
    noted = copy.deepcopy(state)
    noted["tasks"][3]["notes"] = "Soak it"   # still changed the same way, and keeps its note
    assert change.feedings_digest(planned(noted, data)[0], noted) == shown
    given = copy.deepcopy(state)
    given["live"].add(given["tasks"][3]["_id"])   # stays as it is now, which is not what was shown
    assert change.feedings_digest(planned(given, data)[0], given) != shown
    assert change.feedings_digest(planned(state, asked(state, ends=True))[0], state) != shown


@pytest.mark.parametrize("asks", [{}, {"local_time": "08:00"}, {"ends": True}], ids=["new_hay", "new_time", "an_end"])
def test_a_feeding_moved_within_its_day_since_it_was_shown_is_not_what_was_shown(asks):
    """G-139. It is still changed, cancelled or ended as before, but at a time the person did not see."""
    state = saved()
    data = asked(state, **asks)

    def shown(state):
        return change.feedings_digest(planned(state, data)[0], state)
    before, moved = shown(state), copy.deepcopy(state)
    row = moved["tasks"][3]
    row.update(scheduled_at="2026-12-28T13:00:00+00:00", window_start="2026-12-28T12:30:00+00:00")
    assert shown(moved) == before   # the same instants, written the way a move writes them
    row["window_start"] = "2026-12-28T12:00:00+00:00"
    assert shown(moved) != before
    row.update(scheduled_at="2026-12-28T23:00:00+00:00", window_start="2026-12-28T22:30:00+00:00",
               window_end="2026-12-29T01:00:00+00:00")
    how = {u["id"]: u["how"] for u in planned(moved, data)[0]["updates"]}
    assert how == {u["id"]: u["how"] for u in planned(state, data)[0]["updates"]}
    assert shown(moved) != before


# ---------------------------------------------------------------- what a request may say

@pytest.mark.parametrize("changes", [
    {"reason": "   "}, {"reason": "x" * 501}, {"hay_type": "  "}, {"hay_type": None}, {"hay_lbs": 0}, {"hay_lbs": -1},
    {"hay_lbs": float("nan")}, {"hay_lbs": float("inf")}, {"hay_lbs": True}, {"hay_lbs": "2"}, {"local_time": "7:00"},
    {"zone": "Mars/Olympus"}, {"window_minutes_before": 1441}, {"grain_lbs": 1}, {"ends": True, "hay_type": "Alfalfa"},
    {"effective_until": None}])
def test_a_request_that_is_not_whole_is_not_a_change(changes):
    with pytest.raises(ValidationError):
        change.HayChangeIn.model_validate(asked(saved(), **changes))


# ---------------------------------------------------------------- what the owner side and a worker's record show

def test_the_event_on_a_changed_feeding_carries_ids_and_its_time_only_and_never_reaches_the_owner_timeline():
    state = saved()
    plan, _, records = made(state, asked(state))
    events = [e for e in rows_of(records, "task_events") if e["event_type"] == change.EVENT_TYPE]
    assert len(events) == 5
    for event in events:
        [task] = [t for t in state["tasks"] if t["id"] == event["task_id"]]
        assert event["payload_snapshot"] == {"before_version_id": plan["before_version_id"],
                                             "version_id": plan["version_id"],
                                             "scheduled_at": w1.stamp(w1.utc(task["scheduled_at"]))}
        assert event["category"] == change.EVENT_CATEGORY and event["actor_user_id"] == "lead"
    assert change.EVENT_TYPE not in task_engine.OWNER_TIMELINE_EVENT_TYPES


# ---------------------------------------------------------------- what Identity's A1 policy refuses

def _swapped(records, collection, op, fix):
    return [(*r[:-1], fix(copy.deepcopy(r[-1]))) if (r[0], r[1]) == (op, collection) else r for r in records]


def _with(**fields):
    return lambda row: {**row, **fields}


def _relisted(records):
    """The proof lists each updated row as these records say it was, so its digests are not what refuses them."""
    was = {r[2]["_id"]: change.digest_of(r[2]) for r in records if r[0] == "update"}
    return _swapped(records, policies.PROOFS, "insert", lambda row: {
        **row, "updated": [{**u, "was": was[u["id"]]} for u in row["updated"]]})


TAMPERED = {
    "a_field_outside_a_tasks_set": lambda r: _swapped(r, "tasks", "update", _with(notes="soak it")),
    "a_field_outside_the_templates_set": lambda r: _swapped(r, "task_templates", "update", _with(active=False)),
    "a_field_outside_the_selections_set": lambda r: _swapped(r, "care_instruction_selections", "update",
                                                             _with(horse_id="horse-2")),
    "a_feeding_marked_done": lambda r: _swapped(r, "tasks", "update", _with(status="completed")),
    "a_version_nobody_staged_on_a_feeding": lambda r: _swapped(r, "tasks", "update",
                                                               _with(instruction_version_id="v-forged")),
    "a_version_nobody_staged_in_the_selection": lambda r: _swapped(
        r, "care_instruction_selections", "update",
        lambda row: {**row, "intervals": [*row["intervals"], {"from": "a", "until": "b", "version_id": "v-forged"}]}),
    "a_feeding_given_to_another_horse": lambda r: _swapped(r, "tasks", "update", _with(linked_horse_ids=["horse-2"])),
    "a_feeding_given_to_two_horses": lambda r: _swapped(r, "tasks", "update", _with(linked_horse_ids=[HORSE, "horse-2"])),
    "a_feeding_given_to_no_horse": lambda r: _swapped(r, "tasks", "update", _with(linked_horse_ids=[])),
    "an_updated_feeding_taken_off_a_person": lambda r: _relisted([
        ("update", x[1], {**x[2], "assignee_user_id": "groom-1"}, x[3]) if x[:2] == ("update", "tasks") else x for x in r]),
    "a_version_given_other_days": lambda r: _swapped(
        r, "care_instruction_selections", "update",
        lambda row: {**row, "intervals": [{**row["intervals"][0], "from": "2026-12-01T06:00:00.000000Z"},
                                          *row["intervals"][1:]]}),
    "a_version_given_a_longer_time": lambda r: _swapped(
        r, "care_instruction_selections", "update",
        lambda row: {**row, "intervals": [{**row["intervals"][0], "until": "2027-01-31T06:00:00.000000Z"},
                                          *row["intervals"][1:]]}),
    "the_new_versions_days_left_out": lambda r: _swapped(
        r, "care_instruction_selections", "update", lambda row: {**row, "intervals": row["intervals"][:-1]}),
    "the_version_before_left_out": lambda r: _swapped(
        r, "care_instruction_selections", "update", lambda row: {**row, "intervals": row["intervals"][1:]}),
    "a_gap_before_the_new_version": lambda r: _swapped(
        r, "care_instruction_selections", "update",
        lambda row: {**row, "intervals": [{**row["intervals"][0], "until": "2026-12-25T06:00:00.000000Z"},
                                          *row["intervals"][1:]]}),
    "more_days_than_the_new_version_has": lambda r: _swapped(
        r, "care_instruction_selections", "update",
        lambda row: {**row, "intervals": [*row["intervals"][:-1],
                                          {**row["intervals"][-1], "until": "2027-12-31T06:00:00.000000Z"}]}),
    "an_update_that_changes_nothing": lambda r: [("update", x[1], x[2], x[2]) if x[1] == "task_templates" else x
                                                 for x in r],
    "another_horses_template": lambda r: _relisted([
        ("update", x[1], {**x[2], "feed_horse_id": "horse-2"}, {**x[3], "feed_horse_id": "horse-2"})
        if x[1] == "task_templates" else x for x in r]),
    "a_feeding_of_another_template": lambda r: _relisted([
        ("update", x[1], {**x[2], "template_id": "t"}, {**x[3], "template_id": "t"})
        if x[:2] == ("update", "tasks") else x for x in r]),
    "a_second_binding": lambda r: [*r, ("insert", "care_instruction_bindings",
                                        {**_common(r), "_id": "b-2", "id": "b-2"})],
    "no_selection_cut": lambda r: [x for x in r if x[1] != "care_instruction_selections"],
    "no_notice_owed": lambda r: [x for x in r if x[1] != w1.OWED_NOTICES],
    "a_notice_naming_no_version": lambda r: _swapped(r, w1.OWED_NOTICES, "insert", _with(version_id=None)),
    "a_notice_of_another_before": lambda r: _swapped(r, w1.OWED_NOTICES, "insert", _with(before_version_id="v-x")),
    "a_notice_with_another_mark": lambda r: _swapped(r, w1.OWED_NOTICES, "insert", _with(urgent=True)),
    "a_notice_with_another_reason": lambda r: _swapped(r, w1.OWED_NOTICES, "insert", _with(reason="Another")),
    "an_audit_that_says_ended": lambda r: _swapped(r, "audit_log", "insert", _with(action=policies.ENDED)),
    "an_audit_that_says_created": lambda r: _swapped(r, "audit_log", "insert", _with(action=policies.AUDIT_ACTION)),
    "a_proof_that_lists_no_updates": lambda r: _swapped(r, policies.PROOFS, "insert", _with(updated=[])),
    "a_proof_with_another_digest": lambda r: _swapped(
        r, policies.PROOFS, "insert", lambda row: {**row, "updated": [{**u, "was": "0" * 64} for u in row["updated"]]}),
}


def _common(records):
    version = next(r[-1] for r in records if r[1] == "care_instruction_versions")
    return {k: version[k] for k in ("tenant_id", "barn_id", "horse_id", "feed_template_id", w1.MARKER)}


@pytest.mark.parametrize("case", sorted(TAMPERED))
def test_a_record_outside_this_change_is_refused(case):
    state = saved()
    plan, operation, records = made(state, asked(state))
    admitted(plan, operation, records)   # whole, it is admitted
    with pytest.raises(CareAuthorityUnavailable) as refused:
        admitted(plan, operation, TAMPERED[case](records))
    assert str(refused.value) in {"staged_record_out_of_scope", "unbound_assignment_proof"}


def test_only_a_feeding_this_writer_cancelled_may_be_reopened():
    """The proof lists the row as it truly was, so nothing but that rule refuses it."""
    state = saved()
    state = applied(state, made(state, asked(state, local_time="08:00"))[2])
    plan, operation, records = made(state, asked(state, reason="Back to seven"), request_id="r-2")
    admitted(plan, operation, records)
    was = {}

    def cancelled_another_way(entry):
        if entry[:2] != ("update", "tasks") or entry[2]["status"] != "cancelled":
            return entry
        pre = {**entry[2], "cancel_reason": "merged_duplicate"}
        was[pre["_id"]] = change.digest_of(pre)
        return (*entry[:2], pre, entry[3])
    tampered = [cancelled_another_way(entry) for entry in records]
    tampered = _swapped(tampered, policies.PROOFS, "insert", lambda row: {
        **row, "updated": [{**u, "was": was.get(u["id"], u["was"])} for u in row["updated"]]})
    assert len(was) == 5
    with pytest.raises(CareAuthorityUnavailable, match="staged_record_out_of_scope"):
        admitted(plan, operation, tampered)


def test_a_reopened_feeding_may_be_given_back_to_nobody_and_never_to_anyone():
    state = saved()
    state = applied(state, made(state, asked(state, local_time="08:00"))[2])
    plan, operation, records = made(state, asked(state, reason="Back to seven"), request_id="r-2")
    given = [(*r[:3], {**r[3], "assignee_user_id": "groom-1"})
             if r[:2] == ("update", "tasks") and r[2]["status"] == "cancelled" else r for r in records]
    with pytest.raises(CareAuthorityUnavailable, match="staged_record_out_of_scope"):
        admitted(plan, operation, given)


def test_a_new_instruction_never_updates_anything():
    state = saved()
    plan, operation, records = made(state, asked(state))
    as_new = _operation(w1.ACTION, asked(state), "new")
    with pytest.raises(CareAuthorityUnavailable, match="staged_record_out_of_scope"):
        admitted(plan, as_new, records)


# ---------------------------------------------------------------- the write itself

class _One:
    def __init__(self, modified=1):
        self.asked, self.modified = [], modified

    def __getitem__(self, name):
        return self

    async def update_one(self, query, update, session=None):
        self.asked.append((query, update))
        return SimpleNamespace(acknowledged=True, matched_count=1, modified_count=self.modified)


def test_an_update_sets_only_what_changed_and_removes_what_is_gone():
    db = _One()
    asyncio.run(w1._update_exact(db, "tasks", {"_id": "t", "a": 1, "b": 2, "gone": 3}, {"_id": "t", "a": 1, "b": 5}, None))
    assert db.asked == [({"_id": "t"}, {"$set": {"b": 5}, "$unset": {"gone": ""}})]
    with pytest.raises(w1.CareAssignmentHeld):
        asyncio.run(w1._update_exact(_One(modified=0), "tasks", {"_id": "t", "a": 1}, {"_id": "t", "a": 2}, None))
