"""FF-41-R003: delivery, acknowledgment and resolution of a help request, kept as separate facts.

Who was targeted, each attempt on each channel with its transport result, who said they have it, who took
responsibility, and how it was closed are recorded independently. An unanswered notice is not proof anyone took
responsibility: until someone does, an urgent request names who to call. Runs against real MongoDB.
"""
from __future__ import annotations

import asyncio

from core import care_help as help_

from .test_care_help import BARN, JO, MANAGER, TRAINER, _help, _quiet_audit, _run, _turn_on  # noqa: F401

SAM = {"id": "sam", "role": "groom", "barn_id": BARN, "full_name": "Sam Groom"}


def _attempts(row, user_id):
    return [a["result"] for a in row.get("delivery_attempts") or [] if a["user_id"] == user_id]


def test_each_recipient_attempt_is_recorded_with_its_result(_require_mongo):
    async def scenario(db, call):
        await _turn_on(call, "mgr", "tri")
        r = await call(JO, "POST", "/api/care-help/requests", json=_help())
        row = r.json()["record"]
        assert row["state"] == "sent"
        assert _attempts(row, "mgr") == ["written"] and _attempts(row, "tri") == ["written"]
        assert all(a["channel"] == "in_app" and a["at"] for a in row["delivery_attempts"])
        assert row["responsibility"] is None and row["closure"] is None
    _run(scenario)


def test_one_failed_recipient_is_recorded_as_failed_and_the_others_are_still_told(_require_mongo):
    async def scenario(db, call):
        await _turn_on(call, "mgr", "tri")
        await db.create_collection("notifications", validator={"user_id": {"$ne": "mgr"}})  # mgr's write fails
        failed = (await call(JO, "POST", "/api/care-help/requests", json=_help())).json()
        row = failed["record"]
        assert row["state"] == "delivery_failed" and row["sent_at"] is None
        assert _attempts(row, "mgr") == ["failed"] and _attempts(row, "tri") == ["written"]
        assert sorted(n["user_id"] for n in await db.notifications.find({}).to_list(10)) == ["tri"]
        assert [c["user_id"] for c in failed["direct_contact"]] == ["mgr", "tri"]
        await db.command("collMod", "notifications", validator={})
        retry = (await call(JO, "POST", "/api/care-help/requests", json=_help())).json()["record"]
        assert retry["state"] == "sent"
        assert _attempts(retry, "mgr") == ["failed", "written"] and _attempts(retry, "tri") == ["written", "already_written"]
    _run(scenario)


def test_a_send_that_stopped_without_saying_leaves_each_attempt_not_confirmed(_require_mongo):
    async def scenario(db, call):
        await _turn_on(call, "mgr", "tri")

        async def broken(db, doc, now):
            raise RuntimeError("inbox unavailable")
        result = await help_.request_help(db, user=JO, barn_id=BARN, body=help_.HelpRequestIn.model_validate(_help()),
                                          notify=broken)
        row = result["record"]
        assert row["state"] == "delivery_failed"
        assert _attempts(row, "mgr") == ["not_confirmed"] and _attempts(row, "tri") == ["not_confirmed"]
    _run(scenario)


def test_an_urgent_request_names_who_to_call_until_someone_takes_it(_require_mongo):
    async def scenario(db, call):
        await _turn_on(call, "mgr", "tri")
        sent = (await call(JO, "POST", "/api/care-help/requests", json=_help())).json()
        assert [c["user_id"] for c in sent["call_now"]] == ["mgr", "tri"]  # delivered is not taken
        rid = sent["record"]["id"]
        seen = (await call(TRAINER, "POST", f"/api/care-help/requests/{rid}/acknowledge")).json()
        assert "call_now" in (await call(JO, "POST", "/api/care-help/requests", json=_help())).json()  # seen is not taken
        assert seen["record"]["responsibility"] is None
        routine = (await call(JO, "POST", "/api/care-help/requests",
                              json=_help(operation_id="op-help-2", urgency="routine"))).json()
        assert "call_now" not in routine
    _run(scenario)


