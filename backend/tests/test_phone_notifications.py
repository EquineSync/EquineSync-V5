"""Phone notifications PR 1 (COMMS_FEATURES=phone_notifications): a push for the notices that matter now.

The lead's answers (#1701, 8021908937) on the design (8021564125): safety, welfare and emergency notices always reach
the phone, at any hour, and can't be turned off; same-day changes reach it too, wait out quiet hours, and can be
turned off by category. A pass reads committed in-app notice rows and pushes to that row's reader only.

Real MongoDB: a private database per test for the sender (the session's dispatcher loop works on the app's own
database, so it never sees these rows), and the app's own database for the routes. Nothing leaves the machine:
Google's endpoint is replaced (``fcm_push.send_message``, or only its HTTP transport), the service account is never
read, and no mailer is ever passed.
"""
from __future__ import annotations

import asyncio
import json
import os
import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx
import motor.motor_asyncio
import pytest

import notifications as N
from core import fcm_push, in_app_notices, lock_screen
from core import phone_notifications as phone

pytestmark = pytest.mark.usefixtures("_require_mongo")

BARN = "barn_phone"
SAFETY_PREVIEW = "Urgent barn update. Please open EquineSync for details."
SAME_DAY_PREVIEW = "You have a new update. Open EquineSync to see it."
GENERIC = {"type": "update", "privacy": "generic"}
REFUSAL = "Safety, welfare and emergency notices always reach your phone."
REAL_SEND = fcm_push.send_message   # kept before any test replaces it; only ever called with a stand-in transport
ACCEPTED = {"provider": "fcm", "http_status": 200, "provider_ok": True, "message_id_present": True}
FAKE_BEARER = "test-bearer-never-a-real-token"   # what the stand-in service account hands out; no request is made


# ------------------------------------------------------------------ the stand-in for Google

class Google:
    """Stands in for FCM: records each send, answers per token (accepted unless told otherwise)."""

    def __init__(self):
        self.sent = []
        self.answers = {}
        self.configured = True
        self.bearers = []          # the bearer each send was given
        self.token_fetches = []    # each access_token() call: whether it ran off the event loop's thread
        self.on_send = None        # an async hook run as each send starts (it sees the delivery as it stands)

    async def send_message(self, token, *, title, body, data=None, bearer=None, **_):
        self.sent.append({"token": token, "title": title, "body": body, "data": dict(data or {})})
        self.bearers.append(bearer)
        if self.on_send is not None:
            await self.on_send(token)
        answer = self.answers.get(token, ACCEPTED)
        if isinstance(answer, Exception):
            raise answer
        return dict(answer)

    def tokens(self):
        return [s["token"] for s in self.sent]


@pytest.fixture(autouse=True)
def google(monkeypatch):
    fake = Google()
    monkeypatch.setattr(fcm_push, "send_message", fake.send_message)
    monkeypatch.setattr(fcm_push, "fcm_configured", lambda: fake.configured)

    import threading
    loop_thread = threading.get_ident()

    def stand_in_service_account():
        # Never the real one: it would read the service-account file and ask Google for a token.
        fake.token_fetches.append(threading.get_ident() != loop_thread)
        return FAKE_BEARER
    monkeypatch.setattr(fcm_push, "access_token", stand_in_service_account)
    for name in ("FCM_PROJECT_ID", "FCM_SERVICE_ACCOUNT_FILE", "GOOGLE_APPLICATION_CREDENTIALS"):
        monkeypatch.delenv(name, raising=False)
    return fake


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "phone_notifications")


# ------------------------------------------------------------------ a private database

def run(check):
    async def go():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = client[f"{os.environ.get('DB_NAME', 'equinesync_test')}_ph_{uuid.uuid4().hex[:8]}"]
        try:
            await check(db)
        finally:
            await client.drop_database(db.name)
            client.close()
    asyncio.run(go())


def utc_now():
    return datetime.now(timezone.utc)


def iso(dt):
    return dt.astimezone(timezone.utc).isoformat()


async def person(db, uid, role="barn_manager", **extra):
    await db.users.insert_one({"id": uid, "barn_id": BARN, "role": role, "full_name": uid.replace("_", " ").title(),
                               "email": f"{uid}@example.test", "account_status": "active", **extra})
    return uid


async def phone_of(db, uid, n=1, **extra):
    """``n`` enabled FCM registrations for this person; the tokens carry nothing of theirs."""
    tokens = []
    for _ in range(n):
        token = "fcm:" + uuid.uuid4().hex + uuid.uuid4().hex
        await db.push_device_tokens.insert_one({
            "user_id": uid, "provider": "fcm", "platform": "ios", "push_token": token,
            "token_hash": N._token_hash(token), "token_hash_short": N._token_hash(token)[:12], "enabled": True,
            "updated_at": iso(utc_now()), **extra})
        tokens.append(token)
    return tokens


async def switched_on(db, at=None):
    """The first pass with the switch on records when it was first seen on; only rows written after it count."""
    await phone.send_pass(db, now=at)


async def pushes(db):
    return {d["_id"]: d for d in await db[N.DELIVERY_COLLECTION].find({"channel": "push"}).to_list(None)}


def key(notice_id, uid):
    return N._delivery_key(notice_id, uid, "push")


async def record_of(db, notice_id, uid):
    """The push delivery record for this notice and reader, or {} when there is none."""
    return await db[N.DELIVERY_COLLECTION].find_one({"_id": key(notice_id, uid)}) or {}


async def notice(db, uid, nid=None, *, event_type="incident.escalated", created_at=None, **extra):
    """A notice row as the writers make it, through the one in-app notice writer."""
    nid = nid or f"n_{uuid.uuid4().hex[:8]}"
    stamp = iso(created_at or utc_now())
    await in_app_notices.insert_one(db, {
        "_id": nid, "id": nid, "user_id": uid, "event_id": f"ev_{nid}", "barn_id": BARN, "event_type": event_type,
        "category": extra.pop("category", "community_help"), "title": extra.pop("title", "Incident escalated to vet: Colic"),
        "summary": "Comet is down in stall 4", "occurred_at": stamp, "read_at": None, "created_at": stamp, **extra})
    return nid


# ------------------------------------------------------------------ the event writers, as they run

async def write_incident(db, reader, mp):
    from core.community_help import notify_users   # what POST /incidents/{id}/escalate calls
    await notify_users(db, [reader], event_type="incident.escalated",
                       title="Incident escalated to vet: Colic in stall 4", summary="Comet is down",
                       barn_id=BARN, resource_id="inc_1", horse_ids=["h_comet"])


async def write_missed_care(db, reader, mp):
    from core.community_help import notify_users   # the notice shape core/care_lifecycle's miss sweep writes
    await notify_users(db, [reader], event_type="care.missed", title="1 care task missed",
                       summary="Evening bute for Comet. Open Today's Tasks to acknowledge each one.",
                       barn_id=BARN, resource_id="miss_1", horse_ids=["h_comet"])


async def write_help(db, reader, mp, *, urgency="urgent", help_id="help_1"):
    from core import care_help
    await care_help._notify(db, {
        "_id": help_id, "id": help_id, "barn_id": BARN, "urgency": urgency,
        "requested_by": {"user_id": "groom_jo", "name": "Jo Groom"}, "recipients": [{"user_id": reader}],
        "message": "Comet is cast in his stall", "task_id": None, "horse_id": "h_comet"}, utc_now())


async def write_urgent_change(db, reader, mp):
    from core import care_instruction_reviews as cir
    await cir._notify(db, key="cic_urgent", event="urgent_change",
                      horse={"id": "h_comet", "barn_id": BARN, "name": "Comet"}, recipients=[reader],
                      title="Urgent care instruction change for Comet", summary="feeding: no grain tonight")


async def write_review(db, reader, mp, *, urgent=True, horse="h_comet"):
    """A recorded change to a horse's care instructions; its review notice goes to the worker on its tasks."""
    from core import care_instruction_reviews as cir

    async def workers(*_a, **_k):
        return [reader]

    async def nobody(*_a, **_k):
        return []
    mp.setattr(cir, "affected_workers", workers)
    mp.setattr(cir, "_role_holders", nobody)
    await cir.record_change(db, horse={"id": horse, "barn_id": BARN, "name": horse.title()},
                            actor={"id": "mgr_author", "full_name": "Author"}, source="care_plan_change",
                            source_id=f"cpc_{horse}", paths=["feeding.amount"], urgent=urgent)


