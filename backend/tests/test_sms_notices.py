"""FF-40-R007: a critical notice's urgent text (core/sms_notices.py), behind RELIABILITY_FEATURES=sms_notices.

Real MongoDB: a private database per test. Nothing leaves the machine: Twilio is replaced by a recording stand-in
(``send=``) or by an httpx MockTransport under the real ``twilio_send``, and no Twilio credential is real.
The lead's answers on #2398 (8128541380): critical notices only, at any hour; consent, STOP and the guardian route are
read again just before the send; ``accepted`` is never delivered; with sending off, a ``not_configured`` record keeps
the notice's stable operation id, and turning sending on later never sends that notice.
"""
from __future__ import annotations

import asyncio
import os
import uuid

import httpx
import motor.motor_asyncio
import pytest

import notifications as N
from core import delivery_ledger_view, minor_communication as mc, sms_notices as S

pytestmark = pytest.mark.usefixtures("_require_mongo")
BARN = "barn-sms"


def run(check):
    async def go():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = client[f"{os.environ.get('DB_NAME', 'equinesync_test')}_sms_{uuid.uuid4().hex[:8]}"]
        try:
            await check(db)
        finally:
            await client.drop_database(db.name)
            client.close()
    asyncio.run(go())


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("RELIABILITY_FEATURES", "sms_notices")