def test_taking_responsibility_is_its_own_fact_and_the_first_to_take_keeps_it(_require_mongo):
    async def scenario(db, call):
        await _turn_on(call, "mgr", "tri")
        rid = (await call(JO, "POST", "/api/care-help/requests", json=_help())).json()["record"]["id"]
        assert (await call(JO, "POST", f"/api/care-help/requests/{rid}/take")).status_code == 403
        taken = await call(TRAINER, "POST", f"/api/care-help/requests/{rid}/take")
        assert taken.status_code == 200, taken.text
        body = taken.json()
        assert body["record"]["responsibility"]["by"]["user_id"] == "tri" and "call_now" not in body
        assert body["record"]["acknowledged_by"]["user_id"] == "tri"  # taking it says they have it
        second = (await call(MANAGER, "POST", f"/api/care-help/requests/{rid}/take")).json()
        assert second["taken_by_someone_else"] is True and second["replayed"] is True
        assert second["record"]["responsibility"]["by"]["user_id"] == "tri"
        again = (await call(TRAINER, "POST", f"/api/care-help/requests/{rid}/take")).json()
        assert again["replayed"] is True and "taken_by_someone_else" not in again
    _run(scenario)


def test_an_earlier_acknowledgement_stands_when_someone_else_takes_it(_require_mongo):
    async def scenario(db, call):
        await _turn_on(call, "mgr", "tri")
        rid = (await call(JO, "POST", "/api/care-help/requests", json=_help())).json()["record"]["id"]
        await call(MANAGER, "POST", f"/api/care-help/requests/{rid}/acknowledge")
        row = (await call(TRAINER, "POST", f"/api/care-help/requests/{rid}/take")).json()["record"]
        assert row["acknowledged_by"]["user_id"] == "mgr" and row["responsibility"]["by"]["user_id"] == "tri"
    _run(scenario)


def test_two_people_taking_at_once_leaves_one_responsible(_require_mongo):
    async def scenario(db, call):
        await _turn_on(call, "mgr", "tri")
        rid = (await call(JO, "POST", "/api/care-help/requests", json=_help())).json()["record"]["id"]
        a, b = await asyncio.gather(help_.take(db, user=MANAGER, barn_id=BARN, request_id=rid),
                                    help_.take(db, user=TRAINER, barn_id=BARN, request_id=rid))
        stored = await db.care_help_requests.find_one({"_id": rid})
        winner = stored["responsibility"]["by"]["user_id"]
        assert winner in ("mgr", "tri")
        assert [r.get("taken_by_someone_else") for r in (a, b)].count(True) == 1
    _run(scenario)


def test_closing_records_the_outcome_and_ends_the_request(_require_mongo):
    async def scenario(db, call):
        await _turn_on(call, "mgr", "tri")
        await db.users.insert_one(dict(SAM))
        rid = (await call(JO, "POST", "/api/care-help/requests", json=_help())).json()["record"]["id"]
        close = {"kind": "resolved", "outcome": "Spare fly mask found in the tack room; Juniper turned out"}
        assert (await call(SAM, "POST", f"/api/care-help/requests/{rid}/close", json=close)).status_code == 403
        assert (await call(JO, "POST", f"/api/care-help/requests/{rid}/close",
                           json={"kind": "resolved", "outcome": "  "})).status_code == 422
        await call(TRAINER, "POST", f"/api/care-help/requests/{rid}/take")
        done = await call(TRAINER, "POST", f"/api/care-help/requests/{rid}/close", json=close)
        assert done.status_code == 200, done.text
        closure = done.json()["record"]["closure"]
        assert closure["kind"] == "resolved" and closure["by"]["user_id"] == "tri" and closure["outcome"] == close["outcome"]
        assert "call_now" not in done.json()
        replay = await call(TRAINER, "POST", f"/api/care-help/requests/{rid}/close", json=close)
        assert replay.status_code == 200 and replay.json()["replayed"] is True
        other = await call(MANAGER, "POST", f"/api/care-help/requests/{rid}/close",
                           json={"kind": "no_longer_needed", "outcome": "Not needed"})
        assert other.status_code == 409 and other.json()["detail"]["code"] == "care_help_closed"
    _run(scenario)


