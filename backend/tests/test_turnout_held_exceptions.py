"""FF-09-R004 PR 1: a horse held inside for one turnout, with its reason and a direct manager contact.

Behind CARE_TURNOUT_EXCEPTIONS_ENABLED. With it on, the server checks each horse's result on a turnout record:
every horse on the task once, moved with its gear outcome or held inside with a typed reason, and the record's
outcome matching what happened. A held horse is never moved, and the standing plan is not touched. A contact with a
manager can be kept on the record while Need help is off. Real MongoDB; no providers.
"""
from copy import deepcopy
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import FastAPI, HTTPException

from core import care_help, recovery_turnout
from task_engine import build_router as task_router
from test_turnout_truth import run

pytestmark = pytest.mark.requires_mongo

SWITCH = "CARE_TURNOUT_EXCEPTIONS_ENABLED"
EXPLAINED = {"determination": "Juniper's fly mask is not in the tack room",
             "action_taken": "Kept Juniper in her stall",
             "reason": "The required fly mask is missing"}
CONTACT = {"method": "phone", "contacted_name": "Sam Manager", "contacted_at": "2026-10-19T17:58:00+00:00",
           "outcome": "Sam said keep her in until the mask is found"}
HELD = {"horse_id": "juniper", "moved": False, "held": True, "held_reason": "missing_required_gear"}
MOVED = {"horse_id": "willow", "moved": True, "gear_outcome": "as_instructed"}


async def fixture(db, horses=("juniper",)):
    user = {"id": "worker", "role": "groom", "barn_id": "barn", "home_barn_id": "barn", "full_name": "Pat Groom"}
    await db.barns.insert_one({"id": "barn", "status": "active"})
    await db.horses.insert_many([
        {"id": "juniper", "barn_id": "barn", "name": "Juniper", "status": "active", "stall": "Stall 4",
         "turnout_group": "Mares"},
        {"id": "willow", "barn_id": "barn", "name": "Willow", "status": "active", "stall": "Stall 5",
         "turnout_group": "Mares"}])
    # A manager with an account here: the record still takes only a typed name, never an account id.
    await db.users.insert_one({"id": "manager", "barn_id": "barn", "role": "barn_manager", "full_name": "Sam Manager"})
    task = {"id": "turnout", "tenant_id": "default", "barn_id": "barn", "title": "Morning turnout",
            "category": "turnout_out", "status": "scheduled", "linked_horse_ids": list(horses),
            "scheduled_at": "2026-10-19T18:00:00+00:00",
            "payload": {"paddock": "Pasture A", "group": "Mares", "gear": ["Fly mask"]}}
    await db.tasks.insert_one(dict(task))
    app = FastAPI()

    async def actor():
        return user
    app.include_router(task_router(db=db, get_current_user=actor), prefix="/api")
    return user, task, app


def command(task, results, outcome, *, ccid="held-turnout-command", contact=None, explained=True):
    actual = {"horse_results": results, **(EXPLAINED if explained else {})}
    if contact is not None:
        actual["manager_contact"] = contact
    return {"client_completion_id": ccid, "turnout_source_version": recovery_turnout.source_version(task),
            "outcome": outcome, "completed_at": "2026-10-19T18:05:00+00:00", "payload_actual": actual,
            "notes": "Determination: fly mask missing\nAction taken: kept in\nReason: required gear missing"}


def client_for(app):
    # A crash answers 500 here, as it would to a person, so a test fails at its own check rather than inside the client.
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test")


