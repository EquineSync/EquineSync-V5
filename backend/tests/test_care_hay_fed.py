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


def _picked(rows, planned="eight", elsewhere=None, old=None, **more):
    """``planned``: the feeding the instruction has for the day now. ``elsewhere``: that one, moved to another day.
    ``old``: the id of the one that outlived its version. A create names no feeding: there is none yet."""
    given, steps = fed.decide(rows, OWN, planned, next((r for r in rows if r["_id"] == planned), elsewhere),
                              old=next((r for r in rows if r["_id"] == old), None), **more)
    return {**({"given": given["_id"]} if given else {}), **{how: feeding and feeding["_id"] for how, feeding in steps}}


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


WITHDRAWN = row("seven", "cancelled", change.CANCEL_REASON)


@pytest.mark.parametrize("rows,planned", [
    ([STOOD_DOWN], None), ([STOOD_DOWN, row("nine", hour=15)], "nine"),
    ([STOOD_DOWN, row("nine", "completed", hour=15)], "eight"), ([{**STOOD_DOWN, "cancel_reason": None}], "eight"),
    ([{**STOOD_DOWN, "cancel_reason": "merged_duplicate"}], "eight")],
    ids=["the_instruction_ended", "a_later_change_planned_another", "another_of_its_own_was_given", "the_barn_cancelled_it",
         "a_merge_did"])
def test_it_stays_off_when_the_day_no_longer_needs_it(rows, planned):
    assert _picked([WITHDRAWN, *rows], planned) == {}


def test_after_another_change_the_day_has_the_feeding_planned_now_and_not_the_one_stood_down():
    assert _picked([WITHDRAWN, STOOD_DOWN], "nine") == {"create": None}   # that change passed the day over: it was fed
    assert _picked([WITHDRAWN, STOOD_DOWN], "seven") == {"back": "seven"}   # its own time again
    replaced = {**STOOD_DOWN, "cancel_reason": change.CANCEL_REASON}
    assert _picked([WITHDRAWN, replaced], "eight") == {"back": "eight"}


@pytest.mark.parametrize("planned", ["seven", "nine"])
def test_beside_one_a_person_moved_here_nothing_is_added(planned):
    """A change plans nothing on a day that has another day's feeding, so neither does this."""
    assert _picked([WITHDRAWN, STOOD_DOWN, row("the-27ths", hour=20)], planned) == {}
    assert _picked([WITHDRAWN, STOOD_DOWN, row("the-27ths", "cancelled", None, hour=20)], planned) != {}


def test_one_a_person_moved_to_another_day_is_not_made_twice():
    assert _picked([WITHDRAWN], "eight", elsewhere=row("eight", hour=20)) == {}
    assert _picked([WITHDRAWN], "eight", elsewhere=STOOD_DOWN) == {}


def test_nothing_is_made_at_a_time_another_feeding_holds():
    assert _picked([WITHDRAWN], "nine", taken=True) == {}


OLD = row("seven")   # recorded before the change, and its record withdrawn after it


def test_one_that_outlived_its_version_is_what_the_change_would_have_made_of_it():
    assert _picked([OLD], "seven", old="seven") == {"renew": "seven"}
    assert _picked([OLD], "eight", old="seven") == {"replace": "seven", "create": None}
    assert _picked([OLD, STOOD_DOWN], "eight", old="seven") == {"replace": "seven", "back": "eight"}
    assert _picked([OLD], None, old="seven", ended=True) == {"replace": "seven"}
    assert _picked([OLD, row("the-27ths", hour=20)], "eight", old="seven") == {"replace": "seven"}
    assert _picked([OLD, row("eight", "completed", hour=14)], "eight", old="seven") == {"replace": "seven"}


def test_it_stays_while_nothing_can_take_its_place():
    """The new version has no time left that day, or its feeding can't be made: a day is not left with none."""
    assert _picked([OLD], None, old="seven") == {}
    assert _picked([OLD], "nine", old="seven", taken=True) == {}
    assert _picked([OLD], "eight", old="seven", elsewhere=row("eight", hour=20)) == {}


def test_one_given_off_the_plan_stands_it_down_like_any_other():
    given = row("eight", "completed", change.CANCEL_REASON, hour=14)
    assert _picked([OLD, given], "nine", old="seven") == {"given": "eight", "down": "seven"}


def _outlived(until="2026-12-26T12:00:00.000000Z", **more):
    """7:00 AM's feeding, its window open from 6:30, of a version replaced at 6:00."""
    feeding = {**row("seven"), "instruction_version_id": "v1", "window_start": "2026-12-26T12:30:00.000000Z", **more}
    intervals = [{"from": "2026-12-25T06:00:00.000000Z", "until": until, "version_id": "v1"}] if until else []
    return fed.outlived(feeding, intervals + [{"from": until or seven(25), "until": seven(30), "version_id": "v2"}],
                        {"v1": seven(DAY), "v2": eight(DAY)})


