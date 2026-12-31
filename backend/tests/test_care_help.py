"""FF-09-R006 / FF-09-AC006: optional help and escalation.

Need help stays off until a barn manager turns it on and names accountable
recipients. With it off, the factual exception still saves and no help alert
is assumed; a direct phone or in-person contact can be recorded either way.
When on, a failed urgent notice shows as failed and unacknowledged with who
to contact directly, never as a response. Runs against real MongoDB.
"""
from __future__ import annotations

import asyncio
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core import care_help as help_  # noqa: E402
from routes.care_help import build_router  # noqa: E402

BARN = "barn-a"
MANAGER = {"id": "mgr", "role": "barn_manager", "barn_id": BARN, "full_name": "Morgan Manager"}
TRAINER = {"id": "tri", "role": "trainer", "barn_id": BARN, "full_name": "Terry Trainer"}
JO = {"id": "jo", "role": "groom", "barn_id": BARN, "full_name": "Jo Groom"}
OWNER = {"id": "alex", "role": "horse_owner", "barn_id": BARN}
PAT = {"id": "pat", "role": "barn_manager", "barn_id": "barn-z"}


def _ago(minutes):
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()


def _run(scenario):
    from motor.motor_asyncio import AsyncIOMotorClient

    async def main():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=3000)
        name = "es_care_help_" + uuid.uuid4().hex[:12]
        db = mongo[name]
        await db.users.insert_many([dict(u) for u in (MANAGER, TRAINER, JO, OWNER, PAT)])
        await db.horses.insert_one({"id": "juniper", "barn_id": BARN})
        await db.tasks.insert_one({"id": "c1", "barn_id": BARN, "status": "scheduled", "linked_horse_ids": ["juniper"],
                                   "updated_at": "v1"})

        async def call(user, method, path, **kwargs):
            async def current_user():
                return dict(user)
            app = FastAPI()
            app.include_router(build_router(db=db, get_current_user=current_user), prefix="/api")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                return await client.request(method, path, **kwargs)
        try:
            await scenario(db, call)
        finally:
            await mongo.drop_database(name)
            mongo.close()
    asyncio.run(main())


@pytest.fixture(autouse=True)
def _quiet_audit(monkeypatch):
    async def record(**kwargs):
        return None
    monkeypatch.setattr("core.audit.record", record)


def _help(**changes):
    body = {"operation_id": "op-help-1", "task_id": "c1", "horse_id": "juniper", "urgency": "urgent",
            "message": "Fly mask missing; Juniper held indoors"}
    body.update(changes)
    return body


def _contact(**changes):
    body = {"operation_id": "op-call-1", "task_id": "c1", "method": "phone", "contacted_user_id": "mgr",
            "contacted_at": _ago(2), "outcome": "Manager said keep Juniper in until a mask arrives"}
    body.update(changes)
    return body


async def _turn_on(call, *ids):
    r = await call(MANAGER, "PUT", "/api/care-help/settings",
                   json={"need_help_enabled": True, "recipient_user_ids": list(ids)})
    assert r.status_code == 200, r.text
    return r.json()


def test_switch_is_off_unless_the_environment_turns_it_on():
    assert help_.enabled({}) is False and help_.enabled({"CARE_NEED_HELP_ENABLED": "on"}) is True
    import server
    assert not any("care-help" in getattr(r, "path", "") for r in server.app.routes)


def test_switching_it_on_mounts_every_route_behind_the_facility_gate():
    import subprocess
    script = ("import server; from fastapi.routing import APIRoute; "
              "deps={d.dependency for d in server.PRODUCT_FACILITY_DEPS}; "
              "rows=sorted((sorted(r.methods-{'HEAD'})[0], r.path, bool({d.call for d in r.dependant.dependencies} & deps)) "
              "for r in server.app.routes if isinstance(r, APIRoute) and 'care-help' in r.path); print(rows)")
    out = subprocess.run([sys.executable, "-c", script], cwd=BACKEND, capture_output=True, text=True, timeout=120,
                         env={**os.environ, "CARE_NEED_HELP_ENABLED": "true"})
    assert out.returncode == 0, out.stderr[-2000:]
    rows = eval(out.stdout.strip().splitlines()[-1])  # noqa: S307 - our own subprocess output
    assert [(m, p) for m, p, _ in rows] == [
        ("GET", "/api/care-help/requests"), ("GET", "/api/care-help/requests/mine"), ("GET", "/api/care-help/settings"),
        ("POST", "/api/care-help/contacts"), ("POST", "/api/care-help/requests"),
        ("POST", "/api/care-help/requests/{request_id}/acknowledge"),
        ("POST", "/api/care-help/requests/{request_id}/close"),
        ("POST", "/api/care-help/requests/{request_id}/take"), ("PUT", "/api/care-help/settings")]
    assert all(gated for _, _, gated in rows)