def test_juniper_held_inside_for_missing_gear_after_a_direct_manager_contact(_require_mongo, monkeypatch):
    """AC004: no move to Pasture A, the stall stays, the exception and the contact are on the record, the standing
    plan is unchanged, and the record's identity, actor, source version and operation id can be read back."""
    monkeypatch.setenv(SWITCH, "1")
    monkeypatch.delenv("CARE_NEED_HELP_ENABLED", raising=False)

    async def check(db):
        user, task, app = await fixture(db)
        horse_before = await db.horses.find_one({"id": "juniper"}, {"_id": 0})
        assert not care_help.enabled(), "Need help is off"
        async with client_for(app) as client:
            body = command(task, [HELD], "skipped", contact=CONTACT)
            response = await client.post("/api/tasks/turnout/complete", json=body)
            assert response.status_code == 200, response.text
            completion = await db.task_completions.find_one({"task_id": "turnout"}, {"_id": 0})
            assert completion["outcome"] == "skipped"
            assert completion["payload_actual"]["horse_results"] == [HELD]
            for field, value in EXPLAINED.items():
                assert completion["payload_actual"][field] == value
            assert completion.get("turnout_contact") == {
                "method": "phone", "contacted_name": "Sam Manager", "contacted_at": "2026-10-19T17:58:00+00:00",
                "outcome": "Sam said keep her in until the mask is found"}
            # Nothing moves her and the plan stays as it was.
            assert await db.horses.find_one({"id": "juniper"}, {"_id": 0}) == horse_before
            stored_task = await db.tasks.find_one({"id": "turnout"}, {"_id": 0})
            assert stored_task["payload"] == task["payload"] and stored_task["status"] == "skipped"
            assert await db.facility_placements.count_documents({}) == 0
            assert await db.care_direct_contacts.count_documents({}) == 0
            # Inspectable: the record, its actor, its source version and its operation id.
            receipt = await client.get("/api/tasks/turnout/completion-receipts/held-turnout-command")
            assert receipt.status_code == 200 and receipt.json()["state"] == "recorded"
            read = receipt.json()["completion"]
            assert read["id"] == completion["id"] and read["completed_by_user_id"] == "worker"
            assert read["client_completion_id"] == "held-turnout-command"
            assert read["turnout_source_version"] == recovery_turnout.source_version(task)
            assert (read.get("turnout_contact") or {}).get("contacted_name") == "Sam Manager"
            rows = (await client.get("/api/tasks", params={"category": "turnout_out"})).json()["items"]
            assert rows[0]["execution"]["payload_actual"]["horse_results"] == [HELD]
            assert (rows[0]["execution"].get("turnout_contact") or {}).get("method") == "phone"
            assert rows[0].get("turnout_held_offered") is True
    run(check)


def test_a_contact_named_by_hand_is_kept_as_typed(_require_mongo, monkeypatch):
    monkeypatch.setenv(SWITCH, "1")

    async def check(db):
        _, task, app = await fixture(db)
        typed = {"method": "in_person", "contacted_name": "  Sam at the office ", "outcome": "Keep her in",
                 "contacted_at": "2026-10-19T12:58:00-05:00"}
        async with client_for(app) as client:
            body = command(task, [HELD], "skipped", contact=typed)
            response = await client.post("/api/tasks/turnout/complete", json=body)
            assert response.status_code == 200, response.text
        stored = (await db.task_completions.find_one({"task_id": "turnout"}))["turnout_contact"]
        assert stored == {"method": "in_person", "contacted_name": "Sam at the office",
                          "contacted_at": "2026-10-19T17:58:00+00:00", "outcome": "Keep her in"}
    run(check)


def test_one_horse_held_and_one_moved_is_a_partial_record(_require_mongo, monkeypatch):
    monkeypatch.setenv(SWITCH, "1")

    async def check(db):
        _, task, app = await fixture(db, horses=("juniper", "willow"))
        async with client_for(app) as client:
            for outcome in ("done", "skipped"):
                refused = await client.post("/api/tasks/turnout/complete",
                                            json=command(task, [HELD, MOVED], outcome, ccid=f"mixed-{outcome}"))
                assert refused.status_code == 422, (outcome, refused.text)
                assert "partial" in refused.json()["detail"]
            accepted = await client.post("/api/tasks/turnout/complete", json=command(task, [HELD, MOVED], "partial"))
            assert accepted.status_code == 200, accepted.text
        assert (await db.task_completions.find_one({"task_id": "turnout"}))["outcome"] == "partial"
        assert await db.task_completions.count_documents({}) == 1
    run(check)


def _drop(row, key):
    row = dict(row)
    row.pop(key)
    return row


