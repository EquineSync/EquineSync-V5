"""FF-29-R006 PR 0: a STOP that lands while a preferences save is in flight stays in force.

`PUT /notifications/preferences` (the owner portal's digest switch, `OwnerDigestCard.jsx`) used to read the stored
preferences, then write every field back, the SMS consent included, from that read. A STOP (or an opt-out on the
contact-preferences screen) that landed between the read and the write was undone: the number was opted back in
without the member asking. The save now writes only the fields it was sent; the defaults fill a row only when the
save creates it. Real Mongo, a private database per test, a fictional phone number, and no SMS is sent.

How the race is placed: the save runs once to count its calls to the preferences collection (every read and write;
a cursor counts once, at its first read). Then, on a fresh database each time, it runs again with the opposing change
landing just before each of those calls in turn. Every outcome must be one a serial run gives: the change then the
save, or the save then the change, each on a fresh database, compared on every stored field with the clock fixed. The
answer must be what GET returns afterwards. Values compare with their types, so `1` is not `True`. Each database
has production's unique `user_id` index on the collection (a test checks it against `notifications.ensure_indexes`;
the rest of that function is left out, since every race builds and drops many databases). The body is each field
the save accepts on its own (each switch both on and off), then all six together, none, and both rule sets null, so
a save that reads first only for some of these bodies is raced too.

What is raced: an SMS opt-out (STOP, or the contact-preferences screen), a START, an SMS opt-in, another screen
setting every field the save accepts plus the fields other screens keep on the row (quiet hours, the owner-update
cadence and its history, the everyday editor's marker), those other screens changing only their own fields, and
another device saving the whole form, rules included. Seeded SMS consent is also in the consent ledger
(`sms_consent_records`), shaped as production writes it, so a save may read it. A save that reads any of that in one
command and writes the preferences row back from it in a later one is caught at the call after its read, however it
reads and writes through the database it is given. The change lands, whole, before each of the save's calls on this
collection, so a read of another collection made before the first of them sits before the change, at call 0.

The collection refuses any method it can't place a change around, so a save that uses one fails here until the proxy
learns it. A command listener on the test's client counts every command that reaches the collection through that
client by any route (`with_options`, `client[...]`, ...), or names it in a pipeline (a `$merge` or `$out` into it,
a `$lookup`, `$graphLookup` or `$unionWith` from it); in the dry run that count must equal the proxy's, so a save
that goes around the proxy fails too. A save must answer 200, and must stamp `updated_at` whenever it writes: one
that refuses a conflicting save (409), or skips a write when nothing changed, fails here although it loses nothing.

Not covered:
- A change these tests don't make: a field no screen above writes, the row being deleted (retention purges it only
  long after the account is gone), or state in other collections than the consent ledger.
- Two or more changes landing during one save: each race lands one change.
- A save that lands inside a change, for example between a STOP's row write and its consent record: each change
  runs whole between two of the save's calls.
- A read and write-back inside one command (an aggregation that `$merge`s the row back into itself): changes land
  only between commands.
- What a save writes to other collections, the consent ledger included: only the preferences row is compared.
- A save that uses a client of its own: the listener doesn't see it (in production every route is handed the one
  shared database).
- A save in a transaction that writes before a later call: the change waits on the transaction's lock, so each race
  position stalls until the server aborts the transaction (about 60 s) and it retries. (A transaction that only
  reads before it writes runs like any other save.)
- A retried command (after a network error or a failover) would count twice and fail the dry run: a false failure,
  never a false pass.
"""
import asyncio
import contextlib
import os
import uuid
from datetime import datetime, timezone
from unittest import mock

import httpx
import motor.motor_asyncio
import pytest
from fastapi import FastAPI
from pymongo import monitoring

import notifications as N