def test_which_feedings_outlived_their_version():
    assert _outlived() and _outlived(until=None)   # None: the change began before that version did
    assert all(_outlived(status=status) for status in fed.WAITING)
    assert not _outlived(until="2026-12-26T12:30:00.000000Z")   # its window was open by then, so the change left it
    assert not _outlived(until=seven(30))   # still its version's
    assert not _outlived(instruction_version_id="v2") and not _outlived(instruction_version_id="unknown")
    assert not _outlived(scheduled_at=eight(DAY))   # a person moved it
    assert not _outlived(status="in_progress") and not _outlived(status="completed")
    assert not _outlived(status="cancelled", cancel_reason=change.CANCEL_REASON)
    assert not _outlived(window_start=None)


def test_the_newest_version_with_a_time_that_day_is_the_one_planned():
    def between(start, end, name):
        return {"from": f"2026-12-26T{start}:00:00.000000Z", "until": f"2026-12-26T{end}:00:00.000000Z", "version_id": name}
    times = {"v1": seven(DAY), "v2": eight(DAY), "v3": "2026-12-26T15:00:00.000000Z", "never": None}
    early, middle, late = between(10, 13, "v1"), between(13, 15, "v2"), between(15, 20, "v3")
    assert fed.planned_now([early], times) is None   # it ended as its own time came
    assert fed.planned_now([early, middle], times) == "v2"
    assert fed.planned_now([late, middle, early], times) == "v3"
    assert fed.planned_now([middle, {**late, "version_id": "never"}], times) == "v2"
    assert fed.planned_now([between(14, 15, "v2")], times) == "v2"
    assert fed.planned_now([], times) is None


def test_a_versions_time_that_day_is_its_own_clocks_whatever_they_do():
    from datetime import date
    version = {"zone": ZONE, "local_time": "02:30"}
    assert fed._planned_at(version, date(2027, 3, 13)) == "2027-03-13T08:30:00.000000Z"
    assert fed._planned_at(version, date(2027, 3, 15)) == "2027-03-15T07:30:00.000000Z"
    assert fed._planned_at(version, date(2027, 3, 14)) is None   # 2:30 AM doesn't happen that day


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
        found = list(self.db.tasks.find({"scheduled_at": when}))
        assert len(found) == 1, f"{len(found)} feedings at {when}"
        return found[0]

    def task(self, task_id):
        return self.db.tasks.find_one({"id": task_id})

    def stands(self):
        """(status, reason) of the 7:00 and the 8:00 feeding."""
        return [(t["status"], t.get("cancel_reason")) for t in (self.task(self.seven), self.task(self.eight))]

    def change_again(self, **asks):
        """Five minutes on, another change is saved, by the same writer and from what is stored now."""
        now, done = BEFORE_SEVEN + timedelta(minutes=5), list(self.db.task_completions.find({}))
        state = {"template": self.db.task_templates.find_one({}), "selection": self.db.care_instruction_selections.find_one({}),
                 "versions": {v["id"]: v for v in self.db.care_instruction_versions.find({})},
                 "tasks": list(self.db.tasks.find({})), "live": {c["task_id"] for c in done if not c.get("voided")},
                 "recorded": {c["task_id"] for c in done}, "can_act": set(), "meal": copy.deepcopy(MEAL_ROW),
                 "horse": copy.deepcopy(HORSE_ROW)}
        _, _, records = made(state, asked(state, now=now, **{"effective_from": w1.stamp(now), **asks}), request_id="r-2")
        for _, collection, *rows in records:
            if collection in {"tasks", "task_templates", "care_instruction_selections", "care_instruction_versions"}:
                self.db[collection].replace_one({"_id": rows[-1]["_id"]}, rows[-1], upsert=True)

    def record(self, client, task_id, outcome="done", key="from-the-stall", expect=200):
        made = client.post(f"/api/tasks/{task_id}/complete", headers=self.headers, json={
            "client_completion_id": key, "outcome": outcome, "notes": "Recorded at the stall"})
        assert made.status_code == expect, made.text[:300]
        return made.json()

    def withdraw(self, client, task_id, expect=200):
        gone = client.post(f"/api/tasks/{task_id}/void", headers=self.headers, json={"reason": "wrong horse"})
        assert gone.status_code == expect, gone.text[:300]
        return gone.json()

    def today(self, client):
        """That day's feedings as Today lists them. The day before's was never recorded, so it is listed as overdue."""
        read = client.get("/api/tasks/today", headers=self.headers)
        assert read.status_code == 200, read.text[:300]
        return {t["id"]: t["status"] for group in read.json()["groups"].values() for t in group
                if t["scheduled_at"] >= "2026-12-26"}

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