BAD = {
    "a_horse_left_out": (("juniper", "willow"), [HELD], "skipped", None, True),
    "a_horse_twice": (("juniper",), [HELD, HELD], "skipped", None, True),
    "a_horse_not_on_the_task": (("juniper",), [HELD, MOVED], "partial", None, True),
    "moved_and_held": (("juniper",), [{**HELD, "moved": True}], "skipped", None, True),
    "neither_moved_nor_held": (("juniper",), [{"horse_id": "juniper", "moved": False,
                                               "held_reason": "missing_required_gear"}], "skipped", None, True),
    "moved_and_held_with_gear": (("willow",), [{**MOVED, "held": True}], "done", None, True),
    "held_without_a_reason": (("juniper",), [_drop(HELD, "held_reason")], "skipped", None, True),
    "held_for_an_unknown_reason": (("juniper",), [{**HELD, "held_reason": "felt_like_it"}], "skipped", None, True),
    "held_with_a_gear_outcome": (("juniper",), [{**HELD, "gear_outcome": "as_instructed"}], "skipped", None, True),
    "moved_without_a_gear_outcome": (("willow",), [_drop(MOVED, "gear_outcome")], "done", None, True),
    "moved_with_an_unknown_gear_outcome": (("willow",), [{**MOVED, "gear_outcome": "mostly"}], "done", None, True),
    "an_unknown_field": (("juniper",), [{**HELD, "moved_to": "Pasture A"}], "skipped", None, True),
    "a_horse_id_that_is_not_text": (("juniper",), [{**HELD, "horse_id": {"$ne": None}}], "skipped", None, True),
    "not_a_list": (("juniper",), {"juniper": HELD}, "skipped", None, True),
    "held_without_saying_why": (("juniper",), [HELD], "skipped", None, False),
    "a_substitute_without_saying_why": (("willow",), [{**MOVED, "gear_outcome": "substitute"}], "done", None, False),
    "every_horse_moved_but_partial": (("willow",), [MOVED], "partial", None, True),
    "a_held_record_marked_issue": (("juniper",), [HELD], "issue", None, True),
    "a_contact_with_no_horse_held": (("willow",), [MOVED], "done", CONTACT, True),
    "a_contact_by_letter": (("juniper",), [HELD], "skipped", {**CONTACT, "method": "letter"}, True),
    "a_contact_with_nobody_named": (("juniper",), [HELD], "skipped", _drop(CONTACT, "contacted_name"), True),
    # A person picked by account comes with a picker that checks the account (the lead, 7899669678 item 3).
    "a_contact_naming_an_account": (("juniper",), [HELD], "skipped", {**CONTACT, "contacted_user_id": "manager"}, True),
    "a_contact_long_ago_east_of_utc": (("juniper",), [HELD], "skipped",
                                       {**CONTACT, "contacted_at": "0001-01-01T00:00:00+14:00"}, True),
    "a_contact_in_the_future": (("juniper",), [HELD], "skipped",
                                {**CONTACT, "contacted_at": "2999-01-01T00:00:00+00:00"}, True),
    "a_contact_with_no_time_zone": (("juniper",), [HELD], "skipped",
                                    {**CONTACT, "contacted_at": "2026-10-19T17:58:00"}, True),
    "a_contact_with_no_outcome": (("juniper",), [HELD], "skipped", {**CONTACT, "outcome": "  "}, True),
    "a_contact_with_an_unknown_field": (("juniper",), [HELD], "skipped", {**CONTACT, "phone_number": "555"}, True),
}


@pytest.mark.parametrize("case", sorted(BAD))
def test_a_turnout_record_that_does_not_say_what_happened_is_refused_and_nothing_is_stored(
        _require_mongo, monkeypatch, case):
    monkeypatch.setenv(SWITCH, "1")
    horses, results, outcome, contact, explained = BAD[case]

    async def check(db):
        _, task, app = await fixture(db, horses=horses)
        async with client_for(app) as client:
            body = command(task, deepcopy(results), outcome, contact=deepcopy(contact), explained=explained)
            response = await client.post("/api/tasks/turnout/complete", json=body)
        assert response.status_code == 422, (case, response.status_code, response.text)
        assert isinstance(response.json()["detail"], str) and response.json()["detail"].strip()
        assert await db.task_completions.count_documents({}) == 0
        assert (await db.tasks.find_one({"id": "turnout"}))["status"] == "scheduled"
    run(check)


async def community_app(db, report_actual, outcome):
    """The fixture with community help mounted and one member's pending report on the turnout."""
    from core import community_help as ch
    from routes.community_help import build_router
    user, task, app = await fixture(db)
    user["role"] = "barn_manager"

    async def actor():
        return user
    app.include_router(build_router(db=db, get_current_user=actor), prefix="/api")
    report = {"id": "member-report", "barn_id": "barn", "task_id": "turnout", "task_category": "turnout_out",
              "task_title": "Morning turnout", "linked_horse_ids": ["juniper"], "status": ch.REPORT_PENDING,
              "reported_by_user_id": "member", "reported_by_name": "Member", "reported_by_role": "horse_owner",
              "reported_at": "2026-10-19T18:30:00Z", "outcome": outcome, "payload_actual": report_actual,
              "notes": "Reported by a member"}
    await db[ch.REPORTS_COLLECTION].insert_one(deepcopy(report))
    return app