PHONE = "+15555550123"   # fictional (555-01xx)
USER = {"id": "u1", "barn_id": "b1", "role": "owner"}
DIGEST_OFF = {"digest_enabled": False}
NOW = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)   # the clock during a race, so serial runs compare exactly
OLD = "2026-01-01T00:00:00+00:00"       # the time a seeded row was last written
# Each field the save accepts on its own, then the whole form, nothing, and null rules: a save may take a different
# path for each.
BODIES = {
    "digest": {"digest_enabled": False}, "inbox": {"inbox_enabled": False}, "email": {"email_enabled": False},
    "push": {"push_enabled": True}, "inbox_rules": {"inbox_rules": {"task.voided": ["vet"]}},
    "email_rules": {"email_rules": {"task.voided": ["vet"]}},
    "all": {"digest_enabled": False, "inbox_enabled": False, "email_enabled": False, "push_enabled": True,
            "inbox_rules": {"task.voided": ["vet"]}, "email_rules": {"task.voided": ["vet"]}},
    "none": {}, "null_rules": {"inbox_rules": None, "email_rules": None},
    "digest_on": {"digest_enabled": True}, "inbox_on": {"inbox_enabled": True}, "email_on": {"email_enabled": True},
    "push_off": {"push_enabled": False},
}
# The preferences index production creates at startup (`notifications.ensure_indexes`); each race database gets it.
PREFS_INDEX = (([("user_id", 1)],), {"unique": True})
# What other screens keep on the row besides the form: quiet hours, the owner-update cadence and its history, and the
# everyday editor's marker. Seeded rows hold OTHERS; another screen changes them to ELSEWHERE's.
OTHERS = {"quiet_hours": {"source": "barn", "updated_at": OLD}, "owner_update_email": "daily",
          "owner_update_email_changed_at": OLD, "owner_update_email_history": [{"cadence": "daily", "since": None}],
          "notification_preferences_command": {"request_id": "r-old", "actor_id": "u1", "source_version": "v-old"}}
# What another screen sets: every field the save accepts and every field in OTHERS, each away from its seeded value.
ELSEWHERE = {"inbox_enabled": False, "email_enabled": False, "push_enabled": True, "digest_enabled": False,
             "inbox_rules": {"task.completed": []}, "email_rules": {"task.completed": []},
             "quiet_hours": {"source": "own", "start": "21:30", "end": "06:00", "updated_at": OLD},
             "owner_update_email": "off", "owner_update_email_changed_at": "2026-12-05T11:00:00+00:00",
             "owner_update_email_history": [{"cadence": "daily", "since": None}, {"cadence": "daily", "since": OLD}],
             "notification_preferences_command": {"request_id": "r-new", "actor_id": "u1", "source_version": "v-new"}}
each_body = pytest.mark.parametrize("body", list(BODIES.values()), ids=list(BODIES))
# What an SMS opt-in on the contact-preferences screen writes, besides user_id and updated_at.
SMS_CONSENT_FIELDS = {"sms_enabled", "sms_phone_number", "sms_phone_hash", "sms_consent_status", "sms_consent_source",
                      "sms_consent_language", "sms_consent_updated_at"}

_CALLS = ("insert_one", "insert_many", "update_one", "update_many", "replace_one", "delete_one", "delete_many",
          "bulk_write", "find_one", "find_one_and_update", "find_one_and_replace", "find_one_and_delete",
          "count_documents", "distinct", "create_index", "create_indexes")
_CURSORS = ("find", "aggregate")
_CURSOR_CHAIN = ("sort", "limit", "skip", "batch_size", "max_time_ms", "hint", "collation", "allow_disk_use")


class _Cursor:
    """A cursor counts as one call, at its first read (its `find` or `aggregate` command). Later pages (getMore) and
    closing it early (killCursors) are not calls of their own."""

    def __init__(self, owner, cursor):
        self._owner, self._cursor, self._read = owner, cursor, False

    def __getattr__(self, name):
        if name in _CURSOR_CHAIN:
            chained = getattr(self._cursor, name)
            return lambda *args, **kwargs: _Cursor(self._owner, chained(*args, **kwargs))
        if name == "close":
            return self._cursor.close
        raise AssertionError(f"the race proxy can't place a change around cursor.{name}; teach it")

    async def _first_read(self):
        if not self._read:
            self._read = True
            await self._owner._call()

    async def to_list(self, *args, **kwargs):
        await self._first_read()
        return await self._cursor.to_list(*args, **kwargs)

    def __aiter__(self):
        async def documents():
            await self._first_read()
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


