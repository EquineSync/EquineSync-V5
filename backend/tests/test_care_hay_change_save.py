"""Changing and ending a horse's hay instruction, saved (FF-08-R003, FF-08-R004): on a real replica set.

Each scenario previews the change, sends the command the preview returned with the reason a person typed, and reads it
back, through the routes, Identity's real A1 policy, a real transaction and the real unique indexes. What the plan and
its records hold case by case is in test_care_hay_change.py.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from core import care_authority_policies as policies
from core import care_hay_change as change
from core import care_hay_change_paths as paths
from core import care_hay_notices as notices
from core import care_instruction_reviews as reviews
from core import care_instruction_versions as w1
from core import care_w1_activation as activation
from core import editor_commands as commands
from core import care_lifecycle, feed_schedule, in_app_notices, turnout_approvals
from core.care_task_outcomes import PROGRESS_FIELD
from tests.test_care_hay_change import _relisted
from tests.test_care_w1_activation import (  # noqa: F401  (the fixture opens the writer and restores the registries)
    BARN, GROOM, HORSE, LEAD, MEAL, PRODUCER_INPUT, _activate, _restore_registries, _run, _sha, _shipped)

ZONE = "America/Chicago"
READ = f"/api/care/w1/horses/{HORSE}/instructions"
CHANGE = "/api/editor-commands/care_hay_assignment/change"
KEPT = ("tasks", "task_events", "task_templates", "care_assignment_proofs", "care_instruction_versions",
        "care_instruction_selections", "care_hay_owner_notices", "audit_log", "notifications")


def _day(ahead, zone=ZONE):
    return str(datetime.now(ZoneInfo(zone)).date() + timedelta(days=ahead))


async def _send(call, user, command, request_id, reason="Losing weight", **data):
    return await call(user, "POST", f"/api/editor-commands/{command['adapter']}/{command['action']}", json={
        "request_id": request_id, "base_version": command["base_version"], "context": command["context"],
        "original_scope": {"actor_id": user["id"], "barn_id": BARN},
        "data": {**command["data"], **({} if command["action"] == w1.ACTION else {"reason": reason}), **data}})


async def _started(db, call, *, first=2, last=6, time="07:00", before="30", owner=True, zone=ZONE):
    """A saved instruction, 2 lb Timothy a day, made through its own preview and command."""
    assert await _activate(db) is None
    await db.barns.insert_one({"id": BARN, "timezone": zone})
    if owner:
        await db.users.insert_one({"id": "owner-1", "role": "horse_owner", "barn_id": BARN, "full_name": "Ona Owner"})
        await db.horses.update_one({"id": HORSE}, {"$set": {"owner_id": "owner-1", "owner_ids": ["owner-1"]}})
    await db.onboarding_command_receipts.update_one({"request_id": "save-meal-am"}, {"$set": {
        "fingerprint": _sha({"data": {**PRODUCER_INPUT, "hay_lbs": 2}, "base_version": "new"})}})
    shown = (await call(LEAD, "GET", f"{READ}/{MEAL}/preview", params={
        "start": _day(first, zone), "end": _day(last, zone), "time": time, "before": before})).json()
    assert shown["can_start"] is True, shown
    saved = await _send(call, LEAD, shown["command"], "start-0001")
    assert saved.status_code == 200 and saved.json()["state"] == "completed", saved.text
    return saved.json()["result"]


async def _shown(call, user=LEAD, **asked):
    params = {"start": _day(3), **asked}
    if not params.get("ends"):
        params = {"end": _day(6), "time": "07:00", "hay_type": "Alfalfa", "hay_lbs": "3", **params}
    got = await call(user, "GET", f"{READ}/{MEAL}/change-preview", params=params)
    assert got.status_code == 200, got.text
    return got.json()


async def _tasks(db):
    return await db.tasks.find({}).sort("scheduled_at", 1).to_list(100)


async def _rows(db):
    return {c: await db[c].find({}).sort("_id", 1).to_list(1000) for c in KEPT}


async def _meal(call):
    [row] = (await call(LEAD, "GET", READ)).json()["meals"]
    return row


def test_a_change_saves_exactly_what_its_preview_showed(_require_mongo):
    async def scenario(db, call):
        first = await _started(db, call)
        before = {t["_id"]: t for t in await _tasks(db)}
        shown = await _shown(call)
        assert shown["can_change"] is True and shown["problems"] == [], shown
        assert shown["before"]["hay"] == "2 lb Timothy" and shown["after"]["hay"] == "3 lb Alfalfa"
        assert [f["what"] for f in shown["feedings"]] == ["changed"] * 4
        assert "reason" not in shown["command"]["data"]
        saved = await _send(call, LEAD, shown["command"], "change-0001")
        assert saved.status_code == 200 and saved.json()["state"] == "completed", saved.text
        result = saved.json()["result"]
        assert (result["updated"], result["cancelled"], result["created"], result["ended"]) == (4, 0, 0, False)
        after = {t["_id"]: t for t in await _tasks(db)}
        assert set(after) == set(before)   # the same feedings, updated in place
        changed = [t for t in after.values() if t["instruction_version_id"] == result["version_id"]]
        assert [t["scheduled_at"] for t in sorted(changed, key=lambda t: t["scheduled_at"])] == [
            f["scheduled_at"] for f in shown["feedings"]]
        assert {(t["payload"]["hay_type"], t["payload"]["hay_lbs"], t["status"]) for t in changed} == {
            ("Alfalfa", 3.0, "scheduled")}
        [untouched] = [t for t in after.values() if t["instruction_version_id"] == first["version_id"]]
        assert untouched == before[untouched["_id"]]
        # The history keeps both, says why, and the one before is only cut short.
        row = await _meal(call)
        assert [(v["hay"], v["change_reason"]) for v in row["scheduled"]] == [
            ("2 lb Timothy", None), ("3 lb Alfalfa", "Losing weight")]
        assert row["scheduled"][0]["effective_until"] == row["scheduled"][1]["effective_from"]
        old = await db.care_instruction_versions.find_one({"id": first["version_id"]})
        assert old["effective_until"] == shown["after"]["effective_until"] and "reason" not in old
        [audit] = await db.audit_log.find({"action": policies.CHANGED}).to_list(5)
        assert audit["metadata"]["reason"] == "Losing weight" and audit["actor_user_id"] == "lead"
        assert (await db.feed_templates.find_one({"id": MEAL}))["hay_type"] == "Timothy"   # shared with other horses
        # Sent again, it is the same save and nothing more; its receipt reads it back.
        rows = await _rows(db)
        again = await _send(call, LEAD, shown["command"], "change-0001")
        assert again.json() == saved.json() and await _rows(db) == rows
        receipt = await call(LEAD, "GET", f"{CHANGE}/change-0001",
                             params={"original_actor_id": "lead", "original_barn_id": BARN})
        assert receipt.status_code == 200 and receipt.json() == saved.json()
        assert (await _send(call, LEAD, shown["command"], "change-0001", reason="Another")).status_code == 409
    _run(scenario)


def test_the_owner_side_is_told_what_changed_and_when_it_ends(_require_mongo):
    async def scenario(db, call):
        await _started(db, call)
        assert (await _send(call, LEAD, (await _shown(call))["command"], "change-0001")).json()["state"] == "completed"
        ended = await _send(call, LEAD, (await _shown(call, ends=True, start=_day(5)))["command"], "end-00001")
        assert ended.json()["state"] == "completed", ended.text
        told = await db.notifications.find({"user_id": "owner-1"}).sort("created_at", 1).to_list(10)
        assert [n["title"] for n in told] == ["Hay Instruction Set", "Hay Instruction Changed", "Hay Instruction Ended"]
        assert "Before: 2 lb Timothy" in told[1]["summary"] and ": 3 lb Alfalfa at 7:00 AM." in told[1]["summary"]
        assert "Now:" not in told[1]["summary"]   # it starts later
        assert "Before: 3 lb Alfalfa" in told[2]["summary"] and "no hay instruction" in told[2]["summary"]
        assert all("Losing weight" not in n["summary"] for n in told)
        assert await db.care_hay_owner_notices.count_documents({"state": "owed"}) == 0
    _run(scenario)


# ---------------------------------------------------------------- the staff's review of it (FF-08-R005)

def _reviews(monkeypatch, on=True):
    monkeypatch.setenv(reviews.ENV, "true" if on else "false")


async def _given_to_the_groom(db):
    await db.tasks.update_many({}, {"$set": {"assignee_user_id": "groom"}})


async def _asked(db):
    """Each change staff were asked to review: (source, urgent, reason), oldest first, and who was asked of each."""
    changes = await db.care_instruction_changes.find({}).sort("version", 1).to_list(20)
    needs = await db.care_instruction_reviews.find({}).to_list(100)
    return [(c["source"], c["urgent"], c["reason"]) for c in changes], [
        sorted(n["worker_id"] for n in needs if n["change_id"] == c["id"]) for c in changes]


async def _held(db, task_id):
    """Whether the groom is kept from recording this feeding as done until they have reviewed."""
    task = await db.tasks.find_one({"_id": task_id})
    try:
        await reviews.require_reviewed(db, GROOM, BARN, [HORSE], "done", None, task)
    except Exception as refused:
        assert getattr(refused, "detail", {}).get("code") == "instruction_review_required", refused
        return True
    return False


def test_each_save_asks_the_horses_staff_once_to_review_it(_require_mongo, monkeypatch):
    """The first save's feedings are given to nobody yet, so whether it asks the groom is that rule's own answer."""
    async def scenario(db, call):
        _reviews(monkeypatch)
        await _started(db, call)
        await _given_to_the_groom(db)
        change_, end = [(await _shown(call))["command"], "change-0001"], None
        for _ in range(2):   # sent twice
            assert (await _send(call, LEAD, *change_)).json()["state"] == "completed"
        end = (await _shown(call, ends=True, start=_day(5)))["command"]
        assert (await _send(call, LEAD, end, "end-00001", reason="Sold", urgent=True)).json()["state"] == "completed"
        await _meal(call)
        await asyncio.gather(*(notices.settle_for_horse(db, barn_id=BARN, horse_id=HORSE) for _ in range(3)))
        assert await _asked(db) == ([("hay_instruction", False, None), ("hay_instruction", False, "Losing weight"),
                                     ("hay_instruction", True, "Sold")],
                                    [["groom"] if reviews.UNASSIGNED_ASKS_ON_EVERY_SAVE else [], ["groom"], ["groom"]])
        rows = await db.care_hay_owner_notices.find({}).to_list(10)
        assert {r["review"] for r in rows} == {"written"} and {
            c["source_id"] for c in await db.care_instruction_changes.find({}).to_list(10)} == {r["_id"] for r in rows}
    _run(scenario)


@pytest.mark.parametrize("urgent", [True, False], ids=["urgent", "not_urgent"])
def test_an_urgent_change_holds_a_feeding_left_on_the_old_hay_until_its_worker_has_read_it(
        _require_mongo, monkeypatch, urgent):
    """The first feeding opened before the change, so it stays with the hay it was opened with. In a zone whose clocks
    never change, as in the test of that."""
    async def scenario(db, call):
        _reviews(monkeypatch)
        zone = "America/Phoenix"
        moment = datetime.now(ZoneInfo(zone)) - timedelta(minutes=2)
        first, last = [str(moment.date() + timedelta(days=n)) for n in (1, 4)]
        at = f"{moment:%H:%M}"
        await _started(db, call, first=(moment.date() + timedelta(days=1) - datetime.now(ZoneInfo(zone)).date()).days,
                       last=4, time=at, before="1440", zone=zone)
        await _given_to_the_groom(db)
        opened = (await _tasks(db))[0]
        shown = await _shown(call, start=first, end=last, time=at, before="30")
        saved = await _send(call, LEAD, shown["command"], "change-0001", urgent=urgent)
        assert saved.json()["state"] == "completed", saved.text
        assert (await db.tasks.find_one({"_id": opened["_id"]}))["instruction_version_id"] == opened[
            "instruction_version_id"]
        assert await _held(db, opened["_id"]) is urgent
        current = await db.care_instruction_changes.find_one({}, sort=[("version", -1)])
        await reviews.review(db, GROOM, BARN, HORSE, current["version"])
        assert await _held(db, opened["_id"]) is False
    _run(scenario)


@pytest.mark.parametrize("assigned", ["to_the_groom", "to_nobody"])
def test_an_urgent_end_holds_who_could_record_a_feeding_it_took_off(_require_mongo, monkeypatch, assigned):
    """No feeding is left on the plan. One can be recorded all the same, from a page opened earlier."""
    async def scenario(db, call):
        _reviews(monkeypatch)
        await _started(db, call)
        if assigned == "to_the_groom":
            await _given_to_the_groom(db)
        end = (await _shown(call, ends=True, start=_day(2)))["command"]
        assert (await _send(call, LEAD, end, "end-00001", reason="Colic", urgent=True)).json()["state"] == "completed"
        gone = await _tasks(db)
        assert {t["status"] for t in gone} == {"cancelled"}
        assert (await _asked(db))[1][-1] == ["groom"] and await _held(db, gone[0]["_id"]) is True
        current = await db.care_instruction_changes.find_one({}, sort=[("version", -1)])
        await reviews.review(db, GROOM, BARN, HORSE, current["version"])
        assert await _held(db, gone[0]["_id"]) is False
    _run(scenario)


def test_with_reviews_off_a_save_works_and_asks_nobody(_require_mongo, monkeypatch):
    async def scenario(db, call):
        _reviews(monkeypatch, on=False)
        await _started(db, call)
        await _given_to_the_groom(db)
        saved = await _send(call, LEAD, (await _shown(call))["command"], "change-0001", urgent=True)
        assert saved.json()["state"] == "completed", saved.text
        _reviews(monkeypatch)   # switched on later, it asks nobody about what was saved before
        await _meal(call)
        assert await _asked(db) == ([], [])
        assert {r["review"] for r in await db.care_hay_owner_notices.find({}).to_list(10)} == {"not_asked"}
    _run(scenario)


@pytest.mark.parametrize("stops", ["before_it_is_recorded", "before_anyone_is_asked"])
def test_a_review_that_stopped_on_the_way_is_finished_at_the_next_read_and_the_save_stands(
        _require_mongo, monkeypatch, stops):
    async def scenario(db, call):
        await db.users.insert_one({"id": "manager", "role": "barn_manager", "barn_id": BARN, "account_status": "active"})
        _reviews(monkeypatch, on=False)
        await _started(db, call)
        await _given_to_the_groom(db)
        _reviews(monkeypatch)
        command = (await _shown(call))["command"]

        async def stopped(*args, **more):
            raise RuntimeError("the server stopped here")
        with monkeypatch.context() as patched:
            if stops == "before_it_is_recorded":
                patched.setattr(reviews, "record_change", stopped)
            else:   # nobody is asked, and management is not told
                patched.setattr(reviews, "_close_earlier_stay", stopped)
                patched.setattr(reviews, "_tell_managers", stopped)
            saved = await _send(call, LEAD, command, "change-0001", urgent=True)
        assert saved.json()["state"] == "completed", saved.text
        [owed] = await db.care_hay_owner_notices.find({"review": "owed"}).to_list(10)
        assert owed["state"] == "written"   # the owners are told all the same
        assert await db.care_instruction_reviews.count_documents({}) == 0
        for _ in range(2):
            await _meal(call)
            assert await _asked(db) == ([("hay_instruction", True, "Losing weight")], [["groom"]])
        assert await db.care_hay_owner_notices.count_documents({"review": "owed"}) == 0
        told = await db.notifications.find({"category": reviews.NOTICE_CATEGORY}).to_list(20)
        assert sorted((n["user_id"], n["event_type"].split(".")[1]) for n in told) == [
            ("groom", "review_needed"), ("manager", "urgent_change")]
    _run(scenario)


@pytest.mark.parametrize("finishes", ["the_next_read", "the_sweep"])
@pytest.mark.parametrize("untold", ["groom", "manager"])
def test_someone_whose_review_notice_was_not_written_is_told_at_the_next_try(
        _require_mongo, monkeypatch, untold, finishes):
    """The change is recorded and the groom's review open. Only one person's notice was lost, and nobody is told twice."""
    async def scenario(db, call):
        await db.users.insert_one({"id": "manager", "role": "barn_manager", "barn_id": BARN, "account_status": "active"})
        _reviews(monkeypatch, on=False)
        await _started(db, call)
        await _given_to_the_groom(db)
        _reviews(monkeypatch)
        write = in_app_notices.insert_one

        async def loses_one(db_, row, *args, **more):
            if row["user_id"] == untold and row.get("category") == reviews.NOTICE_CATEGORY:
                raise RuntimeError("the notice could not be written")
            return await write(db_, row, *args, **more)

        async def told():
            return sorted([n["user_id"] for n in await db.notifications.find(
                {"category": reviews.NOTICE_CATEGORY}).to_list(20)])
        with monkeypatch.context() as patched:
            patched.setattr(in_app_notices, "insert_one", loses_one)
            saved = await _send(call, LEAD, (await _shown(call))["command"], "change-0001", urgent=True)
        assert saved.json()["state"] == "completed", saved.text
        assert await _asked(db) == ([("hay_instruction", True, "Losing weight")], [["groom"]])
        assert await told() == [w for w in ("groom", "manager") if w != untold]
        assert await db.care_hay_owner_notices.count_documents({"review": "owed"}) == 1
        for _ in range(2):
            if finishes == "the_sweep":
                await care_lifecycle.sweep_missed_care(db, tenant_id="default")
            else:
                await _meal(call)
            assert await told() == ["groom", "manager"]
            assert await db.care_hay_owner_notices.count_documents({"review": "owed"}) == 0
    _run(scenario)


def test_two_saves_are_asked_about_in_the_order_they_were_made(_require_mongo, monkeypatch):
    """The first one's review was not recorded at all. Asked about last, it would be the horse's current version."""
    async def scenario(db, call):
        _reviews(monkeypatch, on=False)
        await _started(db, call)
        await _given_to_the_groom(db)
        _reviews(monkeypatch)

        async def stopped(*args, **more):
            raise RuntimeError("the server stopped here")
        with monkeypatch.context() as patched:
            patched.setattr(reviews, "record_change", stopped)
            await _send(call, LEAD, (await _shown(call))["command"], "change-0001")
        with monkeypatch.context() as patched:   # and the screen is not read in between
            patched.setattr(notices, "settle_for_horse", lambda *a, **k: asyncio.sleep(0))
            again = (await _shown(call, hay_lbs="4"))["command"]
        await _send(call, LEAD, again, "change-0002", reason="Gaining again")
        assert [why for _, _, why in (await _asked(db))[0]] == ["Losing weight", "Gaining again"]
    _run(scenario)


def test_two_tries_at_once_ask_the_staff_once(_require_mongo, monkeypatch):
    """The second try runs whole between the first one's look for the change and its record of it."""
    async def scenario(db, call):
        _reviews(monkeypatch, on=False)
        await _started(db, call)
        await _given_to_the_groom(db)
        _reviews(monkeypatch)
        record, tries = reviews.record_change, []

        async def overtaken(db_, **change_):
            tries.append(change_["source_id"])
            if len(tries) == 1:
                await reviews.record_once(db_, **change_)
            return await record(db_, **change_)
        with monkeypatch.context() as patched:
            patched.setattr(reviews, "record_change", overtaken)
            saved = await _send(call, LEAD, (await _shown(call))["command"], "change-0001", urgent=True)
        assert saved.json()["state"] == "completed" and len(tries) == 2, (saved.text, tries)
        assert await _asked(db) == ([("hay_instruction", True, "Losing weight")], [["groom"]])
        assert await db.care_hay_owner_notices.count_documents({"review": "written"}) == 1
        await _meal(call)
        assert len(tries) == 2 and len((await _asked(db))[0]) == 1
    _run(scenario)