def test_a_closed_request_cannot_be_taken_acknowledged_or_resent(_require_mongo):
    async def scenario(db, call):
        await _turn_on(call, "mgr")
        await db.create_collection("notifications", validator={"user_id": {"$ne": "mgr"}})
        rid = (await call(JO, "POST", "/api/care-help/requests", json=_help())).json()["record"]["id"]
        closed = await call(JO, "POST", f"/api/care-help/requests/{rid}/close",
                            json={"kind": "no_longer_needed", "outcome": "Found the mask myself"})
        assert closed.status_code == 200 and "direct_contact" not in closed.json()
        for path in ("take", "acknowledge"):
            r = await call(MANAGER, "POST", f"/api/care-help/requests/{rid}/{path}")
            assert r.status_code == 409 and r.json()["detail"]["code"] == "care_help_closed", path
        await db.command("collMod", "notifications", validator={})
        resent = (await call(JO, "POST", "/api/care-help/requests", json=_help())).json()
        assert resent["record"]["state"] == "delivery_failed" and await db.notifications.count_documents({}) == 0
        assert "direct_contact" not in resent and "call_now" not in resent
    _run(scenario)


def test_a_request_saved_before_these_fields_can_be_taken_and_closed(_require_mongo):
    async def scenario(db, call):
        await _turn_on(call, "mgr")
        await db.care_help_requests.insert_one({
            "_id": "help_old", "id": "help_old", "barn_id": BARN, "task_id": "c1", "horse_id": "juniper",
            "operation_id": "op-old", "urgency": "urgent", "message": "Old request", "requested_by": help_._actor(JO),
            "requested_at": "2026-10-30T10:00:00+00:00", "recipients": [{"user_id": "mgr", "name": "M", "role": "barn_manager"}],
            "state": "sent", "sent_at": "2026-10-30T10:00:01+00:00", "acknowledged_at": None, "acknowledged_by": None,
            "fingerprint": "x"})
        taken = await call(MANAGER, "POST", "/api/care-help/requests/help_old/take")
        assert taken.status_code == 200 and taken.json()["record"]["responsibility"]["by"]["user_id"] == "mgr"
        closed = await call(MANAGER, "POST", "/api/care-help/requests/help_old/close",
                            json={"kind": "resolved", "outcome": "Done"})
        assert closed.status_code == 200 and closed.json()["record"]["closure"]["kind"] == "resolved"
    _run(scenario)


def test_the_same_close_sent_twice_at_once_is_one_closure_and_one_replay(_require_mongo):
    async def scenario(db, call):
        await _turn_on(call, "mgr")
        rid = (await call(JO, "POST", "/api/care-help/requests", json=_help())).json()["record"]["id"]
        body = help_.CloseIn(kind="resolved", outcome="Found it")
        a, b = await asyncio.gather(help_.close(db, user=JO, barn_id=BARN, request_id=rid, body=body),
                                    help_.close(db, user=JO, barn_id=BARN, request_id=rid, body=body))
        assert sorted([a["replayed"], b["replayed"]]) == [False, True]
    _run(scenario)


def test_recording_unconfirmed_attempts_never_blocks_who_to_call(_require_mongo, monkeypatch):
    async def scenario(db, call):
        await _turn_on(call, "mgr")

        async def broken(db, doc, now):
            raise RuntimeError("inbox unavailable")

        async def evidence_fails(*a, **k):
            raise RuntimeError("database blip")
        monkeypatch.setattr(help_, "_unconfirmed_attempts", evidence_fails)
        result = await help_.request_help(db, user=JO, barn_id=BARN, body=help_.HelpRequestIn.model_validate(_help()),
                                          notify=broken)
        assert result["record"]["state"] == "delivery_failed"
        assert [c["user_id"] for c in result["direct_contact"]] == ["mgr"] and result["call_now"]
    _run(scenario)