async def write_utility_failure(db, reader, mp, *, backup=None):
    from core import facility_maintenance as fm

    async def contacts(*_a, **_k):
        return {"primary": {"user_id": reader}, "backup": {"user_id": backup} if backup else None}
    mp.setattr(fm, "facility_contacts", contacts)
    await fm.escalate_utility_failure(db, {"id": "fmi_1", "barn_id": BARN, "utility_kind": "water",
                                           "description": "No water in barn B", "affected": {}}, {"id": "groom_rep"})


async def write_missed_medication(db, reader, mp, *, outcome="refused"):
    """The dispatcher writes it: a medication task recorded skipped (or refused), to barn management."""
    async def no_email(*_a, **_k):
        return N.EMAIL_NOT_CONFIGURED
    mp.setattr(N, "_deliver_email", no_email)
    await db.task_events.insert_one({"id": f"ev_{uuid.uuid4().hex[:8]}", "tenant_id": "default", "barn_id": BARN,
                                     "event_type": "task.skipped", "category": "medication",
                                     "occurred_at": iso(utc_now()), "actor_user_id": "groom_actor",
                                     "payload_snapshot": {"title": "Evening bute for Comet", "outcome": outcome}})
    await N.drain_once(db)


async def write_location(db, reader, mp, *, status="unavailable"):
    from core import barn_members
    from core import facility_locations as fl

    async def staff(*_a, **_k):
        return [reader]
    mp.setattr(barn_members, "member_ids", staff)
    await fl.notify_status(db, {"id": "loc_4", "barn_id": BARN, "version": 2, "name": "Stall 4", "status": status,
                                "status_reason": "Strangles case"}, {"id": "mgr_actor"})


def noon_zone():
    """A fixed-offset zone where it is noon now, so a visit can move later the same day whenever this runs."""
    for offset in range(-12, 15):
        name = "Etc/GMT" + ("" if offset == 0 else f"{-offset:+d}")
        if datetime.now(ZoneInfo(name)).hour == 12:
            return name
    raise AssertionError("no zone at noon")


def at_local(zone, days, hour, minute=0):
    z = ZoneInfo(zone)
    d = datetime.now(z).date() + timedelta(days=days)
    return iso(datetime(d.year, d.month, d.day, hour, minute, tzinfo=z))


def exact(when):
    return {"mode": "exact", "at": when}


async def _moved_visit(db, mp, visit_id, operation_id, before, after):
    mp.setenv("PROVIDER_FEATURES", "directory,directory_bookings,visit_requests")
    visit = {"id": visit_id, "provider_user_id": "vet_1", "barn_id": BARN, "horse_ids": ["h_comet"], "status": "planned",
             "revision": 2, "operation_id": operation_id, "timing": after,
             "timing_history": [{"timing": before, "replaced_at": iso(utc_now()), "by": "vet_1", "reason": None}]}
    await db.provider_visits.insert_one(dict(visit))
    return visit


async def write_booking_moved(db, reader, mp, *, before=None, after=None, zone=None, n=1):
    """A provider moves a booked visit (routes/provider_visits.py reschedule, then this hook)."""
    from core import provider_booking_requests as bk
    zone = zone or noon_zone()
    await db.barns.update_one({"id": BARN}, {"$set": {"id": BARN, "name": "Phone Barn", "timezone": zone}}, upsert=True)
    before = before or exact(at_local(zone, 0, 14))
    after = after or exact(at_local(zone, 0, 16))
    visit = await _moved_visit(db, mp, f"pv_b{n}", f"booking-pbk_{n}", before, after)
    await db.provider_booking_requests.insert_one({
        "id": f"pbk_{n}", "provider_user_id": "vet_1", "provider_name": "Dr Vet", "status": "planned",
        "visit_id": f"pv_b{n}",
        "accepted_timing": before, "requester_user_id": reader, "service": {"name": "Spring vaccinations"},
        "horse_ids": ["h_comet"]})
    assert await bk.visit_changed(db, visit, "rescheduled") == 1


async def write_group_moved(db, reader, mp, *, before=None, after=None):
    """A provider moves a barn's group visit; the owner side is told."""
    from core import provider_visit_requests as vr
    zone = noon_zone()
    await db.barns.update_one({"id": BARN}, {"$set": {"id": BARN, "name": "Phone Barn", "timezone": zone}}, upsert=True)
    before = before or exact(at_local(zone, 0, 14))
    after = after or exact(at_local(zone, 0, 16))
    visit = await _moved_visit(db, mp, "pv_g1", "visit-request-pvr_1", before, after)
    await db.provider_visit_requests.insert_one({
        "id": "pvr_1", "visit_id": "pv_g1", "source": {"kind": "care_group_visit"}, "provider_user_id": "vet_1",
        "provider_name": "Dr Vet", "horse_ids": ["h_comet"], "category": "vet", "requested_by": "mgr_x"})
    await db.horses.insert_one({"id": "h_comet", "barn_id": BARN, "name": "Comet"})

    async def owners(*_a, **_k):
        return [reader]
    mp.setattr(vr, "_owner_side", owners)
    assert await vr.visit_changed(db, visit, "rescheduled") == 1


EVENTS = {
    "incident_escalated": (write_incident, "safety"),
    "missed_care": (write_missed_care, "safety"),
    "urgent_help": (write_help, "safety"),
    "urgent_instruction_change": (write_urgent_change, "safety"),
    "urgent_review_needed": (write_review, "safety"),
    "utility_failure": (write_utility_failure, "safety"),
    "missed_medication": (write_missed_medication, "same_day"),
    "facility_closure": (write_location, "same_day"),
    "visit_moved_later_booking": (write_booking_moved, "same_day"),
    "visit_moved_later_group": (write_group_moved, "same_day"),
}


# ------------------------------------------------------------------ the switch

def test_the_switch_is_off_unless_set():
    assert phone.enabled({}) is False
    assert phone.enabled({"COMMS_FEATURES": "dispatch_ledger"}) is False
    assert phone.enabled({"COMMS_FEATURES": "dispatch_ledger, phone_notifications"}) is True


def test_switch_off_nothing_is_sent_or_written_and_the_rows_are_as_before(google, monkeypatch):
    monkeypatch.delenv("COMMS_FEATURES", raising=False)

    async def check(db):
        reader = await person(db, "reader_1")
        await phone_of(db, reader)
        for write, _cls in EVENTS.values():
            await write(db, reader, monkeypatch)
        rows = await db.notifications.find({"user_id": reader}, {"_id": 0}).to_list(None)
        assert len(rows) == len(EVENTS)
        for row in rows:   # no flag the sender reads is written while it is off
            assert not {"urgent", "location_status", "moved_later_today"} & set(row), row["event_type"]
        assert await phone.send_pass(db) == {}

        async def never(*_a, **_k):
            raise AssertionError("no pass runs while the switch is off")
        real_pass = phone.send_pass
        monkeypatch.setattr(phone, "send_pass", never)
        await N._phone_pass(db)
        assert google.sent == []
        assert await db[N.DELIVERY_COLLECTION].count_documents({"channel": "push"}) == 0
        assert phone.STATE_COLLECTION not in await db.list_collection_names()
        # Turned on, only what is written from then on is pushed: none of the rows above.
        monkeypatch.setattr(phone, "send_pass", real_pass)
        monkeypatch.setenv("COMMS_FEATURES", "phone_notifications")
        await switched_on(db)
        await phone.send_pass(db)
        assert google.sent == []
        await write_incident(db, reader, monkeypatch)
        await phone.send_pass(db)
        assert len(google.sent) == 1 and google.sent[0]["body"] == SAFETY_PREVIEW
    run(check)


# ------------------------------------------------------------------ the classes, and who gets each push

@pytest.mark.parametrize("event", sorted(EVENTS))
def test_each_event_pushes_its_rows_reader_once_and_nobody_else(on, google, monkeypatch, event):
    write, cls = EVENTS[event]

    async def check(db):
        reader = await person(db, "reader_1")
        bystander = await person(db, "groom_other", role="groom")
        [token] = await phone_of(db, reader)
        await phone_of(db, bystander)
        await switched_on(db)
        await write(db, reader, monkeypatch)
        [row] = await db.notifications.find({}, {"_id": 0}).to_list(None)
        assert row["user_id"] == reader
        await phone.send_pass(db)
        await phone.send_pass(db)   # a later pass sends nothing again
        assert google.tokens() == [token]
        assert google.sent[0]["body"] == (SAFETY_PREVIEW if cls == "safety" else SAME_DAY_PREVIEW)
        records = await pushes(db)
        assert list(records) == [key(row["id"], reader)]
        [record] = records.values()
        assert record["state"] == "accepted" and record["device_count"] == 1
        assert record["class"] == cls and record["notice_id"] == row["id"] and record["user_id"] == reader
    run(check)