def test_a_review_finished_after_a_later_change_still_holds_for_the_urgent_one(_require_mongo, monkeypatch):
    """The urgent change was recorded and nobody asked yet; a routine one is then saved. The groom is held for the
    urgent one they never read, as they would be had it finished at once."""
    async def scenario(db, call):
        _reviews(monkeypatch, on=False)
        await _started(db, call)
        await _given_to_the_groom(db)
        _reviews(monkeypatch)

        async def stopped(*args, **more):
            raise RuntimeError("the server stopped here")
        with monkeypatch.context() as patched:
            patched.setattr(reviews, "_close_earlier_stay", stopped)
            await _send(call, LEAD, (await _shown(call))["command"], "change-0001", urgent=True)
        with monkeypatch.context() as patched:   # and the screen is not read in between
            patched.setattr(notices, "settle_for_horse", lambda *a, **k: asyncio.sleep(0))
            again = (await _shown(call, hay_lbs="4"))["command"]
        assert (await _send(call, LEAD, again, "change-0002")).json()["state"] == "completed"
        await _meal(call)
        assert [u for _, u, _ in (await _asked(db))[0]] == [True, False]
        assert await _held(db, (await _tasks(db))[-1]["_id"]) is True
    _run(scenario)


def test_a_new_time_and_back_again_keeps_one_task_in_each_slot(_require_mongo):
    """The unique index holds a cancelled feeding's slot, so going back to the first time reopens those same tasks."""
    async def scenario(db, call):
        await _started(db, call)
        later = await _send(call, LEAD, (await _shown(call, time="08:00"))["command"], "change-0001")
        assert later.json()["state"] == "completed", later.text
        assert (later.json()["result"]["cancelled"], later.json()["result"]["created"]) == (4, 4)
        gone = [t for t in await _tasks(db) if t["status"] == "cancelled"]
        assert {t["superseded_by_version_id"] for t in gone} == {later.json()["result"]["version_id"]}
        shown = await _shown(call)
        assert sorted(f["what"] for f in shown["feedings"]) == ["back"] * 4 + ["cancelled"] * 4
        assert shown["before"]["local_time"] == "08:00"   # what those days would have had
        back = await _send(call, LEAD, shown["command"], "change-0002")
        assert back.json()["state"] == "completed", back.text
        tasks = await _tasks(db)
        assert len(tasks) == 9 and {t["_id"] for t in gone} == {
            t["_id"] for t in tasks if t["instruction_version_id"] == back.json()["result"]["version_id"]}
        assert [t["status"] for t in tasks].count("scheduled") == 5
    _run(scenario)


