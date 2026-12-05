"""FF-29-R006 PR 0: a STOP that lands while a preferences save is in flight stays in force.

`PUT /notifications/preferences` (the owner portal's digest switch, `OwnerDigestCard.jsx`) used to read the stored
preferences, then write every field back, the SMS consent included, from that read. A STOP (or an opt-out on the
contact-preferences screen) that landed between the read and the write was undone: the number was opted back in
without the member asking. The save now writes only the fields it was sent; the defaults fill a row only when the
save creates it. Real Mongo, a private database per test, a fictional phone number, and no SMS is sent.

How the race is placed: the save runs once to count its calls to the preferences collection (every read and write,
cursor reads included). Then, on a fresh database each time, it runs again with the opposing change landing just
before each of those calls in turn. A save that reads and later writes back what it read is caught at the call
after its read, however it reads and writes. The collection refuses any method it can't place a change around, so a
save that uses one fails here until the proxy learns it. A command listener on the client counts every command that
reaches the collection by any route (`with_options`, `client[...]`, ...); in the dry run that count must equal the
proxy's, so a save that goes around the proxy fails too.

Not covered: a save that runs inside a transaction. The change would wait on the transaction's lock while the
transaction waits on the change, until the server aborts it; such a save needs a different harness.
"""
import asyncio
import contextlib
import os
import uuid
from datetime import datetime, timezone

import httpx
import motor.motor_asyncio
import pytest
from fastapi import FastAPI
from pymongo import monitoring

import notifications as N

PHONE = "+15555550123"   # fictional (555-01xx)
USER = {"id": "u1", "barn_id": "b1", "role": "owner"}
DIGEST_OFF = {"digest_enabled": False}

_CALLS = ("insert_one", "insert_many", "update_one", "update_many", "replace_one", "delete_one", "delete_many",
          "bulk_write", "find_one", "find_one_and_update", "find_one_and_replace", "find_one_and_delete",
          "count_documents", "distinct")
_CURSORS = ("find", "aggregate")
_CURSOR_CHAIN = ("sort", "limit", "skip", "batch_size", "max_time_ms", "hint", "collation", "allow_disk_use")


class _Cursor:
    """A cursor whose read counts as one call: when it is first listed or iterated."""

    def __init__(self, owner, cursor):
        self._owner, self._cursor = owner, cursor

    def __getattr__(self, name):
        if name in _CURSOR_CHAIN:
            chained = getattr(self._cursor, name)
            return lambda *args, **kwargs: _Cursor(self._owner, chained(*args, **kwargs))
        raise AssertionError(f"the race proxy can't place a change around cursor.{name}; teach it")

    async def to_list(self, *args, **kwargs):
        await self._owner._call()
        return await self._cursor.to_list(*args, **kwargs)

    def __aiter__(self):
        async def documents():
            await self._owner._call()
            async for document in self._cursor:
                yield document
        return documents()


class _Preferences:
    """The real collection; counts the save's calls and runs `change` once, just before call number `at`."""

    def __init__(self, real):
        self._real, self.calls, self.at, self.change, self.landed = real, 0, None, None, False

    def arm(self, change, at):
        self.change, self.at = change, at

    async def _call(self):
        if self.landed:
            return                                 # the change's own requests use this collection too
        if self.at == self.calls:
            self.landed = True
            await self.change()
        else:
            self.calls += 1

    def __getattr__(self, name):
        if name in _CALLS:
            method = getattr(self._real, name)

            async def call(*args, **kwargs):
                await self._call()
                return await method(*args, **kwargs)
            return call
        if name in _CURSORS:
            opener = getattr(self._real, name)
            return lambda *args, **kwargs: _Cursor(self, opener(*args, **kwargs))
        if name in ("name", "full_name"):
            return getattr(self._real, name)
        raise AssertionError(f"the race proxy can't place a change around {name}; teach it")


class _Db:
    def __init__(self, real):
        self._real, self.notification_preferences = real, _Preferences(real.notification_preferences)

    def __getattr__(self, name):
        return getattr(self._real, name)

    def __getitem__(self, name):
        return self.notification_preferences if name == "notification_preferences" else self._real[name]

    def get_collection(self, name, *args, **kwargs):
        if name == "notification_preferences" and (args or kwargs):
            raise AssertionError("the race proxy can't place a change around get_collection with options; teach it")
        return self[name] if not (args or kwargs) else self._real.get_collection(name, *args, **kwargs)

    def with_options(self, *args, **kwargs):
        raise AssertionError("the race proxy can't place a change around with_options; teach it")


