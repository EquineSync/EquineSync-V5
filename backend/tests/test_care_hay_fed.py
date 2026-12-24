"""One feeding a day, when one a changed hay instruction took off the plan is recorded all the same (FF-08-R003).

At 6:50 AM a change moves the 7:00 feeding to 8:00, and someone records the 7:00 one from a page read before it. The
rows are the ones the change's own writer makes (test_care_hay_change.py), and everything after that goes through the
real app: normal JWTs, real MongoDB, the clock pinned at 6:50 AM. What ``decide`` picks, case by case, needs neither.
"""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone

import pytest
from pymongo.errors import OperationFailure

import task_engine
from core import care_hay_change as change
from core import care_hay_fed as fed
from core import care_instruction_versions as w1
from core import care_task_outcomes as outcomes
from core.auth import create_token
from tests.test_care_hay_change import BARN, HORSE, HORSE_ROW, MEAL_ROW, ZONE, applied, asked, eight, made, saved, seven

BEFORE_SEVEN = datetime(2026, 12, 26, 12, 50, tzinfo=timezone.utc)   # 6:50 AM in Chicago
DAY = 26


def row(name, status="scheduled", reason=None, hour=13):
    return {"_id": name, "status": status, "scheduled_at": f"2026-12-26T{hour}:00:00.000000Z",
            **({"cancel_reason": reason} if reason else {})}


SEVEN_GIVEN = row("seven", "completed", change.CANCEL_REASON)
OWN = {"seven", "eight", "nine"}


def _picked(rows, covered=True):
    found = fed.decide(rows, OWN, lambda feeding: covered)
    return {k: v["_id"] for k, v in found.items() if v}


# ---------------------------------------------------------------- what is picked

@pytest.mark.parametrize("status", sorted(fed.WAITING))
def test_the_days_own_feeding_stops_being_work_once_one_off_the_plan_was_given(status):
    assert _picked([SEVEN_GIVEN, row("eight", status, hour=14)]) == {"given": "seven", "down": "eight"}


@pytest.mark.parametrize("off", [
    row("seven", "skipped", change.CANCEL_REASON), row("seven", "cancelled", change.CANCEL_REASON),
    row("seven", "completed")], ids=["refused", "not_recorded", "on_the_plan"])
def test_nothing_stops_while_nothing_off_the_plan_was_given(off):
    assert _picked([off, row("eight", hour=14)]) == {}


@pytest.mark.parametrize("status", ["completed", "skipped", "in_progress"])
def test_one_someone_started_or_recorded_stands_beside_it(status):
    assert _picked([SEVEN_GIVEN, row("eight", status, hour=14)]) == {"given": "seven"}


def test_another_days_feeding_that_a_person_moved_here_is_left_where_they_put_it():
    assert _picked([SEVEN_GIVEN, row("the-27ths", hour=20)]) == {"given": "seven"}


STOOD_DOWN = row("eight", "cancelled", change.FED_REASON, hour=14)


def test_it_comes_back_once_nothing_off_the_plan_stands_as_given():
    withdrawn = row("seven", "cancelled", change.CANCEL_REASON)
    assert _picked([withdrawn, STOOD_DOWN]) == {"back": "eight"}
    assert _picked([withdrawn, STOOD_DOWN, row("the-27ths", hour=20)]) == {"back": "eight"}


@pytest.mark.parametrize("rows,covered", [
    ([STOOD_DOWN], False), ([STOOD_DOWN, row("nine", hour=15)], True),
    ([{**STOOD_DOWN, "cancel_reason": change.CANCEL_REASON}], True), ([{**STOOD_DOWN, "cancel_reason": None}], True)],
    ids=["the_instruction_ended", "a_later_change_planned_another", "a_change_replaced_it", "the_barn_cancelled_it"])
def test_it_stays_off_when_the_day_no_longer_needs_it(rows, covered):
    assert _picked([row("seven", "cancelled", change.CANCEL_REASON), *rows], covered) == {}