def test_a_replaced_feeding_recorded_as_given_is_that_days_hay_before_its_own_row_says_so(_require_mongo):
    """The record of a feeding is stored before its status is. A change read between the two goes by the record."""
    async def scenario(db, call):
        await _started(db, call)
        assert (await _send(call, LEAD, (await _shown(call, time="08:00"))["command"], "change-0001")).json()["state"] == "completed"
        replaced = next(t for t in await _tasks(db) if t["status"] == "cancelled")
        await db.task_completions.insert_one({"id": "done-1", "task_id": replaced["id"], "tenant_id": "default",
                                              "barn_id": BARN, "outcome": "done"})
        for outcome, planned in (("done", 3), ("partial", 3), ("refused", 4)):
            await db.task_completions.update_one({"id": "done-1"}, {"$set": {"outcome": outcome}})
            shown = await _shown(call, time="09:00")
            assert [f["what"] for f in shown["feedings"]].count("new") == planned, outcome
            of_it = [f["what"] for f in shown["feedings"] if f["scheduled_at"] == replaced["scheduled_at"]]
            assert of_it == (["kept"] if planned == 3 else []), outcome
        await db.task_completions.update_one({"id": "done-1"}, {"$set": {"outcome": "partial", PROGRESS_FIELD: True}})
        assert [f["what"] for f in (await _shown(call, time="09:00"))["feedings"]].count("new") == 4
    _run(scenario)


