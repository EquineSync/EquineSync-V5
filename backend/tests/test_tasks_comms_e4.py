"""G1 WS-E tasks and communications (ES-FEAT-TASKS-011 quiet hours, -013
schedule conflict handling, -014 time zones; ES-FEAT-COMMUNICATIONS-009 read
acknowledgment, -010 attachments). In-process, plus one motor-level test for
the dispatcher's quiet-hours hold."""
from __future__ import annotations

import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import motor.motor_asyncio

from core.auth import create_token
from core.barn_clock import local_day_bounds, quiet_hours_state, zone_for

BARN = "barn_e4"


def _headers(user_id: str, role: str, barn: str = BARN):
    return {"Authorization": f"Bearer {create_token(user_id, role, barn)}"}


def _seed(db):
    db.barns.insert_one({"id": BARN, "name": "E4 Barn", "status": "active"})
    db.barn.insert_one({"id": BARN, "name": "E4 Barn", "timezone": "America/Los_Angeles"})
    for uid, role, name, barn in (("e4_admin", "admin", "Ada Admin", BARN), ("e4_mgr", "barn_manager", "Max Manager", BARN), ("e4_groom", "groom", "Gus Groom", BARN), ("stranger", "admin", "Sam Stranger", "barn_other")):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": name, "role": role, "barn_id": barn,
                             "email_verified": True, "account_status": "active", "role_status": "active"})


def test_quiet_hours_state_and_local_day_bounds_are_pure():
    tz = zone_for("America/Los_Angeles")
    # 2026-10-01 12:00Z is 05:00 PDT: the local day runs 07:00Z to 07:00Z next day
    start, end = local_day_bounds(datetime(2026, 10, 1, 12, tzinfo=timezone.utc), tz)
    assert (start.isoformat(), end.isoformat()) == ("2026-10-01T07:00:00+00:00", "2026-10-02T07:00:00+00:00")
    settings = {"timezone": "America/Los_Angeles", "quiet_hours_enabled": True, "quiet_hours_start": "21:00", "quiet_hours_end": "06:30"}
    night = datetime(2026, 10, 2, 5, 0, tzinfo=timezone.utc)   # 22:00 PDT
    dawn = datetime(2026, 10, 2, 13, 0, tzinfo=timezone.utc)   # 06:00 PDT
    day = datetime(2026, 10, 2, 17, 0, tzinfo=timezone.utc)    # 10:00 PDT
    assert quiet_hours_state(settings, night)["active"] and quiet_hours_state(settings, night)["until"] == datetime(2026, 10, 2, 13, 30, tzinfo=timezone.utc)
    assert quiet_hours_state(settings, dawn)["active"]
    assert not quiet_hours_state(settings, day)["active"]
    assert not quiet_hours_state({**settings, "quiet_hours_enabled": False}, night)["active"]


def test_the_23_hour_spring_day_in_us_central_has_both_bounds_as_utc_instants():
    """The lead (issue #1749 item 5, 28 Nov 2026): "No test pins a 23-hour or a 25-hour day." and "the US Central
    spring day (23 hours) and autumn day (25 hours), each asserting both bounds as UTC instants. They pin today's
    behaviour". 9 March 2031: the clocks go forward at 2 am, so the day runs from midnight CST (06:00Z) to midnight
    CDT (05:00Z on the 10th), read from before the change, from after it, and from the day's last minute."""
    tz = zone_for("America/Chicago")
    for anchor in (datetime(2031, 3, 9, 6, 30, tzinfo=timezone.utc), datetime(2031, 3, 9, 17, 0, tzinfo=timezone.utc),
                   datetime(2031, 3, 10, 4, 59, tzinfo=timezone.utc)):
        start, end = local_day_bounds(anchor, tz)
        assert (start.isoformat(), end.isoformat()) == ("2031-03-09T06:00:00+00:00", "2031-03-10T05:00:00+00:00")
        assert end - start == timedelta(hours=23)