class _Commands(monitoring.CommandListener):
    """Counts the commands that reach the preferences collection while `on`, by whatever route they take."""

    def __init__(self):
        self.on, self.count = False, 0

    def started(self, event):
        if self.on and event.command.get(event.command_name) == "notification_preferences":
            self.count += 1                        # getMore and killCursors name the collection elsewhere

    def succeeded(self, event):
        pass

    def failed(self, event):
        pass


@contextlib.asynccontextmanager
async def _world():
    commands = _Commands()
    client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"], event_listeners=[commands])
    real = client[f"{os.environ.get('DB_NAME', 'equinesync_test')}_stop_{uuid.uuid4().hex[:8]}"]
    db = _Db(real)
    db.commands = commands

    async def current_user():
        return dict(USER)

    app = FastAPI()
    app.include_router(N.build_router(db, current_user), prefix="/api")
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
            yield db, real, api
    finally:
        await client.drop_database(real.name)
        client.close()


def _scenario(callback):
    async def run():
        async with _world() as (db, real, api):
            await callback(db, real, api)
    asyncio.run(run())


def _race(seed, change, check, body=DIGEST_OFF):
    """Count the save's calls, then land `change` just before each one in turn and `check` the outcome."""
    async def run():
        async with _world() as (db, real, api):
            await seed(real)
            db.commands.on = True
            r = await api.put("/api/notifications/preferences", json=body)
            db.commands.on = False
            assert r.status_code == 200, r.text
            calls = db.notification_preferences.calls
            assert db.commands.count == calls, (
                f"{db.commands.count} commands reached the collection but the proxy saw {calls} calls: "
                "the save goes around the proxy (or sends several commands per call); teach it")
        assert calls >= 1, "the save never used the preferences collection"
        for at in range(calls):
            async with _world() as (db, real, api):
                await seed(real)
                db.notification_preferences.arm(lambda: change(real, api), at)
                r = await api.put("/api/notifications/preferences", json=body)
                assert r.status_code == 200, (at, r.text)
                assert db.notification_preferences.landed, f"the change never landed before call {at}"
                stored = await real.notification_preferences.find_one({"user_id": USER["id"]}, {"_id": 0})
                check(stored, r.json(), at)
    asyncio.run(run())


async def _opted_in(real):
    await real.notification_preferences.insert_one({
        "user_id": USER["id"], "inbox_enabled": True, "email_enabled": True, "push_enabled": False,
        "digest_enabled": True, "inbox_rules": None, "email_rules": None,
        "sms_enabled": True, "sms_phone_number": PHONE, "sms_phone_hash": N._hash_value(PHONE),
        "sms_consent_status": "opted_in", "sms_consent_source": "contact_preferences",
        "sms_consent_language": N.SMS_CONSENT_LANGUAGE,
    })


async def _opted_out(real):
    await _opted_in(real)
    await real.notification_preferences.update_one(
        {"user_id": USER["id"]}, {"$set": {"sms_enabled": False, "sms_consent_status": "opted_out"}})


async def _stored(real):
    return await real.notification_preferences.find_one({"user_id": USER["id"]}, {"_id": 0})


@pytest.mark.parametrize("opt_out", ["stop_keyword", "contact_preferences"])
def test_an_opt_out_that_lands_while_a_preferences_save_is_in_flight_stays_in_force(monkeypatch, opt_out):
    monkeypatch.delenv("TWILIO_VALIDATE_WEBHOOK_SIGNATURES", raising=False)

    async def member_opts_out(real, api):
        if opt_out == "stop_keyword":
            r = await api.post("/api/notifications/sms/inbound",
                               data={"From": PHONE, "Body": "STOP", "MessageSid": "SM-test"})
        else:
            r = await api.put("/api/notifications/sms-consent", json={"sms_enabled": False})
        assert r.status_code == 200, r.text
        stored = await _stored(real)
        assert stored["sms_consent_status"] == "opted_out" and stored["sms_enabled"] is False

    def check(stored, answer, at):
        assert stored["digest_enabled"] is False, at                    # the save's own change landed
        assert stored["sms_enabled"] is False, at                       # and the opt-out was not undone
        assert stored["sms_consent_status"] == "opted_out", at
        # The answer reports what is stored, not a read taken before the opt-out.
        assert answer["sms_enabled"] is False and answer["sms_consent_status"] == "opted_out", at
        assert answer["digest_enabled"] is False, at

    _race(_opted_in, member_opts_out, check)