def test_a_feeding_that_comes_back_keeps_only_a_person_who_can_still_be_given_it(_require_mongo):
    """Given to three people, moved to 8:00, and back to 7:00: by then one account is suspended, and the horse's owner
    has removed another person from its care."""
    async def scenario(db, call):
        await _started(db, call)
        await db.users.insert_many([{"id": who, "role": "groom", "barn_id": BARN} for who in ("suspended", "removed")])
        people = ["groom", "suspended", "removed"]
        given = dict(zip([t["_id"] for t in await _tasks(db)][1:], people))
        for task_id, who in given.items():
            await db.tasks.update_one({"_id": task_id}, {"$set": {"assignee_user_id": who}})
        assert (await _send(call, LEAD, (await _shown(call, time="08:00"))["command"], "change-0001")).json()["state"] == "completed"
        await db.users.update_one({"id": "suspended"}, {"$set": {"account_status": "suspended"}})
        await db.horses.update_one({"id": HORSE}, {"$set": {"removed_custodian_user_ids": ["removed"]}})
        back = await _send(call, LEAD, (await _shown(call))["command"], "change-0002")
        assert back.json()["state"] == "completed" and back.json()["result"]["reopened"] == 4, back.text
        after = {t["_id"]: t for t in await _tasks(db)}
        assert {who: after[task_id]["assignee_user_id"] for task_id, who in given.items()} == {
            "groom": "groom", "suspended": None, "removed": None}
        assert {after[task_id]["status"] for task_id in given} == {"scheduled"}
    _run(scenario)