def test_ac006_need_help_off_refuses_the_alert_but_direct_contact_records(_require_mongo):
    async def scenario(db, call):
        status = (await call(MANAGER, "GET", "/api/care-help/settings")).json()
        assert status["need_help_enabled"] is False and status["missing_configuration"] == []
        r = await call(JO, "POST", "/api/care-help/requests", json=_help())
        assert r.status_code == 409 and r.json()["detail"]["code"] == "need_help_off"
        assert "contact your manager directly" in r.json()["detail"]["message"]
        assert await db.care_help_requests.count_documents({}) == 0
        assert await db.notifications.count_documents({}) == 0
        c = await call(JO, "POST", "/api/care-help/contacts", json=_contact())
        assert c.status_code == 200, c.text
        row = c.json()["record"]
        assert row["method"] == "phone" and row["contacted"]["user_id"] == "mgr"
        assert row["recorded_by"]["user_id"] == "jo" and row["task_id"] == "c1"
        # Neither path touches the task.
        assert (await db.tasks.find_one({"id": "c1"}))["status"] == "scheduled"
    _run(scenario)


def test_turning_it_on_needs_a_current_accountable_recipient(_require_mongo):
    async def scenario(db, call):
        none = await call(MANAGER, "PUT", "/api/care-help/settings", json={"need_help_enabled": True})
        assert none.status_code == 422
        groom = await call(MANAGER, "PUT", "/api/care-help/settings",
                           json={"need_help_enabled": True, "recipient_user_ids": ["jo"]})
        assert groom.status_code == 422
        foreign = await call(MANAGER, "PUT", "/api/care-help/settings",
                             json={"need_help_enabled": True, "recipient_user_ids": ["pat"]})
        assert foreign.status_code == 422
        assert (await call(TRAINER, "PUT", "/api/care-help/settings",
                           json={"need_help_enabled": False})).status_code == 403
        on = await _turn_on(call, "mgr", "tri")
        assert [r["user_id"] for r in on["recipients"]] == ["mgr", "tri"]
        saved = await db.care_help_settings.find_one({"barn_id": BARN})
        assert saved["history"][-1]["changed_by"]["user_id"] == "mgr"
    _run(scenario)


def test_a_sent_request_is_delivery_not_a_response_until_acknowledged(_require_mongo):
    async def scenario(db, call):
        await _turn_on(call, "mgr", "tri")
        r = await call(JO, "POST", "/api/care-help/requests", json=_help())
        assert r.status_code == 200, r.text
        row = r.json()["record"]
        assert row["state"] == "sent" and row["acknowledged_at"] is None and "direct_contact" not in r.json()
        notes = await db.notifications.find({"event_id": row["id"]}).to_list(10)
        assert sorted(n["user_id"] for n in notes) == ["mgr", "tri"]
        assert all(n["category"] == "care_help" and n["title"].startswith("Urgent:") for n in notes)
        again = await call(JO, "POST", "/api/care-help/requests", json=_help())
        assert again.json()["replayed"] is True and await db.notifications.count_documents({}) == 2
        changed = await call(JO, "POST", "/api/care-help/requests", json=_help(message="Different"))
        assert changed.status_code == 409
        # Only a recipient acknowledges; the first acknowledgement stands.
        assert (await call(JO, "POST", f"/api/care-help/requests/{row['id']}/acknowledge")).status_code == 403
        ack = await call(TRAINER, "POST", f"/api/care-help/requests/{row['id']}/acknowledge")
        assert ack.status_code == 200 and ack.json()["record"]["state"] == "acknowledged"
        late = await call(MANAGER, "POST", f"/api/care-help/requests/{row['id']}/acknowledge")
        assert late.json()["replayed"] is True and late.json()["record"]["acknowledged_by"]["user_id"] == "tri"
        listed = (await call(MANAGER, "GET", "/api/care-help/requests")).json()
        assert [x["state"] for x in listed] == ["acknowledged"]
    _run(scenario)