def test_a_start_that_lands_while_a_preferences_save_is_in_flight_stays_in_force(monkeypatch):
    monkeypatch.delenv("TWILIO_VALIDATE_WEBHOOK_SIGNATURES", raising=False)

    async def member_replies_start(real, api):
        r = await api.post("/api/notifications/sms/inbound",
                           data={"From": PHONE, "Body": "START", "MessageSid": "SM-test"})
        assert r.status_code == 200, r.text
        assert (await _stored(real))["sms_consent_status"] == "opted_in"

    def check(stored, answer, at):
        assert stored["digest_enabled"] is False, at
        assert stored["sms_enabled"] is True and stored["sms_consent_status"] == "opted_in", at
        assert answer["sms_enabled"] is True and answer["sms_consent_status"] == "opted_in", at

    _race(_opted_out, member_replies_start, check)


def test_a_preferences_save_leaves_settings_changed_meanwhile_on_another_screen(monkeypatch):
    saved_at = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(N, "_now", lambda: saved_at)
    elsewhere = {"inbox_enabled": False, "email_enabled": False, "push_enabled": True,
                 "inbox_rules": {"task.completed": ["vet"]}, "email_rules": {}}

    async def seed(real):
        await _opted_in(real)
        await real.notification_preferences.update_one(
            {"user_id": USER["id"]}, {"$set": {"updated_at": "2026-01-01T00:00:00+00:00"}})

    async def changed_on_another_screen(real, api):
        await real.notification_preferences.update_one({"user_id": USER["id"]}, {"$set": elsewhere})

    def check(stored, answer, at):
        assert stored["digest_enabled"] is False, at
        assert {key: stored[key] for key in elsewhere} == elsewhere, at
        assert stored["updated_at"] == N._iso(saved_at), at
        assert {key: answer[key] for key in elsewhere} == elsewhere and answer["digest_enabled"] is False, at

    _race(seed, changed_on_another_screen, check)


def test_a_save_on_a_sparse_row_keeps_an_opt_in_that_lands_meanwhile_and_fills_nothing_else():
    """A row another screen created (here quiet hours) lacks the SMS fields; the save must not fill them."""
    async def seed(real):
        await real.notification_preferences.insert_one({"user_id": USER["id"], "quiet_hours": {"source": "barn"}})

    async def member_opts_in(real, api):
        r = await api.put("/api/notifications/sms-consent", json={"sms_enabled": True, "phone_number": PHONE})
        assert r.status_code == 200, r.text

    def check(stored, answer, at):
        assert stored["digest_enabled"] is False and stored["quiet_hours"] == {"source": "barn"}, at
        assert stored["sms_enabled"] is True and stored["sms_consent_status"] == "opted_in", at
        assert stored["sms_phone_hash"] == N._hash_value(PHONE), at
        assert not {"inbox_enabled", "email_enabled", "push_enabled", "inbox_rules", "email_rules"} & set(stored), at
        # The answer fills what the row lacks with the defaults, as GET does.
        assert answer["email_enabled"] is True and answer["sms_consent_status"] == "opted_in", at
        assert answer["inbox_rules"] == {k: sorted(v) for k, v in N.DEFAULT_INBOX_RULES.items()}, at

    _race(seed, member_opts_in, check)