def test_the_25_hour_autumn_day_in_us_central_has_both_bounds_as_utc_instants():
    """The lead (issue #1749 item 5, 28 Nov 2026): "the US Central spring day (23 hours) and autumn day (25 hours),
    each asserting both bounds as UTC instants." 2 November 2031: the clocks go back at 2 am, so the day runs from
    midnight CDT (05:00Z) to midnight CST (06:00Z on the 3rd), read from before the change, from inside the repeated
    hour, and from the day's last minute."""
    tz = zone_for("America/Chicago")
    for anchor in (datetime(2031, 11, 2, 5, 30, tzinfo=timezone.utc), datetime(2031, 11, 2, 7, 30, tzinfo=timezone.utc),
                   datetime(2031, 11, 3, 5, 59, tzinfo=timezone.utc)):
        start, end = local_day_bounds(anchor, tz)
        assert (start.isoformat(), end.isoformat()) == ("2031-11-02T05:00:00+00:00", "2031-11-03T06:00:00+00:00")
        assert end - start == timedelta(hours=25)
    assert zone_for("Not/AZone").key == "UTC"


def test_barn_settings_validate_the_clock_and_today_uses_the_barn_day(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    admin = _headers("e4_admin", "admin")
    assert client.put("/api/barn", headers=admin, json={"name": "E4 Barn", "timezone": "Mars/Olympus"}).status_code == 422
    assert client.put("/api/barn", headers=admin, json={"name": "E4 Barn", "timezone": "America/Los_Angeles", "quiet_hours_enabled": True, "quiet_hours_start": "9pm", "quiet_hours_end": "06:30"}).status_code == 422
    saved = client.put("/api/barn", headers=admin, json={"name": "E4 Barn", "timezone": "America/Los_Angeles", "quiet_hours_enabled": True, "quiet_hours_start": "21:00", "quiet_hours_end": "06:30"})
    assert saved.status_code == 200 and saved.json()["quiet_hours_enabled"] is True
    now = datetime.now(timezone.utc)
    for tid, sched, status in (("t_in", "2026-10-01T20:00:00+00:00", "completed"),   # 13:00 PDT on 1 Oct
                               ("t_before", "2026-10-01T05:00:00+00:00", "completed")):  # 22:00 PDT on 30 Sep: the UTC day says 1 Oct, the barn says 30 Sep
        db.tasks.insert_one({"id": tid, "tenant_id": "default", "barn_id": BARN, "category": "feed", "title": tid, "linked_horse_ids": [],
                             "scheduled_at": sched, "window_start": sched, "window_end": sched, "status": status, "priority": "standard",
                             "created_at": now.isoformat(), "updated_at": now.isoformat()})
    today = client.get("/api/tasks/today?date=2026-10-01T12:00:00%2B00:00", headers=admin)
    assert today.status_code == 200, today.text
    body = today.json()
    assert body["timezone"] == "America/Los_Angeles" and body["local_date"] == "2026-10-01" and body["anchor_date"] == "2026-10-01T07:00:00+00:00"
    ids = {t["id"] for g in body["groups"].values() for t in g}
    assert "t_in" in ids and "t_before" not in ids


def test_scheduling_over_a_conflict_needs_a_reason_and_is_listed(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    admin = _headers("e4_admin", "admin")
    at = (datetime.now(timezone.utc) + timedelta(days=2)).replace(minute=0, second=0, microsecond=0).isoformat()
    base = {"title": "Turnout north field", "category": "turnout_out", "scheduled_at": at, "assignee_user_id": "e4_groom", "window_minutes_before": 15, "window_minutes_after": 30}
    first = client.post("/api/tasks", headers=admin, json=base)
    assert first.status_code == 200, first.text
    clash = client.post("/api/tasks", headers=admin, json={**base, "title": "Farrier hold"})
    assert clash.status_code == 409 and clash.json()["detail"]["code"] == "schedule_conflict_review_required"
    assert client.post("/api/tasks", headers=admin, json={**base, "title": "Farrier hold", "allow_schedule_conflict": True}).status_code == 422
    over = client.post("/api/tasks", headers=admin, json={**base, "title": "Farrier hold", "allow_schedule_conflict": True, "conflict_override_reason": "Gus holds while the farrier works; turnout after"})
    assert over.status_code == 200, over.text
    task = over.json()["task"]
    assert task["schedule_conflict_state"] == "override_accepted" and task["schedule_conflict_override_reason"].startswith("Gus holds") and task["schedule_conflict_override_by_name"] == "Ada Admin"
    listed = client.get("/api/tasks/conflicts", headers=admin)
    assert listed.status_code == 200 and [t["id"] for t in listed.json()["items"]] == [task["id"]]


def test_messages_carry_attachments_and_read_acknowledgments(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    admin, mgr, groom = _headers("e4_admin", "admin"), _headers("e4_mgr", "barn_manager"), _headers("e4_groom", "groom")
    assert client.post("/api/messages/attachments/upload-intent", headers=admin, json={"filename": "x.exe", "mime_type": "application/x-msdownload", "byte_size": 10}).status_code == 400
    intent = client.post("/api/messages/attachments/upload-intent", headers=admin, json={"filename": "schedule.pdf", "mime_type": "application/pdf", "byte_size": 1234})
    assert intent.status_code == 201, intent.text
    att = intent.json()["attachment"]
    # not confirmed yet: refused on send
    assert client.post("/api/messages", headers=admin, json={"subject": "Farrier Friday", "body": "Bring Comet in", "attachment_ids": [att["id"]]}).status_code == 422
    assert client.post(f"/api/messages/attachments/{att['id']}/confirm", headers=mgr, json={"byte_size": 1234}).status_code == 404  # not the uploader
    assert client.post(f"/api/messages/attachments/{att['id']}/confirm", headers=admin, json={"byte_size": 9}).status_code == 409
    assert client.post(f"/api/messages/attachments/{att['id']}/confirm", headers=admin, json={"byte_size": 1234, "sha256": "a" * 64}).status_code == 200
    sent = client.post("/api/messages", headers=admin, json={"subject": "Farrier Friday", "body": "Bring Comet in", "attachment_ids": [att["id"]]})
    assert sent.status_code == 200, sent.text
    msg = sent.json()
    assert msg["attachments"] == [{"id": att["id"], "filename": "schedule.pdf", "mime_type": "application/pdf", "byte_size": 1234}] and msg["read_by"] == []
    # an attachment binds once
    assert client.post("/api/messages", headers=admin, json={"subject": "Again", "body": "x", "attachment_ids": [att["id"]]}).status_code == 422
    dl = client.get(f"/api/messages/{msg['id']}/attachments/{att['id']}/download", headers=groom)
    assert dl.status_code == 200 and dl.json()["filename"] == "schedule.pdf" and dl.json()["url"]
    assert client.get(f"/api/messages/{msg['id']}/attachments/{att['id']}/download", headers=_headers("stranger", "admin", "barn_other")).status_code == 404

    # read acknowledgment: not by the sender; once per reader; the sender sees it
    assert client.post(f"/api/messages/{msg['id']}/read", headers=admin).status_code == 409
    acked = client.post(f"/api/messages/{msg['id']}/read", headers=groom)
    assert acked.status_code == 200 and [r["name"] for r in acked.json()["read_by"]] == ["Gus Groom"] and acked.json()["read"] is True
    assert len(client.post(f"/api/messages/{msg['id']}/read", headers=groom).json()["read_by"]) == 1
    client.post(f"/api/messages/{msg['id']}/read", headers=mgr)
    inbox = {m["id"]: m for m in client.get("/api/messages", headers=admin).json()}
    assert [r["user_id"] for r in inbox[msg["id"]]["read_by"]] == ["e4_groom", "e4_mgr"]
    assert "delivery_recipient_policy" not in inbox[msg["id"]]


def test_dispatcher_holds_email_during_quiet_hours_and_sends_after():
    import notifications as N

    async def run():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        tag = uuid.uuid4().hex[:8]
        # A private database: the app's background dispatcher (booted by
        # conftest) polls the shared one and must not drain these events.
        db = client[f"{os.environ.get('DB_NAME', 'equinesync_test')}_qh_{tag}"]
        barn = f"barn_qh_{tag}"
        tz = ZoneInfo("America/Chicago")
        now_local = datetime.now(timezone.utc).astimezone(tz)
        start = (now_local - timedelta(hours=1)).strftime("%H:%M")
        end = (now_local + timedelta(hours=1)).strftime("%H:%M")
        await db.barn.insert_one({"id": barn, "timezone": "America/Chicago", "quiet_hours_enabled": True, "quiet_hours_start": start, "quiet_hours_end": end})
        await db.users.insert_one({"id": f"mgr_{tag}", "barn_id": barn, "role": "barn_manager", "email": f"mgr_{tag}@example.test", "full_name": "Quiet Manager"})
        emails = []

        async def fake_email(_db, uid, _event, _mailer, to_email=None):
            emails.append(uid)
        real = N._deliver_email
        N._deliver_email = fake_email
        try:
            ev_id = f"ev_{tag}"
            await db.task_events.insert_one({"id": ev_id, "tenant_id": "default", "barn_id": barn, "event_type": "task.skipped", "category": "medication",
                                             "occurred_at": datetime.now(timezone.utc).isoformat(), "payload_snapshot": {"title": "Evening bute", "priority": "standard"}})
            await N.drain_once(db)
            ev = await db.task_events.find_one({"id": ev_id}, {"_id": 0})
            assert ev.get("dispatched_at") is None and ev.get("hold_until") and ev.get("inbox_delivered_at") and ev.get("held_channels") == ["email"]
            assert await db.notifications.count_documents({"user_id": f"mgr_{tag}", "event_id": ev_id}) == 1
            assert emails == []
            await N.drain_once(db)  # still held
            assert (await db.task_events.find_one({"id": ev_id}, {"_id": 0})).get("dispatched_at") is None
            # morning: quiet hours are over and the hold has passed
            await db.barn.update_one({"id": barn}, {"$set": {"quiet_hours_start": (now_local + timedelta(hours=2)).strftime("%H:%M"), "quiet_hours_end": (now_local + timedelta(hours=3)).strftime("%H:%M")}})
            await db.task_events.update_one({"id": ev_id}, {"$set": {"hold_until": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()}})
            await N.drain_once(db)
            ev = await db.task_events.find_one({"id": ev_id}, {"_id": 0})
            assert ev.get("dispatched_at") and ev.get("held_until") and "email" in ev.get("dispatched_channels", [])
            assert emails == [f"mgr_{tag}"]
            assert await db.notifications.count_documents({"user_id": f"mgr_{tag}", "event_id": ev_id}) == 1  # the inbox went once
            # a critical event is never held, even inside the window
            await db.barn.update_one({"id": barn}, {"$set": {"quiet_hours_start": start, "quiet_hours_end": end}})
            crit_id = f"crit_{tag}"
            await db.task_events.insert_one({"id": crit_id, "tenant_id": "default", "barn_id": barn, "event_type": "task.skipped", "category": "medication",
                                             "occurred_at": datetime.now(timezone.utc).isoformat(), "payload_snapshot": {"title": "Bute now", "priority": "critical"}})
            await N.drain_once(db)
            assert (await db.task_events.find_one({"id": crit_id}, {"_id": 0})).get("dispatched_at")
            assert emails == [f"mgr_{tag}", f"mgr_{tag}"]
        finally:
            N._deliver_email = real
            await client.drop_database(db.name)
            client.close()

    asyncio.run(run())