def test_a_resend_finishes_what_a_first_try_left_undone(client, morning, monkeypatch, caplog):
    real, tries = fed._settle_once, []

    async def dies_first(*args):
        tries.append(1)
        if len(tries) in {1, 3}:
            raise RuntimeError("the server stopped here")
        return await real(*args)
    monkeypatch.setattr(fed, "_settle_once", dies_first)
    with pytest.raises(RuntimeError):
        morning.record(client, morning.seven)
    assert morning.stands() == [GIVEN, TO_DO] and "were not put right" in caplog.text
    morning.record(client, morning.seven)
    assert morning.stands() == [GIVEN, FED]
    with pytest.raises(RuntimeError):
        morning.withdraw(client, morning.seven)
    assert morning.stands() == [REPLACED, FED]
    assert morning.withdraw(client, morning.seven)["voided_completion_id"]   # the day is put right, so it went through
    assert morning.stands() == [REPLACED, TO_DO]
    morning.withdraw(client, morning.seven, expect=404)   # and now nothing is left to do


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


@pytest.mark.parametrize("outcome", ["done", "refused", "skipped", "partial"])
def test_its_own_record_withdrawn_after_the_other_was_given_makes_no_second_feeding(client, morning, monkeypatch, outcome):
    """8:00 is recorded, then 7:00 from the old page. Tidying up the 8:00 record leaves a horse that had its hay."""
    monkeypatch.setenv(outcomes.ENV, "true")
    morning.record(client, morning.eight, outcome, key="at-eight")
    morning.record(client, morning.seven)
    assert morning.stands()[0] == GIVEN and morning.stands()[1][1] is None
    morning.withdraw(client, morning.eight)
    assert morning.stands() == [GIVEN, FED] and morning.today(client) == {morning.seven: "completed"}
    morning.withdraw(client, morning.seven)
    assert morning.stands() == [REPLACED, TO_DO]


@pytest.mark.parametrize("hour,utc_hour", [("08:00", 14), ("09:00", 15), ("07:00", 13)],
                         ids=["new_hay_at_eight", "nine", "back_to_seven"])
def test_after_another_change_the_day_has_that_changes_hay_at_its_time(client, morning, hour, utc_hour):
    """The change found the day already fed and planned nothing on it. With the record gone, the horse gets the hay it
    is on now, never the 4 lb of the version between."""
    morning.db.tasks.update_one({"id": morning.eight}, {"$set": {"notes": "Soak it first"}})
    morning.record(client, morning.seven)
    morning.change_again(local_time=hour, hay_type="Orchard", hay_lbs=1.5)
    assert morning.stands() == [GIVEN, FED] and morning.today(client) == {morning.seven: "completed"}
    morning.withdraw(client, morning.seven)
    due = morning.at(f"2026-12-26T{utc_hour}:00:00.000000Z")
    newest = morning.db.care_instruction_selections.find_one({})["intervals"][-1]["version_id"]
    tomorrow = morning.at(f"2026-12-27T{utc_hour}:00:00.000000Z")
    assert set(morning.today(client)) == {due["id"]}
    assert (due["status"], due.get("cancel_reason"), due["instruction_version_id"]) == ("scheduled", None, newest)
    assert "superseded_by_version_id" not in due and due["linked_horse_ids"] == [HORSE]
    assert due["payload"] == tomorrow["payload"] and (due["payload"]["hay_type"], due["payload"]["hay_lbs"]) == ("Orchard", 1.5)
    assert [w1.utc(due[k]) + timedelta(days=1) for k in ("window_start", "window_end")] == [
        w1.utc(tomorrow[k]) for k in ("window_start", "window_end")]
    assert due["notes"] == ("Soak it first" if utc_hour == 14 else None)
    told = [e for e in morning.db.task_events.find({"task_id": due["id"], "actor_user_id": "lead"})
            if e["event_type"] == "task.created" or e["payload_snapshot"].get("status") == "scheduled"]
    assert [e["event_type"] for e in told] == ["task.created" if utc_hour == 15 else change.EVENT_TYPE]


@pytest.mark.parametrize("then,utc_hour", [
    ({"local_time": "08:00"}, 14), ({"local_time": "09:00"}, 15), ({"ends": True}, None)],
    ids=["new_hay_at_eight", "nine", "ended"])