def test_a_row_c47_held_gets_no_push_and_a_guardians_copy_gets_its_own(google, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "phone_notifications,minor_sender_policy")
    from core import care_item_instructions, minor_communication
    resolved = {"teen": {"user_id": "teen", "rule": "guardian_copy", "guardian_user_ids": ["mom"]},
                "alone": {"user_id": "alone", "rule": "guardian_copy", "guardian_user_ids": []}}

    async def resolve(_db, *, barn_id, user_ids):
        return [resolved[u] for u in user_ids if u in resolved]

    async def stands(*_a, **_k):
        return True
    monkeypatch.setattr(minor_communication, "resolve_minor_recipients", resolve)
    monkeypatch.setattr(care_item_instructions, "guardian_stands_for_minor", stands)

    async def check(db):
        tokens = {}
        for uid in ("teen", "mom", "alone", "bystander"):
            await person(db, uid, role="rider")
            [tokens[uid]] = await phone_of(db, uid)
        await switched_on(db)
        await write_incident(db, "teen", monkeypatch)
        from core.community_help import notify_users
        await notify_users(db, ["alone"], event_type="incident.escalated", title="Incident escalated", summary="",
                           barn_id=BARN, resource_id="inc_2")
        rows = {r["user_id"]: r for r in await db.notifications.find({}, {"_id": 0}).to_list(None)}
        assert set(rows) == {"teen", "mom"} and rows["mom"]["guardian_copy_for"] == "teen"   # "alone" was held
        await phone.send_pass(db)
        assert sorted(google.tokens()) == sorted([tokens["teen"], tokens["mom"]])
        assert set(await pushes(db)) == {key(rows["teen"]["id"], "teen"), key(rows["mom"]["id"], "mom")}
    run(check)


def test_urgent_help_pushes_routine_help_does_not_and_the_row_says_it_is_urgent(on, google, monkeypatch):
    async def check(db):
        [urgent_token] = await phone_of(db, await person(db, "reader_a"))
        await phone_of(db, await person(db, "reader_b"))
        await switched_on(db)
        await write_help(db, "reader_a", monkeypatch, urgency="urgent", help_id="help_u")
        await write_help(db, "reader_b", monkeypatch, urgency="routine", help_id="help_r")
        urgent = await db.notifications.find_one({"user_id": "reader_a"})
        routine = await db.notifications.find_one({"user_id": "reader_b"})
        assert urgent.get("urgent") is True and urgent["title"].startswith("Urgent: ")
        assert "urgent" not in routine
        await phone.send_pass(db)
        assert google.tokens() == [urgent_token]
        assert set(await pushes(db)) == {key(urgent["id"], "reader_a")}
    run(check)


def test_community_help_alerts_stay_in_the_app(on, google, monkeypatch):
    async def check(db):
        await phone_of(db, await person(db, "reader_1"))
        await switched_on(db)
        from core.community_help import notify_users
        for event_type in ("community_help.alert", "community_help.alert_copy", "community_help.alert_escalated"):
            await notify_users(db, ["reader_1"], event_type=event_type, title="Loose horse on Mill Road", summary="",
                               barn_id=BARN, resource_id=f"alert_{event_type}")
        await write_help(db, "reader_1", monkeypatch, urgency="urgent")   # a staff Need Help request marked urgent
        help_row = await db.notifications.find_one({"user_id": "reader_1", "event_type": "care.help_requested"})
        await phone.send_pass(db)
        assert len(google.sent) == 1 and set(await pushes(db)) == {key(help_row["id"], "reader_1")}
    run(check)


def test_a_review_notice_pushes_only_for_an_urgent_change_and_its_row_says_so(on, google, monkeypatch):
    async def check(db):
        [token] = await phone_of(db, await person(db, "reader_1"))
        await switched_on(db)
        await write_review(db, "reader_1", monkeypatch, urgent=True, horse="h_comet")
        await write_review(db, "reader_1", monkeypatch, urgent=False, horse="h_duke")
        rows = {r["subject_horse_ids"][0]: r for r in await db.notifications.find({}, {"_id": 0}).to_list(None)}
        assert {r["event_type"] for r in rows.values()} == {"care_instruction_review.review_needed"}
        assert rows["h_comet"].get("urgent") is True and "urgent" not in rows["h_duke"]
        await phone.send_pass(db)
        assert google.tokens() == [token]
        assert set(await pushes(db)) == {key(rows["h_comet"]["id"], "reader_1")}
    run(check)


def test_a_utility_failure_pushes_the_leads_it_reaches_and_nobody_else(on, google, monkeypatch):
    async def check(db):
        tokens = {uid: (await phone_of(db, await person(db, uid, role=role)))[0]
                  for uid, role in (("lead_a", "barn_owner"), ("lead_b", "barn_manager"), ("lead_c", "admin"))}
        await switched_on(db)
        await write_utility_failure(db, "lead_a", monkeypatch, backup="lead_b")
        assert {r["user_id"] for r in await db.notifications.find().to_list(None)} == {"lead_a", "lead_b"}
        await phone.send_pass(db)
        assert sorted(google.tokens()) == sorted([tokens["lead_a"], tokens["lead_b"]])
        assert {r["body"] for r in google.sent} == {SAFETY_PREVIEW}
    run(check)


STATUSES = {"unavailable": True, "quarantined": True, "restricted": False, "active": False, "retired": False}


def test_a_location_closing_pushes_and_another_status_does_not(on, google, monkeypatch):
    async def check(db):
        tokens = {}
        for status in STATUSES:
            [tokens[status]] = await phone_of(db, await person(db, f"staff_{status}"))
            await write_location(db, f"staff_{status}", monkeypatch, status=status)
        rows = {r["user_id"].removeprefix("staff_"): r for r in await db.notifications.find({}, {"_id": 0}).to_list(None)}
        assert set(rows) == set(STATUSES)
        assert {status: row.get("location_status") for status, row in rows.items()} == {s: s for s in STATUSES}
        assert set(await pushes(db)) == set()                 # written before the switch was first seen on
        await db.notifications.delete_many({})
        await switched_on(db)
        for status in STATUSES:
            await write_location(db, f"staff_{status}", monkeypatch, status=status)
        await phone.send_pass(db)
        assert sorted(google.tokens()) == sorted(tokens[s] for s, closes in STATUSES.items() if closes)
        assert {r["body"] for r in google.sent} == {SAME_DAY_PREVIEW}
    run(check)


LOS_ANGELES = "America/Los_Angeles"


def local_day(zone, days):
    """The barn-local calendar date ``days`` from today, as a day-mode visit stores it."""
    return (datetime.now(ZoneInfo(zone)).date() + timedelta(days=days)).isoformat()


def _moves():
    """{move: (the barn's zone, timing before, timing after, moved later today)}."""
    zone = noon_zone()
    return {
        "later_today": (zone, exact(at_local(zone, 0, 14)), exact(at_local(zone, 0, 16)), True),
        "later_today_window": (zone, {"mode": "window", "window_start": at_local(zone, 0, 13),
                                      "window_end": at_local(zone, 0, 15)},
                               {"mode": "window", "window_start": at_local(zone, 0, 17),
                                "window_end": at_local(zone, 0, 19)}, True),
        "earlier_today": (zone, exact(at_local(zone, 0, 16)), exact(at_local(zone, 0, 14)), False),
        "to_another_day": (zone, exact(at_local(zone, 0, 14)), exact(at_local(zone, 1, 9)), False),
        "later_on_another_day": (zone, exact(at_local(zone, 2, 14)), exact(at_local(zone, 2, 16)), False),
        # A barn in Los Angeles: a day-only visit moved to the barn's next local day, and a timed one moved past local
        # midnight (23:30 to 00:30, both the same day in UTC) are moves to another day.
        "day_to_day": (LOS_ANGELES, {"mode": "day", "day": local_day(LOS_ANGELES, 0)},
                       {"mode": "day", "day": local_day(LOS_ANGELES, 1)}, False),
        "past_local_midnight": (LOS_ANGELES, exact(at_local(LOS_ANGELES, 0, 23, 30)),
                                exact(at_local(LOS_ANGELES, 1, 0, 30)), False),
    }