@pytest.fixture
def twilio(monkeypatch):
    """Sending on, with stand-in credentials: nothing here can reach Twilio (send= or a MockTransport is used)."""
    for name, value in {"TWILIO_SMS_ENABLED": "true", "TWILIO_ACCOUNT_SID": "ACtest00000000000000000000000000",
                        "TWILIO_MESSAGING_SERVICE_SID": "MGtest0000000000000000000000000", "TWILIO_AUTH_TOKEN": "x"}.items():
        monkeypatch.setenv(name, value)
    for name in ("TWILIO_API_KEY_SID", "TWILIO_API_KEY_SECRET", "TWILIO_STATUS_CALLBACK_URL"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def no_twilio(monkeypatch):
    for name in ("TWILIO_SMS_ENABLED", "TWILIO_ACCOUNT_SID", "TWILIO_MESSAGING_SERVICE_SID", "TWILIO_AUTH_TOKEN",
                 "TWILIO_API_KEY_SID", "TWILIO_API_KEY_SECRET"):
        monkeypatch.delenv(name, raising=False)


class Twilio:
    """Records every text handed to it and answers as told."""

    def __init__(self, *answers):
        self.sent = []
        self.answers = list(answers) or [(S.ACCEPTED, {"provider_sid_digest": "d1"})]

    async def __call__(self, phone, body):
        self.sent.append((phone, body))
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


async def person(db, uid, *, phone=None, consent="opted_in", enabled=True):
    await db.users.insert_one({"id": uid, "barn_id": BARN, "role": "barn_manager", "full_name": uid.title(),
                               "email": f"{uid}@example.test", "account_status": "active"})
    if phone:
        await db.notification_preferences.insert_one({"user_id": uid, "sms_enabled": enabled, "sms_phone_number": phone,
                                                      "sms_consent_status": consent})
    return uid


def notice(priority="critical"):
    return {"id": f"evt-{uuid.uuid4().hex[:8]}", "barn_id": BARN, "event_type": "task.missed", "category": "medication",
            "payload_snapshot": {"priority": priority}}


async def rows(db, event):
    return {r["user_id"]: r async for r in db[N.DELIVERY_COLLECTION].find({"event_id": event["id"], "channel": "sms"})}


# --- the switch and the class of notice -------------------------------------------------------------------------

def test_with_the_switch_off_nothing_is_sent_or_written(twilio):
    async def check(db):
        await person(db, "ann", phone="+15550000101")
        event, sms = notice(), Twilio()
        assert await S.dispatch(db, event, ["ann"], send=sms) == {}
        assert sms.sent == [] and await rows(db, event) == {}
    run(check)


def test_a_notice_that_is_not_critical_is_never_texted(on, twilio):
    async def check(db):
        await person(db, "ann", phone="+15550000101")
        for priority in ("routine", "high", None):
            event, sms = notice(priority), Twilio()
            assert await S.dispatch(db, event, ["ann"], send=sms) == {}
            assert sms.sent == [] and await rows(db, event) == {}
    run(check)


# --- consent and STOP, read at the send ------------------------------------------------------------------------

def test_an_opted_in_reader_gets_the_one_fixed_text_once(on, twilio):
    async def check(db):
        await person(db, "ann", phone="+15550000101")
        event, sms = notice(), Twilio()
        assert await S.dispatch(db, event, ["ann"], send=sms) == {S.ACCEPTED: 1}
        assert sms.sent == [("+15550000101", S.BODY)]
        row = (await rows(db, event))["ann"]
        assert row["state"] == S.ACCEPTED and row["operation_id"] == row["_id"] == N._delivery_key(event["id"], "ann", "sms")
        assert row["provider_sid_digest"] == "d1" and row["attempts"] == 1
        # No number and no text are kept.
        assert "+15550000101" not in str(row) and S.BODY not in str(row)
        # A later pass of the same notice sends nothing more.
        assert await S.dispatch(db, event, ["ann"], send=sms) == {S.ACCEPTED: 1}
        assert len(sms.sent) == 1 and (await rows(db, event))["ann"]["attempts"] == 1
    run(check)


def test_a_reader_with_no_consent_or_no_number_is_not_texted(on, twilio):
    async def check(db):
        await person(db, "bob")                                   # no SMS settings at all
        await person(db, "cat", phone="+15550000103", consent="not_opted_in")
        await person(db, "dan", phone="+15550000104", enabled=False)
        event, sms = notice(), Twilio()
        assert await S.dispatch(db, event, ["bob", "cat", "dan"], send=sms) == {S.NOT_SENT: 3}
        assert sms.sent == []
        assert {u: (r["state"], r["reason"]) for u, r in (await rows(db, event)).items()} == {
            u: (S.NOT_SENT, mc.HELD_NO_ADDRESS) for u in ("bob", "cat", "dan")}
    run(check)


def test_a_stop_that_lands_before_the_send_wins(on, twilio):
    async def check(db):
        await person(db, "ann", phone="+15550000101")
        event, sms = notice(), Twilio()
        # The notice was built while Ann had opted in; then she replied STOP (what notifications.sms_inbound writes).
        await db.notification_preferences.update_one({"user_id": "ann"}, {"$set": {
            "sms_enabled": False, "sms_consent_status": "opted_out"}})
        assert await S.dispatch(db, event, ["ann"], send=sms) == {S.NOT_SENT: 1}
        assert sms.sent == []
        # And opting in again before a later pass of the same notice lets it go.
        await db.notification_preferences.update_one({"user_id": "ann"}, {"$set": {
            "sms_enabled": True, "sms_consent_status": "opted_in"}})
        assert await S.dispatch(db, event, ["ann"], send=sms) == {S.ACCEPTED: 1}
        assert sms.sent == [("+15550000101", S.BODY)]
    run(check)


# --- the guardian route, read at the send ----------------------------------------------------------------------

def test_the_route_is_resolved_on_each_pass_and_its_deliveries_are_what_is_sent(on, twilio, monkeypatch):
    """The chokepoint's own tests cover who a minor's text goes to (test_minor_delivery_recipient_rules.py); this pins
    that the text asks it on every pass, for the sms channel, and sends to exactly what it answers."""
    routes = [
        {"deliveries": [{"user_id": "mum", "address": "+15550000201", "as": "guardian_in_place"}],
         "held": [{"user_id": "kid", "reason": mc.HELD_MINOR_RULE}]},
        {"deliveries": [{"user_id": "dad", "address": "+15550000202", "as": "guardian_in_place"}],
         "held": [{"user_id": "kid", "reason": mc.HELD_MINOR_RULE}]},
    ]
    calls = []

    async def resolve(db, **kwargs):
        calls.append(kwargs)
        return routes[len(calls) - 1]
    monkeypatch.setattr(mc, "resolve_delivery_recipients", resolve)

    async def check(db):
        event, sms = notice(), Twilio((S.FAILED, {"provider_status": 400}), (S.ACCEPTED, {}))
        await S.dispatch(db, event, ["kid"], send=sms)
        # The guardian changed between passes: the next pass sends to the current one only.
        await S.dispatch(db, event, ["kid"], send=sms)
        assert [c["channel"] for c in calls] == ["sms", "sms"]
        assert all(c["recipient_user_ids"] == ["kid"] and c["template"] == "task_event_notice" for c in calls)
        assert sms.sent == [("+15550000201", S.BODY), ("+15550000202", S.BODY)]
        found = await rows(db, event)
        assert (found["kid"]["state"], found["kid"]["reason"]) == (S.HELD, mc.HELD_MINOR_RULE)
        assert (found["dad"]["state"], found["dad"]["delivery_kind"]) == (S.ACCEPTED, "guardian_in_place")
        assert found["mum"]["state"] == S.FAILED
    run(check)


# --- a disabled adapter ----------------------------------------------------------------------------------------

def test_with_sending_off_the_text_is_recorded_not_configured_and_never_sent_later(on, no_twilio, monkeypatch):
    async def check(db):
        await person(db, "ann", phone="+15550000101")
        event, sms = notice(), Twilio()
        assert await S.dispatch(db, event, ["ann"], send=sms) == {S.NOT_CONFIGURED: 1}
        row = (await rows(db, event))["ann"]
        assert (row["state"], row["reason"]) == (S.NOT_CONFIGURED, S.SENDING_OFF)
        assert row["operation_id"] == N._delivery_key(event["id"], "ann", "sms")
        # Sending is turned on later: that old notice is never sent.
        for name, value in {"TWILIO_SMS_ENABLED": "true", "TWILIO_ACCOUNT_SID": "ACtest", "TWILIO_AUTH_TOKEN": "x",
                            "TWILIO_MESSAGING_SERVICE_SID": "MGtest"}.items():
            monkeypatch.setenv(name, value)
        assert await S.dispatch(db, event, ["ann"], send=sms) == {S.NOT_CONFIGURED: 1}
        assert sms.sent == [] and (await rows(db, event))["ann"]["state"] == S.NOT_CONFIGURED
        # A fresh notice gets its own pass, and goes.
        fresh = notice()
        assert await S.dispatch(db, fresh, ["ann"], send=sms) == {S.ACCEPTED: 1}
        assert sms.sent == [("+15550000101", S.BODY)]
    run(check)


def test_sending_on_but_twilio_not_configured_reads_not_configured(on, no_twilio, monkeypatch):
    monkeypatch.setenv("TWILIO_SMS_ENABLED", "true")

    async def check(db):
        await person(db, "ann", phone="+15550000101")
        event, sms = notice(), Twilio()
        assert await S.dispatch(db, event, ["ann"], send=sms) == {S.NOT_CONFIGURED: 1}
        assert (await rows(db, event))["ann"]["reason"] == S.TWILIO_NOT_CONFIGURED and sms.sent == []
    run(check)


# --- what Twilio answered, and retries -------------------------------------------------------------------------

def test_no_answer_reads_outcome_unknown_and_is_never_sent_again(on, twilio):
    async def check(db):
        await person(db, "ann", phone="+15550000101")
        event, sms = notice(), Twilio((S.UNKNOWN, {"reason": "no_answer"}))
        assert await S.dispatch(db, event, ["ann"], send=sms) == {S.UNKNOWN: 1}
        assert await S.dispatch(db, event, ["ann"], send=sms) == {S.UNKNOWN: 1}
        assert len(sms.sent) == 1
    run(check)


def test_a_send_that_raises_is_unknown_not_resent(on, twilio):
    async def check(db):
        await person(db, "ann", phone="+15550000101")
        event, sms = notice(), Twilio(RuntimeError("boom"))
        assert await S.dispatch(db, event, ["ann"], send=sms) == {S.UNKNOWN: 1}
        assert (await rows(db, event))["ann"]["reason"] == "send_raised"
        assert await S.dispatch(db, event, ["ann"], send=sms) == {S.UNKNOWN: 1}
        assert len(sms.sent) == 1
    run(check)


def test_a_refusal_reads_failed_and_a_later_pass_may_try_once_more(on, twilio):
    async def check(db):
        await person(db, "ann", phone="+15550000101")
        event, sms = notice(), Twilio((S.FAILED, {"provider_status": 400}), (S.ACCEPTED, {}))
        assert await S.dispatch(db, event, ["ann"], send=sms) == {S.FAILED: 1}
        assert await S.dispatch(db, event, ["ann"], send=sms) == {S.ACCEPTED: 1}
        assert len(sms.sent) == 2 and (await rows(db, event))["ann"]["attempts"] == 2
    run(check)


def test_a_pass_that_stopped_part_way_is_never_sent_again(on, twilio):
    async def check(db):
        await person(db, "ann", phone="+15550000101")
        event, sms = notice(), Twilio()
        key = N._delivery_key(event["id"], "ann", "sms")
        await db[N.DELIVERY_COLLECTION].insert_one({"_id": key, "event_id": event["id"], "user_id": "ann",
                                                     "channel": "sms", "state": S.SENDING, "attempt_token": "old"})
        assert await S.dispatch(db, event, ["ann"], send=sms) == {S.UNKNOWN: 1}
        assert sms.sent == [] and (await rows(db, event))["ann"]["state"] == S.UNKNOWN
    run(check)


def test_a_held_or_not_sent_note_never_overwrites_a_final_record(on, twilio):
    async def check(db):
        await person(db, "ann", phone="+15550000101")
        event, sms = notice(), Twilio()
        assert await S.dispatch(db, event, ["ann"], send=sms) == {S.ACCEPTED: 1}
        await db.notification_preferences.update_one({"user_id": "ann"}, {"$set": {"sms_consent_status": "opted_out"}})
        assert await S.dispatch(db, event, ["ann"], send=sms) == {}
        assert (await rows(db, event))["ann"]["state"] == S.ACCEPTED
    run(check)


# --- the real Twilio adapter, against a MockTransport ----------------------------------------------------------

def _answers(status, body=None, exc=None):
    seen = []

    def handler(request):
        seen.append(request)
        if exc:
            raise exc
        return httpx.Response(status, json=body) if body is not None else httpx.Response(status, content=b"not json")
    return httpx.MockTransport(handler), seen


@pytest.mark.parametrize("status, body, exc, state, extra", [
    (201, {"sid": "SM123", "status": "queued"}, None, S.ACCEPTED, {"provider_status": 201}),
    (201, None, None, S.ACCEPTED, {"provider_status": 201, "provider_sid_digest": None}),
    (400, {"code": 21211}, None, S.FAILED, {"provider_status": 400}),
    (503, {}, None, S.UNKNOWN, {"provider_status": 503}),
    (0, None, httpx.ConnectError("refused"), S.FAILED, {"reason": "twilio_unreachable"}),
    (0, None, httpx.ReadTimeout("slow"), S.UNKNOWN, {"reason": "no_answer"}),
], ids=["accepted", "accepted_unreadable", "refused", "server_error", "unreachable", "timeout"])
def test_the_twilio_adapter_reports_what_twilio_answered(twilio, status, body, exc, state, extra):
    transport, seen = _answers(status, body, exc)
    got_state, fields = asyncio.run(S.twilio_send("+15550000101", S.BODY, transport=transport))
    assert got_state == state
    for key, value in extra.items():
        assert fields.get(key) == value
    if body and body.get("sid"):
        assert fields["provider_sid_digest"] == N._hash_value("SM123") and "SM123" not in str(fields)
    [request] = seen
    assert request.url.path.endswith("/Accounts/ACtest00000000000000000000000000/Messages.json")
    form = dict(x.split("=", 1) for x in request.content.decode().split("&"))
    assert form["To"] == "%2B15550000101" and form["MessagingServiceSid"] == "MGtest0000000000000000000000000"


# --- the text itself, the dispatcher's call, and no screen ----------------------------------------------------

def test_the_text_passes_the_sms_rules_and_fits_one_segment():
    assert N._safe_sms_body(S.BODY) == S.BODY
    assert len(S.BODY) <= 160 and S.BODY.isascii()


def test_the_dispatcher_hands_each_pass_to_the_text_and_survives_its_failure(on, twilio, monkeypatch):
    seen = []

    async def dispatch(db, event, recipients, **_):
        seen.append((event["id"], list(recipients)))
        raise RuntimeError("an sms failure never stops the inbox or the email")
    monkeypatch.setattr(S, "dispatch", dispatch)

    async def check(db):
        await person(db, "ann", phone="+15550000101")
        event = {**notice(), "event_type": "task.missed", "recipient_user_ids": ["ann"]}

        async def recipients(_db, _event):
            return ["ann"]
        monkeypatch.setattr(N, "_candidate_recipients", recipients)
        await db.task_events.insert_one(dict(event))
        await N._dispatch_event(db, event, None)
        assert seen == [(event["id"], ["ann"])]
        # The pass still finished: the event is marked dispatched, as it is with no text at all.
        assert (await db.task_events.find_one({"id": event["id"]})).get("dispatched_at")
    run(check)


def test_no_screen_reads_a_text_s_record_so_accepted_never_reads_as_delivered():
    source = open(delivery_ledger_view.__file__).read()
    assert '"channel": {"$in": [EMAIL, INBOX, PUSH]}' in source
    assert "sms" not in {delivery_ledger_view.EMAIL, delivery_ledger_view.INBOX, delivery_ledger_view.PUSH}