def test_an_end_cancels_what_is_left_and_the_meal_reads_ended(_require_mongo):
    async def scenario(db, call):
        await _started(db, call)
        shown = await _shown(call, ends=True, start=_day(0))
        assert shown["can_change"] is True and shown["after"] is None, shown
        assert [f["what"] for f in shown["feedings"]] == ["cancelled"] * 5
        saved = await _send(call, LEAD, shown["command"], "end-00001", reason="Going to pasture")
        assert saved.json()["state"] == "completed", saved.text
        assert (saved.json()["result"]["ended"], saved.json()["result"]["cancelled"]) == (True, 5)
        assert {(t["status"], t["cancel_reason"]) for t in await _tasks(db)} == {("cancelled", change.END_REASON)}
        row = await _meal(call)
        assert (row["state"], row["current"], row["scheduled"], row["open_feedings"]) == ("ended", None, [], [])
        horse = await db.horses.find_one({"id": HORSE})
        [meal] = (await feed_schedule.horse_feed_view(db, barn_id=BARN, horse=horse))["meals"]
        assert (meal["ration"], meal["on_schedule"]) == (None, False)
        again = await _shown(call, ends=True, start=_day(1))
        assert again["reason"]["code"] == "already_ended" and again["command"] is None
    _run(scenario)