def test_a_visit_moved_later_today_pushes_and_an_earlier_or_another_day_move_does_not(on, google, monkeypatch):
    async def check(db):
        await switched_on(db)
        moves = _moves()
        tokens = {}
        for n, (move, (zone, before, after, _later)) in enumerate(moves.items()):
            [tokens[move]] = await phone_of(db, await person(db, f"owner_{move}", role="horse_owner"))
            await write_booking_moved(db, f"owner_{move}", monkeypatch, before=before, after=after, zone=zone, n=n)
        rows = {r["user_id"].removeprefix("owner_"): r for r in await db.notifications.find({}, {"_id": 0}).to_list(None)}
        assert set(rows) == set(moves)
        assert {r["event_type"] for r in rows.values()} == {"provider_booking_request.visit_moved"}
        later = {move for move, (_z, _b, _a, later_today) in moves.items() if later_today}
        assert {move for move, row in rows.items() if row.get("moved_later_today") is True} == later
        assert all("moved_later_today" not in row for move, row in rows.items() if move not in later)
        await phone.send_pass(db)
        assert sorted(google.tokens()) == sorted(tokens[move] for move in later)
        assert {r["body"] for r in google.sent} == {SAME_DAY_PREVIEW}
    run(check)


# ------------------------------------------------------------------ no backlog

def test_a_row_older_than_thirty_minutes_at_its_first_pickup_is_never_pushed(on, google):
    async def check(db):
        [token] = await phone_of(db, await person(db, "reader_1"))
        await switched_on(db, at=utc_now() - timedelta(hours=2))
        await notice(db, "reader_1", "n_old", created_at=utc_now() - timedelta(minutes=31))
        await notice(db, "reader_1", "n_fresh", created_at=utc_now() - timedelta(minutes=29))
        await phone.send_pass(db)
        await phone.send_pass(db, now=utc_now() + timedelta(hours=1))
        assert google.tokens() == [token]
        assert set(await pushes(db)) == {key("n_fresh", "reader_1")}
    run(check)


def test_a_row_written_before_the_switch_went_on_is_never_pushed_even_after_a_restart(on, google):
    async def check(db):
        await phone_of(db, await person(db, "reader_1"))
        await notice(db, "reader_1", "n_before", created_at=utc_now() - timedelta(minutes=5))
        await phone.send_pass(db)   # the switch is first seen on now
        first = (await db[phone.STATE_COLLECTION].find_one({}) or {}).get("first_seen_on_at")
        assert first
        await phone.send_pass(db, now=utc_now() + timedelta(minutes=1))   # a restart: the time first seen stands
        assert (await db[phone.STATE_COLLECTION].find_one({}) or {}).get("first_seen_on_at") == first
        assert await db[phone.STATE_COLLECTION].count_documents({}) == 1
        assert google.sent == [] and await pushes(db) == {}
        await notice(db, "reader_1", "n_after")
        await phone.send_pass(db)
        assert len(google.sent) == 1 and set(await pushes(db)) == {key("n_after", "reader_1")}
    run(check)


# ------------------------------------------------------------------ quiet hours

def _window_around(now, minutes=60):
    return (now - timedelta(minutes=minutes)).strftime("%H:%M"), (now + timedelta(minutes=minutes)).strftime("%H:%M")


async def barn_quiet(db, now, on_=True):
    start, end = _window_around(now)
    await db.barns.update_one({"id": BARN}, {"$set": {"id": BARN, "name": "Phone Barn", "timezone": "UTC",
                                                      "quiet_hours_enabled": on_, "quiet_hours_start": start,
                                                      "quiet_hours_end": end}}, upsert=True)


def test_a_same_day_push_waits_out_the_barns_quiet_hours_then_goes_even_past_thirty_minutes(on, google):
    async def check(db):
        [token] = await phone_of(db, await person(db, "reader_1"))
        now = utc_now()
        await barn_quiet(db, now)
        await switched_on(db)
        nid = await notice(db, "reader_1", event_type="facility_location.status_changed", category="facility",
                           location_status="quarantined", title="Stall 4 is now quarantined")
        await phone.send_pass(db)
        assert google.sent == []
        record = (await pushes(db)).get(key(nid, "reader_1"))
        assert record and record["state"] == "deferred"
        until = datetime.fromisoformat(record["until"])
        assert record["state"] == "deferred" and record["window"]["source"] == "barn"
        assert until > utc_now() and until - now <= timedelta(minutes=61)
        await phone.send_pass(db, now=until - timedelta(seconds=1))
        assert google.sent == []
        later = until + timedelta(minutes=1)   # past 30 minutes after the row: the rule is for its first pickup only
        assert later - now > timedelta(minutes=30)
        await asyncio.gather(phone.send_pass(db, now=later), phone.send_pass(db, now=later))
        await phone.send_pass(db, now=later + timedelta(minutes=5))
        assert google.tokens() == [token] and google.sent[0]["body"] == SAME_DAY_PREVIEW
        assert (await record_of(db, nid, "reader_1")).get("state") == "accepted"
    run(check)


def test_a_safety_push_goes_at_once_inside_quiet_hours(google, monkeypatch):
    # The reader's own window counts only with recipient_quiet_hours on (and dispatch_ledger, which it needs).
    monkeypatch.setenv("COMMS_FEATURES", "phone_notifications,recipient_quiet_hours,dispatch_ledger")

    async def check(db):
        [token] = await phone_of(db, await person(db, "reader_1"))
        await barn_quiet(db, utc_now())
        own = {"source": "own", "enabled": True, "timezone": "UTC"}
        own["start"], own["end"] = _window_around(utc_now())
        await db.notification_preferences.insert_one({"user_id": "reader_1", "quiet_hours": own})
        await switched_on(db)
        nid = await notice(db, "reader_1", event_type="care.missed", title="1 care task missed")
        held = await notice(db, "reader_1", event_type="facility_location.status_changed", category="facility",
                            location_status="unavailable", title="Stall 4 is now unavailable")
        await phone.send_pass(db)
        assert google.tokens() == [token] and google.sent[0]["body"] == SAFETY_PREVIEW
        assert (await record_of(db, nid, "reader_1")).get("state") == "accepted"
        # The same reader's same-day push in the same pass waits: their own quiet hours do cover now.
        waiting = await record_of(db, held, "reader_1")
        assert waiting.get("state") == "deferred" and (waiting.get("window") or {}).get("source") == "own"
    run(check)


def test_the_readers_own_quiet_hours_beat_the_barns(google, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "phone_notifications,recipient_quiet_hours,dispatch_ledger")

    async def check(db):
        now = utc_now()
        [free_token] = await phone_of(db, await person(db, "own_off"))
        await phone_of(db, await person(db, "own_on"))
        start, end = _window_around(now)
        await db.notification_preferences.insert_many([
            {"user_id": "own_off", "quiet_hours": {"source": "own", "enabled": False, "timezone": "UTC"}},
            {"user_id": "own_on", "quiet_hours": {"source": "own", "enabled": True, "start": start, "end": end,
                                                  "timezone": "UTC"}}])
        await barn_quiet(db, now)   # the barn's quiet hours are on, now
        await switched_on(db)
        free = await notice(db, "own_off", event_type="task.skipped", category="medication", title="Evening bute skipped")
        held = await notice(db, "own_on", event_type="task.skipped", category="medication", title="Evening bute skipped")
        await phone.send_pass(db)
        records = await pushes(db)
        assert google.tokens() == [free_token] and records.get(key(free, "own_off"), {}).get("state") == "accepted"
        assert records.get(key(held, "own_on"), {}).get("state") == "deferred"
        assert records.get(key(held, "own_on"), {}).get("window", {}).get("source") == "own"
    run(check)


# ------------------------------------------------------------------ turned off