def test_the_days_own_id_is_the_one_its_version_plans_whatever_the_clocks_do():
    from datetime import date
    version = {"zone": ZONE, "local_time": "02:30"}

    def planned(day):
        return fed._planned_id(version, day, barn_id="b", template_id="t")
    assert planned(date(2027, 3, 13)) == w1._id("occurrence", [w1.TENANT, "b", "t", "2027-03-13T08:30:00.000000Z"])
    assert planned(date(2027, 3, 15)) == w1._id("occurrence", [w1.TENANT, "b", "t", "2027-03-15T07:30:00.000000Z"])
    assert planned(date(2027, 3, 14)) is None   # 2:30 AM doesn't happen that day, so nothing was planned at it


# ---------------------------------------------------------------- through the app

@pytest.fixture
def morning(isolated_app_database, monkeypatch):
    """6:50 AM: today's 7:00 feeding has just been moved to 8:00 by a change that is in force from now."""
    db = isolated_app_database
    monkeypatch.setattr(task_engine, "now_utc", lambda: BEFORE_SEVEN)
    before = saved(window_minutes_before=0)
    _, _, records = made(before, asked(before, now=BEFORE_SEVEN, effective_from=w1.stamp(BEFORE_SEVEN), local_time="08:00"))
    state = applied(before, records)
    db.barns.insert_one({"id": BARN, "name": "Synthetic barn", "status": "active", "timezone": ZONE})
    db.horses.insert_one(copy.deepcopy(HORSE_ROW))
    db.feed_templates.insert_one(copy.deepcopy(MEAL_ROW))
    db.users.insert_many([{"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                           "email_verified": True, "account_status": "active", "role_status": "active"}
                          for uid, role in (("lead", "barn_manager"), ("groom-1", "groom"))])
    db.task_templates.insert_one(state["template"])
    db.care_instruction_selections.insert_one(state["selection"])
    db.care_instruction_versions.insert_many(list(state["versions"].values()))
    db.tasks.insert_many(state["tasks"])
    return Morning(db)


class Morning:
    def __init__(self, db):
        self.db = db
        self.headers = {"Authorization": f"Bearer {create_token('lead', 'barn_manager', BARN)}"}
        self.seven, self.eight = (self.at(when)["id"] for when in (seven(DAY), eight(DAY)))

    def at(self, when):
        [found] = self.db.tasks.find({"scheduled_at": when}).to_list(None)
        return found

    def task(self, task_id):
        return self.db.tasks.find_one({"id": task_id})

    def stands(self):
        """(status, reason) of the 7:00 and the 8:00 feeding."""
        return [(t["status"], t.get("cancel_reason")) for t in (self.task(self.seven), self.task(self.eight))]

    def record(self, client, task_id, outcome="done", key="from-the-stall", expect=200):
        made = client.post(f"/api/tasks/{task_id}/complete", headers=self.headers, json={
            "client_completion_id": key, "outcome": outcome, "notes": "Recorded at the stall"})
        assert made.status_code == expect, made.text[:300]
        return made.json()

    def withdraw(self, client, task_id, expect=200):
        gone = client.post(f"/api/tasks/{task_id}/void", headers=self.headers, json={"reason": "wrong horse"})
        assert gone.status_code == expect, gone.text[:300]

    def today(self, client):
        read = client.get("/api/tasks/today", headers=self.headers)
        assert read.status_code == 200, read.text[:300]
        return {t["id"]: t["status"] for group in read.json()["groups"].values() for t in group}

    def told(self):
        """The events of feedings that stopped or started being work, oldest first."""
        return [e["payload_snapshot"] for e in self.db.task_events.find(
            {"event_type": change.EVENT_TYPE, "task_id": self.eight}).sort("occurred_at", 1)]


REPLACED, FED = ("cancelled", change.CANCEL_REASON), ("cancelled", change.FED_REASON)
GIVEN, TO_DO = ("completed", change.CANCEL_REASON), ("scheduled", None)


def test_the_horse_is_fed_once_when_the_replaced_feeding_is_recorded(client, morning):
    """7:00 is recorded from a page read before the change: 8:00 is no longer work, until that record is withdrawn."""
    others = {t["id"]: t for t in morning.db.tasks.find({"id": {"$nin": [morning.seven, morning.eight]}})}
    assert morning.stands() == [REPLACED, TO_DO] and set(morning.today(client)) == {morning.eight}
    morning.record(client, morning.seven)
    assert morning.stands() == [GIVEN, FED] and morning.today(client) == {morning.seven: "completed"}
    assert morning.record(client, morning.seven)["deduped"] is True   # a resend says and changes nothing more
    assert morning.stands() == [GIVEN, FED]
    assert morning.told() == [{"status": "cancelled", "given_task_id": morning.seven}]
    morning.withdraw(client, morning.seven)
    assert morning.stands() == [REPLACED, TO_DO] and set(morning.today(client)) == {morning.eight}
    assert morning.told()[1:] == [{"status": "scheduled", "given_task_id": None}]
    assert {t["id"]: t for t in morning.db.tasks.find({"id": {"$in": list(others)}})} == others   # no other day's


def test_a_resend_finishes_what_a_first_try_left_undone(client, morning, monkeypatch):
    real, tries = fed._settle_once, []

    async def dies_first(*args):
        tries.append(1)
        if len(tries) in {1, 3}:
            raise RuntimeError("the server stopped here")
        return await real(*args)
    monkeypatch.setattr(fed, "_settle_once", dies_first)
    with pytest.raises(RuntimeError):
        morning.record(client, morning.seven)
    assert morning.stands() == [GIVEN, TO_DO]
    morning.record(client, morning.seven)
    assert morning.stands() == [GIVEN, FED]
    with pytest.raises(RuntimeError):
        morning.withdraw(client, morning.seven)
    assert morning.stands() == [REPLACED, FED]
    morning.withdraw(client, morning.seven, expect=404)   # nothing is left to withdraw, and the day is put right
    assert morning.stands() == [REPLACED, TO_DO]


@pytest.mark.parametrize("outcome", ["refused", "skipped"])
def test_one_that_was_not_eaten_leaves_the_days_feeding_as_work(client, morning, outcome):
    morning.record(client, morning.seven, outcome)
    assert morning.stands() == [("skipped", change.CANCEL_REASON), TO_DO]


def test_a_part_of_it_leaves_the_days_feeding_as_work(client, morning, monkeypatch):
    monkeypatch.setenv(outcomes.ENV, "true")
    morning.record(client, morning.seven, "partial")
    assert morning.stands() == [REPLACED, TO_DO]


def test_a_correction_decides_it_again_both_ways(client, morning, monkeypatch):
    monkeypatch.setenv(outcomes.ENV, "true")
    recorded = morning.record(client, morning.seven)["completion"]["id"]
    assert morning.stands() == [GIVEN, FED]
    for n, (outcome, now) in enumerate((("refused", [("skipped", change.CANCEL_REASON), TO_DO]), ("done", [GIVEN, FED]))):
        fixed = client.post(f"/api/tasks/{morning.seven}/outcome-corrections", headers=morning.headers, json={
            "client_correction_id": f"fix-number-{n}", "completion_id": recorded, "outcome": outcome, "reason": "Asked the groom"})
        assert fixed.status_code == 200, fixed.text[:300]
        assert morning.stands() == now, outcome


def test_when_both_were_recorded_both_records_stand(client, morning):
    morning.record(client, morning.eight, key="at-eight")
    morning.record(client, morning.seven)
    assert morning.stands() == [GIVEN, ("completed", None)]
    morning.withdraw(client, morning.seven)
    assert morning.stands() == [REPLACED, ("completed", None)]


def test_one_recorded_after_it_was_stood_down_keeps_its_record(client, morning):
    morning.record(client, morning.seven)
    morning.record(client, morning.eight, key="at-eight")
    assert morning.stands() == [GIVEN, ("completed", change.FED_REASON)]
    morning.withdraw(client, morning.eight)
    assert morning.stands() == [GIVEN, FED]   # the horse still had its hay at seven


@pytest.mark.parametrize("still_here", [True, False], ids=["still_here", "account_ended"])
def test_its_note_and_its_person_are_there_when_it_comes_back(client, morning, still_here):
    kept = {"notes": "Soak it first", "assignee_user_id": "groom-1"}
    morning.db.tasks.update_one({"id": morning.eight}, {"$set": kept})
    morning.record(client, morning.seven)
    assert morning.stands() == [GIVEN, FED]
    if not still_here:
        morning.db.users.update_one({"id": "groom-1"}, {"$set": {"account_status": "suspended"}})
    morning.withdraw(client, morning.seven)
    back = morning.task(morning.eight)
    assert (back["status"], back["notes"]) == ("scheduled", kept["notes"])
    assert back["assignee_user_id"] == ("groom-1" if still_here else None)


def test_it_comes_back_to_the_horse_its_template_is_on(client, morning):
    """A merge between the record and its withdrawal moved the template, and left what was cancelled by then."""
    morning.record(client, morning.seven)
    morning.db.horses.insert_one({**HORSE_ROW, "_id": "h2", "id": "horse-2"})
    morning.db.task_templates.update_one({}, {"$set": {"feed_horse_id": "horse-2", "linked_horse_ids": ["horse-2"]}})
    assert morning.task(morning.eight)["linked_horse_ids"] == [HORSE]
    morning.withdraw(client, morning.seven)
    assert morning.stands()[1] == TO_DO and morning.task(morning.eight)["linked_horse_ids"] == ["horse-2"]


def test_it_stays_off_when_the_instruction_was_ended_meanwhile(client, morning):
    morning.record(client, morning.seven)
    selection = morning.db.care_instruction_selections.find_one({})
    until = w1.stamp(BEFORE_SEVEN + timedelta(minutes=30))   # ended at 7:20
    morning.db.care_instruction_selections.update_one(
        {}, {"$set": {"intervals": [{**i, "until": min(i["until"], until)} for i in selection["intervals"]]}})
    morning.withdraw(client, morning.seven)
    assert morning.stands() == [REPLACED, FED]


def test_a_change_being_saved_now_and_this_cannot_both_go_by_the_day_as_it_was(client, morning, monkeypatch):
    """Every change writes its template, and so does this: whichever is second starts again from what the first left."""
    real, refused = fed.decide, []

    def meanwhile(*args):
        with morning.db.client.start_session() as session, pytest.raises(OperationFailure) as error:
            with session.start_transaction():
                morning.db.task_templates.update_one({}, {"$set": {"updated_at": "now"}}, session=session)
        refused.append(error.value.code)
        return real(*args)
    monkeypatch.setattr(fed, "decide", meanwhile)
    morning.record(client, morning.seven)
    assert refused == [112] and morning.stands() == [GIVEN, FED]   # 112: a write conflict


def test_any_other_task_is_recorded_and_withdrawn_as_before(client, morning, monkeypatch):
    async def never(*args):
        raise AssertionError("only a feeding a hay change took off the plan is looked at")
    monkeypatch.setattr(fed, "_settle_once", never)
    plain = {"id": "plain", "tenant_id": "default", "barn_id": BARN, "title": "Grain", "category": "feed",
             "status": "scheduled", "scheduled_at": seven(DAY), "linked_horse_ids": [HORSE], "priority": "standard"}
    morning.db.tasks.insert_one(dict(plain, _id="plain"))
    for task_id in ("plain", morning.eight):
        morning.record(client, task_id, key=f"done-{task_id}")
        assert morning.task(task_id)["status"] == "completed"
        morning.withdraw(client, task_id)
        assert morning.task(task_id)["status"] != "completed"