def _names_the_collection(event):
    """Whether a command targets the preferences collection, or a stage of its pipeline reads or writes it. A value
    that merely equals the name (say, a field of a document written elsewhere) doesn't count."""
    return (event.command.get(event.command_name) == "notification_preferences"
            or _pipeline_names_it(event.command.get("pipeline")))


def _pipeline_names_it(pipeline):
    for stage in pipeline or []:
        for op, spec in stage.items():
            if op in ("$lookup", "$graphLookup"):
                if spec.get("from") == "notification_preferences" or _pipeline_names_it(spec.get("pipeline")):
                    return True
            elif op in ("$unionWith", "$merge", "$out"):
                target = spec.get("into" if op == "$merge" else "coll") if hasattr(spec, "get") else spec
                target = target.get("coll") if hasattr(target, "get") else target
                inner = spec.get("pipeline") if op == "$unionWith" and hasattr(spec, "get") else None
                if target == "notification_preferences" or _pipeline_names_it(inner):
                    return True
            elif op == "$facet" and any(_pipeline_names_it(branch) for branch in spec.values()):
                return True
    return False


class _Commands(monitoring.CommandListener):
    """Counts the commands that reach the preferences collection while `on`, by whatever route they take."""

    def __init__(self):
        self.on, self.count = False, 0

    def started(self, event):
        # getMore and killCursors only page or close a cursor whose first read was already counted.
        if self.on and event.command_name not in ("getMore", "killCursors") and _names_the_collection(event):
            self.count += 1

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
        await real.notification_preferences.create_index(*PREFS_INDEX[0], **PREFS_INDEX[1])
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