def test_a_same_day_category_turned_off_records_turned_off_and_a_safety_one_still_goes(on, google):
    async def check(db):
        [token] = await phone_of(db, await person(db, "reader_1"))
        # Whatever is stored, the safety class is never read from it.
        await db.notification_preferences.insert_one({"user_id": "reader_1", "phone": {
            "same_day": {"missed_medication": False, "facility_closure": True},
            "safety": {"incident_escalated": False}}})
        await switched_on(db)
        off = await notice(db, "reader_1", event_type="task.skipped", category="medication", title="Bute skipped")
        closed = await notice(db, "reader_1", event_type="facility_location.status_changed", category="facility",
                              location_status="unavailable", title="Stall 4 is now unavailable")
        safety = await notice(db, "reader_1", event_type="incident.escalated")
        await phone.send_pass(db)
        records = await pushes(db)
        assert records.get(key(off, "reader_1"), {}).get("state") == "turned_off"
        assert records.get(key(closed, "reader_1"), {}).get("state") == "accepted"
        assert records.get(key(safety, "reader_1"), {}).get("state") == "accepted"
        assert sorted(s["body"] for s in google.sent) == sorted([SAME_DAY_PREVIEW, SAFETY_PREVIEW])
        assert google.tokens() == [token, token]
    run(check)


# ------------------------------------------------------------------ an account that isn't active

@pytest.mark.parametrize("standing", [{"account_status": "suspended"}, {"disabled": True},
                                      {"account_status": "deleted"}, {"role_status": "pending_review"}, None])
def test_an_account_that_is_not_active_gets_no_push(on, google, standing):
    async def check(db):
        if standing is not None:   # None: no account row at all
            await person(db, "reader_1", **standing)
        await phone_of(db, "reader_1")
        await switched_on(db)
        nid = await notice(db, "reader_1", event_type="incident.escalated")
        await phone.send_pass(db)
        assert google.sent == []
        record = (await record_of(db, nid, "reader_1"))
        assert record.get("state") == "not_sent" and record.get("reason") == "account_not_active"
    run(check)


def test_an_account_suspended_while_its_push_waits_gets_none_when_quiet_hours_end(on, google):
    async def check(db):
        await phone_of(db, await person(db, "reader_1"))
        await barn_quiet(db, utc_now())
        await switched_on(db)
        nid = await notice(db, "reader_1", event_type="task.skipped", category="medication", title="Bute skipped")
        await phone.send_pass(db)
        waiting = await record_of(db, nid, "reader_1")
        assert waiting.get("state") == "deferred"
        until = datetime.fromisoformat(waiting["until"])
        await db.users.update_one({"id": "reader_1"}, {"$set": {"account_status": "suspended"}})
        await phone.send_pass(db, now=until + timedelta(minutes=1))
        assert google.sent == []
        assert (await record_of(db, nid, "reader_1")).get("state") == "not_sent"
    run(check)


# ------------------------------------------------------------------ outcomes, kept apart

def test_accepted_says_how_many_devices_fcm_took_and_never_that_it_was_delivered(on, google):
    async def check(db):
        tokens = await phone_of(db, await person(db, "reader_1"), n=2)
        await phone_of(db, "reader_1", enabled=False)                              # signed out: not sent to
        await db.push_device_tokens.insert_one({"user_id": "reader_1", "provider": "expo", "enabled": True,
                                                "expo_push_token": "ExponentPushToken[harness]", "token_hash": "h"})
        await switched_on(db)
        nid = await notice(db, "reader_1")
        await phone.send_pass(db)
        assert sorted(google.tokens()) == sorted(tokens)
        record = (await record_of(db, nid, "reader_1"))
        assert record["state"] == "accepted" and record["device_count"] == 2
        assert not {"delivered", "delivered_at", "read", "read_at"} & set(record)
    run(check)


@pytest.mark.parametrize("case,state", [("refused", "failed"), ("raised", "failed"), ("no_fcm", "not_configured"),
                                        ("no_device", "no_device")])
def test_failed_not_configured_and_no_device_are_each_recorded(on, google, case, state):
    async def check(db):
        uid = await person(db, "reader_1")
        if case != "no_device":
            [token] = await phone_of(db, uid)
            if case == "refused":
                google.answers[token] = {"provider": "fcm", "http_status": 503, "provider_ok": False,
                                         "fcm_error_status": "UNAVAILABLE"}
            elif case == "raised":
                google.answers[token] = httpx.ConnectError("no route to Google")
            elif case == "no_fcm":
                google.configured = False
        await switched_on(db)
        nid = await notice(db, uid)
        await phone.send_pass(db)
        await phone.send_pass(db)
        record = (await record_of(db, nid, uid))
        assert record.get("state") == state
        assert len(google.sent) == (1 if case in ("refused", "raised") else 0)   # never tried twice
    run(check)


def test_two_passes_at_once_push_each_notice_once_with_one_delivery_row_each(on, google):
    async def check(db):
        [token] = await phone_of(db, await person(db, "reader_1"))
        await switched_on(db)
        ids = [await notice(db, "reader_1") for _ in range(3)]
        await asyncio.gather(*(phone.send_pass(db) for _ in range(4)))
        assert google.tokens() == [token] * 3
        assert set(await pushes(db)) == {key(nid, "reader_1") for nid in ids}
        assert await db[N.DELIVERY_COLLECTION].count_documents({"channel": "push"}) == 3
    run(check)


def test_a_failed_push_leaves_the_in_app_notice_and_the_email_as_they_were(google, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "phone_notifications,dispatch_ledger")
    emailed = []

    async def email(_db, uid, event, _mailer, to_email=None):
        emailed.append(uid)
        return N.EMAIL_ACCEPTED
    monkeypatch.setattr(N, "_deliver_email", email)

    async def check(db):
        [token] = await phone_of(db, await person(db, "reader_1"))
        google.answers[token] = {"provider": "fcm", "http_status": 500, "provider_ok": False, "fcm_error_status": "INTERNAL"}
        await switched_on(db)
        await db.task_events.insert_one({"id": "ev_med", "tenant_id": "default", "barn_id": BARN,
                                         "event_type": "task.skipped", "category": "medication",
                                         "occurred_at": iso(utc_now()), "payload_snapshot": {"title": "Evening bute"}})
        await N.drain_once(db)
        assert emailed == ["reader_1"]
        notice_before = await db.notifications.find_one({"user_id": "reader_1"})
        email_before = await db[N.DELIVERY_COLLECTION].find_one({"channel": "email"})
        event_before = await db.task_events.find_one({"id": "ev_med"})
        assert email_before["state"] == N.EMAIL_ACCEPTED
        await phone.send_pass(db)
        assert (await record_of(db, notice_before["id"], "reader_1")).get("state") == "failed"
        assert await db.notifications.find_one({"user_id": "reader_1"}) == notice_before
        assert await db[N.DELIVERY_COLLECTION].find_one({"channel": "email"}) == email_before
        assert await db.task_events.find_one({"id": "ev_med"}) == event_before
    run(check)


def test_an_event_whose_dispatch_stops_does_not_close_its_waiting_push(on, monkeypatch):
    async def check(db):
        ev = {"id": "ev_stop", "event_type": "task.skipped", "dispatch_attempts": N.MAX_DISPATCH_ATTEMPTS - 1}
        await db.task_events.insert_one(dict(ev))
        await db[N.DELIVERY_COLLECTION].insert_many([
            {"_id": "push_row", "event_id": "ev_stop", "channel": "push", "state": "deferred", "until": "2099-01-01"},
            {"_id": "email_row", "event_id": "ev_stop", "channel": "email", "state": "deferred"}])

        async def fails(*_a, **_k):
            raise RuntimeError("the dispatch failed")
        monkeypatch.setattr(N, "_dispatch_event", fails)
        await N.dispatch_claimed(db, ev)
        rows = {r["_id"]: r for r in await db[N.DELIVERY_COLLECTION].find().to_list(None)}
        assert rows["email_row"]["state"] == N.EMAIL_NOT_SENT        # the email's own outcome, as before
        assert rows["push_row"]["state"] == "deferred"               # the push's is its own
    run(check)


# ------------------------------------------------------------------ device tokens

def _fcm_error(status, code, error_code):
    return {"error": {"code": code, "status": status, "message": "refused",
                      "details": [{"@type": "type.googleapis.com/google.firebase.fcm.v1.FcmError",
                                   "errorCode": error_code}]}}