def test_a_feeding_already_open_stays_with_the_hay_it_was_opened_with(_require_mongo):
    """Its window opened today, a day ahead; a change from now starts with the next one. In a zone whose clocks never
    change: a day ahead of a feeding is always 24 hours there, which is the longest a window can be open before it."""
    async def scenario(db, call):
        zone = "America/Phoenix"
        moment = datetime.now(ZoneInfo(zone)) - timedelta(minutes=2)
        first = str(moment.date() + timedelta(days=1))
        at, last = f"{moment:%H:%M}", str(moment.date() + timedelta(days=4))
        await _started(db, call, first=(moment.date() + timedelta(days=1) - datetime.now(ZoneInfo(zone)).date()).days,
                       last=4, time=at, before="1440", zone=zone)
        opened = (await _tasks(db))[0]
        assert w1.utc(opened["window_start"]) <= datetime.now(timezone.utc)
        shown = await _shown(call, start=first, end=last, time=at, before="30")
        assert shown["feedings"][0]["what"] == "kept" and {f["what"] for f in shown["feedings"][1:]} == {"changed"}
        assert (await _send(call, LEAD, shown["command"], "change-0001")).json()["state"] == "completed"
        assert await db.tasks.find_one({"_id": opened["_id"]}) == opened
    _run(scenario)


# ---------------------------------------------------------------- changed meanwhile

@pytest.mark.parametrize("meanwhile", ["another_change", "a_feeding_recorded", "a_feeding_cancelled", "a_feeding_moved",
                                       "the_horse"])
def test_what_changed_since_the_preview_is_a_conflict_and_saves_nothing(_require_mongo, meanwhile):
    async def scenario(db, call):
        await _started(db, call)
        shown = await _shown(call)
        task = (await _tasks(db))[2]
        if meanwhile == "another_change":
            other = await _shown(call, hay_type="Brome")
            assert (await _send(call, LEAD, other["command"], "change-0002")).json()["state"] == "completed"
        elif meanwhile == "a_feeding_recorded":
            await db.task_completions.insert_one({"id": "done-1", "task_id": task["id"], "tenant_id": "default",
                                                  "barn_id": BARN, "completed_by": "groom", "progress_record": True})
        elif meanwhile == "a_feeding_cancelled":
            await db.tasks.update_one({"_id": task["_id"]}, {"$set": {"status": "cancelled"}})
        elif meanwhile == "a_feeding_moved":   # to that afternoon, as the task board's own edit writes it
            await db.tasks.update_one({"_id": task["_id"]}, {"$set": {
                k: (w1.utc(task[k]) + timedelta(hours=9)).isoformat() for k in ("scheduled_at", "window_start", "window_end")}})
        else:
            await db.horses.update_one({"id": HORSE}, {"$set": {"name": "Renamed"}})
        rows = await _rows(db)
        lost = await _send(call, LEAD, shown["command"], "change-0001")
        # A feeding cancelled at the barn holds the change, which its own form says before anything is claimed.
        if meanwhile == "a_feeding_cancelled":
            assert lost.status_code == 422
            assert await db[commands.COLLECTION].count_documents({"request_id": "change-0001"}) == 0
        else:
            assert lost.status_code == 200 and lost.json() == {"state": "conflict"}, lost.text
            claim = await db[commands.COLLECTION].find_one({"request_id": "change-0001"})
            assert (claim["state"], claim["rejection_code"]) == ("rejected", activation.CHANGED_MEANWHILE)
            asked = await call(LEAD, "GET", f"{CHANGE}/change-0001",
                               params={"original_actor_id": "lead", "original_barn_id": BARN})
            assert asked.json() == {"state": "conflict"}   # and the same answer when it is asked for again
        assert await _rows(db) == rows
    _run(scenario)


def test_what_lands_between_the_plan_and_its_transaction_is_a_conflict(_require_mongo, monkeypatch):
    async def scenario(db, call):
        await _started(db, call)
        shown, task = await _shown(call), (await _tasks(db))[2]
        real = change.stage_hay_change

        async def late(database, **asked):
            await db.tasks.update_one({"_id": task["_id"]}, {"$set": {"notes": "Soak it"}})
            return await real(database, **asked)
        monkeypatch.setattr(change, "stage_hay_change", late)
        answer = await _send(call, LEAD, shown["command"], "change-0001")
        assert answer.json() == {"state": "conflict"}, answer.text
        assert await db.care_instruction_versions.count_documents({}) == 1
        assert await db.audit_log.count_documents({"action": policies.CHANGED}) == 0
    _run(scenario)


async def _half_withdrawn(db):
    """Tomorrow's feeding was recorded as given by mistake. The server stopped once that record was withdrawn, before the
    feeding, its day or any event said so."""
    task = (await _tasks(db))[0]
    await db.task_completions.insert_one({
        "id": "done-1", "task_id": task["id"], "tenant_id": "default", "barn_id": BARN, "outcome": "done", "voided": True,
        "voided_by_user_id": "groom", "voided_reason": "A mistake"})
    await db.tasks.update_one({"_id": task["_id"]}, {"$set": {"status": "completed"}})
    return task