def test_ac006_failed_urgent_notice_shows_failed_with_direct_contact(_require_mongo):
    async def scenario(db, call):
        await _turn_on(call, "mgr")

        async def broken(db, doc, now):
            raise RuntimeError("inbox unavailable")
        body = help_.HelpRequestIn.model_validate(_help())
        result = await help_.request_help(db, user=JO, barn_id=BARN, body=body, notify=broken)
        assert result["record"]["state"] == "delivery_failed" and result["record"]["sent_at"] is None
        assert result["direct_contact"] == [{"user_id": "mgr", "name": "Morgan Manager", "role": "barn_manager"}]
        stored = await db.care_help_requests.find_one({"_id": result["record"]["id"]})
        assert stored["state"] == "delivery_failed" and stored["acknowledged_at"] is None
    _run(scenario)


def test_a_recipient_who_left_means_no_recipient_not_delivered(_require_mongo):
    async def scenario(db, call):
        await _turn_on(call, "tri")
        await db.users.update_one({"id": "tri"}, {"$set": {"role": "groom"}})
        status = (await call(MANAGER, "GET", "/api/care-help/settings")).json()
        assert status["recipients"] == [] and status["missing_configuration"][0].startswith(
            "Need Help is on but none of its named recipients")
        r = await call(JO, "POST", "/api/care-help/requests", json=_help())
        assert r.status_code == 200
        assert r.json()["record"]["state"] == "no_recipient" and r.json()["direct_contact"] == []
        assert await db.notifications.count_documents({}) == 0
    _run(scenario)


def test_a_manager_asking_for_help_is_not_their_own_recipient(_require_mongo):
    async def scenario(db, call):
        await _turn_on(call, "mgr", "tri")
        r = await call(MANAGER, "POST", "/api/care-help/requests", json=_help(operation_id="op-mgr-1"))
        assert [x["user_id"] for x in r.json()["record"]["recipients"]] == ["tri"]
    _run(scenario)


@pytest.mark.parametrize("changes", [
    {"task_id": None, "horse_id": None},
    {"message": "   "},
    {"urgency": "critical"},
    {"operation_id": "x"},
    {"extra": 1},
])
def test_invalid_help_requests(_require_mongo, changes):
    async def scenario(db, call):
        await _turn_on(call, "mgr")
        r = await call(JO, "POST", "/api/care-help/requests", json=_help(**changes))
        assert r.status_code == 422, r.text
    _run(scenario)


def test_contact_validation_and_scope(_require_mongo):
    async def scenario(db, call):
        assert (await call(JO, "POST", "/api/care-help/contacts",
                           json=_contact(contacted_user_id=None))).status_code == 422
        named = await call(JO, "POST", "/api/care-help/contacts",
                           json=_contact(operation_id="op-call-2", contacted_user_id=None, method="in_person",
                                         contacted_name="Night manager"))
        assert named.status_code == 200 and named.json()["record"]["contacted_name"] == "Night manager"
        assert (await call(JO, "POST", "/api/care-help/contacts",
                           json=_contact(operation_id="op-call-3", contacted_user_id="pat"))).status_code == 404
        assert (await call(JO, "POST", "/api/care-help/contacts",
                           json=_contact(operation_id="op-call-4", contacted_at=_ago(-90)))).status_code == 422
        assert (await call(JO, "POST", "/api/care-help/contacts",
                           json=_contact(operation_id="op-call-5", task_id="nope"))).status_code == 404
        assert (await call(OWNER, "POST", "/api/care-help/contacts", json=_contact())).status_code == 403
        provider = {"id": "farrier", "role": "service_provider", "barn_id": BARN}
        assert (await call(provider, "POST", "/api/care-help/requests", json=_help())).status_code == 403
        assert (await call(JO, "GET", "/api/care-help/requests")).status_code == 403
        assert (await call(PAT, "GET", "/api/care-help/requests")).json() == []
    _run(scenario)