def test_one_recorded_before_a_change_and_withdrawn_after_it_never_brings_the_old_hay_back(client, morning, then, utc_hour):
    """Tomorrow's 8:00 is recorded today by mistake, so a change from tomorrow leaves it as it is. Once the record is
    withdrawn, tomorrow has what that change planned for every other day."""
    early = morning.at(eight(27))["id"]
    morning.record(client, early)
    new = {} if "ends" in then else {"hay_type": "Orchard", "hay_lbs": 1.5}
    morning.change_again(**then, **new, effective_from="2026-12-27T06:00:00.000000Z")
    assert morning.task(early)["status"] == "completed" and morning.task(early).get("cancel_reason") is None
    morning.withdraw(client, early)
    on = [t for t in morning.db.tasks.find({"scheduled_at": {"$gte": "2026-12-27", "$lt": "2026-12-28"}})
          if t["status"] != "cancelled"]
    assert [t["scheduled_at"] for t in on] == ([f"2026-12-27T{utc_hour}:00:00.000000Z"] if utc_hour else [])
    if utc_hour:
        assert on[0]["payload"] == morning.at(f"2026-12-28T{utc_hour}:00:00.000000Z")["payload"]
    if utc_hour != 14:
        assert morning.task(early)["cancel_reason"] == (change.CANCEL_REASON if utc_hour else change.END_REASON)
        assert ("superseded_by_version_id" in morning.task(early)) == bool(utc_hour)
    stands = list(morning.db.tasks.find({}))
    morning.withdraw(client, early, expect=404)
    assert list(morning.db.tasks.find({})) == stands


def _stored_and_no_more(client, morning, monkeypatch, task_id):
    """The server stops after storing the record and before marking the feeding done."""
    async def stops(*args):
        raise RuntimeError("the server stopped here")
    with monkeypatch.context() as patched:
        patched.setattr(task_engine.TaskEngine, "_record_task_evidence", stops)
        with pytest.raises(RuntimeError):
            morning.record(client, task_id)


def test_a_record_that_stands_counts_before_its_feeding_says_so(client, morning, monkeypatch):
    _stored_and_no_more(client, morning, monkeypatch, morning.seven)
    assert morning.stands() == [REPLACED, TO_DO]
    assert morning.record(client, morning.seven)["deduped"] is True
    assert morning.stands()[1] == FED and morning.today(client) == {}
    morning.withdraw(client, morning.seven)
    assert morning.stands() == [REPLACED, TO_DO]


def test_one_whose_record_stands_is_never_replaced(client, morning, monkeypatch):
    """It still reads as work, but the horse had it: a resend after the change must not plan another."""
    early = morning.at(eight(27))["id"]
    _stored_and_no_more(client, morning, monkeypatch, early)
    morning.change_again(local_time="09:00", hay_type="Orchard", hay_lbs=1.5, effective_from="2026-12-27T06:00:00.000000Z")
    before = list(morning.db.tasks.find({}))
    assert morning.record(client, early)["deduped"] is True
    assert list(morning.db.tasks.find({})) == before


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

    def meanwhile(*args, **more):
        with morning.db.client.start_session() as session, pytest.raises(OperationFailure) as error:
            with session.start_transaction():
                morning.db.task_templates.update_one({}, {"$set": {"updated_at": "now"}}, session=session)
        refused.append(error.value.code)
        return real(*args, **more)
    monkeypatch.setattr(fed, "decide", meanwhile)
    morning.record(client, morning.seven)
    assert refused == [112] and morning.stands() == [GIVEN, FED]   # 112: a write conflict


def test_any_other_task_is_recorded_and_withdrawn_as_before(client, morning, monkeypatch):
    """Nothing is looked at for another task, nor when a feeding on the plan is recorded. Withdrawing one is, and
    changes nothing: its version is the one in force."""
    plain = {"id": "plain", "tenant_id": "default", "barn_id": BARN, "title": "Grain", "category": "feed",
             "status": "scheduled", "scheduled_at": seven(DAY), "linked_horse_ids": [HORSE], "priority": "standard"}
    morning.db.tasks.insert_one(dict(plain, _id="plain"))
    real, looked = fed._settle_once, []

    async def seen(db, scope, task_id, *rest):
        looked.append((task_id, await real(db, scope, task_id, *rest)))
        return looked[-1][1]
    monkeypatch.setattr(fed, "_settle_once", seen)
    for task_id in ("plain", morning.eight):
        morning.record(client, task_id, key=f"done-{task_id}")
        assert morning.task(task_id)["status"] == "completed" and looked == []
    for task_id in ("plain", morning.eight):
        morning.withdraw(client, task_id)
        assert morning.task(task_id)["status"] in fed.WAITING
    assert looked == [(morning.eight, False)] and morning.told() == []