def test_an_approved_member_report_that_says_a_held_horse_turned_out_is_refused(_require_mongo, monkeypatch):
    """The approval carries the member's own payload_actual (routes/community_help.py), so it is checked too."""
    monkeypatch.setenv(SWITCH, "1")

    async def check(db):
        from core import community_help as ch
        app = await community_app(db, {"horse_results": [HELD], **EXPLAINED}, "done")
        async with client_for(app) as client:
            response = await client.post("/api/community-help/reports/member-report/approve", json={"note": "Reviewed"})
        assert response.status_code == 422, response.text
        assert await db.task_completions.count_documents({}) == 0
        assert (await db[ch.REPORTS_COLLECTION].find_one({"id": "member-report"}))["status"] == ch.REPORT_PENDING
    run(check)


def test_an_ordinary_member_report_is_still_approved_with_the_switch_on(_require_mongo, monkeypatch):
    monkeypatch.setenv(SWITCH, "1")

    async def check(db):
        app = await community_app(db, {}, "done")
        async with client_for(app) as client:
            response = await client.post("/api/community-help/reports/member-report/approve", json={"note": "Reviewed"})
        assert response.status_code == 200, response.text
        assert await db.task_completions.count_documents({"outcome": "done"}) == 1
    run(check)


def test_the_same_record_through_bulk_complete_is_checked_too(_require_mongo, monkeypatch):
    monkeypatch.setenv(SWITCH, "1")

    async def check(db):
        _, task, app = await fixture(db)
        item = {"task_id": "turnout", "client_completion_id": "bulk-held", "outcome": "skipped",
                "payload_actual": {"horse_results": [_drop(HELD, "held_reason")], **EXPLAINED}}
        async with client_for(app) as client:
            response = await client.post("/api/tasks/bulk-complete", json={"items": [item]})
        assert response.status_code == 200, response.text
        result = response.json()["results"][0]
        assert result["ok"] is False and "held inside" in result["error"]
        assert await db.task_completions.count_documents({}) == 0
    run(check)


def test_a_whole_task_skip_and_a_quick_done_with_no_horse_results_are_still_accepted(_require_mongo, monkeypatch):
    """Today's Tasks sends neither per-horse results nor a contact: those records stay as they were."""
    monkeypatch.setenv(SWITCH, "1")

    async def check(db):
        _, task, app = await fixture(db)
        await db.tasks.insert_one({**task, "id": "second", "status": "scheduled"})
        async with client_for(app) as client:
            today_skip = {"client_completion_id": "today-skip-1", "refused": False, "reason": "Skipped from Today"}
            skip = await client.post("/api/tasks/turnout/skip", json=today_skip)
            assert skip.status_code == 200, skip.text
            done = await client.post("/api/tasks/second/complete",
                                     json={"client_completion_id": "today-done-1", "outcome": "done"})
            assert done.status_code == 200, done.text
        assert await db.task_completions.count_documents({}) == 2
    run(check)


def test_with_the_switch_off_the_server_checks_nothing_and_offers_nothing(_require_mongo, monkeypatch):
    """What the switch means: off, a held horse with no reason is stored as sent (as on main), no contact is kept, and
    the turnout read does not offer the held choice."""
    monkeypatch.delenv(SWITCH, raising=False)

    async def check(db):
        _, task, app = await fixture(db)
        async with client_for(app) as client:
            body = command(task, [_drop(HELD, "held_reason")], "skipped", contact=CONTACT, explained=False)
            response = await client.post("/api/tasks/turnout/complete", json=body)
            assert response.status_code == 200, response.text
            rows = (await client.get("/api/tasks", params={"category": "turnout_out"})).json()["items"]
        assert "turnout_held_offered" not in rows[0]
        assert "turnout_contact" not in (await db.task_completions.find_one({"task_id": "turnout"}))
    run(check)