def test_a_change_first_finishes_a_withdrawal_that_had_stopped(_require_mongo):
    """The person was shown the feeding as it was left, so that change is a conflict. The next one has it as work."""
    async def scenario(db, call):
        await _started(db, call, first=1)
        task = await _half_withdrawn(db)
        shown = await _shown(call, start=_day(1))
        assert [f["what"] for f in shown["feedings"]] == ["kept"] + ["changed"] * 5
        assert (await _send(call, LEAD, shown["command"], "change-0001")).json() == {"state": "conflict"}
        assert await db.care_instruction_versions.count_documents({}) == 1
        assert (await db.tasks.find_one({"_id": task["_id"]}))["status"] == "scheduled"
        assert await db.task_events.count_documents({"event_type": "task.voided", "task_id": task["id"]}) == 1
        shown = await _shown(call, start=_day(1))
        assert {f["what"] for f in shown["feedings"]} == {"changed"}
        assert (await _send(call, LEAD, shown["command"], "change-0002")).json()["state"] == "completed"
        assert {t["payload"]["hay_type"] for t in await _tasks(db)} == {"Alfalfa"}
    _run(scenario)


def test_a_withdrawal_that_is_not_finished_yet_holds_the_change(_require_mongo, monkeypatch):
    """It stops right after the change looked for one, or can't be finished now. The change reads that as it saves."""
    from core import care_hay_fed

    async def scenario(db, call):
        await _started(db, call, first=1)
        await _half_withdrawn(db)
        command = (await _shown(call, start=_day(1)))["command"]

        async def not_now(*args, **more):
            return [RuntimeError("it could not be finished")]
        with monkeypatch.context() as patched:
            patched.setattr(care_hay_fed, "finish_stopped", not_now)
            rows = await _rows(db)
            assert (await _send(call, LEAD, command, "change-0001")).json() == {"state": "conflict"}
            assert await _rows(db) == rows
        assert await db.care_instruction_versions.count_documents({}) == 1
    _run(scenario)


def test_a_feeding_that_opens_between_the_preview_and_the_save_is_a_conflict(_require_mongo):
    """Its window opens after the preview was read and before the save: written here, so the test need not wait for it.
    The feeding stays as it was opened, so the preview is out of date."""
    async def scenario(db, call):
        await _started(db, call)
        task = (await _tasks(db))[2]
        shown = await _shown(call)
        assert [f["what"] for f in shown["feedings"]] == ["changed"] * 4   # not open yet
        opens = w1.stamp(datetime.now(timezone.utc))
        assert w1.utc(shown["as_of"]) < w1.utc(opens)
        await db.tasks.update_one({"_id": task["_id"]}, {"$set": {"window_start": opens}})
        rows = await _rows(db)
        assert (await _send(call, LEAD, shown["command"], "change-0001")).json() == {"state": "conflict"}
        assert await _rows(db) == rows
        assert [f["what"] for f in (await _shown(call))["feedings"]] == ["changed", "kept", "changed", "changed"]
    _run(scenario)


def test_two_changes_at_once_leave_one(_require_mongo):
    async def scenario(db, call):
        await _started(db, call)
        one, two = await _shown(call), await _shown(call, hay_type="Brome")
        answers = await asyncio.gather(_send(call, LEAD, one["command"], "change-0001"),
                                       _send(call, LEAD, two["command"], "change-0002"))
        assert sorted(a.json()["state"] for a in answers) == ["completed", "conflict"], [a.text for a in answers]
        assert await db.care_instruction_versions.count_documents({}) == 2
        [selection] = await db.care_instruction_selections.find({}).to_list(5)
        assert len(selection["intervals"]) == 2
        assert await db.audit_log.count_documents({"action": policies.CHANGED}) == 1
    _run(scenario)


# ---------------------------------------------------------------- refused before anything is claimed

def test_what_the_form_can_put_right_is_refused_unclaimed(_require_mongo):
    """The command's answer is the framework's own; the sentence is the preview's, which the form reads first."""
    async def scenario(db, call):
        await _started(db, call)
        good = (await _shown(call))["command"]
        rows = await _rows(db)
        same = await _shown(call, hay_type="Timothy", hay_lbs="2", before="30")
        assert [p["message"] for p in same["problems"]] == ["Nothing would change."] and same["command"] is None
        gap = await _shown(call, start=_day(8), end=_day(9))
        assert [p["code"] for p in gap["problems"]] == ["gap"]
        terms = {"hay_type": "Timothy", "hay_lbs": 2}
        for bad in (terms, {"reason": "  "}, {"reason": "x" * 501}, {"hay_lbs": 0}, {"ends": True},
                    {"as_of": w1.stamp(datetime.now(timezone.utc) - timedelta(hours=1))}, {"grain_lbs": 1}):
            assert (await _send(call, LEAD, good, "change-0001", **bad)).status_code == 422, bad
        assert await db[commands.COLLECTION].count_documents({"action": w1.CHANGE}) == 0
        assert await _rows(db) == rows
    _run(scenario)