def test_unregistered_and_invalid_tokens_are_disabled_with_their_reason_and_skipped_after(on, monkeypatch):
    seen = []

    async def check(db):
        gone, bad, good = await phone_of(db, await person(db, "reader_1"), n=3)
        answers = {gone: (404, _fcm_error("NOT_FOUND", 404, "UNREGISTERED")),
                   bad: (400, _fcm_error("INVALID_ARGUMENT", 400, "INVALID_ARGUMENT")),
                   good: (200, {"name": "projects/test/messages/1"})}

        def google_endpoint(request):
            message = json.loads(request.content)["message"]
            assert request.headers["Authorization"] == f"Bearer {FAKE_BEARER}"
            seen.append(message)
            status, body = answers[message["token"]]
            return httpx.Response(status, json=body)

        async def through_a_stand_in(token, *, title, body, data=None, bearer=None, **_):
            # The real send (its lock-screen check and its reading of Google's answer), to a stand-in endpoint, with
            # the bearer the sender fetched (FAKE_BEARER here: the service account is a stand-in too).
            return await REAL_SEND(token, title=title, body=body, data=data,
                                   transport=httpx.MockTransport(google_endpoint), bearer=bearer)
        monkeypatch.setattr(fcm_push, "send_message", through_a_stand_in)
        monkeypatch.setattr(phone, "_monotonic", lambda: 0.0, raising=False)   # the clock stands still: rows at `when`
        await switched_on(db)
        first = await notice(db, "reader_1")
        when = utc_now()
        await phone.send_pass(db, now=when)
        record = await record_of(db, first, "reader_1")
        assert record.get("state") == "accepted" and record.get("device_count") == 1
        rows = {r["push_token"]: r for r in await db.push_device_tokens.find().to_list(None)}
        assert rows[gone]["enabled"] is False and rows[gone]["disabled_reason"] == "push_service_unregistered"
        assert rows[bad]["enabled"] is False and rows[bad]["disabled_reason"] == "push_service_invalid"
        assert rows[gone]["disabled_at"] == rows[bad]["disabled_at"] == iso(when)
        assert rows[good]["enabled"] is True and "disabled_reason" not in rows[good]
        seen.clear()
        await notice(db, "reader_1")
        await phone.send_pass(db)
        assert [m["token"] for m in seen] == [good]
    run(check)


# ------------------------------------------------------------------ the lock screen

def test_every_push_carries_only_the_fixed_title_its_class_preview_and_generic_data(on, google):
    async def check(db):
        await phone_of(db, await person(db, "reader_1"))
        await switched_on(db)
        safety = await notice(db, "reader_1", event_type="incident.escalated",
                              title="Incident escalated to vet: Comet colic, owner Jane Doe")
        same_day = await notice(db, "reader_1", event_type="facility_location.status_changed", category="facility",
                                location_status="quarantined", title="Comet's stall is now quarantined")
        await phone.send_pass(db)
        assert sorted((s["title"], s["body"]) for s in google.sent) == sorted(
            [("EquineSync", SAFETY_PREVIEW), ("EquineSync", SAME_DAY_PREVIEW)])
        for sent in google.sent:
            assert set(sent) == {"token", "title", "body", "data"} and sent["data"] == GENERIC
            lock_screen.require_generic(sent["title"], sent["body"], sent["data"])
            shown = json.dumps({k: v for k, v in sent.items() if k != "token"})
            for secret in (safety, same_day, "reader_1", "Comet", "Jane", BARN, "ev_"):
                assert secret not in shown
    run(check)


# ------------------------------------------------------------------ the pass interval

def _dispatcher_stand_ins(monkeypatch, mine, calls, *, stuck=False):
    """The dispatcher's email drain and the phone pass replaced, recording only for this test's database; the
    session's own dispatcher loop (on the app's database) still gets an answer at once."""
    async def no_indexes(_db):
        return None

    async def drain(db, _mailer=None):
        if db is not mine:
            return 0
        calls.append("drain")
        if stuck:
            await asyncio.Event().wait()   # a mailer that never answers: this drain never returns
        return 0

    async def a_pass(db, **_):
        if db is mine:
            calls.append("phone")
        return {}
    monkeypatch.setattr(N, "ensure_indexes", no_indexes)
    monkeypatch.setattr(N, "drain_once", drain)
    monkeypatch.setattr(phone, "send_pass", a_pass)


async def _run_dispatcher_for(mine, calls, sleep, *, poll_seconds, enough):
    """Start the dispatcher, let it run until ``enough(calls)`` (or a bound), cancel it, and report what ran after."""
    task = asyncio.create_task(N.start_dispatcher(mine, sleep=sleep, poll_seconds=poll_seconds))
    for _ in range(500):
        await asyncio.sleep(0)
        if enough(calls):
            break
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    ran = len(calls)
    for _ in range(50):
        await asyncio.sleep(0)
    left = [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]
    return ran, left


def test_the_phone_pass_and_the_email_drain_keep_their_own_rounds(monkeypatch):
    mine = object()
    calls, sleeps = [], []

    async def sleep(seconds):
        sleeps.append(seconds)
        await asyncio.sleep(0)

    _dispatcher_stand_ins(monkeypatch, mine, calls)
    monkeypatch.setenv("COMMS_FEATURES", "phone_notifications")
    # However slow the email round is set (NOTIFY_POLL_SECONDS), the phone pass keeps to a minute.
    ran, left = asyncio.run(_run_dispatcher_for(mine, calls, sleep, poll_seconds=300,
                                                enough=lambda c: c.count("phone") >= 3 and c.count("drain") >= 3))
    assert calls.count("phone") >= 3 and calls.count("drain") >= 3 and left == [] and len(calls) == ran
    assert sleeps[0] == 8 and set(sleeps[1:]) == {300, phone.PASS_INTERVAL_MAX_SECONDS}
    assert phone.PASS_INTERVAL_MAX_SECONDS <= 60
    calls.clear(), sleeps.clear()
    monkeypatch.setenv("COMMS_FEATURES", "")
    ran, left = asyncio.run(_run_dispatcher_for(mine, calls, sleep, poll_seconds=300,
                                                enough=lambda c: c.count("drain") >= 3))
    assert "phone" not in calls and calls.count("drain") >= 3 and left == []   # off: the email round as it was
    assert set(sleeps[1:]) == {300}
    assert phone.pass_interval_seconds(10) == 10                                 # the default round is every 10 s
    assert phone.pass_interval_seconds(N.POLL_INTERVAL_SECONDS) <= 60


def test_a_stuck_email_drain_never_holds_up_the_phone_pass_and_cancelling_stops_both(monkeypatch):
    mine = object()
    calls = []

    async def sleep(_seconds):
        await asyncio.sleep(0)

    _dispatcher_stand_ins(monkeypatch, mine, calls, stuck=True)
    monkeypatch.setenv("COMMS_FEATURES", "phone_notifications")
    ran, left = asyncio.run(_run_dispatcher_for(mine, calls, sleep, poll_seconds=10,
                                                enough=lambda c: c.count("phone") >= 2))
    assert calls.count("drain") == 1 and calls.count("phone") >= 2   # the drain never came back; the phone pass ran
    assert left == [] and len(calls) == ran                           # cancelled: neither loop runs on


# ------------------------------------------------------------------ indexes and the deliveries view

def test_the_senders_reads_have_their_indexes(on):
    async def check(db):
        await N.ensure_indexes(db)
        notices = [list(i["key"]) for i in (await db.notifications.index_information()).values()]
        deliveries = [list(i["key"]) for i in (await db[N.DELIVERY_COLLECTION].index_information()).values()]
        assert [("event_type", 1), ("created_at", 1)] in notices
        assert [("channel", 1), ("state", 1), ("until", 1)] in deliveries
    run(check)