def test_a_record_kept_before_the_switch_went_on_is_answered_as_a_retry(_require_mongo, monkeypatch):
    async def check(db):
        _, task, app = await fixture(db)
        body = command(task, [_drop(HELD, "held_reason")], "skipped", explained=False)
        async with client_for(app) as client:
            monkeypatch.delenv(SWITCH, raising=False)
            first = await client.post("/api/tasks/turnout/complete", json=body)
            assert first.status_code == 200, first.text
            monkeypatch.setenv(SWITCH, "1")
            again = await client.post("/api/tasks/turnout/complete", json=body)
        assert again.status_code == 200 and again.json()["deduped"] is True, again.text
        assert await db.task_completions.count_documents({}) == 1
    run(check)


def test_a_removed_custodian_cannot_read_the_held_record(_require_mongo, monkeypatch):
    """FD-27: the record is read back only by someone who can still read the horse."""
    monkeypatch.setenv(SWITCH, "1")

    async def check(db):
        _, task, app = await fixture(db)
        async with client_for(app) as client:
            body = command(task, [HELD], "skipped", contact=CONTACT)
            response = await client.post("/api/tasks/turnout/complete", json=body)
            assert response.status_code == 200, response.text
            await db.horses.update_one({"id": "juniper"}, {"$set": {"removed_custodian_user_ids": ["worker"]}})
            receipt = await client.get("/api/tasks/turnout/completion-receipts/held-turnout-command")
            assert receipt.status_code == 404
            rows = (await client.get("/api/tasks", params={"category": "turnout_out"})).json()["items"]
            assert rows == []
    run(check)


DRAFT = {"mode": "move", "results": {"juniper": {"held": True, "heldReason": "missing_required_gear"},
                                     "willow": {"moved": True, "gear": "as_instructed"}},
         "determination": "Mask missing", "action": "Kept in", "reason": "Required gear missing",
         "contact": {"recorded": True, "method": "phone", "name": "Sam Manager", "at": "2026-10-19T17:58",
                     "outcome": "Keep her in"}}


def test_a_private_turnout_draft_keeps_a_held_horse_and_the_manager_contact():
    try:
        recovery_turnout.validate_payload("engine_turnout", {"form": deepcopy(DRAFT)})
    except HTTPException as refused:
        pytest.fail(f"the draft was refused ({refused.status_code}): {refused.detail}")


@pytest.mark.parametrize("change", ["held_not_a_flag", "reason_not_text", "reason_too_long", "contact_not_an_object",
                                    "contact_unknown_detail", "contact_recorded_not_a_flag", "contact_text_too_long"])
def test_a_private_turnout_draft_with_a_malformed_hold_or_contact_is_refused(change):
    form = deepcopy(DRAFT)
    held, contact = form["results"]["juniper"], form["contact"]
    if change == "held_not_a_flag":
        held["held"] = "yes"
    elif change == "reason_not_text":
        held["heldReason"] = ["missing_required_gear"]
    elif change == "reason_too_long":
        held["heldReason"] = "x" * 1501
    elif change == "contact_not_an_object":
        form["contact"] = "Sam"
    elif change == "contact_unknown_detail":
        contact["phone_number"] = "555"
    elif change == "contact_recorded_not_a_flag":
        contact["recorded"] = "true"
    else:
        contact["outcome"] = "x" * 1501
    with pytest.raises(HTTPException) as refused:
        recovery_turnout.validate_payload("engine_turnout", {"form": form})
    assert refused.value.status_code == 422


# The lead's review, item 1: a held horse is never told to its owner as turned out.
OWNERS = {"juniper": "owner-j", "willow": "owner-w"}


async def owners_and_their_week(db):
    """Each horse's owner, four earlier turnouts both horses made, and a dose today for each, so the digest has a
    section to add the day's recorded care to."""
    now = datetime.now(timezone.utc)

    def event(event_id, category, horses, at, title):
        return {"id": event_id, "tenant_id": "default", "barn_id": "barn", "event_type": "task.completed",
                "category": category, "task_id": event_id, "subject_horse_ids": horses, "occurred_at": at.isoformat(),
                "payload_snapshot": {"outcome": "done", "title": title}}
    for horse, owner in OWNERS.items():
        await db.horses.update_one({"id": horse}, {"$set": {"owner_id": owner}})
        await db.users.insert_one({"id": owner, "barn_id": "barn", "home_barn_id": "barn", "role": "horse_owner",
                                   "full_name": owner})
        await db.task_events.insert_one(event(f"dose-{horse}", "medication", [horse], now - timedelta(hours=1),
                                              "Morning dose"))
    for day in range(2, 6):
        await db.task_events.insert_one(event(f"earlier-{day}", "turnout_out", ["juniper", "willow"],
                                              now - timedelta(days=day), "Morning turnout"))