def _typed(value):
    """`value` with every leaf paired with its type, so that `1` and `True` (or `0` and `False`) compare unequal."""
    if isinstance(value, dict):
        return {key: _typed(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_typed(item) for item in value]
    return type(value).__name__, value


def _differs(stored, serial):
    """The fields where `stored` and a serial run's row differ: field -> (stored, serial)."""
    pairs = {key: (stored.get(key, "<missing>"), serial.get(key, "<missing>")) for key in set(stored) | set(serial)}
    return {key: pair for key, pair in sorted(pairs.items()) if _typed(pair[0]) != _typed(pair[1])}


def _race(seed, change, body, check=None):
    """Count the save's calls, then land `change` just before each one in turn. Each outcome must equal a serial run
    (the change then the save, or the save then the change) on every field, and the answer must be what GET returns.
    `check(stored, answer, at)` adds what a serial run can't show."""
    async def save(real, api):
        r = await api.put("/api/notifications/preferences", json=body)
        assert r.status_code == 200, r.text
        return r.json()

    async def serial(*steps):
        async with _world() as (db, real, api):
            await seed(real)
            for step in steps:
                await step(real, api)
            return await _stored(real)

    async def run():
        async with _world() as (db, real, api):
            await seed(real)
            db.commands.on = True
            await save(real, api)
            db.commands.on = False
            calls = db.notification_preferences.calls
            assert db.commands.count == calls, (
                f"{db.commands.count} commands reached the collection but the proxy saw {calls} calls: "
                "the save goes around the proxy (or sends several commands per call); teach it")
        assert calls >= 1, "the save never used the preferences collection"
        changed = await serial(change)
        change_then_save, save_then_change = await serial(change, save), await serial(save, change)
        races = []
        for at in range(calls):      # at 0: before the save's first call on this collection
            async with _world() as (db, real, api):
                await seed(real)
                db.notification_preferences.arm(lambda: change(real, api), at)
                answer = await save(real, api)
                assert db.notification_preferences.landed, f"the change never landed before call {at}"
                shown = (await api.get("/api/notifications/preferences")).json()
                races.append((at, await _stored(real), answer, shown))
        # Checked in this order so that a failure names the race first.
        for at, stored, _, _ in races:
            assert _typed(stored) in (_typed(change_then_save), _typed(save_then_change)), (
                f"change landed before call {at}: the outcome matches neither serial run. "
                f"Against change-then-save: {_differs(stored, change_then_save)}. "
                f"Against save-then-change: {_differs(stored, save_then_change)}")
        for at, _, answer, shown in races:
            assert _typed(answer) == _typed(shown), (
                f"change landed before call {at}: the answer is not what GET returns afterwards: "
                f"{_differs(answer, shown)}")
        # Writing last, the save stores what it was sent and its time, and leaves every other field as it found it.
        expected = {**changed, **body, "updated_at": N._iso(NOW)}
        assert _typed(change_then_save) == _typed(expected), (
            f"the save changed more or less than it was sent: {_differs(change_then_save, expected)}")
        for at, stored, answer, _ in races:
            if check:
                check(stored, answer, at)
    with mock.patch.object(N, "_now", lambda: NOW):
        asyncio.run(run())


async def _opted_in(real):
    await real.notification_preferences.insert_one({
        "user_id": USER["id"], "inbox_enabled": True, "email_enabled": True, "push_enabled": False,
        "digest_enabled": True, "inbox_rules": None, "email_rules": None,
        "sms_enabled": True, "sms_phone_number": PHONE, "sms_phone_hash": N._hash_value(PHONE),
        "sms_consent_status": "opted_in", "sms_consent_source": "contact_preferences",
        "sms_consent_language": N.SMS_CONSENT_LANGUAGE, "sms_consent_updated_at": OLD, "updated_at": OLD,
    })
    await _ledger(real, "opted_in", OLD)


async def _ledger(real, status, at):
    """The consent record production appends with each SMS consent change on the contact-preferences screen."""
    await real.sms_consent_records.insert_one({
        "id": uuid.uuid4().hex, "user_id": USER["id"], "role": USER["role"], "barn_id": USER["barn_id"],
        "phone_hash": N._hash_value(PHONE), "status": status, "source": "contact_preferences",
        "consent_language": N.SMS_CONSENT_LANGUAGE, "created_at": at})


async def _opted_out(real):
    """Opted out by a STOP, as production records one: the number stays, and the consent record has no user."""
    await _opted_in(real)
    await real.sms_consent_records.insert_one({
        "id": uuid.uuid4().hex, "phone_hash": N._hash_value(PHONE), "status": "opted_out",
        "source": "twilio_keyword", "keyword": "STOP", "created_at": "2026-01-02T00:00:00+00:00"})
    await real.notification_preferences.update_one({"user_id": USER["id"]}, {"$set": {
        "sms_enabled": False, "sms_consent_status": "opted_out", "sms_consent_updated_at": "2026-01-02T00:00:00+00:00",
        "updated_at": "2026-01-02T00:00:00+00:00"}})


async def _stored(real):
    return await real.notification_preferences.find_one({"user_id": USER["id"]}, {"_id": 0})


async def _member_opts_in(real, api):
    r = await api.put("/api/notifications/sms-consent", json={"sms_enabled": True, "phone_number": PHONE})
    assert r.status_code == 200, r.text


@each_body
@pytest.mark.parametrize("opt_out", ["stop_keyword", "contact_preferences"])
def test_an_opt_out_that_lands_while_a_preferences_save_is_in_flight_stays_in_force(monkeypatch, opt_out, body):
    """Each outcome matches a serial run: the opt-out (and the number it clears) stays as the opt-out left it."""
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

    _race(_opted_in, member_opts_out, body)


@each_body
def test_a_start_that_lands_while_a_preferences_save_is_in_flight_stays_in_force(monkeypatch, body):
    """Each outcome matches a serial run, START's own consent source and wording included."""
    monkeypatch.delenv("TWILIO_VALIDATE_WEBHOOK_SIGNATURES", raising=False)

    async def member_replies_start(real, api):
        r = await api.post("/api/notifications/sms/inbound",
                           data={"From": PHONE, "Body": "START", "MessageSid": "SM-test"})
        assert r.status_code == 200, r.text
        assert (await _stored(real))["sms_consent_status"] == "opted_in"

    _race(_opted_out, member_replies_start, body)


@each_body
def test_a_preferences_save_leaves_settings_changed_meanwhile_on_another_screen(body):
    """Another screen changes every field the save accepts, rules included, and the fields other screens keep on the
    row, away from what the save would read."""
    before = {"inbox_rules": {"task.completed": ["medication"]}, "email_rules": {"task.completed": ["medication"]},
              **OTHERS}

    async def seed(real):
        await _opted_in(real)
        await real.notification_preferences.update_one({"user_id": USER["id"]}, {"$set": before})

    _race(seed, _changed_on_another_screen, body)


async def _changed_on_another_screen(real, api):
    """Another screen (the editor, quiet hours, owner updates, or a second device) sets every field the save accepts and
    the fields other screens keep on the row, creating the row if there is none."""
    await real.notification_preferences.update_one({"user_id": USER["id"]}, {"$set": ELSEWHERE}, upsert=True)


@each_body
def test_a_save_on_a_sparse_row_keeps_an_opt_in_that_lands_meanwhile_and_fills_nothing_else(body):
    """A row another screen created (here quiet hours) lacks the SMS fields; the save must not fill them."""
    async def seed(real):
        await real.notification_preferences.insert_one({"user_id": USER["id"], "quiet_hours": {"source": "barn"}})

    def fills_nothing_else(stored, answer, at):
        # `_race` already holds the row to the opt-in plus the sent fields; spelled out here for the reader.
        assert set(stored) == {"user_id", "quiet_hours", "updated_at", *body, *SMS_CONSENT_FIELDS}, at
        # The answer fills what the row lacks with the defaults, as GET does.
        defaults = N._default_prefs(USER["id"])
        assert {key: answer[key] for key in defaults if key not in stored} == {
            key: value for key, value in defaults.items() if key not in stored}, at

    _race(seed, _member_opts_in, body, fills_nothing_else)


@each_body
def test_a_first_save_keeps_an_opt_in_that_lands_meanwhile(body):
    """No row yet: the save's defaults fill a row only if the save creates it, never over an opt-in made first."""
    async def no_row(real):
        pass

    _race(no_row, _member_opts_in, body)


@each_body
def test_a_preferences_save_leaves_what_other_screens_keep_on_the_row(body):
    """Quiet hours, the owner-update cadence and the everyday editor change only their own fields on the row, which a
    save guarding only the form's fields would miss."""
    async def seed(real):
        await _opted_in(real)
        await real.notification_preferences.update_one({"user_id": USER["id"]}, {"$set": OTHERS})

    async def other_screens_save_their_own_fields(real, api):
        await real.notification_preferences.update_one(
            {"user_id": USER["id"]}, {"$set": {key: ELSEWHERE[key] for key in OTHERS}})

    _race(seed, other_screens_save_their_own_fields, body)


def test_two_whole_form_saves_end_as_one_form_or_the_other():
    """This save sends the whole form, rules included, with Email turned off, while another device saves the same
    starting form with Inbox turned off and the rules changed: the row ends as one form or the other."""
    rules = {"task.completed": ["medication"]}
    form = {"digest_enabled": True, "inbox_enabled": True, "email_enabled": True, "push_enabled": False,
            "inbox_rules": rules, "email_rules": rules}

    async def seed(real):
        await _opted_in(real)
        await real.notification_preferences.update_one({"user_id": USER["id"]}, {"$set": form})

    async def other_device_turns_inbox_off(real, api):
        changed = {"inbox_enabled": False, "inbox_rules": {"task.completed": []}, "email_rules": {"task.completed": []}}
        await real.notification_preferences.update_one({"user_id": USER["id"]}, {"$set": {**form, **changed}})

    _race(seed, other_device_turns_inbox_off, {**form, "email_enabled": False})


@each_body
def test_a_first_save_keeps_a_change_another_screen_makes_meanwhile(body):
    """No row yet: another screen creates it while the save is in flight; the save's defaults must not undo it."""
    async def no_row(real):
        pass

    _race(no_row, _changed_on_another_screen, body)


def test_the_race_databases_have_the_preferences_indexes_production_creates():
    async def check(db, real, api):
        theirs = real.client[f"{real.name}_production"]
        try:
            await N.ensure_indexes(theirs)
            production = await theirs.notification_preferences.index_information()
        finally:
            await real.client.drop_database(theirs.name)
        assert await real.notification_preferences.index_information() == production
    _scenario(check)


def test_the_race_bodies_cover_every_field_a_save_accepts():
    """Every field the save accepts is sent, and every switch is sent both on and off."""
    fields = N.NotificationPrefsIn.model_fields
    assert {key for body in BODIES.values() for key in body} == set(fields)
    for key in [key for key, field in fields.items() if field.annotation is bool]:
        assert {body[key] for body in BODIES.values() if key in body} == {True, False}, key


def test_the_race_refuses_a_save_that_goes_around_the_proxy(monkeypatch):
    """The dry run's cross-check, whatever the save looks like: the proxy misses the save's first call, as it would
    a call made around it (the listener's side of that is shown with `db.client[...]` in the test below)."""
    monkeypatch.delenv("TWILIO_VALIDATE_WEBHOOK_SIGNATURES", raising=False)
    counted = _Preferences._call

    async def misses_the_first_call(self):
        if self.__dict__.setdefault("missed", 0) == 0:
            self.missed = 1
            return
        await counted(self)
    monkeypatch.setattr(_Preferences, "_call", misses_the_first_call)

    async def stop(real, api):
        await api.post("/api/notifications/sms/inbound", data={"From": PHONE, "Body": "STOP", "MessageSid": "SM-t"})

    with pytest.raises(AssertionError, match="goes around the proxy"):
        _race(_opted_in, stop, DIGEST_OFF)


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
        # ... and one that writes into the collection, or reads it, from another collection's command.
        await db.aggregate([{"$documents": [{"user_id": "merged"}]},
                            {"$merge": {"into": "notification_preferences", "on": "user_id"}}]).to_list(None)
        await db.other.aggregate([{"$lookup": {"from": "notification_preferences", "pipeline": [],
                                               "as": "prefs"}}]).to_list(None)
        # A document elsewhere that merely holds the name (as the editor's effect records do) isn't a reference.
        await db.other.insert_one({"adapter": "notification_preferences"})
        db.commands.on = False
        assert db.commands.count == 5 and db.notification_preferences.calls == 3 + 2
    _scenario(check)


def test_the_race_proxy_counts_a_cursor_once_however_it_is_paged_or_closed_and_knows_create_index():
    """A correct save may page a cursor, close one early, or make sure an index exists (as the editor source does)."""
    async def check(db, real, api):
        await real.notification_preferences.insert_many([{"user_id": f"u{i}"} for i in range(3)])
        db.commands.on = True
        paged, pages = db.notification_preferences.find({}, {"_id": 0}).batch_size(1), []
        while page := await paged.to_list(1):
            pages.append(page)
        closed_early = db.notification_preferences.find({}).batch_size(1)
        await closed_early.to_list(1)
        await closed_early.close()
        await db.notification_preferences.create_index("updated_at")
        db.commands.on = False
        assert len(pages) == 3
        assert (db.notification_preferences.calls, db.commands.count) == (3, 3)   # two finds and the index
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
    """Sets reach JSON in an order that changes between processes, so they become sorted lists; a default given as a
    list is copied as it is. And no caller may share the module's rules."""
    monkeypatch.setitem(N.DEFAULT_INBOX_RULES, "test.listed", ["vet", "farrier"])   # a default given as a list, too

    def stored(rules):
        return {k: sorted(v) if isinstance(v, (set, frozenset)) else list(v) for k, v in rules.items()}

    async def check(db, real, api):
        await real.notification_preferences.insert_one({"user_id": "sparse", "digest_enabled": False})
        for user_id in ("nobody", "sparse"):                              # no row, and a row without rules
            first = await N._get_user_prefs(real, user_id)
            assert first["inbox_rules"] == stored(N.DEFAULT_INBOX_RULES), user_id
            assert first["inbox_rules"]["test.listed"] == ["vet", "farrier"], user_id
            assert first["email_rules"] == stored(N.DEFAULT_EMAIL_RULES), user_id
            first["inbox_rules"]["task.completed"].append("changed")
            first["inbox_rules"]["test.listed"].append("changed")
            second = await N._get_user_prefs(real, user_id)
            assert "changed" not in second["inbox_rules"]["task.completed"], user_id
            assert "changed" not in second["inbox_rules"]["test.listed"], user_id
        assert N.DEFAULT_INBOX_RULES["test.listed"] == ["vet", "farrier"]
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