def test_the_deliveries_view_counts_each_task_notices_push_by_its_state(on):
    from core import delivery_ledger_view as ledger

    async def check(db):
        for event_id, minute in (("ev_pushed", 1), ("ev_plain", 2)):
            await db.task_events.insert_one({"id": event_id, "barn_id": BARN, "event_type": "task.skipped",
                                             "category": "medication", "subject_horse_ids": [],
                                             "occurred_at": f"2026-12-24T08:{minute:02d}:00+00:00",
                                             "dispatched_at": f"2026-12-24T08:{minute:02d}:30+00:00",
                                             "dispatched_channels": ["inbox"]})
        await db[N.DELIVERY_COLLECTION].insert_many([
            {"_id": f"p{i}", "event_id": "ev_pushed", "channel": "push", "state": state, **extra}
            for i, (state, extra) in enumerate([("accepted", {}), ("failed", {}), ("deferred", {}), ("turned_off", {}),
                                                ("not_sent", {"reason": "account_not_active"})])])
        await db[N.DELIVERY_COLLECTION].insert_one({"_id": "e1", "event_id": "ev_pushed", "channel": "email",
                                                    "state": "accepted"})
        body = await ledger.barn_ledger(db, {"id": "mgr_1", "barn_id": BARN, "role": "barn_manager"}, limit=25,
                                        max_attempts=3, delivery_collection=N.DELIVERY_COLLECTION,
                                        guardian_manager=True)
        events = {e["id"]: e for e in body["events"]}
        assert events["ev_pushed"].get("push") == {"states": {"accepted": 1, "failed": 1, "deferred": 1, "turned_off": 1,
                                                          "not_sent": 1},
                                               "not_sent": {"account_not_active": 1}}
        assert events["ev_pushed"]["email"]["states"] == {"accepted": 1}   # the email is counted on its own
        assert "push" not in events["ev_plain"]                            # no push, no new field
    run(check)


# ------------------------------------------------------------------ review fixes

async def quietly(pass_):
    """Run a pass; the error that escaped it, or None. The tests assert on what the pass left behind first."""
    try:
        await pass_
    except Exception as exc:   # noqa: BLE001 - reported, then asserted on
        return exc
    return None


async def sending_rows(db):
    return await db[N.DELIVERY_COLLECTION].count_documents({"channel": "push", "state": "sending"})


def test_an_error_before_any_send_gives_the_push_back_and_never_stops_the_rest_of_the_pass(on, google, monkeypatch):
    from core import account_memberships
    real = account_memberships.principal_is_current
    broken = {"reader_a": 1}   # one transient failure of the account check for this reader

    def flaky(user):
        uid = (user or {}).get("id")
        if broken.get(uid):
            broken[uid] -= 1
            raise RuntimeError("the database stepped down mid-read")
        return real(user)
    monkeypatch.setattr(account_memberships, "principal_is_current", flaky)

    async def check(db):
        [a_token] = await phone_of(db, await person(db, "reader_a"))
        [b_token] = await phone_of(db, await person(db, "reader_b"))
        await switched_on(db)
        first = await notice(db, "reader_a", "n_a", event_type="incident.escalated")
        second = await notice(db, "reader_b", "n_b", event_type="incident.escalated")
        escaped = await quietly(phone.send_pass(db))
        assert await sending_rows(db) == 0                          # nothing left "sending" to go unknown later
        assert google.tokens() == [b_token]                          # the other row went in the same pass
        assert await record_of(db, first, "reader_a") == {}          # given back: the next pass takes it again
        assert (await record_of(db, second, "reader_b")).get("state") == "accepted"
        assert escaped is None
        await phone.send_pass(db)
        await phone.send_pass(db)
        assert google.tokens() == [b_token, a_token]                 # exactly once each
        assert (await record_of(db, first, "reader_a")).get("state") == "accepted"
    run(check)


def test_an_error_before_any_send_puts_a_released_push_back_to_deferred_and_the_next_pass_sends_it(on, google,
                                                                                                    monkeypatch):
    async def check(db):
        [token] = await phone_of(db, await person(db, "reader_1"))
        await barn_quiet(db, utc_now())
        await switched_on(db)
        nid = await notice(db, "reader_1", event_type="task.skipped", category="medication", title="Bute skipped")
        await phone.send_pass(db)
        waiting = await record_of(db, nid, "reader_1")
        assert waiting.get("state") == "deferred"
        until = datetime.fromisoformat(waiting["until"])
        real = N._get_user_prefs
        broken = [1]

        async def flaky(db_, uid):
            if broken[0]:
                broken[0] -= 1
                raise RuntimeError("the preferences read timed out")
            return await real(db_, uid)
        monkeypatch.setattr(N, "_get_user_prefs", flaky)
        escaped = await quietly(phone.send_pass(db, now=until + timedelta(minutes=1)))
        back = await record_of(db, nid, "reader_1")
        assert {k: back.get(k) for k in ("state", "until", "window", "reason")} == \
            {k: waiting.get(k) for k in ("state", "until", "window", "reason")}
        assert "lease_until" not in back and google.sent == [] and escaped is None
        await phone.send_pass(db, now=until + timedelta(minutes=2))
        await phone.send_pass(db, now=until + timedelta(minutes=3))
        assert google.tokens() == [token]
        assert (await record_of(db, nid, "reader_1")).get("state") == "accepted"
    run(check)


def test_a_utility_failure_pushes_only_the_leads_among_the_contacts_it_tells(on, google, monkeypatch):
    from core import facility_maintenance as fm

    async def check(db):
        tokens = {}
        for uid, role in (("groom_g", "groom"), ("lead_b", "barn_manager"), ("lead_c", "admin"), ("mgr_x", "barn_manager")):
            [tokens[uid]] = await phone_of(db, await person(db, uid, role=role))
        await switched_on(db)
        # The barn names a groom as its primary facility contact and a manager as the backup, through the real path.
        manager = {"id": "mgr_x", "role": "barn_manager", "barn_id": BARN, "full_name": "Mgr X"}
        named = await fm.set_facility_contacts(db, manager, {"version": 0, "primary_user_id": "groom_g",
                                                             "backup_user_id": "lead_b"})
        assert named["primary"]["user_id"] == "groom_g" and named["backup"]["user_id"] == "lead_b"
        await fm.escalate_utility_failure(db, {"id": "fmi_9", "barn_id": BARN, "utility_kind": "water",
                                               "description": "No water", "affected": {}}, {"id": "reporter_r"})
        rows = {r["user_id"]: r for r in await db.notifications.find({}, {"_id": 0}).to_list(None)}
        assert set(rows) == {"groom_g", "lead_b"}                       # in the app, as the barn named them
        await phone.send_pass(db)
        assert google.tokens() == [tokens["lead_b"]]                     # the push: leads only
        groom = await record_of(db, rows["groom_g"]["id"], "groom_g")
        assert groom.get("state") == "not_sent" and groom.get("reason") == "not_a_lead"
        assert (await record_of(db, rows["lead_b"]["id"], "lead_b")).get("state") == "accepted"
        assert await db.notifications.find_one({"user_id": "groom_g"}, {"_id": 0}) == rows["groom_g"]   # untouched
    run(check)


def test_the_service_account_token_is_fetched_once_per_push_off_the_event_loop_and_sent_as_the_bearer(on, google):
    async def check(db):
        tokens = await phone_of(db, await person(db, "reader_1"), n=3)
        await switched_on(db)
        await notice(db, "reader_1")
        await phone.send_pass(db)
        assert sorted(google.tokens()) == sorted(tokens)
        assert google.token_fetches == [True]                           # once, for three devices, in a worker thread
        assert google.bearers == [FAKE_BEARER] * 3
        await notice(db, "reader_1")
        await phone.send_pass(db)
        assert google.token_fetches == [True, True] and google.bearers == [FAKE_BEARER] * 6
    run(check)


@pytest.mark.parametrize("answers,expected", [
    (("connect_timeout",), {"state": "failed", "device_count": None, "devices_failed": 1, "devices_unknown": 0}),
    (("read_timeout",), {"state": "outcome_unknown", "device_count": None, "devices_failed": 0, "devices_unknown": 1}),
    (("connect_error", "read_timeout"),
     {"state": "outcome_unknown", "device_count": None, "devices_failed": 1, "devices_unknown": 1}),
    (("accepted", "read_timeout", "connect_error"),
     {"state": "accepted", "device_count": 1, "devices_failed": 1, "devices_unknown": 1}),
], ids=["nothing_reached_fcm", "it_may_have_reached_fcm", "unknown_beats_failed", "accepted_with_counts"])
def test_an_error_after_the_request_may_have_gone_out_is_not_called_not_sent(on, google, answers, expected):
    errors = {"connect_timeout": httpx.ConnectTimeout("no connection"), "connect_error": httpx.ConnectError("refused"),
              "read_timeout": httpx.ReadTimeout("no answer after the request went"), "accepted": None}

    async def check(db):
        tokens = await phone_of(db, await person(db, "reader_1"), n=len(answers))
        for token, answer in zip(tokens, answers):
            if errors[answer] is not None:
                google.answers[token] = errors[answer]
        await switched_on(db)
        nid = await notice(db, "reader_1")
        await phone.send_pass(db)
        await phone.send_pass(db)
        record = await record_of(db, nid, "reader_1")
        assert {k: record.get(k) for k in expected} == expected
        assert len(google.sent) == len(answers)                       # one try per push
    run(check)