async def juniper_held_willow_moved(db):
    _, task, app = await fixture(db, horses=("juniper", "willow"))
    await owners_and_their_week(db)
    async with client_for(app) as client:
        response = await client.post("/api/tasks/turnout/complete", json=command(task, [HELD, MOVED], "partial"))
    assert response.status_code == 200, response.text


def test_the_event_keeps_which_horses_were_held_inside(_require_mongo, monkeypatch):
    """Events are written once: the held horses are kept on the event when it is written, or never."""
    monkeypatch.setenv(SWITCH, "1")

    async def check(db):
        await juniper_held_willow_moved(db)
        event = await db.task_events.find_one({"task_id": "turnout"}, {"_id": 0})
        assert event["event_type"] == "task.completed"
        assert event["payload_snapshot"].get("turnout_held_horse_ids") == ["juniper"]
    run(check)


def test_the_held_horse_s_owner_reads_the_turnout_as_skipped_and_the_moved_horse_s_owner_as_done(
        _require_mongo, monkeypatch):
    """The daily digest's "Also recorded today" and the weekly line read the turnout per horse."""
    monkeypatch.setenv(SWITCH, "1")

    async def check(db):
        from owner_digest import build_digest_for_owner
        await juniper_held_willow_moved(db)
        juniper = " ".join((await build_digest_for_owner(db, "owner-j"))["sections"][0]["lines"])
        willow = " ".join((await build_digest_for_owner(db, "owner-w"))["sections"][0]["lines"])
        assert "turnout (1, 1 skipped or refused)" in juniper, juniper
        assert "stayed steady" not in juniper, juniper
        assert "turnout (1)" in willow and "skipped" not in willow, willow
        assert "Turnout routines for Willow have stayed steady this week." in willow, willow
    run(check)


def test_each_owner_s_timeline_reads_the_turnout_for_their_horse_and_never_lists_the_held_horses(
        _require_mongo, monkeypatch):
    monkeypatch.setenv(SWITCH, "1")

    async def check(db):
        await juniper_held_willow_moved(db)
        expected = {"juniper": ("task.skipped", "skipped"), "willow": ("task.completed", "done")}
        for horse, owner in OWNERS.items():
            reader = await db.users.find_one({"id": owner}, {"_id": 0})
            app = FastAPI()

            async def actor(reader=reader):
                return reader
            app.include_router(task_router(db=db, get_current_user=actor), prefix="/api")
            async with client_for(app) as client:
                response = await client.get(f"/api/horses/{horse}/timeline", params={"owner_view": "true"})
            assert response.status_code == 200, response.text
            turnout = [item for item in response.json()["items"] if item.get("task_id") == "turnout"]
            assert len(turnout) == 1, (horse, turnout)
            assert (turnout[0]["event_type"], turnout[0]["payload_snapshot"].get("outcome")) == expected[horse]
            assert "turnout_held_horse_ids" not in turnout[0]["payload_snapshot"], horse
    run(check)


def test_a_turnout_read_for_one_horse_never_passes_on_the_list_of_held_horses():
    """The owner view's allowlist drops unknown snapshot fields too; this pins the reader's own rule."""
    from core import turnout_exceptions
    event = {"event_type": "task.completed", "category": "turnout_out", "subject_horse_ids": ["juniper", "willow"],
             "payload_snapshot": {"outcome": "partial", "completion_id": "c1", "turnout_held_horse_ids": ["juniper"]}}
    for horse, kind, outcome in (("juniper", "task.skipped", "skipped"), ("willow", "task.completed", "done")):
        read = turnout_exceptions.for_horse(event, horse)
        assert (read["event_type"], read["payload_snapshot"]["outcome"]) == (kind, outcome)
        assert "turnout_held_horse_ids" not in read["payload_snapshot"], horse
        assert read["payload_snapshot"]["completion_id"] == "c1"
    assert event["payload_snapshot"]["turnout_held_horse_ids"] == ["juniper"], "the stored event is not changed"
    plain = {"event_type": "task.completed", "payload_snapshot": {"outcome": "done"}}
    assert turnout_exceptions.for_horse(plain, "juniper") is plain