def test_the_race_proxy_counts_cursor_reads_and_refuses_what_it_cannot_place_a_change_around():
    async def check(db, real, api):
        with pytest.raises(AssertionError, match="teach it"):
            db.notification_preferences.watch()
        with pytest.raises(AssertionError, match="teach it"):
            db.notification_preferences.with_options()
        with pytest.raises(AssertionError, match="teach it"):
            db.notification_preferences.find({}).explain()
        with pytest.raises(AssertionError, match="teach it"):
            db.with_options()
        with pytest.raises(AssertionError, match="teach it"):
            db.get_collection("notification_preferences", write_concern=None)
        assert db.get_collection("notification_preferences") is db.notification_preferences
        assert db["notification_preferences"] is db.notification_preferences
        assert db.notification_preferences.calls == 0
        assert await db.notification_preferences.find({}).sort("user_id").to_list(None) == []
        assert await db.notification_preferences.aggregate([]).to_list(None) == []
        assert [row async for row in db.notification_preferences.find({})] == []
        assert db.notification_preferences.calls == 3
        # The listener counts a command whatever route it takes, the proxy only its own.
        db.commands.on = True
        await db.notification_preferences.find_one({})
        await db.client[real.name].notification_preferences.find_one({})
        await db.notification_preferences.aggregate([]).to_list(None)
        db.commands.on = False
        assert db.commands.count == 3 and db.notification_preferences.calls == 5
    _scenario(check)


def test_a_save_stores_none_of_the_fields_it_does_not_know():
    async def check(db, real, api):
        await _opted_in(real)
        await real.notification_preferences.update_one(
            {"user_id": USER["id"]}, {"$set": {"quiet_hours": {"source": "barn"}}})
        r = await api.put("/api/notifications/preferences", json={
            "digest_enabled": False, "quiet_hours": {"source": "own", "start": "21:00"},
            "owner_update_email": "off"})
        assert r.status_code == 200, r.text
        stored = await _stored(real)
        assert stored["digest_enabled"] is False and stored["quiet_hours"] == {"source": "barn"}
        assert "owner_update_email" not in stored
    _scenario(check)


def test_the_merged_defaults_hold_rules_as_sorted_lists_of_their_own(monkeypatch):
    """Sets reach JSON in an order that changes between processes; and no caller may share the module's rules."""
    monkeypatch.setitem(N.DEFAULT_INBOX_RULES, "test.listed", ["vet"])   # a default given as a list, too

    async def check(db, real, api):
        await real.notification_preferences.insert_one({"user_id": "sparse", "digest_enabled": False})
        for user_id in ("nobody", "sparse"):                              # no row, and a row without rules
            first = await N._get_user_prefs(real, user_id)
            assert first["inbox_rules"] == {k: sorted(v) for k, v in N.DEFAULT_INBOX_RULES.items()}, user_id
            assert first["email_rules"] == {k: sorted(v) for k, v in N.DEFAULT_EMAIL_RULES.items()}, user_id
            first["inbox_rules"]["task.completed"].append("changed")
            first["inbox_rules"]["test.listed"].append("changed")
            second = await N._get_user_prefs(real, user_id)
            assert "changed" not in second["inbox_rules"]["task.completed"], user_id
            assert "changed" not in second["inbox_rules"]["test.listed"], user_id
        assert N.DEFAULT_INBOX_RULES["test.listed"] == ["vet"]
    _scenario(check)


def test_a_first_save_still_stores_a_complete_row_with_sms_off():
    async def check(db, real, api):
        r = await api.put("/api/notifications/preferences", json=DIGEST_OFF)
        assert r.status_code == 200, r.text
        stored = await _stored(real)
        assert stored["digest_enabled"] is False
        assert {k: stored[k] for k in ("inbox_enabled", "email_enabled", "push_enabled")} == {
            "inbox_enabled": True, "email_enabled": True, "push_enabled": False}
        assert stored["inbox_rules"] == {k: sorted(v) for k, v in N.DEFAULT_INBOX_RULES.items()}
        assert stored["email_rules"] == {k: sorted(v) for k, v in N.DEFAULT_EMAIL_RULES.items()}
        assert stored["sms_enabled"] is False and stored["sms_consent_status"] == "not_opted_in"
        assert stored["sms_phone_number"] is None and stored["sms_phone_hash"] is None
        assert stored["sms_consent_language"] == N.SMS_CONSENT_LANGUAGE
        assert r.json()["digest_enabled"] is False and r.json()["sms_consent_status"] == "not_opted_in"
    _scenario(check)


def test_a_preferences_save_still_refuses_sms_fields():
    async def check(db, real, api):
        await _opted_in(real)
        r = await api.put("/api/notifications/preferences", json={"digest_enabled": False, "sms_enabled": True})
        assert r.status_code == 400
        stored = await _stored(real)
        assert stored["digest_enabled"] is True and stored["sms_consent_status"] == "opted_in"
    _scenario(check)