def test_each_row_in_a_pass_is_decided_at_its_own_time(on, google, monkeypatch):
    async def check(db):
        owner = {}
        for uid in ("reader_a", "reader_b"):
            [token] = await phone_of(db, await person(db, uid))
            owner[token] = uid
        await switched_on(db)
        await notice(db, "reader_a", "n_a")
        await notice(db, "reader_b", "n_b")
        ticks = iter([0.0, 0.0, 360.0])   # the pass starts; the first row at once; the second six minutes later
        monkeypatch.setattr(phone, "_monotonic", lambda: next(ticks, 360.0), raising=False)
        leases = {}

        async def peek(token):
            row = await db[N.DELIVERY_COLLECTION].find_one({"user_id": owner[token], "state": "sending"})
            leases[owner[token]] = (row or {}).get("lease_until")
        google.on_send = peek
        start = utc_now()
        await phone.send_pass(db, now=start)
        assert leases == {"reader_a": iso(start + timedelta(minutes=5)),
                          "reader_b": iso(start + timedelta(minutes=11))}   # 5 minutes from its own time
        assert (await record_of(db, "n_b", "reader_b")).get("updated_at") == iso(start + timedelta(minutes=6))
    run(check)


def test_a_deferred_push_whose_notice_is_gone_is_not_sent(on, google):
    async def check(db):
        await phone_of(db, await person(db, "reader_1"))
        await barn_quiet(db, utc_now())
        await switched_on(db)
        nid = await notice(db, "reader_1", event_type="facility_location.status_changed", category="facility",
                           location_status="quarantined", title="Stall 4 is now quarantined")
        await phone.send_pass(db)
        waiting = await record_of(db, nid, "reader_1")
        assert waiting.get("state") == "deferred"
        await db.notifications.delete_one({"id": nid})
        await phone.send_pass(db, now=datetime.fromisoformat(waiting["until"]) + timedelta(minutes=1))
        record = await record_of(db, nid, "reader_1")
        assert record.get("state") == "not_sent" and record.get("reason") == "notice_gone"
        assert google.sent == []
    run(check)


def test_a_push_left_sending_past_its_lease_is_outcome_unknown_and_never_sent(on, google):
    async def check(db):
        await phone_of(db, await person(db, "reader_1"))
        await switched_on(db)
        now = utc_now()
        stale, live = await notice(db, "reader_1", "n_stale"), await notice(db, "reader_1", "n_live")
        for nid, lease in ((stale, now - timedelta(seconds=1)), (live, now + timedelta(minutes=4))):
            # What a pass that stopped after taking the push leaves: the row "sending" under its lease.
            await db[N.DELIVERY_COLLECTION].insert_one({
                "_id": key(nid, "reader_1"), "notice_id": nid, "user_id": "reader_1", "channel": "push",
                "class": "safety", "event": "incident_escalated", "state": "sending", "attempt_token": "gone",
                "lease_until": iso(lease)})
        await phone.send_pass(db, now=now)
        assert (await record_of(db, stale, "reader_1")).get("state") == "outcome_unknown"
        assert (await record_of(db, live, "reader_1")).get("state") == "sending"   # its pass may still be at it
        await phone.send_pass(db, now=now + timedelta(minutes=1))
        assert google.sent == []                                                   # never sent again
    run(check)


# ------------------------------------------------------------------ the preference routes

PHONE = "/api/notifications/phone"


def _headers(uid="phone_user", role="barn_manager"):
    from core.auth import create_token
    return {"Authorization": f"Bearer {create_token(uid, role, BARN)}"}


@pytest.fixture
def account(isolated_app_database):
    isolated_app_database.users.insert_one({"id": "phone_user", "email": "phone_user@example.test",
                                            "full_name": "Phone User", "role": "barn_manager", "barn_id": BARN,
                                            "email_verified": True, "account_status": "active",
                                            "role_status": "active"})
    return isolated_app_database


def test_the_phone_routes_are_not_there_while_the_switch_is_off(client, account, monkeypatch):
    monkeypatch.delenv("COMMS_FEATURES", raising=False)
    assert client.get(PHONE, headers=_headers()).status_code == 404
    assert client.put(PHONE, headers=_headers(), json={"same_day": {"missed_medication": False}}).status_code == 404
    assert account.notification_preferences.count_documents({}) == 0
    monkeypatch.setenv("COMMS_FEATURES", "phone_notifications")
    assert client.get(PHONE, headers=_headers()).status_code == 200


def test_every_same_day_change_is_on_by_default_and_the_safety_class_is_listed(on, client, account):
    r = client.get(PHONE, headers=_headers())
    assert r.status_code == 200, r.text
    assert r.json() == {"same_day": {"missed_medication": True, "facility_closure": True, "visit_moved_later": True},
                        "safety": ["incident_escalated", "missed_care", "urgent_help", "urgent_instruction_change",
                                   "utility_failure"]}


def test_a_same_day_change_turned_off_is_kept_and_read_back(on, client, account):
    r = client.put(PHONE, headers=_headers(), json={"same_day": {"visit_moved_later": False}})
    assert r.status_code == 200, r.text
    assert r.json()["same_day"] == {"missed_medication": True, "facility_closure": True, "visit_moved_later": False}
    assert client.get(PHONE, headers=_headers()).json()["same_day"]["visit_moved_later"] is False
    row = account.notification_preferences.find_one({"user_id": "phone_user"})
    assert row["phone"]["same_day"] == {"visit_moved_later": False}
    assert "safety" not in row["phone"]                                   # the safety class is never stored
    r = client.put(PHONE, headers=_headers(), json={"same_day": {"visit_moved_later": True, "missed_medication": False}})
    assert r.json()["same_day"] == {"missed_medication": False, "facility_closure": True, "visit_moved_later": True}


@pytest.mark.parametrize("body", [{"safety": False}, {"safety": {"incident_escalated": False}},
                                  {"same_day": {"missed_care": False}}, {"incident_escalated": False},
                                  {"same_day": {"missed_medication": False, "utility_failure": False}}])
def test_turning_off_a_safety_event_is_refused_with_a_sentence(on, client, account, body):
    r = client.put(PHONE, headers=_headers(), json=body)
    assert r.status_code == 400
    assert r.json()["detail"] == REFUSAL
    assert account.notification_preferences.count_documents({}) == 0


@pytest.mark.parametrize("body", [{"same_day": {"late_vet": False}}, {"same_day": {"missed_medication": "off"}},
                                  {"same_day": {"missed_medication": 0}}, {"same_day": {"missed_medication": None}},
                                  {"same_day": {}}, {"same_day": []}, {"same_day": True}, {}, {"push_enabled": True},
                                  {"same_day": {"facility_closure": False}, "extra": 1}, [], "on"])
def test_the_put_takes_only_the_same_day_keys_each_true_or_false(on, client, account, body):
    r = client.put(PHONE, headers=_headers(), json=body)
    assert r.status_code == 422, r.text
    assert account.notification_preferences.count_documents({}) == 0


def test_the_phone_save_and_the_preferences_save_never_undo_each_other(on, client, account):
    account.notification_preferences.insert_one({"user_id": "phone_user", "sms_consent_status": "opted_in",
                                                 "sms_enabled": True})
    prefs = "/api/notifications/preferences"
    assert client.put(prefs, headers=_headers(), json={"email_enabled": False}).status_code == 200
    assert client.put(PHONE, headers=_headers(), json={"same_day": {"missed_medication": False}}).status_code == 200
    # A preferences save made from a read taken before the phone save, sending a stale phone field among its extras.
    r = client.put(prefs, headers=_headers(), json={"inbox_enabled": False, "phone": {"same_day": {"missed_medication": True}}})
    assert r.status_code == 200, r.text
    row = account.notification_preferences.find_one({"user_id": "phone_user"})
    assert row["phone"]["same_day"] == {"missed_medication": False}
    assert row["email_enabled"] is False and row["inbox_enabled"] is False
    assert row["sms_consent_status"] == "opted_in" and row["sms_enabled"] is True
    assert row.get("push_enabled", False) is False                        # stored, never read (answer 7)