def test_an_acknowledgement_during_send_is_never_overwritten(_require_mongo):
    async def scenario(db, call):
        await _turn_on(call, "mgr")

        async def notify_then_recipient_acks(db, doc, now):
            await help_._notify(db, doc, now)
            # The recipient sees the inbox row and acknowledges before "sent" is written.
            await help_.acknowledge(db, user=MANAGER, barn_id=BARN, request_id=doc["id"])
        body = help_.HelpRequestIn.model_validate(_help())
        result = await help_.request_help(db, user=JO, barn_id=BARN, body=body, notify=notify_then_recipient_acks)
        assert result["record"]["state"] == "acknowledged"
        assert result["record"]["acknowledged_by"]["user_id"] == "mgr"
    _run(scenario)


def test_a_retry_after_failed_or_unconfirmed_delivery_tries_again_once(_require_mongo):
    async def scenario(db, call):
        await _turn_on(call, "mgr", "tri")
        body = help_.HelpRequestIn.model_validate(_help())

        async def half(db, doc, now):  # the first recipient is told, then it fails
            first = {**doc, "recipients": doc["recipients"][:1]}
            await help_._notify(db, first, now)
            raise RuntimeError("inbox unavailable")
        failed = await help_.request_help(db, user=JO, barn_id=BARN, body=body, notify=half)
        assert failed["record"]["state"] == "delivery_failed"
        assert [c["user_id"] for c in failed["direct_contact"]] == ["mgr", "tri"]
        retry = await help_.request_help(db, user=JO, barn_id=BARN, body=body)
        assert retry["replayed"] is True and retry["record"]["state"] == "sent" and "direct_contact" not in retry
        notes = await db.notifications.find({"event_id": failed["record"]["id"]}).to_list(10)
        assert sorted(n["user_id"] for n in notes) == ["mgr", "tri"]  # nobody told twice
        # A request stuck before any notice was confirmed also resumes on retry.
        await db.care_help_requests.update_one({"_id": failed["record"]["id"]},
                                               {"$set": {"state": "pending_send", "sent_at": None}})
        again = await help_.request_help(db, user=JO, barn_id=BARN, body=body)
        assert again["record"]["state"] == "sent" and await db.notifications.count_documents({}) == 2
    _run(scenario)


def test_a_replay_still_says_who_to_contact(_require_mongo):
    async def scenario(db, call):
        await _turn_on(call, "tri")
        await db.users.update_one({"id": "tri"}, {"$set": {"barn_id": "barn-z"}})
        first = await call(JO, "POST", "/api/care-help/requests", json=_help())
        assert first.json()["record"]["state"] == "no_recipient"
        replay = await call(JO, "POST", "/api/care-help/requests", json=_help())
        assert replay.json()["replayed"] is True and replay.json()["direct_contact"] == []
    _run(scenario)


def test_turning_it_off_is_not_blocked_by_someone_who_left(_require_mongo):
    async def scenario(db, call):
        await _turn_on(call, "mgr", "tri")
        await db.users.update_one({"id": "tri"}, {"$set": {"role": "groom"}})
        off = await call(MANAGER, "PUT", "/api/care-help/settings",
                         json={"need_help_enabled": False, "recipient_user_ids": ["mgr", "tri"]})
        assert off.status_code == 200, off.text
        assert off.json()["need_help_enabled"] is False and off.json()["recipient_user_ids"] == ["mgr"]
        stale_on = await call(MANAGER, "PUT", "/api/care-help/settings",
                              json={"need_help_enabled": True, "recipient_user_ids": ["mgr", "tri"]})
        assert stale_on.status_code == 422
    _run(scenario)


def test_settings_and_acknowledgement_scope(_require_mongo):
    async def scenario(db, call):
        await _turn_on(call, "mgr")
        assert (await call(JO, "GET", "/api/care-help/settings")).status_code == 403
        row = (await call(JO, "POST", "/api/care-help/requests", json=_help())).json()["record"]
        foreign_mgr = {**PAT, "id": "mgr"}  # same id, other barn
        assert (await call(foreign_mgr, "POST", f"/api/care-help/requests/{row['id']}/acknowledge")).status_code == 404
        # Off now: a retry of the saved request still replays rather than refusing.
        await call(MANAGER, "PUT", "/api/care-help/settings", json={"need_help_enabled": False})
        replay = await call(JO, "POST", "/api/care-help/requests", json=_help())
        assert replay.status_code == 200 and replay.json()["replayed"] is True
    _run(scenario)