def test_only_management_with_the_owners_standing_permission_or_a_trainer_changes_it(_require_mongo, monkeypatch):
    async def scenario(db, call):
        await _started(db, call)
        command = (await _shown(call))["command"]
        assert (await call(GROOM, "GET", f"{READ}/{MEAL}/change-preview", params={"start": _day(3)})).status_code == 403
        assert (await _send(call, GROOM, command, "change-0001")).status_code == 403
        # Taken back after the save was let through: Identity's policy reads it again in the transaction.
        real = change.stage_hay_change

        async def taken_back(database, **asked):
            await db[turnout_approvals.AUTHORITY].insert_one({"id": "a-1", "barn_id": BARN, "horse_id": HORSE,
                                                              "granted": False})
            return await real(database, **asked)
        with monkeypatch.context() as patch:
            patch.setattr(change, "stage_hay_change", taken_back)
            assert (await _send(call, LEAD, command, "change-0001")).json() == {"state": "rejected"}
        assert await db.care_instruction_versions.count_documents({}) == 1
        # And before it is sent, the form says whose approval it needs.
        shown = await _shown(call)
        assert shown["reason"] == {"code": "owner_approval_needed", "message": paths.REQUEST_REFUSAL}
        assert shown["command"] is None and len(shown["feedings"]) == 4   # what it would do is still shown
        assert (await _send(call, LEAD, command, "change-0002")).status_code == 403
        assert await db[commands.COLLECTION].count_documents({"request_id": "change-0002"}) == 0
        # A trainer still saves directly, and the owner side is told.
        trainer = {**LEAD, "id": "trainer", "role": "trainer", "home_role": "trainer", "full_name": "Tia Trainer"}
        await db.users.insert_one({"id": "trainer", "role": "trainer", "barn_id": BARN, "full_name": "Tia Trainer",
                                   "account_status": "active"})
        saved = await _send(call, trainer, (await _shown(call, trainer))["command"], "change-0003")
        assert saved.json()["state"] == "completed", saved.text
        assert "Tia Trainer changed" in (await db.notifications.find_one({"title": "Hay Instruction Changed"}))["summary"]
    _run(scenario)


def test_an_updated_record_that_is_not_what_was_planned_from_is_refused_by_identity(_require_mongo, monkeypatch):
    """The policy reads each updated row again itself: it never takes the writer's word for what was there. So nothing
    is written first: the writer finds the row changed too, but only once it comes to it."""
    async def scenario(db, call):
        await _started(db, call)
        command = (await _shown(call))["command"]
        real = change.change_records

        def told_otherwise(*args, **kwargs):
            return _relisted([("update", r[1], {**r[2], "title": "Something else"}, {**r[3], "title": "Something else"})
                              if r[:2] == ("update", "task_templates") else r for r in real(*args, **kwargs)])
        monkeypatch.setattr(change, "change_records", told_otherwise)
        wrote = []
        for name in ("_insert_exact", "_update_exact"):
            async def noted(db, collection, *rest, _write=getattr(w1, name)):
                wrote.append(collection)
                return await _write(db, collection, *rest)
            monkeypatch.setattr(w1, name, noted)
        rows = await _rows(db)
        assert (await _send(call, LEAD, command, "change-0001")).json() == {"state": "rejected"}
        assert wrote == []
        assert await _rows(db) == rows
    _run(scenario)


def test_a_feeding_written_for_any_other_horse_holds_the_save(_require_mongo, monkeypatch):
    async def scenario(db, call):
        await _started(db, call)
        command = (await _shown(call))["command"]
        real, rows = change.change_records, await _rows(db)
        for n, horses in enumerate((["horse-2"], [HORSE, "horse-2"], [])):
            monkeypatch.setattr(change, "change_records", lambda *a, **k: [
                (*r[:3], {**r[3], "linked_horse_ids": horses}) if r[:2] == ("update", "tasks") else r for r in real(*a, **k)])
            assert (await _send(call, LEAD, command, f"change-000{n}")).json() == {"state": "rejected"}, horses
            assert await _rows(db) == rows
    _run(scenario)


def test_changes_ship_closed_and_a_closed_one_claims_nothing(_require_mongo, monkeypatch):
    async def scenario(db, call):
        assert _shipped().CREATE_OPEN is False
        await _started(db, call)
        command = (await _shown(call))["command"]
        rows = await _rows(db)
        monkeypatch.setattr(activation, "CREATE_OPEN", False)
        refused = await _send(call, LEAD, command, "change-0001")
        assert refused.status_code == 404 and refused.json()["detail"]["code"] == "editor_operation_unavailable"
        assert await db[commands.COLLECTION].count_documents({"action": w1.CHANGE}) == 0 and await _rows(db) == rows
        shown = await _shown(call)
        assert shown["reason"]["code"] == "create_not_open" and shown["command"] is None
    _run(scenario)


def test_the_lookups_have_their_indexes(_require_mongo):
    async def scenario(db, call):
        assert await activation.install_indexes(db, activation.LOOKUPS) == []
        found = (await db.onboarding_command_receipts.index_information()).get("care_w1_meal_receipt_lookup")
        assert found and not found.get("unique")   # two saves of one meal are for the reader to tell apart, never refused here
        found = (await db.care_assignment_proofs.index_information()).get("care_w1_instruction_proofs_lookup")
        assert found and found["key"] == [("barn_id", 1), (w1.MARKER, 1)] and not found.get("unique")
        found = (await db.task_events.index_information()).get("care_w1_task_events_lookup")
        assert found and found["key"] == [("task_id", 1), ("event_type", 1)] and not found.get("unique")
        found = (await db.care_hay_owner_notices.index_information()).get("care_w1_reviews_owed_lookup")
        assert found and found["partialFilterExpression"] == {"review": "owed"} and not found.get("unique")
    _run(scenario)
